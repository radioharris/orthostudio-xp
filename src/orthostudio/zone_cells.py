# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The squares of about 1 km a zone will take, as the build takes them.

A zone does not stop on its outline: every mesh cell it covers a part of takes its level, so the
sharp area runs in straight lines up to a cell beyond what was drawn, and a zone under the zones
above it in the list may take none. The cells are found by the build's own code (``dsf.zones``), so
that the map shows what is built.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from itertools import pairwise
from math import pi
from typing import Any, NamedTuple

import numpy as np
import shapely
from shapely.geometry.base import BaseGeometry

from orthostudio.dsf.zones import _zone_image, cell_edges, cells_touched
from orthostudio.errors import OsxpError
from orthostudio.imagery.grid import texture_at
from orthostudio.imagery.providers import Provider
from orthostudio.model import TileRef
from orthostudio.zones import (
    MAX_TILE_ENTRIES,
    Zone,
    ZoneEntry,
    tiles_touched,
    zones_for_tile,
)

__all__ = ["cell_bounds", "zone_cells"]


def cell_bounds(tile: TileRef, mesh_zl: int) -> tuple[np.ndarray, np.ndarray]:
    """The longitudes and latitudes of the mesh cells' edges, west and north first, clamped into
    the tile: the same edges as :func:`orthostudio.dsf.zones.cell_edges`, before they are rounded
    onto the zone image."""
    lat, lon = tile.lat, tile.lon
    first = texture_at(lat + 1, lon, mesh_zl, "")
    last = texture_at(lat, lon + 1, mesh_zl, "")
    side = float(2 ** (mesh_zl - 1))
    til_x = np.arange(first.til_x, last.til_x + 17, 16, dtype=np.float64)
    til_y = np.arange(first.til_y, last.til_y + 17, 16, dtype=np.float64)
    lons = np.clip((til_x / side - 1.0) * 180.0, lon, lon + 1)
    lats = np.clip(360.0 / pi * np.arctan(np.exp(pi * (1.0 - til_y / side))) - 90.0, lat, lat + 1)
    return lons, lats


class _Taken(NamedTuple):
    """The cells one entry of a tile's ``zone_list`` takes."""

    cells: int
    ground: BaseGeometry
    area: list[list[list[list[float]]]]


_TileKey = tuple[TileRef, int, tuple[tuple[float, ...], ...]]
"""A tile, its ``mesh_zl``, and the outlines of its entries in order."""

_last: dict[_TileKey, list[_Taken]] = {}
"""The tiles of the last call, kept because an edit changes only a few of them."""


def zone_cells(
    zones: Sequence[Zone],
    provider: str,
    *,
    mesh_zl: int = 19,
    registry: Mapping[str, Provider] | None = None,
) -> list[dict[str, Any]]:
    """For each zone, in the document's order: ``{id, count, area}``. ``count`` is how many cells
    it takes; ``area`` the ground they cover, the cells merged into polygons, each a list of rings
    ``[[lon, lat], ...]``, the outer one first, then its holes: a zone over a whole tile is twelve
    thousand cells at ``mesh_zl`` 19, and the page draws one outline. A zone whose count is 0
    raises nothing: the zones above it take every cell it covers.

    The zones of a tile holding more of them than a build takes are left out of the answer: that
    tile cannot be built, and the others still show their cells. ``ZONE_INVALID`` (a level above
    ``mesh_zl``) is raised as the build raises it (:func:`orthostudio.zones.zones_for_tile`).
    """
    global _last
    touching: dict[TileRef, list[Zone]] = {}
    for zone in zones:
        for tile in tiles_touched(zone):
            touching.setdefault(tile, []).append(zone)

    taken: dict[str, list[_Taken]] = {zone.id: [] for zone in zones}
    worked_out: dict[_TileKey, list[_Taken]] = {}
    for tile, its_zones in touching.items():
        parts = _parts(tile, its_zones, provider, mesh_zl, registry)
        if parts is None:
            for zone in its_zones:
                taken.pop(zone.id, None)
            continue
        entries = [entry for _zone, entry in parts]
        key = (tile, mesh_zl, tuple(tuple(coords) for coords, _zl, _provider in entries))
        worked_out[key] = cells = _last.get(key) or _tile_cells(tile, mesh_zl, entries)
        for (zone_id, _entry), its_cells in zip(parts, cells, strict=True):
            if zone_id in taken:
                taken[zone_id].append(its_cells)
    _last = worked_out
    return [
        {"id": zone, "count": sum(part.cells for part in parts), "area": _area(parts)}
        for zone, parts in taken.items()
    ]


def _parts(
    tile: TileRef,
    zones: Sequence[Zone],
    provider: str,
    mesh_zl: int,
    registry: Mapping[str, Provider] | None,
) -> list[tuple[str, ZoneEntry]] | None:
    """The parts of ``zones`` on ``tile``, each with the id of its zone. None when there are more
    than a build takes."""
    parts: list[tuple[str, ZoneEntry]] = []
    for zone in zones:
        try:
            entries = zones_for_tile([zone], tile, provider, registry=registry, mesh_zl=mesh_zl)
        except OsxpError as exc:
            if exc.code != "ZONE_TOO_MANY":
                raise
            return None
        parts += [(zone.id, entry) for entry in entries]
    return parts if len(parts) <= MAX_TILE_ENTRIES else None


def _tile_cells(tile: TileRef, mesh_zl: int, entries: Sequence[ZoneEntry]) -> list[_Taken]:
    """The cells each of ``entries`` takes on ``tile``, in the same order."""
    image, _values = _zone_image(tile, entries, 0, "")
    touched = cells_touched(image, *cell_edges(tile, mesh_zl))
    lons, lats = cell_bounds(tile, mesh_zl)
    rows, cols = np.nonzero(touched >= 2)
    # value v is entries[len + 1 - v]: the image paints the list backwards, so that the first
    # zone, painted last, holds the highest value
    entry = len(entries) + 1 - touched[rows, cols]
    order = np.argsort(entry, kind="stable")
    rows, cols, entry = rows[order], cols[order], entry[order]
    # one box for the cells side by side on a row: they merge faster than one box a cell
    starts = np.flatnonzero(
        (np.diff(entry, prepend=-1) != 0)
        | (np.diff(rows, prepend=-1) != 0)
        | (np.diff(cols, prepend=-1) != 1)
    )
    lengths = np.diff(np.append(starts, len(cols)))
    top, west = rows[starts], cols[starts]
    boxes = shapely.box(lons[west], lats[top + 1], lons[west + lengths], lats[top])
    out = []
    for first, last in pairwise(np.searchsorted(entry[starts], np.arange(len(entries) + 1))):
        ground = shapely.union_all(boxes[first:last])
        out.append(_Taken(int(lengths[first:last].sum()), ground, _rings(ground)))
    return out


def _area(parts: Sequence[_Taken]) -> list[list[list[list[float]]]]:
    """The ground of a zone's parts: several where a zone crosses tiles. The cells share their
    edges exactly, so they merge cleanly."""
    if len(parts) == 1:
        return parts[0].area
    return _rings(shapely.union_all([part.ground for part in parts]))


def _rings(ground: BaseGeometry) -> list[list[list[list[float]]]]:
    """One entry per polygon of ``ground``, its outer ring then its holes, ``[lon, lat]``."""
    if ground.is_empty:
        return []
    out = []
    for poly in getattr(ground, "geoms", [ground]):
        poly = poly.simplify(0)  # the corners left along straight runs of cells
        rings = [poly.exterior, *poly.interiors]
        out.append([[[round(x, 6), round(y, 6)] for x, y in ring.coords] for ring in rings])
    return out
