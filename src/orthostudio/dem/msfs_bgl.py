# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Decode MSFS 2024 ``TerrainVectorDb`` (section ``0x0065``) heightmap BGLs into X-Plane DEMs.

Community LiDAR terrain add-ons for MSFS 2024 (such as the regional packs on
``redzikowski.com/msfs-map``) store terrain elevation as uncompressed 16-bit heightmap rectangles
inside standard BGL containers (section type ``0x0065``):

* Each subsection is indexed by a 32-bit packed **QMID** key (level 11 in practice, with a leading
  level-marker bit at ``2 * level + 1`` and interleaved ``u, v`` coordinates below it).
* Each subsection holds an attribute table of ``(16-byte GUID, uint32 size, payload)`` entries:
  heightmaps (``b7dcea33-...``), rectangle widths in metres (``99312e49-...``), layer priorities
  (``9e2b4c3e-...``), and flatten falloff radii (``5548fdb5-...``).
* Each heightmap payload begins with ``<HHff`` (``width``, ``height``, ``z_min``, ``z_max`` in
  WGS84 ellipsoidal metres), followed by ``width * height`` little-endian signed 15-bit positive
  integers in ``0..32767`` mapped linearly across ``[z_min, z_max]``. Row ``0`` is south and
  column ``0`` is west.
* Geometry records (``rtype == 1``, ``npts == 2``) store a 2-point centerline as bit-packed
  unsigned integers on a fixed ``2**23`` sub-grid inside the QMID cell (the 3-byte header's third
  byte gives the packed bit width per coordinate, typically 20..24), followed by a float32 mean
  altitude.

This module parses those BGLs (from bytes, files, folders, or ``.zip`` archives), composites
overlapping patches in ascending priority order onto per-tile WGS84 grids, converts WGS84
ellipsoidal heights to EGM96 MSL (:mod:`orthostudio.dem.geoid`), and writes deflated float32
GeoTIFFs via :func:`orthostudio.dem.cog.write_geotiff` that OrthoStudio XP's DEM reader consumes
natively.
"""

from __future__ import annotations

import math
import struct
import uuid
import zipfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from orthostudio.dem.cog import write_geotiff
from orthostudio.dem.geoid import ellipsoidal_to_msl
from orthostudio.dem.raster import NODATA
from orthostudio.model import TileRef

__all__ = [
    "BGL_MAGIC",
    "DEFAULT_POSTS_PER_DEGREE",
    "GUID_FALLOFF",
    "GUID_HEIGHTMAP",
    "GUID_PRIORITY",
    "GUID_WIDTH",
    "HI_RES_POSTS_PER_DEGREE",
    "LO_RES_POSTS_PER_DEGREE",
    "SECTION_TERRAIN_VECTOR_DB",
    "HeightmapPatch",
    "RasterizedTile",
    "decode_qmid_bounds",
    "parse_bgl_bytes",
    "parse_bgl_file",
    "parse_package_dir",
    "parse_package_zip",
    "rasterize_tile",
    "rasterize_tiles",
    "recommended_posts_per_degree",
    "write_package_geotiffs",
]

BGL_MAGIC = 0x0201
SECTION_TERRAIN_VECTOR_DB = 0x0065

GUID_HEIGHTMAP = uuid.UUID("b7dcea33-bd4b-4b3c-b4e2-8ecb145cb629")
GUID_WIDTH = uuid.UUID("99312e49-88b1-470e-bd06-ca3a6a8c53cf")
GUID_PRIORITY = uuid.UUID("9e2b4c3e-7d84-453f-9dcc-b6498ff46703")
GUID_FALLOFF = uuid.UUID("5548fdb5-2267-4328-8e6f-fd0a45adec8f")

_QMID_SUBGRID_SCALE = float(1 << 23)
"""Fixed QMID sub-grid resolution (``0x800000``) for CVX ``0x0065`` bit-packed coordinates."""

_HEIGHTMAP_MAX_SAMPLE = np.float32(32767.0)
"""Maximum raw sample value in MSFS 2024 16-bit heightmap payloads (signed int16 positive half)."""

_METRES_PER_DEGREE_LAT = 111_320.0

SEA_CLAMP_FLOOR_M = -5.0
"""Coastal MSL jitter in ``[SEA_CLAMP_FLOOR_M, 0.0)`` is clamped to ``0.0`` m when
``clamp_sea_level=True`` so ``Triangle4XP`` does not waste triangles on noisy sea edges, while
genuine inland depressions below -5 m remain untouched."""

LO_RES_POSTS_PER_DEGREE = 21_600
"""1/6 arc-second (~5.1 m N-S, ~3.6 m E-W at 45 deg lat): preserves 5 m Lo-Res LiDAR ridges."""

HI_RES_POSTS_PER_DEGREE = 36_000
"""1/10 arc-second (~3.1 m N-S, ~2.2 m E-W at 45 deg lat): preserves 1-2 m Hi-Res LiDAR peaks."""

DEFAULT_POSTS_PER_DEGREE = LO_RES_POSTS_PER_DEGREE
"""Default raster posting (~5 m) when no tier-specific posting is selected."""


def recommended_posts_per_degree(
    tier: str | None = None, *, best_res_m: float | None = None
) -> int:
    """Choose an output DEM posting matching a LiDAR pack's native resolution tier."""
    if tier == "hi" or (tier is None and best_res_m is not None and 0.0 < best_res_m <= 2.5):
        return HI_RES_POSTS_PER_DEGREE
    return LO_RES_POSTS_PER_DEGREE


