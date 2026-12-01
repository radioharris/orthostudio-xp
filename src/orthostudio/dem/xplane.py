# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""X-Plane 12's own relief as an elevation source: ``custom_dem = "XP12"`` (OrthoStudio XP only).

Decision: ``docs/decisions/0007-relief-xplane.md``.

Every X-Plane 12 Global Scenery DSF carries an ``elevation`` raster in its ``DEMS`` atom:
1201 x 1201 signed 16-bit posts (``DEMI`` flags ``0x5``), 3 arc-seconds, metres, scale 1,
offset 0, rows south to north, the sea at 0 m. Every tile sampled on a full install had that
shape. It is the geometry of a 3" ``.hgt`` cell, so :mod:`orthostudio.dem.raster` sends a cell down
the path Ortho4XP uses for one (void fill, 3x bilinear refinement to 3601) and through the same
3x3 assembly as ``View``.

This module only *reads* the raster, with the DSF's one reader of rasters
(:func:`orthostudio.dsf.xp12.read_rasters`); it does not import :mod:`orthostudio.dem.raster`
(which imports it), so there is no cycle.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from orthostudio.dsf.container import DsfFormatError, parse_dsf
from orthostudio.dsf.xp12 import read_global_scenery_dsf, read_rasters
from orthostudio.errors import OsxpError
from orthostudio.model import TileRef

__all__ = [
    "ELEVATION_RASTER",
    "XP12_INPUTS",
    "XP12_SOURCE",
    "elevation_posts",
    "read_elevation_posts",
    "xp12_squares",
]

F32 = NDArray[np.float32]

XP12_SOURCE = "XP12"
"""The ``custom_dem`` value that selects X-Plane 12's relief."""

ELEVATION_RASTER = "elevation"
"""Name of the relief raster in ``DEFN/DEMN``."""

XP12_INPUTS: dict[str, tuple[int, int]] = {
    "xp12": (0, 0),
    "xp12_s": (-1, 0),
    "xp12_n": (1, 0),
    "xp12_w": (0, -1),
    "xp12_e": (0, 1),
    "xp12_sw": (-1, -1),
    "xp12_se": (-1, 1),
    "xp12_nw": (1, -1),
    "xp12_ne": (1, 1),
}
"""Inputs of the rule ``orthostudio.dem``: the Global Scenery DSF of each cell of the 3x3 block, as
``(dlat, dlon)`` from the tile. Their digests enter the key, so an X-Plane update that changes
a DSF rebuilds the relief."""


def xp12_squares(tile: TileRef) -> dict[str, TileRef]:
    """The squares of the tile's 3x3 block, by their input name (:data:`XP12_INPUTS`), none past a
    pole: those X-Plane may have a Global Scenery DSF for. A build's inputs and the Library's
    night read the same squares."""
    return {
        name: tile.neighbour(dlat, dlon)
        for name, (dlat, dlon) in XP12_INPUTS.items()
        if -90 <= tile.lat + dlat < 90
    }


NODATA_I16 = -32768
"""The void post of a signed 16-bit raster; OrthoStudio XP's ``NODATA`` has the same value."""


def elevation_posts(data: bytes, *, tile: TileRef) -> F32:
    """The elevation raster of an in-memory Global Scenery DSF (``dsf.xp12.read_rasters``):
    float32 metres, north to south, its holes ``-32768``. Raises ``DSF_SOURCE_CORRUPTED`` when the
    DSF has no usable elevation raster."""
    try:
        dsf = parse_dsf(data)
        demn = dsf.find("DEFN/DEMN")
        dems = dsf.find("DEMS")
        if demn is None or dems is None:
            raise DsfFormatError("no DEMN or DEMS atom")
        rasters = read_rasters(demn.payload(data), dems.payload(data))
        if ELEVATION_RASTER not in rasters:
            raise DsfFormatError(f"no {ELEVATION_RASTER!r} raster among {sorted(rasters)}")
        elevation = rasters[ELEVATION_RASTER]
        if not elevation.post:
            raise DsfFormatError("elevation raster is pixel-centred, not post-centred")
        if elevation.width < 2 or elevation.height < 2:
            raise DsfFormatError(f"elevation raster is {elevation.width}x{elevation.height}")
        alt = elevation.values()
    except DsfFormatError as exc:
        raise OsxpError(
            "DSF_SOURCE_CORRUPTED", context={"tile": tile.name, "reason": str(exc)}
        ) from exc
    return np.where(np.isnan(alt), NODATA_I16, alt)[::-1].astype(np.float32)


def read_elevation_posts(path: Path, lat: int, lon: int) -> F32:
    """:func:`elevation_posts` of the DSF file at ``path`` (plain or 7z), for cell ``(lat, lon)``.

    Raises ``DSF_GLOBAL_SCENERY_MISSING``, ``DSF_GLOBAL_SCENERY_COPY_FAILED``,
    ``DSF_SOURCE_DECOMPRESS_FAILED`` or ``DSF_SOURCE_CORRUPTED``.
    """
    tile = TileRef(lat, lon)
    return elevation_posts(read_global_scenery_dsf(path, tile), tile=tile)
