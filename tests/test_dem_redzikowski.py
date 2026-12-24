# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Unit tests for ``redzikowski.com/msfs-map`` catalog, downloader, and tile merging."""

from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path

import numpy as np
import pytest
from tests.test_dem_msfs_bgl import _build_synthetic_bgl

from orthostudio.dem.raster import NODATA, read_elevation_from_file
from orthostudio.dem.redzikowski import (
    CATALOG_URL,
    STATE_URL,
    Catalog,
    import_local_package,
    install_package,
    list_installed,
    load_catalog,
    merged_tile_path,
    parse_catalog,
    remove_package,
)
from orthostudio.dem.sources import Download
from orthostudio.errors import OsxpError
from orthostudio.model import TileRef


def _sample_geojson() -> dict:
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {
                    "kind": "package",
                    "id": "vanoise",
                    "title": "Vanoise & Tarentaise LiDAR",
                    "version": "1.0.0",
                    "tier": "hi",
                    "pair": ["vanoise_lo"],
                    "area_km2": 4549,
                    "best": 1,
                    "resolutions": [1, 2, 5],
                    "countries": [{"name": "France", "share": 87}],
                    "updated": "2026-12-17",
                },
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [[6.2, 45.1], [7.1, 45.1], [7.1, 45.7], [6.2, 45.7], [6.2, 45.1]]
                    ],
                },
            },
            {
                "type": "Feature",
                "properties": {
                    "kind": "package",
                    "id": "vanoise_lo",
                    "title": "Vanoise & Tarentaise LiDAR",
                    "version": "0.1.4",
                    "tier": "lo",
                    "pair": ["vanoise"],
                    "area_km2": 4549,
                    "best": 1,
                    "resolutions": [1, 5],
                    "countries": [{"name": "France", "share": 87}],
                    "updated": "2026-12-09",
                },
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [[6.2, 45.1], [7.1, 45.1], [7.1, 45.7], [6.2, 45.7], [6.2, 45.1]]
                    ],
                },
            },
            {
                "type": "Feature",
                "properties": {
                    "kind": "package",
                    "id": "montblanc",
                    "title": "Mont Blanc LiDAR",
                    "version": "1.0.0",
                    "tier": None,
                    "pair": [],
                    "area_km2": 1200,
                    "best": 1,
                    "resolutions": [1, 2],
                    "countries": [{"name": "France", "share": 60}],
                },
                "geometry": {
                    "type": "MultiPolygon",
                    "coordinates": [
                        [[[6.7, 45.75], [7.0, 45.75], [7.0, 46.05], [6.7, 46.05], [6.7, 45.75]]]
                    ],
                },
            },
            # Non-package feature (zone) must be ignored
            {
                "type": "Feature",
                "properties": {"kind": "zone", "package": "vanoise", "class": 3},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [[6.8, 45.4], [6.9, 45.4], [6.9, 45.5], [6.8, 45.5], [6.8, 45.4]]
                    ],
                },
            },
        ],
    }


def _sample_state() -> dict:
    return {
        "downloads": {
            "vanoise": {
                "version": "1.0.0",
                "files": [{"n": 0, "label": "Vanoise-1.0.0.zip", "bytes": 2_693_504_510}],
            },
            "vanoise_lo": {
                "version": "0.1.4",
                "files": [{"n": 0, "label": "Vanoise-0.1.4.zip", "bytes": 468_783_089}],
            },
            "montblanc": {
                "version": "1.0.0",
                "files": [{"n": 0, "label": "MontBlanc-1.0.0.zip", "bytes": 900_000_000}],
            },
        }
    }


def test_parse_catalog_tiers_tiles_and_roundtrip(tmp_path: Path) -> None:
    cat = parse_catalog(_sample_geojson(), _sample_state(), fetched_at=1000.0)
    assert set(cat.packages) == {"vanoise", "vanoise_lo", "montblanc"}

    t45_6 = TileRef(lat=45, lon=6)
    t45_7 = TileRef(lat=45, lon=7)
    t46_6 = TileRef(lat=46, lon=6)

    # Tier preference selects vanoise_lo over vanoise for "lo", keeping single-tier montblanc
    assert [p.id for p in cat.packages_for_tile(t45_6, prefer_tier="lo")] == [
        "montblanc",
        "vanoise_lo",
    ]
    assert [p.id for p in cat.packages_for_tile(t45_6, prefer_tier="hi")] == [
        "montblanc",
        "vanoise",
    ]
    assert [p.id for p in cat.packages_for_tile(t45_7, prefer_tier="lo")] == ["vanoise_lo"]
    assert [p.id for p in cat.packages_for_tile(t46_6, prefer_tier="lo")] == ["montblanc"]

    cache = tmp_path / "catalog.json"
    cat.save(cache)
    reloaded = Catalog.load(cache)
    assert reloaded is not None
    assert reloaded.fetched_at == 1000.0
    assert reloaded.packages["vanoise_lo"].tiles == {t45_6, t45_7}
    assert reloaded.packages["vanoise_lo"].download_url(0).endswith("/dl/vanoise_lo/0")