@dataclass(frozen=True, slots=True)
class HeightmapPatch:
    """One decoded MSFS 2024 terraforming heightmap rectangle."""

    source: str
    qmid: int
    priority: int
    falloff_m: float
    width_m: float
    lon0: float
    lat0: float
    lon1: float
    lat1: float
    mean_alt: float
    grid: NDArray[np.float32]
    """Elevations in WGS84 ellipsoidal metres, shape ``(height, width)``, row 0 = south,
    col 0 = west."""
    z_min: float
    z_max: float

    @property
    def bbox(self) -> tuple[float, float, float, float]:
        """Axis-aligned ``(west, south, east, north)`` in WGS84 degrees."""
        lat_mid = 0.5 * (self.lat0 + self.lat1)
        cos_lat = max(1e-6, math.cos(math.radians(lat_mid)))
        dlat_m = (self.lat1 - self.lat0) * _METRES_PER_DEGREE_LAT
        dlon_m = (self.lon1 - self.lon0) * _METRES_PER_DEGREE_LAT * cos_lat
        length_m = math.hypot(dlon_m, dlat_m)
        if length_m == 0.0:
            return (self.lon0, self.lat0, self.lon0, self.lat0)
        nx = -dlat_m / length_m
        ny = dlon_m / length_m
        hw = 0.5 * self.width_m
        dlon_perp = abs(nx * hw) / (_METRES_PER_DEGREE_LAT * cos_lat)
        dlat_perp = abs(ny * hw) / _METRES_PER_DEGREE_LAT
        return (
            min(self.lon0, self.lon1) - dlon_perp,
            min(self.lat0, self.lat1) - dlat_perp,
            max(self.lon0, self.lon1) + dlon_perp,
            max(self.lat0, self.lat1) + dlat_perp,
        )

    def intersecting_tiles(self) -> set[TileRef]:
        """All 1-degree :class:`TileRef` squares overlapped by this patch."""
        west, south, east, north = self.bbox
        lat_lo = math.floor(south)
        lat_hi = math.floor(math.nextafter(north, south)) if north > south else lat_lo
        lon_lo = math.floor(west)
        lon_hi = math.floor(math.nextafter(east, west)) if east > west else lon_lo
        return {
            TileRef(lat=lat, lon=lon)
            for lat in range(lat_lo, lat_hi + 1)
            for lon in range(lon_lo, lon_hi + 1)
        }


