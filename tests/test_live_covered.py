# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The user's own tiles first: where a pack above Live's draws the ground (a tile OrthoStudio XP
built, one imported from Ortho4XP, any other ortho), X-Plane never reads Live's textures, so Live
downloads nothing there and a start there waits for none of them."""

from __future__ import annotations

import math
import os
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.test_live_other_mesh import mesh

from live_helpers import NAMES, FakeDownloader, atom, fake_dsf, make_source, make_xplane, set_up
from orthostudio.install import dsf_head
from orthostudio.install.scenery_packs import IMPORTED_PACK_PREFIX, ORTHO_PREFIX
from orthostudio.live import session
from orthostudio.live.cache import ChunkCache
from orthostudio.live.covered import (
    covered_squares,
    dsf_properties,
    is_overlay,
    own_squares,
    without_photos,
)
from orthostudio.live.filesystem import is_folder_link
from orthostudio.live.geo import parse_texture_name
from orthostudio.live.pack import LINK_NAME
from orthostudio.live.scenery import move_live
from orthostudio.live.streamer import Fix, Streamer

STRADDLING = "23296_33312_BI16"  # from 2.99 to 3.08 degrees east: in two squares


def dsf(props: dict[str, str]) -> bytes:
    prop = b"".join(k.encode() + b"\0" + v.encode() + b"\0" for k, v in props.items())
    head = atom(b"HEAD", atom(b"PROP", prop))
    return b"XPLNEDSF" + struct.pack("<i", 1) + head + atom(b"DEFN", b"") + b"\0" * 16


def packed(path: Path, data: bytes) -> None:
    """``data`` as X-Plane's own scenery keeps a DSF: in a 7z archive of that name."""
    import py7zr

    plain = path.with_suffix(".plain")
    plain.write_bytes(data)
    with py7zr.SevenZipFile(path, "w") as archive:
        archive.write(plain, arcname=path.name)
    plain.unlink()


def put_dsf(pack: Path, square: tuple[int, int], data: bytes, zipped: bool = False) -> Path:
    lat, lon = square
    folder = (
        pack
        / "Earth nav data"
        / f"{math.floor(lat / 10) * 10:+03d}{math.floor(lon / 10) * 10:+04d}"
    )
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{lat:+03d}{lon:+04d}.dsf"
    if zipped:
        packed(path, data)
    else:
        path.write_bytes(data)
    return path


def test_the_properties_of_a_dsf(tmp_path: Path) -> None:
    ground = put_dsf(tmp_path / "a", (45, 5), dsf({"sim/west": "5", "sim/south": "45"}))
    over = put_dsf(tmp_path / "b", (45, 5), dsf({"sim/overlay": "1", "sim/west": "5"}))
    zipped = put_dsf(tmp_path / "c", (45, 5), dsf({"sim/overlay": "1"}), zipped=True)
    junk = tmp_path / "junk.dsf"
    junk.write_bytes(b"not a DSF")
    assert dsf_properties(ground) == {"sim/west": "5", "sim/south": "45"}
    assert not is_overlay(ground)
    assert is_overlay(over)
    assert is_overlay(zipped)
    assert dsf_properties(junk) == {}
    assert dsf_properties(tmp_path / "gone.dsf") == {}  # a broken link, no right to read it


