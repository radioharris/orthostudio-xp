# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Every AutoOrtho region installed in one pack: Europe, North America... set up once, a region
added later merged in without losing what was built. The DSFs from the start, the files they name
per square round the aircraft (orthostudio.live.names)."""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from pathlib import Path

import pytest

from live_helpers import (
    NAMES,
    ground_of,
    make_source,
    make_squares,
    make_xplane,
    set_up,
    textures,
    to_redo,
    under_x_plane,
)
from orthostudio import __version__
from orthostudio.live import aoregions, session
from orthostudio.live.filesystem import is_folder_link
from orthostudio.live.geo import dsf_rel_path
from orthostudio.live.names import region_list_file
from orthostudio.live.pack import live_root
from orthostudio.live.region import (
    REGION_MARKER,
    neutral_file,
    owners,
    sources_of,
    sources_of_pack,
)
from orthostudio.live.scenery import Meshes, default_meshes

OTHERS = ("23312_33152_BI16", "23312_33168_BI16")  # another region's textures


def quiet(_: str) -> None:
    pass


def two_regions(root: Path) -> tuple[Path, Path]:
    # both DSFs in the same ten-degree folder: merged file by file there
    eur = make_source(root / "eur", tile=(45, 6), textures=NAMES)
    na = make_source(root / "na", tile=(46, 2), textures=OTHERS)
    return eur, na


def test_two_regions_in_one_pack(tmp_path: Path) -> None:
    eur, na = two_regions(tmp_path)
    pack = tmp_path / "pack"
    meta = set_up([eur, na], pack, log=quiet)
    assert sources_of(meta) == [str(eur), str(na)]
    assert len(textures(sources_of_pack(pack))) == 4
    nav = pack / "Earth nav data" / "+40+000"
    assert list((pack / "Earth nav data").iterdir()) == []  # each DSF with its square's files
    assert ground_of(pack, (45, 6)) == eur / dsf_rel_path(45, 6)
    assert ground_of(pack, (46, 2)) is not None
    # the files the DSFs name: none until their squares are made, round the aircraft
    assert list((pack / "terrain").iterdir()) == []
    assert [p.name for p in (pack / "textures").iterdir()] == ["water_transition.png"]
    make_squares(pack)
    for name in (*NAMES, *OTHERS):
        assert (pack / "terrain" / f"{name}.ter").exists()
        assert (pack / "terrain" / f"{name}_water_overlay.ter").exists()
        assert (pack / "textures" / f"{name}.dds").exists()
    assert (nav / "+45+006.dsf").exists() and (nav / "+46+002.dsf").exists()  # made: in last
    assert session.region_ready(pack, Meshes([eur, na], {}))
    assert not session.region_ready(pack, Meshes([eur], {}))


def test_a_region_updated_is_not_ready(tmp_path: Path) -> None:
    """The window says the start sets the region up for a region updated too, not only the
    first time."""
    eur, na = two_regions(tmp_path)
    pack = tmp_path / "pack"
    set_up([eur, na], pack, log=quiet)
    assert session.region_ready(pack, Meshes([eur, na], {}))
    nav = eur / "Earth nav data"
    later = nav.stat().st_mtime_ns + 10**9
    os.utime(nav, ns=(later, later))  # put in place: the region changed
    assert not session.region_ready(pack, Meshes([eur, na], {}))
    set_up([eur, na], pack, log=quiet)
    assert session.region_ready(pack, Meshes([eur, na], {}))


def test_a_start_says_why_it_sets_the_pack_up_again(tmp_path: Path) -> None:
    """What the window says while a start sets the pack up again (``region.setup_why``, the one
    rule of ``pack_to_redo``): a region updated, or added before another on a square that one
    gave, by name; a region gone, the meshes; a pack of before, its regions; nothing for a pack
    as it was set up."""
    from orthostudio.live.region import setup_why, start_held
    from orthostudio.live.startwork import MESHES, REGION, StartWork

    def named(source: Path, name: str) -> Path:
        return source.rename(source.with_name(name))

    eur = named(make_source(tmp_path / "eur", tile=(45, 6), textures=NAMES), "z_ao_eur")
    na = named(make_source(tmp_path / "na", tile=(46, 2), textures=OTHERS), "z_ao_na")
    alps = named(make_source(tmp_path / "alps", tile=(45, 6), textures=NAMES), "z_ao_alps")
    pack = tmp_path / "pack"
    set_up([eur, na], pack, log=quiet)

    def why(sources: list[Path]):
        return setup_why(sources, pack, held=start_held(sources, pack, False))

    assert why([eur, na]) is None
    assert why([alps, eur, na]) == (REGION, ["z_ao_alps"])  # first on Europe's square
    assert why([eur]) == (MESHES, [])  # North America gone
    nav = eur / "Earth nav data"
    later = nav.stat().st_mtime_ns + 10**9
    os.utime(nav, ns=(later, later))  # put in place: updated
    assert why([eur, na]) == (REGION, ["z_ao_eur"])
    work = StartWork()  # as the start's set-up says it, its textures sorted counted
    set_up([eur, na], pack, log=quiet, work=work)
    said = work.snapshot()
    assert (said["why"], said["regions"], said["step"]) == (REGION, ["z_ao_eur"], "setup")
    assert said["done"] == said["total"] > 0
    marker = pack / REGION_MARKER
    marker.write_text(json.dumps({**json.loads(marker.read_text()), "version": 3}))
    assert why([eur, na]) == (REGION, ["z_ao_eur", "z_ao_na"])


def test_two_regions_each_with_its_list(tmp_path: Path) -> None:
    """Europe and North America in one pack, each region's textures kept in a list of its own:
    North America added later is the only one listed then, each texture with its region. Both
    folders have one name here (z_ao_test), as AutoOrtho's and Live's copies of a region may."""
    eur, na = two_regions(tmp_path)
    pack, lists = tmp_path / "pack", tmp_path / "lists"
    set_up(eur, pack, log=quiet)
    assert len(textures(sources_of_pack(pack), lists=lists)) == 2
    set_up([eur, na], pack, log=quiet)
    both = textures(sources_of_pack(pack), lists=lists)
    assert both.listed == [na] and len(both) == 4  # Europe read from its list
    again = textures(sources_of_pack(pack), lists=lists)
    assert again.listed == [] and list(again.entries()) == list(both.entries())
    regions = {entry.name.removesuffix(".dds"): entry.masks for entry in again.entries()}
    assert regions == {**dict.fromkeys(NAMES, 0), **dict.fromkeys(OTHERS, 1)}
    assert region_list_file(lists, eur) != region_list_file(lists, na)


def live_region(root: Path, region: str, textures: tuple[str, ...]) -> Path:
    """A region Live installed in its folder, as its install leaves it, its marker last."""
    mesh = aoregions.mesh_dir(root, region)
    (mesh / "terrain").mkdir(parents=True)
    for name in textures:
        (mesh / "terrain" / f"{name}.ter").write_text("A\n800\nTERRAIN\n")
    (mesh / aoregions.MARKER).write_text(json.dumps({"id": region, "release": "0.0.51"}))
    return mesh


def test_the_regions_are_read_into_their_lists_before_any_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Windows setup and Live's window read each region a start would use into its list:
    Live's own, and AutoOrtho's where X-Plane is known; each once."""
    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    root = live_root()
    mine = live_region(root, "eur", NAMES)
    xp = tmp_path / "X-Plane 12"
    theirs = xp / "Custom Scenery" / "z_autoortho" / "scenery" / "z_ao_na"
    (theirs / "terrain").mkdir(parents=True)
    for name in OTHERS:
        (theirs / "terrain" / f"{name}.ter").write_text("A\n800\nTERRAIN\n")
    lines: list[str] = []
    session.keep_region_lists(None, lines.append)  # no X-Plane: Live's own regions alone
    assert len(lines) == 1 and lines[0].startswith("z_ao_eur: 2 textures listed in ")
    lines.clear()
    session.keep_region_lists(xp, lines.append)
    assert len(lines) == 1 and lines[0].startswith("z_ao_na: 2 textures listed in ")
    lines.clear()
    session.keep_region_lists(xp, lines.append)
    assert lines == []  # every region read: a start reads lists only
    lists = aoregions.lists_dir(root)
    assert region_list_file(lists, mine).exists() and region_list_file(lists, theirs).exists()