@dataclass(frozen=True, slots=True)
class RasterizedTile:
    """One 1-degree tile's rasterized elevation sub-window, north-up, ready for GeoTIFF."""

    tile: TileRef
    values: NDArray[np.float32]
    """Float32 elevations (row 0 = north, col 0 = west), voids set to :data:`NODATA`."""
    north: float
    west: float
    step_x: float
    step_y: float
    patch_count: int
    msl: bool

    @property
    def valid_pixels(self) -> int:
        return int(np.count_nonzero(self.values != np.float32(NODATA)))

    def write_geotiff(self, path: Path) -> Path:
        """Write this raster as a deflated float32 EPSG:4326 GeoTIFF."""
        write_geotiff(
            path,
            self.values,
            north=self.north,
            west=self.west,
            step_x=self.step_x,
            step_y=self.step_y,
            nodata=NODATA,
            epsg=4326,
        )
        return path


def decode_qmid_bounds(qmid: int) -> tuple[float, float, float, float]:
    """Decode a packed FSX/MSFS QMID integer to ``(west, south, east, north)`` in WGS84 degrees.

    A packed QMID of level ``L`` carries a leading level-marker bit at position ``2 * L + 1``
    (e.g. bit 23 for level 11, ``bit_length == 24``) followed by ``L`` interleaved ``(u, v)``
    bit pairs (even bits = ``u`` east from -180 deg, odd bits = ``v`` south from +90 deg).
    """
    bit_len = qmid.bit_length()
    if bit_len < 4 or bit_len % 2 != 0:
        raise ValueError(f"invalid packed QMID 0x{qmid:x} (bit_length={bit_len})")
    level = (bit_len - 2) // 2
    payload = qmid & ((1 << (2 * level)) - 1)
    u = 0
    v = 0
    for i in range(level):
        u |= ((payload >> (2 * i)) & 1) << i
        v |= ((payload >> (2 * i + 1)) & 1) << i
    cell_w = 480.0 / (1 << level)
    cell_h = 360.0 / (1 << level)
    west = -180.0 + u * cell_w
    north = 90.0 - v * cell_h
    return (west, north - cell_h, west + cell_w, north)


