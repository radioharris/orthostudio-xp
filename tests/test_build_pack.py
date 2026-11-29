# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The scenery pack and its installation: layout, manifest
round trip, ``.bak``, stale files, intact checks, install receipt on a temporary Custom Scenery."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from orthostudio.errors import OsxpError
from orthostudio.install import packs
from orthostudio.install.scenery_packs import SceneryPacks
from orthostudio.model import TileRef
from orthostudio.pipeline.pack import (
    ArtefactEntry,
    PackManifest,
    install_is_intact,
    install_receipt,
    pack_dir_name,
    pack_is_intact,
    read_manifest,
    write_pack,
)

T = TileRef(43, 5)
INI = (
    b"I\n1000 Version\nSCENERY\n\n"
    b"SCENERY_PACK Custom Scenery/Airport A/\n"
    b"SCENERY_PACK *GLOBAL_AIRPORTS*\n"
    b"SCENERY_PACK Custom Scenery/yAutoOrtho_Overlays/\n"
    b"SCENERY_PACK Custom Scenery/z_autoortho/\n"
)


@pytest.fixture
def artefacts(tmp_path: Path) -> dict[str, Path]:
    dsf_dir = tmp_path / "dsf"
    (dsf_dir / "terrain").mkdir(parents=True)
    (dsf_dir / f"{T.name}.dsf").write_bytes(b"XPLNEDSF" + b"\0" * 100)
    (dsf_dir / "terrain" / "6000_8448_BI14.ter").write_text("A\n800\nTERRAIN\n")
    (dsf_dir / "terrain" / "6000_8448_BI14_sea_overlay.ter").write_text("A\n800\nTERRAIN\nWET\n")
    tex_dir = tmp_path / "tex"
    (tex_dir / "textures").mkdir(parents=True)
    (tex_dir / "textures" / "6000_8448_BI14.dds").write_bytes(b"DDS " + b"\1" * 64)
    (tex_dir / "textures" / "water_transition.png").write_bytes(b"\x89PNG")
    overlay = tmp_path / "overlay.dsf"
    overlay.write_bytes(b"XPLNEDSF" + b"\2" * 50)
    return {"dsf": dsf_dir, "tex": tex_dir, "overlay": overlay}


def test_write_pack_writes_the_tile_settings(tmp_path: Path, artefacts: dict[str, Path]) -> None:
    """``tile_settings.cfg`` next to ``orthostudio.toml``: the 44 tile variables the build
    consumed, listed in the manifest and checked by ``pack_is_intact``."""
    from orthostudio.tilefiles import parse_tile_cfg, tile_cfg_text, tile_cfg_values

    cfg = tile_cfg_text(tile_cfg_values(provider="BI", zl=14))
    out = tmp_path / "out"
    files = write_pack(
        out, T, dsf_dir=artefacts["dsf"], textures_dir=artefacts["tex"],
        overlay_file=artefacts["overlay"], tile_cfg=cfg,
    )  # fmt: skip
    assert files.cfg == files.pack_dir / "tile_settings.cfg"
    assert files.cfg.read_text() == cfg and "default_zl=14\n" in cfg
    again = write_pack(
        out, T, dsf_dir=artefacts["dsf"], textures_dir=artefacts["tex"],
        overlay_file=artefacts["overlay"], tile_cfg=cfg,
    )  # fmt: skip
    assert again.changed == 0
    settings = parse_tile_cfg(files.cfg.read_text(), strict=True)
    assert (settings["default_website"], settings["default_zl"]) == ("BI", 14)
    manifest = PackManifest(T.name, "BI", 14, {}, {
        "dsf": T.dsf_relpath.as_posix(), "dsf_size": files.dsf_size, "textures": 1,
        "terrain": 2, "overlay": "", "cfg": "tile_settings.cfg",
    })  # fmt: skip
    (files.pack_dir / "orthostudio.toml").write_text(manifest.to_toml())
    assert pack_is_intact(files.pack_dir, manifest)
    files.cfg.unlink()
    assert not pack_is_intact(files.pack_dir, manifest)


