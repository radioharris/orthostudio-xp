# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Unit tests for MSFS 2024 ``0x0065`` heightmap BGL decoding and EGM96 geoid conversion."""

from __future__ import annotations

import struct
import zipfile
from pathlib import Path

import numpy as np
import pytest

from orthostudio.dem.geoid import egm96_undulation, ellipsoidal_to_msl
from orthostudio.dem.msfs_bgl import (
    BGL_MAGIC,
    GUID_FALLOFF,
    GUID_HEIGHTMAP,
    GUID_PRIORITY,
    GUID_WIDTH,
    HI_RES_POSTS_PER_DEGREE,
    LO_RES_POSTS_PER_DEGREE,
    SECTION_TERRAIN_VECTOR_DB,
    decode_qmid_bounds,
    parse_bgl_bytes,
    parse_package_dir,
    parse_package_zip,
    rasterize_tile,
    rasterize_tiles,
    recommended_posts_per_degree,
    write_package_geotiffs,
)
from orthostudio.dem.raster import NODATA, read_elevation_from_file
from orthostudio.model import TileRef


def _encode_qmid(level: int, u: int, v: int) -> int:
    """Pack a level-L QMID ``(u, v)`` into the 32-bit FSX/MSFS representation."""
    payload = 0
    for i in range(level):
        payload |= ((u >> i) & 1) << (2 * i)
        payload |= ((v >> i) & 1) << (2 * i + 1)
    return (1 << (2 * level + 1)) | payload


def _build_synthetic_bgl(
    *,
    qmid: int,
    patches: list[tuple[int, float, float, float, float, float, np.ndarray, int]],
) -> bytes:
    """Build a minimal valid MSFS 2024 section ``0x0065`` BGL from synthetic patches.

    Each patch tuple is ``(priority, width_m, lon0, lat0, lon1, lat1, grid_f32, bit_depth)``.
    """
    west, south, east, north = decode_qmid_bounds(qmid)
    cell_w = east - west
    cell_h = north - south

    attr_buf = bytearray()
    rec_buf = bytearray()

    def add_attr(guid_bytes: bytes, payload: bytes) -> int:
        rel = len(attr_buf)
        attr_buf.extend(guid_bytes)
        attr_buf.extend(struct.pack("<I", len(payload)))
        attr_buf.extend(payload)
        return rel

    for priority, width_m, lon0, lat0, lon1, lat1, grid, bit_depth in patches:
        h, w = grid.shape
        z_min = float(grid.min())
        z_max = float(grid.max())
        span = z_max - z_min
        if span > 0.0:
            raw = np.rint((grid - z_min) / span * 32767.0).astype("<i2")
        else:
            raw = np.zeros((h, w), dtype="<i2")

        hm_payload = struct.pack("<HHff", w, h, z_min, z_max) + raw.tobytes()
        rel_hm = add_attr(GUID_HEIGHTMAP.bytes_le, hm_payload)
        rel_w = add_attr(GUID_WIDTH.bytes_le, struct.pack("<f", width_m))
        rel_p = add_attr(GUID_PRIORITY.bytes_le, struct.pack("<i", priority))
        rel_f = add_attr(GUID_FALLOFF.bytes_le, struct.pack("<f", 150.0))

        # Bit-pack the 2-point centerline on the 2^23 sub-grid
        scale = float(1 << 23)
        c0 = round((lon0 - west) / cell_w * scale)
        c1 = round((lat0 - south) / cell_h * scale)
        c2 = round((lon1 - west) / cell_w * scale)
        c3 = round((lat1 - south) / cell_h * scale)
        packed = 0
        for k, val in enumerate((c0, c1, c2, c3)):
            packed |= val << (k * bit_depth)
        nbytes = (4 * bit_depth + 7) // 8

        rec_buf.extend(struct.pack("<IIH", 1, 2, 4))
        rec_buf.extend(struct.pack("<4I", rel_hm, rel_w, rel_p, rel_f))
        rec_buf.extend(struct.pack("<I", 2))
        rec_buf.extend(struct.pack("<BBB", 6, 2, bit_depth))
        rec_buf.extend(packed.to_bytes(nbytes, "little"))
        rec_buf.extend(struct.pack("<f", float(grid.mean())))

    sub_payload = (
        struct.pack("<8I", 6, qmid, 1, len(patches), len(attr_buf), 0, 2 * len(patches), 0)
        + bytes(attr_buf)
        + bytes(rec_buf)
    )

    hdr_size = 56
    sub_off = hdr_size + 20
    data_off = sub_off + 16
    bgl_header = (
        struct.pack("<HHI", BGL_MAGIC, 0x1992, hdr_size)
        + b"\x00" * 12
        + struct.pack("<I", 1)
        + b"\x00" * 32
    )
    sec_header = struct.pack("<IIIII", SECTION_TERRAIN_VECTOR_DB, 1, 1, sub_off, 16)
    sub_header = struct.pack("<IIII", qmid, 1, data_off, len(sub_payload))
    return bgl_header + sec_header + sub_header + sub_payload