def test_a_region_added_later_keeps_what_is_built(tmp_path: Path) -> None:
    eur, na = two_regions(tmp_path)
    pack = tmp_path / "pack"
    set_up(eur, pack, log=quiet)
    built = pack / "textures" / f"{NAMES[0]}.dds"
    built.write_bytes(b"built for real")
    lines: list[str] = []
    meta = set_up([eur, na], pack, log=lines.append)
    assert any(line.startswith("adding ") for line in lines)  # merged in, not set up again
    assert built.read_bytes() == b"built for real"
    make_squares(pack)
    assert built.read_bytes() == b"built for real"  # a texture built is never made a name
    other = pack / "textures" / f"{OTHERS[0]}.dds"
    assert os.path.samefile(other, pack / neutral_file(0))  # a name of the neutral texture
    assert sources_of(meta) == [str(eur), str(na)]
    assert (pack / REGION_MARKER).exists()
    lines.clear()
    set_up([eur, na], pack, log=lines.append)
    assert lines == []  # nothing to do


def test_the_regions_autoortho_installed(tmp_path: Path) -> None:
    xp = tmp_path / "X-Plane 12"
    scenery = xp / "Custom Scenery" / "z_autoortho" / "scenery"
    for region in ("z_ao_na", "z_ao_eur"):
        (scenery / region / "terrain").mkdir(parents=True)
    (scenery / "z_ao_half").mkdir()  # still downloading: no terrain yet
    (scenery / "other").mkdir()
    # a Live folder of the test's own, empty: not the computer's, where Live may have installed
    # regions (the user's Shadow PC had Europe there, 2026-10-02)
    live = tmp_path / "live"
    assert [p.name for p in default_meshes(xp, live).sources] == ["z_ao_eur", "z_ao_na"]
    assert default_meshes(tmp_path / "nowhere", live).sources == []


def test_lives_own_mesh_comes_before_autoortho_s(tmp_path: Path) -> None:
    """``regions/z_osxp_eur`` first: a square both hold is Live's own; one half unpacked (no
    marker yet) is left out, and so is a region the host's entry kept offers and the disk lacks,
    its squares left to AutoOrtho's regions."""
    from orthostudio.live.aoregions import MARKER, regions_dir

    xp = tmp_path / "X-Plane 12"
    (xp / "Custom Scenery" / "z_autoortho" / "scenery" / "z_ao_eur" / "terrain").mkdir(parents=True)
    live = tmp_path / "live"
    ours = regions_dir(live) / "z_osxp_eur"
    (ours / "terrain").mkdir(parents=True)
    assert [p.name for p in default_meshes(xp, live).sources] == ["z_ao_eur"]
    (ours / MARKER).write_text("{}")
    assert [p.name for p in default_meshes(xp, live).sources] == ["z_osxp_eur", "z_ao_eur"]
    kept = regions_dir(live) / ".lists" / "live.json"
    kept.parent.mkdir()
    kept.write_text(
        json.dumps(
            {
                "format": 3,
                "min_live": __version__,
                "world": "2026-11-18",
                "regions": {
                    "na": {
                        "path": "na/2026-11-18/squares.json",
                        "size": 1,
                        "sha256": "s",
                        "unpacked": 1,
                    }
                },
            }
        )
    )
    assert [p.name for p in default_meshes(xp, live).sources] == ["z_osxp_eur", "z_ao_eur"]


