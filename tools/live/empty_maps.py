# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Maps of where a country's source has no photo, for Live (``orthostudio.live.providers``).

Some sources fill with white where they have no photo, past their country's border, inside the
rectangle Live asks them in. This tool downloads such a source over its whole rectangle at a coarse
zoom, takes the white joined to the rectangle's edge as "no photo" (white inside the country, a roof
or a glasshouse, is not joined to it), and writes one cell a zoom 16 piece:

    0  photo: the source's piece as it is
    1  border: the source's piece, its white filled from Bing's
    2  no photo: Bing's piece

as ``src/orthostudio/live/empty/<code>.png`` (grey levels 0, 128, 255, its first cell's position at
zoom 16 in its ``origin`` text).

    uv run python tools/live/empty_maps.py Lux PDOK PDOK18 PDOK19 PDOK20

A map made again changes what Live keeps: raise ``orthostudio.live.providers.FILLED`` with it.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import sys

import httpx
import numpy as np
from PIL import Image, PngImagePlugin
from scipy import ndimage

from orthostudio.imagery.grid import wgs84_to_tile
from orthostudio.live.providers import map_path, provider, tile_url

ZOOM = 11  # the zoom the source is read at
CELL = 256 >> (16 - ZOOM)  # its pixels a zoom 16 piece wide
# every channel at least this: the source's white; stricter than Live's on a piece, so that bright
# ground beside the empty white is not taken for it, the border cells taking in what is left
WHITE = 250


async def _pieces(code: str, xs: range, ys: range) -> dict[tuple[int, int], bytes | None]:
    """The source's pieces at :data:`ZOOM`; None for one it does not give."""
    p = provider(code)
    sem = asyncio.Semaphore(min(8, p.max_in_flight))
    out: dict[tuple[int, int], bytes | None] = {}
    async with httpx.AsyncClient(timeout=30, headers=p.headers, follow_redirects=True) as c:

        async def one(x: int, y: int) -> None:
            async with sem:
                for attempt in range(4):
                    try:
                        r = await c.get(tile_url(p, x, y, ZOOM))
                    except httpx.HTTPError:
                        r = None
                    if r is not None and r.status_code in (200, 204, 404):
                        out[x, y] = r.content if r.status_code == 200 else None
                        return
                    await asyncio.sleep(2**attempt)  # refused or failing for now: try again
                raise RuntimeError(f"{code}: piece {ZOOM}/{x}/{y} did not come")

        await asyncio.gather(*(one(x, y) for x in xs for y in ys))
    return out


def classify(white: np.ndarray) -> np.ndarray:
    """The cells of :data:`CELL` x :data:`CELL` pixels of ``white`` (the source's white, the map's
    whole rectangle): 2 where all of it is white joined to the rectangle's edge, 1 where some of it
    is or a cell round it, 0 elsewhere. White not joined to the edge is a photo's own."""
    labels, _ = ndimage.label(white)
    edge = np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))
    empty = np.isin(labels, edge[edge > 0])
    # and a cell round it: the coarse pixels where photo and white meet do not read as white
    near = ndimage.binary_dilation(empty, iterations=CELL)
    h, w = white.shape
    blocks = (h // CELL, CELL, w // CELL, CELL)
    none = empty.reshape(blocks).all(axis=(1, 3))
    return np.where(none, 2, near.reshape(blocks).any(axis=(1, 3))).astype(np.uint8)


def build(code: str) -> np.ndarray:
    """Write ``code``'s map; returns its cells."""
    p = provider(code)
    lon0, lat0, lon1, lat1 = p.extent_bounds
    (cx0, cy0), (cx1, cy1) = (
        (int(x), int(y)) for x, y in (wgs84_to_tile(lat1, lon0, 16), wgs84_to_tile(lat0, lon1, 16))
    )
    px0, py0 = cx0 * CELL, cy0 * CELL  # the map's first pixel at ZOOM
    w, h = (cx1 - cx0 + 1) * CELL, (cy1 - cy0 + 1) * CELL
    xs, ys = (
        range(px0 // 256, (px0 + w - 1) // 256 + 1),
        range(py0 // 256, (py0 + h - 1) // 256 + 1),
    )
    pieces = asyncio.run(_pieces(code, xs, ys))
    white = np.zeros((len(ys) * 256, len(xs) * 256), bool)
    for (x, y), body in pieces.items():
        rows, cols = (
            slice((y - ys[0]) * 256, (y - ys[0] + 1) * 256),
            slice((x - xs[0]) * 256, (x - xs[0] + 1) * 256),
        )
        if body is None:  # a missing piece counts as white
            white[rows, cols] = True
            continue
        with Image.open(io.BytesIO(body)) as im:
            rgba = np.asarray(im.convert("RGBA").resize((256, 256)))
        white[rows, cols] = (rgba[..., :3] >= WHITE).all(axis=-1) | (rgba[..., 3] == 0)
    ox, oy = px0 - xs[0] * 256, py0 - ys[0] * 256
    cells = classify(white[oy : oy + h, ox : ox + w])
    info = PngImagePlugin.PngInfo()
    info.add_text("origin", f"{cx0} {cy0}")
    out = map_path(code)
    out.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(np.array([0, 128, 255], np.uint8)[cells]).save(out, pnginfo=info, optimize=True)
    return cells


def main() -> int:
    a = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    a.add_argument("codes", nargs="+", help="sources, as the registry names them")
    for code in a.parse_args().codes:
        cells = build(code)
        kinds = zip(
            ("photo", "border", "none"), np.bincount(cells.ravel(), minlength=3), strict=True
        )
        counts = ", ".join(f"{n} {k}" for k, n in kinds)
        print(f"{code}: {cells.shape[1]} x {cells.shape[0]} cells ({counts})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