def parse_bgl_bytes(data: bytes, *, source: str = "<bytes>") -> list[HeightmapPatch]:
    """Extract all heightmap patches from an MSFS 2024 BGL byte buffer.

    Non-``0x0065`` sections and non-heightmap records (such as vegetation polygons or POIs) are
    ignored. Raises ``ValueError`` if the buffer is not a valid BGL container.
    """
    if len(data) < 56:
        raise ValueError(f"{source}: too short for a BGL header ({len(data)} bytes)")
    magic, _ver, hdr_size = struct.unpack_from("<HHI", data, 0)
    if magic != BGL_MAGIC:
        raise ValueError(f"{source}: not a BGL file (magic 0x{magic:04x})")
    sec_count = struct.unpack_from("<I", data, 20)[0]
    if hdr_size + sec_count * 20 > len(data):
        raise ValueError(f"{source}: BGL section table exceeds file size")

    patches: list[HeightmapPatch] = []
    sec_off = hdr_size
    for _ in range(sec_count):
        stype, _unk, sub_count, sub_off, _total_size = struct.unpack_from("<IIIII", data, sec_off)
        sec_off += 20
        if stype != SECTION_TERRAIN_VECTOR_DB:
            continue
        if sub_off + sub_count * 16 > len(data):
            raise ValueError(f"{source}: subsection table exceeds file size")

        for j in range(sub_count):
            qmid, _rec_count, data_off, data_size = struct.unpack_from(
                "<IIII", data, sub_off + j * 16
            )
            sub_end = data_off + data_size
            if data_off + 32 > len(data) or sub_end > len(data):
                raise ValueError(f"{source}: subsection {j} exceeds file size")

            west, south, east, north = decode_qmid_bounds(qmid)
            cell_w = east - west
            cell_h = north - south

            _magic6, _qmid2, _u1, poly_count, attr_bytes, _u2, _count2, _u3 = struct.unpack_from(
                "<8I", data, data_off
            )

            attr_base = data_off + 32
            attr_end = attr_base + attr_bytes
            if attr_end > sub_end:
                raise ValueError(f"{source}: attribute table exceeds subsection bounds")

            attrs: dict[int, tuple[uuid.UUID, bytes]] = {}
            aoff = attr_base
            while aoff + 20 <= attr_end:
                rel = aoff - attr_base
                guid = uuid.UUID(bytes_le=data[aoff : aoff + 16])
                sz = struct.unpack_from("<I", data, aoff + 16)[0]
                if aoff + 20 + sz > attr_end:
                    raise ValueError(f"{source}: attribute at +0x{rel:x} exceeds attribute table")
                attrs[rel] = (guid, data[aoff + 20 : aoff + 20 + sz])
                aoff += 20 + sz

            roff = attr_end
            for _ in range(poly_count):
                if roff + 10 > sub_end:
                    break
                rtype, _rflags, nattrs = struct.unpack_from("<IIH", data, roff)
                roff += 10
                if roff + 4 * nattrs + 4 > sub_end:
                    break
                attr_offsets = struct.unpack_from(f"<{nattrs}I", data, roff)
                roff += 4 * nattrs
                npts = struct.unpack_from("<I", data, roff)[0]
                roff += 4
                if roff + 3 > sub_end:
                    break
                _g_mode, _g_dims, bit_depth = struct.unpack_from("<BBB", data, roff)
                roff += 3
                total_bits = npts * 2 * bit_depth
                nbytes = (total_bits + 7) // 8
                if roff + nbytes + 4 > sub_end:
                    break
                packed = int.from_bytes(data[roff : roff + nbytes], "little")
                roff += nbytes
                mean_alt = struct.unpack_from("<f", data, roff)[0]
                roff += 4

                hm_raw: bytes | None = None
                width_m = 0.0
                priority = 0
                falloff_m = 0.0
                for a_rel in attr_offsets:
                    entry = attrs.get(a_rel)
                    if entry is None:
                        continue
                    guid, val = entry
                    if guid == GUID_HEIGHTMAP:
                        hm_raw = val
                    elif guid == GUID_WIDTH and len(val) == 4:
                        width_m = struct.unpack("<f", val)[0]
                    elif guid == GUID_PRIORITY and len(val) == 4:
                        priority = struct.unpack("<i", val)[0]
                    elif guid == GUID_FALLOFF and len(val) == 4:
                        falloff_m = struct.unpack("<f", val)[0]

                if hm_raw is None or rtype != 1 or npts != 2 or len(hm_raw) < 12:
                    continue

                w, h, z_min, z_max = struct.unpack_from("<HHff", hm_raw, 0)
                if w < 2 or h < 2 or len(hm_raw) < 12 + w * h * 2:
                    continue

                mask = (1 << bit_depth) - 1
                coords = [(packed >> (k * bit_depth)) & mask for k in range(4)]
                lon0 = west + (coords[0] / _QMID_SUBGRID_SCALE) * cell_w
                lat0 = south + (coords[1] / _QMID_SUBGRID_SCALE) * cell_h
                lon1 = west + (coords[2] / _QMID_SUBGRID_SCALE) * cell_w
                lat1 = south + (coords[3] / _QMID_SUBGRID_SCALE) * cell_h

                raw_i16 = np.frombuffer(hm_raw, dtype="<i2", count=w * h, offset=12).reshape((h, w))
                span = np.float32(z_max - z_min)
                grid = (
                    np.float32(z_min) + (raw_i16.astype(np.float32) / _HEIGHTMAP_MAX_SAMPLE) * span
                )

                patches.append(
                    HeightmapPatch(
                        source=source,
                        qmid=qmid,
                        priority=priority,
                        falloff_m=falloff_m,
                        width_m=width_m,
                        lon0=lon0,
                        lat0=lat0,
                        lon1=lon1,
                        lat1=lat1,
                        mean_alt=mean_alt,
                        grid=grid,
                        z_min=z_min,
                        z_max=z_max,
                    )
                )

    return patches


def parse_bgl_file(path: Path) -> list[HeightmapPatch]:
    """Read and decode all heightmap patches from one ``.bgl`` file."""
    return parse_bgl_bytes(path.read_bytes(), source=path.name)


def parse_package_dir(package_dir: Path) -> list[HeightmapPatch]:
    """Recursively decode all heightmap ``.bgl`` files inside an unpacked MSFS package folder."""
    patches: list[HeightmapPatch] = []
    for path in sorted(package_dir.rglob("*.bgl")):
        if not path.is_file():
            continue
        try:
            patches.extend(parse_bgl_file(path))
        except ValueError:
            continue
    return patches


