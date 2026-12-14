# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""A start X-Plane is held for: the squares' files before their textures, those in batches."""

from __future__ import annotations

import time
from concurrent.futures import Future
from types import SimpleNamespace

from orthostudio.live.evict import tiles_of
from orthostudio.live.geo import parse_texture_name
from orthostudio.live.streamer import (
    FILES_FIRST_S,
    START_BATCH,
    START_BATCH_PIECES,
    Streamer,
    _batches,
    _Job,
    _settle,
)

TEXTURE = "14608_8912_BI16.dds"


def _job(keys: int = 16, name: str = TEXTURE) -> _Job:
    return _Job(name, 0, 0.0, [(0, 0, 0)] * keys, {}, set())


def test_a_start_s_textures_go_in_batches_of_a_few_pieces() -> None:
    """In batches of START_BATCH textures, START_BATCH_PIECES pieces at most: a 4096 px texture
    (256 pieces) alone, the order kept."""
    small = [(_job(16), i) for i in range(START_BATCH + 2)]
    assert [len(g) for g in _batches(small)] == [START_BATCH, 2]
    big = (_job(START_BATCH_PIECES), "big")
    mixed = [small[0], big, small[1]]
    assert [[i for _, i in g] for g in _batches(mixed)] == [[0], ["big"], [1]]
    assert list(_batches([])) == []


def test_each_texture_of_a_batch_gets_its_own_result() -> None:
    """Each texture's own result, one failing never the others; a batch lost, each fails."""
    whole, each = Future(), [Future(), Future()]
    whole.set_result([(True, "built"), (False, "OSError: disk full")])
    _settle(whole, each)
    assert each[0].result() == "built"
    assert isinstance(each[1].exception(), RuntimeError)
    assert "disk full" in str(each[1].exception())
    lost, each = Future(), [Future(), Future()]
    lost.set_exception(OSError("the process died"))
    _settle(lost, each)
    assert all("the process died" in str(f.exception()) for f in each)


def test_a_held_start_s_texture_waits_for_its_square_s_files_a_while_at_most() -> None:
    """X-Plane held, a texture waits for its square's files before it is encoded (its water
    photo's place there), FILES_FIRST_S at most; never one built before, nor in flight, nor
    without soft banks on X-Plane's mesh (no water photo to make with it)."""
    awaited = {"on": True}
    s = SimpleNamespace(
        start_held=True,
        names=SimpleNamespace(awaits_files=lambda squares: awaited["on"] and bool(squares)),
        built={},
        xplane_mesh=SimpleNamespace(masks=object()),
    )
    job = _job()
    assert Streamer._files_first(s, job)
    assert job.squares == frozenset(tiles_of(parse_texture_name(TEXTURE)))
    job.held_since = time.monotonic() - FILES_FIRST_S - 1.0
    assert not Streamer._files_first(s, job)  # waited long enough
    assert Streamer._files_first(s, _job())
    awaited["on"] = False
    assert not Streamer._files_first(s, _job())  # its square's files made
    awaited["on"] = True
    s.built = {TEXTURE: 0}
    assert not Streamer._files_first(s, _job())  # built before: its file there
    s.built, s.start_held = {}, False
    assert not Streamer._files_first(s, _job())  # in flight
    s.start_held, s.xplane_mesh.masks = True, None
    assert not Streamer._files_first(s, _job())  # sharp shores


def test_a_start_shows_its_squares_grounds_first_then_its_textures_counting_down() -> None:
    """X-Plane's mesh made on this computer: its textures known square by square as their ground
    is made, the start shows those squares first, then its textures, all known, counting down;
    the bar's first GROUND_SHARE goes with the grounds, never back."""
    from orthostudio.live.streamer import GROUND_SHARE, Arrival, start_count

    state = {"grounds": 30, "left": 2000}
    s = SimpleNamespace(
        night=None,
        urgent_left=lambda: state["left"],
        stalled_s=lambda: 0.0,
        squares_left=lambda *points: 12,
        grounds_left=lambda *points: state["grounds"],
        urgent_building=lambda: 5,
    )
    arrival = Arrival(68.25, -133.9, "start", "click", time.time())
    first = start_count(s, arrival, time.time(), fresh=True)
    assert (first["left"], first["squares"]) == (0, 30)
    state["grounds"] = 12
    second = start_count(s, arrival, time.time(), fresh=True)
    assert second["squares"] == 12 and 0 < second["progress"] < GROUND_SHARE
    state["grounds"], state["left"] = 0, 5800
    third = start_count(s, arrival, time.time(), fresh=True)
    assert (third["left"], third["squares"]) == (5800, 12)
    assert third["progress"] == GROUND_SHARE  # never back, the textures' share begun
    state["left"] = 2900
    assert (
        start_count(s, arrival, time.time(), fresh=True)["progress"]
        == GROUND_SHARE + (1 - GROUND_SHARE) * 0.5
    )


def test_a_jump_shows_no_squares_preparing_their_ground() -> None:
    """The squares' grounds come first at a start the plugin holds X-Plane for alone: a jump or
    a flight counts its textures only."""
    names = SimpleNamespace(crashed=None, waiting=lambda squares, **kw: set(squares))
    s = SimpleNamespace(
        names=names,
        start_held=False,
        xplane_mesh=SimpleNamespace(grounds_left=lambda squares: len(squares)),
    )
    assert Streamer.grounds_left(s, (68.25, -133.9)) == 0
    s.start_held = True
    assert Streamer.grounds_left(s, (68.25, -133.9)) == 30  # its window and the ring round it
