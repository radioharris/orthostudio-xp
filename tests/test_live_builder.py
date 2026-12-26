# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The builder never keeps a texture X-Plane may be showing behind others: urgent textures are taken
even when the builder holds all it may of textures that cannot be encoded yet (the computer very
short of memory), and a texture taken far away is encoded as urgent once the planner says it is.
While X-Plane loads scenery in flight it works only on what X-Plane reads."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from live_helpers import FakeDownloader, Image, make_source, set_up
from orthostudio.live import machine
from orthostudio.live import streamer as streamer_module
from orthostudio.live.cache import ChunkCache
from orthostudio.live.streamer import Streamer

pytestmark = pytest.mark.skipif(Image is None, reason="needs the project's imaging libraries")

ROW = tuple(f"23296_{33152 + 16 * k}_BI16" for k in range(8))
LEVEL = 1  # 2048 px: 64 pieces a texture


def flying_short_of_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Streamer:
    """A streamer in flight on a computer very short of memory: textures X-Plane does not read yet
    may not be encoded, and the builder holds at most two textures' pieces."""
    monkeypatch.setattr(streamer_module, "HELD_PIECES", 100)
    pack = tmp_path / "pack"
    set_up(make_source(tmp_path, tile=(46, 2), textures=ROW), pack, log=lambda _: None)
    s = Streamer(
        pack,
        ChunkCache(tmp_path / "c.sqlite"),
        FakeDownloader,
        workers=2,
        flight_encodes=1,
        log=lambda _: None,
    )
    s.flying = True
    s._memory_pressure = lambda: machine.VERY_SHORT
    return s


