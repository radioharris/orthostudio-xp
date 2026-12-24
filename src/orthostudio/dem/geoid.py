# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""EGM96 geoid undulation (WGS84 ellipsoidal height to orthometric MSL height).

MSFS 2024 heightmap BGLs store elevations as WGS84 ellipsoidal heights (``H_ellipsoid``), whereas
X-Plane 12 DSF meshes and standard DEM sources (COP30, Viewfinderpanoramas, SRTM) use orthometric
heights above mean sea level (``H_MSL = H_ellipsoid - N_geoid``). In the European Alps the geoid
undulation ``N`` is roughly +50 to +54 m; omitting this conversion creates a ~50 m cliff wherever
an MSFS LiDAR patch meets the base DEM.

The bundled ``data/egm96_halfdeg.npz`` grid is derived from the public-domain US NGA EGM96 15'
geoid model (``us_nga_egm96_15.tif``), subsampled to 0.5 degrees (361 x 720 posts, int16
centimetres) and evaluated by bilinear interpolation.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import numpy as np
from numpy.typing import ArrayLike, NDArray

__all__ = ["egm96_undulation", "ellipsoidal_to_msl"]

_GRID_PATH = Path(__file__).resolve().parent / "data" / "egm96_halfdeg.npz"


@lru_cache(maxsize=1)
def _load_grid() -> tuple[NDArray[np.float32], float, float, float]:
    with np.load(_GRID_PATH) as doc:
        meters = doc["cm"].astype(np.float32) * np.float32(0.01)
        lat_north = float(doc["lat_north"])
        lon_west = float(doc["lon_west"])
        step = float(doc["step"])
    return meters, lat_north, lon_west, step


def egm96_undulation(lat: ArrayLike, lon: ArrayLike) -> NDArray[np.float32]:
    """EGM96 geoid undulation ``N`` in metres at ``(lat, lon)`` (WGS84 degrees).

    Positive ``N`` means the geoid (MSL) lies above the WGS84 ellipsoid, so
    ``H_MSL = H_ellipsoid - N``.
    """
    grid, lat_north, lon_west, step = _load_grid()
    rows, cols = grid.shape
    lat_arr = np.clip(np.asarray(lat, dtype=np.float64), -90.0, 90.0)
    lon_arr = np.asarray(lon, dtype=np.float64)

    fy = (lat_north - lat_arr) / step
    fx = ((lon_arr - lon_west) % 360.0) / step

    r0 = np.clip(np.floor(fy).astype(np.int64), 0, rows - 2)
    r1 = r0 + 1
    c0 = np.floor(fx).astype(np.int64) % cols
    c1 = (c0 + 1) % cols

    dy = (fy - r0).astype(np.float32)
    dx = (fx - np.floor(fx)).astype(np.float32)

    top = grid[r0, c0] * (1.0 - dx) + grid[r0, c1] * dx
    bot = grid[r1, c0] * (1.0 - dx) + grid[r1, c1] * dx
    return (top * (1.0 - dy) + bot * dy).astype(np.float32)


def ellipsoidal_to_msl(
    heights: NDArray[np.float32],
    lat: ArrayLike,
    lon: ArrayLike,
    *,
    nodata: float | None = None,
) -> NDArray[np.float32]:
    """Convert WGS84 ellipsoidal ``heights`` to EGM96 MSL heights, preserving ``nodata``."""
    undulation = egm96_undulation(lat, lon)
    out = (heights - undulation).astype(np.float32, copy=False)
    if nodata is not None:
        mask = heights == np.float32(nodata)
        if np.any(mask):
            out = out.copy()
            out[mask] = np.float32(nodata)
    return out
