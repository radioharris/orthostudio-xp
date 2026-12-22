# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Live's photos on X-Plane's own ground (orthostudio.live.xpmesh): a square of X-Plane's Global
Scenery cut along Live's textures, on a small square written here as X-Plane writes its own, and
on a real one where X-Plane is installed."""

from __future__ import annotations

import itertools
import struct
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from typer.testing import CliRunner

from orthostudio.dsf.commands import command_end
from orthostudio.dsf.container import DsfFormatError, parse_dsf, properties
from orthostudio.dsf.decode import decode_dsf
from orthostudio.dsf.encode import RASTER_HEIGHT, atom, dsf_file
from orthostudio.dsf.networks import read_pool32
from orthostudio.dsf.params import DsfParams
from orthostudio.dsf.strips import read_pool
from orthostudio.dsf.xp12 import Raster, raster_height, read_global_scenery_dsf
from orthostudio.dsf.zones import AirportCover, texture_map
from orthostudio.imagery.grid import TextureId, parse_texture_name, wgs84_to_tile
from orthostudio.live.names import mask_name
from orthostudio.live.xpmesh import (
    _link,
    cut_ground,
    live_params,
    make_square,
    masks_in,
    read_ground,
    square_dsf,
    texture_borders,
)
from orthostudio.model import TileRef
from orthostudio.overlays import OverlayExclusions, overlay_dsf
from orthostudio.pipeline.textures import border_mask_filename, write_border_mask

TILE = TileRef(47, 11)
CELLS = 8  # X-Plane 12's pools: 1/8 degree
STEPS = 65535
STEP = 1 / CELLS / STEPS
LAKE = 600.0  # the lake's height and its shore's, whole metres as X-Plane writes them

# --------------------------------------------------------------------------- a square of X-Plane's


def _pool(table: np.ndarray, name: str = "POOL", dtype: str = "<u2") -> bytes:
    n, planes = table.shape
    body = struct.pack("<IB", n, planes)
    for j in range(planes):
        body += b"\x00" + np.ascontiguousarray(table[:, j], dtype=dtype).tobytes()
    return atom(name, body)


def _raster(values: np.ndarray) -> bytes:
    h, w = values.shape
    demi = struct.pack("<BBHIIff", 1, 2, 5, w, h, 1.0, 0.0)  # int16, on the posts
    return atom("DEMI", demi) + atom("DEMD", values.astype("<i2").tobytes())


@dataclass
class Source:
    """A square written as X-Plane writes its Global Scenery, and what it holds."""

    data: bytes
    gx: np.ndarray
    gy: np.ndarray
    z: np.ndarray  # NaN: from the raster
    tris: np.ndarray  # clockwise, as X-Plane winds them
    water: np.ndarray
    elevation: np.ndarray
    blends: int


POLYGON_DEFS = (
    "lib/g12/beaches.bch",
    "lib/g8/fake_tmp_wet.for",
    "lib/g10/autogen/fake_building.fac",
    "lib/g10/terrain10/apt_border_tmp_wet.lin",
)
BEACH, FOREST, FACADE, AIRPORT_BORDER = range(4)


def xplane_square(
    seed: int = 3,
    k: int = 9,
    defs: Sequence[str] = POLYGON_DEFS,
    props: str = "",
    hole: tuple[slice, slice] | None = None,
) -> Source:
    """A ``k`` x ``k`` jittered grid over the square, two triangles a cell, a lake in four cells,
    the land's blends over a third of its triangles; among the commands, as X-Plane's: a beach,
    forests, a facade and an airport's border (:data:`POLYGON_DEFS`, or ``defs`` named so in
    their place), objects, roads in a 32-bit pool, some selected before the patches and laid after
    them, a comment; an elevation raster (row 0 south), with a hole over its posts ``hole`` where
    given, and a sea-level one; ``props``: more properties, each name and value ended by a zero
    byte."""
    rng = np.random.default_rng(seed)
    u = np.linspace(0, CELLS * STEPS, k)
    jitter = np.zeros((k, k, 2))
    jitter[1:-1, 1:-1] = rng.uniform(-0.3, 0.3, (k - 2, k - 2, 2)) * (u[1] - u[0])
    gx = np.round(u[:, None] + jitter[..., 0]).astype(np.int64).ravel()  # point i * k + j
    gy = np.round(u[None, :] + jitter[..., 1]).astype(np.int64).ravel()
    tris, water = [], []
    for i in range(k - 1):
        for j in range(k - 1):
            a, b, c, d = i * k + j, (i + 1) * k + j, (i + 1) * k + j + 1, i * k + j + 1
            lake = 3 <= i <= 4 and 4 <= j <= 5
            tris += [(a, c, b), (a, d, c)]  # clockwise: x east, y north
            water += [lake, lake]
    tris_a, water_a = np.array(tris, dtype=np.int64), np.array(water)
    z = np.full(k * k, np.nan)
    z[np.unique(tris_a[water_a])] = LAKE
    z[2 * k + 2] = 812.0  # a point of land with a height of its own
    rows = np.arange(121)[:, None]
    ground = (700 + 2 * rows + np.arange(121)[None, :] + (rows * 7 % 11)).astype(np.int16)
    elevation = ground.copy()
    if hole is not None:
        elevation[hole] = np.iinfo(np.int16).min  # a hole, as an integer raster says one

    land_planes = np.empty((k * k, 5), dtype=np.uint16)
    land_planes[:, 2] = np.where(np.isnan(z), 0, np.nan_to_num(z) + 32768)
    land_planes[:, 3:5] = rng.integers(30000, 35000, (k * k, 2))
    water_planes = np.zeros((k * k, 7), dtype=np.uint16)
    water_planes[:, 2:5] = land_planes[:, 2:5]
    water_planes[:, 5:7] = rng.integers(0, 65535, (k * k, 2))
    cx, cy = np.minimum(gx // STEPS, CELLS - 1), np.minimum(gy // STEPS, CELLS - 1)
    cell = cx * CELLS + cy
    land_planes[:, 0], land_planes[:, 1] = gx - cx * STEPS, gy - cy * STEPS
    water_planes[:, :2] = land_planes[:, :2]
    place = np.zeros(k * k, dtype=np.int64)  # each point's place in its cell's pools
    pools, scals = [], []
    for family, planes in ((0, land_planes), (1, water_planes)):
        for c in range(CELLS * CELLS):
            members = np.flatnonzero(cell == c)
            place[members] = np.arange(len(members))
            pools.append(_pool(planes[members]))
            sc = [0.125, TILE.lon + (c // CELLS) * 0.125, 0.125, TILE.lat + (c % CELLS) * 0.125]
            sc += [65535.0, -32768.0, 2.0, -1.0, 2.0, -1.0] + [1.0, 0.0, 1.0, 0.0] * family
            scals.append(atom("SCAL", struct.pack(f"<{len(sc)}f", *sc)))
    shape = [[0, 0], [100, 100], [200, 50], [50, 300], [400, 400], [500, 420]]
    pools.append(_pool(np.array(shape, dtype=np.uint16)))
    scals.append(atom("SCAL", struct.pack("<4f", 0.125, TILE.lon, 0.125, TILE.lat)))
    shapes = len(pools) - 1
    pools.append(_pool(np.array([[1000, 2000, 0], [3000, 4000, 16384], [5000, 6000, 32768]])))
    sc = (0.125, TILE.lon + 0.5, 0.125, TILE.lat + 0.5, 360.0, 0.0)  # an object's heading third
    scals.append(atom("SCAL", struct.pack("<6f", *sc)))
    things = len(pools) - 1
    road = np.array([[10, 20, 0, 1], [30, 40, 0, 0], [50, 60, 0, 2], [70, 80, 0, 3]], np.uint32)
    road[:, :2] *= 1000
    road[:, 2] = 2**31
    sc32 = (1.0, TILE.lon, 1.0, TILE.lat, 65535.0, -32768.0, 0.0, 0.0)
    pools32 = _pool(np.zeros((0, 0), np.uint32), "PO32", "<u4") + atom("SC32", b"")  # unused
    pools32 += _pool(road, "PO32", "<u4") + atom("SC32", struct.pack("<8f", *sc32))

    def triangles(sel: np.ndarray, family: int) -> bytes:
        """Each triangle in its pool where its three corners share one (23), else across pools
        (24), as X-Plane writes them."""
        out = b""
        for t in tris_a[sel]:
            pools_of = cell[t] + family * CELLS * CELLS
            if len(set(pools_of.tolist())) == 1:
                out += struct.pack("<BH", 1, int(pools_of[0]))
                out += struct.pack("<BB3H", 23, 3, *place[t].tolist())
            else:
                pairs = np.stack([pools_of, place[t]], axis=1).ravel().tolist()
                out += struct.pack("<BB6H", 24, 3, *pairs)
        return out

    land = ~water_a
    blends = land & (np.arange(len(tris_a)) % 3 == 0)
    cmds = struct.pack("<BB", 3, BEACH) + struct.pack("<BH", 1, shapes)
    cmds += struct.pack("<BHHH", 13, 0, 0, 3)  # a beach: a polygon range
    cmds += struct.pack("<BB", 3, FOREST) + struct.pack("<BHB2H", 15, 255, 1, 0, 3)  # by range
    cmds += struct.pack("<BHB3H", 12, 128, 3, 0, 1, 2)  # a forest: a polygon
    cmds += struct.pack("<BB", 32, 4) + b"note"  # a comment
    cmds += struct.pack("<BH", 4, FACADE) + struct.pack("<BHBB4H", 14, 12, 1, 4, 1, 2, 5, 4)
    cmds += struct.pack("<BB", 3, AIRPORT_BORDER) + struct.pack("<BHHH", 13, 0, 3, 6)
    cmds += struct.pack("<BH", 1, things) + struct.pack("<BB", 3, 0)  # objects
    cmds += struct.pack("<BH", 7, 1) + struct.pack("<BHH", 8, 0, 3)
    cmds += struct.pack("<BI", 2, 0) + struct.pack("<BB", 6, 30)  # a road's, before the patches
    for terrain in (1, 2):  # two land classes, as X-Plane's
        cmds += struct.pack("<BH", 4, terrain) + struct.pack("<BBff", 18, 1, 0.0, -1.0)
        cmds += triangles(land & (np.arange(len(tris_a)) % 2 == terrain - 1), 0)
    cmds += struct.pack("<BH", 4, 1) + struct.pack("<BBff", 18, 2, 0.0, 25000.0)
    cmds += triangles(blends, 1)  # a land class blended into the next: an overlay
    cmds += struct.pack("<BH", 4, 0) + struct.pack("<BBff", 18, 1, 0.0, -1.0)
    cmds += triangles(water_a, 1)
    cmds += struct.pack("<BH", 1, 1) + struct.pack("<BB", 3, 0)  # roads, after the patches
    cmds += struct.pack("<BHH", 10, 0, 3) + struct.pack("<BB2H", 9, 2, 2, 3)
    cmds += struct.pack("<BB", 6, 220) + struct.pack("<BB2I", 11, 2, 0, 3)  # a power line

    prop = f"sim/west\0{TILE.lon}\0sim/east\0{TILE.lon + 1}\0sim/south\0{TILE.lat}\0"
    prop += f"sim/north\0{TILE.lat + 1}\0sim/creation_agent\0test\0{props}"
    tert = "terrain_Water\0lib/g10/terrain10/fake_a.ter\0lib/g10/terrain10/fake_b.ter\0"
    defn = (
        atom("TERT", tert.encode())
        + atom("OBJT", b"lib/fake/thing.obj\0")
        + atom("POLY", "".join(f"{name}\0" for name in defs).encode())
        + atom("NETW", b"lib/g10/roads_EU.net\0")
        + atom("DEMN", b"elevation\0sea_level\0")
    )
    data = dsf_file(
        [
            atom("HEAD", atom("PROP", prop.encode())),
            atom("DEFN", defn),
            atom("GEOD", b"".join(pools) + b"".join(scals) + pools32),
            atom("CMDS", cmds),
            atom("DEMS", _raster(elevation) + _raster(ground - 5)),
        ]
    )
    return Source(data, gx, gy, z, tris_a, water_a, elevation, int(blends.sum()))


@pytest.fixture(scope="module")
def source() -> Source:
    return xplane_square()


AIRPORT = AirportCover(0.40, 0.42, 0.43, 0.45, True)  # a runway's box, square-relative


def _cut(ground, airports: list[AirportCover]):
    """The ground's cut as :func:`square_dsf` makes it, along the borders of Live's textures."""
    tmap = texture_map(TILE, live_params(), airports=airports)
    return cut_ground(TILE, ground, texture_borders(TILE, tmap))


@pytest.fixture(scope="module")
def made(source: Source):
    ground = read_ground(source.data, TILE)
    build, _times = square_dsf(TILE, ground, airports=[AIRPORT])
    return ground, build, _cut(ground, [AIRPORT])


def _area(xy: np.ndarray, tris: np.ndarray) -> np.ndarray:
    p = xy[tris]
    return 0.5 * (
        (p[:, 1, 0] - p[:, 0, 0]) * (p[:, 2, 1] - p[:, 0, 1])
        - (p[:, 2, 0] - p[:, 0, 0]) * (p[:, 1, 1] - p[:, 0, 1])
    )


def _within(xy: np.ndarray, tris: np.ndarray, points: np.ndarray) -> tuple[np.ndarray, ...]:
    """For each of ``points``, the first triangle of ``tris`` (on ``xy``) it lies in, and its three
    barycentric weights there."""
    a, b, c = xy[tris[:, 0]], xy[tris[:, 1]], xy[tris[:, 2]]
    p = points[:, None, :]
    den = (b[:, 1] - c[:, 1]) * (a[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (a[:, 1] - c[:, 1])
    l1 = (b[:, 1] - c[:, 1]) * (p[..., 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (p[..., 1] - c[:, 1])
    l2 = (c[:, 1] - a[:, 1]) * (p[..., 0] - c[:, 0]) + (a[:, 0] - c[:, 0]) * (p[..., 1] - c[:, 1])
    l1, l2 = l1 / den, l2 / den
    l3 = 1 - l1 - l2
    inside = (l1 > -1e-9) & (l2 > -1e-9) & (l3 > -1e-9)
    assert inside.any(axis=1).all()  # every point lies in one of them
    row = inside.argmax(axis=1)
    at = np.arange(len(points))
    return row, l1[at, row], l2[at, row], l3[at, row]


def _source_xy(source: Source) -> np.ndarray:
    return np.stack([TILE.lon + source.gx * STEP, TILE.lat + source.gy * STEP], axis=1)


def _written(data: bytes):
    """Every triangle corner of a written DSF: terrain, lon, lat, height and planes 5 and 6."""
    dec = decode_dsf(data)
    corners = np.concatenate([p.corners for p in dec.patches])
    terrain = np.concatenate([np.full(len(p.corners), p.terrain) for p in dec.patches])
    pool, index = corners[..., 0], corners[..., 1]
    planes = np.zeros((*pool.shape, 7))
    for p in np.unique(pool):
        m = pool == p
        sc = dec.scales[p].astype(np.float64)
        raw = dec.pools[p][index[m]].astype(np.float64)
        planes[m, : raw.shape[1]] = sc[:, 1] + raw * sc[:, 0] / STEPS
    return dec, terrain, planes


# --------------------------------------------------------------------------- reading X-Plane's


def test_the_decoder_reads_xplane_patches_past_its_polygons_objects_and_roads(
    source: Source,
) -> None:
    dec = decode_dsf(source.data)
    flags = {}
    for p in dec.patches:
        flags[p.flag] = flags.get(p.flag, 0) + len(p.corners)
    assert flags == {1: len(source.tris), 2: source.blends}


def test_x_planes_ground_is_read_once_a_point_on_its_grid(source: Source) -> None:
    ground = read_ground(source.data, TILE)
    assert ground.level == 3
    # the same points, at the same places, heights from the raster where X-Plane says so
    mine = dict(
        zip(
            zip(source.gx.tolist(), source.gy.tolist(), strict=True),
            range(len(source.gx)),
            strict=True,
        )
    )
    order = np.array(
        [mine[(x, y)] for x, y in zip(ground.gx.tolist(), ground.gy.tolist(), strict=True)]
    )
    assert sorted(order.tolist()) == list(range(len(source.gx)))
    np.testing.assert_array_equal(ground.z, source.z[order])
    assert np.isnan(ground.z).sum() == np.isnan(source.z).sum()
    triangles = {tuple(t) for t in order[ground.tris].tolist()}
    assert triangles == {tuple(t) for t in source.tris.tolist()}
    assert ground.water.sum() == source.water.sum()


def _int16(values: list[list[int]], post: bool = True) -> Raster:
    """A raster of 16-bit integers as X-Plane writes its elevation, row 0 along the south edge,
    on the posts or by cell."""
    v = np.array(values, dtype="<i2")
    return Raster(2, 5 if post else 1, v.shape[1], v.shape[0], data=v.tobytes())


def test_the_raster_is_read_between_its_posts_from_the_south() -> None:
    on_posts = _int16([[0, 10], [100, 110]])
    lat = TILE.lat + np.array([0.0, 1.0, 0.5, 0.25])
    lon = TILE.lon + np.array([0.0, 1.0, 0.5, 0.0])
    np.testing.assert_allclose(raster_height(on_posts, TILE, lat, lon), [0, 110, 55, 25])
    by_cells = _int16([[0, 10], [100, 110]], post=False)  # centres at 1/4, 3/4
    got = raster_height(
        by_cells, TILE, TILE.lat + np.array([0.25, 0.5]), TILE.lon + np.array([0.25, 0.5])
    )
    np.testing.assert_allclose(got, [0.0, 55.0])


def test_a_hole_in_the_raster_is_never_read_as_a_height(made) -> None:
    """A hole of X-Plane's elevation raster (an integer raster's most negative value) is no
    height: a place beside it reads none, and a point the cut makes there is written « from the
    raster », never read towards -32 km; away from the hole the square is the same."""
    rows = [[0, 10, 20, 30], [100, -32768, 120, 130], [200, 210, 220, 230], [300, 310, 320, 330]]
    lat, lon = TILE.lat + np.array([0.0, 0.5, 1.0]), TILE.lon + np.array([1.0, 0.5, 0.0])
    got = raster_height(_int16(rows), TILE, lat, lon)  # the hole one of the four round the centre
    assert got[0] == 30 and np.isnan(got[1]) and got[2] == 300
    _ground, plain_build, plain = made
    ground = read_ground(xplane_square(hole=(slice(40, 80), slice(40, 80))).data, TILE)
    mesh = _cut(ground, [AIRPORT])
    heights = mesh.values[:, 0]
    new = heights[len(ground.gx) :]
    assert np.isnan(new).any() and np.nanmin(heights) >= LAKE  # the lake's and land's alone
    np.testing.assert_array_equal(mesh.xy, plain.xy)
    there = ~np.isnan(heights)
    np.testing.assert_array_equal(heights[there], plain.values[there, 0])
    build, _times = square_dsf(TILE, ground, airports=[AIRPORT])
    z = _written(build.data)[2][..., 2]
    assert ((z == RASTER_HEIGHT) | (z >= LAKE)).all()
    from_raster = (_written(plain_build.data)[2][..., 2] == RASTER_HEIGHT).sum()
    assert (z == RASTER_HEIGHT).sum() > from_raster  # the cut's points beside the hole


# --------------------------------------------------------------------------- the cut


def test_the_cut_keeps_the_land_and_the_water(source: Source, made) -> None:
    ground, _build, mesh = made
    before = np.abs(_area(_source_xy(source), source.tris))
    after = np.abs(_area(mesh.xy, mesh.tris))
    assert mesh.cuttable.sum() > (~source.water).sum()  # the land was cut
    assert after[mesh.cuttable].sum() == pytest.approx(before[~source.water].sum(), abs=1e-12)
    assert after[~mesh.cuttable].sum() == pytest.approx(before[source.water].sum(), abs=1e-12)
    # each piece within one of X-Plane's triangles, its pieces as large as it in all
    row, *_ = _within(mesh.xy, ground.tris, mesh.xy[mesh.tris].mean(axis=1))
    per_triangle = np.bincount(row, weights=after, minlength=len(ground.tris))
    np.testing.assert_allclose(per_triangle, np.abs(_area(mesh.xy, ground.tris)), atol=1e-13)


def test_every_piece_lies_on_one_texture(made) -> None:
    _ground, _build, mesh = made
    tmap = texture_map(TILE, live_params(), airports=[AIRPORT])
    land = mesh.tris[mesh.cuttable]
    centre = mesh.xy[land].mean(axis=1)
    zooms = set()
    for (lon, lat), corners in zip(centre.tolist(), mesh.xy[land], strict=True):
        x, y = wgs84_to_tile(lat, lon, tmap.mesh_zl)
        tx, ty, zl, _p = tmap.lookup(np.array([int(x) // 16 * 16]), np.array([int(y) // 16 * 16]))
        zooms.add(int(zl[0]))
        for clon, clat in corners.tolist():
            px, py = wgs84_to_tile(clat, clon, int(zl[0]))
            assert int(tx[0]) - 1e-4 <= px <= int(tx[0]) + 16 + 1e-4
            assert int(ty[0]) - 1e-4 <= py <= int(ty[0]) + 16 + 1e-4
    assert zooms == {16, 18}  # the airport's textures sharper


def test_the_cut_leaves_no_t_junction(made) -> None:
    _ground, _build, mesh = made
    n = len(mesh.xy)
    edges = np.sort(
        np.concatenate([mesh.tris[:, [0, 1]], mesh.tris[:, [1, 2]], mesh.tris[:, [2, 0]]]), 1
    )
    keys, count = np.unique(edges[:, 0] * n + edges[:, 1], return_counts=True)
    assert count.max() == 2
    a, b = mesh.xy[keys[count == 1] // n], mesh.xy[keys[count == 1] % n]
    on_edge = [
        (np.isclose(a[:, axis], edge) & np.isclose(b[:, axis], edge))
        for axis, edge in ((0, TILE.lon), (0, TILE.lon + 1), (1, TILE.lat), (1, TILE.lat + 1))
    ]
    assert np.logical_or.reduce(on_edge).all()  # an edge alone lies on the square's border


def test_a_new_point_lies_on_x_planes_surface(source: Source, made) -> None:
    ground, _build, mesh = made
    n = len(ground.gx)
    assert len(mesh.xy) > n
    heights = ground.raster_heights(TILE)
    point = np.arange(n, len(mesh.xy))
    row, l1, l2, l3 = _within(mesh.xy, ground.tris, mesh.xy[point])
    first = ground.tris[row]
    plane = l1 * heights[first[:, 0]] + l2 * heights[first[:, 1]] + l3 * heights[first[:, 2]]
    np.testing.assert_allclose(mesh.values[point, 0], plane, atol=1e-6)


# --------------------------------------------------------------------------- the DSF written


def test_the_dsf_keeps_x_planes_points_heights_and_rasters(source: Source, made) -> None:
    ground, build, mesh = made
    dec, terrain, planes = _written(build.data)
    assert dec.md5_ok
    assert dec.terrains[0] == "terrain_Water"
    names = [
        parse_texture_name(t.removeprefix("terrain/")[: -len(".ter")]) for t in dec.terrains[1:]
    ]
    assert {t.zl for t in names} == {16, 18} and {t.provider for t in names} == {"BI"}
    src, out = parse_dsf(source.data), parse_dsf(build.data)
    for path in ("DEFN/DEMN", "DEMS"):
        assert src.find(path).payload(source.data) == out.find(path).payload(build.data)

    gx = np.round((planes[..., 0] - TILE.lon) / STEP).astype(np.int64)
    gy = np.round((planes[..., 1] - TILE.lat) / STEP).astype(np.int64)
    assert np.abs(planes[..., 0] - (TILE.lon + gx * STEP)).max() < 1e-9  # on X-Plane's grid
    height = planes[..., 2]
    mine = {
        (x, y): i
        for i, (x, y) in enumerate(zip(source.gx.tolist(), source.gy.tolist(), strict=True))
    }
    at = np.array(
        [
            mine.get((x, y), -1)
            for x, y in zip(gx.ravel().tolist(), gy.ravel().tolist(), strict=True)
        ]
    )
    at = at.reshape(gx.shape)
    original = at >= 0
    from_raster = height == RASTER_HEIGHT
    # a height « from the raster » only at X-Plane's own such points, and every one of them so
    assert (original & np.isnan(source.z[np.maximum(at, 0)]) == from_raster).all()
    np.testing.assert_array_equal(
        height[original & ~from_raster], source.z[at[original & ~from_raster]]
    )
    # a point the cut made: its height along its edge, to the pool's step
    n = len(ground.gx)
    made_at = {
        (round((x - TILE.lon) / STEP), round((y - TILE.lat) / STEP)): z
        for (x, y), z in zip(mesh.xy[n:].tolist(), mesh.values[n:, 0].tolist(), strict=True)
    }
    new = ~original
    expected = [made_at[(x, y)] for x, y in zip(gx[new].tolist(), gy[new].tolist(), strict=True)]
    np.testing.assert_allclose(height[new], expected, atol=1 / 85)
    # the water keeps X-Plane's planes, the land takes its texture's coordinates
    water = terrain == 0
    np.testing.assert_allclose(height[water], LAKE, atol=1e-3)
    land_st = planes[~water][..., 5:7]
    assert land_st.min() >= 0 and land_st.max() <= 1


def test_a_crowded_cell_s_points_are_shared_between_pools(
    made, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same triangles are written, with the same places and heights."""
    ground, whole, _mesh = made
    monkeypatch.setattr(DsfParams, "quad_capacity", 5)
    shared, _times = square_dsf(TILE, ground, airports=[AIRPORT])
    assert shared.stats["pools"] > whole.stats["pools"]

    def triangles(data: bytes) -> tuple[np.ndarray, np.ndarray]:
        _dec, terrain, planes = _written(data)
        places = np.column_stack([terrain, planes[..., :2].reshape(len(planes), -1)])
        order = np.lexsort(np.round(places, 9).T)
        return places[order], planes[order, :, 2:]

    (places, rest), (whole_places, whole_rest) = triangles(shared.data), triangles(whole.data)
    np.testing.assert_allclose(places, whole_places, rtol=0, atol=1e-9)
    np.testing.assert_allclose(rest, whole_rest, rtol=0, atol=1 / 85)


