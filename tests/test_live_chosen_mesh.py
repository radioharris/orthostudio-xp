# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Another tool's mesh of a continent or the world chosen as the ground (``LiveSettings.mesh``
"folder"), in AutoOrtho's format or in XPME's: a pack naming its terrain files in its DSFs alone,
its water masks in ``_textures``. Live reads the names once, makes the files in its own pack, takes
the masks as they are, and puts that mesh, and its roads, before its own."""

from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from live_helpers import (
    atom,
    fake_dsf,
    make_source,
    make_squares,
    make_xplane,
    put,
    save_settings,
    set_up,
)
from orthostudio.install.dsf_head import dsf_terrains
from orthostudio.live import control, overlays, scenery, session
from orthostudio.live.names import (
    LAND,
    SEA,
    folder_now,
    made_ter,
    named_in_dsfs,
    one_region,
    terrain_folder,
)
from orthostudio.live.scenery import NOTHING_READ, read_packs
from orthostudio.live.settings import LiveSettings

SQUARE = (46, 6)
NAME = "23248_33872_BI16"  # a texture of +46+006, as XPME's DSF there names it
MASK = "23248_33872_ZL16.png"


def xpme(
    pack: Path, squares=(SQUARE,), names=(NAME,), zipped: bool = False, masks: str = "_textures"
) -> Path:
    """A pack in XPME's layout: DSFs naming terrain files it does not hold (its ``terrain``
    folder empty), ``water_transition.png`` in ``_textures``, its water masks in ``masks``:
    ``_textures``, or ``textures`` as an older version left them."""
    terrains = ["terrain_Water"]
    for name in names:
        terrains += [f"terrain/{name}.ter", f"terrain/{name}_sea_overlay.ter"]
    for square in squares:
        path = put(pack, square, fake_dsf(terrains))
        if zipped:
            seven_zip(path)
    (pack / "terrain").mkdir(parents=True, exist_ok=True)
    (pack / "_textures").mkdir(exist_ok=True)
    (pack / "_textures" / "water_transition.png").write_bytes(b"\x89PNG fake")
    (pack / masks).mkdir(exist_ok=True)
    for name in names:
        y, x, _ = name.split("_")
        (pack / masks / f"{y}_{x}_ZL16.png").write_bytes(b"\x89PNG mask")
    return pack


def seven_zip(path: Path) -> None:
    """``path`` as X-Plane's scenery and XPME's keep a DSF: in a 7z archive of its name."""
    import py7zr

    plain = path.with_suffix(".plain")
    path.rename(plain)
    with py7zr.SevenZipFile(path, "w") as archive:
        archive.write(plain, arcname=path.name)
    plain.unlink()


def overlay_dsf() -> bytes:
    """An overlay DSF made by another tool than X-Plane's own (no ``sim/creation_agent`` of
    X-Plane's)."""
    props = b"sim/overlay\x001\x00sim/creation_agent\x00XPME\x00"
    return b"XPLNEDSF" + struct.pack("<i", 1) + atom(b"HEAD", atom(b"PROP", props))


def files_of(folder: Path) -> dict[str, int]:
    """Every file under ``folder``, with its size: what a test compares before and after."""
    return {
        str(Path(root, name).relative_to(folder)): os.path.getsize(Path(root, name))
        for root, _, names in os.walk(folder)
        for name in names
    }