def test_the_squares_the_users_own_tiles_cover(tmp_path: Path) -> None:
    xp = tmp_path / "X-Plane 12"
    scenery = xp / "Custom Scenery"
    lines = [
        "SCENERY_PACK Custom Scenery/LFLL Lyon/",
        "SCENERY_PACK *GLOBAL_AIRPORTS*",
        "SCENERY_PACK Custom Scenery/yOrthoStudio_Overlays/",
        f"SCENERY_PACK Custom Scenery/{ORTHO_PREFIX}+45+005/",
        f"SCENERY_PACK_DISABLED Custom Scenery/{IMPORTED_PACK_PREFIX}+46+005/",
        "SCENERY_PACK Custom Scenery/Photo Lyon/",
        f"SCENERY_PACK Custom Scenery/{LINK_NAME}/",
        f"SCENERY_PACK Custom Scenery/{IMPORTED_PACK_PREFIX}+47+005/",
        "SCENERY_PACK Custom Scenery/z_ao_eur/",
    ]
    scenery.mkdir(parents=True)
    (scenery / "scenery_packs.ini").write_text(
        "I\n1000 Version\nSCENERY\n\n" + "\n".join(lines) + "\n"
    )
    # an airport, zipped as its DSF may be, and OrthoStudio XP's overlays: over the ground only
    put_dsf(scenery / "LFLL Lyon", (45, 5), dsf({"sim/overlay": "1"}), zipped=True)
    put_dsf(scenery / "yOrthoStudio_Overlays", (44, 4), dsf({"sim/overlay": "1"}))
    # a tile OrthoStudio XP built: ground, whatever its DSF holds
    put_dsf(scenery / f"{ORTHO_PREFIX}+45+005", (45, 5), b"not read")
    put_dsf(scenery / f"{IMPORTED_PACK_PREFIX}+46+005", (46, 5), b"disabled")
    put_dsf(scenery / "Photo Lyon", (44, 5), dsf({"sim/west": "5"}))  # another ortho, read
    put_dsf(scenery / LINK_NAME, (45, 6), dsf({"sim/west": "6"}))  # Live's own
    put_dsf(scenery / f"{IMPORTED_PACK_PREFIX}+47+005", (47, 5), b"below Live's")
    assert covered_squares(xp, LINK_NAME) == {
        (45, 5): f"{ORTHO_PREFIX}+45+005",
        (44, 5): "Photo Lyon",
    }
    assert covered_squares(xp, LINK_NAME, region={(44, 5)}) == {(44, 5): "Photo Lyon"}


