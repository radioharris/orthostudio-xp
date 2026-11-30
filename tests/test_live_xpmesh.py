# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Live's photos on X-Plane's own ground (orthostudio.live.xpmesh): a square of X-Plane's Global
Scenery cut along Live's textures, on a small square written here as X-Plane writes its own, and
on a real one where X-Plane is installed."""

from __future__ import annotations

import hashlib
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest
from typer.testing import CliRunner

from orthostudio.dsf.container import parse_dsf
from orthostudio.dsf.decode import decode_dsf
from orthostudio.dsf.encode import RASTER_HEIGHT
from orthostudio.dsf.xp12 import Raster, raster_height, read_global_scenery_dsf
from orthostudio.dsf.zones import AirportCover, texture_map
from orthostudio.imagery.grid import parse_texture_name, wgs84_to_tile
from orthostudio.live.xpmesh import (
    live_params,
    make_square,
    read_ground,
    square_dsf,
    write_overlay,
)
from orthostudio.model import TileRef
from orthostudio.overlays import find_dsftool

TILE = TileRef(47, 11)
CELLS = 8  # X-Plane 12's pools: 1/8 degree
STEPS = 65535
STEP = 1 / CELLS / STEPS
LAKE = 600.0  # the lake's height and its shore's, whole metres as X-Plane writes them

# --------------------------------------------------------------------------- a square of X-Plane's


def _atom(name: str, payload: bytes) -> bytes:
    return name.encode("ascii")[::-1] + struct.pack("<I", 8 + len(payload)) + payload


def _pool(table: np.ndarray) -> bytes:
    n, planes = table.shape
    body = struct.pack("<IB", n, planes)
    for j in range(planes):
        body += b"\x00" + np.ascontiguousarray(table[:, j], dtype="<u2").tobytes()
    return _atom("POOL", body)


def _raster(values: np.ndarray) -> bytes:
    h, w = values.shape
    demi = struct.pack("<BBHIIff", 1, 2, 5, w, h, 1.0, 0.0)  # int16, on the posts
    return _atom("DEMI", demi) + _atom("DEMD", values.astype("<i2").tobytes())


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


def xplane_square(seed: int = 3, k: int = 9) -> Source:
    """A ``k`` x ``k`` jittered grid over the square, two triangles a cell, a lake in four cells,
    the land's blends over a third of its triangles; polygons, an object and roads among the
    commands; an elevation raster (row 0 south) and a sea-level one."""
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
    elevation = (700 + 2 * rows + np.arange(121)[None, :] + (rows * 7 % 11)).astype(np.int16)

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
            scals.append(_atom("SCAL", struct.pack(f"<{len(sc)}f", *sc)))
    pools.append(_pool(np.array([[0, 0], [100, 100], [200, 50], [50, 300]], dtype=np.uint16)))
    scals.append(_atom("SCAL", struct.pack("<4f", 0.125, TILE.lon, 0.125, TILE.lat)))
    shapes = len(pools) - 1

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
    cmds = struct.pack("<BH", 4, 0) + struct.pack("<BH", 1, shapes)  # polygons, an object, roads
    cmds += struct.pack("<BHHH", 13, 255, 0, 3)  # polygon range
    cmds += struct.pack("<BHB2H", 15, 65535, 1, 0, 3)  # nested polygons by range
    cmds += struct.pack("<BHB3H", 12, 255, 3, 0, 1, 2)  # polygon
    cmds += struct.pack("<BH", 7, 1) + struct.pack("<BI", 2, 0) + struct.pack("<BB", 6, 3)
    cmds += struct.pack("<BHH", 10, 0, 2) + struct.pack("<BB2H", 9, 2, 1, 2)
    for terrain in (1, 2):  # two land classes, as X-Plane's
        cmds += struct.pack("<BH", 4, terrain) + struct.pack("<BBff", 18, 1, 0.0, -1.0)
        cmds += triangles(land & (np.arange(len(tris_a)) % 2 == terrain - 1), 0)
    cmds += struct.pack("<BH", 4, 1) + struct.pack("<BBff", 18, 2, 0.0, 25000.0)
    cmds += triangles(blends, 1)  # a land class blended into the next: an overlay
    cmds += struct.pack("<BH", 4, 0) + struct.pack("<BBff", 18, 1, 0.0, -1.0)
    cmds += triangles(water_a, 1)

    prop = f"sim/west\0{TILE.lon}\0sim/east\0{TILE.lon + 1}\0sim/south\0{TILE.lat}\0"
    prop += f"sim/north\0{TILE.lat + 1}\0sim/creation_agent\0test\0"
    tert = "terrain_Water\0lib/g10/terrain10/fake_a.ter\0lib/g10/terrain10/fake_b.ter\0"
    defn = (
        _atom("TERT", tert.encode())
        + _atom("OBJT", b"lib/fake/thing.obj\0")
        + _atom("POLY", b"lib/g8/fake_tmp_wet.for\0")
        + _atom("NETW", b"lib/g10/roads_EU.net\0")
        + _atom("DEMN", b"elevation\0sea_level\0")
    )
    body = b"XPLNEDSF" + struct.pack("<I", 1)
    body += _atom("HEAD", _atom("PROP", prop.encode()))
    body += _atom("DEFN", defn)
    body += _atom("GEOD", b"".join(pools) + b"".join(scals))
    body += _atom("CMDS", cmds)
    body += _atom("DEMS", _raster(elevation) + _raster(elevation - 5))
    body += hashlib.md5(body).digest()
    return Source(body, gx, gy, z, tris_a, water_a, elevation, int(blends.sum()))


@pytest.fixture(scope="module")
def source() -> Source:
    return xplane_square()


AIRPORT = AirportCover(0.40, 0.42, 0.43, 0.45, True)  # a runway's box, square-relative


@pytest.fixture(scope="module")
def made(source: Source):
    ground = read_ground(source.data, TILE)
    build, mesh, _times = square_dsf(TILE, ground, airports=[AIRPORT])
    return ground, build, mesh


def _area(xy: np.ndarray, tris: np.ndarray) -> np.ndarray:
    p = xy[tris]
    return 0.5 * (
        (p[:, 1, 0] - p[:, 0, 0]) * (p[:, 2, 1] - p[:, 0, 1])
        - (p[:, 2, 0] - p[:, 0, 0]) * (p[:, 1, 1] - p[:, 0, 1])
    )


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
    assert ground.stats["blend_triangles_dropped"] == source.blends
    assert ground.stats["points_with_two_heights"] == 0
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


def test_the_raster_is_read_between_its_posts_from_the_south() -> None:
    values = np.array([[0.0, 10.0], [100.0, 110.0]])  # row 0 along the south edge
    on_posts = Raster(values, post=True)
    lat = TILE.lat + np.array([0.0, 1.0, 0.5, 0.25])
    lon = TILE.lon + np.array([0.0, 1.0, 0.5, 0.0])
    np.testing.assert_allclose(raster_height(on_posts, TILE, lat, lon), [0, 110, 55, 25])
    by_cells = Raster(np.array([[0.0, 10.0], [100.0, 110.0]]), post=False)  # centres at 1/4, 3/4
    got = raster_height(
        by_cells, TILE, TILE.lat + np.array([0.25, 0.5]), TILE.lon + np.array([0.25, 0.5])
    )
    np.testing.assert_allclose(got, [0.0, 55.0])


# --------------------------------------------------------------------------- the cut


def test_the_cut_keeps_the_land_and_the_water(source: Source, made) -> None:
    ground, _build, mesh = made
    before = np.abs(_area(_source_xy(source), source.tris))
    after = np.abs(_area(mesh.xy, mesh.tris))
    assert mesh.cuttable.sum() > (~source.water).sum()  # the land was cut
    assert after[mesh.cuttable].sum() == pytest.approx(before[~source.water].sum(), abs=1e-12)
    assert after[~mesh.cuttable].sum() == pytest.approx(before[source.water].sum(), abs=1e-12)
    # each piece within the triangle it comes from, as large as it in all
    per_origin = np.bincount(mesh.origin, weights=after, minlength=len(ground.tris))
    np.testing.assert_allclose(per_origin, np.abs(_area(mesh.xy, ground.tris)), atol=1e-13)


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
    rows, cols = np.nonzero(mesh.tris >= n)
    point, first = mesh.tris[rows, cols], ground.tris[mesh.origin[rows]]
    xy = mesh.xy[:n]
    a, b, c, p = xy[first[:, 0]], xy[first[:, 1]], xy[first[:, 2]], mesh.xy[point]
    den = (b[:, 1] - c[:, 1]) * (a[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (a[:, 1] - c[:, 1])
    l1 = (
        (b[:, 1] - c[:, 1]) * (p[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (p[:, 1] - c[:, 1])
    ) / den
    l2 = (
        (c[:, 1] - a[:, 1]) * (p[:, 0] - c[:, 0]) + (a[:, 0] - c[:, 0]) * (p[:, 1] - c[:, 1])
    ) / den
    l3 = 1 - l1 - l2
    assert min(l1.min(), l2.min(), l3.min()) > -1e-9  # in the triangle it comes from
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
    for atom in ("DEFN/DEMN", "DEMS"):
        assert src.find(atom).payload(source.data) == out.find(atom).payload(build.data)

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
    """An airport of X-Plane's list wholly beside the square: its box once sliced the zone image
    from the other side and raised most of the square to the airports' zoom."""
    outside = AirportCover(-0.12, 0.5, -0.07, 0.52, True)
    tmap = texture_map(TILE, live_params(), airports=[outside])
    assert set(np.unique(tmap.zl).tolist()) == {16}


