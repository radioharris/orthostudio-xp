# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Where a night texture of Live may hold a light, known before it is drawn.

Elsewhere, over the sea or a forest, the land's terrain files name no night texture and none is
made."""

from __future__ import annotations

import functools
import gzip
import zlib
from pathlib import Path

import numpy as np

from .geo import parse_texture_name

NIGHT_MAP = Path(__file__).with_name("nightmap.gz")
"""One bit for each texture of the world at :data:`ZOOM`, row by row from the north-west: 1 where
its night texture may hold a light."""

ZOOM = 16
"""The zoom of the map's textures."""

SIDE = 4096
"""The textures in a row of the map, and in a column."""


@functools.cache
def read_map() -> np.ndarray | None:
    """Return the map, read once and kept in memory; None if it is missing or damaged."""
    try:
        bits = np.frombuffer(gzip.decompress(NIGHT_MAP.read_bytes()), np.uint8)
    except (OSError, EOFError, zlib.error):
        return None
    return bits.reshape(SIDE, SIDE // 8) if len(bits) == SIDE * SIDE // 8 else None


@functools.lru_cache(maxsize=1 << 16)
def may_hold_light(name: str) -> bool:
    """Return whether the night texture of ``name`` may hold a light. True when in doubt, so that
    no town is left dark."""
    bits, tex = read_map(), parse_texture_name(name)
    if bits is None or tex is None:
        return True
    finer, wider = max(0, tex.zoom - ZOOM), max(0, ZOOM - tex.zoom)
    # a texture is 16 tiles wide
    row, col = ((tile // 16 >> finer) << wider for tile in (tex.y, tex.x))
    span = 1 << wider  # the map's textures this one covers, in a row
    return bool(np.unpackbits(bits[row : row + span], axis=1)[:, col : col + span].any())