@pytest.fixture(autouse=True)
def looked_at_anew(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test's folders looked at, not those kept from another test."""
    monkeypatch.setattr(scenery, "_found", (0.0, (), NOTHING_READ))


@pytest.mark.parametrize("zipped", [False, True])
def test_the_terrain_files_a_dsf_names_read_from_its_start(tmp_path: Path, zipped: bool) -> None:
    pack = xpme(tmp_path / "XPME_Europe", zipped=zipped)
    dsf = next((pack / "Earth nav data").glob("*/*.dsf"))
    assert dsf_terrains(dsf) == [
        "terrain_Water",
        f"terrain/{NAME}.ter",
        f"terrain/{NAME}_sea_overlay.ter",
    ]
    broken = tmp_path / "broken.dsf"
    broken.write_bytes(b"7z\xbc\xaf\x27\x1c broken")
    assert dsf_terrains(broken) == []  # not a DSF
    with pytest.raises(OSError):  # not readable: never taken for a DSF naming none
        dsf_terrains(tmp_path / "gone.dsf")


def test_a_pack_naming_its_terrain_in_its_dsfs_is_a_mesh(tmp_path: Path) -> None:
    """XPME's pack is ground Live streams onto, and the overlay pack ``XPME_Overlays`` beside it
    its roads. A pack laid out so whose DSFs name no photo (library terrain only) is not ground."""
    folder = tmp_path / "XPME"
    pack = xpme(folder / "XPME_Europe")
    put(folder / "XPME_Overlays", SQUARE, overlay_dsf())
    assert named_in_dsfs(pack) and terrain_folder(pack) == pack / "Earth nav data"
    assert scenery._why_not_streamed(pack) is None
    kinds = {p.path.name: p.kind for p in read_packs(folder)}
    assert kinds == {"XPME_Europe": scenery.GROUND, "XPME_Overlays": scenery.ROADS}
    put(pack, (45, 5), fake_dsf(["terrain_Water"]))  # first, the open sea: X-Plane's water alone
    assert scenery._why_not_streamed(pack) is None
    bare = tmp_path / "bare"
    put(bare, SQUARE, fake_dsf(["terrain_Water", "terrain/lib_land.ter"]))
    (bare / "_textures").mkdir()
    assert scenery._why_not_streamed(bare) == "no_photos"


def test_its_terrain_listed_from_its_dsfs_once(tmp_path: Path) -> None:
    """Its textures from the names its DSFs give, kept while its DSFs stay as they are; an update
    unpacking a DSF over the one of before (same name, folder untouched) lists it again."""
    pack = xpme(tmp_path / "XPME_Europe")
    lists = tmp_path / "lists"
    first = one_region(pack, lists)
    assert first.listed and first.squares == {"46,6": {f"{NAME}.dds": LAND | SEA}}
    assert not one_region(pack, lists).listed  # kept
    before = folder_now(pack)
    dsf = next((pack / "Earth nav data").glob("*/*.dsf"))
    dsf.write_bytes(fake_dsf(["terrain_Water", f"terrain/{NAME}.ter"]))
    assert folder_now(pack) != before
    again = one_region(pack, lists)
    assert again.listed and again.squares == {"46,6": {f"{NAME}.dds": LAND}}
    dsf.unlink()
    dsf.mkdir()  # a DSF that cannot be read: no list, rather than one kept without its square
    with pytest.raises(OSError):
        one_region(pack, lists)


@pytest.mark.parametrize("masks", ["_textures", "textures"])
def test_its_files_made_in_live_s_pack_its_folder_untouched(tmp_path: Path, masks: str) -> None:
    """A square of XPME's: its terrain files made in Live's pack from their names, as Live's own
    mesh's; its water mask taken from ``_textures``, or from the ``textures`` of an older version,
    ``water_transition.png`` too; its DSF last; nothing written in XPME's folder."""
    xpme_pack = xpme(tmp_path / "XPME_Europe", masks=masks)
    before = files_of(xpme_pack)
    pack = tmp_path / "pack"
    set_up(xpme_pack, pack, log=lambda _: None)
    make_squares(pack)
    land = (pack / "terrain" / f"{NAME}.ter").read_text()
    made = made_ter(f"{NAME}.ter").decode()
    assert land.splitlines()[:5] == made.splitlines()[:5]  # its head as Live's own mesh's
    assert f"../textures/{NAME}.dds" in land
    sea = (pack / "terrain" / f"{NAME}_sea_overlay.ter").read_text()
    assert f"BORDER_TEX ../textures/{MASK}" in sea
    assert (pack / "textures" / MASK).read_bytes() == b"\x89PNG mask"
    assert (pack / "textures" / "water_transition.png").read_bytes() == b"\x89PNG fake"
    assert (pack / "Earth nav data" / "+40+000" / "+46+006.dsf").exists()
    assert files_of(xpme_pack) == before


def a_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **settings) -> Path:
    """Live's home with ``settings`` saved, X-Plane closed: X-Plane's folder."""
    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setattr(session, "xplane_running", lambda: False)
    save_settings(LiveSettings(**settings))
    return make_xplane(tmp_path)


def test_the_mesh_chosen_comes_first_and_its_roads(tmp_path: Path, monkeypatch) -> None:
    """Chosen as the ground, XPME's mesh comes before every region and folder; a folder of a few
    squares it has comes behind it, but on the squares put in front; its roads before Live's."""
    folder = tmp_path / "XPME"
    chosen = xpme(folder / "XPME_Europe", squares=(SQUARE, (46, 7)))
    roads = folder / "XPME_Overlays"
    put(roads, SQUARE, overlay_dsf())
    patch = tmp_path / "patch"
    make_source(patch, tile=(46, 7))
    xp = a_home(
        tmp_path,
        monkeypatch,
        mesh="folder",
        mesh_folder=str(folder),
        other_meshes=[str(patch)],
    )
    from orthostudio.live.pack import default_pack_dir, live_root

    found = scenery.other_mesh_found(xp, live_root(), pack=default_pack_dir())
    assert found.chosen_meshes == [chosen] and found.chosen_overlays == [roads]
    meshes = scenery.default_meshes(xp, other=found)
    # the first DSF of a square wins: the patch's +46+007 behind the mesh chosen
    assert meshes.sources == [chosen, patch / "z_ao_test"] and meshes.front == {}
    folders = overlays.overlay_folders(xp, meshes.sources, live_root(), first=[roads])
    assert folders[0] == roads
    save_settings(
        LiveSettings(
            mesh="folder",
            mesh_folder=str(folder),
            other_meshes=[str(patch)],
            other_mesh_front=["+46+007"],
        )
    )
    monkeypatch.setattr(scenery, "_found", (0.0, (), NOTHING_READ))
    front = scenery.default_meshes(xp).front
    assert front == {(46, 7): patch / "z_ao_test"}  # a square put in front: the patch's