# --------------------------------------------------------------------------- the overlay


OVERLAY_TEXT = """A
800
DSF2TEXT

PROPERTY sim/west 11
PROPERTY sim/east 12
PROPERTY sim/north 48
PROPERTY sim/south 47
PROPERTY sim/planet earth
PROPERTY sim/creation_agent test
TERRAIN_DEF terrain_Water
TERRAIN_DEF lib/g10/terrain10/fake_a.ter
OBJECT_DEF lib/fake/thing.obj
POLYGON_DEF lib/g12/beaches.bch
POLYGON_DEF lib/g8/broad_tmp_wet.for
NETWORK_DEF lib/g10/roads_EU.net
BEGIN_PATCH 1 0.000000 -1.000000 1 5
BEGIN_PRIMITIVE 0
PATCH_VERTEX 11.0 47.0 700 0.0 0.0
PATCH_VERTEX 11.0 48.0 700 0.0 0.0
PATCH_VERTEX 12.0 47.0 700 0.0 0.0
END_PRIMITIVE
END_PATCH
OBJECT 0 11.1 47.1 90.0
BEGIN_POLYGON 0 255 2
BEGIN_WINDING
POLYGON_POINT 11.1 47.1
POLYGON_POINT 11.2 47.1
POLYGON_POINT 11.2 47.15
END_WINDING
END_POLYGON
BEGIN_POLYGON 1 255 2
BEGIN_WINDING
POLYGON_POINT 11.3 47.3
POLYGON_POINT 11.4 47.3
POLYGON_POINT 11.4 47.35
END_WINDING
END_POLYGON
BEGIN_SEGMENT 0 10 1 11.05 47.05 0.0
SHAPE_POINT 11.06 47.06 0.0
END_SEGMENT 2 11.1 47.1 0.0
"""