def parse_package_zip(zip_path: Path) -> list[HeightmapPatch]:
    """Decode all heightmap ``.bgl`` files directly from a package ``.zip`` archive."""
    patches: list[HeightmapPatch] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in sorted(zf.infolist(), key=lambda i: i.filename):
            if info.is_dir() or not info.filename.lower().endswith(".bgl"):
                continue
            try:
                patches.extend(parse_bgl_bytes(zf.read(info), source=Path(info.filename).name))
            except ValueError:
                continue
    return patches


def _stamp_patch(
    out: NDArray[np.float32],
    patch: HeightmapPatch,
    *,
    north: float,
    west: float,
    step_x: float,
    step_y: float,
) -> None:
    """Bilinearly sample ``patch`` into ``out`` (north-up, pixel-centre coordinates)."""
    p_west, p_south, p_east, p_north = patch.bbox
    if p_east <= p_west or p_north <= p_south:
        return

    rows, cols = out.shape
    # Pixel centres: lon(c) = west + (c + 0.5) * step_x, lat(r) = north - (r + 0.5) * step_y
    c0 = max(0, math.ceil((p_west - west) / step_x - 0.5))
    c1 = min(cols - 1, math.floor((p_east - west) / step_x - 0.5))
    r0 = max(0, math.ceil((north - p_north) / step_y - 0.5))
    r1 = min(rows - 1, math.floor((north - p_south) / step_y - 0.5))
    if c0 > c1 or r0 > r1:
        return

    h, w = patch.grid.shape
    lons = west + (np.arange(c0, c1 + 1, dtype=np.float64) + 0.5) * step_x
    lats = north - (np.arange(r0, r1 + 1, dtype=np.float64) + 0.5) * step_y

    # patch.grid has row 0 = south, row h-1 = north; col 0 = west, col w-1 = east
    fx = (lons - p_west) / (p_east - p_west) * (w - 1)
    fy = (lats - p_south) / (p_north - p_south) * (h - 1)

    ix = np.clip(np.floor(fx).astype(np.int64), 0, w - 2)
    iy = np.clip(np.floor(fy).astype(np.int64), 0, h - 2)
    dx = np.clip(fx - ix, 0.0, 1.0).astype(np.float32)[None, :]
    dy = np.clip(fy - iy, 0.0, 1.0).astype(np.float32)[:, None]

    g = patch.grid
    z00 = g[np.ix_(iy, ix)]
    z01 = g[np.ix_(iy, ix + 1)]
    z10 = g[np.ix_(iy + 1, ix)]
    z11 = g[np.ix_(iy + 1, ix + 1)]
    sampled = (z00 * (1.0 - dx) + z01 * dx) * (1.0 - dy) + (z10 * (1.0 - dx) + z11 * dx) * dy
    out[r0 : r1 + 1, c0 : c1 + 1] = sampled


