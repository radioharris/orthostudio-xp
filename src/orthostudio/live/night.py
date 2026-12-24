# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Night textures: the lights of a town painted on a texture X-Plane shows at night.

A texture's ``.ter`` names its night texture. This module paints it from X-Plane's roads
(:mod:`orthostudio.dsf.networks`) and the squares' night files (:func:`read_layers`).
"""

from __future__ import annotations

import functools
import math
import os
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

import numpy as np
from PIL import Image, ImageDraw

from orthostudio.textures.mips import (
    box_down_float,
    from_linear,
    mip_chain,
    to_linear_lut,
)
from orthostudio.textures.ter import LUMINANCE

from .filesystem import replace as replace_file

__all__ = [
    "LIT_SIDE",
    "Density",
    "Road",
    "draw",
    "lit_levels",
    "night_rgb",
    "roads_of",
]

LIT_SIDE = 1024
"""The side a night texture is drawn at, in pixels."""

ROADS: dict[str, tuple[float, float, float]] = {
    "motorway": (16.0, 1.00, 45.0),
    "motorway_link": (8.0, 0.90, 35.0),
    "primary": (12.0, 0.95, 35.0),
    "secondary": (10.0, 0.85, 32.0),
    "residential": (6.0, 0.60, 28.0),
}
"""Per road class: the street's width in metres, its brightness and its lamps' spacing in metres."""

RURAL = (0.45, 1.8)
"""The factors of a rural road's brightness and lamp spacing."""

WEIGHTS = (0.12, 1.0, 0.35)
"""The weights of a town's lights."""

SODIUM = np.array([1.00, 0.75, 0.47])
WHITE = np.array([0.95, 0.92, 0.85])
WHITE_SHARE = 0.35
LAMPS_OUT = 0.12

LIT_SHARE_MIN = (0.2, 0.4)
"""The least share of lamps lit in a village, from one village to another."""

LIT_FULL = 0.12
"""The light level all the lamps are lit from."""

VILLAGES_DEG = 360 / (64 * 140)
"""The spacing of the values of :func:`village_at`, in degrees. Their table goes round the Earth a
whole number of times."""

HIGHWAYS = ("motorway", "motorway_link")
"""The road classes with no least share of lamps lit, like rural roads."""

LAMP_COUNTRY = 0.8
"""The brightness of a lamp where there is little light."""

DENSITY_SAMPLES = 64
"""How many points a side of a texture the light level is read at."""

LIGHTS = {name: lum / LUMINANCE["strong"] for name, lum in LUMINANCE.items()}
"""How much of the light is shown for each choice of Live's "Night lights"
(orthostudio.live.settings), the same as on Build's tiles."""

GAIN = LIGHTS["normal"]

DRAWN = 7
"""The drawing's version (here and ``orthostudio.live.nightwork.make_night``). A new one makes Live
draw its kept night textures again. Build's rule ``tile.night`` has the same version. Live's map
(orthostudio.live.nightmap) must still cover every light drawn."""

FLOOR = 3
"""Light fainter than this, out of 255, is written black."""

EARTH_M = 40075016.7


def _m_per_px(y0: int, zoom_level: int, side: int) -> float:
    """The ground a pixel covers, in metres, on a texture ``side`` pixels across."""
    south, _west, north, _east = _bounds(0, y0, zoom_level)
    across = 16.0 * EARTH_M / 2.0**zoom_level * math.cos(math.radians((south + north) / 2))
    return across / side


@dataclass(frozen=True)
class Road:
    """A road as the night textures need it: its class, whether rural, its points in degrees."""

    kind: str
    rural: bool
    lon: np.ndarray
    lat: np.ndarray
    box: tuple[float, float, float, float] | None = None  # south, west, north, east, once

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        """South, west, north, east."""
        if self.box is not None:
            return self.box
        return (
            float(self.lat.min()),
            float(self.lon.min()),
            float(self.lat.max()),
            float(self.lon.max()),
        )


KINDS = tuple(ROADS)


