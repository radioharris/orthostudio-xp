# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Build's overlay of a tile: its Global Scenery DSF read in memory, a 7z or a plain DSF, its
roads, forests and buildings cut out in binary as Live cuts them (``overlays.overlay_dsf``),
errors coded, the output put in place atomically; the paths, and where DSFTool is."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import py7zr
import pytest

from orthostudio.dsf.container import parse_dsf
from orthostudio.dsf.encode import atom, dsf_file
from orthostudio.dsf.xp12 import SEVENZIP_MAGIC
from orthostudio.errors import OsxpError
from orthostudio.overlays import (
    OverlayExclusions,
    TileRef,
    build_overlay,
    build_overlay_detailed,
    find_dsftool,
    overlay_dsf,
    overlay_dsf_path,
    overlay_source_path,
    resolve_global_scenery_dir,
)
from orthostudio.overlays.dsftool import dsftool_platform_dir
from test_live_xpmesh import TILE, xplane_square

SQUARE = xplane_square().data  # +47+011 as X-Plane writes its Global Scenery


def make_source(root: Path, payload: bytes = SQUARE, *, compress: bool = True) -> Path:
    src = overlay_source_path(root, TILE.lat, TILE.lon)
    src.parent.mkdir(parents=True, exist_ok=True)
    if compress:
        with py7zr.SevenZipFile(src, "w") as z:
            z.writestr(payload, "+47+011.dsf")
        assert src.read_bytes().startswith(SEVENZIP_MAGIC)
    else:
        src.write_bytes(payload)
    return src


@pytest.fixture
def scenery(tmp_path: Path) -> Path:
    root = tmp_path / "Global Scenery" / "X-Plane 12 Global Scenery"
    make_source(root)
    return root


# ------------------------------------------------------------------------------- paths


def test_overlay_paths() -> None:
    assert overlay_source_path(Path("/gs"), 43, 5) == Path("/gs/Earth nav data/+40+000/+43+005.dsf")
    assert overlay_dsf_path(Path("/out"), TileRef(43, 5)) == Path(
        "/out/yOrthoStudio_Overlays/Earth nav data/+40+000/+43+005.dsf"
    )
    assert overlay_dsf_path(Path("/out"), TileRef(-34, -58)) == Path(
        "/out/yOrthoStudio_Overlays/Earth nav data/-40-060/-34-058.dsf"
    )
    assert overlay_dsf_path(Path("/out"), TileRef(0, -1)).name == "+00-001.dsf"


def test_resolve_global_scenery_dir_accepts_the_xplane_root(tmp_path: Path, scenery: Path) -> None:
    assert resolve_global_scenery_dir(scenery) == scenery
    assert resolve_global_scenery_dir(tmp_path) == scenery
    assert overlay_source_path(tmp_path, 43, 5) == overlay_source_path(scenery, 43, 5)
    other = tmp_path / "nothing"
    assert resolve_global_scenery_dir(other) == other


