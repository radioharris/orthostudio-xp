# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The files of the squares round the aircraft (orthostudio.live.names): made as X-Plane comes,
taken away behind it, the textures built and those the streamer holds kept, a neutral texture's
copies past the names a file may have, and a start X-Plane waits for until they are made."""

from __future__ import annotations

import errno
import os
import time
from pathlib import Path
from unittest import mock

import pytest

from live_helpers import (
    NAMES,
    FakeDownloader,
    fake_dsf,
    live_names,
    make_source,
    put,
    set_up,
    square_of,
    textures,
)
from orthostudio.live import names as names_module
from orthostudio.live.cache import ChunkCache
from orthostudio.live.geo import dsf_rel_path
from orthostudio.live.names import (
    KEEP,
    OTHER,
    RING,
    TERRAIN_LISTS,
    WAIT_GIVE_UP_S,
    Names,
    NeutralPool,
    RegionTextures,
    SquareError,
    TerLines,
    one_region,
    region_list_file,
    squares_round,
)
from orthostudio.live.region import neutral_file, sources_of_pack
from orthostudio.live.streamer import PAUSED, Arrival, Fix, Streamer, start_count

# ZL16 textures in a row eastwards from NAMES[0]: ROW[10] lies on the squares (46, 2) and (46, 3)
ROW = tuple(f"23296_{33152 + 16 * k}_BI16" for k in range(12))
HERE, EAST = (46, 2), (46, 3)
# every square of these tests in X-Plane's own scenery: Live's pause holds (Streamer._bare_near)
EVERYWHERE = frozenset((lat, lon) for lat in range(40, 52) for lon in range(-5, 15))


def quiet(_: str) -> None:
    pass


def region(root: Path, textures=ROW) -> Path:
    pack = root / "pack"
    set_up(make_source(root, tile=(46, 2), textures=textures), pack, log=quiet)
    return pack


def files_of(pack: Path, name: str) -> list[Path]:
    return [
        pack / "terrain" / f"{name}.ter",
        pack / "terrain" / f"{name}_water_overlay.ter",
        pack / "textures" / f"{name}.dds",
    ]


def test_a_square_made_then_taken_away(tmp_path: Path) -> None:
    pack = region(tmp_path)
    names = live_names(pack)
    assert list((pack / "terrain").iterdir()) == []  # nothing before X-Plane comes
    placed, named = names.make(HERE)
    assert (placed, named) == (2 * 11 + 1, 11)  # two .ter files and a name each, its DSF last
    for name in ROW[:11]:
        assert all(f.exists() for f in files_of(pack, name))
        assert os.path.samefile(pack / "textures" / f"{name}.dds", pack / neutral_file(0))
    assert not (pack / "terrain" / f"{ROW[11]}.ter").exists()  # the next square's
    assert names.make(HERE) == (0, 0)  # made once
    names.done.add(HERE)
    assert names.take_away(HERE) == 1 + 3 * 11  # its DSF first
    assert not (pack / "Earth nav data" / "+40+000" / "+46+002.dsf").exists()
    for name in ROW:
        assert not any(f.exists() for f in files_of(pack, name))
    assert (pack / "textures" / "water_transition.png").exists()  # shared by every square
    assert (pack / neutral_file(0)).exists()


def test_a_ground_never_goes_in_naming_a_terrain_file_not_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever Live knows of a square's textures, its DSF goes into the pack only once every
    terrain file it names is there (X-Plane's library's aside): known with some left out (its list
    unread, 2026-12-10), the square's files fail and are tried again, X-Plane showing its own
    scenery there alone, never Live's whole pack set aside; known whole, it is made."""
    pack = region(tmp_path)
    names = live_names(pack)
    ground = pack / dsf_rel_path(*HERE)
    known = names.textures_on
    monkeypatch.setattr(names, "textures_on", lambda square: known(square)[:3])
    with pytest.raises(SquareError, match="terrain files it names not there"):
        names.make(HERE)
    assert not ground.exists()
    monkeypatch.setattr(names, "textures_on", known)
    names.make(HERE)
    assert ground.is_file()


def test_a_ground_that_cannot_be_read_is_never_placed_and_one_placed_is_left(
    tmp_path: Path,
) -> None:
    """A ground whose DSF cannot be read is an error of its square, never placed; one in the pack
    already is left as it is, X-Plane perhaps holding it."""
    from orthostudio.live.names import run_ops

    pack = tmp_path / "pack"
    (pack / "terrain").mkdir(parents=True)
    ground, gone = pack / dsf_rel_path(*HERE), tmp_path / "gone.dsf"
    assert run_ops(str(pack), [("place", str(gone), str(ground), True)])["errors"]
    assert not ground.exists()
    put(pack, HERE, fake_dsf(["terrain/a.ter"]))
    assert not run_ops(str(pack), [("place", str(gone), str(ground), True)])["errors"]


def test_a_texture_on_the_edge_of_a_dsf_that_stays_keeps_its_files(tmp_path: Path) -> None:
    """A texture on the edge of a square whose DSF is in the pack keeps its files when the square
    beside it goes, though the first is no longer wanted (its own taking away refused, a file held
    open on Windows): that DSF names it; nor is a texture built there given back to the neutral one
    (``Names.holds``, the one rule of both)."""
    pack = region(tmp_path)
    names = live_names(pack)
    for square in (HERE, EAST):
        names.make(square)  # neither wanted any more, HERE's DSF still in the pack
    names.take_away(EAST)
    assert all(f.exists() for f in files_of(pack, ROW[10]))  # on HERE's edge too
    assert not any(f.exists() for f in files_of(pack, ROW[11]))
    assert names.holds(f"{ROW[10]}.dds") and not names.holds(f"{ROW[11]}.dds")


def test_what_the_streamer_holds_stays(tmp_path: Path) -> None:
    """A texture built, queued or building keeps its file: only the neutral names go."""
    pack = region(tmp_path)
    held = f"{ROW[0]}.dds"
    names = live_names(pack, busy=lambda name: name == held)
    names.make(HERE)
    built = pack / "textures" / held
    built.unlink()
    built.write_bytes(b"built")
    names.take_away(HERE)
    assert built.read_bytes() == b"built"
    assert not (pack / "terrain" / f"{ROW[0]}.ter").exists()
    assert not (pack / "textures" / f"{ROW[1]}.dds").exists()


def test_a_texture_on_two_squares_stays_while_one_is_made(tmp_path: Path) -> None:
    pack = region(tmp_path)
    names = live_names(pack)
    for square in (HERE, EAST):
        names.make(square)
        names.done.add(square)
    names.take_away(EAST)
    names.done.discard(EAST)
    assert all(f.exists() for f in files_of(pack, ROW[10]))  # on HERE too, still made
    assert not any(f.exists() for f in files_of(pack, ROW[11]))
    names.take_away(HERE)
    assert not any(f.exists() for f in files_of(pack, ROW[10]))


def test_a_texture_built_whose_file_is_gone_is_built_again(tmp_path: Path) -> None:
    pack = region(tmp_path, textures=NAMES)
    forgotten: list[str] = []
    names = live_names(pack, forget=forgotten.append)
    names.make(square_of(NAMES[0]))
    assert sorted(forgotten) == sorted(f"{n}.dds" for n in NAMES)  # each asked about, once