def test_make_square_writes_a_region_live_reads_as_its_own_mesh(
    source: Source, tmp_path: Path
) -> None:
    from orthostudio.live.names import made_ter, named_by, one_region, own_mesh

    dsf = tmp_path / "x" / "+47+011.dsf"
    dsf.parent.mkdir()
    dsf.write_bytes(source.data)
    region = tmp_path / "region"
    made = make_square(TILE, dsf, region, airports=[AIRPORT])
    assert made.dsf == region / "Earth nav data" / "+40+010" / "+47+011.dsf"
    assert made.terrain_list == region / "terrain-lists" / "+47+011.txt"
    assert made.overlay is None
    assert (region / "textures" / "water_transition.png").is_file()  # Live places it
    assert own_mesh(region)
    one = one_region(region, None)
    assert one.zooms == [16, 18]
    assert {kinds for names in one.squares.values() for kinds in names.values()} == {1}  # land
    names = named_by(region, (47, 11))
    dec = decode_dsf(made.dsf.read_bytes())
    assert {t.removeprefix("terrain/").replace(".ter", ".dds") for t in dec.terrains[1:]} == names
    text = made_ter(next(iter(names)).replace(".dds", ".ter")).decode()
    assert "BASE_TEX_NOWRAP ../textures/" in text