def test_a_mesh_without_its_photos_above_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mesh in AutoOrtho's format in Custom Scenery, AutoOrtho not running: Live leaves its
    squares alone as it does any pack above it, and says to take it to Other meshes, never that
    X-Plane shows it."""
    from orthostudio.live import control

    xp = tmp_path / "X-Plane 12"
    scenery = xp / "Custom Scenery"
    scenery.mkdir(parents=True)
    (scenery / "scenery_packs.ini").write_text(
        "I\n1000 Version\nSCENERY\n\n"
        "SCENERY_PACK Custom Scenery/Photo Lyon/\n"
        "SCENERY_PACK Custom Scenery/z_ao_alps/\n"
        f"SCENERY_PACK Custom Scenery/{LINK_NAME}/\n"
    )
    mesh(scenery / "Photo Lyon", photos=True, squares=((45, 4),), dsf=fake_dsf(()))
    mesh(scenery / "z_ao_alps", squares=((45, 6), (46, 6)), dsf=fake_dsf(()))
    assert without_photos(xp, LINK_NAME, {"Photo Lyon", "z_ao_alps"}) == {"z_ao_alps"}
    # the start's log
    pack = tmp_path / "pack"
    for square in ((45, 4), (45, 6), (46, 6)):
        put_dsf(pack, square, dsf({"sim/west": str(square[1])}))
    lines: list[str] = []
    covered = session.own_ground(xp, pack, session.Options(xplane=xp, pack=pack), lines.append)
    assert covered == {(45, 4): "Photo Lyon", (45, 6): "z_ao_alps", (46, 6): "z_ao_alps"}
    assert any(line.startswith("your own scenery covers 1 squares (Photo Lyon)") for line in lines)
    said = [line for line in lines if line.startswith("z_ao_alps")]
    assert len(said) == 1 and "covers 2 squares" in said[0] and "Other meshes" in said[0]
    # the window's checks and map: the same packs, each with its kind
    monkeypatch.setattr(control, "_own", (0.0, ("", -1.0, ""), {}))
    assert control.own_tiles(xp) == {
        (45, 4): ("Photo Lyon", "other"),
        (45, 6): ("z_ao_alps", "mesh"),
        (46, 6): ("z_ao_alps", "mesh"),
    }


def test_the_users_tiles_while_live_is_stopped(tmp_path: Path) -> None:
    """Live's line not listed (Live never started there): its tiles are those above where Live's
    next start lists it, right above the first mesh; the list on the disk is left alone."""
    xp = tmp_path / "X-Plane 12"
    scenery = xp / "Custom Scenery"
    scenery.mkdir(parents=True)
    ini = scenery / "scenery_packs.ini"
    ini.write_text(
        "I\n1000 Version\nSCENERY\n\n"
        "SCENERY_PACK *GLOBAL_AIRPORTS*\n"
        f"SCENERY_PACK Custom Scenery/{ORTHO_PREFIX}+46+006/\n"
        "SCENERY_PACK Custom Scenery/Photo Lyon/\n"
        "SCENERY_PACK Custom Scenery/z_ao_eur/\n"
    )
    before = ini.read_text()
    put_dsf(scenery / f"{ORTHO_PREFIX}+46+006", (46, 6), b"not read")
    put_dsf(scenery / "Photo Lyon", (44, 5), dsf({"sim/west": "5"}))  # another photo pack
    put_dsf(scenery / "z_ao_eur", (46, 6), dsf({"sim/west": "6"}))
    assert own_squares(xp, LINK_NAME) == {
        (46, 6): f"{ORTHO_PREFIX}+46+006",
        (44, 5): "Photo Lyon",  # above Live's line too
    }
    # Live everywhere: above the pilot's tiles, and so above the photo pack listed under them
    assert own_squares(xp, LINK_NAME, "under") == {}
    assert ini.read_text() == before
    # while Live's line is listed, where it is, whatever the setting
    ini.write_text(before + f"SCENERY_PACK_DISABLED Custom Scenery/{LINK_NAME}/\n")
    assert own_squares(xp, LINK_NAME, "under") == {
        (46, 6): f"{ORTHO_PREFIX}+46+006",
        (44, 5): "Photo Lyon",
    }
    # as if Live were not there: its own ground, listed above them all, is left out
    put_dsf(scenery / LINK_NAME, (46, 6), dsf({"sim/west": "6"}))
    ini.write_text(
        before.replace("SCENERY\n\n", f"SCENERY\n\nSCENERY_PACK Custom Scenery/{LINK_NAME}/\n")
    )
    assert own_squares(xp, LINK_NAME, "under") == {}
    assert own_squares(xp, None, None) == {
        (46, 6): f"{ORTHO_PREFIX}+46+006",
        (44, 5): "Photo Lyon",
    }


def test_one_dsf_read_a_pack_and_only_its_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """simHeaven X-World and Global Forests: thousands of zipped DSFs, overlays all; the first
    version unpacked every one of them, for minutes, before a start."""
    import os

    from orthostudio.live import covered

    xp = tmp_path / "X-Plane 12"
    scenery = xp / "Custom Scenery"
    scenery.mkdir(parents=True)
    (scenery / "scenery_packs.ini").write_text(
        "I\n1000 Version\nSCENERY\n\nSCENERY_PACK Custom Scenery/Global_Forests_v2/\n"
        "SCENERY_PACK Custom Scenery/Broken/\n"
        f"SCENERY_PACK Custom Scenery/{LINK_NAME}/\n"
    )
    forests = scenery / "Global_Forests_v2"
    big = dsf({"sim/overlay": "1"}) + os.urandom(3_000_000)  # a DSF of some weight, zipped
    for lat in range(40, 46):
        put_dsf(forests, (lat, 5), big, zipped=True)
    put_dsf(scenery / "Broken", (46, 5), b"7z\xbc\xaf\x27\x1c broken")  # unreadable
    read = []
    real = covered.dsf_properties
    monkeypatch.setattr(covered, "dsf_properties", lambda p: read.append(p) or real(p))
    assert covered_squares(xp, LINK_NAME) == {}  # overlays; unreadable is not taken for ground
    assert len(read) == 2  # one DSF a pack
    head = dsf_head._start(read[0], b"HEAD")
    assert head.startswith(b"XPLNEDSF") and len(head) < 1_100_000  # its start, not 3 MB


def test_live_leaves_the_users_squares_alone(tmp_path: Path) -> None:
    pack = tmp_path / "pack"
    set_up(
        make_source(tmp_path, tile=(46, 2), textures=(*NAMES, STRADDLING)), pack, log=lambda _: None
    )
    south, west, *_ = parse_texture_name(f"{NAMES[0]}.dds").bounds
    square = (math.floor(south), math.floor(west))
    s = Streamer(
        pack,
        ChunkCache(tmp_path / "c.sqlite"),
        FakeDownloader,
        log=lambda _: None,
        covered={square},
    )
    assert s.theirs == {f"{n}.dds" for n in NAMES}  # the straddling one reaches another square
    jobs = s.plan(Fix(*parse_texture_name(f"{NAMES[0]}.dds").center), x_plane_there=False)
    assert not any(f"{n}.dds" in jobs for n in NAMES)  # nothing to download, nothing waited for
    assert f"{STRADDLING}.dds" in jobs
    s.cache.close()


def test_a_start_says_which_squares_it_leaves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setattr(session, "xplane_running", lambda: False)
    xp = make_xplane(tmp_path)
    scenery = xp / "Custom Scenery"
    ini = scenery / "scenery_packs.ini"
    ini.write_text(
        ini.read_text().replace(
            "SCENERY_PACK Custom Scenery/z_ao_eur/",
            f"SCENERY_PACK Custom Scenery/{ORTHO_PREFIX}+46+002/\n"
            "SCENERY_PACK Custom Scenery/z_ao_eur/",
        )
    )
    put_dsf(scenery / f"{ORTHO_PREFIX}+46+002", (46, 2), b"a tile")
    source = make_source(tmp_path, tile=(46, 2), textures=NAMES)
    lines: list[str] = []
    prepared = session.prepare(
        session.Options(xplane=xp, pack=tmp_path / "pack", source=source, no_plugin=True),
        log=lines.append,
    )
    assert prepared.covered == {(46, 2): f"{ORTHO_PREFIX}+46+002"}
    assert any("your own scenery covers 1 squares" in line for line in lines)
    order = ini.read_text().splitlines()
    assert order.index(f"SCENERY_PACK Custom Scenery/{ORTHO_PREFIX}+46+002/") < order.index(
        f"SCENERY_PACK Custom Scenery/{LINK_NAME}/"
    )  # OrthoStudio XP's tile above Live's pack: X-Plane draws it


def test_live_everywhere_lists_its_pack_above_the_users_tiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setattr(session, "xplane_running", lambda: False)
    xp = make_xplane(tmp_path)
    scenery = xp / "Custom Scenery"
    ini = scenery / "scenery_packs.ini"
    tile = f"SCENERY_PACK Custom Scenery/{ORTHO_PREFIX}+46+002/"
    ini.write_text(
        ini.read_text().replace(
            "SCENERY_PACK Custom Scenery/z_ao_eur/",
            tile + "\nSCENERY_PACK Custom Scenery/z_ao_eur/",
        )
    )
    put_dsf(scenery / f"{ORTHO_PREFIX}+46+002", (46, 2), b"a tile")
    source = make_source(tmp_path, tile=(46, 2), textures=NAMES)
    live = f"SCENERY_PACK Custom Scenery/{LINK_NAME}/"

    def start(own_tiles: str) -> session.Prepared:
        options = session.Options(
            xplane=xp, pack=tmp_path / "pack", source=source, no_plugin=True, own_tiles=own_tiles
        )
        return session.prepare(options, log=lambda _: None)

    assert start("under").covered == {}  # Live draws the square
    order = ini.read_text().splitlines()
    assert order.index(live) < order.index(tile)
    # stopped: unchecked there, where the next starts find it, whatever the setting says then
    session.uninstall(xp, lambda _: None)
    assert f"SCENERY_PACK_DISABLED Custom Scenery/{LINK_NAME}/" in ini.read_text().splitlines()
    assert start("first").covered == {}
    # the setting changed in the window moves it once, right under the pilot's tiles
    assert move_live(xp, "first")
    assert start("first").covered == {(46, 2): f"{ORTHO_PREFIX}+46+002"}
    order = ini.read_text().splitlines()
    assert (
        order.index(tile) < order.index(live) < order.index("SCENERY_PACK Custom Scenery/z_ao_eur/")
    )


def test_a_tile_taken_out_between_two_flights(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Haneda (2026-10-18): a tile taken out in OrthoStudio XP while Live ran stayed left alone
    until Live's next start. Between two flights, X-Plane not running, Live finds it gone."""
    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    running = [False]
    monkeypatch.setattr(session, "xplane_running", lambda: running[0])
    xp = make_xplane(tmp_path)
    scenery = xp / "Custom Scenery"
    ini = scenery / "scenery_packs.ini"
    tile = f"SCENERY_PACK Custom Scenery/{ORTHO_PREFIX}+46+002/\n"
    ini.write_text(
        ini.read_text().replace(
            "SCENERY_PACK Custom Scenery/z_ao_eur/", tile + "SCENERY_PACK Custom Scenery/z_ao_eur/"
        )
    )
    put_dsf(scenery / f"{ORTHO_PREFIX}+46+002", (46, 2), b"a tile")
    source = make_source(tmp_path, tile=(46, 2), textures=NAMES)
    options = session.Options(xplane=xp, pack=tmp_path / "pack", source=source, no_plugin=True)
    prepared = session.prepare(options, log=lambda _: None)
    assert prepared.covered == {(46, 2): f"{ORTHO_PREFIX}+46+002"}

    class Told:
        covered = None

        def set_covered(self, covered) -> None:
            self.covered = dict(covered)

    told = Told()
    lines: list[str] = []
    rescan = session.own_ground_watch(prepared, options, told, lines.append)
    rescan()
    assert told.covered is None  # nothing changed
    ini.write_text(ini.read_text().replace(tile, ""))  # taken out in OrthoStudio XP
    was = ini.stat()  # a later time, which Windows may not have counted yet
    os.utime(ini, ns=(was.st_atime_ns, was.st_mtime_ns + 1_000_000_000))
    running[0] = True
    rescan()
    assert told.covered is None  # X-Plane runs on the list it read as it started
    running[0] = False
    rescan()
    assert told.covered == {} and prepared.covered == {}
    assert any("looked for again" in line for line in lines)
    told.covered = None
    rescan()
    assert told.covered is None  # its own lines written then are not a change