@dataclass(frozen=True)
class Roads:
    """A DSF's roads as a few arrays rather than an object each, to save memory: every point's
    longitude and latitude end to end, where each road starts in them, its class (an index into
    :data:`KINDS`), whether it is rural, and its bounds. The points are float32 degrees from the
    corner ``west``, ``south``."""

    lon: np.ndarray  # float32, degrees east of west
    lat: np.ndarray  # float32, degrees north of south
    start: np.ndarray  # n + 1 offsets into lon and lat
    kind: np.ndarray  # uint8
    rural: np.ndarray  # bool
    box: np.ndarray  # (n, 4) float32: south, west, north, east, in degrees
    west: float = 0.0
    south: float = 0.0

    def __len__(self) -> int:
        return len(self.kind)

    @staticmethod
    def of(roads: Iterable[Road]) -> Roads:
        roads = list(roads)
        if not roads:
            return Roads.empty()
        start = np.zeros(len(roads) + 1, dtype=np.int64)
        start[1:] = np.cumsum([len(r.lon) for r in roads])
        lon = np.concatenate([np.asarray(r.lon, dtype=np.float64) for r in roads])
        lat = np.concatenate([np.asarray(r.lat, dtype=np.float64) for r in roads])
        west, south = math.floor(lon.min()), math.floor(lat.min())
        return Roads(
            (lon - west).astype(np.float32),
            (lat - south).astype(np.float32),
            start,
            np.array([KINDS.index(r.kind) for r in roads], dtype=np.uint8),
            np.array([r.rural for r in roads], dtype=bool),
            np.array([r.bounds for r in roads], dtype=np.float32),
            float(west),
            float(south),
        )

    @staticmethod
    def empty() -> Roads:
        z = np.zeros(0, dtype=np.float32)
        return Roads(z, z, np.zeros(1, dtype=np.int64), z.astype(np.uint8), z.astype(bool),
                     np.zeros((0, 4), dtype=np.float32))  # fmt: skip

    def points(self, i: int) -> tuple[np.ndarray, np.ndarray]:
        """Road ``i``'s points, longitudes and latitudes in degrees (float64)."""
        lo, hi = int(self.start[i]), int(self.start[i + 1])
        return (
            self.lon[lo:hi].astype(np.float64) + self.west,
            self.lat[lo:hi].astype(np.float64) + self.south,
        )

    def save(self, path: Path) -> None:
        """Write to ``path``, whole or not at all, an ``.npz`` that :meth:`load` reads."""
        tmp = path.with_name(f".{path.stem}.{os.getpid()}.tmp")
        with open(tmp, "wb") as f:
            origin = np.array([self.west, self.south])
            np.savez(f, lon=self.lon, lat=self.lat, start=self.start, kind=self.kind,
                     rural=self.rural, box=self.box, origin=origin)  # fmt: skip
        replace_file(tmp, path)

    @staticmethod
    def load(path: Path) -> Roads:
        with np.load(path) as z:
            west, south = (float(v) for v in z["origin"])
            return Roads(
                z["lon"], z["lat"], z["start"], z["kind"], z["rural"], z["box"], west, south
            )

    def near(self, s: float, w: float, n: float, e: float) -> np.ndarray:
        """The indices of the roads whose bounds meet the box."""
        b = self.box
        return np.flatnonzero((b[:, 2] >= s) & (b[:, 0] <= n) & (b[:, 3] >= w) & (b[:, 1] <= e))


def roads_of(data: bytes) -> Roads:
    """Return the roads of a DSF's bytes, railways and power lines left out, straight into
    :class:`Roads`' arrays."""
    from orthostudio.dsf.networks import chains_of, road_class  # the roads' own process only

    _names, chains = chains_of(data)
    kind_index = {kind: i for i, kind in enumerate(KINDS)}
    points, kinds, rural = [], [], []
    for chain in chains:
        known = road_class(chain.subtype)
        if known is not None:
            points.append(chain.points)
            kinds.append(kind_index[known[0]])
            rural.append(known[1])
    del chains
    if not points:
        return Roads.empty()
    start = np.zeros(len(points) + 1, dtype=np.int64)
    np.cumsum([len(p) for p in points], out=start[1:])
    both = np.concatenate(points)
    del points
    lon, lat = both[:, 0], both[:, 1]
    first = start[:-1]  # every road has two points at least (networks.walk_networks)
    box = np.stack(
        [
            np.minimum.reduceat(lat, first),
            np.minimum.reduceat(lon, first),
            np.maximum.reduceat(lat, first),
            np.maximum.reduceat(lon, first),
        ],
        axis=1,
    ).astype(np.float32)
    west, south = math.floor(lon.min()), math.floor(lat.min())
    return Roads(
        (lon - west).astype(np.float32),
        (lat - south).astype(np.float32),
        start,
        np.array(kinds, np.uint8),
        np.array(rural, bool),
        box,
        float(west),
        float(south),
    )


@dataclass(frozen=True)
class Density:
    """The light level of the ground at night, 0 to 255 on a grid of ``step`` degrees whose first
    cell's north-west corner is at ``west``, ``north``."""

    grid: np.ndarray
    west: float
    north: float
    step: float

    def at(self, lon: np.ndarray, lat: np.ndarray) -> np.ndarray:
        """0 to 1 at each point, read between the cells' centres."""
        g = self.grid.astype(np.float64) / 255.0
        c = (lon - self.west) / self.step - 0.5
        r = (self.north - lat) / self.step - 0.5
        c0 = np.clip(np.floor(c).astype(int), 0, g.shape[1] - 2)
        r0 = np.clip(np.floor(r).astype(int), 0, g.shape[0] - 2)
        fc, fr = np.clip(c - c0, 0.0, 1.0), np.clip(r - r0, 0.0, 1.0)
        return (
            g[r0, c0] * (1 - fc) * (1 - fr)
            + g[r0, c0 + 1] * fc * (1 - fr)
            + g[r0 + 1, c0] * (1 - fc) * fr
            + g[r0 + 1, c0 + 1] * fc * fr
        )


@functools.cache
def _village_values() -> np.ndarray:
    return np.random.default_rng(1).random((64, 64))