def test_load_catalog_caching_and_offline_fallback(tmp_path: Path) -> None:
    calls: list[str] = []
    geo_bytes = json.dumps(_sample_geojson()).encode("utf-8")
    state_bytes = json.dumps(_sample_state()).encode("utf-8")

    def fake_download(url: str) -> Download:
        calls.append(url)
        if url == CATALOG_URL:
            return Download(url, body=geo_bytes, status=200)
        if url == STATE_URL:
            return Download(url, body=state_bytes, status=200)
        return Download(url, status=404)

    # First call fetches from network and caches
    cat1 = load_catalog(tmp_path, download=fake_download)
    assert len(calls) == 2
    assert "vanoise_lo" in cat1.packages

    # Second call within TTL uses cache without touching network
    cat2 = load_catalog(tmp_path, download=fake_download)
    assert len(calls) == 2
    assert set(cat2.packages) == set(cat1.packages)

    # Offline with stale cache falls back to cached catalog
    def offline(url: str) -> Download:
        return Download(url, error="NET_CONNECTION_FAILED")

    cat3 = load_catalog(tmp_path, download=offline, force_refresh=True)
    assert "vanoise_lo" in cat3.packages

    # Offline with no cache raises OsxpError
    with pytest.raises(OsxpError) as exc_info:
        load_catalog(tmp_path / "empty", download=offline)
    assert exc_info.value.code == "NET_CONNECTION_FAILED"


def test_install_merge_and_remove_packages(tmp_path: Path) -> None:
    qmid = 0x0085ABF3  # lon [6.796875, 7.03125], lat [45.3515625, 45.52734375]
    bgl_a = _build_synthetic_bgl(
        qmid=qmid,
        patches=[(100, 600.0, 6.84, 45.38, 6.84, 45.39, np.full((16, 16), 2100.0, np.float32), 23)],
    )
    bgl_b = _build_synthetic_bgl(
        qmid=qmid,
        patches=[(100, 600.0, 6.92, 45.44, 6.92, 45.45, np.full((16, 16), 3100.0, np.float32), 23)],
    )

    zip_a = tmp_path / "src_a.zip"
    with zipfile.ZipFile(zip_a, "w") as zf:
        zf.writestr("pkg_a/scenery/terrain_a.bgl", bgl_a)

    zip_b = tmp_path / "src_b.zip"
    with zipfile.ZipFile(zip_b, "w") as zf:
        zf.writestr("pkg_b/scenery/terrain_b.bgl", bgl_b)

    cat = parse_catalog(_sample_geojson(), _sample_state())
    lidar_root = tmp_path / "lidar"

    def fake_stream(url: str, dest: Path) -> None:
        if "vanoise_lo" in url:
            shutil.copyfile(zip_a, dest)
        elif "montblanc" in url:
            shutil.copyfile(zip_b, dest)
        else:
            raise AssertionError(f"unexpected URL {url}")

    rec_a = install_package(
        cat.packages["vanoise_lo"],
        lidar_root,
        stream_download=fake_stream,
        posts_per_degree=1800,
    )
    assert rec_a.tiles == ("+45+006",)
    assert list(lidar_root.glob(".dl-*")) == []  # temp zip folder cleaned up

    tile = TileRef(lat=45, lon=6)
    merged = merged_tile_path(lidar_root, tile)
    assert merged.is_file()

    # Install second package on the same +45+006 tile -> merged GeoTIFF contains BOTH regions
    rec_b = install_package(
        cat.packages["montblanc"],
        lidar_root,
        stream_download=fake_stream,
        posts_per_degree=1800,
    )
    assert rec_b.tiles == ("+45+006",)
    assert set(list_installed(lidar_root)) == {"vanoise_lo", "montblanc"}

    r_both = read_elevation_from_file(merged, 45, 6)
    assert r_both.alt_dem is not None
    valid_both = r_both.alt_dem[r_both.alt_dem != np.float32(NODATA)]
    # Package A (~2048 m MSL) and Package B (~3048 m MSL) are both present
    assert float(valid_both.min()) < 2100.0
    assert float(valid_both.max()) > 3000.0

    # Remove package A -> merged tile rebuilt with only package B (~3048 m MSL)
    assert remove_package("vanoise_lo", lidar_root) is True
    r_only_b = read_elevation_from_file(merged, 45, 6)
    assert r_only_b.alt_dem is not None
    valid_b = r_only_b.alt_dem[r_only_b.alt_dem != np.float32(NODATA)]
    assert float(valid_b.min()) > 3000.0

    # Remove package B -> merged tile removed
    assert remove_package("montblanc", lidar_root) is True
    assert not merged.exists()
    assert list_installed(lidar_root) == {}