def test_the_page_lists_lives_own_regions_with_their_size(tmp_path: Path) -> None:
    """The window's list of OrthoStudio XP's regions: one here, one on another disk linked from
    Live's folder, both as a released Live installed them: no count of squares until Live's next
    start reads them by square, the size their marker holds; one half unpacked (no marker) left
    out."""
    from orthostudio.live.aoregions import MARKER, regions_dir
    from orthostudio.live.control import our_regions

    live = tmp_path / "live"
    here = regions_dir(live) / "z_osxp_eur"
    (here / "terrain").mkdir(parents=True)
    (here / MARKER).write_text(json.dumps({"release": "osxp-local", "size": 38_000_000_000}))
    other = tmp_path / "other disk" / "z_osxp_na"
    (other / "terrain").mkdir(parents=True)
    (other / MARKER).write_text(json.dumps({"release": "osxp-local"}))
    os.symlink(other, regions_dir(live) / "z_osxp_na")
    (regions_dir(live) / "z_osxp_asi" / "terrain").mkdir(parents=True)
    assert our_regions(live) == [
        {
            "id": "eur",
            "squares": None,
            "size": 38_000_000_000,
            "elsewhere": False,
            "folder": str(regions_dir(live).resolve()),
        },
        {
            "id": "na",
            "squares": None,
            "size": None,
            "elsewhere": True,
            "folder": str(other.parent.resolve()),
        },
    ]


def test_the_mesh_is_placed_file_by_file(tmp_path: Path) -> None:
    """The terrain files and the DSF with their squares, the DSF last, each a clone on the same
    disk."""
    eur = make_source(tmp_path / "eur", tile=(45, 6), textures=NAMES)
    pack = tmp_path / "pack"
    set_up(eur, pack, log=quiet)
    for folder in ("terrain", "Earth nav data"):
        assert not (pack / folder).is_symlink()
    make_squares(pack)
    assert not is_folder_link(pack / "Earth nav data" / "+40+000")
    dsf = pack / dsf_rel_path(45, 6)
    assert dsf.is_file() and not dsf.is_symlink()  # a clone, on the same disk
    ter = pack / "terrain" / f"{NAMES[0]}.ter"
    assert not ter.is_symlink()
    assert ter.read_text() == (eur / "terrain" / f"{NAMES[0]}.ter").read_text()


def _another_disk(monkeypatch, sources: tuple[Path, ...]) -> None:
    """The pack on another disk than ``sources``: no clone nor hard link from them crosses."""
    import errno

    from orthostudio.live import filesystem

    real_clone, real_link = filesystem.clone, os.link

    def across(src) -> bool:
        return any(str(src).startswith(str(s)) for s in sources)

    def no_clone_across(src: str, dst: str) -> None:
        if across(src):
            raise OSError(errno.EXDEV, "cross-device", dst)
        real_clone(src, dst)

    def no_link_across(src, dst, *args, **kwargs) -> None:
        if across(src):
            raise OSError(errno.EXDEV, "cross-device", str(dst))
        real_link(src, dst, *args, **kwargs)

    monkeypatch.setattr(filesystem, "clone", no_clone_across)
    monkeypatch.setattr(os, "link", no_link_across)


def test_a_pack_on_another_disk_links_the_mesh(tmp_path: Path, monkeypatch) -> None:
    """Live's folder on another disk than AutoOrtho's region (an external disk): each DSF is
    linked as its square is made (copied on Windows), in real folders, X-Plane reading it from
    there; the files they name are real files on Live's disk, copies of the small ones, the
    textures Live's own."""
    eur = make_source(tmp_path / "eur", tile=(45, 6), textures=NAMES)
    _another_disk(monkeypatch, (eur,))
    pack = tmp_path / "pack"
    lines: list[str] = []
    set_up(eur, pack, log=lines.append)
    nav = pack / "Earth nav data"
    assert not is_folder_link(nav)
    assert not (pack / "terrain").is_symlink()
    shared = pack / "textures" / "water_transition.png"
    assert shared.is_file() and not shared.is_symlink()  # copied: small
    assert any("copied from another disk" in line for line in lines)
    make_squares(pack)
    assert not is_folder_link(nav / "+40+000")
    dsf, given = pack / dsf_rel_path(45, 6), eur / dsf_rel_path(45, 6)
    if sys.platform == "win32":  # a copy there, never a link (filesystem.place_file)
        assert not dsf.is_symlink() and dsf.read_bytes() == given.read_bytes()
    else:
        assert dsf.is_symlink() and dsf.resolve() == given.resolve()
    ter = pack / "terrain" / f"{NAMES[0]}.ter"
    assert ter.is_file() and not ter.is_symlink()  # X-Plane finds ../textures beside it
    texture = pack / "textures" / f"{NAMES[0]}.dds"
    assert os.path.samefile(texture, pack / neutral_file(0))  # Live's own, on Live's disk