def village_at(lon: np.ndarray, lat: np.ndarray) -> np.ndarray:
    """Return a random value, 0 to 1, for each point, always the same there."""
    values = _village_values()
    c, r = lon / VILLAGES_DEG, lat / VILLAGES_DEG
    c0, r0 = np.floor(c).astype(int), np.floor(r).astype(int)
    fc, fr = c - c0, r - r0
    fc, fr = fc * fc * (3 - 2 * fc), fr * fr * (3 - 2 * fr)
    a, b, d, e = (values[(r0 + i) % 64, (c0 + j) % 64] for i in (0, 1) for j in (0, 1))
    return (a * (1 - fc) + b * fc) * (1 - fr) + (d * (1 - fc) + e * fc) * fr


def _lit_share(level: np.ndarray, least: np.ndarray) -> np.ndarray:
    """Return the share of lamps lit at a light level, never under ``least``."""
    return least + (1 - least) * np.minimum(level / np.float32(LIT_FULL), np.float32(1.0))


def _pixels(
    x0: int, y0: int, zoom_level: int, side: int, lon, lat
) -> tuple[np.ndarray, np.ndarray]:
    """A texture's pixels of points: the texture is the 16 x 16 tiles from ``x0``, ``y0``."""
    n = 2.0**zoom_level
    x = ((np.asarray(lon) + 180.0) / 360.0 * n - x0) / 16.0 * side
    lat_r = np.radians(np.asarray(lat))
    y = ((1.0 - np.arcsinh(np.tan(lat_r)) / math.pi) / 2.0 * n - y0) / 16.0 * side
    return x, y


def _bounds(x0: int, y0: int, zoom_level: int) -> tuple[float, float, float, float]:
    """South, west, north, east of a texture, in degrees."""
    n = 2.0**zoom_level

    def lat(y: float) -> float:
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))

    return lat(y0 + 16), x0 / n * 360.0 - 180.0, lat(y0), (x0 + 16) / n * 360.0 - 180.0


def with_glow(rgb: np.ndarray, grounds: np.ndarray | None) -> np.ndarray:
    """Return the lights :func:`draw` gives, from 0 to 1, with the glow of ``grounds``."""
    if grounds is None:
        return _keep_tint(rgb.copy())
    return _keep_tint(rgb + grounds[..., None] * GROUNDS.astype(np.float32))