def test_import_local_package_dir(tmp_path: Path) -> None:
    qmid = 0x0085ABF3
    bgl = _build_synthetic_bgl(
        qmid=qmid,
        patches=[(100, 500.0, 6.85, 45.40, 6.85, 45.405, np.full((8, 8), 2500.0, np.float32), 23)],
    )
    local_pkg = tmp_path / "VanoiseLocal-0.1.4"
    scenery = local_pkg / "adam001d-vanoise" / "scenery"
    scenery.mkdir(parents=True)
    (scenery / "terrain_001.bgl").write_bytes(bgl)
    (local_pkg / "adam001d-vanoise" / "manifest.json").write_text(
        json.dumps({"title": "Vanoise Local", "package_version": "0.1.4"}), encoding="utf-8"
    )

    lidar_root = tmp_path / "lidar"
    rec = import_local_package(local_pkg, lidar_root, posts_per_degree=1800)
    assert rec.id == "VanoiseLocal-0.1.4"
    assert rec.title == "Vanoise Local"
    assert rec.version == "0.1.4"
    assert rec.tiles == ("+45+006",)
    assert merged_tile_path(lidar_root, TileRef(lat=45, lon=6)).is_file()


def test_ensure_elevation_and_composite_dem_overlay(tmp_path: Path) -> None:
    from orthostudio.dem.cog import write_geotiff
    from orthostudio.dem.dem import Dem
    from orthostudio.dem.sources import CellState, EnsureOptions, ensure_elevation

    # 1. Create a coarse 1-degree base GeoTIFF at 1000 m across +45+006 (360x360)
    base_tif = tmp_path / "base_N45E006.tif"
    write_geotiff(
        base_tif,
        np.full((360, 360), 1000.0, dtype=np.float32),
        north=46.0,
        west=6.0,
        step_x=1.0 / 360,
        step_y=1.0 / 360,
        nodata=NODATA,
    )

    # 2. Without an installed pack and lidar_auto_download=False -> CellState.MISSING
    lidar_root = tmp_path / "lidar"
    opts_offline = EnsureOptions(elevation_dir=tmp_path, lidar_root=lidar_root)
    miss = ensure_elevation("LiDAR", 45, 6, opts_offline)
    assert miss.state is CellState.MISSING

    # 3. With lidar_auto_download=True -> downloads & installs via injected stream_download
    qmid = 0x0085ABF3
    bgl = _build_synthetic_bgl(
        qmid=qmid,
        patches=[(100, 800.0, 6.85, 45.40, 6.85, 45.42, np.full((16, 16), 3100.0, np.float32), 23)],
    )
    src_zip = tmp_path / "vanoise.zip"
    with zipfile.ZipFile(src_zip, "w") as zf:
        zf.writestr("adam001d-vanoise/scenery/terrain_001.bgl", bgl)

    geo_bytes = json.dumps(_sample_geojson()).encode("utf-8")
    state_bytes = json.dumps(_sample_state()).encode("utf-8")

    def fake_download(url: str) -> Download:
        if url == CATALOG_URL:
            return Download(url, body=geo_bytes, status=200)
        if url == STATE_URL:
            return Download(url, body=state_bytes, status=200)
        return Download(url, status=404)

    def fake_stream(_url: str, dest: Path) -> None:
        shutil.copyfile(src_zip, dest)

    opts_dl = EnsureOptions(
        elevation_dir=tmp_path,
        download=fake_download,
        lidar_root=lidar_root,
        lidar_auto_download=True,
        lidar_tier="lo",
        lidar_stream_download=fake_stream,
    )
    got = ensure_elevation("LiDAR", 45, 6, opts_dl)
    assert got.state is CellState.DOWNLOADED
    assert got.path is not None and got.path.is_file()

    # Subsequent call hits LOCAL immediately without network
    local = ensure_elevation("LiDAR", 45, 6, opts_offline)
    assert local.state is CellState.LOCAL

    # 4. Composite Dem.build("<base>;LiDAR") overlays LiDAR on base DEM
    tile = TileRef(lat=45, lon=6)
    dem = Dem.build(tile, opts_offline, custom_dem=f"{base_tif};LiDAR")
    assert "LiDAR" in dem.laid_over
    # Inside LiDAR patch (~3100 m ellipsoidal - ~51.7 m geoid ≈ 3048 m MSL)
    assert dem.alt((0.85, 0.41)) == pytest.approx(3048.3, abs=3.0)
    # Outside LiDAR patch -> untouched base DEM (1000 m)
    assert dem.alt((0.10, 0.10)) == pytest.approx(1000.0, abs=0.5)
