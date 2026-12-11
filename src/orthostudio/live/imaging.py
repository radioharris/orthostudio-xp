# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Pixels: decoding imagery pieces, the smaller levels, BC1 blocks.

Pillow decodes the pieces, a small library of Live's own (``native/levels``) makes each smaller
level as the average of four texels in linear light (averaging the stored, gamma-encoded values
darkens the distance), and Intel's ISPC texture compressor (``ispc_texcomp``) encodes BC1. Every
block leaves in BC1's four-colour mode: a block whose first endpoint is not the larger is in
three-colour mode, where index 3 is black.

The library computes the very values numpy did before it, to the bit, nine times faster: 16 ms
instead of 148 for a 4096 px texture's levels, on one core of an Apple Silicon Mac (2026-12-10).
"""

from __future__ import annotations

import ctypes
import functools
import io

import numpy as np

from orthostudio.programs import native_library

PIECE = 256
GAMMA = 2.2


def decode_piece(body: bytes) -> np.ndarray:
    """A 256 x 256 imagery piece (JPEG or PNG) as RGB uint8; ValueError if it is not one."""
    from PIL import Image

    with Image.open(io.BytesIO(body)) as im:
        if im.size != (PIECE, PIECE):
            raise ValueError(f"piece is {im.size[0]}x{im.size[1]}, not {PIECE}x{PIECE}")
        return np.asarray(im.convert("RGB"))


_TO_LINEAR = ((np.arange(256, dtype=np.float32) / 255.0) ** GAMMA).astype(np.float32)


STRIP = 512  # rows of a level encoded at a time (a multiple of 4: BC1's blocks are four rows)
RUN_BITS = 15  # a float32's low bits a run of the way back's table shares (``_way_back``)


def _stored(lin: np.ndarray) -> np.ndarray:
    """Values in linear light back to stored values, uint8: what the library's table
    (:func:`_way_back`) is made from, so that it gives these values."""
    return np.clip(np.round(255.0 * np.power(lin, 1.0 / GAMMA)), 0, 255).astype(np.uint8)


BUILD_LEVELS = (
    "cmake -S native/levels -B native/levels/build -DCMAKE_BUILD_TYPE=Release, then cmake --build "
    "native/levels/build --config Release"
)
"""How a checkout builds the levels library; an installer ships it."""


@functools.cache
def _levels() -> ctypes.CDLL:
    """Live's levels library (``native/levels``), loaded once in a process; RuntimeError saying
    what to do where it is missing or cannot be loaded, as a build for another machine cannot
    (Windows on ARM runs the installer's Python and library alike as x64)."""
    path = native_library("osxp_levels", "levels")
    if path is None:
        raise RuntimeError(
            "Live's levels library is missing: install OrthoStudio XP again, or from a checkout "
            f"build it ({BUILD_LEVELS})"
        )
    try:
        lib = ctypes.CDLL(str(path))
    except OSError as exc:
        raise RuntimeError(
            f"Live's levels library {path} cannot be loaded ({exc}): install OrthoStudio XP "
            f"again, or from a checkout build it again on this computer ({BUILD_LEVELS})"
        ) from exc
    p, i, n = ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t
    lib.osxp_levels_first.argtypes = [p, i, i, p, p]
    lib.osxp_levels_next.argtypes = [p, i, i, p]
    lib.osxp_levels_stored.argtypes = [p, n, p, p, i, p]
    for f in (lib.osxp_levels_first, lib.osxp_levels_next, lib.osxp_levels_stored):
        f.restype = None
    return lib


def check_levels() -> None:
    """The levels library there and loaded, else RuntimeError (:func:`_levels`): checked at a
    start (``orthostudio.live.session.prepare``), which refuses rather than build no texture."""
    _levels()


@functools.cache
def _way_back() -> tuple[np.ndarray, np.ndarray]:
    """The library's table back to stored values, made from :func:`_stored` itself: ``start``,
    the value at the first float of each run of floats sharing all but their :data:`RUN_BITS` low
    bits, and ``following``, the first float of each value's successor (``inf`` after 255). A run
    never holds two of them: between two values the light grows by 0.86 % at least, and a run
    spans 0.39 %. A level's light is 0 to 1: no negative float, no NaN."""
    ks = np.arange(256)
    lo = np.zeros(256, dtype=np.uint32)
    hi = np.full(256, np.float32(1.0).view(np.uint32), dtype=np.uint32)
    for _ in range(32):  # the first float giving each value, by halves over the floats' bits
        mid = lo + (hi - lo) // 2
        reached = _stored(mid.view(np.float32)) >= ks
        hi = np.where(reached, mid, hi)
        lo = np.where(reached, lo, mid + 1)
    first = hi.view(np.float32)
    runs = (np.arange(1 << (32 - RUN_BITS), dtype=np.uint32) << RUN_BITS).view(np.float32)
    start = (np.searchsorted(first, runs, side="right") - 1).clip(0, 255).astype(np.uint8)
    following = np.append(first[1:], np.float32(np.inf)).astype(np.float32)
    return start, following


def mip_chain(rgb: np.ndarray) -> list[np.ndarray]:
    """``rgb`` (square, power-of-two side, uint8) and every smaller level down to 1 x 1, by the
    library (``native/levels``). The first smaller level is read from the stored texels
    themselves: no copy of the whole texture in linear light (an 8192 px texture's encoding held 2
    GB at once, and a user's Mac, out of memory, froze X-Plane, 2026-09-28)."""
    side = rgb.shape[0]
    if side < 1 or rgb.shape[1] != side or side & (side - 1):
        raise ValueError(f"mip_chain needs a square power-of-two image, got {rgb.shape[1]}x{side}")
    out = [rgb]
    if side == 1:
        return out
    lib = _levels()
    start, following = _way_back()
    texels = np.ascontiguousarray(rgb, dtype=np.uint8)
    channels = texels.shape[2]
    lin = np.empty((side // 2, side // 2, channels), dtype=np.float32)
    lib.osxp_levels_first(
        texels.ctypes.data, side, channels, _TO_LINEAR.ctypes.data, lin.ctypes.data
    )
    while True:
        level = np.empty(lin.shape, dtype=np.uint8)
        lib.osxp_levels_stored(
            lin.ctypes.data,
            lin.size,
            start.ctypes.data,
            following.ctypes.data,
            RUN_BITS,
            level.ctypes.data,
        )
        out.append(level)
        if lin.shape[0] == 1:
            return out
        below = np.empty((lin.shape[0] // 2, lin.shape[0] // 2, channels), dtype=np.float32)
        lib.osxp_levels_next(lin.ctypes.data, lin.shape[0], channels, below.ctypes.data)
        lin = below


def expand_565(c: np.ndarray) -> np.ndarray:
    """Packed 5:6:5 colours (uint16, shape n) as (n, 3) RGB uint8, by bit replication as a GPU
    reads them."""
    r5 = (c >> 11) & 0x1F
    g6 = (c >> 5) & 0x3F
    b5 = c & 0x1F
    rgb = np.stack([(r5 << 3) | (r5 >> 2), (g6 << 2) | (g6 >> 4), (b5 << 3) | (b5 >> 2)], axis=-1)
    return rgb.astype(np.uint8)


def four_colour(blocks: bytes) -> bytes:
    """Put every BC1 block in four-colour mode (first endpoint larger), keeping its colours.

    Equal endpoints: all texels are that colour, index 0 everywhere. First endpoint smaller: swap
    them; indices 0 and 1 swap too, and 2 (their midpoint in three-colour mode) and 3 (black, never
    meant for an opaque texture) become 2, the colour nearest the midpoint.
    """
    a = np.frombuffer(blocks, dtype=np.uint8).reshape(-1, 8).copy()
    c0 = a[:, 0].astype(np.uint16) | (a[:, 1].astype(np.uint16) << 8)
    c1 = a[:, 2].astype(np.uint16) | (a[:, 3].astype(np.uint16) << 8)
    idx = a[:, 4:8].copy().view("<u4").ravel()
    flat = c0 == c1
    idx[flat] = 0
    three = c0 < c1
    if three.any():
        a[three, 0:2], a[three, 2:4] = a[three, 2:4].copy(), a[three, 0:2].copy()
        old = idx[three]
        new = np.zeros_like(old)
        remap = np.array([1, 0, 2, 2], dtype=np.uint32)
        for texel in range(16):
            shift = np.uint32(2 * texel)
            new |= remap[(old >> shift) & np.uint32(3)] << shift
        idx[three] = new
    a[:, 4:8] = idx.view(np.uint8).reshape(-1, 4)
    return a.tobytes()


def encode_bc1(rgb: np.ndarray) -> bytes:
    """BC1 blocks of an RGB level (sides under 4 are padded, as the format wants 4 x 4 blocks),
    :data:`STRIP` rows at a time: BC1's blocks are independent, so the very same blocks in the
    same order, without the level's whole RGBA copy nor the four-colour pass's copies of it."""
    return b"".join(_encode_band(rgb[y : y + STRIP]) for y in range(0, rgb.shape[0], STRIP))


def _encode_band(rgb: np.ndarray) -> bytes:
    """BC1 blocks of ``rgb``, rows padded to a multiple of 4 as columns are."""
    import ispc_texcomp

    h, w = rgb.shape[:2]
    ph, pw = max(4, (h + 3) // 4 * 4), max(4, (w + 3) // 4 * 4)
    rgba = np.empty((ph, pw, 4), dtype=np.uint8)
    rgba[:h, :w, :3] = rgb
    rgba[:h, :w, 3] = 255
    if (ph, pw) != (h, w):  # edge-replicate into the padding
        rgba[h:, :w] = rgba[h - 1 : h, :w]
        rgba[:, w:] = rgba[:, w - 1 : w]
    size = (ph // 4) * (pw // 4) * 8
    # ispc_texcomp 1.0.1 returns width x height bytes for BC1: the blocks, then as much again unused
    blocks = ispc_texcomp.compress_blocks_bc1(ispc_texcomp.RGBASurface(rgba, pw, ph))[:size]
    return four_colour(blocks)


def encode_levels(rgb: np.ndarray) -> list[bytes]:
    """BC1 blocks of ``rgb`` and of every smaller level down to 1 x 1."""
    return [encode_bc1(level) for level in mip_chain(rgb)]
