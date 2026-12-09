# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Live's pause in flight (orthostudio.live.streamer, Streamer.begin_standby): no square laid; the
textures X-Plane will read on the squares it holds, along the path ahead until the aircraft leaves
them, built first, then the freeze, the queue empty; the same after a turn, looking as far as the
turn keeps the aircraft near its way, two minutes at least; waiting, Live working as without a
pause, while a square round the aircraft has no ground at all; Resume, or a new start, ends it.
Through the loop too: X-Plane's menu greyed and a jump refused while paused."""

from __future__ import annotations

import math
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from live_helpers import NAMES, FakeDownloader, Image, make_source, set_up
from orthostudio.live import streamer as streamer_module
from orthostudio.live.cache import ChunkCache
from orthostudio.live.gate import Gate
from orthostudio.live.geo import dsf_rel_path, parse_texture_name
from orthostudio.live.names import RING, squares_round
from orthostudio.live.pack import load_built, save_built
from orthostudio.live.region import Zooms
from orthostudio.live.streamer import (
    FINISHING,
    PAUSED,
    WAITING,
    Fix,
    Streamer,
    run,
)
from test_live_jump_run import CAN, Cruise, Once, free_port
from test_live_names import EVERYWHERE, ROW, quiet, region

BEYOND = "23296_33760_BI16.dds"  # on (46, 5): within PLACEHOLDER_KM, beyond X-Plane's window
HERE = (46.21, 2.0)  # the aircraft, west of ROW, which lies on (46, 2) and (46, 3)


def cruise(lat: float = HERE[0], lon: float = HERE[1]) -> Fix:
    """The aircraft at FL350, 230 m/s due east, along ROW."""
    return Fix(lat, lon, 10_668.0, 230.0, 90.0, agl_m=10_000.0)


def streamer(root: Path, log=quiet) -> Streamer:
    pack = region(root, textures=(*ROW, BEYOND.removesuffix(".dds")))
    s = Streamer(
        pack,
        ChunkCache(root / "c.sqlite"),
        FakeDownloader,
        log=log,
        xplane_squares=lambda: EVERYWHERE,
    )
    s._read_xplane_squares()  # as the stream starts, in a thread of its own
    s.flying = True  # X-Plane flies, no start: Live follows the aircraft
    s.names.done.update({(46, 2), (46, 3)})  # ROW's squares in the pack, as round the aircraft
    return s


def built_as_planned(s: Streamer, jobs: dict) -> None:
    """Each texture planned built at its level, as the builder would."""
    with s.lock:
        s.built.update({name: level for name, (_, level) in jobs.items()})
        s.queue.clear()


def test_a_pause_finishes_what_x_plane_will_read_then_freezes(tmp_path: Path) -> None:
    """Finishing: the textures on the squares X-Plane holds alone, sharper than the two minutes'
    path asks, as the aircraft will pass them before it leaves them; then paused once none is
    left: the queue empty, nothing taken by the builder, the squares left behind still going."""
    said: list[str] = []
    s = streamer(tmp_path, said.append)
    before = s.plan(cruise())
    assert BEYOND in before  # within PLACEHOLDER_KM, at its 256 px
    assert s.begin_standby() and s.standby == FINISHING
    jobs = s.plan(cruise())
    assert BEYOND not in jobs and set(jobs) == {f"{name}.dds" for name in ROW}
    assert s.standby_left == len(jobs) and s.snapshot()["standby"]["left"] == len(jobs)
    assert "pausing, 12 textures to finish" in s.status()
    for _ in range(6):  # the levels X-Plane reads now first, then the sharper ones
        built_as_planned(s, jobs)
        jobs = s.plan(cruise())
        if s.standby == PAUSED:
            break
    assert s.standby == PAUSED and jobs == {} and s.queue == {}
    last = f"{ROW[-1]}.dds"  # 88 km east
    assert s.built[last] < before[last][1]
    assert s.frozen() and s.hold_above() == -math.inf and s.take_batch() == []
    assert not s.x_plane_may_load()  # the squares X-Plane leaves behind go
    assert any("Live paused" in line for line in said) and "Live paused" in s.status()
    assert s.snapshot()["standby"] == {"state": PAUSED, "can": True, "left": 0}