def draw(
    roads: Roads | Sequence[Roads] | Iterable[Road],
    density: Density | None,
    x0: int,
    y0: int,
    zoom_level: int,
    side: int = LIT_SIDE,
    seed: int = 0,
    files: Path | None = None,
) -> tuple[np.ndarray, np.ndarray | None] | None:
    """Return None where there is nothing to light, else the lights of one texture,
    ``(side, side, 3)`` RGB (float32), before :data:`GAIN`, and apart from them its lit car parks
    and pitches, ``(side, side)``, None without any: both for :func:`with_glow`. The same roads,
    place and ``seed`` always give the same image.
    ``roads``: one square's, several squares' (drawn in turn rather than joined, to save memory),
    or :class:`Road` objects. ``files``: the folder of the squares' night files
    (:func:`read_layers`), when ``density`` is their grid."""
    parts: list[Roads]
    if isinstance(roads, Roads):
        parts = [roads]
    else:
        items = list(roads)
        if items and all(isinstance(r, Roads) for r in items):
            parts = [r for r in items if isinstance(r, Roads)]
        else:
            parts = [Roads.of(r for r in items if isinstance(r, Road))]
    shrink = 2 ** max(0, zoom_level - 16)
    inner = max(1, side // shrink)
    lights = _draw(parts, density, x0, y0, zoom_level, inner, seed, files, shrink > 1)
    if lights is None:
        return None
    rgb, lamps, grounds = lights
    if shrink > 1:
        rgb = _zoom_linear(rgb, side)
        rgb += np.repeat(np.repeat(lamps, shrink, axis=0), shrink, axis=1)
        del lamps
        if grounds is not None:
            grounds = _zoom_linear(grounds, side)
    return rgb, grounds


def _keep_tint(rgb: np.ndarray) -> np.ndarray:
    """Return ``rgb`` within 0 and 1, changed in place."""
    peak = np.maximum(np.maximum(rgb[..., 0], rgb[..., 1]), rgb[..., 2])
    over = peak > 1.0
    rgb[over] /= peak[over][:, None]
    return np.maximum(rgb, np.float32(0.0), out=rgb)


def _draw(
    parts: list[Roads], density, x0, y0, zoom_level, side, seed, files, lamps_apart
) -> tuple[np.ndarray, np.ndarray | None, np.ndarray | None] | None:
    """Return None where there is nothing to light, else the lights of :func:`draw` at ``side``,
    its lamps apart when ``lamps_apart`` (else None), and its lit grounds."""
    s, w, n, e = _bounds(x0, y0, zoom_level)
    m_per_px = _m_per_px(y0, zoom_level, side)
    ref = m_per_px * side / LIT_SIDE * 2.0 ** (zoom_level - 16)
    k = max(1, round(m_per_px / ref))
    halo_k = np.float32(LAMP_PIXEL / k**2)
    margin = 0.01
    box = (s - margin, w - margin, n + margin, e + margin)
    dens = None if density is None else _field(density.at, x0, y0, zoom_level, side)
    grounds = None
    if files is not None:
        grounds = _lit_grounds(files, (x0, y0, zoom_level, side), dens, m_per_px)
    if grounds is None and not any(len(part.near(*box)) for part in parts):
        return None  # the sea or a forest, for instance
    rng = np.random.default_rng(seed)
    layers = read_layers(files, x0, y0, zoom_level, side, ("led",)) if files is not None else {}
    core, country = Image.new("F", (side, side), 0.0), Image.new("1", (side, side))
    sodium = np.zeros((side, side), dtype=np.float32)
    white = np.zeros((side, side), dtype=np.float32)
    least = None
    if dens is not None:
        low, high = (np.float32(v) for v in LIT_SHARE_MIN)
        least = low + (high - low) * _field(village_at, x0, y0, zoom_level, side)
    _roads_and_lamps(
        parts, box, (x0, y0, zoom_level, side), m_per_px, ref, rng, dens, least,
        ImageDraw.Draw(core), ImageDraw.Draw(country), (sodium, white), layers.get("led"),
    )  # fmt: skip
    sigma = max(1.5, 12.0 / m_per_px)
    a, b, c = (np.float32(v) for v in WEIGHTS)
    # worked in place, a few arrays at a time, to keep the process's memory low
    core_a = np.asarray(core, dtype=np.float32)
    if dens is not None:
        core_a = core_a * _lit_share(dens, np.where(np.asarray(country), np.float32(0), least))
    del core, country, least
    tmp = core_a * np.float32(0.5)
    tmp += sodium * halo_k
    warm = _blur(tmp, sigma)
    warm *= c
    np.multiply(core_a, a, out=tmp)
    warm += tmp
    del core_a, tmp
    cool = _blur(white * halo_k, sigma)
    cool *= c
    sodium = _lamp_pixels(sodium, k)
    sodium *= b
    white = _lamp_pixels(white, k)
    white *= b
    if not lamps_apart:
        warm += sodium
        cool += white
        del sodium, white
    if files is not None:
        for light in (warm, cool, grounds) + ((sodium, white) if lamps_apart else ()):
            if light is not None:
                light *= np.float32(FILE_GAIN)
    del layers, dens
    rgb = _coloured(warm, cool)
    del warm, cool
    return rgb, _coloured(sodium, white) if lamps_apart else None, grounds


def _coloured(sodium: np.ndarray, white: np.ndarray) -> np.ndarray:
    """The RGB of the sodium and white lights."""
    rgb = np.empty((*sodium.shape, 3), dtype=np.float32)
    for ch in range(3):
        np.multiply(sodium, np.float32(SODIUM[ch]), out=rgb[..., ch])
        rgb[..., ch] += white * np.float32(WHITE[ch])
    return rgb


FILE_GAIN = 1.45
"""How much brighter the lights are drawn where a square has a night file."""

LOT_STRENGTH = 0.59
"""How bright lit grounds are drawn."""

LOT_SOFT_M = 7.5
"""How soft the edges of lit grounds are, in metres."""

LOT_SHADE = 0.88
"""How dark the middle of wide lit grounds is, out of 1."""

LOT_SHADE_M = 45.0
"""How gradually wide lit grounds darken towards their middle, in metres."""

LOT_LEVEL_MIN = 0.12
"""The light level, out of 1, from which grounds are lit."""

LED_SPREAD = 0.8
"""How much a square's own mix of lamps counts, out of 1."""

GROUNDS = np.array([0.96, 0.896, 0.79])
"""The colour of lit grounds."""

LAMP_PIXEL = 4.0
"""The weight of a lamp in the glow."""

LAYERS = ("lots", "led")
"""A square's night layers, each ``<name>.layer`` in its folder of night files."""

LAYER_CHUNKS = 96
"""Chunks of the layers kept decoded in a night process."""


def srgb_to_linear(v: np.ndarray) -> np.ndarray:
    """The linear light of sRGB values from 0 to 1."""
    return np.where(v <= 0.04045, v / 12.92, ((v + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(light: np.ndarray) -> np.ndarray:
    """The sRGB values, from 0 to 1, of linear light."""
    return np.where(light <= 0.0031308, light * 12.92, np.power(light, 1 / 2.4) * 1.055 - 0.055)


def square_folder(files: Path, lat: int, lon: int) -> Path:
    """The folder of one square's night file in ``files``."""
    from .geo import tile_name

    return files / tile_name(lat, lon)


def read_layers(
    files: Path,
    x0: int,
    y0: int,
    zoom_level: int,
    side: int,
    names: Sequence[str] = LAYERS,
    edge: int = 0,
) -> dict[str, np.ndarray]:
    """Return the texture's layers from the night files of the squares it covers
    (:func:`square_folder`), each ``(side, side)`` from 0 to 1. A layer no square has is left out.
    ``edge``: that many pixels more on
    each side, past the texture."""
    z = 2.0**zoom_level
    t = (np.arange(-edge, side + edge, dtype=np.float64) + 0.5) * 16 / side
    lon = (x0 + t) / z * 360.0 - 180.0
    lat = np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * (y0 + t) / z))))
    out: dict[str, np.ndarray] = {}
    for sq_lat in range(math.floor(lat.min()), math.floor(lat.max()) + 1):
        for sq_lon in range(math.floor(lon.min()), math.floor(lon.max()) + 1):
            folder = square_folder(files, sq_lat, sq_lon)
            for name in names:
                path = folder / f"{name}.layer"
                head = _head(path)
                if head is None:
                    continue
                rows = np.floor((sq_lat + 1 - lat) * head.height).astype(np.int64)
                cols = np.floor((lon - sq_lon) * head.width).astype(np.int64)
                # rows and columns only grow, so those inside the square are one slice
                top, bottom = np.searchsorted(rows, (0, head.height))
                left, right = np.searchsorted(cols, (0, head.width))
                if top == bottom or left == right:
                    continue
                rows, cols = rows[top:bottom], cols[left:right]
                r0, c0 = int(rows[0]), int(cols[0])
                block = _window(path, head, r0, int(rows[-1]) + 1, c0, int(cols[-1]) + 1)
                empty = WHITE_SHARE if name == "led" else 0.0
                layer = out.setdefault(name, np.full((len(t), len(t)), empty, np.float32))
                picked = block.take(rows - r0, axis=0).take(cols - c0, axis=1)
                np.divide(picked, np.float32(255), out=layer[top:bottom, left:right])
    return out