def test_an_airport_outside_the_square_raises_none_of_its_textures() -> None:
    """An airport of X-Plane's list wholly beside the square raises none of the square to the
    airports' zoom: its box never slices the zone image from the other side."""
    outside = AirportCover(-0.12, 0.5, -0.07, 0.52, True)
    tmap = texture_map(TILE, live_params(), airports=[outside])
    assert set(np.unique(tmap.zl).tolist()) == {16}


# --------------------------------------------------------------------------- the overlay


def _placed(data: bytes) -> list[tuple]:
    """Every object, polygon and road chain of a DSF as its reader takes it: its kind, its
    definition's name, its parameter or road subtype, and its points' planes, decoded."""
    dsf = parse_dsf(data)
    geod = dsf.find("GEOD").children or []

    def tables(pool: str, scale: str, read, full: float) -> list[np.ndarray]:
        scales = [
            np.frombuffer(a.payload(data), "<f4").reshape(-1, 2) for a in geod if a.name == scale
        ]
        raw = [read(a.payload(data)) for a in geod if a.name == pool]
        return [
            np.round(sc[:, 1] + t.astype(np.float64) * sc[:, 0] / full, 9)
            for t, sc in zip(raw, scales, strict=True)
        ]

    pools = tables("POOL", "SCAL", lambda p: read_pool(p)[0], 65535)
    pools32 = tables("PO32", "SC32", read_pool32, 4294967295)
    names = {k: _names(dsf.find(f"DEFN/{k}").payload(data)) for k in ("OBJT", "POLY", "NETW")}
    cmds = dsf.find("CMDS").payload(data)

    def u16(at: int, n: int) -> list[int]:
        return list(struct.unpack_from(f"<{n}H", cmds, at))

    def points(table: np.ndarray, index: list[int]) -> tuple:
        return tuple(map(tuple, table[index].tolist()))

    out: list[tuple] = []
    pos = pool = definition = subtype = junction = 0
    while pos < len(cmds):
        cmd, end = cmds[pos], command_end(cmds, pos)
        if cmd == 1:
            (pool,) = u16(pos + 1, 1)
        elif cmd == 2:
            (junction,) = struct.unpack_from("<I", cmds, pos + 1)
        elif cmd in (3, 4, 5):
            definition = int.from_bytes(cmds[pos + 1 : end], "little")
        elif cmd == 6:
            subtype = cmds[pos + 1]
        elif cmd in (7, 8):
            index = u16(pos + 1, 1) if cmd == 7 else list(range(*u16(pos + 1, 2)))
            out += [
                ("object", names["OBJT"][definition], 0, points(pools[pool], [i])) for i in index
            ]
        elif cmd in (9, 10, 11):
            if cmd == 9:
                index = u16(pos + 2, cmds[pos + 1])
            elif cmd == 10:
                index = list(range(*u16(pos + 1, 2)))
            else:
                index = list(struct.unpack_from(f"<{cmds[pos + 1]}I", cmds, pos + 2))
            index = [i + junction for i in index]
            out.append(("chain", names["NETW"][definition], subtype, points(pools32[pool], index)))
        elif cmd in (12, 13, 14, 15):
            if cmd == 12:
                windings = [u16(pos + 4, cmds[pos + 3])]
            elif cmd == 13:
                windings = [list(range(*u16(pos + 3, 2)))]
            elif cmd == 14:
                windings, at = [], pos + 4
                for _ in range(cmds[pos + 3]):
                    windings.append(u16(at + 1, cmds[at]))
                    at += 1 + 2 * cmds[at]
            else:
                ends = u16(pos + 4, cmds[pos + 3] + 1)
                windings = [list(range(a, b)) for a, b in itertools.pairwise(ends)]
            shape = tuple(points(pools[pool], w) for w in windings)
            out.append(("polygon", names["POLY"][definition], u16(pos + 1, 1)[0], shape))
        pos = end
    return out