def test_a_region_changed_under_the_pack_sets_it_up_again(tmp_path: Path) -> None:
    """The pack takes the files its DSFs name from the region while Live streams: a region
    installed again or updated must not leave DSFs of before beside .ter files of now. A start
    with X-Plane running on it is refused before (test_no_start_on_a_region_updated_while_xplane_
    runs)."""
    import os
    import time

    eur = make_source(tmp_path / "eur", tile=(45, 6), textures=NAMES)
    pack = tmp_path / "pack"
    set_up(eur, pack, log=quiet)
    lines: list[str] = []
    set_up(eur, pack, log=lines.append)
    assert lines == []  # nothing changed: nothing to do
    time.sleep(0.01)
    (eur / "terrain" / "extra.ter").write_text("A\n800\nTERRAIN\n")  # an update
    os.utime(eur / "terrain")
    set_up(eur, pack, log=lines.append)
    assert any("changed since the pack was set up" in line for line in lines)
    assert any("setting up the region" in line for line in lines)  # its DSFs of before out
    lines.clear()
    set_up(eur, pack, log=lines.append)
    assert lines == []


def test_no_start_without_the_region_the_pack_is_made_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A region taken away: the pack once held every file its DSFs name; now they are made from
    the region while Live streams, so Live says so rather than fly without them."""
    import shutil

    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    xp = make_xplane(tmp_path)
    src = make_source(tmp_path, tile=(45, 6), textures=NAMES)
    options = session.Options(xplane=xp, pack=tmp_path / "pack", source=src, no_plugin=True)
    monkeypatch.setattr(session, "xplane_running", lambda: False)
    from orthostudio.live import winsearch
    from orthostudio.live.pack import live_root

    kept_out: list[Path] = []
    monkeypatch.setattr(winsearch, "keep_out", lambda folder, log=None: kept_out.append(folder))
    session.prepare(options, log=quiet)
    assert kept_out == [live_root()]  # Live's folder out of Windows Search, at every start
    shutil.rmtree(src / "terrain")
    with pytest.raises(session.RefusedError, match="gone or incomplete"):
        session.prepare(options, log=quiet)


def test_a_file_of_the_pack_held_open_refuses_the_start_in_one_sentence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file of Live's pack the system refuses to move (Windows, another program holding it
    open): the start refused in one sentence, never a trace, naming the folder that is there, not
    the place it was being set aside to (the reviews of 2026-11-27)."""
    from orthostudio.live import region, winsearch

    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    xp = make_xplane(tmp_path)
    src = make_source(tmp_path, tile=(45, 6), textures=NAMES)
    options = session.Options(xplane=xp, pack=tmp_path / "pack", source=src, no_plugin=True)
    monkeypatch.setattr(session, "xplane_running", lambda: False)
    monkeypatch.setattr(winsearch, "keep_out", lambda folder, log=None: None)

    pack = tmp_path / "pack"

    def held(*args, **kwargs):  # as os.replace says it: the folder, then where it was going
        raise PermissionError(13, "Access is denied", str(pack / "terrain"), None, str(pack / ".x"))

    monkeypatch.setattr(region, "set_night", held)
    with pytest.raises(session.RefusedError, match="could not be moved") as e:
        session.prepare(options, log=quiet)
    assert str(pack / "terrain") in str(e.value) and str(pack / ".x") not in str(e.value)
    replaced = OSError(13, "Access is denied", str(pack / "tmp"), None, str(pack / "terrain"))
    said = session.held_open(replaced)  # a file replaced: the one there, not its new copy
    assert str(pack / "terrain") in said and str(pack / "tmp") not in said


