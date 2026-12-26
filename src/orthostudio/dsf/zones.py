# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Texture (zoom level, provider) of every mesh cell of a tile.

Port of ``zone_list_to_ortho_dico`` (``O4_DSF_Utils.py:110-257``): a 4096² priority image of
the zones, the airport upgrade to ``cover_zl``, the ``Existing`` mode, and the texture of a
mesh-grid cell at its zoom level. One departure: a cell takes the level of every zone that covers
a pixel inside it, where Ortho4XP read the cell at its centre (:func:`cells_touched`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from math import cos, floor, pi
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

import numpy as np
from PIL import Image, ImageDraw

from orthostudio.dsf.params import DsfParams
from orthostudio.errors import OsxpError
from orthostudio.imagery.grid import EARTH_RADIUS, TextureId, texture_at, tile_to_wgs84
from orthostudio.model import TileRef

if TYPE_CHECKING:
    from orthostudio.airports import Airport, AirportIndex

log = logging.getLogger("orthostudio.dsf.zones")

__all__ = [
    "AirportCover",
    "TextureMap",
    "airport_covers",
    "listed_airport_covers",
    "listed_airports",
    "listed_airports_by_square",
    "texture_map",
]

IMAGE_SIDE = 4096
_MAX_ZONES = 254  # "L" image: the base zone is 1, zones 2..255

M_TO_LAT = 1 / (pi * EARTH_RADIUS / 180)
"""Degrees of latitude per metre (``O4_Geo_Utils.py:5-6``)."""


def m_to_lon(lat: float) -> float:
    """Degrees of longitude per metre at ``lat`` (``O4_Geo_Utils.py:14-15``)."""
    return M_TO_LAT / cos(pi * lat / 180)


class AirportCover(NamedTuple):
    """Bounds of an airport boundary in tile-relative degrees (``boundary.bounds`` of step 1)."""

    xmin: float
    ymin: float
    xmax: float
    ymax: float
    is_icao: bool


def airport_covers(vectors_dir: Path) -> list[AirportCover]:
    """The airports of a tile from the record its vector stage published in ``vectors_dir``.

    Returns the boundary bounds and whether the key is an ICAO code, in the record's order (the
    order of Ortho4XP's ``dico_airports``, ``O4_DSF_Utils.py:116-122``); an empty list when the
    tile has no airport, so no record.
    """
    from orthostudio.airports_vec.artefact import AIRPORTS_JSON, AIRPORTS_NPZ, read_airports

    directory = Path(vectors_dir)
    if not (directory / AIRPORTS_JSON).is_file() or not (directory / AIRPORTS_NPZ).is_file():
        return []
    out: list[AirportCover] = []
    try:
        for entry in read_airports(directory):
            boundary = entry["boundary"]
            if boundary is None:
                raise ValueError(f"airport {entry['key']!r} has no boundary")
            xmin, ymin, xmax, ymax = boundary.bounds
            out.append(AirportCover(xmin, ymin, xmax, ymax, entry["key_type"] == "icao"))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise OsxpError(
            "MESH_INPUT_MISSING",
            context={"path": str(directory / AIRPORTS_JSON), "reason": str(exc)},
            message=f"The airport record in {directory} cannot be read: {exc}.",
            remedy="Rebuild the vector stage of the tile, or disable the airport upgrade.",
        ) from exc
    return out


RUNWAY_MARGIN_M = 250.0
"""Around the runways of an airport in X-Plane's list, the ground its map data adds (aprons,
terminals), for a tile whose map data is not read yet."""
AIRPORT_SEARCH_PAD_DEG = 0.1
"""How far outside the tile an airport's reference point may lie and its runways still reach it."""


def listed_airports(
    index: AirportIndex, tile: TileRef, *, icao_only: bool = False
) -> list[Airport]:
    """The land airports of X-Plane's list that may reach ``tile``. Raises ``OSError`` or
    ``sqlite3.Error`` where the list cannot be read."""
    pad = AIRPORT_SEARCH_PAD_DEG
    return index.in_bounds(
        tile.lon - pad,
        tile.lat - pad,
        tile.lon + 1 + pad,
        tile.lat + 1 + pad,
        limit=10_000,
        kinds=["land"],
        icao_only=icao_only,
    )


def listed_airports_by_square(index: AirportIndex) -> dict[tuple[int, int], list[Airport]]:
    """:func:`listed_airports` of every square that has some, by (lat, lon), from one reading of
    the list: each square asked alone reads it whole, 1.5 ms, so 0.9 s for 600 squares."""
    pad = AIRPORT_SEARCH_PAD_DEG
    out: dict[tuple[int, int], list[Airport]] = {}
    for a in index.in_bounds(-180, -90, 180, 90, limit=1_000_000, kinds=["land"]):
        row, col = floor(a.lat), floor(a.lon)
        for lat in (row - 1, row, row + 1):
            if not lat - pad <= a.lat <= lat + 1 + pad:
                continue
            for lon in (col - 1, col, col + 1):
                if lon - pad <= a.lon <= lon + 1 + pad:
                    out.setdefault((lat, lon), []).append(a)
    return out


def listed_airport_covers(
    index: AirportIndex,
    tile: TileRef,
    *,
    icao_only: bool = False,
    picks: Callable[[Airport], bool] = lambda airport: True,
) -> list[AirportCover]:
    """The airports of X-Plane's list (``orthostudio.airports``) that may reach ``tile``, as the
    boundaries a tile's map data gives (:func:`airport_covers`): the box of each one's land
    runways, its reference point without one, widened by :data:`RUNWAY_MARGIN_M`. What the Plan
    counts before a tile's map data is read (``orthostudio.estimate``) and what Live's X-Plane
    mesh, which reads no map data, makes sharper (``orthostudio.live.xpmesh``). Only the
    airports ``picks`` accepts. Raises ``OSError`` or ``sqlite3.Error`` where the list cannot be
    read."""
    found = [a for a in listed_airports(index, tile, icao_only=icao_only) if picks(a)]
    dx, dy = RUNWAY_MARGIN_M * m_to_lon(tile.lat), RUNWAY_MARGIN_M * M_TO_LAT
    out = []
    for a in found:
        south, west, north, east = a.runways or (a.lat, a.lon, a.lat, a.lon)
        out.append(
            AirportCover(
                west - dx - tile.lon,
                south - dy - tile.lat,
                east + dx - tile.lon,
                north + dy - tile.lat,
                a.icao_explicit,
            )
        )
    return out


@dataclass(frozen=True)
class TextureMap:
    """Texture of every mesh cell: arrays over the ``mesh_zl`` grid covering the tile."""

    mesh_zl: int
    til_x_min: int
    til_y_min: int
    tex_x: np.ndarray
    """``(ny, nx)`` int32: ``til_x_text`` of the cell's texture."""
    tex_y: np.ndarray
    zl: np.ndarray
    """``(ny, nx)`` int16."""
    provider_idx: np.ndarray
    """``(ny, nx)`` int16, index into :attr:`providers`."""
    providers: tuple[str, ...]

    @property
    def shape(self) -> tuple[int, int]:
        return self.tex_x.shape  # type: ignore[return-value]

    def cell_index(self, til_x: np.ndarray, til_y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """``(row, col)`` of mesh cells ``(til_x, til_y)``; raises when outside the grid."""
        col = (til_x - self.til_x_min) // 16
        row = (til_y - self.til_y_min) // 16
        ny, nx = self.shape
        bad = (col < 0) | (col >= nx) | (row < 0) | (row >= ny)
        if bad.any():
            k = int(np.argmax(bad))
            raise OsxpError(
                "DSF_MESH_OUTSIDE_TILE",
                context={"til_x": int(til_x[k]), "til_y": int(til_y[k]), "mesh_zl": self.mesh_zl},
                message=f"Mesh cell ({int(til_x[k])}, {int(til_y[k])}) at ZL{self.mesh_zl} is "
                "outside the tile (mesh outside tile).",
                remedy="The mesh must be clamped to the 1x1 degree tile; rebuild it.",
            )
        return row, col

    def lookup(
        self, til_x: np.ndarray, til_y: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """``(tex_x, tex_y, zl, provider_idx)`` arrays for mesh cells ``(til_x, til_y)``."""
        row, col = self.cell_index(til_x, til_y)
        return (
            self.tex_x[row, col],
            self.tex_y[row, col],
            self.zl[row, col],
            self.provider_idx[row, col],
        )

    def texture(self, tex_x: int, tex_y: int, zl: int, provider_idx: int) -> TextureId:
        return TextureId(int(tex_x), int(tex_y), int(zl), self.providers[int(provider_idx)])


def _zone_image(
    tile: TileRef,
    zone_list: Iterable[Sequence[object]],
    default_zl: int,
    default_website: str,
) -> tuple[np.ndarray, list[tuple[int, str]]]:
    """Priority image (``:113``, ``:192-206``) and the ``(zl, provider)`` of each value."""
    zones = list(zone_list)
    if len(zones) > _MAX_ZONES:
        raise ValueError(f"zone_list holds {len(zones)} zones, at most {_MAX_ZONES} are supported")
    lat, lon = tile.lat, tile.lon
    base: tuple[list[float], int, str] = (
        [lat, lon, lat, lon + 1, lat + 1, lon + 1, lat + 1, lon, lat, lon],
        default_zl,
        default_website,
    )
    im = Image.new("L", (IMAGE_SIDE, IMAGE_SIDE), "black")
    draw = ImageDraw.Draw(im)
    values: list[tuple[int, str]] = [(0, "")]  # value 0 is never read (base covers the tile)
    for i, (coords, zl, provider) in enumerate([base, *zones[::-1]], start=1):
        pol = [
            (round((float(x) - lon) * 4095), round((lat + 1 - float(y)) * 4095))
            for (x, y) in zip(coords[1::2], coords[::2], strict=False)  # type: ignore[index]
        ]
        draw.polygon(pol, fill=i)
        values.append((int(zl), str(provider)))
    return np.asarray(im), values


def cell_pixels(tile: TileRef, mesh_zl: int) -> tuple[np.ndarray, np.ndarray, range, range]:
    """Where each mesh cell reads the zone image: ``(rows, cols, til_xs, til_ys)``.

    A cell is read at its centre, which is Ortho4XP's rule, and the centre is clamped into the
    tile and rounded onto the 4096² image. Both the build and the warning the page gives before
    it go through here, so the two can no longer answer differently about the same zone (found
    in review, 2026-09-23). Longitude depends only on ``til_x`` and latitude only on ``til_y``,
    so a tile costs two short arrays rather than a grid.
    """
    lat, lon = tile.lat, tile.lon
    first = texture_at(lat + 1, lon, mesh_zl, "")
    last = texture_at(lat, lon + 1, mesh_zl, "")
    xs = range(first.til_x, last.til_x + 1, 16)
    ys = range(first.til_y, last.til_y + 1, 16)
    side = float(2 ** (mesh_zl - 1))
    rat_x = (np.fromiter(xs, dtype=np.float64, count=len(xs)) + 8.0) / side - 1.0
    rat_y = 1.0 - (np.fromiter(ys, dtype=np.float64, count=len(ys)) + 8.0) / side
    lonp = np.clip(rat_x * 180.0, lon, lon + 1)
    latp = np.clip(360.0 / pi * np.arctan(np.exp(pi * rat_y)) - 90.0, lat, lat + 1)
    cols = np.round((lonp - lon) * 4095).astype(np.int32)
    rows = np.round((lat + 1 - latp) * 4095).astype(np.int32)
    return rows, cols, xs, ys


def cell_edges(tile: TileRef, mesh_zl: int) -> tuple[np.ndarray, np.ndarray]:
    """The pixels of the zone image on the edges of the mesh cells: ``(rows, cols)``, one more of
    each than there are cells, north and west first, clamped into the tile like the centres of
    :func:`cell_pixels`. Cell ``(row, col)`` lies between ``rows[row]`` and ``rows[row + 1]``,
    ``cols[col]`` and ``cols[col + 1]``."""
    lat, lon = tile.lat, tile.lon
    first = texture_at(lat + 1, lon, mesh_zl, "")
    last = texture_at(lat, lon + 1, mesh_zl, "")
    side = float(2 ** (mesh_zl - 1))
    til_x = np.arange(first.til_x, last.til_x + 17, 16, dtype=np.float64)
    til_y = np.arange(first.til_y, last.til_y + 17, 16, dtype=np.float64)
    lons = np.clip((til_x / side - 1.0) * 180.0, lon, lon + 1)
    lats = np.clip(360.0 / pi * np.arctan(np.exp(pi * (1.0 - til_y / side))) - 90.0, lat, lat + 1)
    cols = np.round((lons - lon) * 4095).astype(np.int64)
    rows = np.round((lat + 1 - lats) * 4095).astype(np.int64)
    return rows, cols


def _inside(first: int, last: int) -> slice:
    """The pixels strictly between two edges: a zone drawn up to a cell's edge, as one laid on
    the squares is, reaches no further. A cell thinner than that, at the tile's border, keeps
    both its edges."""
    if last - first >= 2:
        return slice(first + 1, last)
    return slice(max(0, first), min(IMAGE_SIDE, last + 1))


def cells_touched(zone_im: np.ndarray, rows: np.ndarray, cols: np.ndarray) -> np.ndarray:
    """``(ny, nx)``: the value of the first zone of the list that covers a pixel inside each
    cell, else 1, the tile's own level (the image paints the first zone last, so it has the
    highest value).

    Ortho4XP reads each cell at its centre: a zone holding no centre raised nothing, and the part
    of a zone around a cell whose centre it missed stayed at the tile's level. A user drew eleven
    ZL18 zones over helipads and a hospital, seven of them raised nothing, and the rest ended in
    straight seams across what he had drawn (2026-09-29). A zone now takes every cell it covers
    a pixel of, about 25 m: whatever is drawn is at least at the zone's level."""
    ny, nx = len(rows) - 1, len(cols) - 1
    by_column = np.empty((zone_im.shape[0], nx), dtype=zone_im.dtype)
    for col in range(nx):
        by_column[:, col] = zone_im[:, _inside(int(cols[col]), int(cols[col + 1]))].max(axis=1)
    touched = np.empty((ny, nx), dtype=np.int32)
    for row in range(ny):
        touched[row, :] = by_column[_inside(int(rows[row]), int(rows[row + 1])), :].max(axis=0)
    return touched


def _airport_array(
    tile: TileRef, params: DsfParams, airports: Sequence[AirportCover]
) -> np.ndarray:
    """Boolean 4096² image of the airport rectangles snapped to ``cover_zl`` (``:114-173``)."""
    arr = np.zeros((IMAGE_SIDE, IMAGE_SIDE), dtype=np.bool_)
    lat, lon = tile.lat, tile.lon
    ext = 1000 * params.cover_extent
    for apt in airports:
        if params.cover_airports_with_highres == "ICAO" and not apt.is_icao:
            continue
        xmin = apt.xmin - ext * m_to_lon(lat)
        xmax = apt.xmax + ext * m_to_lon(lat)
        ymax = apt.ymax + ext * M_TO_LAT
        ymin = apt.ymin - ext * M_TO_LAT
        t_left = texture_at(ymax + lat, xmin + lon, params.cover_zl, "")
        ymax, xmin = tile_to_wgs84(t_left.til_x, t_left.til_y, params.cover_zl)
        ymax -= lat
        xmin -= lon
        t_right = texture_at(ymin + lat, xmax + lon, params.cover_zl, "")
        ymin, xmax = tile_to_wgs84(t_right.til_x + 16, t_right.til_y + 16, params.cover_zl)
        ymin -= lat
        xmax -= lon
        xmin, xmax = max(0, xmin), min(1, xmax)
        ymin, ymax = max(0, ymin), min(1, ymax)
        if xmin > xmax or ymin > ymax:
            # wholly outside the tile: its negative rows or columns would slice the image from
            # the other side (X-Plane's airport list round a square, orthostudio.live.xpmesh)
            continue
        colmin, colmax = round(xmin * 4095), round(xmax * 4095)
        rowmax, rowmin = round((1 - ymin) * 4095), round((1 - ymax) * 4095)
        arr[rowmin : rowmax + 1, colmin : colmax + 1] = True
    return arr


def _say_the_zones_that_raise_nothing(
    tile: TileRef, params: DsfParams, values: Sequence[tuple[int, str]], claimed: set[int]
) -> None:
    """Name the zones that no mesh cell took, so they are not silently paid for.

    A zone takes every cell it covers a pixel of (:func:`cells_touched`). One takes none only when
    the zones above it in the list take every cell it covers, or when it is thinner than a pixel
    of the zone image. When a cell's level was read at its centre, Ortho4XP's rule, a user set a
    300 m band to a sharper level, built, and saw no change and no word (2026-09-23).
    """
    zones = list(params.zone_list)
    for value in range(2, len(values)):  # 0 unused, 1 is the tile itself, then the zones
        if value in claimed:
            continue
        # ``_zone_image`` paints them reversed, so that the first of the list ends on top
        position = len(zones) + 1 - value
        zl, _provider = values[value]
        log.warning(
            "%s: the zone %d of the list (level %d) takes no mesh cell, so its level changes "
            "nothing: the zones above it in the list take every cell it covers, or it is "
            "thinner than a pixel of the zone image, about %d m here. Its colours follow its "
            "shape either way",
            tile.name,
            position + 1,
            zl,
            _pixel_metres(tile),
        )


def _pixel_metres(tile: TileRef) -> int:
    """The width of one pixel of the zone image here, in metres: a degree of longitude over 4095."""
    around = 2 * pi * EARTH_RADIUS * cos(pi * (tile.lat + 0.5) / 180.0)
    return round(around / 360.0 / (IMAGE_SIDE - 1))


def lowest_zl(
    tile: TileRef, zone_list: Iterable[Sequence[object]], default_zl: int, mesh_zl: int
) -> int:
    """The lowest level among the textures of the tile, as :func:`texture_map` gives them.

    The airports' and the existing textures only ever raise a cell, so the zones alone decide
    it: the tile's own level unless the zones take every cell, else the lowest zone holding one.
    """
    zones = list(zone_list)
    if not zones:
        return int(default_zl)
    zone_im, values = _zone_image(tile, zones, default_zl, "")
    touched = cells_touched(zone_im, *cell_edges(tile, mesh_zl))
    return min(values[int(v)][0] for v in np.unique(touched))


def texture_map(
    tile: TileRef,
    params: DsfParams,
    *,
    airports: Sequence[AirportCover] = (),
    existing_textures: Iterable[TextureId] = (),
) -> TextureMap:
    """The texture of every mesh cell of the tile (``zone_list_to_ortho_dico``).

    ``airports`` is consulted only when ``cover_airports_with_highres`` is ``True`` or
    ``ICAO``; ``existing_textures`` only when it is ``Existing``.
    """
    lat, lon, mesh_zl = tile.lat, tile.lon, params.mesh_zl
    zone_im, values = _zone_image(tile, params.zone_list, params.default_zl, params.default_website)
    upgrade = params.cover_airports_with_highres in ("True", "ICAO")
    apt_arr = _airport_array(tile, params, airports) if upgrade else None
    rows, cols, xs, ys = cell_pixels(tile, mesh_zl)  # the airports are still read at the centre
    touched = cells_touched(zone_im, *cell_edges(tile, mesh_zl))
    first = texture_at(lat + 1, lon, mesh_zl, "")
    ny, nx = len(ys), len(xs)
    tex_x = np.zeros((ny, nx), dtype=np.int32)
    tex_y = np.zeros((ny, nx), dtype=np.int32)
    zl_arr = np.zeros((ny, nx), dtype=np.int16)
    prov_arr = np.zeros((ny, nx), dtype=np.int16)
    providers: dict[str, int] = {}
    claimed: set[int] = set()
    for col, til_x in enumerate(xs):
        x = int(cols[col])
        for row, til_y in enumerate(ys):
            y = int(rows[row])
            chosen = int(touched[row, col])
            claimed.add(chosen)
            zl, provider = values[chosen]
            if apt_arr is not None and apt_arr[y, x]:
                zl = max(zl, params.airport_zl(provider))
            factor = 2 ** (mesh_zl - zl)
            tex_x[row, col] = 16 * (int(til_x / factor) // 16)
            tex_y[row, col] = 16 * (int(til_y / factor) // 16)
            zl_arr[row, col] = zl
            prov_arr[row, col] = providers.setdefault(provider, len(providers))
    _say_the_zones_that_raise_nothing(tile, params, values, claimed)
    if params.cover_airports_with_highres == "Existing":
        for t in existing_textures:  # ``:231-257``: claims cells unless a higher zl is there
            if t.zl > mesh_zl:
                raise ValueError(f"existing texture {t} is above mesh_zl {mesh_zl}")
            factor = 2 ** (mesh_zl - t.zl)
            c0 = max(0, (t.til_x * factor - first.til_x) // 16)
            c1 = min(nx, ((t.til_x + 16) * factor - first.til_x + 15) // 16)
            r0 = max(0, (t.til_y * factor - first.til_y) // 16)
            r1 = min(ny, ((t.til_y + 16) * factor - first.til_y + 15) // 16)
            if c0 >= c1 or r0 >= r1:
                continue
            claim = zl_arr[r0:r1, c0:c1] <= t.zl
            tex_x[r0:r1, c0:c1][claim] = t.til_x
            tex_y[r0:r1, c0:c1][claim] = t.til_y
            zl_arr[r0:r1, c0:c1][claim] = t.zl
            prov_arr[r0:r1, c0:c1][claim] = providers.setdefault(t.provider, len(providers))
    return TextureMap(
        mesh_zl=mesh_zl,
        til_x_min=first.til_x,
        til_y_min=first.til_y,
        tex_x=tex_x,
        tex_y=tex_y,
        zl=zl_arr,
        provider_idx=prov_arr,
        providers=tuple(providers),
    )