def test_a_texture_the_builder_wrote_as_its_name_was_made_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At a start the squares' names are made while the first textures are built: a texture the
    builder wrote over its name just made is its own, kept (168 good ones were built twice, Norway,
    2026-09-30); one whose name still leads to the neutral texture was gone, built again."""
    s = streamer(tmp_path)
    written, gone = f"{ROW[0]}.dds", f"{ROW[1]}.dds"
    s.built[written] = s.built[gone] = 4
    real_link = NeutralPool.link

    def builder_writes_right_after(pool, top, dst):
        made = real_link(pool, top, dst)
        if made and dst.name == written:  # the builder's rename, just after the name was made
            tmp = dst.with_name(".live-tmp-built")
            tmp.write_bytes(b"built")
            os.replace(tmp, dst)
        return made

    monkeypatch.setattr(NeutralPool, "link", builder_writes_right_after)
    s.names.make(HERE)
    assert s.built.get(written) == 4 and gone not in s.built
    assert (s.pack_dir / "textures" / written).read_bytes() == b"built"
    assert s.names.leads_to_neutral(gone) and not s.names.leads_to_neutral(written)


def test_a_texture_taken_by_the_builder_has_a_name_before_its_terrain(tmp_path: Path) -> None:
    """A texture the builder has taken but not written yet when its square's files are made gets
    the neutral texture's name too, before the .ter files that name it; the builder's file then
    takes its place. Without it, X-Plane loading the square in between found .ter files naming no
    file and stopped (issue 28: at 490 kt some 900 textures taken waited for their encoding while
    X-Plane loaded scenery)."""
    s = streamer(tmp_path)
    taken = f"{ROW[0]}.dds"
    s.in_flight[taken] = (1.0, 4)
    s.names.make(HERE)
    texture = s.pack_dir / "textures" / taken
    assert (s.pack_dir / "terrain" / f"{ROW[0]}.ter").exists()
    assert texture.exists() and s.names.leads_to_neutral(taken)
    tmp = texture.with_name(".live-tmp-built")  # the builder's rename, once encoded
    tmp.write_bytes(b"built")
    os.replace(tmp, texture)
    assert texture.read_bytes() == b"built" and not s.names.leads_to_neutral(taken)
    assert (s.pack_dir / neutral_file(0)).read_bytes() != b"built"  # the neutral one untouched


def test_the_neutral_texture_gets_copies_past_the_names_a_file_may_have(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NTFS takes 1,023 names a file: past them, a copy of the neutral texture takes the next ones
    (here 3 a file)."""
    pack = region(tmp_path)
    real_link = os.link

    def few_names(src, dst, *args, **kwargs):
        if os.stat(src).st_nlink >= 3:
            raise OSError(errno.EMLINK, "Too many links", str(dst))
        real_link(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "link", few_names)
    live_names(pack).make(HERE)
    neutral = (pack / neutral_file(0)).read_bytes()
    copies = sorted((pack / "_live").glob("neutral*.dds"))
    assert len(copies) == 1 + 11 // 2  # the neutral texture and its copies, two names each
    for copy in copies:
        assert copy.read_bytes() == neutral and os.stat(copy).st_nlink <= 3
    for name in ROW[:11]:
        assert (pack / "textures" / f"{name}.dds").read_bytes() == neutral


def test_a_name_made_neutral_again(tmp_path: Path) -> None:
    pack = region(tmp_path, textures=NAMES)
    path = pack / "textures" / f"{NAMES[0]}.dds"
    path.write_bytes(b"built")
    NeutralPool(pack).replace(0, path)
    assert os.path.samefile(path, pack / neutral_file(0))