def test_no_start_while_the_plugin_s_port_is_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another Live, or Windows keeping the port (Hyper-V, WSL): Live does not stream without its
    gate, since the plugin, finding nobody on the port as X-Plane starts, would take Live's
    scenery out of X-Plane."""
    from orthostudio.live import gate, plugin

    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    xp = make_xplane(tmp_path)
    src = make_source(tmp_path, tile=(45, 6), textures=NAMES)
    monkeypatch.setattr(session, "xplane_running", lambda: False)
    monkeypatch.setattr(plugin, "install", lambda xplane, log: True)

    def taken(*args, **kwargs):
        raise PermissionError(10013, "access forbidden by its access permissions")

    monkeypatch.setattr(gate, "Gate", taken)
    with pytest.raises(session.RefusedError, match=r"UDP 49250\) is taken"):
        session.prepare(session.Options(xplane=xp, pack=tmp_path / "pack", source=src), log=quiet)


def test_a_region_put_before_the_others_takes_their_squares(tmp_path: Path) -> None:
    """Live's own mesh comes first (scenery.osxp_regions): added in front of a pack set up from
    AutoOrtho's region, the pack is set up again and its DSFs are the new region's; merged in,
    the DSFs of before stayed, naming terrain files the new region lacks (X-Plane refused the
    pack, 2026-10-18)."""
    theirs = make_source(tmp_path / "theirs", tile=(46, 2))
    ours = make_source(tmp_path / "ours", tile=(46, 2))
    dsf = Path("Earth nav data") / "+40+000" / "+46+002.dsf"
    (ours / dsf).write_bytes((ours / dsf).read_bytes() + b"ours")
    pack = tmp_path / "pack"
    set_up(theirs, pack, log=quiet)
    lines: list[str] = []
    meta = set_up([ours, theirs], pack, log=lines.append)
    assert not any(line.startswith("adding ") for line in lines)
    assert sources_of(meta) == [str(ours), str(theirs)]
    assert ground_of(pack, (46, 2)) == ours / dsf
    make_squares(pack)
    assert (pack / dsf).read_bytes() == (ours / dsf).read_bytes()


def test_a_new_decal_or_roughness_makes_the_pack_s_terrain_files_again(tmp_path: Path) -> None:
    """The .ter files made with another decal, or another roughness of the land, go at a start,
    to be made again as X-Plane comes; the same lines keep them; X-Plane running keeps them until
    the next start, the squares flown meanwhile made with the lines recorded, never the settings'
    (a value changed then put back left some squares apart for good, the review of 2026-11-29);
    the regions' own lines touch nothing."""
    from orthostudio.live.region import (
        TER_LINES_RECORD,
        THEIR_LINES,
        TerLines,
        set_ter_lines,
        ter_lines_on,
    )

    pack = tmp_path / "pack"
    terrain = pack / "terrain"
    terrain.mkdir(parents=True)
    (terrain / "a.ter").write_text("DECAL_LIB lib/g10/decals/maquify_2_green_key.dcl\n")
    said: list[str] = []
    grass = TerLines("grass_and_stony_dirt_1.dcl", 0.5)
    assert ter_lines_on(pack) == THEIR_LINES  # nothing recorded: the regions' own
    set_ter_lines(pack, grass, log=said.append, xplane_running=lambda: True)
    assert (terrain / "a.ter").exists() and ter_lines_on(pack) == THEIR_LINES
    set_ter_lines(pack, grass, log=said.append)
    assert not (terrain / "a.ter").exists() and terrain.is_dir()
    assert json.loads((pack / TER_LINES_RECORD).read_text()) == {
        "decal": "grass_and_stony_dirt_1.dcl",
        "on_water": True,
        "roughness": 0.5,
    }
    assert ter_lines_on(pack) == grass
    (terrain / "b.ter").write_text("made since\n")
    set_ter_lines(pack, grass, log=said.append)
    assert (terrain / "b.ter").exists()
    matte = TerLines("grass_and_stony_dirt_1.dcl", 1.0)
    set_ter_lines(pack, matte, log=said.append, xplane_running=lambda: True)
    assert (terrain / "b.ter").exists() and ter_lines_on(pack) == grass  # flown as the files are
    set_ter_lines(pack, matte, log=said.append)
    assert not (terrain / "b.ter").exists() and ter_lines_on(pack) == matte
    (terrain / "c.ter").write_text("made since\n")
    set_ter_lines(pack, THEIR_LINES, log=said.append)  # the regions' own lines: nothing done
    assert (terrain / "c.ter").exists()
    set_ter_lines(pack, TerLines("", 1.0), log=said.append)  # no decal any more
    assert not (terrain / "c.ter").exists()
    assert json.loads((pack / TER_LINES_RECORD).read_text())["decal"] == ""


def test_the_squares_flown_take_the_lines_the_pack_s_record_says(tmp_path: Path) -> None:
    """A roughness changed while X-Plane ran: the streamer makes the squares flown with the lines
    the pack's files were made with, never the settings' (the review of 2026-11-29)."""
    from live_helpers import FakeDownloader, make_source, set_up
    from orthostudio.live.cache import ChunkCache
    from orthostudio.live.region import TerLines, set_ter_lines
    from orthostudio.live.streamer import Streamer

    pack = tmp_path / "pack"
    set_up(make_source(tmp_path), pack, log=lambda _: None)
    made = TerLines("grass_and_stony_dirt_1.dcl", 0.5)
    set_ter_lines(pack, made, log=lambda _: None)
    (pack / "terrain" / "a.ter").write_text("made with them\n")
    matte = TerLines("grass_and_stony_dirt_1.dcl", 1.0)
    set_ter_lines(pack, matte, log=lambda _: None, xplane_running=lambda: True)
    s = Streamer(pack, ChunkCache(tmp_path / "c.sqlite"), FakeDownloader, log=lambda _: None)
    try:
        assert s.names is not None and s.names.lines == made
    finally:
        s.cache.close()


def test_a_pack_of_before_makes_its_terrain_files_again_once(tmp_path: Path) -> None:
    """A pack whose record said its decal alone (before the roughness, 2026-11-29) makes its .ter
    files again once, at a start with X-Plane not running; meanwhile its squares are made with the
    decal it said and no roughness, as its files are."""
    from orthostudio.live.region import TER_LINES_RECORD, TerLines, set_ter_lines, ter_lines_on

    pack = tmp_path / "pack"
    terrain = pack / "terrain"
    terrain.mkdir(parents=True)
    (terrain / "a.ter").write_text("made before\n")
    record = pack / TER_LINES_RECORD
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"decal": "maquify_2_green_key.dcl", "on_water": True}))
    lines = TerLines("maquify_2_green_key.dcl", 0.5)
    set_ter_lines(pack, lines, log=lambda _: None, xplane_running=lambda: True)
    assert (terrain / "a.ter").exists()
    assert ter_lines_on(pack) == TerLines("maquify_2_green_key.dcl", None)
    set_ter_lines(pack, lines, log=lambda _: None)
    assert not (terrain / "a.ter").exists() and ter_lines_on(pack) == lines


def test_live_s_ground_roughness_is_x_plane_s_unless_chosen() -> None:
    """0.5 as X-Plane's own ground; 0.5 to 1.0 by tenths, as Build's setting; else refused."""
    from pydantic import ValidationError

    from orthostudio.live.settings import LiveSettings

    assert LiveSettings().ground_roughness == 0.5
    assert LiveSettings(ground_roughness=1).ground_roughness == 1.0  # the window's JSON for 1.0
    for wrong in (0.4, 0.75, 1.1):
        with pytest.raises(ValidationError):
            LiveSettings(ground_roughness=wrong)