def test_write_pack_layout_links_and_bak(tmp_path: Path, artefacts: dict[str, Path]) -> None:
    out = tmp_path / "out"
    files = write_pack(
        out, T, dsf_dir=artefacts["dsf"], textures_dir=artefacts["tex"],
        overlay_file=artefacts["overlay"],
    )  # fmt: skip
    pack = out / pack_dir_name(T)
    assert files.pack_dir == pack and files.textures == 1 and files.terrain == 2
    assert files.changed == 6 and files.removed == 0  # dsf, 2 ter, dds, png, overlay
    dsf = pack / T.dsf_relpath
    assert dsf.read_bytes() == (artefacts["dsf"] / f"{T.name}.dsf").read_bytes()
    assert os.path.samefile(dsf, artefacts["dsf"] / f"{T.name}.dsf")  # hard link
    assert (pack / "textures" / "6000_8448_BI14.dds").is_file()
    assert (pack / "textures" / "water_transition.png").is_file()
    assert files.overlay == out / "yOrthoStudio_Overlays" / T.dsf_relpath
    assert files.overlay.is_file()
    # unchanged rerun: nothing rewritten
    again = write_pack(
        out, T, dsf_dir=artefacts["dsf"], textures_dir=artefacts["tex"],
        overlay_file=artefacts["overlay"],
    )  # fmt: skip
    assert again.changed == 0 and again.removed == 0
    # a new DSF with different bytes: .bak of the old one, stale files removed
    (artefacts["dsf"] / f"{T.name}.dsf").unlink()
    (artefacts["dsf"] / f"{T.name}.dsf").write_bytes(b"XPLNEDSF" + b"\3" * 100)
    (artefacts["dsf"] / "terrain" / "6000_8448_BI14_sea_overlay.ter").unlink()
    (artefacts["tex"] / "textures" / "6000_8448_BI14.dds").unlink()
    (artefacts["tex"] / "textures" / "6016_8448_BI14.dds").write_bytes(b"DDS " + b"\4" * 64)
    third = write_pack(
        out, T, dsf_dir=artefacts["dsf"], textures_dir=artefacts["tex"],
        overlay_file=artefacts["overlay"],
    )  # fmt: skip
    assert (pack / T.dsf_relpath.parent / f"{T.name}.dsf.bak").is_file()
    assert third.removed == 2 and third.terrain == 1 and third.textures == 1
    assert sorted(p.name for p in (pack / "textures").glob("*.dds")) == ["6016_8448_BI14.dds"]
    # the DSF keeps its .bak; a replaced DDS does not (P2a review), and stray .bak are swept
    (pack / "textures" / "old.dds.bak").write_bytes(b"x")
    (artefacts["tex"] / "textures" / "6016_8448_BI14.dds").unlink()
    (artefacts["tex"] / "textures" / "6016_8448_BI14.dds").write_bytes(b"DDS " + b"\5" * 64)
    fourth = write_pack(
        out, T, dsf_dir=artefacts["dsf"], textures_dir=artefacts["tex"],
        overlay_file=artefacts["overlay"],
    )  # fmt: skip
    assert fourth.changed == 1 and fourth.removed == 1
    assert sorted(p.name for p in (pack / "textures").iterdir()) == [
        "6016_8448_BI14.dds",
        "water_transition.png",
    ]
    # copy mode when links are refused
    out2 = tmp_path / "out2"
    write_pack(
        out2, T, dsf_dir=artefacts["dsf"], textures_dir=artefacts["tex"], overlay_file=None,
        link=False,
    )  # fmt: skip
    p = out2 / pack_dir_name(T) / T.dsf_relpath
    assert p.is_file() and not os.path.samefile(p, artefacts["dsf"] / f"{T.name}.dsf")
    # no textures folder: refused before anything is written, never taken for one with no image
    out3 = tmp_path / "out3"
    with pytest.raises(OsxpError) as err:
        write_pack(out3, T, dsf_dir=artefacts["dsf"], textures_dir=None, overlay_file=None)
    assert err.value.code == "MESH_INPUT_MISSING" and not out3.exists()