LARGE_LOT_M = 100.0
"""The width of a large car park or pitch, in metres."""


def large_lots(files: Path | None, x0: int, y0: int, zoom_level: int) -> bool:
    """Whether a texture holds a car park or a pitch :data:`LARGE_LOT_M` wide, or part of one."""
    if files is None:
        return False
    side = 512
    m_per_px = _m_per_px(y0, zoom_level, side)
    edge = math.ceil(LARGE_LOT_M / m_per_px)
    inside = read_layers(files, x0, y0, zoom_level, side, ("lots",), edge).get("lots")
    if inside is None or not inside.any():
        return False
    inside = inside > 0
    steps = int(LARGE_LOT_M / 2 / m_per_px)
    for _ in range(steps):
        within = inside.copy()
        within[1:] &= inside[:-1]
        within[:-1] &= inside[1:]
        within[:, 1:] &= inside[:, :-1]
        within[:, :-1] &= inside[:, 1:]
        inside = within
    past = edge - steps
    return bool(inside[past : len(inside) - past, past : len(inside) - past].any())


class _Head(NamedTuple):
    width: int
    height: int
    chunk: int
    offsets: np.ndarray  # where each chunk starts, from ``start``, and where the last ends
    start: int
    stamp: tuple  # the file's, so that a file replaced is read again