def finished(s: Streamer, fix=cruise, rounds: int = 8) -> dict[str, int]:
    """Live's pause asked, each texture built as each plan asks until it pauses: what is built."""
    assert s.begin_standby()
    for _ in range(rounds):
        built_as_planned(s, s.plan(fix()))
        if s.standby == PAUSED:
            return dict(s.built)
    raise AssertionError(f"still finishing: {s.standby_left} left")


def test_a_square_x_plane_holds_without_live_s_dsf_is_not_finished(tmp_path: Path) -> None:
    """A square of X-Plane's window whose DSF left the pack (the ring taken away as the pause was
    asked, back in the window): X-Plane shows its own scenery there, nothing of it built."""
    s = streamer(tmp_path)
    s.names.done.discard((46, 3))
    assert s.begin_standby()
    jobs = s.plan(cruise())
    assert f"{ROW[10]}.dds" in jobs  # on (46, 2) too
    assert f"{ROW[11]}.dds" not in jobs  # on (46, 3) alone


def test_the_record_says_which_textures_lack_photos(tmp_path: Path) -> None:
    """Saved and read back at the next start: a texture lacking photos counted again, one built
    with the backup's photos not; a record without that list has each one lacking."""
    s = streamer(tmp_path)
    lacking, backed = f"{ROW[0]}.dds", f"{ROW[1]}.dds"
    s.built.update({lacking: 2, backed: 2})
    s.patchy.update({lacking: (time.time(), 1, True), backed: (time.time(), 1, False)})
    s.save()
    again = Streamer(s.pack_dir, s.cache, FakeDownloader, log=quiet)
    assert {n: mark for n, (_, _, mark) in again.patchy.items()} == {lacking: True, backed: False}
    meta = load_built(s.pack_dir)
    meta.pop("lacking")
    save_built(s.pack_dir, meta)
    before = Streamer(s.pack_dir, s.cache, FakeDownloader, log=quiet)
    assert {n: mark for n, (_, _, mark) in before.patchy.items()} == {lacking: True, backed: True}


def test_textures_lacking_photos_are_built_again_before_the_pause(tmp_path: Path) -> None:
    """Built without some photos (none came, the backup failing too: the zoom below's, or the
    neutral colour): counted while not due, while the source is down too, built again once due;
    one built with the backup's photos shows whole, never waited for."""
    s = streamer(tmp_path)
    finished(s)
    lacking, backed = f"{ROW[0]}.dds", f"{ROW[1]}.dds"
    with s.lock:
        s.patchy[lacking] = (time.time() + 60.0, 1, True)
        s.patchy[backed] = (time.time() - 1.0, 1, False)
    assert lacking not in s.plan(cruise()) and backed not in s.queue
    assert s.standby == FINISHING and s.standby_left == 1  # the lacking one, not due yet
    s.patchy[lacking] = (time.time() - 1.0, 1, True)
    s.downloader = SimpleNamespace(down=lambda: True)  # the source silent: not yet
    assert lacking not in s.plan(cruise()) and s.standby_left == 1
    s.downloader = None
    assert s.plan(cruise())[lacking][0] >= 1.0 and s.standby_left == 1  # again, never urgent
    with s.lock:
        s.patchy.pop(lacking)  # built whole: its photos came
        s.queue.clear()
    s.plan(cruise())
    assert s.standby == PAUSED


