# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Where imagery pieces come from: OrthoStudio XP's imagery sources, for 256 x 256 web-mercator
pieces.

The sources are OrthoStudio XP's own (:mod:`orthostudio.imagery.providers`): the registry it ships,
Bing Maps first, and the sources a user added in its Plan (``sources.toml``), with their URL
grammar, their answers for "no imagery here" and their limits. Between the two come Live's own
(``registry.toml`` here, in the same grammar): sources AutoOrtho offers that OrthoStudio XP does
not ship. Live adds three things a stream needs:

- **Bing Maps beyond a country's source.** A source that covers one country (Spain's PNOA, the
  Netherlands' PDOK...) has nothing past its border, and a flight crosses borders: a texture
  without imagery would stay the neutral colour, green-grey. Outside the source's bounds, and
  wherever it answers "no imagery", the piece is Bing's (:func:`fallback_for`). A piece it sends
  see-through counts as "no imagery" (:func:`no_imagery`). Where a map says it has no photo
  (:func:`empty_map`), the piece is Bing's, and along its border its white is filled with Bing's
  photo of the same place (:func:`white_mask`).
- **Bing Maps when the source fails.** A photo the source failed to give after every try, and every
  photo while its server refuses this computer or answers nothing at all, is Bing's
  (:func:`backup_for`): a texture keeps its photos in flight, in Bing's colours, and is built again
  from the source once it answers. For every source but Bing itself.
- **Its own place in the imagery cache** (:func:`cache_key`): the source's, which a source of the
  user's makes out of its address, and Bing's beside it for a country's source (``SP+BI``). A
  photo Bing gave as a backup is never kept there, nor anywhere.
"""

from __future__ import annotations

import io
import math
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Any

from orthostudio.imagery.grid import quadkey
from orthostudio.imagery.providers import Provider, cache_name, is_placeholder, load_registry
from orthostudio.imagery.providers import tile_url as _tile_url

__all__ = [
    "FALLBACK",
    "Provider",
    "backup_for",
    "cache_key",
    "covers",
    "fallback_for",
    "fill_white",
    "has_map",
    "listing",
    "no_imagery",
    "no_photo",
    "provider",
    "quadkey",
    "registry",
    "see_through",
    "tile_url",
    "white_mask",
]

FALLBACK = "BI"  # Bing Maps: beyond the bounds of a country's source


LIVE_REGISTRY = Path(__file__).with_name("registry.toml")
EMPTY_MAPS = Path(__file__).with_name("empty")
FILLED = "filled-1"
"""What the maps of where a source has no photo are at (:func:`empty_map`): in the name its pieces
are cached under and in the textures' record. Raised whenever the maps are made again, so that
pieces and textures made with the maps before are made again."""


@cache
def live_sources() -> dict[str, Provider]:
    """Live's own sources, which OrthoStudio XP's own lists do not show."""
    return load_registry(LIVE_REGISTRY)


def registry() -> dict[str, Provider]:
    """OrthoStudio XP's sources, Live's own, then the user's own, by code: a source of the user's
    never replaces another, as in OrthoStudio XP."""
    theirs = load_registry()
    sources = {code: p for code, p in theirs.items() if not p.custom}
    for code, p in [*live_sources().items(), *theirs.items()]:
        sources.setdefault(code, p)
    return sources


def provider(code: str) -> Provider:
    sources = registry()
    if code not in sources:
        raise ValueError(f"unknown imagery source {code!r}; known: {', '.join(sources)}")
    return sources[code]


def tile_url(p: Provider, x: int, y: int, zoom: int, shift: int = 0) -> str:
    """URL of piece (x, y) at ``zoom``; ``{switch:...}`` spreads pieces over the listed servers, and
    ``shift`` picks the next one along, to ask a piece again somewhere else."""
    return _tile_url(p, x, y, zoom, switch=x + y + shift)


def no_imagery(p: Provider, headers: Mapping[str, str], body: bytes = b"") -> bool:
    """Whether an answer is the source's word that it has no imagery there: its placeholder, or a
    piece with a pixel that shows nothing (:func:`see_through`)."""
    return is_placeholder(p, headers, body) is not None or see_through(body)


def see_through(body: bytes) -> bool:
    """Whether ``body`` is an image with a fully transparent pixel: a source's way of saying it has
    no photo there, in the whole piece or in part of it. A JPEG has no transparency and is not
    opened; an image that cannot be read is left to its own checks. Bing completes such a piece
    where it completes the source (:func:`fallback_for`). Live only: OrthoStudio XP's own rule
    (``is_placeholder``) is unchanged."""
    if body[:3] == b"\xff\xd8\xff":  # a JPEG
        return False
    from PIL import Image  # for a piece that is not a JPEG only, which most sources never send

    try:
        with Image.open(io.BytesIO(body)) as im:
            if not im.has_transparency_data:
                return False
            return im.convert("RGBA").getchannel("A").getextrema()[0] == 0
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return False


WHITE = 240
"""Every channel at least this, out of 255: the white a source fills with where it has no photo,
its JPEG's ringing along the border included."""


def map_path(code: str) -> Path:
    """Where the map of where source ``code`` has no photo is kept."""
    return EMPTY_MAPS / f"{code}.png"


@cache
def _has_map_file(code: str) -> bool:
    return map_path(code).is_file()