def until(test, timeout: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout
    while not test() and time.monotonic() < deadline:
        time.sleep(0.02)
    return test()


def test_the_thread_makes_the_window_and_takes_away_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Flown away, a square loses its DSF at once and its other files FILES_AFTER_S later."""
    monkeypatch.setattr(names_module, "FILES_AFTER_S", 1.0)
    pack = region(tmp_path)
    names = live_names(pack)
    names.start()
    try:
        names.want({HERE}, {HERE}, (46.5, 2.5))
        assert names.wait_ready({HERE}, 10.0)
        dsf, texture = pack / dsf_rel_path(*HERE), pack / "textures" / f"{ROW[0]}.dds"
        assert dsf.exists() and texture.exists()
        names.want({EAST}, {EAST}, (46.5, 3.5))  # the aircraft flew east
        assert names.wait_ready({EAST}, 10.0)
        assert until(lambda: not dsf.exists())
        assert texture.exists() and names.released == 0  # its files a while on
        assert until(lambda: names.released == 1)
        assert not texture.exists()
        assert (pack / "textures" / f"{ROW[10]}.dds").exists()  # on EAST too
        assert names.made == 2
    finally:
        names.close()


def test_a_square_wanted_again_before_its_files_go_gets_its_dsf_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Back before its files went, a square gets its DSF again, nothing else to make."""
    monkeypatch.setattr(names_module, "FILES_AFTER_S", 60.0)
    pack = region(tmp_path)
    names = live_names(pack)
    names.start()
    try:
        names.want({HERE}, {HERE}, (46.5, 2.5))
        assert names.wait_ready({HERE}, 10.0)
        dsf = pack / dsf_rel_path(*HERE)
        names.want({EAST}, {EAST}, (46.5, 3.5))
        assert until(lambda: not dsf.exists())
        names.want({HERE}, {HERE}, (46.5, 2.5))  # back
        assert names.wait_ready({HERE}, 10.0) and dsf.exists()
        assert HERE not in names.leaving and names.released == 0
    finally:
        names.close()


def test_a_square_wanted_again_while_the_one_before_it_goes_keeps_its_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wanted again while the squares before it in the same take-away lose their files, a square
    keeps its own, still made."""
    monkeypatch.setattr(names_module, "FILES_AFTER_S", 60.0)
    pack = region(tmp_path)
    names = live_names(pack)
    taken: list = []
    take_ground = names.take_ground

    def taking(square):  # the farthest goes first: the other wanted again meanwhile
        taken.append(square)
        names.want({EAST}, {EAST}, (46.5, 3.5))
        take_ground(square)

    names.take_ground = taking
    names.start()
    try:
        names.want({HERE, EAST}, {HERE, EAST}, (46.5, 2.5))
        assert names.wait_ready({HERE, EAST}, 10.0)
        names.want(set(), {(48, 9)}, (48.5, 9.5))  # both out of keep, HERE the farther
        assert until(lambda: not (pack / dsf_rel_path(*HERE)).exists())
        time.sleep(0.3)
        assert taken == [HERE] and EAST in names.done
        assert (pack / dsf_rel_path(*EAST)).exists()
    finally:
        names.close()


def test_nothing_taken_away_while_xplane_loads_scenery(tmp_path: Path) -> None:
    pack = region(tmp_path)
    names = live_names(pack)
    names.x_plane_may_load = lambda: True
    names.start()
    try:
        names.want({HERE}, {HERE}, None)
        assert names.wait_ready({HERE}, 10.0)
        names.want({EAST}, {EAST}, None)
        assert names.wait_ready({EAST}, 10.0)  # made even so: X-Plane will read them
        time.sleep(0.3)
        assert (pack / dsf_rel_path(*HERE)).exists()  # taken away later, its DSF first
    finally:
        names.close()


def test_a_file_that_fails_is_tried_again_and_stops_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file that cannot be made (a full disk, a file held open on Windows) no longer stops the
    squares' files for the whole flight: its square is tried again later, the others are made."""

    pack = region(tmp_path)
    logged: list[str] = []
    names = live_names(pack, log=logged.append)
    real_link, broken = os.link, {"on": True}

    def link(src, dst, *args, **kwargs):
        if broken["on"] and str(dst).endswith(f"{ROW[3]}.dds"):
            raise OSError(errno.EPERM, "Operation not permitted", str(dst))
        real_link(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "link", link)
    monkeypatch.setattr(names_module, "FAIL_RETRY_S", 0.2)
    names.start(own_process=False)
    try:
        names.want({HERE, EAST}, {HERE, EAST}, (46.5, 2.5))
        assert names.wait_ready({EAST}, 10.0)  # the other square made all the same
        assert names.waiting({HERE}) == {HERE} and HERE in names.failing
        assert any("could not all be made" in line for line in logged)
        assert (pack / "textures" / f"{ROW[4]}.dds").exists()  # its other files are there
        broken["on"] = False  # the disk has room again
        assert names.wait_ready({HERE}, 10.0)
        assert HERE not in names.failing and names.crashed is None
    finally:
        names.close()


def test_a_start_is_not_held_for_ever_by_a_failing_square(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The squares a start waits for, counted (sq=): a square made, or failing
    past GIVE_UP_S, counts as made, the log saying so once."""

    pack = region(tmp_path)
    logged: list[str] = []
    names = live_names(pack, log=logged.append)
    names.failing[HERE] = [time.monotonic() - 1.0, time.monotonic() + 60, 1, "EPERM"]
    assert names.waiting({HERE, EAST}) == {HERE, EAST}
    names.done.add(EAST)
    assert names.waiting({HERE, EAST}) == {HERE}
    monkeypatch.setattr(names_module, "GIVE_UP_S", 0.5)  # HERE failing past it
    assert not names.waiting({HERE, EAST})
    assert not names.waiting({HERE, EAST})
    assert sum("X-Plane goes on without the files" in line for line in logged) == 1


def test_a_square_still_being_made_holds_a_start_past_a_failing_one_s_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A square only waiting, its ground being made, no error met, holds a start the plugin
    holds X-Plane for past GIVE_UP_S, up to WAIT_GIVE_UP_S; a failing one goes at GIVE_UP_S."""
    pack = region(tmp_path)
    logged: list[str] = []
    names = live_names(pack, log=logged.append)
    now = time.monotonic()
    names.failing[HERE] = [now - 1.0, now + 1.0, 0, "its ground being made from X-Plane's"]
    names.failing[EAST] = [now - 1.0, now + 60.0, 1, "EPERM"]
    monkeypatch.setattr(names_module, "GIVE_UP_S", 0.5)
    assert names.waiting({HERE, EAST}, say=False) == set()  # not a start held for: GIVE_UP_S
    assert names.waiting({HERE, EAST}, patient=True) == {HERE}  # the window of one held for
    monkeypatch.setattr(names_module, "WAIT_GIVE_UP_S", 0.5)
    assert not names.waiting({HERE, EAST}, patient=True)
    assert sum("X-Plane goes on without the files" in line for line in logged) == 2


def test_a_texture_awaits_files_until_a_square_it_lies_on_has_them(tmp_path: Path) -> None:
    """A texture waits for its files while it lies on a square wanted whose files are not made,
    on none made: its names and its water photo's place come with the first square made."""
    names = live_names(region(tmp_path))
    names.want({HERE, EAST}, {HERE, EAST}, (46.5, 2.5))
    assert names.awaits_files(frozenset({HERE}))
    assert names.awaits_files(frozenset({HERE, EAST}))
    assert not names.awaits_files(frozenset({(10, 10)}))  # on no square wanted
    with names._cond:
        names.done.add(EAST)
        names._seen_made()
    assert names.awaits_files(frozenset({HERE}))
    assert not names.awaits_files(frozenset({HERE, EAST}))  # made with EAST's files
    assert not names.awaits_files(frozenset({EAST}))
    with names._cond:  # HERE waits for a texture being built at its old size: never each other
        names.failing[HERE] = [time.monotonic(), time.monotonic() + 1.0, 0, names_module.BUILDING]
        names._seen_made()
    assert not names.awaits_files(frozenset({HERE}))


def test_a_square_partly_taken_away_is_made_again_when_wanted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A take-away failing half way (a file another program holds on Windows) left its square
    counted made: the aircraft back, X-Plane found its other files gone. Wanted again, it is made
    at once, never held back by its take-away's next try; out of reach, that take-away comes."""
    monkeypatch.setattr(names_module, "FILES_AFTER_S", 0.0)  # its files with its DSF
    pack = region(tmp_path)
    names = live_names(pack)
    held, real_unlink, refused = pack / "terrain" / f"{ROW[3]}.ter", os.unlink, {"on": True}

    def unlink(path, *args, **kwargs):
        if refused["on"] and Path(path) == held:
            raise PermissionError(errno.EACCES, "held by another program", str(path))
        real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink)
    names.start(own_process=False)
    try:
        names.want({HERE}, {HERE}, (46.5, 2.5))
        assert names.wait_ready({HERE}, 10.0)
        names.want({EAST}, {EAST}, (46.5, 3.5))  # flown away: HERE taken away, one file refused
        assert until(lambda: HERE in names.failing_away)
        assert HERE not in names.done and HERE in names.present
        assert names._todo()[1] == []  # its take-away not tried again before its next try
        assert held.exists() and not (pack / "terrain" / f"{ROW[0]}.ter").exists()
        names.want({HERE, EAST}, {HERE, EAST}, (46.5, 2.5))  # back, its next take-away 10 s on
        assert names.wait_ready({HERE}, 5.0)
        assert all(f.exists() for name in ROW[:11] for f in files_of(pack, name))
        assert HERE not in names.failing_away and HERE not in names.failing
        refused["on"] = False
        names.want({EAST}, {EAST}, (46.5, 3.5))  # away again, the file let go
        assert until(lambda: names.released == 1 and HERE not in names.present)
        assert not held.exists()
    finally:
        names.close()


def test_a_texture_built_since_is_never_taken_away(tmp_path: Path) -> None:
    """Taking a square away removes a texture's name only while it leads to the neutral texture:
    one built in the meantime (renamed over it) stays, whatever was decided before."""
    pack = region(tmp_path)
    names = live_names(pack)  # nothing held by the streamer: every name may go
    names.make(HERE)
    names.done.add(HERE)
    built = pack / "textures" / f"{ROW[2]}.dds"
    tmp = built.with_name("built.tmp")
    tmp.write_bytes(b"built for real")
    os.replace(tmp, built)  # as the builder does
    names.take_away(HERE)
    assert built.read_bytes() == b"built for real"
    assert not (pack / "textures" / f"{ROW[1]}.dds").exists()


def test_the_squares_round_a_point() -> None:
    """X-Plane's window, 4 x 3 squares (more by a border), a ring round it made, two kept."""
    window = squares_round([(46.5, 2.5)], 0)
    assert {(46, 1), (46, 2), (46, 3), (46, 4)} <= window and len(window) >= 12
    made, kept = squares_round([(46.5, 2.5)], RING), squares_round([(46.5, 2.5)], KEEP)
    assert window < made < kept
    assert (47, 5) in made and (48, 6) in kept and (48, 6) not in made


# --- each region's textures, kept in a list -------------------------------------------------------


def test_a_regions_textures_are_read_from_its_list_at_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Listing a region's .ter files is a start's longest step where a disk is slow: its list is
    kept and read back, the terrain folder not listed again."""
    pack = region(tmp_path)
    sources, lists = sources_of_pack(pack), tmp_path / "lists"
    first = textures(sources, lists=lists)
    assert first.listed == sources and first.keep_error is None
    assert region_list_file(lists, sources[0]).exists()
    real_scandir = os.scandir

    def no_terrain(path):
        assert Path(path).name != "terrain", "the region's terrain folder listed again"
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", no_terrain)
    again = textures(sources, lists=lists)
    assert again.listed == []
    assert list(again.entries()) == list(first.entries()) and len(again) == len(ROW)
    assert again.others == first.others


def test_a_start_works_out_where_textures_are_only_for_the_squares_it_makes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The world's 3,712,375 textures worked out at every start took 5.4 s of it (the user's Mac,
    2026-10-31): a region's list keeps them by the square of their centre, and a square's are
    worked out the first time the streamer asks for it, then kept."""
    import math

    import orthostudio.live.names as names_module
    from orthostudio.live.names import SquareTextures

    pack = region(tmp_path)
    sources, lists = sources_of_pack(pack), tmp_path / "lists"
    first = textures(sources, lists=lists)  # listed, its list kept
    every = [e for e in first.entries() if (math.floor(e[1]), math.floor(e[2])) == HERE]
    worked_out: list[str] = []
    real = names_module.parse_texture_name

    def counted(name: str):
        worked_out.append(name)
        return real(name)

    monkeypatch.setattr(names_module, "parse_texture_name", counted)
    again = textures(sources, lists=lists)
    assert worked_out == [] and len(again) == len(ROW) and again.zooms == {16}
    squares = SquareTextures(again)
    here = squares.get(HERE)
    assert here == every and len(worked_out) == len(here)
    assert squares.get(HERE) is here and len(worked_out) == len(here)  # kept, not worked out again
    assert squares.get((10, 10)) == ()


def test_a_texture_in_two_regions_counts_once_and_takes_the_first_s_files(tmp_path: Path) -> None:
    """Two regions with the same square: the pack holds the first's DSF there, which names the
    first's files alone; a texture only the second names, no DSF of the pack names: left out."""
    a = make_source(tmp_path / "a", tile=HERE, textures=ROW[:6])
    b = make_source(tmp_path / "b", tile=HERE, textures=ROW[4:8])
    both = textures([a, b], lists=tmp_path / "lists")
    assert len(both) == 8 and both.owner(HERE) == 0
    files = {e.name: (e.masks, e.files) for e in both.entries()}
    assert files[f"{ROW[4]}.dds"] == (0, {1: (0,), 2: (0,)})  # its plain and water overlay .ter
    assert sorted(files) == [f"{name}.dds" for name in ROW[:6]]  # ROW[6:8]: b's alone
    swapped = textures([b, a])
    assert swapped.owner(HERE) == 0 and len(list(swapped.entries())) == 4  # ROW[4:8], b's


def test_a_region_changed_is_listed_again(tmp_path: Path) -> None:
    pack = region(tmp_path, textures=ROW[:3])
    sources, lists = sources_of_pack(pack), tmp_path / "lists"
    textures(sources, lists=lists)
    terrain = sources[0] / "terrain"
    (terrain / f"{ROW[3]}.ter").write_text("A\n800\nTERRAIN\n")
    st = terrain.stat()  # its time moved, whatever the clock's step on this disk
    os.utime(terrain, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
    changed = textures(sources, lists=lists)
    assert changed.listed == sources and len(changed) == 4
    assert textures(sources, lists=lists).listed == []  # kept again, as it is now


def test_a_broken_list_is_made_again_and_one_that_cannot_be_written_stops_nothing(
    tmp_path: Path,
) -> None:
    pack = region(tmp_path)
    sources, lists = sources_of_pack(pack), tmp_path / "lists"
    lists.mkdir()
    region_list_file(lists, sources[0]).write_text('{"version": 1, "folder"')
    broken = textures(sources, lists=lists)
    assert broken.listed == sources and len(broken) == len(ROW)
    assert textures(sources, lists=lists).listed == []
    blocker = tmp_path / "a file"
    blocker.write_text("")
    unkept = textures(sources, lists=blocker)
    assert unkept.listed == sources and unkept.keep_error and len(unkept) == len(ROW)
    assert textures(sources).listed == sources  # no lists given: listed each time


@pytest.mark.parametrize("refused", ["a list", "their folder"])
def test_a_list_that_cannot_be_read_stops_the_listing_never_kept_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refused: str
) -> None:
    """A square's terrain list, or their folder, that cannot be read as its region is listed (e.g.
    a program holding it a moment) stops the listing and the start with it: never a region kept
    without textures, whose DSFs would go in without their terrain files flight after flight; read
    again, whole."""
    source = tmp_path / "z_osxp_eur"
    (source / TERRAIN_LISTS).mkdir(parents=True)
    held = source / TERRAIN_LISTS / "+59+005.txt"
    held.write_text("19024_33744_BI16.ter\n", encoding="ascii")
    lists = tmp_path / "lists"
    if refused == "a list":
        read = Path.read_text

        def read_held(self: Path, *args, **kw) -> str:
            if self == held:
                raise PermissionError(13, "held by another program", str(self))
            return read(self, *args, **kw)

        monkeypatch.setattr(Path, "read_text", read_held)
    else:
        scan = os.scandir

        def scan_held(path, *args):
            if Path(path) == held.parent:
                raise PermissionError(13, "not allowed", str(path))
            return scan(path, *args)

        monkeypatch.setattr(os, "scandir", scan_held)
    with pytest.raises(PermissionError):
        one_region(source, lists)
    assert not region_list_file(lists, source).exists()
    monkeypatch.undo()
    assert one_region(source, lists).squares == {"59,5": {"19024_33744_BI16.dds": 1}}
    assert region_list_file(lists, source).is_file()


def test_a_start_waits_for_the_list_being_made_never_listing_alongside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Live's window lists a region as it opens; a start that comes meanwhile waits for that list
    and reads it, never listing the region a second time."""
    import threading

    import orthostudio.live.names as names_module

    pack = region(tmp_path)
    sources, lists = sources_of_pack(pack), tmp_path / "lists"
    real = names_module._listed
    listing, go_on = threading.Event(), threading.Event()
    listed: list[Path] = []

    def slow(source: Path, work):
        listed.append(source)
        listing.set()
        go_on.wait(5)
        return real(source, work)

    monkeypatch.setattr(names_module, "_listed", slow)
    window = threading.Thread(target=one_region, args=(sources[0], lists))
    window.start()
    assert listing.wait(5)
    got: list[RegionTextures] = []
    start = threading.Thread(target=lambda: got.append(textures(sources, lists=lists)))
    start.start()
    time.sleep(0.2)
    assert start.is_alive()  # waiting for the window's list
    go_on.set()
    window.join(5)
    start.join(5)
    assert listed == sources and got[0].listed == [] and len(got[0]) == len(ROW)


# --- the streamer ---------------------------------------------------------------------------------


def test_the_streamer_keeps_the_regions_lists_and_says_how_long_it_took(tmp_path: Path) -> None:
    pack = region(tmp_path)
    cache, lists = ChunkCache(tmp_path / "c.sqlite"), tmp_path / "lists"
    for said in ("z_ao_test listed from its folder", "read from their lists"):
        s = Streamer(pack, cache, FakeDownloader, log=quiet, region_lists=lists)
        assert s.region_note is not None
        assert s.region_note.startswith(f"the regions' {len(ROW)} textures in ")
        assert s.region_note.endswith(f" s: {said}")


def streamer(tmp_path: Path) -> Streamer:
    pack = region(tmp_path)
    return Streamer(
        pack,
        ChunkCache(tmp_path / "c.sqlite"),
        FakeDownloader,
        log=quiet,
    )


def test_late_counts_what_x_plane_may_show_on_the_squares_it_holds(tmp_path: Path) -> None:
    """« Late » (the snapshot's urgent): the urgent textures, queued or being built, on a square
    X-Plane may hold, never a 256 px level urgent by its distance alone on a square beyond, its
    mesh come after a start; the queue itself unchanged."""
    s = streamer(tmp_path)
    # a mesh on every square, as over a region: the test's one source gives (46, 2) alone, and a
    # square no mesh gives shows X-Plane's own ground (Streamer.shows)
    s.region.owner = lambda square: 0
    near, beyond = "23168_33216_BI16.dds", "23168_33936_BI16.dds"  # squares (46, 2) and (46, 6)
    s._points["aircraft"] = (46.5, 2.5)
    s.queue = {near: (-5.0, 4), beyond: (-80.0, 4), "23168_33232_BI16.dds": (3.0, 2)}
    assert s.snapshot()["urgent"] == 1  # near alone: (46, 6) is beyond X-Plane's window
    assert len(s.queue) == 3 and "late 1 | queue" in s.status()
    s._points["start"] = (46.5, 6.5)  # a start there: its window held too
    assert s.snapshot()["urgent"] == 2
    # a start at Geneva: the 12 squares it waits for, never the row its window may reach in flight
    margin = "23696_33760_BI16.dds"  # square (44, 5)
    s._points = {"start": (46.238, 6.109)}
    s.queue = {margin: (-50.0, 4)}
    assert (44, 5) in squares_round([(46.238, 6.109)], 0)  # within the margin kept in flight
    assert s.snapshot()["urgent"] == 0
    s._points["aircraft"] = (46.238, 6.109)  # X-Plane flying there: it may hold that row
    assert s.snapshot()["urgent"] == 1
    # one on its way, its photos in and waiting for an encoder: late all the same
    s.in_flight = {"23696_33776_BI16.dds": (-1.0, 3)}
    assert s.snapshot()["urgent"] == 2


def test_the_streamer_wants_the_squares_round_the_aircraft_and_a_start(tmp_path: Path) -> None:
    s = streamer(tmp_path)
    assert s.names is not None and len(s.index) == len(ROW)
    s.plan(Fix(46.5, 2.5))
    assert s.names.target == squares_round([(46.5, 2.5)], RING)
    s.plan(Fix(50.0, 8.5), x_plane_there=False, starting=True)  # a start chosen far away
    both = squares_round([(46.5, 2.5), (50.0, 8.5)], RING)
    assert s.names.target == both  # the aircraft's kept while X-Plane is still there
    s.arrived()
    s.plan(Fix(50.0, 8.5), x_plane_there=False)
    assert s.names.target == squares_round([(50.0, 8.5)], RING)


def test_where_x_plane_says_it_loads_is_made_too(tmp_path: Path) -> None:
    """The plugin's HOLD says where X-Plane loads the flight: its squares are made too, whatever
    start the click gave, until the flight is there."""
    s = streamer(tmp_path)
    s.plan(Fix(46.5, 2.5), x_plane_there=False, starting=True)  # the click's start
    s.hold_at(50.0, 8.5)  # X-Plane loads elsewhere
    assert s.names.target == squares_round([(46.5, 2.5), (50.0, 8.5)], RING)
    s.arrived()
    s.plan(Fix(50.0, 8.5), x_plane_there=False)
    assert s.names.target == squares_round([(50.0, 8.5)], RING)


def test_a_start_is_ready_once_its_squares_are_made(tmp_path: Path) -> None:
    """A start waits for the window X-Plane takes there, from the aircraft's position: 12 squares,
    never the margin kept in flight for where X-Plane may have left it."""
    s = streamer(tmp_path)
    s.plan(Fix(46.5, 2.5), x_plane_there=False, starting=True)
    window = squares_round([(46.5, 2.5)], 0, lag=0)
    assert len(window) == 12 < len(squares_round([(46.1, 2.5)], 0))
    assert s.squares_left((46.5, 2.5)) == len(window)  # the plugin holds X-Plane meanwhile
    # the start's one count, which the plugin, the pause window and Live's window show: where
    # X-Plane says it loads the flight counted too, each square once
    start = Arrival(46.5, 2.5, "LFLX", "click", 0.0)
    assert start_count(s, start, 0.0, fresh=True)["squares"] == len(window)
    start.held_at = (46.5, 3.5)
    both = squares_round([(46.5, 2.5), (46.5, 3.5)], 0, lag=0)
    assert len(window) < start_count(s, start, 0.0, fresh=True)["squares"] == len(both)
    s.names.start()
    try:
        assert s.names.wait_ready(window, 10.0)
        assert s.squares_left((46.5, 2.5)) == 0
        assert (s.pack_dir / "terrain" / f"{ROW[0]}.ter").exists()
    finally:
        s.names.close()


def paused_with_a_ring(tmp_path: Path) -> tuple[Streamer, Path, Path]:
    """A streamer with its squares round (46.5, 2.5) made, (46, 5) among them with one texture,
    in the ring beyond X-Plane's window there; then Live's pause asked. The streamer, that
    square's DSF and its texture's file."""
    ring = "23296_33760_BI16"
    s = Streamer(
        region(tmp_path, textures=(*ROW, ring)),
        ChunkCache(tmp_path / "c.sqlite"),
        FakeDownloader,
        log=quiet,
        xplane_squares=lambda: EVERYWHERE,
    )
    s._read_xplane_squares()
    s.plan(Fix(46.5, 2.5))
    assert (46, 5) in s.names.target and (46, 5) not in squares_round([(46.5, 2.5)], 0)
    s.names.start()
    assert s.names.wait_ready(s.names.target, 10.0)
    dsf, texture = s.pack_dir / dsf_rel_path(46, 5), s.pack_dir / "textures" / f"{ring}.dds"
    assert dsf.exists() and texture.exists()
    s.flying = True  # X-Plane flies, no start
    assert s.begin_standby()
    return s, dsf, texture


def test_while_paused_the_pack_keeps_x_plane_s_window_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Live paused (Streamer.begin_standby): the squares beyond X-Plane's window round the
    aircraft, its margin kept, taken away as squares left behind are, their DSF at once and their
    other files FILES_AFTER_S later; the window's squares stay."""
    monkeypatch.setattr(names_module, "FILES_AFTER_S", 1.0)
    s, dsf, texture = paused_with_a_ring(tmp_path)
    try:
        s.plan(Fix(46.5, 2.5))
        assert until(lambda: not dsf.exists())
        assert texture.exists()  # its files a while on
        assert until(lambda: not texture.exists())
        assert (s.pack_dir / dsf_rel_path(*HERE)).exists()  # in X-Plane's window: kept
    finally:
        s.names.close()


def test_nothing_taken_away_while_x_plane_loads_during_a_pause(tmp_path: Path) -> None:
    """During Live's pause, X-Plane loading scenery as Live follows it holds the squares' files
    back, as in flight (Names' rule); the pause alone does not."""
    s = streamer(tmp_path)
    s.flying = True
    s.standby = PAUSED
    s.load_until = time.monotonic() + 60.0
    assert s.x_plane_may_load()


def test_a_texture_made_neutral_by_the_budget_far_away_leaves_no_file(tmp_path: Path) -> None:
    s = streamer(tmp_path)
    near, far = f"{ROW[0]}.dds", f"{ROW[11]}.dds"
    s.names.make(HERE)
    s.names.done.add(HERE)
    for name in (near, far):
        (s.pack_dir / "textures" / name).unlink(missing_ok=True)
        (s.pack_dir / "textures" / name).write_bytes(b"built")
        s.built[name] = 4
    import orthostudio.live.streamer as streamer_module

    real_pick = streamer_module.pick
    streamer_module.pick = lambda *a, **k: [(near, 5), (far, 5)]
    try:
        s.evict()
    finally:
        streamer_module.pick = real_pick
    assert os.path.samefile(s.pack_dir / "textures" / near, s.pack_dir / neutral_file(0))
    assert not (s.pack_dir / "textures" / far).exists()  # on no square made: no file at all
    assert near not in s.built and far not in s.built


TER_LAND = (
    b"A\n800\nTERRAIN\n\nLOAD_CENTER 36.99378 -93.15308 1953 4096\n"
    b"BASE_TEX_NOWRAP ../textures/102032_63232_BI18.dds\n"
    b"DECAL_LIB lib/g10/decals/maquify_2_green_key.dcl\nNO_ALPHA\n"
)
TER_SEA = (
    b"A\n800\nTERRAIN\n\nLOAD_CENTER 36.99378 -91.96655 1953 4096\n"
    b"BASE_TEX_NOWRAP ../textures/102032_64096_BI18.dds\n"
    b"BORDER_TEX ../textures/water_transition.png\nWET\nNO_SHADOW\n"
)


def test_a_land_terrain_file_takes_the_decal_live_chooses() -> None:
    """The DECAL_LIB line names the decal of Live's settings, or goes with none; a water file with
    no such line is left as it is unless it lays the photo on the sea (the next test)."""
    from orthostudio.live.names import with_decal

    out = with_decal(TER_LAND, "grass_and_stony_dirt_1.dcl")
    assert b"DECAL_LIB lib/g10/decals/grass_and_stony_dirt_1.dcl\n" in out
    assert b"maquify" not in out
    assert out.replace(b"grass_and_stony_dirt_1", b"maquify_2_green_key") == TER_LAND
    assert b"DECAL_LIB" not in with_decal(TER_LAND, "")
    assert with_decal(TER_LAND, "").count(b"\n") == TER_LAND.count(b"\n") - 1
    assert with_decal(TER_SEA, "grass_and_stony_dirt_1.dcl") == TER_SEA


TER_SEA_MASKED = (
    b"A\n800\nTERRAIN\n\nLOAD_CENTER 49.63918 -125.11230 6336 4096\n"
    b"BASE_TEX_NOWRAP ../textures/22320_9984_BI16.dds\n"
    b"LOAD_CENTER_BORDER 49.63918 -125.11230 6336 1024\n"
    b"BORDER_TEX ../textures/22320_9984_ZL16.png\nWET\nNO_SHADOW\n"
)


def test_the_photo_laid_on_the_sea_takes_the_decal_too() -> None:
    """The sea's photo file (``on_water``) gets the DECAL_LIB line before WET, where Build's pack
    puts it, so that the grain goes on with the photo past the shore; none chosen leaves it as it
    is, and the water's overlays without a mask never get one."""
    from orthostudio.live.names import with_decal

    out = with_decal(TER_SEA_MASKED, "maquify_2_green_key.dcl", on_water=True)
    assert out == TER_SEA_MASKED.replace(
        b"WET\n", b"DECAL_LIB lib/g10/decals/maquify_2_green_key.dcl\nWET\n"
    )
    assert with_decal(out, "grass_and_stony_dirt_1.dcl", on_water=True).count(b"DECAL_LIB") == 1
    assert with_decal(TER_SEA_MASKED, "", on_water=True) == TER_SEA_MASKED
    assert with_decal(out, "", on_water=True) == TER_SEA_MASKED
    assert with_decal(TER_SEA, "maquify_2_green_key.dcl") == TER_SEA


def test_live_s_own_sea_files_are_made_with_the_decal(tmp_path: Path) -> None:
    """A ("make", ...) operation gives the sea's photo file of Live's own mesh the decal, the
    water's overlay without a mask none, the land its own."""
    from orthostudio.live.names import run_ops

    terrain = tmp_path / "terrain"
    terrain.mkdir()
    names = (
        "22320_9984_BI16.ter",
        "22320_9984_BI16_sea_overlay.ter",
        "22320_9984_BI16_water_overlay.ter",
    )
    ops = [("make", "", str(terrain / n), TerLines("grass_and_stony_dirt_1.dcl")) for n in names]
    result = run_ops(str(tmp_path), ops)
    assert not result["errors"]
    land, sea, water = ((terrain / n).read_bytes() for n in names)
    assert b"DECAL_LIB lib/g10/decals/grass_and_stony_dirt_1.dcl\nNO_ALPHA" in land
    assert b"DECAL_LIB lib/g10/decals/grass_and_stony_dirt_1.dcl\nWET" in sea
    assert b"DECAL_LIB" not in water


def test_the_water_photo_takes_the_decal_and_the_even_border_none(tmp_path: Path) -> None:
    """Every terrain file naming Live's water photo takes the decal, the sea's and a river's with
    soft banks alike, so that the grain goes on past the bank (XC00DD, 2026-11-18); a river kept
    even lays the photo over all its water through one grey and takes none, nor one whose water
    shows X-Plane's alone."""
    from orthostudio.live.names import run_ops
    from orthostudio.live.waterphoto import EVEN_BORDER, NO_BORDER

    terrain = tmp_path / "terrain"
    terrain.mkdir()
    photo = ("photo", "22320_9984_BI16_water.dds", 2048)
    cases = {
        "22320_9984_BI16_sea_overlay.ter": photo,
        "22320_10000_BI16_water_overlay.ter": photo,
        "22320_10016_BI16_water_overlay.ter": ("border", EVEN_BORDER),
        "22320_10032_BI16_water_overlay.ter": ("border", NO_BORDER),
    }
    decal = TerLines("maquify_2_green_key.dcl")
    ops = [("make", "", str(terrain / n), decal, None, False, w) for n, w in cases.items()]
    assert not run_ops(str(tmp_path), ops)["errors"]
    sea, soft, even, alone = ((terrain / n).read_bytes() for n in cases)
    for text in (sea, soft):
        assert b"BASE_TEX_NOWRAP ../textures/22320_9984_BI16_water.dds" in text
        assert b"DECAL_LIB lib/g10/decals/maquify_2_green_key.dcl\nWET" in text
    for text in (even, alone):
        assert b"BORDER_TEX" in text and b"DECAL_LIB" not in text


def test_a_square_s_terrain_files_are_written_with_the_decal(tmp_path: Path) -> None:
    """A ("ter", ...) operation writes the region's .ter with Live's decal, never over a file
    there; a ("file", ...) one copies it as it is."""
    from orthostudio.live.names import run_ops

    src = tmp_path / "region" / "terrain"
    src.mkdir(parents=True)
    (src / "a.ter").write_bytes(TER_LAND)
    (src / "b.ter").write_bytes(TER_LAND)
    pack = tmp_path / "pack"
    (pack / "terrain").mkdir(parents=True)
    (pack / "_live").mkdir()
    flinty = TerLines("flinty_dirt_1.dcl", 0.7)
    result = run_ops(
        str(pack),
        [
            ("ter", str(src / "a.ter"), str(pack / "terrain" / "a.ter"), flinty),
            ("file", str(src / "b.ter"), str(pack / "terrain" / "b.ter")),
            ("ter", str(src / "gone.ter"), str(pack / "terrain" / "gone.ter"), TerLines("")),
        ],
    )
    assert result["placed"] == 2
    assert result["missing"] == [str(src / "gone.ter")]
    assert b"decals/flinty_dirt_1.dcl" in (pack / "terrain" / "a.ter").read_bytes()
    assert b"\nSUPER_ROUGHNESS 0.7\nNO_ALPHA" in (pack / "terrain" / "a.ter").read_bytes()
    assert (pack / "terrain" / "b.ter").read_bytes() == TER_LAND
    again = run_ops(
        str(pack),
        [("ter", str(src / "a.ter"), str(pack / "terrain" / "a.ter"), TerLines(""))],
    )
    assert again["placed"] == 0  # there already: kept
    assert b"flinty_dirt_1" in (pack / "terrain" / "a.ter").read_bytes()


def test_a_terrain_file_that_cannot_be_written_is_said_and_its_dsf_waits(tmp_path: Path) -> None:
    """A ("ter", ...) operation whose file cannot be written (its folder gone) is said missing,
    and the square's DSF after it is not placed: never a DSF without its terrain files."""
    from orthostudio.live.names import run_ops

    src = tmp_path / "src"
    src.mkdir()
    (src / "a.ter").write_bytes(TER_LAND)
    (src / "x.dsf").write_bytes(b"dsf")
    pack = tmp_path / "pack"
    (pack / "_live").mkdir(parents=True)  # no terrain folder
    ops = [
        ("ter", str(src / "a.ter"), str(pack / "terrain" / "a.ter"), TerLines("", 0.7)),
        ("place", str(src / "x.dsf"), str(pack / "Earth nav data" / "x.dsf")),
    ]
    result = run_ops(str(pack), ops)
    assert result["missing"] == [str(src / "a.ter")]
    assert not (pack / "Earth nav data" / "x.dsf").exists()
    made = [("make", "", str(pack / "terrain" / "19024_33744_BI16.ter"), TerLines("", 0.7)), ops[1]]
    result = run_ops(str(pack), made)  # Live's own mesh, its file made from its name: the same
    assert [path for path, _ in result["errors"]] == [made[0][2]]
    assert not (pack / "Earth nav data" / "x.dsf").exists()


def test_a_region_that_names_its_terrain_files(tmp_path: Path) -> None:
    """Live's mesh no longer holds its 698,351 terrain files a region: it names them in a list a
    zip, and each is made from its name as its bake wrote it, with Live's decal (2026-10-19)."""
    from orthostudio.live.names import TERRAIN_LISTS, folder_now, made_ter, one_region, run_ops

    source = tmp_path / "z_osxp_eur"
    (source / TERRAIN_LISTS).mkdir(parents=True)
    (source / TERRAIN_LISTS / "z_osxp_eur_+59+005.txt").write_text(
        "19024_33744_BI16.ter\n19024_33744_BI16_sea_overlay.ter\n", encoding="ascii"
    )
    one = one_region(source, None)
    # land, and a sea overlay: its mask; by the square of its centre, 59.99899 5.40527
    assert one.squares == {"59,5": {"19024_33744_BI16.dds": 1 | 4}} and one.zooms == [16]
    assert folder_now(source) is not None
    # as the bake wrote them (the files of Europe's region, 2026-10-19)
    assert made_ter("19024_33744_BI16.ter") == (
        b"A\n800\nTERRAIN\n\nLOAD_CENTER 59.99899 5.40527 4892 4096\n"
        b"BASE_TEX_NOWRAP ../textures/19024_33744_BI16.dds\n"
        b"DECAL_LIB lib/g10/decals/maquify_2_green_key.dcl\nNO_ALPHA\n"
    )
    assert made_ter("19024_33744_BI16_sea_overlay.ter") == (
        b"A\n800\nTERRAIN\n\nLOAD_CENTER 59.99899 5.40527 4892 4096\n"
        b"BASE_TEX_NOWRAP ../textures/19024_33744_BI16.dds\n"
        b"LOAD_CENTER_BORDER 59.99899 5.40527 4892 1024\n"
        b"BORDER_TEX ../textures/19024_33744_ZL16.png\nWET\nNO_SHADOW\n"
    )
    pack = tmp_path / "pack"
    (pack / "terrain").mkdir(parents=True)
    land = pack / "terrain" / "19024_33744_BI16.ter"
    sea = pack / "terrain" / "19024_33744_BI16_sea_overlay.ter"
    done = run_ops(
        str(pack),
        [
            ("make", "", str(land), TerLines("grass_and_stony_dirt_1.dcl", 0.8)),
            ("make", "", str(sea), TerLines("grass_and_stony_dirt_1.dcl", 0.8)),
        ],
    )
    assert done["placed"] == 2 and not done["errors"]
    assert land.read_bytes().endswith(
        b"DECAL_LIB lib/g10/decals/grass_and_stony_dirt_1.dcl\nSUPER_ROUGHNESS 0.8\nNO_ALPHA\n"
    )  # the land's roughness; the sea keeps X-Plane's shine
    # the sea's photo takes the decal too, before WET (2026-11-16)
    assert sea.read_bytes() == made_ter(sea.name).replace(
        b"WET\n", b"DECAL_LIB lib/g10/decals/grass_and_stony_dirt_1.dcl\nWET\n"
    )


def _live_region(root: Path, region: str, ters: str, squares=()) -> Path:
    """A region of Live's own mesh naming ``ters`` in its list, with a DSF on each of
    ``squares``."""
    source = root / f"z_osxp_{region}"
    (source / TERRAIN_LISTS).mkdir(parents=True)
    (source / TERRAIN_LISTS / f"z_osxp_{region}.txt").write_text(ters, encoding="ascii")
    for square in squares:
        put(source, square)
    return source


def _on_the_line(root: Path) -> tuple[Path, Path]:
    """Asia's and Europe's regions naming two textures on 27° East: Asia the land and the sea of
    one, the land of the other; Europe the land and the water of both. Asia's DSFs east of the
    line, Europe's west of it."""
    asi = _live_region(
        root,
        "asi",
        "24656_37680_BI16.ter\n24656_37680_BI16_sea_overlay.ter\n99680_150720_BI18.ter\n",
        [(40, 27), (39, 27)],
    )
    eur = _live_region(
        root,
        "eur",
        "24656_37680_BI16.ter\n24656_37680_BI16_water_overlay.ter\n"
        "99680_150720_BI18.ter\n99680_150720_BI18_water_overlay.ter\n",
        [(40, 26), (39, 26)],
    )
    return asi, eur


def test_a_texture_two_regions_name_takes_the_files_of_both(tmp_path: Path) -> None:
    """A texture on the line between two regions takes the files of both, the DSFs of each
    naming theirs; each kind's file from the first that has it, its masks from the
    region whose files mask most of its water, whichever comes first. One rule for every region:
    AutoOrtho's, whose files are copied, as Live's own."""
    asi, eur = _on_the_line(tmp_path)
    regions = textures([asi, eur])  # Live's order: their folders' names
    assert [(e.name, e.kinds, e.masks, e.files) for e in regions.entries_of((40, 27))] == [
        # Asia's land, sea and its mask, Europe's water
        ("24656_37680_BI16.dds", 1 | 2 | 4, 0, {1: (0, 1), 2: (1,), 4: (0,)})
    ]
    assert [(e.name, e.kinds, e.masks) for e in regions.entries_of((39, 26))] == [
        ("99680_150720_BI18.dds", 1 | 2, 1)  # Europe's water, its masks Europe's
    ]
    swapped = textures([eur, asi])
    assert [(e.kinds, e.masks, e.files) for e in swapped.entries_of((40, 27))] == [
        (1 | 2 | 4, 1, {1: (0, 1), 2: (0,), 4: (1,)})
    ]
    # AutoOrtho's region giving the square west of Asia's: its water file taken as Europe's was
    ao = make_source(tmp_path, tile=(40, 26), textures=("24656_37680_BI16",))
    with_ao = textures([asi, ao])
    assert with_ao.owner((40, 27)) == 0 and with_ao.owner((40, 26)) == 1
    assert [(e.kinds, e.masks, e.files) for e in with_ao.entries_of((40, 27))] == [
        (1 | 2 | 4, 0, {1: (0, 1), 2: (1,), 4: (0,)})
    ]


def test_a_region_whose_squares_another_gives_lends_no_file(tmp_path: Path) -> None:
    """AutoOrtho's region on the same squares as Live's: the pack holds Live's DSFs there, which
    never name AutoOrtho's files; its textures Live's do not name are left out, never made nor
    built."""
    asi, eur = _on_the_line(tmp_path)
    ao = make_source(tmp_path, tile=(40, 27), textures=("24656_37680_BI16", "24656_37696_BI16"))
    regions = textures([asi, eur, ao])
    assert {regions.owner((40, 26)), regions.owner((40, 27))} == {0, 1}
    assert [(e.name, e.kinds, e.files) for e in regions.entries_of((40, 27))] == [
        # Europe's water, not AutoOrtho's
        ("24656_37680_BI16.dds", 1 | 2 | 4, {1: (0, 1), 2: (1,), 4: (0,)})
    ]


def _names_of(pack: Path, sources: list[Path], front=None) -> Names:
    """The ``Names`` of a pack made from ``sources`` and ``front``, as the streamer makes it."""
    import threading

    from orthostudio.live.streamer import TextureIndex

    region = textures(sources, front=front)
    for folder in ("terrain", "textures"):
        (pack / folder).mkdir(parents=True, exist_ok=True)
    return Names(
        pack,
        TextureIndex(region=region).by_tile,
        sources,
        lambda name: 0,
        threading.Lock(),
        busy=lambda name: False,
        others=region.others,
    )


def test_a_square_on_the_line_has_every_file_its_dsfs_name(tmp_path: Path) -> None:
    """The square's files as Live makes them round the aircraft: every .ter either region lists,
    and the sea's mask copied from the region that has it, here the second."""
    asi, eur = _on_the_line(tmp_path)
    (asi / "textures").mkdir()
    (asi / "textures" / "24656_37680_ZL16.png").write_bytes(b"Asia's mask")
    pack = tmp_path / "pack"
    _names_of(pack, [eur, asi]).make((40, 26))
    assert sorted(p.name for p in (pack / "terrain").iterdir()) == [
        "24656_37680_BI16.ter",
        "24656_37680_BI16_sea_overlay.ter",
        "24656_37680_BI16_water_overlay.ter",
    ]
    assert (pack / "textures" / "24656_37680_ZL16.png").read_bytes() == b"Asia's mask"


ON_THE_LINE = "24656_37680_BI16"  # its centre on (40, 27), its west edge on (40, 26)


def _alps(root: Path) -> Path:
    """A pilot's own mesh in AutoOrtho's format, its files copied: the land and the sea of the
    texture on the line, with the sea's mask, a DSF on both its squares."""
    alps = root / "Alps" / "z_ao_alps"
    (alps / "terrain").mkdir(parents=True)
    (alps / "textures").mkdir()
    for kind in ("", "_sea_overlay"):
        (alps / "terrain" / f"{ON_THE_LINE}{kind}.ter").write_text(f"the Alps' {kind or 'land'}")
    (alps / "textures" / "24656_37680_ZL16.png").write_bytes(b"the Alps' mask")
    for square in [(40, 26), (40, 27)]:
        put(alps, square)
    return alps


@pytest.mark.parametrize("front", [(40, 27), (40, 26)])
def test_a_square_in_front_of_live_beside_live_s_squares(tmp_path: Path, front) -> None:
    """A square put in front of Live beside Live's own, the texture on the line between them
    whose centre is on the square in front or beside it: it takes the files of both DSFs, Live's
    water the other mesh lacks, the other mesh's sea Live's lacks, with its mask; each square's
    files every file its DSF names. Behind Live, the other mesh lends nothing where Live has the
    squares."""
    live = _live_region(
        tmp_path,
        "eur",
        f"{ON_THE_LINE}.ter\n{ON_THE_LINE}_water_overlay.ter\n",
        [(40, 26), (40, 27)],
    )
    alps = _alps(tmp_path)
    sources = [live, alps]  # Live's own first, another tool's last: the order of every start
    behind = textures(sources)
    assert [(e.kinds, e.files) for e in behind.entries_of((40, 27))] == [
        (1 | 2, {1: (0,), 2: (0,)})
    ]
    ahead = textures(sources, front={front: alps})
    assert ahead.owner(front) == 1
    assert [(e.kinds, e.masks, e.files) for e in ahead.entries_of((40, 27))] == [
        (1 | 2 | 4, 1, {1: (0, 1), 2: (0,), 4: (1,)})  # the sea and its mask the other mesh's
    ]
    for square in [(40, 26), (40, 27)]:
        pack = tmp_path / f"pack{square[1]}"
        _names_of(pack, sources, {front: alps}).make(square)
        terrain = pack / "terrain"
        assert sorted(p.name for p in terrain.iterdir()) == [
            f"{ON_THE_LINE}.ter",
            f"{ON_THE_LINE}_sea_overlay.ter",
            f"{ON_THE_LINE}_water_overlay.ter",
        ]
        assert (terrain / f"{ON_THE_LINE}_sea_overlay.ter").read_text() == "the Alps' _sea_overlay"
        land = (terrain / f"{ON_THE_LINE}.ter").read_bytes()
        assert land.startswith(b"A\n800\nTERRAIN")  # Live's, made from its name
        assert (pack / "textures" / "24656_37680_ZL16.png").read_bytes() == b"the Alps' mask"


def test_rare_terrain_files_come_from_every_owner(tmp_path: Path) -> None:
    """A texture on the line between two owners, each naming terrain files of a rare kind, one
    of its own and one they share: the texture takes the rare ones of both, each from the first
    owner that names it, as every other kind."""

    def region(name: str, rare: tuple[str, ...], square: tuple[int, int]) -> Path:
        source = tmp_path / name / "z_ao_rare"
        (source / "terrain").mkdir(parents=True)
        (source / "textures").mkdir()
        for suffix in ("", *rare):
            (source / "terrain" / f"{ON_THE_LINE}{suffix}.ter").write_text(f"{name}{suffix}")
        put(source, square)
        return source

    east = region("east", ("_beach", "_rock"), (40, 27))
    west = region("west", ("_cliff", "_rock"), (40, 26))
    [entry] = textures([east, west]).entries_of((40, 27))
    assert entry.files[OTHER] == (0, 1)
    pack = tmp_path / "pack"
    _names_of(pack, [east, west]).make((40, 27))
    assert {p.name: p.read_text() for p in (pack / "terrain").iterdir()} == {
        f"{ON_THE_LINE}.ter": "east",
        f"{ON_THE_LINE}_beach.ter": "east_beach",
        f"{ON_THE_LINE}_cliff.ter": "west_cliff",
        f"{ON_THE_LINE}_rock.ter": "east_rock",
    }


def test_the_mesh_comes_for_the_squares_within_reach_of_the_textures() -> None:
    """The squares some part of which lies within PLACEHOLDER_KM: those whose textures the planner
    builds, the circle a region installed shows: at LFPG 50, X-Plane's window inside and the
    corner squares beyond reach left out; across the antimeridian too."""
    from orthostudio.airports import tiles_within
    from orthostudio.live.streamer import PLACEHOLDER_KM

    def squares_within(lat: float, lon: float) -> set[tuple[int, int]]:
        return {(t.lat, t.lon) for t in tiles_within(lat, lon, PLACEHOLDER_KM)}

    lfpg = squares_within(49.0097, 2.5479)
    assert len(lfpg) == 50 and squares_round([(49.0097, 2.5479)], 0, lag=0) <= lfpg
    assert (47, -2) in lfpg and (46, -2) not in lfpg  # a corner beyond reach
    fiji = squares_within(-17.5, 179.5)
    assert (-18, -180) in fiji and (-18, 179) in fiji


@pytest.mark.parametrize("windows", [True, False])
def test_a_water_mask_is_linked_on_windows_and_copied_elsewhere_a_ter_always_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    """A mask goes into the pack as a hard link on Windows and as a copy elsewhere; a .ter is
    copied everywhere; on Windows a disk refusing the link gets a copy, and a mask there already
    stays."""
    from orthostudio.live import filesystem
    from orthostudio.live.names import run_ops

    monkeypatch.setattr(filesystem, "WINDOWS", windows)
    region = tmp_path / "region"
    (region / "textures").mkdir(parents=True)
    (region / "terrain").mkdir()
    mask = region / "textures" / "22320_9984_ZL14.png"
    mask.write_bytes(b"mask")
    ter = region / "terrain" / "22320_9984_BI16.ter"
    ter.write_bytes(b"A\n800\nTERRAIN\n")
    pack = tmp_path / "pack"
    (pack / "textures").mkdir(parents=True)
    (pack / "terrain").mkdir()
    ops = [
        ("mask", str(mask), str(pack / "textures" / mask.name)),
        ("file", str(ter), str(pack / "terrain" / ter.name)),
    ]
    result = run_ops(str(pack), ops)
    assert not result["errors"] and result["placed"] == 2
    linked = os.path.samefile(mask, pack / "textures" / mask.name)
    assert linked is windows
    assert not os.path.samefile(ter, pack / "terrain" / ter.name)
    assert (pack / "textures" / mask.name).read_bytes() == b"mask"
    assert run_ops(str(pack), ops)["placed"] == 0  # there already: left as it is
    if windows:  # a disk refusing hard links: the mask copied all the same
        (pack / "textures" / mask.name).unlink()

        def refused(src, dst):
            raise OSError(errno.EPERM, "no hard links here")

        monkeypatch.setattr(os, "link", refused)
        assert run_ops(str(pack), ops[:1])["placed"] == 1
        assert not os.path.samefile(mask, pack / "textures" / mask.name)
        assert (pack / "textures" / mask.name).read_bytes() == b"mask"


def test_x_plane_s_window_is_made_before_the_ring_however_near(tmp_path: Path) -> None:
    """The squares of X-Plane's window come before the ring's, each nearest first: far north
    a ring square east of the aircraft is nearer than the window's corners."""
    names = live_names(region(tmp_path))
    corner, ring_east, near = (69, -136), (68, -132), (68, -134)
    names.want({corner, ring_east, near}, {corner, ring_east, near}, (68.25, -133.9))
    assert names._todo()[0] == [near, ring_east, corner]  # by distance alone
    window = {corner, near}
    names.want({corner, ring_east, near}, {corner, ring_east, near}, (68.25, -133.9), first=window)
    assert names._todo()[0] == [near, corner, ring_east]


def test_a_first_error_after_long_waits_counts_its_own_minute(tmp_path: Path) -> None:
    """A square of X-Plane's window waiting past GIVE_UP_S for its ground, then failing once,
    still has GIVE_UP_S from that error: never left out at its first error."""
    names = live_names(region(tmp_path))
    now = time.monotonic()
    names.failing[HERE] = [now - 70.0, now, 0, "its ground being made from X-Plane's"]
    names._failed(HERE, SquareError([("x", "the maker's process died")]), names.failing)
    assert names.waiting({HERE}, patient=True) == {HERE}
    assert names.failing[HERE][2] == 1 and names.failing[HERE][0] >= now


def test_x_plane_waits_its_whole_time_for_a_square_that_was_further_out(tmp_path: Path) -> None:
    """A square that waited long or failed outside X-Plane's window is not given up at once when a
    start or a jump brings it inside."""
    s = streamer(tmp_path)
    names, square = s.names, (46, 2)
    names.want({square}, {square}, (46.5, 2.5))
    long_ago = time.monotonic() - 2 * WAIT_GIVE_UP_S
    for tries in (0, 3):
        names.want({square}, {square}, (46.5, 2.5))
        names.failing[square] = [long_ago, long_ago, tries, "its ground waiting for its turn"]
        assert names.waiting({square}, patient=True, say=False) == set()
        names.want({square}, {square}, (46.5, 2.5), first={square})
        assert names.waiting({square}, patient=True, say=False) == {square}


def test_live_is_at_rest_when_it_finished_what_the_last_plan_asked(tmp_path: Path) -> None:
    """Each plan over new ground adds textures. Live is at rest if it made the last ones in time,
    with no late copy and no night texture left."""
    s = streamer(tmp_path)
    fix = Fix(46.5, 2.9, gs_ms=230.0, trk_deg=90.0)
    s.plan(fix, x_plane_there=False)
    assert s.queue
    s.plan(fix, x_plane_there=False)
    assert not s.at_rest
    s.queue.clear()  # all made
    s.to_copy.add("a.dds")
    s.plan(fix, x_plane_there=False)
    assert not s.at_rest
    s.queue.clear()
    s.to_copy.clear()
    s.night = mock.Mock(**{"busy.return_value": True})
    s.plan(fix, x_plane_there=False)
    assert not s.at_rest
    s.queue.clear()
    s.night.busy.return_value = False
    s.plan(fix, x_plane_there=False)
    assert s.queue and s.at_rest