def test_a_copy_up_still_to_make_is_waited_for(tmp_path: Path) -> None:
    """An 8192 px level X-Plane will read before its photos: its 4096 px level copied up first,
    never the neutral colour; counted until made."""
    s = streamer(tmp_path)
    finished(s)
    s.to_copy.add(f"{ROW[0]}.dds")
    s.plan(cruise())
    assert s.standby == FINISHING and s.standby_left == 1
    s.to_copy.clear()
    s.plan(cruise())
    assert s.standby == PAUSED


def test_a_square_left_in_the_pack_is_finished_once_in_x_plane_s_window(tmp_path: Path) -> None:
    """A square of the ring still in the pack, its taking away put off, is not X-Plane's yet:
    paused all the same; once in X-Plane's window, its textures are built first, then paused
    again."""
    s = streamer(tmp_path)
    s.names.done.add((46, 5))  # BEYOND's square, made before the pause
    finished(s)
    assert BEYOND in s.plan(cruise(46.21, 3.3))  # flown on: (46, 5) in X-Plane's window now
    assert s.standby == FINISHING and s.standby_left
    for _ in range(8):
        built_as_planned(s, s.plan(cruise(46.21, 3.3)))
    assert s.standby == PAUSED


def test_a_pause_finishes_along_the_route_followed(tmp_path: Path) -> None:
    """The path ahead as the prefetch knows it: the SimBrief route while the aircraft follows it,
    else its track; a texture the route passes near is finished sharper than one the straight track
    leaves far."""
    from orthostudio.live.flightplan import FlightPlan

    last = f"{ROW[-1]}.dds"  # 70 km from the straight track north, 12 km from the route east

    def north() -> Fix:
        return Fix(45.6, 2.0, 10_668.0, 230.0, 14.0, agl_m=10_000.0)

    straight = finished(streamer(tmp_path / "straight"), north)
    routed = streamer(tmp_path / "route")
    routed.flight_plan = FlightPlan("LFXX-LFYY", [(45.6, 2.0), (46.15, 2.2), (46.15, 3.6)])
    assert routed.plan(north()) and routed.on_route
    assert finished(routed, north)[last] < straight[last]


def test_while_paused_nothing_is_queued_and_no_square_laid(tmp_path: Path) -> None:
    """Paused: nothing queued while the aircraft flies the way it was finished for, no square
    made, X-Plane's window round the aircraft alone kept as it flies on; Resume, and the squares
    ahead are laid and built again."""
    s = streamer(tmp_path)
    finished(s)
    assert s.plan(cruise()) == {} and s.queue == {} and s.standby == PAUSED
    assert s.names.target == set()
    assert s.names.keep == squares_round([HERE], 0)
    s.plan(cruise(46.21, 3.5))  # flown on
    assert s.names.keep == squares_round([(46.21, 3.5)], 0)
    s.last_progress = time.monotonic() - 600  # pieces held all along
    s.end_standby("test")
    assert s.standby is None and not s.frozen() and s.stalled_s() < 1.0
    assert s.plan(cruise(46.21, 3.5))
    assert s.names.target == squares_round([(46.21, 3.5)], RING)


def turning(s: Streamer, lat: float, lon: float, trk: float, rate: float) -> Fix:
    """The aircraft at FL350, 230 m/s on ``trk``, turning ``rate`` degrees a second since a plan
    2 s before (Streamer.turn_rate); 0: straight on."""
    s._last_track = (time.monotonic() - 2.0, trk - 2.0 * rate) if rate else None
    return Fix(lat, lon, 10_668.0, 230.0, trk, agl_m=10_000.0)


def test_a_turn_while_paused_looks_two_minutes_ahead_as_in_flight(tmp_path: Path) -> None:
    """In a turn while the pause holds: two minutes ahead, as in flight; a texture behind the
    aircraft built as in flight."""
    east = (46.25, 3.3)  # ROW's east end, flying east
    first = f"{ROW[0]}.dds"  # 91 km west: behind the aircraft
    flying = streamer(tmp_path / "flying")
    for _ in range(8):
        built_as_planned(flying, flying.plan(turning(flying, *east, 90.0, 3.0)))
    turned = streamer(tmp_path / "turned")
    assert finished(turned, lambda: turning(turned, *east, 90.0, 3.0))[first] == flying.built[first]