def has_map(p: Provider) -> bool:
    """Whether ``p`` has a map of where it has no photo (:func:`empty_map`); never one of the
    user's own sources."""
    return not p.custom and _has_map_file(p.same_as or p.code)


@cache
def empty_map(code: str):
    """The map of where source ``code`` has no photo (``tools/live/empty_maps.py``): the position
    of its first cell at zoom 16 and its cells, one a zoom 16 piece, 0 photo, 1 border, 2 none;
    None where it does not read, the source then taken as it is."""
    import numpy as np
    from PIL import Image

    try:
        with Image.open(map_path(code)) as im:
            x0, y0 = (int(v) for v in im.text["origin"].split())
            return x0, y0, np.asarray(im.convert("L")) // 127
    except (
        OSError,
        SyntaxError,
        ValueError,
        KeyError,
        AttributeError,
        Image.DecompressionBombError,
    ):
        return None


def cells_under(p: Provider, key: tuple[int, int, int]):
    """The cells of ``p``'s map (:func:`empty_map`) under piece ``key`` (zoom, x, y), one a pixel
    of the piece, 256 x 256; 2 outside the map, where Live takes Bing's photos; None for a source
    without one."""
    import numpy as np

    m = empty_map(p.same_as or p.code) if has_map(p) else None
    if m is None:
        return None
    x0, y0, cells = m
    z, x, y = key
    n = 1 << max(0, 16 - z)  # the map's cells a side of the piece
    cx, cy = (x >> max(0, z - 16)) * n - x0, (y >> max(0, z - 16)) * n - y0
    window = np.full((n, n), 2, np.uint8)
    r0, r1 = max(0, cy), min(cells.shape[0], cy + n)
    c0, c1 = max(0, cx), min(cells.shape[1], cx + n)
    if r0 < r1 and c0 < c1:
        window[r0 - cy : r1 - cy, c0 - cx : c1 - cx] = cells[r0:r1, c0:c1]
    at = np.arange(256) * n // 256
    return window[at[:, None], at[None, :]]


def no_photo(p: Provider, key: tuple[int, int, int]) -> bool:
    """Whether ``p``'s map says it has no photo anywhere in piece ``key``."""
    cells = cells_under(p, key)
    return cells is not None and bool((cells == 2).all())


def white_mask(p: Provider, key: tuple[int, int, int], body: bytes):
    """The pixels of ``p``'s piece ``key`` to take from Bing: those white (:data:`WHITE`) where its
    map says border or none; None where there are none, or the piece does not read."""
    from PIL import Image

    from .imaging import decode_piece

    cells = cells_under(p, key)
    if cells is None or not cells.any():
        return None
    try:
        rgb = decode_piece(body)
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return None
    mask = (rgb >= WHITE).all(axis=-1) & (cells > 0)
    return mask if mask.any() else None


def fill_white(ours: bytes, theirs: bytes, mask) -> bytes | None:
    """The piece ``ours`` with the pixels of ``mask`` (:func:`white_mask`) taken from ``theirs``,
    the same piece from another source, as a JPEG; None where ``theirs`` does not read."""
    import numpy as np
    from PIL import Image

    from .imaging import decode_piece

    try:
        mine, other = decode_piece(ours), decode_piece(theirs)
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return None
    out = io.BytesIO()
    Image.fromarray(np.where(mask[..., None], other, mine)).save(out, "JPEG", quality=90)
    return out.getvalue()


def _lat(y: int, zoom: int) -> float:
    return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / 2**zoom))))


def covers(p: Provider, x: int, y: int, zoom: int) -> bool:
    """Whether piece (x, y) at ``zoom`` meets the source's bounds (always, for the whole world)."""
    if p.extent_bounds is None:
        return True
    lon0, lat0, lon1, lat1 = p.extent_bounds
    west, east = x / 2**zoom * 360 - 180, (x + 1) / 2**zoom * 360 - 180
    north, south = _lat(y, zoom), _lat(y + 1, zoom)
    return west < lon1 and east > lon0 and south < lat1 and north > lat0


def fallback_for(p: Provider) -> Provider | None:
    """Bing Maps for a source that covers one country; None for a source of the whole world."""
    if p.extent_bounds is None or p.code == FALLBACK:
        return None
    return provider(FALLBACK)


def backup_for(p: Provider) -> Provider | None:
    """Bing Maps for every source but Bing itself: where the source fails (the module's
    docstring)."""
    return None if p.code == FALLBACK else provider(FALLBACK)


def cache_key(code: str) -> str:
    """The name a source's pieces are kept under in the imagery cache. A source with a map of
    where it has no photo has a name of its own for the pieces filled from Bing, so that those
    kept before are never read again."""
    p = provider(code)
    fallback = fallback_for(p)
    key = cache_name(p) + (f"+{cache_name(fallback)}" if fallback is not None else "")
    return key + (f"~{FILLED}" if has_map(p) else "")


def listing() -> list[dict[str, Any]]:
    """The sources as the Live window lists them, as OrthoStudio XP's engine gives them to its Plan
    (``GET /api/providers``). A source that is the very same imagery as another is listed once."""
    from orthostudio.imagery.providers import provider_json

    return [provider_json(p) for p in registry().values() if p.same_as is None]
