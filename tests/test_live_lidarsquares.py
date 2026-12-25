# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Unit tests for Live's LiDAR mesh region (``z_lidar_mesh``), precedence, and CLI."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from tests.test_dem_msfs_bgl import _build_synthetic_bgl
from typer.testing import CliRunner

from orthostudio.cli import app
from orthostudio.dem.redzikowski import import_local_package
from orthostudio.dsf.encode import DsfBuild, Terrain
from orthostudio.imagery.grid import TextureId
from orthostudio.live import lidarsquares, names, scenery
from orthostudio.model import TileRef
from orthostudio.textures.ter import TerKind


def _fake_dsf_build() -> DsfBuild:
    tex = TextureId(til_x=34000, til_y=23000, zl=16, provider="BI")
    return DsfBuild(
        data=b"XPLNEDSF\x01\x00\x00\x00",
        textures=[],
        ter_files={},
        terrains=[Terrain(index=1, texture=tex, kind=TerKind.LAND)],
    )


def test_lidar_mesh_region_lifecycle_and_precedence(tmp_path: Path, monkeypatch) -> None:
    live_root = tmp_path / "live"
    tile = TileRef(lat=45, lon=6)

    # Empty Live root: z_lidar_mesh has no squares and is not listed in own_sources
    assert not lidarsquares.has_squares(live_root)
    assert lidarsquares.built_squares(live_root) == {}

    class _DummySettings:
        mesh = "xplane"

    monkeypatch.setattr("orthostudio.live.settings.load_settings", lambda: _DummySettings())
    sources_before = scenery.own_sources(live_root)
    assert all(not lidarsquares.is_mesh(p) for p in sources_before)

    # Write a built square into z_lidar_mesh -> recognized as own_mesh and placed first
    dsf, tlist = lidarsquares.write_lidar_square(tile, _fake_dsf_build(), live_root, stamp="abc123")
    assert dsf.is_file()
    assert tlist.is_file()
    assert lidarsquares.has_squares(live_root)
    assert lidarsquares.built_squares(live_root) == {"+45+006": "abc123"}
    assert names.own_mesh(lidarsquares.mesh_dir(live_root))

    sources_after = scenery.own_sources(live_root)
    assert lidarsquares.is_mesh(sources_after[0])

    # Prune when no merged LiDAR GeoTIFF backs +45+006
    pruned = lidarsquares.prune_unbacked_squares(live_root, tmp_path / "empty_lidar")
    assert pruned == ["+45+006"]
    assert not lidarsquares.has_squares(live_root)
    assert not dsf.exists()
    assert not tlist.exists()


def test_cli_lidar_import_list_remove(tmp_path: Path) -> None:
    runner = CliRunner()
    qmid = 0x0085ABF3
    bgl = _build_synthetic_bgl(
        qmid=qmid,
        patches=[(100, 500.0, 6.85, 45.40, 6.85, 45.405, np.full((8, 8), 2500.0, np.float32), 23)],
    )
    pkg = tmp_path / "VanoiseTest"
    scenery_dir = pkg / "adam001d-vanoise" / "scenery"
    scenery_dir.mkdir(parents=True)
    (scenery_dir / "terrain_001.bgl").write_bytes(bgl)
    (pkg / "adam001d-vanoise" / "manifest.json").write_text(
        json.dumps({"title": "Vanoise Test", "package_version": "0.1.4"}), encoding="utf-8"
    )

    lidar_dir = tmp_path / "lidar_cache"
    live_dir = tmp_path / "live_root"

    res_imp = runner.invoke(
        app,
        ["lidar", "import", str(pkg), "--lidar-dir", str(lidar_dir), "--posts", "1800"],
    )
    assert res_imp.exit_code == 0, res_imp.output
    assert "Imported VanoiseTest" in res_imp.output

    res_list = runner.invoke(
        app,
        ["lidar", "list", "--installed", "--lidar-dir", str(lidar_dir), "--json"],
    )
    assert res_list.exit_code == 0, res_list.output
    listed = json.loads(res_list.output)
    assert "VanoiseTest" in listed
    assert listed["VanoiseTest"]["tiles"] == ["+45+006"]

    res_rm = runner.invoke(
        app,
        [
            "lidar",
            "remove",
            "VanoiseTest",
            "--lidar-dir",
            str(lidar_dir),
            "--live-dir",
            str(live_dir),
        ],
    )
    assert res_rm.exit_code == 0, res_rm.output
    assert "Removed VanoiseTest" in res_rm.output

    # Ensure import_local_package is also usable directly and default live_root import works
    rec = import_local_package(pkg, lidar_dir, posts_per_degree=1800)
    assert rec.tiles == ("+45+006",)
    res_rm_default = runner.invoke(
        app,
        ["lidar", "remove", "VanoiseTest", "--lidar-dir", str(lidar_dir)],
    )
    assert res_rm_default.exit_code == 0, res_rm_default.output


def test_lidar_manager_status_import_and_remove(tmp_path: Path) -> None:
    import time

    from tests.test_dem_redzikowski import _sample_geojson, _sample_state

    from orthostudio.dem.redzikowski import CATALOG_URL, STATE_URL
    from orthostudio.dem.sources import Download

    live_dir = tmp_path / "live"
    lidar_dir = tmp_path / "lidar"
    geo_bytes = json.dumps(_sample_geojson()).encode("utf-8")
    state_bytes = json.dumps(_sample_state()).encode("utf-8")

    def fake_download(url: str) -> Download:
        if url == CATALOG_URL:
            return Download(url, body=geo_bytes, status=200)
        if url == STATE_URL:
            return Download(url, body=state_bytes, status=200)
        return Download(url, status=404)

    mgr = lidarsquares.LidarManager(lambda: live_dir, lidar_root=lidar_dir, download=fake_download)

    # Catalog listing & query filtering
    st = mgr.status(include_catalog=True, tier="lo", query="vanoise")
    assert [p["id"] for p in st["available"]] == ["vanoise_lo"]
    assert st["installed"] == []

    # Local import (build_live=False so Triangle4XP is not needed in unit test)
    qmid = 0x0085ABF3
    bgl = _build_synthetic_bgl(
        qmid=qmid,
        patches=[(100, 500.0, 6.85, 45.40, 6.85, 45.405, np.full((8, 8), 2500.0, np.float32), 23)],
    )
    pkg = tmp_path / "Vanoise-0.1.4"
    (pkg / "scenery").mkdir(parents=True)
    (pkg / "scenery" / "terrain_001.bgl").write_bytes(bgl)

    assert mgr.start_import(pkg, build_live=False) is None
    deadline = time.monotonic() + 5.0
    while mgr.job_snapshot()["running"] and time.monotonic() < deadline:
        time.sleep(0.05)
    snap = mgr.job_snapshot()
    assert not snap["running"]
    assert snap["phase"] == "done"

    st2 = mgr.status()
    assert len(st2["installed"]) == 1
    assert st2["installed"][0]["id"] == "Vanoise-0.1.4"

    # Remove installed pack
    assert mgr.remove("Vanoise-0.1.4") is None
    assert mgr.status()["installed"] == []


def test_detail_presets_and_overrides() -> None:
    assert lidarsquares.resolve_detail("balanced") == (1.0, 4.0)
    assert lidarsquares.resolve_detail("high") == (0.5, 8.0)
    assert lidarsquares.resolve_detail("ultra") == (0.3, 12.0)
    assert lidarsquares.resolve_detail("high", curvature_tol=0.25) == (0.25, 8.0)
    assert lidarsquares.resolve_detail(None, limit_tris=6.0) == (1.0, 6.0)
