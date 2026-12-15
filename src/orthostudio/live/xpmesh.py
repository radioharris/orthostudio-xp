# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Live's photos on X-Plane 12's own ground: a square of X-Plane's Global Scenery cut along the
borders of Live's textures, on the pilot's computer, nothing downloaded for the ground.

:func:`make_square` writes a square of a region shaped as one of Live's own mesh
(``names.own_mesh``: its terrain files named in ``terrain-lists``, each made from its name), and
its overlay:

- **The ground** (:func:`square_dsf`). X-Plane's physical triangles are kept, each cut flat along
  the borders of Live's textures (``orthostudio.dsf.cut``), so that each piece lies on one texture
  and takes it, its points their texture coordinates, as Live's own squares name their photos.
  Which texture a place takes is the rule of Live's own mesh, shared: ``dsf.zones.texture_map``
  with its zooms and its airports' (:func:`live_params`), the airports from X-Plane's own list
  (``dsf.zones.listed_airport_covers``), Live's own mesh reading them from OSM's outlines. X-Plane's
  water stays on ``terrain_Water``, as X-Plane draws it; with soft banks, by its shores it takes the
  photo through its masks (:func:`write_masks`), as Live's own mesh's sea.
  X-Plane's blends of one land class into the next (overlay patches over the same triangles) are
  dropped: the photo shows the ground. X-Plane's rasters (elevation, sea level, sound, seasons)
  are copied unchanged.
- **The heights.** X-Plane's points keep their place on its pool grid and their height as X-Plane
  gives it, « from the raster » or its own, so that its relief and its flattened airports stay
  its own (``dsf.encode.build_dsf_on_grid``). A point the cut makes takes its height
  along the edge it lies on, from the edge's two ends, an end « from the raster » read there
  (``dsf.xp12.raster_height``); next to a hole of the raster, it is left « from the raster » too.
- **Roads, forests and buildings** (:func:`write_overlay`): X-Plane's own of the square, cut out of
  the same DSF with Build's exclusions (``overlays.overlay_dsf``), in a folder laid out as Live's
  overlays (``<overlays>/Earth nav data/<10 degrees>/<square>.dsf``).