def test_decode_qmid_bounds_vanoise() -> None:
    west, south, east, north = decode_qmid_bounds(0x0085ABF4)
    assert west == pytest.approx(7.03125)
    assert east == pytest.approx(7.265625)
    assert south == pytest.approx(45.52734375)
    assert north == pytest.approx(45.703125)


def test_decode_qmid_bounds_rejects_invalid() -> None:
    with pytest.raises(ValueError, match="invalid packed QMID"):
        decode_qmid_bounds(0x00400000)  # odd bit_length


def test_egm96_undulation_alps_and_ellipsoidal_to_msl() -> None:
    # French Alps (Mont Pourri): EGM96 geoid lies ~+51.7 m above WGS84 ellipsoid
    n_alps = float(egm96_undulation(45.5281, 6.8601))
    assert 50.0 < n_alps < 54.0

    # Indian Ocean geoid low (south of Sri Lanka): deeply negative (~-100 m)
    n_indian = float(egm96_undulation(4.5, 79.0))
    assert -107.0 < n_indian < -90.0

    # Preserves NODATA pixels
    arr = np.array([[3832.0, NODATA]], dtype=np.float32)
    msl = ellipsoidal_to_msl(
        arr, np.array([[45.5281]]), np.array([[6.8601, 6.8601]]), nodata=NODATA
    )
    assert msl[0, 0] == pytest.approx(3832.0 - n_alps, abs=0.05)
    assert msl[0, 1] == np.float32(NODATA)


def test_parse_and_rasterize_priority_and_geotiff_roundtrip(tmp_path: Path) -> None:
    # QMID level 11 covering Vanoise: lon [6.796875, 7.03125], lat [45.3515625, 45.52734375]
    qmid = 0x0085ABF3

    # Coarser base patch (priority 100) with constant elevation 2000 m, bit_depth=23
    base_grid = np.full((16, 16), 2000.0, dtype=np.float32)
    # Finer summit patch (priority 102) inside the base patch with ramp 3000..3500 m, bit_depth=22
    ys = np.linspace(0.0, 1.0, 16, dtype=np.float32)[:, None]  # row 0 = south, row 15 = north
    xs = np.linspace(0.0, 1.0, 16, dtype=np.float32)[None, :]  # col 0 = west, col 15 = east
    peak_grid = (3000.0 + 300.0 * ys + 200.0 * xs).astype(np.float32)

    bgl = _build_synthetic_bgl(
        qmid=qmid,
        patches=[
            (100, 1000.0, 6.85, 45.40, 6.85, 45.41, base_grid, 23),
            (102, 400.0, 6.85, 45.402, 6.85, 45.406, peak_grid, 22),
        ],
    )

    patches = parse_bgl_bytes(bgl, source="synthetic.bgl")
    assert len(patches) == 2
    assert patches[0].priority == 100
    assert patches[1].priority == 102
    assert patches[1].grid[0, 0] == pytest.approx(3000.0, abs=0.05)
    assert patches[1].grid[-1, -1] == pytest.approx(3500.0, abs=0.05)

    # Rasterize without MSL shift first to verify exact elevation recovery & priority override
    tile = TileRef(lat=45, lon=6)
    raster = rasterize_tile(tile, patches, posts_per_degree=3600, to_msl=False)
    assert raster is not None
    assert raster.valid_pixels > 0

    def sample(r_obj, lat: float, lon: float) -> float:
        row = round((r_obj.north - lat) / r_obj.step_y - 0.5)
        col = round((lon - r_obj.west) / r_obj.step_x - 0.5)
        return float(r_obj.values[row, col])

    # Inside base patch only (south of peak patch) -> 2000 m
    assert sample(raster, 45.4005, 6.85) == pytest.approx(2000.0, abs=0.5)
    # Inside peak patch centre -> 3000 + 150 + 100 = 3250 m
    assert sample(raster, 45.404, 6.85) == pytest.approx(3250.0, abs=5.0)
    # North-east side of peak patch is higher than south-west side
    assert sample(raster, 45.4055, 6.8515) > sample(raster, 45.4025, 6.8485)

    # Write GeoTIFF (with MSL conversion) and verify OrthoStudio XP's native reader loads it
    written = write_package_geotiffs(patches, tmp_path, posts_per_degree=3600, to_msl=True)
    assert list(written.keys()) == [tile]
    tif_path = written[tile]
    assert tif_path.name == "N45E006.tif"

    read = read_elevation_from_file(tif_path, tile.lat, tile.lon)
    assert read.alt_dem is not None
    assert read.epsg == 4326
    valid = read.alt_dem[read.alt_dem != np.float32(NODATA)]
    assert valid.size > 0
    # After subtracting ~51.7 m EGM96 undulation, min should be ~1948 m and max ~3448 m
    assert 1940.0 < float(valid.min()) < 1955.0
    assert 3430.0 < float(valid.max()) < 3460.0