def test_a_slow_turn_while_paused_looks_only_as_far_as_it_stays_near(tmp_path: Path) -> None:
    """Straight on, ahead until the aircraft leaves X-Plane's squares: ROW's far end, 88 km
    ahead, finished sharp. Turning slowly (a quarter of a degree a second, under TURN_MIN_DEG_S:
    the path ahead straight), only as far as the turn keeps the aircraft within X-Plane's 4096 px
    ring of its way: that end coarser."""
    last = f"{ROW[-1]}.dds"
    straight = streamer(tmp_path / "straight")
    ahead = finished(straight)
    slow = streamer(tmp_path / "slow")
    assert finished(slow, lambda: turning(slow, *HERE, 90.0, 0.25))[last] > ahead[last]


def test_standing_or_taxiing_while_paused_looks_two_minutes_ahead_as_in_flight(
    tmp_path: Path,
) -> None:
    """At MOVING_MS or slower the track says nothing of the way: two minutes ahead, as in
    flight."""
    last = f"{ROW[-1]}.dds"  # 88 km east

    def slow() -> Fix:  # a slow glider, or taxiing: only the speed matters
        return Fix(*HERE, 10_668.0, 10.0, 90.0, agl_m=10_000.0)

    flying = streamer(tmp_path / "flying")
    for _ in range(8):
        built_as_planned(flying, flying.plan(slow()))
    assert finished(streamer(tmp_path / "paused"), slow)[last] == flying.built[last]


def test_a_turn_during_the_pause_is_finished_first(tmp_path: Path) -> None:
    """Paused after flying north across ROW, its east end built coarse for that way; the aircraft
    turned east along ROW: the textures it now passes near are built as sharp as X-Plane will read
    them before Live pauses again, never the neutral colour."""
    said: list[str] = []
    s = streamer(tmp_path, said.append)
    before = finished(s, lambda: turning(s, 46.1, 2.3, 0.0, 0.0))
    last = f"{ROW[-1]}.dds"  # 60 km east of the way north
    jobs = s.plan(turning(s, 46.21, 2.4, 90.0, 0.0))  # turned, straight east along ROW
    assert s.standby == FINISHING and not s.frozen()
    assert last in jobs and jobs[last][1] < before[last]
    assert any("built before Live pauses again" in line for line in said)
    for _ in range(8):
        built_as_planned(s, s.plan(turning(s, 46.21, 2.4, 90.0, 0.0)))
    assert s.standby == PAUSED and s.built[last] < before[last]


def test_a_pause_is_made_only_while_live_follows_the_aircraft(tmp_path: Path) -> None:
    """At a start, in a jump, X-Plane silent (not ``flying``): refused, said; the window's
    button greyed by the same word (``can``)."""
    said: list[str] = []
    s = streamer(tmp_path, said.append)
    s.flying = False
    assert s.snapshot()["standby"]["can"] is False
    assert not s.begin_standby() and s.standby is None
    assert any("does not follow the aircraft" in line for line in said)
    s.end_standby("nothing to end")
    assert not any("resumes" in line for line in said)


AWAY = (46.5, 2.5)  # (46, 5), BEYOND's square, in the ring round X-Plane's window there


def away() -> Fix:
    return cruise(*AWAY)