def test_a_start_on_the_mesh_chosen(tmp_path: Path, monkeypatch) -> None:
    """A start sets the pack up from the mesh chosen first, says what it takes there, and keeps
    its roads for the overlays put in with each square."""
    folder = tmp_path / "XPME"
    chosen = xpme(folder / "XPME_Europe")
    roads = folder / "XPME_Overlays"
    put(roads, SQUARE, overlay_dsf())
    xp = a_home(tmp_path, monkeypatch, mesh="folder", mesh_folder=str(folder))
    said: list[str] = []
    monkeypatch.setattr(session, "_overlays", lambda *args, **kwargs: None)
    options = session.Options(xplane=xp, pack=tmp_path / "pack", no_plugin=True)
    prepared = session.prepare(options, log=said.append)
    assert prepared.sources[0] == chosen and prepared.chosen_overlays == [roads]
    assert (
        f"the mesh chosen: {folder}: XPME_Europe; roads, forests and buildings: XPME_Overlays"
        in said
    )


@pytest.mark.parametrize("there", [False, True])
def test_a_start_refuses_the_mesh_chosen_missing(tmp_path: Path, monkeypatch, there) -> None:
    """Its disk unplugged, or a folder holding no mesh Live can use: no start, rather than a flight
    on another mesh without a word."""
    folder = tmp_path / "XPME"
    if there:
        folder.mkdir()
    xp = a_home(tmp_path, monkeypatch, mesh="folder", mesh_folder=str(folder))
    options = session.Options(xplane=xp, pack=tmp_path / "pack", no_plugin=True)
    words = "holds no mesh Live can use" if there else "is not there"
    with pytest.raises(session.RefusedError, match=words):
        session.prepare(options, log=lambda _: None)


@pytest.mark.parametrize(
    ("platform", "example"),
    [("win32", "D:\\Mesh"), ("darwin", "/Volumes/Disk/Mesh"), ("linux", "/mnt/disk/Mesh")],
)
def test_a_relative_folder_is_refused_with_this_system_s_example(monkeypatch, platform, example):
    """The words of the refusal give a full path as this system writes one."""
    monkeypatch.setattr(sys, "platform", platform)
    with pytest.raises(ValidationError) as refused:
        LiveSettings(mesh="folder", mesh_folder="XPME")
    assert refused.value.errors()[0]["msg"].endswith(f"a full path is needed, such as {example}")


def test_the_setting_and_what_the_window_says(tmp_path: Path, monkeypatch) -> None:
    """A relative folder: refused. Chosen, the Settings say what Live takes there; on Live's
    mesh, nothing."""
    folder = tmp_path / "XPME"
    xpme(folder / "XPME_Europe")
    put(folder / "XPME_Overlays", SQUARE, overlay_dsf())
    a_home(tmp_path, monkeypatch, mesh_folder=str(folder))
    assert control._chosen_said(None) is None  # kept, Live's mesh chosen
    save_settings(LiveSettings(mesh="folder", mesh_folder=str(folder)))
    monkeypatch.setattr(scenery, "_found", (0.0, (), NOTHING_READ))
    assert control._chosen_said(None) == {
        "folder": str(folder),
        "squares": 1,
        "overlays": ["XPME_Overlays"],
        "unused": None,
    }
    save_settings(LiveSettings(mesh="folder", mesh_folder=f"{tmp_path}/gone/"))
    monkeypatch.setattr(scenery, "_found", (0.0, (), NOTHING_READ))
    said = control._chosen_said(None)
    assert said is not None and said["unused"] == "gone"
    assert said["folder"] == str(tmp_path / "gone")  # saved as Live reads it, no slash at its end


def test_a_dsf_gone_from_the_mesh_keeps_the_window_answering(tmp_path: Path) -> None:
    """A DSF of XPME's that cannot be read once the pack is set up from it (a broken link, a file
    gone during an update): the window's checks say the pack is not ready, the start stops on it
    naming the file; nothing raised to the window."""
    from orthostudio.live.scenery import Meshes

    xpme_pack = xpme(tmp_path / "XPME_Europe")
    pack = tmp_path / "pack"
    set_up(xpme_pack, pack, log=lambda _: None)
    dsf = next((xpme_pack / "Earth nav data").glob("*/*.dsf"))
    dsf.unlink()
    dsf.symlink_to(tmp_path / "nowhere.dsf")
    assert session.region_ready(pack, Meshes([xpme_pack], {})) is False