def _head(path: Path) -> _Head | None:
    """Return a layer's header, read again only when the file changes; None without a layer."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return _read_head(str(path), (st.st_mtime_ns, st.st_size, st.st_ino))


@functools.lru_cache(maxsize=256)
def _read_head(path: str, stamp: tuple) -> _Head | None:
    with open(path, "rb") as f:
        top = f.read(20)
        if len(top) < 20 or top[:4] != b"OSXN":
            return None
        w, h, chunk, bits = (int(v) for v in np.frombuffer(top, "<i4", 4, 4))
        if bits != 8:
            return None
        n = -(-w // chunk) * -(-h // chunk)
        offsets = np.frombuffer(f.read(8 * (n + 1)), "<u8")
    if len(offsets) != n + 1:
        return None
    return _Head(w, h, chunk, offsets, 20 + 8 * (n + 1), stamp)


def _window(path: Path, head: _Head, r0: int, r1: int, c0: int, c1: int) -> np.ndarray:
    """Return rows ``r0`` to ``r1`` and columns ``c0`` to ``c1`` of a layer, 0 to 255."""
    chunk = head.chunk
    out = np.zeros((r1 - r0, c1 - c0), np.uint8)
    per_row = -(-head.width // chunk)
    for cr in range(r0 // chunk, (r1 - 1) // chunk + 1):
        for cc in range(c0 // chunk, (c1 - 1) // chunk + 1):
            block = _chunk(str(path), head.stamp, cr * per_row + cc)
            if block is None:
                continue
            top, left = cr * chunk, cc * chunk
            a, b = max(r0, top), min(r1, top + chunk)
            c, d = max(c0, left), min(c1, left + chunk)
            out[a - r0 : b - r0, c - c0 : d - c0] = block[a - top : b - top, c - left : d - left]
    return out


@functools.lru_cache(maxsize=LAYER_CHUNKS)
def _chunk(path: str, stamp: tuple, index: int) -> np.ndarray | None:
    """Return one chunk of a layer decoded, 0 to 255; None for an empty one."""
    import zstandard

    head = _read_head(path, stamp)
    start, end = int(head.offsets[index]), int(head.offsets[index + 1])
    if end <= start:
        return None
    with open(path, "rb") as f:
        f.seek(head.start + start)
        raw = zstandard.ZstdDecompressor().decompress(f.read(end - start))
    a = np.frombuffer(raw, np.uint8)
    return a.reshape(head.chunk, head.chunk)


def _lamp_pixels(lamps: np.ndarray, k: int) -> np.ndarray:
    """Return ``lamps`` at the scale ``k``, changed in place."""
    if k > 1:
        at = lamps.nonzero()
        lamps[at] = linear_to_srgb(srgb_to_linear(lamps[at]) / k**2)
    return lamps


def _lit_grounds(files: Path, place, dens, m_per_px: float) -> np.ndarray | None:
    """Return the lit grounds of the texture at ``place``, or None if there are none."""
    edge = math.ceil(4 * LOT_SHADE_M / m_per_px)
    lots = read_layers(files, *place, ("lots",), edge).get("lots")
    if lots is None or not lots.any():
        return None
    level = dens if dens is not None else np.float32(0.5)
    lit_here = level >= np.float32(LOT_LEVEL_MIN)
    soft = _blur(lots, max(0.5, LOT_SOFT_M / m_per_px))
    soft *= 1 - np.float32(LOT_SHADE) * _blur(lots, max(1.0, LOT_SHADE_M / m_per_px))
    soft = soft[edge:-edge, edge:-edge]
    lit = soft * (np.float32(0.35) + np.float32(0.6) * level) * lit_here * np.float32(LOT_STRENGTH)
    return lit.astype(np.float32) if lit.any() else None


def _roads_and_lamps(
    parts, box, where, m_per_px, ref, rng, dens, least, draw_core, draw_country, lamps, share
):
    """Draw every road of the texture at once: their lines into ``draw_core``, which of them are
    country roads into ``draw_country``, their lamps into ``lamps`` (sodium, white)."""
    x0, y0, zoom_level, side = where
    sodium, white = lamps
    lon_parts, lat_parts, kinds, rurals, lengths = [], [], [], [], []
    for part in parts:
        idx = part.near(*box)
        if not len(idx):
            continue
        first, after = part.start[idx], part.start[idx + 1]
        n = after - first
        at = np.repeat(first - np.cumsum(n) + n, n) + np.arange(int(n.sum()))
        lon_parts.append(part.lon[at].astype(np.float64) + part.west)
        lat_parts.append(part.lat[at].astype(np.float64) + part.south)
        kinds.append(part.kind[idx])
        rurals.append(part.rural[idx])
        lengths.append(n)
    if not kinds:
        return
    kind = np.concatenate(kinds).astype(np.intp)
    rural = np.concatenate(rurals)
    count = np.concatenate(lengths).astype(np.int64)
    px, py = _pixels(x0, y0, zoom_level, side, np.concatenate(lon_parts), np.concatenate(lat_parts))
    begin = np.concatenate(([0], np.cumsum(count)[:-1]))
    end = begin + count
    table = np.array([ROADS[k] for k in KINDS])  # width, brightness, spacing by class
    width_m, bright, spacing_m = table[kind, 0], table[kind, 1].copy(), table[kind, 2].copy()
    country = rural | np.isin(kind, [KINDS.index(k) for k in HIGHWAYS])
    bright[rural] *= RURAL[0]
    spacing_m[rural] *= RURAL[1]
    # each line drawn with Pillow
    flat = np.empty(2 * len(px))
    flat[0::2], flat[1::2] = px, py
    coords = flat.tolist()
    width_k = np.array([_width_k(ROADS[k][0], m_per_px, ref) for k in KINDS])  # by class
    core_fill = (bright * width_k[kind]).tolist()
    core_width = np.maximum(1, np.round(width_m / m_per_px)).astype(int).tolist()
    in_country = country.tolist()
    for r, (b, e) in enumerate(zip(begin.tolist(), end.tolist(), strict=True)):
        line, width = coords[2 * b : 2 * e], core_width[r]
        draw_core.line(line, fill=core_fill[r], width=width)
        draw_country.line(line, fill=in_country[r], width=width)
    step = np.hypot(np.diff(px), np.diff(py))
    step[begin[1:] - 1] = 0.0  # no step from one road to the next
    along = np.concatenate(([0.0], np.cumsum(step)))
    start, length = along[begin], along[end - 1] - along[begin]
    spacing = spacing_m / m_per_px
    offset = rng.uniform(0.0, spacing)
    lamps_per = np.where(length > offset, np.ceil((length - offset) / spacing), 0).astype(np.int64)
    road = np.repeat(np.arange(len(kind)), lamps_per)
    nth = np.arange(len(road)) - np.repeat(np.cumsum(lamps_per) - lamps_per, lamps_per)
    g = start[road] + offset[road] + nth * spacing[road]
    seg = np.clip(np.searchsorted(along, g, side="right") - 1, begin[road], end[road] - 2)
    seg_len = np.where(step[seg] > 0, step[seg], 1.0)
    t = (g - along[seg]) / seg_len
    ix = (px[seg] + t * (px[seg + 1] - px[seg])).astype(int)
    iy = (py[seg] + t * (py[seg + 1] - py[seg])).astype(int)
    lit = rng.random(len(road)) > LAMPS_OUT
    level = bright[road] * rng.uniform(0.35, 0.8, len(road))
    keep = lit & (ix >= 0) & (ix < side) & (iy >= 0) & (iy < side)
    ix, iy, level, road = ix[keep], iy[keep], level[keep], road[keep]
    if dens is not None:
        here = dens[iy, ix]
        low = np.where(country[road], np.float32(0), least[iy, ix])
        on = rng.random(len(ix)) < _lit_share(here, low)
        ix, iy, road = ix[on], iy[on], road[on]
        level = level[on] * (LAMP_COUNTRY + (2 * (1 - LAMP_COUNTRY)) * here[on])
    road_share = np.full(len(kind), WHITE_SHARE)
    if share is not None and len(road):
        first_road, first = np.unique(road, return_index=True)
        here = share[iy[first], ix[first]]
        road_share[first_road] = WHITE_SHARE + LED_SPREAD * (here - WHITE_SHARE)
    whites = (rng.random(len(kind)) < road_share)[road]
    level = level.astype(np.float32)
    np.maximum.at(white, (iy[whites], ix[whites]), level[whites])
    np.maximum.at(sodium, (iy[~whites], ix[~whites]), level[~whites])


def _width_k(width_m: float, m_per_px: float, ref: float) -> float:
    """Return the weight of a line ``width_m`` wide drawn at ``m_per_px``."""
    if m_per_px <= ref * 1.01:
        return 1.0
    there = max(1, round(width_m / ref)) * ref
    here = max(1, round(width_m / m_per_px)) * m_per_px
    return there / here


def _blur(a: np.ndarray, sigma: float) -> np.ndarray:
    """Blur ``a`` (2-D float32) as scipy.ndimage.gaussian_filter does, mirrored border and a kernel
    of 4 sigmas each side, without loading scipy."""
    if not a.any():
        return a
    radius = int(4.0 * sigma + 0.5)
    x = np.arange(-radius, radius + 1, dtype=np.float64)
    k = np.exp(-0.5 * (x / sigma) ** 2)
    k = (k / k.sum()).astype(np.float32)
    rows, cols = a.shape
    p = np.pad(a, ((radius, radius), (0, 0)), mode="symmetric")
    out = p[radius : radius + rows] * k[radius]
    tmp = np.empty_like(out)
    for i in range(1, radius + 1):
        np.add(p[radius - i : radius - i + rows], p[radius + i : radius + i + rows], out=tmp)
        tmp *= k[radius + i]
        out += tmp
    p = np.pad(out, ((0, 0), (radius, radius)), mode="symmetric")
    out = p[:, radius : radius + cols] * k[radius]
    for i in range(1, radius + 1):
        np.add(p[:, radius - i : radius - i + cols], p[:, radius + i : radius + i + cols], out=tmp)
        tmp *= k[radius + i]
        out += tmp
    return out


def _zoom_linear(a: np.ndarray, side: int) -> np.ndarray:
    """``a`` (n x n, or n x n x channels) enlarged to ``side`` as scipy.ndimage.zoom(order=1) does,
    within 1e-6: its corners on the corners, linear between."""
    n = a.shape[0]
    pos = np.arange(side, dtype=np.float64) * ((n - 1) / (side - 1))
    i0 = np.minimum(pos.astype(np.int64), n - 2)
    f = (pos - i0).astype(np.float32)
    g = (1 - f).astype(np.float32)
    shape = (side, 1) + (1,) * (a.ndim - 2)
    rows = a[i0] * g.reshape(shape) + a[i0 + 1] * f.reshape(shape)
    shape = (1, side) + (1,) * (a.ndim - 2)
    return rows[:, i0] * g.reshape(shape) + rows[:, i0 + 1] * f.reshape(shape)


def _field(at: Callable, x0: int, y0: int, zoom_level: int, side: int) -> np.ndarray:
    """Return the value of ``at``, 0 to 1, at each pixel."""
    n = min(side, DENSITY_SAMPLES)
    # the pixels sampled are those zoom keeps: the first, the last and evenly between
    u = np.linspace(0.0, side - 1.0, n) + 0.5
    nn = 2.0**zoom_level
    lon = (x0 + u / side * 16.0) / nn * 360.0 - 180.0
    lat = np.degrees(np.arctan(np.sinh(math.pi * (1 - 2 * (y0 + u / side * 16.0) / nn))))
    lons, lats = np.meshgrid(lon, lat)
    small = np.clip(at(lons, lats), 0.0, 1.0).astype(np.float32)
    return small if n == side else _zoom_linear(small, side)


def night_rgb(lights: np.ndarray, gain: float = GAIN) -> np.ndarray:
    """Return the night texture's top level, RGB uint8: ``gain`` of the lights (:data:`LIGHTS`),
    what is fainter than :data:`FLOOR` black. Worked in place to save memory: ``lights`` is used
    up."""
    lights *= np.float32(_STEPS - 1)
    lights += np.float32(0.5)
    return _floored(_shown(gain)[lights.astype(np.uint16)])


_STEPS = 4096
"""How many steps of light :func:`_shown` and :func:`_to_srgb` tell apart. Fewer would be wrong."""


@functools.lru_cache(maxsize=4)
def _shown(gain: float) -> np.ndarray:
    """Return the stored value of each step of light, dimmed to ``gain``."""
    light = srgb_to_linear(np.arange(_STEPS, dtype=np.float32) / (_STEPS - 1))
    return from_linear(light * gain, "srgb")


def warm_bc1(blocks: bytes) -> bytes:
    """Return BC1 blocks with the colours of the lights kept."""
    a = np.frombuffer(blocks, dtype=np.uint8).reshape(-1, 8).copy()
    ends = []
    for at in (0, 2):
        c = a[:, at].astype(np.uint32) | (a[:, at + 1].astype(np.uint32) << 8)
        r5, g6, b5 = c >> 11, (c >> 5) & 63, c & 31
        b5 = np.minimum(b5, r5)
        g6 = np.minimum(g6, (b5 + 3 * r5) * 63 // 124)
        c = (r5 << 11) | (g6 << 5) | b5
        a[:, at], a[:, at + 1] = (c & 255).astype(np.uint8), (c >> 8).astype(np.uint8)
        ends.append(c)
    c0, c1 = ends
    idx = a[:, 4:8].copy().view("<u4").ravel()
    swap = c0 < c1
    if swap.any():
        a[swap, 0:2], a[swap, 2:4] = a[swap, 2:4].copy(), a[swap, 0:2].copy()
        idx[swap] ^= np.uint32(0x55555555)
    idx[c0 == c1] = 0
    a[:, 4:8] = idx.view(np.uint8).reshape(-1, 4)
    return a.tobytes()


def lit_levels(rgb: np.ndarray) -> list[np.ndarray]:
    """Return ``rgb`` (square, power-of-two side, uint8) and its smaller levels."""
    if rgb.ndim != 3 or rgb.shape[0] != rgb.shape[1]:
        raise ValueError(f"lit_levels needs a square RGB image, got {rgb.shape}")
    if not rgb.any():  # black at every level
        side = len(rgb)
        return [np.zeros((side >> n, side >> n, 3), np.uint8) for n in range(side.bit_length())]
    return [rgb, *(_floored(level) for level in mip_chain(rgb, mode="srgb")[1:])]


MATCH_CELLS = 32
"""The cells a side of :func:`matched`."""


def matched(rgb: np.ndarray, half: np.ndarray) -> np.ndarray:
    """Return ``rgb`` (a level, uint8) matched to ``half``, the level below."""
    if not rgb.any():
        return rgb
    want = _light_by_place(half)
    for _ in range(2):
        ratio = np.clip(want / np.maximum(_light_by_place(rgb), 1e-6), 0.5, 2.0)
        light = to_linear_lut("srgb")[rgb] * _zoom_linear(ratio.astype(np.float32), rgb.shape[0])
        rgb = _floored(_to_srgb(light))
    return rgb


def doubled(rgb: np.ndarray) -> np.ndarray:
    """Return a level (uint8) at twice its side."""
    side = 2 * rgb.shape[0]
    out = np.empty((side, side, rgb.shape[2]), dtype=np.uint8)
    for ch in range(rgb.shape[2]):  # a channel at a time, to save memory
        light = Image.fromarray(to_linear_lut("srgb")[rgb[..., ch]])
        wide = np.asarray(light.resize((side, side), Image.Resampling.BILINEAR))
        out[..., ch] = _to_srgb(wide)
    return _floored(out)


@functools.cache
def _srgb_steps() -> tuple[np.ndarray, np.ndarray]:
    """Return the stored value at each step of light, and for each value the first light stored as
    the next one."""
    low, high = np.zeros(255, np.uint32), np.full(255, np.float32(1).view(np.uint32))
    while (high - low > 1).any():  # bisect on the bits, which sort as the floats do
        mid = (low + high) // 2
        reached = from_linear(mid.view(np.float32), "srgb") >= np.arange(1, 256)
        low, high = np.where(reached, low, mid), np.where(reached, mid, high)
    following = np.append(high.view(np.float32), np.float32(np.inf))
    steps = np.arange(_STEPS + 1, dtype=np.float32) / _STEPS
    return np.searchsorted(following, steps, side="right").astype(np.uint8), following


def _to_srgb(light: np.ndarray) -> np.ndarray:
    """Return ``from_linear(light, "srgb")`` for float32 light, faster because read from a table."""
    values, following = _srgb_steps()
    light = np.minimum(light, np.float32(1))
    stored = values[(light * np.float32(_STEPS)).astype(np.uint16)]
    stored += light >= following[stored]  # a step holds two values at most
    return stored


def _light_by_place(rgb: np.ndarray) -> np.ndarray:
    """Return a level's light for :func:`matched`."""
    light = to_linear_lut("srgb")[rgb]
    while light.shape[0] > MATCH_CELLS:
        light = box_down_float(light)
    return np.stack([_blur(light[..., ch], 1.0) for ch in range(light.shape[2])], axis=-1)


def _floored(rgb: np.ndarray) -> np.ndarray:
    """``rgb`` (uint8), in place, what is fainter than :data:`FLOOR` black."""
    peak = np.maximum(np.maximum(rgb[..., 0], rgb[..., 1]), rgb[..., 2])
    rgb *= (peak >= FLOOR)[..., None]  # faster than writing through a mask
    return rgb


def seed_of(x0: int, y0: int) -> int:
    """The same lamps for a texture at every build."""
    return (x0 * 73856093) ^ (y0 * 19349663)