def test_the_pause_waits_where_a_square_round_the_aircraft_has_no_ground(tmp_path: Path) -> None:
    """A square Live would lay round the aircraft (X-Plane's window and a ring) where X-Plane has
    no scenery of its own: the pause waits, from either phase, Live planning and laying its squares
    as without it; with the pilot's own tiles there, it finishes, then pauses."""
    said: list[str] = []
    s = streamer(tmp_path, said.append)
    s.begin_standby()
    s.plan(away())
    assert s.standby == FINISHING  # X-Plane has every square
    s._xplane_has = EVERYWHERE - {(46, 5)}
    jobs = s.plan(away())
    assert s.standby == WAITING
    assert BEYOND in jobs and not s.frozen()  # within PLACEHOLDER_KM, at 256 px, as without a pause
    assert s.names.target == squares_round([AWAY], RING)  # the squares round laid as usual
    assert s.snapshot()["standby"] == {"state": WAITING, "can": True, "left": 0}
    assert s.status().endswith(
        " | pause waiting: X-Plane has no scenery of its own round the aircraft"
    )
    s.plan(away())
    assert sum("the pause waits" in line for line in said) == 1  # said once
    s.set_covered({(46, 5)})  # the pilot's own tile there
    s.plan(away())
    assert s.standby == FINISHING and s.names.target == set()
    assert any("X-Plane has its own scenery all round the aircraft" in line for line in said)
    finished(s, away)
    s.set_covered(set())
    s.plan(away())
    assert s.standby == WAITING and s.plan(away())  # paused, then waiting: planned again


def test_the_pause_waits_as_far_as_live_keeps_its_squares(tmp_path: Path) -> None:
    """Waiting from the ring Live lays round X-Plane's window, until none is left as far as Live
    keeps its squares: a hold over the edge of a square, its window moving to and fro, never flips
    it; flown away, it pauses."""
    s = streamer(tmp_path)
    s._xplane_has = EVERYWHERE - {(46, 5)}
    s.begin_standby()
    for lon in (2.3, 2.2, 2.3, 2.2, 2.3, 2.2):  # (46, 5) in the ring, then out of it, then in
        s.plan(cruise(46.5, lon))
        assert s.standby == WAITING, lon
    s.plan(cruise(46.5, 0.0))  # (46, 5) beyond what Live keeps, none of Live's ground held there
    assert s.standby == PAUSED


def test_the_pause_waits_for_a_square_x_plane_holds_with_no_ground(tmp_path: Path) -> None:
    """A square of X-Plane's window, not loaded yet, where neither X-Plane nor Live's DSF in the
    pack gives any ground: the pause waits until Live's DSF is there."""
    s = streamer(tmp_path)
    s._xplane_has = EVERYWHERE - {(46, 5)}
    s.begin_standby()
    east = cruise(46.21, 3.3)  # (46, 5) in X-Plane's window
    s.plan(east)
    assert s.standby == WAITING and (46, 5) in s.names.target
    dsf = s.pack_dir / dsf_rel_path(46, 5)
    dsf.parent.mkdir(parents=True, exist_ok=True)
    dsf.write_bytes(b"laid")
    s.plan(east)
    assert s.standby == FINISHING


def test_the_pause_waits_while_x_plane_s_squares_are_not_known(tmp_path: Path) -> None:
    """X-Plane's own squares not read yet, or not readable: the pause waits wherever Live lays its
    ground, the failure said in the log."""
    said: list[str] = []
    s = streamer(tmp_path, said.append)
    s._xplane_has = frozenset()  # not read yet
    s.begin_standby()
    s.plan(cruise())
    assert s.standby == WAITING

    def fails():
        raise OSError("no Global Scenery")

    s._xplane_squares = fails
    s._read_xplane_squares()
    assert not s._xplane_has and any("could not be read" in line for line in said)
    s.plan(cruise())
    assert s.standby == WAITING


# --- through the loop, the plugin played by the test ---------------------------------------------


class Asked:
    """The window's Pause (True) or Resume (False), handed to run() once."""

    def __init__(self):
        self.wanted = None
        self.lock = threading.Lock()

    def ask(self, on: bool):
        with self.lock:
            self.wanted = on

    def __call__(self):
        with self.lock:
            wanted, self.wanted = self.wanted, None
        return wanted