def test_a_pack_s_copy_of_the_same_bytes_becomes_one_file_with_its_source(
    tmp_path: Path, artefacts: dict[str, Path]
) -> None:
    """A pack kept a file of the same bytes as it was: a tile brought back from another disk, or an
    image made again the same after an update, held its images twice on the workshop's disk (11 GB
    of a user's 16 tiles, 2026-10-25). Written again, it holds the source's own file, and says
    nothing changed; without links, it keeps its copy."""
    out = tmp_path / "out"
    write_pack(out, T, dsf_dir=artefacts["dsf"], textures_dir=artefacts["tex"], overlay_file=None)
    pack = out / pack_dir_name(T)
    dds = "6000_8448_BI14.dds"
    pairs = (
        (pack / "textures" / dds, artefacts["tex"] / "textures" / dds),
        (pack / T.dsf_relpath, artefacts["dsf"] / f"{T.name}.dsf"),
    )
    for mine, theirs in pairs:
        data = mine.read_bytes()
        mine.unlink()
        mine.write_bytes(data)  # a copy, as one brought back from another disk
        assert not os.path.samefile(mine, theirs)
    again = write_pack(
        out, T, dsf_dir=artefacts["dsf"], textures_dir=artefacts["tex"], overlay_file=None
    )
    assert again.changed == 0
    for mine, theirs in pairs:
        assert os.path.samefile(mine, theirs) and mine.read_bytes() == theirs.read_bytes()
        assert not list(mine.parent.glob("*.osxp-join"))
    copies = tmp_path / "copies"
    for _ in range(2):
        write_pack(
            copies, T, dsf_dir=artefacts["dsf"], textures_dir=artefacts["tex"], overlay_file=None,
            link=False,
        )  # fmt: skip
    kept = copies / pack_dir_name(T) / T.dsf_relpath
    assert not os.path.samefile(kept, artefacts["dsf"] / f"{T.name}.dsf")


def test_manifest_round_trip_and_intact(tmp_path: Path) -> None:
    m = PackManifest(
        tile="+43+005",
        provider="BI",
        zl=14,
        artefacts={
            "dsf": ArtefactEntry("a" * 64, "b" * 64, "tile.dsf@1"),
            "mesh": ArtefactEntry("c" * 64, "d" * 64, "orthostudio.mesh@1"),
        },
        files={
            "dsf": "Earth nav data/+40+000/+43+005.dsf",
            "dsf_size": 108,
            "textures": 1,
            "terrain": 2,
            "overlay": "../yOrthoStudio_Overlays/x.dsf",
        },
    )
    text = m.to_toml()
    assert text.startswith('format = "osxp-pack-1"') and "\n[artefacts]\n" in text
    back = PackManifest.from_toml(text)
    assert back == m and back.keys == {"dsf": "a" * 64, "mesh": "c" * 64}
    with pytest.raises(ValueError):
        PackManifest.from_toml('format = "nope"\n')
    pack = tmp_path / "zOrthoStudio_+43+005"
    (pack / "Earth nav data" / "+40+000").mkdir(parents=True)
    (pack / "Earth nav data" / "+40+000" / "+43+005.dsf").write_bytes(b"x" * 108)
    (pack / "textures").mkdir()
    (pack / "textures" / "a.dds").write_bytes(b"d")
    (pack / "terrain").mkdir()
    for n in ("a.ter", "b.ter"):
        (pack / "terrain" / n).write_text("t")
    (pack / "orthostudio.toml").write_text(text)
    assert not pack_is_intact(pack, m)  # the overlay is missing
    (tmp_path / "yOrthoStudio_Overlays").mkdir()
    (tmp_path / "yOrthoStudio_Overlays" / "x.dsf").write_bytes(b"o")
    assert pack_is_intact(pack, m)
    assert read_manifest(pack) == m
    (pack / "terrain" / "b.ter").unlink()
    assert not pack_is_intact(pack, m)