def test_parse_package_dir_and_zip(tmp_path: Path) -> None:
    qmid = _encode_qmid(11, 797, 253)
    grid = np.full((8, 8), 1500.0, dtype=np.float32)
    bgl = _build_synthetic_bgl(
        qmid=qmid,
        patches=[(100, 300.0, 6.85, 45.40, 6.85, 45.403, grid, 23)],
    )

    pkg_dir = tmp_path / "pkg" / "scenery"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "terrain_test.bgl").write_bytes(bgl)
    (pkg_dir / "not_a_bgl.bgl").write_bytes(b"garbage")

    from_dir = parse_package_dir(tmp_path / "pkg")
    assert len(from_dir) == 1

    zip_path = tmp_path / "pkg.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("adam001d-test/scenery/terrain_test.bgl", bgl)
        zf.writestr("adam001d-test/scenery/bad.bgl", b"short")

    from_zip = parse_package_zip(zip_path)
    assert len(from_zip) == 1
    tiles = rasterize_tiles(from_zip, posts_per_degree=1800, to_msl=True)
    assert TileRef(lat=45, lon=6) in tiles


def test_recommended_posts_per_degree() -> None:
    assert recommended_posts_per_degree("lo") == LO_RES_POSTS_PER_DEGREE
    assert recommended_posts_per_degree("hi") == HI_RES_POSTS_PER_DEGREE
    assert recommended_posts_per_degree(None, best_res_m=1.0) == HI_RES_POSTS_PER_DEGREE
    assert recommended_posts_per_degree(None, best_res_m=5.0) == LO_RES_POSTS_PER_DEGREE


def test_clamp_sea_level_flattens_coastal_noise_only() -> None:
    qmid = 0x0085ABF3
    # Three patches: coastal jitter (-2 m), inland depression (-20 m), mountain (+500 m)
    bgl = _build_synthetic_bgl(
        qmid=qmid,
        patches=[
            (100, 400.0, 6.84, 45.38, 6.84, 45.385, np.full((8, 8), -2.0, np.float32), 23),
            (100, 400.0, 6.88, 45.40, 6.88, 45.405, np.full((8, 8), -20.0, np.float32), 23),
            (100, 400.0, 6.92, 45.42, 6.92, 45.425, np.full((8, 8), 500.0, np.float32), 23),
        ],
    )
    patches = parse_bgl_bytes(bgl)
    tile = TileRef(lat=45, lon=6)

    clamped = rasterize_tile(
        tile, patches, posts_per_degree=1800, to_msl=False, clamp_sea_level=True
    )
    assert clamped is not None
    valid = clamped.values[clamped.values != np.float32(NODATA)]
    # -2.0 m clamped to 0.0 m; -20.0 m depression and +500.0 m land preserved
    assert not np.any((valid < 0.0) & (valid >= -5.0))
    assert np.any(np.isclose(valid, 0.0, atol=0.05))
    assert np.any(np.isclose(valid, -20.0, atol=0.1))
    assert np.any(np.isclose(valid, 500.0, atol=0.1))

    raw = rasterize_tile(tile, patches, posts_per_degree=1800, to_msl=False, clamp_sea_level=False)
    assert raw is not None
    raw_valid = raw.values[raw.values != np.float32(NODATA)]
    assert np.any(np.isclose(raw_valid, -2.0, atol=0.1))