def test_live_s_decal_is_one_of_osxp_s() -> None:
    from orthostudio.live.settings import LIVE_DECAL, LiveSettings

    assert LiveSettings().decal == LIVE_DECAL == "maquify_2_green_key.dcl"
    assert LiveSettings(decal="").decal == ""
    with pytest.raises(ValueError):
        LiveSettings(decal="rail_dry_grd.dcl")


def test_a_set_up_stopped_midway_does_not_refuse_the_next(tmp_path: Path) -> None:
    """``Earth nav data.old`` left by a set-up stopped while taking it away (a Ctrl-C) goes
    first: renamed onto, it refused the start with "Directory not empty"."""
    from orthostudio.live.region import _new_dir

    pack = tmp_path / "pack"
    dst = pack / "Earth nav data"
    (dst / "+40+000").mkdir(parents=True)
    (dst / "+40+000" / "+45+005.dsf").write_bytes(b"before")
    left = pack / "Earth nav data.old" / "+30+000"
    left.mkdir(parents=True)
    (left / "+35+005.dsf").write_bytes(b"left")
    _new_dir(dst, log=lambda _: None)
    assert not (pack / "Earth nav data.old").exists()
    assert dst.is_dir() and not any(dst.iterdir())


def test_a_region_updated_drops_the_textures_no_square_names_any_more(tmp_path: Path) -> None:
    """An update of a region names some textures no more: set up again, the pack deletes those it
    built, with their night textures and water photos, and forgets them in its record, so that
    they no longer take Live's space; night textures of no texture go too, and every water photo,
    made again with its square, is forgotten with it."""
    import time

    from orthostudio.live.names import night_name
    from orthostudio.live.pack import load_built, save_built
    from orthostudio.live.region import NIGHT_FOLDER
    from orthostudio.live.waterphoto import water_name

    eur = make_source(tmp_path / "eur", tile=(46, 2), textures=NAMES)  # the textures' square
    pack = tmp_path / "pack"
    set_up(eur, pack, log=quiet)
    textures, night = pack / "textures", pack / NIGHT_FOLDER
    night.mkdir(exist_ok=True)
    kept, gone, orphan = (f"{n}.dds" for n in (*NAMES, "23296_33184_BI16"))
    for name in (kept, gone):
        (textures / name).write_bytes(b"built")
        (textures / water_name(name)).write_bytes(b"water")
        (night / night_name(name)).write_bytes(b"lit")
    (night / night_name(orphan)).write_bytes(b"lit, its texture long gone")
    save_built(
        pack,
        {
            "textures": {kept: 0, gone: 0},
            "seen": {kept: 1, gone: 1},
            "lit": {kept: 2, gone: 2, orphan: 2},
            "water": {kept: 1, gone: 1},
            "patchy": [gone],
            "copied": [gone],
        },
    )
    time.sleep(0.01)
    for ter in (f"{NAMES[1]}.ter", f"{NAMES[1]}_water_overlay.ter"):  # the update: one gone
        (eur / "terrain" / ter).unlink()
    os.utime(eur / "terrain")
    lines: list[str] = []
    set_up(eur, pack, log=lines.append, lists=tmp_path / "lists")
    assert (textures / kept).exists() and (night / night_name(kept)).exists()
    assert not (textures / gone).exists() and not (night / night_name(gone)).exists()
    assert not (night / night_name(orphan)).exists()
    assert not (textures / water_name(kept)).exists()  # made again with its square
    meta = load_built(pack)
    assert meta["textures"] == {kept: 0} and meta["seen"] == {kept: 1}
    assert meta["lit"] == {kept: 2} and meta["water"] == {}
    assert meta["patchy"] == [] and meta["copied"] == []
    assert any("no square names any more" in line for line in lines)


def test_a_region_away_for_a_while_loses_nothing(tmp_path: Path) -> None:
    """A region only away (another tool's mesh on a disk unplugged): the pack is set up again
    without it, and the textures built on its squares stay, recorded, for its return."""
    from orthostudio.live.pack import load_built, save_built

    eur = make_source(tmp_path / "eur", tile=(46, 2), textures=NAMES)
    other = make_source(tmp_path / "other", tile=(45, 6), textures=("23968_33424_BI16",))
    pack = tmp_path / "pack"
    set_up([eur, other], pack, log=quiet)
    kept = pack / "textures" / "23968_33424_BI16.dds"
    kept.write_bytes(b"built")
    save_built(pack, {"textures": {kept.name: 0}, "seen": {kept.name: 1}})
    set_up([eur], pack, log=quiet)  # the other one's disk unplugged
    assert kept.read_bytes() == b"built"
    assert load_built(pack)["textures"] == {kept.name: 0}


def test_the_shared_files_follow_their_region(tmp_path: Path) -> None:
    """``water_transition.png`` and the other files every square may name: placed again where an
    update of the region brought another, the first region's where two have one."""
    import time

    eur = make_source(tmp_path / "eur", tile=(45, 6), textures=NAMES)
    na = make_source(tmp_path / "na", tile=(46, 2), textures=OTHERS)
    (na / "textures" / "water_transition.png").write_bytes(b"\x89PNG of the second region")
    pack = tmp_path / "pack"
    set_up([eur, na], pack, log=quiet)
    shared = pack / "textures" / "water_transition.png"
    assert shared.read_bytes() == b"\x89PNG fake"
    time.sleep(0.01)
    new = eur / "textures" / "water_transition.png.new"
    new.write_bytes(b"\x89PNG of the update")
    os.replace(new, eur / "textures" / "water_transition.png")  # unpacked, a file of its own
    os.utime(eur / "terrain")
    set_up([eur, na], pack, log=quiet)
    assert shared.read_bytes() == b"\x89PNG of the update"