def _names(payload: bytes) -> list[str]:
    return [n.decode() for n in payload.split(b"\0")[:-1]]


def test_the_overlay_keeps_x_planes_roads_forests_buildings_and_objects_not_its_beaches(
    source: Source,
) -> None:
    """Every object, polygon and road of X-Plane's square, its definition and points as they
    were, but its beaches and its airports' borders (Build's exclusions); no ground, no raster."""
    made = overlay_dsf(source.data)
    src, out = parse_dsf(source.data), parse_dsf(made.data)
    assert out.md5_ok
    before, after = _placed(source.data), _placed(made.data)
    gone = {POLYGON_DEFS[BEACH], POLYGON_DEFS[AIRPORT_BORDER]}
    assert {p[1] for p in before} >= gone
    assert after == [p for p in before if p[1] not in gone]
    kinds = {(p[0], p[1]) for p in after}
    assert kinds == {
        ("object", "lib/fake/thing.obj"),
        ("polygon", POLYGON_DEFS[FOREST]),
        ("polygon", POLYGON_DEFS[FACADE]),
        ("chain", "lib/g10/roads_EU.net"),
    }
    assert [p[2] for p in after if p[0] == "chain"] == [30, 30, 220]  # selected before the patches
    dec = decode_dsf(made.data)
    assert dec.terrains == [] and dec.patches == [] and out.find("DEMS") is None
    assert out.find("DEFN/DEMN").payload_size == 0
    for kind in ("OBJT", "POLY", "NETW"):
        assert out.find(f"DEFN/{kind}").payload(made.data) == src.find(f"DEFN/{kind}").payload(
            source.data
        )
    assert properties(made.data, out) == [("sim/overlay", "1"), *properties(source.data, src)]
    assert made.stats["pools"] == 3  # the polygons', the objects', the roads': none of the ground