def test_install_receipt_orders_ini_and_registers(
    tmp_path: Path, artefacts: dict[str, Path], monkeypatch: pytest.MonkeyPatch, link_kind: str
) -> None:
    monkeypatch.setattr(packs, "xplane_running", lambda: False)
    out = tmp_path / "out"
    write_pack(
        out, T, dsf_dir=artefacts["dsf"], textures_dir=artefacts["tex"],
        overlay_file=artefacts["overlay"],
    )  # fmt: skip
    pack = out / pack_dir_name(T)
    m = PackManifest(
        "+43+005",
        "BI",
        14,
        {"dsf": ArtefactEntry("a" * 64, "b" * 64, "tile.dsf@1")},
        {
            "dsf": T.dsf_relpath.as_posix(),
            "dsf_size": 108,
            "textures": 1,
            "terrain": 2,
            "overlay": "../yOrthoStudio_Overlays/" + T.dsf_relpath.as_posix(),
        },
    )
    (pack / "orthostudio.toml").write_text(m.to_toml())
    cs = tmp_path / "X-Plane 12" / "Custom Scenery"
    cs.mkdir(parents=True)
    (cs / "scenery_packs.ini").write_bytes(INI)
    lib = tmp_path / "library.sqlite"
    receipt = install_receipt(pack, cs, tile=T, library_path=lib)
    assert receipt["target"] == str(cs / "zOrthoStudio_+43+005")
    assert receipt["overlay_target"] == str(cs / "yOrthoStudio_Overlays")
    for name in ("zOrthoStudio_+43+005", "yOrthoStudio_Overlays"):
        assert packs.is_link(cs / name) and os.path.isjunction(cs / name) == (
            link_kind == "junction"
        )
    names = SceneryPacks.load(cs / "scenery_packs.ini").names()
    assert names == [
        "Airport A",
        "*GLOBAL_AIRPORTS*",
        "yAutoOrtho_Overlays",
        "yOrthoStudio_Overlays",
        "zOrthoStudio_+43+005",
        "z_autoortho",
    ]
    # one save for both packs: the .bak is the state before OrthoStudio XP touched the file
    assert (cs / "scenery_packs.ini.bak").read_bytes() == INI
    assert install_is_intact(receipt)
    from orthostudio.install import Library

    with Library(lib) as library:
        rows = library.list()
    assert [(r.tile.name, r.kind, r.provider, r.zl, r.built_by) for r in rows] == [
        ("+43+005", "ortho", "BI", 14, "osxp"),
        ("+43+005", "overlay", "", 0, "osxp"),
    ]
    assert rows[0].keys == {"dsf": "a" * 64}
    # idempotent, then a removed link is detected
    receipt2 = install_receipt(pack, cs, tile=T, library_path=lib)
    assert receipt2 == receipt
    os.unlink(cs / "zOrthoStudio_+43+005")
    assert not install_is_intact(receipt)
    assert json.dumps(receipt)  # JSON-serialisable receipt


def test_the_tile_cfg_is_complete_ordered_and_readable_by_its_parser() -> None:
    """``Ortho4XP_<tile>.cfg``: every tile variable, in Ortho4XP's order, read back the same."""
    from orthostudio.tilefiles import (
        TILE_PARAMETERS,
        parse_tile_cfg,
        tile_cfg_text,
        tile_cfg_values,
    )

    values = tile_cfg_values(
        provider="BI",
        zl=16,
        overrides={"masks_width": [50, 100, 150], "masking_mode": "3steps", "curvature_tol": 3},
    )
    text = tile_cfg_text({**values, "keep_objects": False})
    assert [line.split("=", 1)[0] for line in text.splitlines()] == list(TILE_PARAMETERS)
    assert "masks_width=[50, 100, 150]\n" in text and "masking_mode=3steps\n" in text
    assert "default_website=BI\n" in text and "default_zl=16\n" in text
    assert "curvature_tol=3\n" in text and "zone_list=[]\n" in text
    back = parse_tile_cfg(text, strict=True)
    assert back["masks_width"] == [50.0, 100.0, 150.0] and back["clean_bad_geometries"] is True
    assert "keep_objects" not in text  # an overlay setting, not a tile variable
    with pytest.raises(KeyError):
        tile_cfg_values(provider="BI", zl=14, overrides={"mask_widht": 1})