def _dsftool() -> Path:
    tool = find_dsftool()
    if tool is None:
        pytest.skip("no DSFTool for this platform")
    try:
        subprocess.run([str(tool), "--version"], capture_output=True, timeout=30, check=False)
    except OSError:
        pytest.skip("DSFTool does not run here")
    return tool


def test_the_overlay_holds_x_planes_roads_forests_and_objects_not_its_beaches(
    tmp_path: Path,
) -> None:
    tool = _dsftool()
    (tmp_path / "src.txt").write_text(OVERLAY_TEXT)
    subprocess.run(
        [str(tool), "--text2dsf", "src.txt", "src.dsf"],
        cwd=tmp_path,
        capture_output=True,
        check=True,
    )
    overlays = tmp_path / "overlays"
    path = write_overlay(TILE, tmp_path / "src.dsf", overlays, dsftool=tool, workdir=tmp_path / "w")
    assert path == overlays / "Earth nav data" / "+40+010" / "+47+011.dsf"
    subprocess.run(
        [str(tool), "--dsf2text", str(path), "out.txt"],
        cwd=tmp_path,
        capture_output=True,
        check=True,
    )
    text = (tmp_path / "out.txt").read_text()
    assert "BEGIN_SEGMENT" in text and "SHAPE_POINT" in text  # the road
    assert "OBJECT 0 " in text  # the object
    forests = [ln for ln in text.splitlines() if ln.startswith("POLYGON_DEF")]
    assert text.count("BEGIN_POLYGON") == 1 and forests[int(_polygon_def(text))].endswith(".for")
    assert "BEGIN_PATCH" not in text  # no ground


def _polygon_def(text: str) -> str:
    return next(ln for ln in text.splitlines() if ln.startswith("BEGIN_POLYGON")).split()[1]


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
    assert ground.stats["points_with_two_heights"] == 0
    lowi = AirportCover(0.3276, 0.2565, 0.3603, 0.2640, True)
    build, mesh, _times = square_dsf(TILE, ground, airports=[lowi])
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