def test_the_overlay_leaves_out_what_build_s_exclusions_name(source: Source) -> None:
    made = overlay_dsf(source.data, OverlayExclusions(ovl_exclude_net=[220], keep_objects=False))
    after = _placed(made.data)
    assert [p[2] for p in after if p[0] == "chain"] == [30, 30]
    assert not [p for p in after if p[0] == "object"]
    assert parse_dsf(made.data).find("DEFN/OBJT").payload_size == 0
    roadless = overlay_dsf(source.data, OverlayExclusions(ovl_exclude_net=["*"]))
    assert {p[0] for p in _placed(roadless.data)} == {"object", "polygon"}


def test_a_dsf_whose_commands_are_not_the_format_s_is_said(source: Source) -> None:
    dsf = parse_dsf(source.data)
    cmds = dsf.find("CMDS")
    payload = cmds.payload(source.data)
    for broken in (payload[:-3], payload + bytes([99])):  # cut short, a command that is none
        atoms = [
            atom("CMDS", broken) if a.name == "CMDS" else source.data[a.offset : a.offset + a.size]
            for a in dsf.atoms
        ]
        with pytest.raises(DsfFormatError):
            overlay_dsf(dsf_file(atoms))


def test_make_square_writes_its_overlay_from_the_same_file(source: Source, tmp_path: Path) -> None:
    dsf = tmp_path / "+47+011.dsf"
    dsf.write_bytes(source.data)
    made = make_square(TILE, dsf, tmp_path / "region", tmp_path / "overlays")
    assert made.overlay == tmp_path / "overlays" / "Earth nav data" / "+40+010" / "+47+011.dsf"
    assert made.overlay.read_bytes() == overlay_dsf(source.data).data
    assert made.overlay_error is None and made.dsf.is_file()