def test_find_dsftool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """OrthoStudio XP's own binary (native/dsftool), and no other."""
    sub = dsftool_platform_dir()
    exe = "DSFTool.exe" if sub == "win" else "DSFTool"

    def tool_at(path: Path) -> Path:
        path.parent.mkdir(parents=True)
        path.write_text("#!/bin/sh\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return path

    own = tool_at(tmp_path / "native" / sub / exe)
    assert find_dsftool(own_dir=tmp_path / "native") == own
    assert find_dsftool(own_dir=tmp_path / "empty") is None
    # the repository's own copy, for this platform, runs
    shipped = find_dsftool()
    assert shipped is not None and shipped.parts[-4:-1] == ("native", "dsftool", sub)


# -------------------------------------------------------------------------------- build


def test_build_overlay_end_to_end(tmp_path: Path, scenery: Path) -> None:
    """The overlay Live cuts of the same DSF, byte for byte, with what it kept and left out."""
    out_root = tmp_path / "out"
    result = build_overlay_detailed(scenery, TILE, OverlayExclusions(), out_root=out_root)
    final = out_root / "yOrthoStudio_Overlays" / "Earth nav data" / "+40+010" / "+47+011.dsf"
    assert result.path == final and final.read_bytes() == overlay_dsf(SQUARE).data
    s = result.stats
    assert s.tile == "+47+011" and s.extracted_size == len(SQUARE)
    assert s.source == str(overlay_source_path(scenery, 47, 11))
    assert s.source_size == Path(s.source).stat().st_size < s.extracted_size  # read out of a 7z
    assert s.output_size == final.stat().st_size == s.cut["size"]
    # the beach and the airport's border left out, the forests, facade, objects and roads kept
    assert (s.cut["polygons"], s.cut["polygons_dropped"]) == (3, 2)
    assert (s.cut["chains"], s.cut["objects"], s.cut["patches_dropped"]) == (3, 2, 4)
    assert s.seconds_total >= s.seconds_extract + s.seconds_cut
    d = s.to_dict()
    seconds = d["seconds"]
    assert isinstance(seconds, dict) and set(seconds) == {"extract", "cut", "total"}
    assert d["cut"] == s.cut
    assert [p.name for p in final.parent.iterdir()] == ["+47+011.dsf"]  # nothing beside it


def test_build_overlay_contract_entry_point_and_rebuild(tmp_path: Path, scenery: Path) -> None:
    out_root = tmp_path / "out"
    p1 = build_overlay(scenery, TILE, out_root=out_root)
    first = p1.read_bytes()
    other = OverlayExclusions(ovl_exclude_pol=[], ovl_exclude_net=["*"], keep_objects=False)
    p2 = build_overlay(scenery, TILE, other, out_root=out_root)
    assert p1 == p2 and p2.read_bytes() != first  # replaced in place, atomically
    assert p2.read_bytes() == overlay_dsf(SQUARE, other).data
    assert [p.name for p in p2.parent.iterdir()] == ["+47+011.dsf"]


def test_build_overlay_accepts_xplane_root_and_plain_dsf(tmp_path: Path) -> None:
    make_source(tmp_path / "Global Scenery" / "X-Plane 12 Global Scenery", compress=False)
    r = build_overlay_detailed(tmp_path, TILE, out_root=tmp_path / "o")
    assert r.path.read_bytes() == overlay_dsf(SQUARE).data
    assert r.stats.extracted_size == r.stats.source_size == len(SQUARE)


def test_build_overlay_missing_source(tmp_path: Path) -> None:
    with pytest.raises(OsxpError) as info:
        build_overlay(tmp_path / "gs", TILE, out_root=tmp_path / "o")
    assert info.value.code == "DSF_OVERLAY_SOURCE_MISSING"
    assert info.value.context["tile"] == "+47+011"
    assert (
        Path(info.value.context["path"]).as_posix().endswith("Earth nav data/+40+010/+47+011.dsf")
    )
    assert not (tmp_path / "o").exists()


def test_a_source_build_cannot_read_is_said_and_nothing_written(tmp_path: Path) -> None:
    """A 7z cut short, empty or holding two files: DSF_SOURCE_DECOMPRESS_FAILED; bytes that are
    not a DSF, plain or in a 7z, or a DSF whose commands are not the format's:
    DSF_SOURCE_CORRUPTED. Nothing is written."""
    dsf = parse_dsf(SQUARE)
    cmds = dsf.find("CMDS").payload(SQUARE)
    broken = dsf_file(
        atom("CMDS", cmds[:-3]) if a.name == "CMDS" else SQUARE[a.offset : a.offset + a.size]
        for a in dsf.atoms
    )

    def cut_short(root: Path) -> None:
        src = make_source(root)
        src.write_bytes(src.read_bytes()[:64])

    def two(root: Path) -> None:
        src = make_source(root)
        with py7zr.SevenZipFile(src, "w") as z:
            z.writestr(SQUARE, "a.dsf")
            z.writestr(SQUARE, "b.dsf")

    cases = [
        ("DSF_SOURCE_DECOMPRESS_FAILED", cut_short),
        ("DSF_SOURCE_DECOMPRESS_FAILED", lambda root: make_source(root, b"")),
        ("DSF_SOURCE_DECOMPRESS_FAILED", two),
        ("DSF_SOURCE_CORRUPTED", lambda root: make_source(root, b"NOTADSF!" * 4, compress=False)),
        ("DSF_SOURCE_CORRUPTED", lambda root: make_source(root, b"hello world")),
        ("DSF_SOURCE_CORRUPTED", lambda root: make_source(root, broken)),
    ]
    for i, (code, make) in enumerate(cases):
        root = tmp_path / f"case-{i}"
        make(root)
        with pytest.raises(OsxpError) as info:
            build_overlay(root, TILE, out_root=tmp_path / "o")
        assert info.value.code == code, i
        assert info.value.context["tile"] == "+47+011"
    assert not (tmp_path / "o").exists()


def test_a_source_that_cannot_be_read_is_said_as_such(tmp_path: Path, scenery: Path) -> None:
    """X-Plane's DSF there but refused: DSF_GLOBAL_SCENERY_COPY_FAILED, said as a read of
    X-Plane's file; nothing written."""
    src = overlay_source_path(scenery, TILE.lat, TILE.lon)
    src.chmod(0)
    try:
        if os.access(src, os.R_OK):
            pytest.skip("this account reads every file")
        with pytest.raises(OsxpError) as info:
            build_overlay(scenery, TILE, out_root=tmp_path / "o")
    finally:
        src.chmod(stat.S_IRUSR | stat.S_IWUSR)
    assert info.value.code == "DSF_GLOBAL_SCENERY_COPY_FAILED"
    assert "could not be read" in info.value.message and "X-Plane" in info.value.remedy
    assert not (tmp_path / "o").exists()


def test_an_overlay_that_cannot_be_put_in_place_is_said(tmp_path: Path, scenery: Path) -> None:
    out_root = tmp_path / "o"
    blocked = overlay_dsf_path(out_root, TILE).parent
    blocked.parent.mkdir(parents=True)
    blocked.write_text("a file where its folder goes")
    with pytest.raises(OsxpError) as info:
        build_overlay(scenery, TILE, out_root=out_root)
    assert info.value.code == "DSF_ACTIVATION_FAILED"
    assert info.value.context["path"] == str(overlay_dsf_path(out_root, TILE))