@unittest.skipIf(Image is None, "needs numpy, Pillow and ispc_texcomp")
class StandbyRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        pack = root / "stream_pack"
        source = make_source(root, tile=(45, 6), textures=NAMES)
        set_up(source, pack, log=lambda _: None, zooms=Zooms(16, 18))
        self.cache = ChunkCache(root / "c.sqlite")
        self.port = free_port()
        self.gate = Gate(root / "X-Plane 12", lambda icao: None, port=self.port)
        self.to = parse_texture_name(f"{NAMES[0]}.dds").center
        self.xp = Cruise((self.to[0] - 0.4, self.to[1]))  # in flight, 45 km south of it
        self.log: list[str] = []
        self.streamer = Streamer(
            pack,
            self.cache,
            FakeDownloader,
            workers=2,
            xplane=self.xp,
            log=self.log.append,
            xplane_squares=lambda: EVERYWHERE,
        )
        self.stop = threading.Event()
        self.jump, self.standby = Once(), Asked()
        self.departure: list[tuple[float, float, str]] = []
        patch = mock.patch.object(streamer_module, "PLAN_EVERY_S", 0.2)
        patch.start()
        self.addCleanup(patch.stop)
        self.thread = threading.Thread(
            target=run,
            daemon=True,
            kwargs=dict(
                streamer=self.streamer,
                xp=self.xp,
                gate=self.gate,
                should_stop=self.stop.is_set,
                log=self.log.append,
                jump=self.jump,
                standby=self.standby,
                departure=lambda: self.departure.pop() if self.departure else None,
            ),
        )
        self.thread.start()

    def tearDown(self):
        self.stop.set()
        self.thread.join(30)
        self.gate.close()
        self.cache.close()
        self.tmp.cleanup()

    def until(self, test, timeout: float = 30.0) -> None:
        end = time.time() + timeout
        while not test():
            self.assertLess(time.time(), end, "\n".join(self.log[-20:]))
            time.sleep(0.05)

    def asked(self, p, line: bytes) -> tuple[str, str]:
        """Live's answer to an ASK, and its word on X-Plane's menu that comes with it."""
        p.send(line)
        said = p.recv(200).decode()
        return said, p.recv(200).decode()

    def test_paused_through_the_loop_resumed_then_ended_by_a_new_start(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as p:
            p.connect(("127.0.0.1", self.port))
            p.settimeout(5)
            self.until(lambda: self.streamer.flying)
            self.until(lambda: (46, 2) in self.streamer.names.done)  # NAMES' square laid
            self.assertEqual(self.asked(p, CAN)[1], "LIVE1 MENU minutes")
            self.standby.ask(True)
            self.until(lambda: self.streamer.standby == PAUSED)
            self.assertTrue(self.streamer.built)  # what X-Plane will read there, built first
            self.assertEqual(self.streamer.queue, {})
            # X-Plane's Plugins menu greyed, a jump refused as the window's
            self.assertEqual(self.asked(p, CAN)[1], "LIVE1 MENU")
            self.assertEqual(self.streamer.jump_can, {"ok": False, "why": "standby"})
            self.jump.ask("minutes", 5.0)
            time.sleep(0.3)
            said, _ = self.asked(p, CAN)
            self.assertFalse(said.startswith("LIVE1 JUMP"), said)
            self.assertEqual(self.streamer.jump, {"state": "refused", "code": "standby"})
            # Resume in the window: the squares ahead laid again
            self.standby.ask(False)
            self.until(lambda: self.streamer.standby is None)
            self.until(lambda: self.streamer.names.target != set())
            self.assertTrue(any("Live resumes (Resume, in Live's window)" in x for x in self.log))
            # paused again, then the window's Prepare: the start as any start, the pause over
            self.standby.ask(True)
            self.until(lambda: self.streamer.standby == PAUSED)
            self.departure.append((self.to[0], self.to[1], "LFXX"))
            self.until(lambda: self.streamer.standby is None)
            self.assertTrue(any("Live resumes (a new start at LFXX)" in x for x in self.log))