def test_no_start_on_a_region_updated_while_xplane_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A start first puts each update waiting whole in place, X-Plane not running; with X-Plane
    running it leaves them waiting, and a region that changed since the pack was set up refuses
    the start, as a new zoom does: X-Plane may be reading the region of before."""
    import time

    from orthostudio.live import osxpregions, winsearch
    from orthostudio.live.filesystem import folder_link

    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    xp = make_xplane(tmp_path)
    src = make_source(tmp_path, tile=(45, 6), textures=NAMES)
    pack = tmp_path / "pack"
    options = session.Options(xplane=xp, pack=pack, source=src, no_plugin=True)
    monkeypatch.setattr(winsearch, "keep_out", lambda folder, log=None: None)
    settled: list[bool] = []
    monkeypatch.setattr(osxpregions, "settle", lambda root, log, swap: settled.append(swap))
    monkeypatch.setattr(session, "xplane_running", lambda: False)
    session.prepare(options, log=quiet)
    assert settled == [True]  # X-Plane not running: the updates put in place first
    link = xp / "Custom Scenery" / "z_osxp_live"
    if not is_folder_link(link):
        folder_link(pack, link)  # as Live links it here
    monkeypatch.setattr(session, "is_installed", lambda *a: True)
    monkeypatch.setattr(session, "xplane_running", lambda: True)
    session.prepare(options, log=quiet)  # nothing changed: it may run
    assert settled == [True, False]
    time.sleep(0.01)
    (src / "terrain" / "extra.ter").write_text("A\n800\nTERRAIN\n")  # an update
    os.utime(src / "terrain")
    with pytest.raises(session.RefusedError, match="set up again since its last start"):
        session.prepare(options, log=quiet)
    monkeypatch.setattr(session, "xplane_running", lambda: False)
    session.prepare(options, log=quiet)  # X-Plane quit: the pack set up again
    monkeypatch.setattr(session, "xplane_running", lambda: True)
    session.prepare(options, log=quiet)


def test_a_region_updated_and_one_added_before_a_start(tmp_path: Path) -> None:
    """Europe's update waited while X-Plane ran, North America installed meanwhile: the next start
    puts the update in place and adds the new region. The pack is set up again whole, never the
    new region merged alone beside Europe's DSFs of before."""
    import shutil

    regions = tmp_path / "regions"
    regions.mkdir()
    eur = make_source(tmp_path / "a", tile=(45, 6)).rename(regions / "z_osxp_eur")
    pack = tmp_path / "pack"
    set_up([eur], pack, log=quiet)
    dsf = "Earth nav data/+40+000/+45+006.dsf"
    update = make_source(tmp_path / "b", tile=(45, 6))
    (update / dsf).write_bytes(b"the update's DSF")
    eur.rename(regions / ".z_osxp_eur.old")  # the update put in place
    update.rename(eur)
    shutil.rmtree(regions / ".z_osxp_eur.old")
    os.utime(eur / "Earth nav data", (2_000_000_000, 2_000_000_000))
    na = make_source(tmp_path / "c", tile=(46, 7)).rename(regions / "z_osxp_na")
    lines: list[str] = []
    set_up([eur, na], pack, log=lines.append)
    make_squares(pack)
    assert (pack / dsf).read_bytes() == b"the update's DSF"
    assert (pack / "Earth nav data/+40+000/+46+007.dsf").exists()
    assert any("changed since the pack was set up" in line for line in lines)