def wait_for(test, timeout: float = 20.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if test():
            return True
        time.sleep(0.02)
    return False


def test_an_urgent_texture_passes_a_full_builder(tmp_path: Path, monkeypatch) -> None:
    s = flying_short_of_memory(tmp_path, monkeypatch)
    with s.lock:
        s.queue = {f"{n}.dds": (50.0 + k, LEVEL) for k, n in enumerate(ROW[:6])}
    s.start()
    try:
        assert wait_for(lambda: s.ready_now >= 1)  # their photos in, none may be encoded
        time.sleep(0.3)
        assert s.built == {} and s.ready_now <= 2  # the builder full: no more of them taken
        urgent = f"{ROW[7]}.dds"
        with s.lock:
            s.queue[urgent] = (-1.0, LEVEL)  # X-Plane is about to show it
        assert wait_for(lambda: urgent in s.built)
        assert list(s.built) == [urgent]  # the others still wait for memory
    finally:
        s.close()
        s.cache.close()


def test_only_what_x_plane_shows_while_its_workers_are_all_busy(
    tmp_path: Path, monkeypatch
) -> None:
    """X-Plane's background workers all busy (Streamer.x_plane_pool): nothing ahead of time is
    even taken, what X-Plane shows is built; the rest once they are free again (2026-10-01)."""
    s = flying_short_of_memory(tmp_path, monkeypatch)
    s._memory_pressure = lambda: machine.NORMAL
    s._busy_since = time.monotonic()  # X-Plane's workers all busy all along
    ahead, shown = f"{ROW[0]}.dds", f"{ROW[1]}.dds"
    with s.lock:
        s.queue = {ahead: (30.0, LEVEL), shown: (-1.0, LEVEL)}
    s.start()
    try:
        assert wait_for(lambda: shown in s.built)
        time.sleep(0.3)
        with s.lock:
            assert ahead not in s.built and ahead in s.queue
        s._busy_since = None  # X-Plane's workers free again
        assert wait_for(lambda: ahead in s.built)
    finally:
        s.close()
        s.cache.close()


def test_a_texture_become_urgent_is_encoded_as_urgent(tmp_path: Path, monkeypatch) -> None:
    s = flying_short_of_memory(tmp_path, monkeypatch)
    name = f"{ROW[0]}.dds"
    with s.lock:
        s.queue = {name: (40.0, LEVEL)}  # taken while far away
    s.start()
    try:
        assert wait_for(lambda: s.ready_now == 1)
        time.sleep(0.2)
        assert name not in s.built
        with s.lock:  # the planner's next pass: X-Plane reads it now
            s.in_flight[name] = (-2.0, LEVEL)
        assert wait_for(lambda: name in s.built)
    finally:
        s.close()
        s.cache.close()


def test_only_what_x_plane_reads_is_built_while_it_loads(tmp_path: Path, monkeypatch) -> None:
    """X-Plane loading scenery: what it reads already is downloaded and built, the rest waits for
    the load's end."""
    s = flying_short_of_memory(tmp_path, monkeypatch)
    s._memory_pressure = lambda: machine.NORMAL
    s.load_until = time.monotonic() + 3600  # X-Plane loads scenery all along
    shown, ahead = f"{ROW[0]}.dds", f"{ROW[1]}.dds"
    with s.lock:
        s.queue = {shown: (-1.0, LEVEL), ahead: (50.0, LEVEL)}  # beyond PAUSE_AHEAD_KM
    s.start()
    try:
        assert wait_for(lambda: shown in s.built)
        time.sleep(0.3)
        assert ahead not in s.built
        s.load_until = 0.0  # the load over
        assert wait_for(lambda: ahead in s.built)
    finally:
        s.close()
        s.cache.close()


class AskedOnly:
    """Answers nothing: each piece asked, with the urgency it was asked with."""

    def __init__(self, on_piece):
        self.on_piece, self.asked = on_piece, []
        self.downloaded = self.bytes = self.failed = 0

    def submit(self, key, priority):
        self.asked.append((key, priority))

    def close(self):
        pass


def test_pieces_asked_far_are_asked_again_once_x_plane_reads_their_texture(
    tmp_path: Path, monkeypatch
) -> None:
    """Textures taken far, their pieces asked as such and filling the window, then one read by
    X-Plane during a load: its pieces are asked again at its urgency, and the window, counting only
    the pieces that may come, takes the next texture X-Plane reads."""
    monkeypatch.setattr(streamer_module, "WINDOW_PIECES", 128)  # two textures' pieces fill it
    pack = tmp_path / "pack"
    set_up(make_source(tmp_path, tile=(46, 2), textures=ROW), pack, log=lambda _: None)
    s = Streamer(
        pack,
        ChunkCache(tmp_path / "c.sqlite"),
        AskedOnly,
        workers=2,
        flight_encodes=1,
        log=lambda _: None,
    )
    s.flying = True
    s._memory_pressure = lambda: machine.NORMAL
    far, farther, shown = (f"{n}.dds" for n in ROW[:3])
    with s.lock:
        s.queue = {far: (50.0, LEVEL), farther: (60.0, LEVEL)}  # ahead of the aircraft
    s.start()
    try:
        assert wait_for(lambda: len(getattr(s.downloader, "asked", ())) == 128)
        s.load_until = time.monotonic() + 3600  # X-Plane's load begins
        with s.lock:
            s.in_flight[far] = (-1.0, LEVEL)  # the aircraft reaches it: X-Plane reads it now
            s.queue[shown] = (-1.0, LEVEL)  # and the next one
        assert wait_for(lambda: len(s.downloader.asked) == 256)
        urgent = {k for k, u in s.downloader.asked[128:] if u == -1.0}
        assert len(urgent) == 128  # far's pieces again, and shown's
        time.sleep(0.3)
        assert len(s.downloader.asked) == 256  # asked once more, not again each pass
    finally:
        s.close()
        s.cache.close()


def test_the_pause_lets_through_what_x_plane_reads_within_a_minute(tmp_path: Path) -> None:
    """While Live works only on what X-Plane reads (its load, its busy workers), a texture X-Plane
    reads within PAUSE_AHEAD_KM goes on too, its pieces asked; one farther waits."""
    pack = tmp_path / "pack"
    set_up(make_source(tmp_path, tile=(46, 2), textures=ROW), pack, log=lambda _: None)
    s = Streamer(pack, ChunkCache(tmp_path / "c.sqlite"), FakeDownloader, log=lambda _: None)
    s.flying = True
    ahead = streamer_module.PAUSE_AHEAD_KM
    near, soon, far = (f"{n}.dds" for n in ROW[:3])
    try:
        assert not s.holds(ahead + 5)  # no pause: nothing waits
        s.load_until = time.monotonic() + 3600  # X-Plane loads scenery
        assert s.holds(ahead + 5) and not s.holds(ahead - 5) and not s.holds(-1.0)
        with s.lock:
            s.queue = {near: (-1.0, LEVEL), soon: (ahead - 5, LEVEL), far: (ahead + 5, LEVEL)}
        taken = [n for n, _, _ in s.take_batch(10_000, ahead)]
        assert taken == [near, soon] and list(s.queue) == [far]
    finally:
        s.cache.close()


def test_what_x_plane_reads_now_takes_every_encoder(tmp_path: Path) -> None:
    """In flight four textures at once (here one), but those X-Plane reads now take every encoder
    there is; one at a time, the computer short of memory."""
    from types import SimpleNamespace as Job

    pack = tmp_path / "pack"
    set_up(make_source(tmp_path, tile=(46, 2), textures=ROW), pack, log=lambda _: None)
    s = Streamer(
        pack,
        ChunkCache(tmp_path / "c.sqlite"),
        FakeDownloader,
        workers=3,
        flight_encodes=1,
        log=lambda _: None,
    )
    s.flying = True
    s._memory_pressure = lambda: machine.NORMAL
    ahead = [Job(name=f"a{k}", urgency=40.0 + k, level=LEVEL) for k in range(3)]
    now = [Job(name=f"n{k}", urgency=-1.0 - k, level=LEVEL) for k in range(4)]

    def busy(now_: int = 0, ahead_: int = 0, sharp_now: int = 0) -> list:
        """Jobs being encoded: read now, farther, 8192 px read now."""
        return (
            [Job(read_now=True, level=LEVEL)] * now_
            + [Job(read_now=False, level=LEVEL)] * ahead_
            + [Job(read_now=True, level=-1)] * sharp_now
        )

    names = lambda jobs: [j.name for j in jobs]  # noqa: E731
    try:
        assert names(s.choose_encodes(ahead)) == ["a0"]  # the flight's one
        assert s.choose_encodes(ahead, busy(ahead_=1)) == []
        assert names(s.choose_encodes(now + ahead)) == ["n3", "n2", "n1"]  # all
        assert names(s.choose_encodes(now + ahead, busy(now_=2))) == ["n3"]
        # a farther one being encoded takes no encoder from those read now
        assert names(s.choose_encodes(now + ahead, busy(ahead_=1))) == ["n3", "n2", "n1"]
        # none read now waiting: a farther one beside them
        assert names(s.choose_encodes(now[:1] + ahead)) == ["n0", "a0"]
        assert names(s.choose_encodes(now, skip={"n3"})) == ["n2", "n1", "n0"]
        # 8192 px levels read now in their own pool (one here): beside those read now, never in
        # their place; those waiting for it, however many and however urgent, hold no place
        sharp = [Job(name=f"s{k}", urgency=-9.0 - k, level=-1) for k in range(20)]
        s.sharp_builds = 1
        assert names(s.choose_encodes(sharp + now)) == ["s19", "n3", "n2", "n1"]
        assert names(s.choose_encodes(sharp + now, busy(sharp_now=1))) == ["n3", "n2", "n1"]
        # every encoder at work on what X-Plane reads now: one read now, less urgent than the
        # 4096 px one waiting, still goes beside it in its own pool
        later = [Job(name="s_later", urgency=-0.5, level=-1)]
        assert names(s.choose_encodes(now + later, busy(now_=3))) == ["s_later"]
        # every place taken, the 8192 px pool too: nothing looked at
        assert s.choose_encodes(now, busy(now_=3, ahead_=1, sharp_now=1)) == []
        s._memory_pressure = lambda: machine.SHORT
        s.pressure = machine.SHORT
        assert len(s.choose_encodes(now)) == 1  # short of memory: one at a time still
        assert s.choose_encodes(now, busy(ahead_=1)) == []  # in all
        assert s.choose_encodes(sharp + now, busy(sharp_now=1)) == []  # an 8192 px one counts
    finally:
        s.cache.close()


def test_live_builds_on_while_another_program_reads_the_photo_cache(tmp_path: Path) -> None:
    """The textures are built all the same, and their pieces are kept once the file is free."""
    pack = tmp_path / "pack"
    set_up(make_source(tmp_path, tile=(46, 2), textures=ROW), pack, log=lambda _: None)
    path, logged = tmp_path / "c.sqlite", []
    cache = ChunkCache(path)
    cache.put_many("other", [((16, x, 0), 1, b"photo") for x in range(2)])
    s = Streamer(pack, cache, FakeDownloader, workers=2, log=logged.append)
    reader = sqlite3.connect(path, isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT x FROM chunks").fetchone()  # the file is held until the commit

    def kept() -> int:  # asked on this connection: the builder's thread uses the cache's own
        return reader.execute(
            "SELECT count(*) FROM chunks WHERE provider = ?", (s.provider,)
        ).fetchone()[0]

    names = {f"{n}.dds" for n in ROW[:2]}
    with s.lock:
        s.queue = {n: (-1.0, LEVEL) for n in names}
    s.start()
    try:
        assert wait_for(lambda: any("locked" in line for line in logged))
        assert wait_for(lambda: names <= set(s.built_copy()))
        assert s.crashed is None and kept() == 0
        reader.execute("COMMIT")
        assert wait_for(lambda: kept() == len(set(s.downloader.asked)))
        assert sum("locked" in line for line in logged) == 1  # said once, not at each try
    finally:
        reader.close()
        s.close()
        cache.close()


def test_live_builds_on_when_the_photo_cache_cannot_be_read(tmp_path: Path) -> None:
    class Unreadable(ChunkCache):
        def _fail(self, *_):
            raise sqlite3.DatabaseError("database disk image is malformed")

        get_many = put_many = size_bytes = evict_oldest = _fail

    pack = tmp_path / "pack"
    set_up(make_source(tmp_path, tile=(46, 2), textures=ROW), pack, log=lambda _: None)
    s = Streamer(
        pack, Unreadable(tmp_path / "c.sqlite"), FakeDownloader, workers=2, log=lambda _: None
    )
    name = f"{ROW[0]}.dds"
    with s.lock:
        s.queue = {name: (-1.0, LEVEL)}
    s.start()
    try:
        assert wait_for(lambda: name in s.built_copy())
        s.close()
        s._cache_size = s.cache_budget + 1  # the cleanup of the cache fails too
        s.evict()
        assert s.crashed is None
    finally:
        s.close()
        s.cache.close()