def test_a_pack_records_the_colours_it_was_built_with(tmp_path: Path) -> None:
    """A user asked what happens to a tile already installed whose colours he changes
    (2026-09-18): the manifest says what the pack holds, so the page can mark the difference."""
    from orthostudio.pipeline.pack import PackManifest, PackParams

    manifest = PackManifest(
        tile="+46+006", provider="BI", zl=16, photo={"brightness": -0.06, "saturation": -0.3}
    )
    text = manifest.to_toml()
    assert "[photo]" in text
    again = PackManifest.from_toml(text)
    assert again.photo == {"brightness": -0.06, "saturation": -0.3}
    # a pack built with the plain colours records none, and keeps the key it had
    plain = PackManifest(tile="+46+006", provider="BI", zl=16)
    assert "[photo]" not in plain.to_toml()
    assert PackManifest.from_toml(plain.to_toml()).photo == {}
    common = {"tile": "+46+006", "provider": "BI", "zl": 16, "out_dir": "/tmp/out"}
    assert "photo_brightness" not in PackParams(**common).canonical()
    assert "photo_brightness" in PackParams(**common, photo_saturation=-0.3).canonical()


def test_the_pack_writes_the_decals(tmp_path: Path) -> None:
    """The DSF step writes the terrain files without decals and the pack writes them: turning
    them on or off, or choosing another, rewrites the terrain files alone while the DSF and the
    textures stay the links they are (what setdecal does to a built tile; its author asked for the
    choice, 2026-09-25). Land always, the sea with ``decal_on_sea``, inland water never."""
    from orthostudio.imagery.grid import TextureId
    from orthostudio.textures.ter import TerKind, TerParams, ter_center, ter_filename, ter_text

    tex = TextureId(til_x=8416, til_y=5984, zl=14, provider="BI")
    lat, lon = ter_center(tex)
    dsf_dir, tex_dir, out = tmp_path / "dsf", tmp_path / "tex", tmp_path / "out"
    (dsf_dir / "terrain").mkdir(parents=True)
    (tex_dir / "textures").mkdir(parents=True)
    (dsf_dir / f"{T.name}.dsf").write_bytes(b"XPLNEDSF" + b"\0" * 100)
    (tex_dir / "textures" / "5984_8416_BI14.dds").write_bytes(b"DDS " + b"\1" * 64)
    kinds = (TerKind.LAND, TerKind.WATER_OVERLAY, TerKind.SEA_OVERLAY)
    for kind in kinds:
        text = ter_text(tex, kind, lat_med=lat, lon_med=lon, params=TerParams())
        (dsf_dir / "terrain" / ter_filename(tex, kind)).write_text(text, newline="\n")
    pack = out / pack_dir_name(T)

    def write(decal: str = "", on_sea: bool = False) -> int:
        return write_pack(
            out, T, dsf_dir=dsf_dir, textures_dir=tex_dir, overlay_file=None,
            decal=decal, decal_on_sea=on_sea,
        ).changed  # fmt: skip

    def decals() -> dict[TerKind, str]:
        out_ = {}
        for kind in kinds:
            text = (pack / "terrain" / ter_filename(tex, kind)).read_text()
            out_[kind] = next((ln for ln in text.splitlines() if ln.startswith("DECAL_LIB")), "")
        return out_

    grass = "DECAL_LIB lib/g10/decals/grass_and_stony_dirt_1.dcl"
    write()
    for kind in kinds:  # no decal: the DSF step's files as they are
        name = ter_filename(tex, kind)
        assert (pack / "terrain" / name).read_bytes() == (dsf_dir / "terrain" / name).read_bytes()
    assert write("grass_and_stony_dirt_1.dcl") == 1  # the land's file, nothing else
    assert decals() == {TerKind.LAND: grass, TerKind.WATER_OVERLAY: "", TerKind.SEA_OVERLAY: ""}
    assert write("grass_and_stony_dirt_1.dcl", on_sea=True) == 1  # the sea's
    assert decals()[TerKind.SEA_OVERLAY] == grass and decals()[TerKind.WATER_OVERLAY] == ""
    assert write("maquify_2_green_key.dcl", on_sea=True) == 2
    assert os.path.samefile(pack / T.dsf_relpath, dsf_dir / f"{T.name}.dsf")
    assert os.path.samefile(
        pack / "textures" / "5984_8416_BI14.dds", tex_dir / "textures" / "5984_8416_BI14.dds"
    )
    assert write("maquify_2_green_key.dcl", on_sea=True) == 0
    assert write() == 2  # off: both lines go, and the files are the DSF step's again
    for kind in kinds:
        name = ter_filename(tex, kind)
        assert (pack / "terrain" / name).read_bytes() == (dsf_dir / "terrain" / name).read_bytes()
    # the land's roughness against a low sun, the same way (discussion 56, 2026-11-29)
    matte = write_pack(
        out, T, dsf_dir=dsf_dir, textures_dir=tex_dir, overlay_file=None, roughness=0.8
    )
    assert matte.changed == 1  # the land's file alone
    land = (pack / "terrain" / ter_filename(tex, TerKind.LAND)).read_text()
    assert "SUPER_ROUGHNESS 0.8\nNO_ALPHA" in land
    for kind in kinds[1:]:
        assert "SUPER_ROUGHNESS" not in (pack / "terrain" / ter_filename(tex, kind)).read_text()
    from orthostudio.pipeline.pack import PackParams

    common = {"tile": T.name, "provider": "BI", "zl": 14, "out_dir": str(out)}
    assert "roughness" not in PackParams(**common).canonical()  # every pack before keeps its key
    assert PackParams(**common, roughness=0.5).canonical()["roughness"] == 0.5


