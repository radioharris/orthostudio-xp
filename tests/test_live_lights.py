# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The night lights of Live's squares (orthostudio.live.lights): placed with the night textures,
taken away by day, the newer night file's taken, none where the pilot's tiles bring theirs."""

from __future__ import annotations

import errno
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from live_helpers import live_names, make_source, make_xplane, set_up
from orthostudio.live import lights, session
from orthostudio.live.aoregions import regions_dir
from orthostudio.live.geo import dsf_rel_path
from orthostudio.live.overlays import OSXP_OVERLAYS, gives, same_place

HERE = (46, 2)


def quiet(_: str) -> None:
    pass


def night_file(files: Path, square=HERE, data: bytes = b"XPLNEDSF lights") -> Path:
    """A square's night file holding its lights, as Live unpacks it (``NightFiles``)."""
    folder = files / f"{square[0]:+03d}{square[1]:+04d}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / lights.LIGHTS_FILE).write_bytes(data)
    return folder / lights.LIGHTS_FILE


def rule(files: Path, folder: Path, covered=(), tiles=()):
    def lit(square):
        if not gives(square, covered, tiles):
            return None
        return lights.source(files, square), lights.place_of(folder, square)

    return lit


def test_the_ops_follow_the_night(tmp_path: Path) -> None:
    src, dst = tmp_path / "a.dsf", tmp_path / "pack" / "b.dsf"
    src.write_bytes(b"one")
    assert lights.ops(None, True, same_place) == []  # Live gives none there
    assert lights.ops((src, dst), True, same_place) == [("place", str(src), str(dst))]
    dst.parent.mkdir()
    os.link(src, dst)
    assert lights.ops((src, dst), True, same_place) == []  # already its file
    assert lights.ops((src, dst), False, same_place) == [("drop", str(dst))]  # by day
    assert lights.ops((None, dst), True, same_place) == [("drop", str(dst))]  # its file went
    newer = tmp_path / "c.dsf"
    newer.write_bytes(b"newer night file")
    assert lights.ops((newer, dst), True, same_place) == [
        ("drop", str(dst)),
        ("place", str(newer), str(dst)),
    ]


def test_none_where_the_pilot_s_tiles_bring_theirs(tmp_path: Path) -> None:
    assert gives(HERE, set(), set())
    assert not gives(HERE, {HERE}, set())  # its own tile gives the ground
    assert not gives(HERE, set(), {HERE})  # the tiles' lights pack lights it
    scenery = tmp_path / "Custom Scenery"
    for name, square in (("yOrthoStudio_Lights", (1, 1)), ("yOther_Lights", (2, 2))):
        dsf = scenery / name / dsf_rel_path(*square)
        dsf.parent.mkdir(parents=True)
        dsf.write_bytes(b"XPLNEDSF")
    ini = scenery / "scenery_packs.ini"
    above = "SCENERY_PACK Custom Scenery/yOrthoStudio_Lights/\n"
    lines = "SCENERY_PACK Custom Scenery/yOther_Lights/\nSCENERY_PACK Custom Scenery/z_osxp_live/\n"
    ini.write_text("I\n1000 Version\nSCENERY\n\n" + above + lines)
    assert lights.tiles_lit(tmp_path) == {(1, 1)}  # another pack's lights are its own
    ini.write_text("I\n1000 Version\nSCENERY\n\n" + lines + above)
    assert lights.tiles_lit(tmp_path) == set()  # under Live's line: X-Plane reads none of it


def test_a_start_knows_what_the_tiles_bring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setattr(session, "xplane_running", lambda: False)
    xp = make_xplane(tmp_path)
    ini = xp / "Custom Scenery" / "scenery_packs.ini"
    head, _, rest = ini.read_text().partition("SCENERY_PACK ")
    for name in ("yOrthoStudio_Lights", "yOrthoStudio_Overlays"):
        dsf = ini.parent / name / dsf_rel_path(*HERE)
        dsf.parent.mkdir(parents=True)
        dsf.write_bytes(b"XPLNEDSF")
        head += f"SCENERY_PACK Custom Scenery/{name}/\n"
    ini.write_text(f"{head}SCENERY_PACK {rest}")
    source = make_source(tmp_path, tile=HERE)
    options = session.Options(xplane=xp, pack=tmp_path / "pack", source=source, no_plugin=True)
    prepared = session.prepare(options, log=quiet)
    assert (prepared.drawn, prepared.tiles_lit) == ({HERE}, {HERE})