def test_an_overlay_that_fails_leaves_the_ground_said(
    source: Source, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import orthostudio.overlays as overlays

    def broken(data: bytes, exclusions: object = None, dsf: object = None) -> None:
        raise DsfFormatError("cut short")

    monkeypatch.setattr(overlays, "overlay_dsf", broken)
    dsf = tmp_path / "+47+011.dsf"
    dsf.write_bytes(source.data)
    made = make_square(TILE, dsf, tmp_path / "region", tmp_path / "overlays")
    assert made.dsf.is_file() and made.overlay is None
    assert made.overlay_error == "DsfFormatError: cut short"


# --------------------------------------------------------------------------- by hand, and for real


def test_the_command_writes_a_square_into_the_folder_given(
    source: Source, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orthostudio.live.__main__ import app

    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "live.toml").write_text("enabled = true\n")
    dsf = tmp_path / "+47+011.dsf"
    dsf.write_bytes(source.data)
    out = tmp_path / "out"
    result = CliRunner().invoke(
        app, ["xplane-mesh", "+47+011", "--out", str(out), "--source", str(dsf), "--no-overlays"]
    )
    assert result.exit_code == 0, result.output
    assert (out / "region" / "Earth nav data" / "+40+010" / "+47+011.dsf").is_file()
    assert (out / "region" / "terrain-lists" / "+47+011.txt").is_file()
    bad = CliRunner().invoke(app, ["xplane-mesh", "47011", "--out", str(out), "--source", str(dsf)])
    assert bad.exit_code == 1 and "not a square" in bad.output


XPLANE_SQUARE = (
    Path.home()
    / "X-Plane 12"
    / "Global Scenery"
    / "X-Plane 12 Global Scenery"
    / "Earth nav data"
    / "+40+010"
    / "+47+011.dsf"
)


@pytest.mark.skipif(not XPLANE_SQUARE.is_file(), reason="X-Plane 12's +47+011 is not here")
def test_a_real_square_of_x_plane() -> None:
    """Innsbruck's square of X-Plane 12's Global Scenery, read where it is, written in the test's
    folder: its land and water kept, its raster heights where X-Plane has them."""
    data = read_global_scenery_dsf(XPLANE_SQUARE, TILE)
    ground = read_ground(data, TILE)
    lowi = AirportCover(0.3276, 0.2565, 0.3603, 0.2640, True)
    build, _times = square_dsf(TILE, ground, airports=[lowi])
    mesh = _cut(ground, [lowi])
    xy = np.stack([TILE.lon + ground.gx * ground.step, TILE.lat + ground.gy * ground.step], 1)
    before = np.abs(_area(xy, ground.tris))
    after = np.abs(_area(mesh.xy, mesh.tris))
    assert after[mesh.cuttable].sum() == pytest.approx(before[~ground.water].sum(), abs=1e-9)
    assert after.sum() == pytest.approx(1.0, abs=1e-6)
    dec, _terrain, planes = _written(build.data)
    assert dec.md5_ok
    used = np.unique(mesh.tris[mesh.tris < len(ground.gx)])
    assert (planes[..., 2] == RASTER_HEIGHT).any()
    raster_points = np.isnan(ground.z[used]).sum()
    gx = np.round((planes[..., 0] - TILE.lon) / ground.step).astype(np.int64)
    gy = np.round((planes[..., 1] - TILE.lat) / ground.step).astype(np.int64)
    key = gx * (STEPS * CELLS + 1) + gy
    assert len(np.unique(key[planes[..., 2] == RASTER_HEIGHT])) == raster_points
    assert len(dec.terrains) - 1 == len(build.terrains)


@pytest.mark.skipif(not XPLANE_SQUARE.is_file(), reason="X-Plane 12's +47+011 is not here")
def test_a_real_square_s_overlay() -> None:
    """Innsbruck's square of X-Plane 12: every road, forest, facade and autogen block of it in its
    overlay, in its order, its points as X-Plane's; no beach, no airport border, no ground."""
    data = read_global_scenery_dsf(XPLANE_SQUARE, TILE)
    made = overlay_dsf(data)
    assert parse_dsf(made.data).md5_ok and decode_dsf(made.data).patches == []
    before, after = _placed(data), _placed(made.data)
    gone = {name for _k, name, *_ in before if "beaches" in name or "apt_border" in name}
    assert gone and after == [p for p in before if p[1] not in gone]
    assert made.stats["chains"] == sum(p[0] == "chain" for p in before)
    assert len(made.data) < len(data) / 3


def test_soft_banks_fade_x_plane_s_water_through_live_s_masks(
    source: Source, tmp_path: Path
) -> None:
    """With soft banks, the square's water is cut along the textures too and, where Live's regions
    have a texture's mask, laid with the photo through it, the mask linked into the square's
    ``textures``; a texture they have none of keeps X-Plane's water, as without soft banks."""
    dsf = tmp_path / "x" / "+47+011.dsf"
    dsf.parent.mkdir()
    dsf.write_bytes(source.data)
    live = tmp_path / "live"
    live.mkdir()

    def every(name: str) -> Path:
        path = live / name
        path.write_bytes(b"mask")
        return path

    region = tmp_path / "region"
    made = make_square(TILE, dsf, region, airports=[AIRPORT], masks=every)
    sea = [n for n in made.terrain_list.read_text().split() if n.endswith("_sea_overlay.ter")]
    assert sea
    for name in sea:
        png = mask_name(name.replace("_sea_overlay.ter", ".dds"))
        assert (region / "textures" / png).samefile(live / png)
    assert made.stats["water_triangles"] > int(source.water.sum())  # the lake cut too
    one = mask_name(sea[0].replace("_sea_overlay.ter", ".dds"))
    alone = make_square(
        TILE, dsf, tmp_path / "one", masks=lambda name: every(name) if name == one else None
    )
    names = alone.terrain_list.read_text().split()
    assert [n for n in names if n.endswith("_sea_overlay.ter")] == [sea[0]]
    none = make_square(TILE, dsf, tmp_path / "none", masks=lambda name: None)
    assert not [n for n in none.terrain_list.read_text().split() if n.endswith("_sea_overlay.ter")]


def _masks(folder: Path, masks: dict[tuple[int, int, int], np.ndarray]) -> None:
    """Masks ``{(til_x, til_y, zl): pixels}`` in a square's ``rivers/textures``."""
    for (x, y, zl), pixels in masks.items():
        write_border_mask(folder / "rivers", TextureId(x, y, zl, "BI"), pixels)


def _corner(lat: float, lon: float) -> tuple[int, int]:
    """The ZL16 texture that holds a place."""
    x, y = wgs84_to_tile(lat, lon, 16)
    return int(x) // 16 * 16, int(y) // 16 * 16


def _finder(folder: Path, masks: dict[tuple[int, int, int], np.ndarray]):
    """The pixels of a texture's mask with those ``masks`` alone, None for none."""
    _masks(folder / "host", masks)
    find = masks_in([folder / "host"], TILE, folder / "made")

    def mask_of(x: int, y: int, zl: int) -> np.ndarray | None:
        path = find(border_mask_filename(TextureId(x, y, zl, "BI")))
        return None if path is None else np.asarray(Image.open(path))

    return mask_of


def test_an_airport_s_texture_without_a_mask_takes_its_part_of_the_one_over_it(
    tmp_path: Path,
) -> None:
    """None where that part holds no shore, all land or all water, where there is none over it, or
    where it does not read; written among the square's own files, never with the host's."""
    x, y = _corner(TILE.lat + 0.5, TILE.lon + 0.5)
    whole = np.full((64, 64), 255, np.uint8)
    whole[16:32, 32:48] = np.arange(256).reshape(16, 16)  # a shore in its row 1, column 2
    whole[:16, :16] = 0  # open water
    mask_of = _finder(tmp_path, {(x, y, 16): whole})
    assert (mask_of(4 * x + 32, 4 * y + 16, 18) == whole[16:32, 32:48]).all()
    assert mask_of(4 * x, 4 * y, 18) is None
    assert mask_of(4 * x + 48, 4 * y + 48, 18) is None  # land
    assert mask_of(4 * x + 64, 4 * y, 18) is None  # none over it
    host = list((tmp_path / "host").rglob("*.png"))
    assert [p.name for p in host] == [f"{y}_{x}_ZL16.png"]
    assert [p.name for p in (tmp_path / "made").rglob("*.png")] == [
        f"{4 * y + 16}_{4 * x + 32}_ZL18.png"
    ]
    host[0].write_bytes(host[0].read_bytes()[:60])  # cut short
    find = masks_in([tmp_path / "host"], TILE, tmp_path / "made")
    assert find(f"{4 * y + 16}_{4 * x + 32}_ZL18.png") is None


def test_a_texture_without_a_mask_takes_those_of_the_airports_textures_under_it(
    tmp_path: Path,
) -> None:
    """Land elsewhere; none where their water goes on beyond them, on any side, nor where the
    texture lies across the square's edge, on any side; two that share their water are enough."""
    x, y = _corner(TILE.lat + 0.5, TILE.lon + 0.5)
    pond = np.full((16, 16), 255, np.uint8)
    pond[4:12, 4:12] = 40
    at = (4 * x + 16, 4 * y + 32, 18)  # its row 2, column 1
    made = np.full((64, 64), 255, np.uint8)
    made[32:48, 16:32] = pond
    mask_of = _finder(tmp_path / "pond", {at: pond})
    assert (mask_of(x, y, 16) == made).all()
    assert mask_of(x + 16, y, 16) is None  # none under it
    spill = pond.copy()
    spill[4:12, 12:] = 40  # to one side, then to each other
    for side in range(4):
        assert _finder(tmp_path / f"spill{side}", {at: np.rot90(spill, side)})(x, y, 16) is None
    half = pond.copy()
    half[4:12, 4:] = 40  # to its eastern side, the other half beside it
    both = _finder(tmp_path / "both", {at: half, (at[0] + 16, at[1], 18): half[:, ::-1]})(x, y, 16)
    assert both is not None and (both[36:44, 20:44] == 40).all()
    for n, place in enumerate([(0.5, 0.0), (0.5, 1.0), (0.0, 0.5), (1.0, 0.5)]):
        ex, ey = _corner(TILE.lat + place[0], TILE.lon + place[1])
        edge = _finder(tmp_path / f"edge{n}", {(4 * ex + 16, 4 * ey + 32, 18): pond})
        assert edge(ex, ey, 16) is None


def test_a_square_s_water_fades_by_an_airport_its_masks_know_nothing_of(
    source: Source, tmp_path: Path
) -> None:
    """A square cut along X-Plane's airport, its masks all of the zoom around: the airport's water
    textures fade too, each one's part of the mask beside it."""
    dsf = tmp_path / "x" / "+47+011.dsf"
    dsf.parent.mkdir()
    dsf.write_bytes(source.data)
    shore = np.tile(np.arange(64, dtype=np.uint8) * 4, (64, 1))
    by_the_lake = AirportCover(0.40, 0.60, 0.43, 0.63, True)
    region, host = tmp_path / "region", tmp_path / "host"
    west, north = _corner(TILE.lat + 1, TILE.lon)
    east, south = _corner(TILE.lat, TILE.lon + 1)
    _masks(
        host,
        {
            (x, y, 16): shore
            for x in range(west, east + 16, 16)
            for y in range(north, south + 16, 16)
        },
    )
    made = make_square(
        TILE, dsf, region, airports=[by_the_lake], masks=masks_in([host], TILE, region)
    )
    names = made.terrain_list.read_text().split()
    airport = [n for n in names if n.endswith("BI18_sea_overlay.ter")]
    assert airport
    for name in airport:
        mask = Image.open(region / "textures" / mask_name(name.replace("_sea_overlay.ter", ".dds")))
        assert mask.size == (16, 16)


def test_a_mask_is_taken_from_the_first_folder_that_has_it_and_linked_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``masks_in`` looks in Live's regions in order, each region's sea masks before its rivers', as
    Live's own mesh reads them; ``_link`` makes the mask the same file (a hard link, a copy where a
    link cannot be made), leaves it where it is that file already, puts a new one in place whole,
    and fails where it can put none."""
    eur, afr = tmp_path / "z_osxp_eur", tmp_path / "z_osxp_afr"
    sea, rivers = eur / "textures", eur / "rivers" / "textures"
    for folder, data in ((sea, b"sea"), (rivers, b"rivers"), (afr / "textures", b"africa")):
        folder.mkdir(parents=True)
        (folder / "1_2_ZL16.png").write_bytes(data)
    (rivers / "3_4_ZL16.png").write_bytes(b"river only")
    (afr / "textures" / "7_8_ZL16.png").write_bytes(b"africa only")
    find = masks_in([eur, afr], TILE, tmp_path / "made")
    assert find("1_2_ZL16.png") == sea / "1_2_ZL16.png"
    assert find("3_4_ZL16.png") == rivers / "3_4_ZL16.png"
    assert find("7_8_ZL16.png") == afr / "textures" / "7_8_ZL16.png"
    assert find("32_48_ZL16.png") is None
    out = tmp_path / "out"
    out.mkdir()
    _link(sea / "1_2_ZL16.png", out / "1_2_ZL16.png")
    assert (out / "1_2_ZL16.png").samefile(sea / "1_2_ZL16.png")
    _link(sea / "1_2_ZL16.png", out / "1_2_ZL16.png")  # the same file: left
    assert (out / "1_2_ZL16.png").samefile(sea / "1_2_ZL16.png")
    _link(rivers / "1_2_ZL16.png", out / "1_2_ZL16.png")  # another: in its place
    assert (out / "1_2_ZL16.png").read_bytes() == b"rivers"

    def refused(src, dst):
        raise OSError("no links here")

    monkeypatch.setattr("os.link", refused)
    _link(rivers / "3_4_ZL16.png", out / "3_4_ZL16.png")
    assert (out / "3_4_ZL16.png").read_bytes() == b"river only"
    assert not (out / "3_4_ZL16.png").samefile(rivers / "3_4_ZL16.png")  # a copy
    assert sorted(p.name for p in out.iterdir()) == ["1_2_ZL16.png", "3_4_ZL16.png"]
    with pytest.raises(OSError):  # neither link nor copy, none there: raised
        _link(rivers / "gone_ZL16.png", out / "5_6_ZL16.png")
    _link(rivers / "gone_ZL16.png", out / "3_4_ZL16.png")  # one there: left as it is
    assert (out / "3_4_ZL16.png").read_bytes() == b"river only"