def test_autoortho_s_regions_put_in_front_through_other_meshes_are_counted_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AutoOrtho's own folder in X-Plane chosen in « Other meshes » to keep its mesh: behind Live
    its region stays at its place among the regions, Live's mesh first; its squares put in front of
    Live (« All in front »), the region is taken once, at that place, the squares in front naming
    it, so that they are AutoOrtho's, never Live's, whatever way the folder was written (a link to
    it). A folder of its own (a copy elsewhere) stays a mesh of its own."""
    from tests.test_live_other_mesh import mesh
    from tests.test_live_overlays import xplane

    from live_helpers import save_settings
    from orthostudio.live.aoregions import MARKER, regions_dir
    from orthostudio.live.filesystem import folder_link
    from orthostudio.live.settings import LiveSettings

    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    xp = xplane(tmp_path, ["SCENERY_PACK *GLOBAL_AIRPORTS*"])
    ao_dir = xp / "Custom Scenery" / "z_autoortho" / "scenery"
    alps, beside = (46, 2), (45, 6)
    theirs = mesh(ao_dir / "z_ao_eur", squares=(alps, beside))
    live = tmp_path / "live"
    ours = mesh(regions_dir(live) / "z_osxp_eur", squares=(alps, beside))
    (ours / MARKER).write_text("{}")
    held = {str(ours): frozenset({alps, beside})}
    names = ["+46+002", "+45+006"]

    def owner_of(meshes: Meshes, square) -> Path:
        return meshes.sources[owners(meshes.sources, held, meshes.front)[square]]

    for chosen in (ao_dir, tmp_path / "through a link"):
        if chosen != ao_dir:
            folder_link(ao_dir, chosen)
        save_settings(LiveSettings(other_meshes=[str(chosen)]))
        behind = default_meshes(xp, live)
        assert behind.sources == [ours, theirs] and behind.front == {}
        assert owner_of(behind, alps) == ours
        save_settings(LiveSettings(other_meshes=[str(chosen)], other_mesh_front=names))
        ahead = default_meshes(xp, live)
        assert ahead.sources == [ours, theirs]  # once
        assert ahead.front == {alps: theirs, beside: theirs}
        assert owner_of(ahead, alps) == owner_of(ahead, beside) == theirs
    copy = mesh(tmp_path / "Copy" / "z_ao_eur", squares=(alps,))
    save_settings(LiveSettings(other_meshes=[str(tmp_path / "Copy")], other_mesh_front=names[:1]))
    elsewhere = default_meshes(xp, live)
    assert elsewhere.sources == [ours, theirs, copy] and elsewhere.front == {alps: copy}


def test_no_start_on_a_mesh_changed_while_xplane_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pack made from one folder, the start reading the region from another (another tool's
    folder put first): refused with X-Plane running, as a zoom changed is, in plain words, the
    pack never set up again under it; with X-Plane closed, set up again.
    A region only added after the others is merged in, as before; one put first sets the pack up
    again."""

    new = make_source(tmp_path / "new", tile=(45, 6), textures=NAMES)
    old = make_source(tmp_path / "old", tile=(45, 6), textures=NAMES)
    pack = tmp_path / "pack"
    set_up([new], pack, log=quiet)
    assert not to_redo([new], pack) and not to_redo([new, old], pack)  # added: merged
    assert to_redo([old], pack) and to_redo([old, new], pack)  # another comes first
    switched = dataclasses.replace(under_x_plane(tmp_path, monkeypatch, pack), source=old)
    with pytest.raises(session.RefusedError, match="Live's scenery must be set up again") as e:
        session.prepare(switched, log=quiet)
    said = str(e.value)
    # the folder of before on the disk: no disk to connect (test_live_front, a mesh gone)
    assert said.endswith("Quit X-Plane, then start again")
    assert "z_ao_test" not in said
    assert sources_of_pack(pack) == [new]  # the pack as X-Plane found it
    monkeypatch.setattr(session, "xplane_running", lambda: False)
    session.prepare(switched, log=quiet)  # X-Plane closed: set up again from the other folder
    assert sources_of_pack(pack) == [old]


def test_a_deleted_region_s_dsfs_leave_the_pack_never_another_mesh_s(tmp_path: Path) -> None:
    """« Supprimer » on a region of Live's own mesh: the pack's DSFs that region gave go with it,
    those of the squares it held as the pack was set up; left, the next start counted their mesh
    as there and was ready at once, every texture « Late » (2026-11-26). A square in front of Live
    keeps its other mesh's DSF, and a square the region downloaded since the pack was set up the
    DSF AutoOrtho's region gave there."""
    from orthostudio.live.region import REGION_MARKER, REGION_VERSION, drop_dsfs_of

    pack = tmp_path / "pack"
    eur = tmp_path / "regions" / "z_osxp_eur"  # its folder still there: dropped before deleted
    (eur / "Earth nav data" / "+40+000").mkdir(parents=True)
    for name in ("+45+005", "+45+006", "+46+007"):  # +46+007 downloaded since the set-up
        (eur / "Earth nav data" / "+40+000" / f"{name}.dsf").write_bytes(b"XPLNEDSF")
    ao = tmp_path / "ao" / "z_ao_eur"
    (ao / "Earth nav data" / "+40+000").mkdir(parents=True)
    (ao / "Earth nav data" / "+40+000" / "+46+007.dsf").write_bytes(b"ao")
    (pack / REGION_MARKER).parent.mkdir(parents=True)
    marker = {
        "sources": [str(eur), str(ao)],
        "held": {str(eur): ["+45+005", "+45+006"]},
        "front": {"+45+006": {"source": str(ao), "size": 2, "mtime_ns": 0}},
        "version": 3,  # a pack of before: its folders may be links into a region's own
    }
    (pack / REGION_MARKER).write_text(json.dumps(marker))
    tens = pack / "Earth nav data" / "+40+000"
    tens.mkdir(parents=True)
    for name in ("+45+005", "+45+006", "+46+007"):
        (tens / f"{name}.dsf").write_bytes(b"XPLNEDSF")
    assert drop_dsfs_of(pack, eur) == 0  # its next start takes every DSF out
    (pack / REGION_MARKER).write_text(json.dumps({**marker, "version": REGION_VERSION}))
    assert drop_dsfs_of(pack, eur) == 1
    assert not (tens / "+45+005.dsf").exists()  # Live's own, its region deleted
    assert (tens / "+45+006.dsf").exists() and (tens / "+46+007.dsf").exists()
    assert drop_dsfs_of(pack, eur) == 0


def test_a_square_of_before_changes_by_its_mesh_and_masks_never_by_its_overlay() -> None:
    """A region by square: a square of before changes when its mesh is of another world, its river
    masks come, or it goes; its overlay coming or changing sets nothing up again (Live's overlay
    pack apart, placed at each start); a new square only adds."""
    from orthostudio.live.region import _changed

    was = {"+45+006": {"mesh": "2026-11-18"}}
    assert not _changed(was, {"+45+006": {"mesh": "2026-11-18", "overlay": "2026-11-18"}})
    assert not _changed(was, {**was, "+45+007": {"mesh": "2026-11-18"}})  # a new square
    assert _changed(was, {"+45+006": {"mesh": "2026-11-18", "rivers": "2026-11-18"}})
    assert _changed(was, {"+45+006": {"mesh": "2026-12-01"}})
    assert _changed(was, {})  # the square gone