def test_a_pack_holding_another_assembly_is_not_intact(
    tmp_path: Path, artefacts: dict[str, Path]
) -> None:
    """Coming back to a state built before finds its receipt in the store, and counting the files
    said the pack still held it: the tile kept the photos of the colours built last (on 0.1.17,
    plain colours after a brightness of 0.1, 2026-09-26). Intact now means the pack holds that
    very assembly: the manifest written in it is the receipt's."""
    out = tmp_path / "out"
    files = write_pack(
        out, T, dsf_dir=artefacts["dsf"], textures_dir=artefacts["tex"],
        overlay_file=artefacts["overlay"],
    )  # fmt: skip
    counts = {
        "dsf": T.dsf_relpath.as_posix(), "dsf_size": files.dsf_size, "textures": 1,
        "terrain": 2, "overlay": "", "cfg": "",
    }  # fmt: skip

    def manifest(textures_key: str) -> PackManifest:
        entry = ArtefactEntry(textures_key, "f" * 64, "tile.textures@3")
        return PackManifest(T.name, "BI", 14, {"textures": entry}, dict(counts))

    plain, brighter = manifest("a" * 64), manifest("b" * 64)
    on_disk = files.pack_dir / "orthostudio.toml"
    on_disk.write_text(plain.to_toml())
    assert pack_is_intact(files.pack_dir, plain)
    on_disk.write_text(brighter.to_toml())  # another build of the tile since, same file counts
    assert pack_is_intact(files.pack_dir, brighter) and not pack_is_intact(files.pack_dir, plain)
    on_disk.write_text("not a manifest [")
    assert not pack_is_intact(files.pack_dir, brighter)