def test_a_failed_between_flights_check_does_not_stop_the_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A between-flights check that fails never stops the stream. Live's overlays held open: the
    tile taken out is told the streamer all the same, the failure said once with what the attempt
    said, tried again a while later, silent while it fails, said once it goes through. A folder
    where Live's link goes: said, nothing told, tried again as soon as the list changes again, the
    link back once the folder is gone."""
    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setattr(session, "xplane_running", lambda: False)
    xp = make_xplane(tmp_path)
    scenery = xp / "Custom Scenery"
    ini = scenery / "scenery_packs.ini"
    tile = f"SCENERY_PACK Custom Scenery/{ORTHO_PREFIX}+46+002/\n"
    ini.write_text(
        ini.read_text().replace(
            "SCENERY_PACK Custom Scenery/z_ao_eur/", tile + "SCENERY_PACK Custom Scenery/z_ao_eur/"
        )
    )
    put_dsf(scenery / f"{ORTHO_PREFIX}+46+002", (46, 2), b"a tile")
    source = make_source(tmp_path, tile=(46, 2), textures=NAMES)
    options = session.Options(xplane=xp, pack=tmp_path / "pack", source=source, no_plugin=True)
    prepared = session.prepare(options, log=lambda _: None)
    assert prepared.covered == {(46, 2): f"{ORTHO_PREFIX}+46+002"}

    def changed() -> None:
        was = ini.stat()  # a later time, which Windows may not have counted yet
        os.utime(ini, ns=(was.st_atime_ns, was.st_mtime_ns + 1_000_000_000))

    class Told:
        covered = None

        def set_covered(self, covered) -> None:
            self.covered = dict(covered)

    told = Told()
    lines: list[str] = []
    rescan = session.own_ground_watch(prepared, options, told, lines.append)
    clock = [1000.0]  # the time module's own, frozen once the start is prepared
    monkeypatch.setattr(session.time, "monotonic", lambda: clock[0])
    overlays = session._overlays
    tried: list[int] = []

    def held_open(*args, **kwargs) -> None:
        tried.append(1)
        raise OSError("an overlay held open")

    monkeypatch.setattr(session, "_overlays", held_open)
    ini.write_text(ini.read_text().replace(tile, ""))  # taken out in OrthoStudio XP
    changed()
    rescan()
    assert told.covered == {} and prepared.covered == {}  # told, whatever the overlays
    assert lines[0].startswith("X-Plane's list of sceneries changed")
    assert any(line.startswith("installed: ") for line in lines)
    assert "an overlay held open" in lines[-1] and "the stream goes on" in lines[-1]
    said = len(lines)
    rescan()
    clock[0] += session.BETWEEN_RETRY_S - 1
    rescan()
    assert len(tried) == 1  # not tried again before its time
    clock[0] += 2
    rescan()
    assert len(tried) == 2 and len(lines) == said  # tried again, silent: the same failure
    monkeypatch.setattr(session, "_overlays", overlays)
    clock[0] += session.BETWEEN_RETRY_S
    told.covered = None
    rescan()
    assert lines[said].startswith("X-Plane's list of sceneries changed")  # through: said
    assert told.covered is None  # told once already
    after = len(lines)
    rescan()
    assert len(lines) == after  # nothing changed since

    link = scenery / LINK_NAME
    link.unlink()
    link.mkdir()  # a folder of Live's link's name, not Live's
    changed()
    rescan()
    assert not any(line.startswith("installed: ") for line in lines[after:])
    assert "were not looked for again" in lines[-1] and str(link) in lines[-1]
    assert told.covered is None
    said = len(lines)
    rescan()
    assert len(lines) == said  # waits for its time
    link.rmdir()
    changed()  # the list changed again: tried at once
    rescan()
    assert is_folder_link(link) and lines[said].startswith("X-Plane's list of sceneries changed")
    assert not any("not looked for again" in line for line in lines[said:])


@pytest.mark.parametrize("failing", ["own_ground", "_lights"])
def test_a_failure_is_said_once_and_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    """The error may name another temporary file at each attempt, and the list may get its earlier
    date back after a failure."""
    monkeypatch.setattr(session, "xplane_running", lambda: False)
    xp = make_xplane(tmp_path)
    ini = xp / "Custom Scenery" / "scenery_packs.ini"
    first = ini.stat().st_mtime_ns
    lists = {"sources": [], "other_overlays": [], "chosen_overlays": []}
    prepared = SimpleNamespace(xplane=xp, pack=tmp_path / "pack", covered={}, **lists)
    prepared.drawn = prepared.tiles_lit = set()
    options = SimpleNamespace(overlays="off", night=False)
    tried: list[int] = []

    def held_open(*args) -> None:
        tried.append(1)
        raise PermissionError(f"scenery_packs.ini.tmp-{len(tried)}")

    monkeypatch.setattr(session, "own_ground", lambda *args: {})
    monkeypatch.setattr(session, "_overlays", lambda *args: None)
    monkeypatch.setattr(session, failing, held_open)
    clock = [1000.0]
    monkeypatch.setattr(session.time, "monotonic", lambda: clock[0])
    lines: list[str] = []
    rescan = session.own_ground_watch(prepared, options, None, lines.append)
    os.utime(ini, ns=(first, first + 1_000_000_000))
    for _ in range(3):
        rescan()
        clock[0] += session.BETWEEN_RETRY_S
    assert len(tried) == 3
    assert sum("the stream goes on" in line for line in lines) == 1
    os.utime(ini, ns=(first, first))
    rescan()
    assert len(tried) == 4