"""

from __future__ import annotations

import contextlib
import functools
import math
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from orthostudio.dsf.container import DsfFile, parse_dsf
from orthostudio.dsf.cut import CutMesh, Line, cut
from orthostudio.dsf.decode import DecodedDsf, decode_dsf, plane_values
from orthostudio.dsf.encode import (
    BUILTIN_WATER,
    MAX_U16,
    RASTER_HEIGHT,
    DsfBuild,
    GridMesh,
    build_dsf_on_grid,
)
from orthostudio.dsf.params import DsfParams
from orthostudio.dsf.xp12 import (
    Raster,
    Xp12Rasters,
    raster_height,
    read_global_scenery_dsf,
    read_rasters,
)
from orthostudio.dsf.zones import AirportCover, TextureMap, texture_map
from orthostudio.fsutil import atomic_write_bytes, atomic_write_text
from orthostudio.imagery.grid import (
    TextureId,
    parse_texture_name,
    texture_bbox,
    tile_to_wgs84,
)
from orthostudio.model import TileRef

from .meshstore import TERRAIN_LISTS
from .rings import AIRPORT_EXTENT_KM, AIRPORT_ZOOM, MESH_ZOOM

__all__ = [
    "Ground",
    "SquareMade",
    "cut_ground",
    "live_params",
    "make_square",
    "read_ground",
    "square_dsf",
    "texture_borders",
    "write_overlay",
    "write_square",
]


def live_params() -> DsfParams:
    """The settings Live's own mesh is baked with that say which texture a place takes: textures of
    :data:`MESH_ZOOM`, those within :data:`AIRPORT_EXTENT_KM` of an airport of
    :data:`AIRPORT_ZOOM`, all named after ``BI``, Live's own mesh's. The rest of Live
    (``rings.zoom_for``) reads a texture of :data:`AIRPORT_ZOOM` as an airport's: its zoom settings
    change a texture's file, never its name, and the mesh's zooms are what X-Plane's mesh is cut
    along too."""
    return DsfParams(
        default_zl=MESH_ZOOM,
        default_website="BI",
        cover_airports_with_highres="True",
        cover_zl=AIRPORT_ZOOM,
        cover_extent=AIRPORT_EXTENT_KM,
    )


# --------------------------------------------------------------------------- X-Plane's ground


@dataclass(frozen=True)
class Ground:
    """X-Plane's ground of a square, as its Global Scenery DSF holds it: each point once, on the
    DSF's pool grid (pools ``2 ** -level`` degrees wide, a point ``(gx, gy)`` steps of
    ``2 ** -level / 65535`` degrees from the square's corner), its height (NaN: from the raster),
    the raw planes of its normal and of its water entry; the physical triangles as X-Plane winds
    them (clockwise), those on ``terrain_Water``; the rasters, raw, and the elevation raster among
    them (``dsf.xp12.Raster``)."""

    level: int
    gx: np.ndarray
    gy: np.ndarray
    z: np.ndarray
    normals: np.ndarray
    water_planes: np.ndarray
    tris: np.ndarray
    water: np.ndarray
    rasters: Xp12Rasters
    elevation: Raster

    @property
    def step(self) -> float:
        return 2.0**-self.level / MAX_U16

    def raster_heights(self, tile: TileRef) -> np.ndarray:
        """Every point's height in metres, a height « from the raster » read there; NaN next to a
        hole of the raster (``dsf.xp12.raster_height``), which a point the cut makes beside it
        takes, written then « from the raster » (``dsf.encode.build_dsf_on_grid``)."""
        z = self.z.copy()
        r = np.isnan(z)
        z[r] = raster_height(
            self.elevation,
            tile,
            tile.lat + self.gy[r] * self.step,
            tile.lon + self.gx[r] * self.step,
        )
        return z


def read_ground(data: bytes, tile: TileRef, dsf: DsfFile | None = None) -> Ground:
    """X-Plane's ground of ``tile`` from its Global Scenery DSF (decompressed; ``dsf``: its atoms,
    parsed already): its physical patches, land and water, its blends' overlay patches left out,
    the pools they use the only ones read. Raises ``ValueError`` for a DSF whose ground is not on
    one grid of pools, or with no elevation raster."""
    dsf = parse_dsf(data) if dsf is None else dsf
    dec = decode_dsf(data, dsf)
    demn, dems = dsf.find("DEFN/DEMN"), dsf.find("DEMS")
    if demn is None or dems is None:
        raise ValueError(f"{tile.name}: X-Plane's DSF has no rasters")
    rasters = Xp12Rasters(demn.payload(data), dems.payload(data))
    elevation = read_rasters(rasters.demn, rasters.dems).get("elevation")
    if elevation is None:
        raise ValueError(f"{tile.name}: X-Plane's DSF has no elevation raster")

    physical = [p for p in dec.patches if p.flag & 1]
    corners = np.concatenate([p.corners for p in physical]).reshape(-1, 2)
    on_water = np.repeat(
        [dec.terrains[p.terrain] == BUILTIN_WATER for p in physical],
        [len(p.corners) for p in physical],
    )
    entries = _Entries(dec, corners[:, 0], corners[:, 1], tile)
    at = entries.at
    level, gx, gy = _on_grid(dec.scales, entries, tile)
    z = entries.plane(2)
    z[z == RASTER_HEIGHT] = np.nan
    normals = np.stack(
        [_raw(entries.plane(3, 0.0), 2.0, -1.0), _raw(entries.plane(4, 0.0), 2.0, -1.0)], axis=1
    )
    water_planes = np.stack([_raw(entries.plane(5, 0.0)), _raw(entries.plane(6, 0.0))], axis=1)

    # each point once, the planes of its first entry
    _, first, node = np.unique(
        gx * ((MAX_U16 << level) + 1) + gy, return_index=True, return_inverse=True
    )
    water_entry = np.zeros(len(entries.pool), dtype=bool)
    water_entry[at.reshape(-1, 3)[on_water]] = True
    wp = water_planes[first].copy()
    wp[node[water_entry]] = water_planes[water_entry]
    tris = node[at].reshape(-1, 3)
    return Ground(
        level,
        gx[first],
        gy[first],
        z[first],
        normals[first],
        wp,
        tris,
        on_water,
        rasters,
        elevation,
    )


class _Entries:
    """The pool entries the triangles' corners name (``pool``, ``index`` each), each once, in the
    order of their pools and of their places in them: each one's ``pool`` and ``index``, its raw
    planes (``raw``, zero past its pool's), and each corner's entry (``at``). The pools are read
    and laid one after the other, a corner's entry found by its row there, without sorting."""

    def __init__(self, dec: DecodedDsf, pool: np.ndarray, index: np.ndarray, tile: TileRef):
        used = np.flatnonzero(np.bincount(pool, minlength=len(dec.pools)))
        tables = [dec.pools[p] for p in used]
        rows = np.array([len(t) for t in tables], dtype=np.int64)
        start = np.zeros(len(dec.pools), dtype=np.int64)
        start[used] = np.cumsum(rows) - rows
        size = np.zeros(len(dec.pools), dtype=np.int64)
        size[used] = rows
        if (index >= size[pool]).any():
            raise ValueError(f"{tile.name}: X-Plane's DSF names a point beyond its pool")
        row = start[pool] + index
        taken = np.zeros(int(rows.sum()), dtype=bool)
        taken[row] = True
        self.at = (np.cumsum(taken) - 1)[row]
        taken_rows = np.flatnonzero(taken)
        self.pool = np.repeat(used, rows)[taken_rows]
        self.index = taken_rows - start[self.pool]
        self.planes = np.zeros(len(dec.pools), dtype=np.int64)
        self.planes[used] = [t.shape[1] for t in tables]
        self.raw = np.zeros((len(taken_rows), int(self.planes.max())), dtype=np.uint16)
        bounds = np.searchsorted(self.pool, np.r_[used, len(dec.pools)]).tolist()
        for table, lo, hi in zip(tables, bounds[:-1], bounds[1:], strict=True):
            self.raw[lo:hi, : table.shape[1]] = table[self.index[lo:hi]]
        self.scales = np.zeros((len(dec.pools), self.raw.shape[1], 2))
        for p in used.tolist():
            sc = dec.scales[p][: self.raw.shape[1]]
            self.scales[p, : len(sc)] = sc

    def plane(self, j: int, missing: float = np.nan) -> np.ndarray:
        """Plane ``j`` of each entry, decoded (``decode.plane_values``), ``missing`` where its pool
        has none."""
        if j >= self.raw.shape[1]:
            return np.full(len(self.pool), missing)
        out = plane_values(self.raw[:, j], self.scales[self.pool, j])
        out[self.planes[self.pool] <= j] = missing
        return out


def _raw(value: np.ndarray, scale: float = 1.0, offset: float = 0.0) -> np.ndarray:
    """A plane's value back to its 16-bit raw on the plane ``(scale, offset)``."""
    return np.clip(np.round((value - offset) / scale * MAX_U16), 0, MAX_U16).astype(np.uint16)


def _on_grid(
    scales: list[np.ndarray], entries: _Entries, tile: TileRef
) -> tuple[int, np.ndarray, np.ndarray]:
    """``(level, gx, gy)`` of each entry: the grid its pools lie on, ``2 ** -level`` degrees
    wide, the same for every pool used, and each entry's place on it."""
    cells = np.zeros((len(scales), 2), dtype=np.int64)
    levels = set()
    for p in np.unique(entries.pool).tolist():
        sc = scales[p].astype(np.float64)
        width = sc[0, 0]
        level = round(-math.log2(width)) if width > 0 else -1
        cell_x, cell_y = (sc[0, 1] - tile.lon) / width, (sc[1, 1] - tile.lat) / width
        if (
            level < 0
            or width != 2.0**-level
            or sc[1, 0] != width
            or cell_x != round(cell_x)
            or cell_y != round(cell_y)
        ):
            raise ValueError(f"{tile.name}: pool {p} of X-Plane's DSF is on no grid ({sc[:2]})")
        levels.add(level)
        cells[p] = round(cell_x), round(cell_y)
    if len(levels) != 1:
        raise ValueError(f"{tile.name}: X-Plane's DSF has pools of several sizes ({levels})")
    gx = cells[entries.pool, 0] * MAX_U16 + entries.raw[:, 0].astype(np.int64)
    gy = cells[entries.pool, 1] * MAX_U16 + entries.raw[:, 1].astype(np.int64)
    return levels.pop(), gx, gy


# --------------------------------------------------------------------------- the cut


def texture_borders(tile: TileRef, tmap: TextureMap) -> list[Line]:
    """Where two textures of ``tmap`` meet inside the square: the lines between its cells (16 x 16
    tiles at ``tmap.mesh_zl``) whose textures differ, each with the pieces where they do."""
    tex = (
        (tmap.tex_x.astype(np.int64) << 40)
        | (tmap.tex_y.astype(np.int64) << 16)
        | (tmap.zl.astype(np.int64) << 8)
        | tmap.provider_idx.astype(np.int64)
    )
    ny, nx = tex.shape
    lons = np.array(
        [tile_to_wgs84(tmap.til_x_min + 16 * c, 0, tmap.mesh_zl)[1] for c in range(nx + 1)]
    )
    lats = np.array(
        [tile_to_wgs84(0, tmap.til_y_min + 16 * r, tmap.mesh_zl)[0] for r in range(ny + 1)]
    )
    out = []
    for col in np.flatnonzero((tex[:, 1:] != tex[:, :-1]).any(axis=0)):
        if tile.lon < lons[col + 1] < tile.lon + 1:
            first, last = _runs(tex[:, col + 1] != tex[:, col])
            south, north = lats[last + 1], lats[first]  # rows go south
            out.append(_line(0, lons[col + 1], south, north, tile.lat))
    for row in np.flatnonzero((tex[1:, :] != tex[:-1, :]).any(axis=1)):
        if tile.lat < lats[row + 1] < tile.lat + 1:
            first, last = _runs(tex[row + 1, :] != tex[row, :])
            out.append(_line(1, lats[row + 1], lons[first], lons[last + 1], tile.lon))
    return out


def _runs(differ: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The first and last index of each run of True."""
    d = np.diff(np.r_[0, differ.astype(np.int8), 0])
    return np.flatnonzero(d == 1), np.flatnonzero(d == -1) - 1


def _line(axis: int, at: float, starts: np.ndarray, ends: np.ndarray, corner: int) -> Line:
    """A border, its pieces kept to the square (``corner`` to ``corner + 1`` on the other axis)
    and in increasing order."""
    lo, hi = np.minimum(starts, ends), np.maximum(starts, ends)
    order = np.argsort(lo)
    return Line(
        axis,
        float(at),
        np.clip(lo[order], corner, corner + 1),
        np.clip(hi[order], corner, corner + 1),
    )


def cut_ground(
    tile: TileRef, ground: Ground, lines: Sequence[Line], *, water_too: bool = False
) -> CutMesh:
    """X-Plane's ``ground`` of ``tile`` cut flat along ``lines``, the borders of Live's textures
    (:func:`texture_borders`): its points in X-Plane's order first, then those the cut made, each
    with its height, normal and water planes; each piece's ``kind`` whether it is water. The land
    alone is cut, the water too with ``water_too``: its pieces by a shore then take the photo
    through its mask."""
    xy = np.stack([tile.lon + ground.gx * ground.step, tile.lat + ground.gy * ground.step], axis=1)
    values = np.column_stack(
        [ground.raster_heights(tile), ground.normals, ground.water_planes]
    ).astype(np.float64)
    cuttable = np.ones(len(ground.tris), dtype=bool) if water_too else ~ground.water
    mesh = CutMesh(xy, values, ground.tris, cuttable, ground.water)
    # a point within half a step of a line is on it: no piece thinner than the grid's step
    return cut(mesh, lines, eps=ground.step / 2)


def square_dsf(
    tile: TileRef,
    ground: Ground,
    *,
    airports: Sequence[AirportCover] = (),
    masks: MaskFiles | None = None,
) -> tuple[DsfBuild, dict[str, float]]:
    """The DSF of ``tile`` on X-Plane's ``ground`` (the module's docstring), its ground cut
    (:func:`cut_ground`), and the time of each step; with ``masks`` (:func:`masks_in`), the water
    of each texture they have a mask of laid with the photo through it, as Live's own mesh lays its
    sea, the rest on ``terrain_Water``."""
    times: dict[str, float] = {}
    t0 = time.perf_counter()
    params = live_params()
    tmap = texture_map(tile, params, airports=airports)
    lines = texture_borders(tile, tmap)
    done = cut_ground(tile, ground, lines, water_too=masks is not None)
    t1 = time.perf_counter()
    times["cut_s"] = t1 - t0
    n = len(ground.gx)

    def steps(coord: np.ndarray, corner: int) -> np.ndarray:
        """The cut's points on X-Plane's grid, the nearest place: theirs is on a line."""
        return np.round((coord - corner) / ground.step).astype(np.int64)

    grid = GridMesh(
        level=ground.level,
        gx=np.concatenate([ground.gx, steps(done.xy[n:, 0], tile.lon)]),
        gy=np.concatenate([ground.gy, steps(done.xy[n:, 1], tile.lat)]),
        z=np.concatenate([ground.z, done.values[n:, 0]]),
        normals=np.round(np.nan_to_num(done.values[:, 1:3])).astype(np.uint16),
        water_planes=np.round(np.nan_to_num(done.values[:, 3:5])).astype(np.uint16),
        tris=done.tris[:, [0, 2, 1]],  # X-Plane winds clockwise, the encoder counter-clockwise
        water=done.kind,
    )
    masked = None
    if masks is not None:
        from orthostudio.pipeline.textures import border_mask_filename

        def masked(texture) -> bool:
            return masks(border_mask_filename(texture)) is not None

    build = build_dsf_on_grid(tile, grid, params, ground.rasters, tmap, masked)
    times["encode_s"] = time.perf_counter() - t1
    build.stats.update(
        lines=len(lines),
        land_triangles=int((~done.kind).sum()),
        water_triangles=int(done.kind.sum()),
        points_made=len(done.xy) - n,
    )
    return build, times


MaskFiles = Callable[[str], "Path | None"]
"""Where the disk has a texture's water mask, by its file name (``100000_148176_ZL18.png``): in
folders laid out as Live's regions, or made from theirs (:func:`masks_in`); None for a texture it
has none of."""

MASK_LAND = 255  # a mask's land, the photo alone


def masks_in(regions: Sequence[Path], tile: TileRef, made: Path) -> MaskFiles:
    """A texture's mask in the first of ``regions`` that has it, folders laid out as Live's regions
    are, as Live's own mesh reads a region's (``names._water_mask``): its ``textures``, its sea's,
    then its rivers'. The masks are those of Live's own mesh, whose airports are not always the
    ones ``tile`` is cut along: a texture that has none there takes it from those of the other zoom
    over its place (:func:`_other_zoom`), written among the square's own files, in ``made``."""
    from orthostudio.pipeline.textures import write_border_mask

    from .names import RIVER_MASKS

    held: dict[str, Path] = {}
    for region in regions:
        for folder in (region / "textures", region / RIVER_MASKS):
            for path in folder.glob("*.png"):
                held.setdefault(path.name, path)

    @functools.cache
    def find(name: str) -> Path | None:
        if name in held:
            return held[name]
        texture = parse_texture_name(name)
        mask = _other_zoom(texture, held, tile)
        return None if mask is None else write_border_mask(made, texture, mask)

    return find


def _other_zoom(t: TextureId, held: Mapping[str, Path], tile: TileRef) -> np.ndarray | None:
    """The mask of ``t`` made from those ``held`` of the other zoom: an airport's texture is a part
    of the :data:`MESH_ZOOM` one over it; a :data:`MESH_ZOOM` one is its airports' textures, land
    elsewhere. None where they give no shore or do not read, and where they may leave some out:
    water that goes on beyond the airports' textures, a texture across the square's edge, whose
    others the neighbour has."""
    from PIL import Image

    from orthostudio.pipeline.textures import border_mask_filename
    from orthostudio.textures.imprint import MASK_SIDE, mask_cell, mask_crop_raw, needs_mask

    def read(til_x: int, til_y: int, zl: int) -> np.ndarray | None:
        path = held.get(border_mask_filename(TextureId(til_x, til_y, zl, t.provider)))
        if path is None:
            return None
        with Image.open(path) as image:
            return np.asarray(image.convert("L"))

    try:
        if t.zl == AIRPORT_ZOOM:
            til_x, til_y, x0, y0, side = mask_cell(t, MESH_ZOOM)
            whole = read(til_x, til_y, MESH_ZOOM)
            if whole is None:
                return None
            scale = MASK_SIDE // len(whole)
            mask = mask_crop_raw(whole, x0 // scale, y0 // scale, side // scale)
        else:
            north, west, south, east = texture_bbox(t)
            if not (tile.lat <= south and north <= tile.lat + 1):
                return None
            if not (tile.lon <= west and east <= tile.lon + 1):
                return None
            n = 1 << (AIRPORT_ZOOM - MESH_ZOOM)  # airports' textures along its side
            parts = {
                (row, col): part
                for row in range(n)
                for col in range(n)
                if (part := read(t.til_x * n + col * 16, t.til_y * n + row * 16, AIRPORT_ZOOM))
                is not None
            }
            if not parts:
                return None
            side = len(next(iter(parts.values())))
            mask = np.full((n * side, n * side), MASK_LAND, np.uint8)
            unknown = np.ones(mask.shape, bool)
            for (row, col), part in parts.items():
                place = np.s_[row * side : (row + 1) * side, col * side : (col + 1) * side]
                mask[place], unknown[place] = part, False
            for water, beyond in ((mask < MASK_LAND, unknown), (mask.T < MASK_LAND, unknown.T)):
                if (water[1:] & beyond[:-1]).any() or (water[:-1] & beyond[1:]).any():
                    return None
    except (OSError, ValueError, SyntaxError):  # a mask that does not read
        return None
    return mask if mask.min() < MASK_LAND and needs_mask(mask) else None


def write_masks(build: DsfBuild, region: Path, masks: MaskFiles) -> None:
    """Each texture of ``build`` whose water is faded (its ``_sea_overlay`` terrain) gets its mask
    in ``region``'s ``textures``, linked to the file it was found in (copied where a link cannot
    be made), where Live's own mesh has a region's (``names._water_mask``). A texture across the
    square's edge names the same mask from its neighbour."""
    from orthostudio.pipeline.textures import border_mask_filename

    from .names import SEA_OVERLAY_TER

    textures = region / "textures"
    textures.mkdir(parents=True, exist_ok=True)
    for terrain in build.terrains:
        if not terrain.ter_name.endswith(SEA_OVERLAY_TER):
            continue
        name = border_mask_filename(terrain.texture)
        source = masks(name)
        if source is not None:
            _link(source, textures / name)


def _link(source: Path, path: Path) -> None:
    """``path`` the same file as ``source``: a hard link, or a copy, put in place whole
    (``fsutil.atomic_link_or_copy``); nothing done where it is that file already, one there left
    where it cannot be replaced. OSError where none is there: the square fails, tried again."""
    from orthostudio.fsutil import atomic_link_or_copy

    with contextlib.suppress(OSError):
        if path.samefile(source):
            return
    try:
        atomic_link_or_copy(source, path)
    except OSError:
        if not path.exists():
            raise


# --------------------------------------------------------------------------- the files


@dataclass
class SquareMade:
    """What :func:`make_square` wrote, how long each step took, and why its overlay failed where
    one was asked for and did."""

    dsf: Path
    terrain_list: Path
    overlay: Path | None
    stats: dict[str, object]
    overlay_error: str | None = None


def write_square(
    tile: TileRef, build: DsfBuild, region: Path, masks: MaskFiles | None = None
) -> tuple[Path, Path]:
    """The square's files in ``region``, its DSF last, as Live places a square's DSF after the
    files it names: ``textures/water_transition.png``, which Live places from every region of
    its own mesh (``names.Names.make``), and its terrain list, the photos' terrain files its DSF
    names (``names.square_list``), each made from its name."""
    from orthostudio.pipeline.textures import ensure_water_transition

    ensure_water_transition(region)
    if masks is not None:  # each faded texture's mask beside it, as in Live's own regions
        write_masks(build, region, masks)
    names = sorted(t.ter_name for t in build.terrains)
    terrain_list = region / TERRAIN_LISTS / f"{tile.name}.txt"
    atomic_write_text(terrain_list, "".join(f"{name}\n" for name in names), encoding="ascii")
    dsf = region / tile.dsf_relpath
    atomic_write_bytes(dsf, build.data)
    return dsf, terrain_list


def write_overlay(tile: TileRef, data: bytes, overlays: Path, dsf: DsfFile | None = None) -> Path:
    """X-Plane's roads, forests and buildings of ``tile``, cut out of its DSF ``data``
    (decompressed; ``dsf``: its atoms, parsed already) with Build's exclusions, at
    ``<overlays>/Earth nav data/...``."""
    from orthostudio.overlays import OverlayExclusions, overlay_dsf

    path = overlays / tile.dsf_relpath
    atomic_write_bytes(path, overlay_dsf(data, OverlayExclusions(), dsf).data)
    return path


def make_square(
    tile: TileRef,
    source: Path,
    region: Path,
    overlays: Path | None = None,
    *,
    airports: Sequence[AirportCover] = (),
    masks: MaskFiles | None = None,
) -> SquareMade:
    """The square ``tile`` of X-Plane's mesh under Live's photos, from X-Plane's Global Scenery
    DSF ``source`` (a 7z archive or a plain DSF, only read): its DSF and terrain list in
    ``region``, then its overlay in ``overlays`` (none without), from the same bytes. With
    ``masks`` (soft banks, :func:`masks_in`), its water fades into the photo by the shores of each
    texture they have a mask of, the mask beside it (:func:`write_masks`). An overlay that fails
    leaves the ground written, its error kept (``SquareMade.overlay_error``)."""
    t0 = time.perf_counter()
    data = read_global_scenery_dsf(source, tile)
    t1 = time.perf_counter()
    atoms = parse_dsf(data)
    ground = read_ground(data, tile, atoms)
    t2 = time.perf_counter()
    build, times = square_dsf(tile, ground, airports=airports, masks=masks)
    t3 = time.perf_counter()
    dsf, terrain_list = write_square(tile, build, region, masks)
    t4 = time.perf_counter()
    overlay = overlay_error = None
    if overlays is not None:
        try:
            overlay = write_overlay(tile, data, overlays, atoms)
        except (ValueError, OSError) as e:
            overlay_error = f"{type(e).__name__}: {e}"
    t5 = time.perf_counter()
    stats: dict[str, object] = {
        **{k: v for k, v in build.stats.items() if not k.endswith("_s")},
        "textures": len(build.textures),
        "size": len(build.data),
        "read_s": t1 - t0,
        "decode_s": t2 - t1,
        **times,
        "write_s": t4 - t3,
        "overlay_s": t5 - t4,
        "total_s": t5 - t0,
    }
    return SquareMade(dsf, terrain_list, overlay, stats, overlay_error)