def test_what_a_tile_brings_or_takes_away_between_two_flights(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A square made afterwards has its roads and its lights once, from the tile or from Live,
    X-Plane's list written again or not."""
    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(session, "xplane_running", lambda: False)
    monkeypatch.setattr(session, "own_ground", lambda *args: {})
    monkeypatch.setattr(session, "_overlays", lambda *args: None)
    monkeypatch.setattr(session, "_lights", lambda *args: None)
    roads = regions_dir(session.live_root()) / OSXP_OVERLAYS / dsf_rel_path(*HERE)
    roads.parent.mkdir(parents=True)
    roads.write_bytes(b"XPLNEDSF")
    scenery = tmp_path / "Custom Scenery"
    names = ("yOrthoStudio_Lights", "yOrthoStudio_Overlays", "z_osxp_live")
    scenery.mkdir()
    (scenery / "scenery_packs.ini").write_text(
        "I\n1000 Version\nSCENERY\n\n"
        + "".join(f"SCENERY_PACK Custom Scenery/{name}/\n" for name in names)
    )
    lists = {"sources": [], "other_overlays": [], "chosen_overlays": []}
    sets = {"covered": {}, "drawn": set(), "tiles_lit": set()}
    prepared = SimpleNamespace(xplane=tmp_path, pack=tmp_path, **sets, **lists)
    options = SimpleNamespace(overlays="auto", night=True)
    overlay_of = session._overlay_of(prepared, options)
    lit = session._lights_rule(lambda: prepared.covered, lambda: prepared.tiles_lit, True)
    lines: list[str] = []
    rescan = session.own_ground_watch(prepared, options, None, lines.append)

    def by_live() -> tuple[bool, bool]:
        rescan()
        return overlay_of(HERE) is not None, lit(HERE) is not None

    assert by_live() == (True, True) and lines == []
    for k, name in enumerate(names[:2]):
        dsf = scenery / name / dsf_rel_path(*HERE)
        dsf.parent.mkdir(parents=True)
        dsf.write_bytes(b"XPLNEDSF")
        assert by_live() == (k == 0, False)
    said = len(lines)
    assert by_live() == (False, False) and len(lines) == said  # nothing changed since
    for name in names[:2]:
        (scenery / name / dsf_rel_path(*HERE)).unlink()
    assert by_live() == (True, True)


def test_a_start_takes_away_what_is_not_given(tmp_path: Path) -> None:
    files, folder = tmp_path / ".night", tmp_path / "lights"
    kept, gone, old = (46, 2), (46, 3), (47, 2)
    for square in (kept, gone, old):
        night_file(files, square)
        place = lights.place_of(folder, square)
        place.parent.mkdir(parents=True, exist_ok=True)
        os.link(lights.source(files, square), place)
    stale = lights.place_of(folder, old)
    lights.source(files, old).unlink()  # its file came again, in a new folder (NightFiles)
    night_file(files, old, b"a newer night file")
    lit = rule(files, folder, covered={gone})
    (folder / "Earth nav data" / ".DS_Store").write_bytes(b"the Finder's")
    wanted = lights.wanted_of({kept, gone, old}, lit)
    assert lights.lay(folder, wanted, place=False) == (0, 3)
    assert lights.place_of(folder, kept).exists()
    assert not lights.place_of(folder, gone).exists()  # the pilot's tile gives it now
    assert not stale.exists()  # placed again by the squares made (place=False)
    assert lights.lay(folder, wanted) == (1, 0)  # Build's: placed at once
    assert stale.read_bytes() == b"a newer night file"
    assert lights.lay(folder, {}) == (0, 2)  # none wanted: every one goes
    assert not any((folder / "Earth nav data").rglob("*.dsf"))


def pack_of(root: Path) -> Path:
    pack = root / "pack"
    set_up(make_source(root, tile=HERE), pack, log=quiet)
    return pack


def test_a_square_made_near_night_brings_its_lights_and_by_day_takes_them_away(
    tmp_path: Path,
) -> None:
    pack, files, folder = pack_of(tmp_path), tmp_path / ".night", tmp_path / "lights"
    night_file(files)
    names = live_names(pack, night=True, lights=rule(files, folder))
    place = folder / dsf_rel_path(*HERE)
    names.make(HERE)
    assert place.read_bytes() == b"XPLNEDSF lights"
    names.named = False  # the night turned away: the squares made again (_named_turned)
    names.make(HERE)
    assert not place.exists()
    names.done.add(HERE)
    names.named = True
    names.make(HERE)
    assert place.exists()
    names.take_ground(HERE)  # with its ground
    assert not place.exists()


def test_a_night_file_that_comes_after_its_square_brings_its_lights(tmp_path: Path) -> None:
    pack, files, folder = pack_of(tmp_path), tmp_path / ".night", tmp_path / "lights"
    names = live_names(pack, night=True, lights=rule(files, folder))
    place = folder / dsf_rel_path(*HERE)
    names.make(HERE)
    names.done.add(HERE)
    assert not place.exists()  # its night file not there yet
    night_file(files)
    names.lights_came({HERE, (10, 10)})  # one not made gets them when it is
    names._lights_now()
    assert place.exists()
    assert names._lights_due == set()


def test_lights_that_fail_never_hold_their_square_back(tmp_path: Path) -> None:
    pack, folder = pack_of(tmp_path), tmp_path / "lights"
    gone = tmp_path / "gone.dsf"  # its night file taken away meanwhile
    said: list[str] = []
    names = live_names(
        pack,
        night=True,
        log=said.append,
        lights=lambda square: (gone, lights.place_of(folder, square)),
    )
    names.make(HERE)  # no SquareError: the square is made
    assert (pack / dsf_rel_path(*HERE)).is_file()
    assert any("night lights of square +46+002 wait" in line for line in said)


def test_lights_from_another_disk_are_copied_never_linked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orthostudio.live import filesystem

    def refused(*_):
        raise OSError(errno.EXDEV, "another disk")

    monkeypatch.setattr(filesystem, "clone", refused)
    monkeypatch.setattr(filesystem.os, "link", refused)
    files, folder = tmp_path / ".night", tmp_path / "lights"
    src = night_file(files)
    assert lights.lay(folder, {lights.place_of(folder, HERE): src}) == (1, 0)
    place = lights.place_of(folder, HERE)
    assert not place.is_symlink() and place.read_bytes() == b"XPLNEDSF lights"
    assert lights.lay(folder, {place: src}) == (0, 0)  # the copy is its file


def test_a_square_without_live_s_ground_gets_no_lights(tmp_path: Path) -> None:
    pack, files, folder = pack_of(tmp_path), tmp_path / ".night", tmp_path / "lights"
    names = live_names(pack, night=True, lights=rule(files, folder))
    names.done.add(HERE)  # made, its ground not in Live's pack
    night_file(files)
    names.lights_came({HERE})
    names._lights_now()
    assert not lights.place_of(folder, HERE).exists()