def rasterize_tile(
    tile: TileRef,
    patches: Sequence[HeightmapPatch],
    *,
    posts_per_degree: int = DEFAULT_POSTS_PER_DEGREE,
    to_msl: bool = True,
    clamp_sea_level: bool = True,
) -> RasterizedTile | None:
    """Composite all ``patches`` intersecting ``tile`` onto a cropped north-up float32 raster.

    Patches are applied in ascending ``priority`` order so finer high-priority zones (e.g. 1 m
    summits) overwrite coarser base zones (e.g. 5 m valleys). Returns ``None`` if no patch
    overlaps ``tile``.
    """
    if posts_per_degree < 2:
        raise ValueError(f"posts_per_degree must be >= 2, got {posts_per_degree}")

    t_west = float(tile.lon)
    t_east = float(tile.lon + 1)
    t_south = float(tile.lat)
    t_north = float(tile.lat + 1)

    overlapping: list[HeightmapPatch] = []
    min_w, min_s, max_e, max_n = t_east, t_north, t_west, t_south
    for p in patches:
        pw, ps, pe, pn = p.bbox
        if pe <= t_west or pw >= t_east or pn <= t_south or ps >= t_north:
            continue
        overlapping.append(p)
        min_w = min(min_w, max(t_west, pw))
        min_s = min(min_s, max(t_south, ps))
        max_e = max(max_e, min(t_east, pe))
        max_n = max(max_n, min(t_north, pn))

    if not overlapping or max_e <= min_w or max_n <= min_s:
        return None

    step = 1.0 / posts_per_degree
    col_start = max(0, math.floor((min_w - t_west) / step))
    col_stop = min(posts_per_degree, math.ceil((max_e - t_west) / step))
    row_start = max(0, math.floor((t_north - max_n) / step))
    row_stop = min(posts_per_degree, math.ceil((t_north - min_s) / step))

    rows = row_stop - row_start
    cols = col_stop - col_start
    if rows <= 0 or cols <= 0:
        return None

    west = t_west + col_start * step
    north = t_north - row_start * step

    out = np.full((rows, cols), np.float32(NODATA), dtype=np.float32)
    for patch in sorted(overlapping, key=lambda p: (p.priority, -p.width_m, p.source)):
        _stamp_patch(out, patch, north=north, west=west, step_x=step, step_y=step)

    if not np.any(out != np.float32(NODATA)):
        return None

    if to_msl:
        lats = north - (np.arange(rows, dtype=np.float64) + 0.5) * step
        lons = west + (np.arange(cols, dtype=np.float64) + 0.5) * step
        out = ellipsoidal_to_msl(out, lats[:, None], lons[None, :], nodata=NODATA)

    if clamp_sea_level:
        coastal_noise = (
            (out != np.float32(NODATA))
            & (out < np.float32(0.0))
            & (out >= np.float32(SEA_CLAMP_FLOOR_M))
        )
        if np.any(coastal_noise):
            out = out.copy()
            out[coastal_noise] = np.float32(0.0)

    return RasterizedTile(
        tile=tile,
        values=out,
        north=north,
        west=west,
        step_x=step,
        step_y=step,
        patch_count=len(overlapping),
        msl=to_msl,
    )


def rasterize_tiles(
    patches: Iterable[HeightmapPatch],
    *,
    posts_per_degree: int = DEFAULT_POSTS_PER_DEGREE,
    to_msl: bool = True,
    clamp_sea_level: bool = True,
) -> dict[TileRef, RasterizedTile]:
    """Group ``patches`` by 1-degree :class:`TileRef` and rasterize every covered tile."""
    by_tile: dict[TileRef, list[HeightmapPatch]] = {}
    for patch in patches:
        for tile in patch.intersecting_tiles():
            by_tile.setdefault(tile, []).append(patch)

    result: dict[TileRef, RasterizedTile] = {}
    for tile in sorted(by_tile, key=lambda t: (t.lat, t.lon)):
        raster = rasterize_tile(
            tile,
            by_tile[tile],
            posts_per_degree=posts_per_degree,
            to_msl=to_msl,
            clamp_sea_level=clamp_sea_level,
        )
        if raster is not None:
            result[tile] = raster
    return result


def write_package_geotiffs(
    patches: Iterable[HeightmapPatch],
    output_dir: Path,
    *,
    suffix: str = ".tif",
    posts_per_degree: int = DEFAULT_POSTS_PER_DEGREE,
    to_msl: bool = True,
    clamp_sea_level: bool = True,
) -> dict[TileRef, Path]:
    """Rasterize ``patches`` and write one GeoTIFF per covered 1-degree tile into ``output_dir``.

    Files are named ``<hem_latlon><suffix>`` (e.g. ``N45E006.tif``) so the resulting folder can
    be pointed at directly as a custom DEM folder in OrthoStudio XP.
    """
    from orthostudio.dem.sources import hem_latlon

    written_files: dict[TileRef, Path] = {}
    for tile, raster in rasterize_tiles(
        patches,
        posts_per_degree=posts_per_degree,
        to_msl=to_msl,
        clamp_sea_level=clamp_sea_level,
    ).items():
        dest = output_dir / f"{hem_latlon(tile.lat, tile.lon)}{suffix}"
        raster.write_geotiff(dest)
        written_files[tile] = dest
    return written_files
