# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The ground's highest point round a place, for the 8192 px photos (``Streamer.height_passing``):
the elevation raster X-Plane 12's DSFs carry, which Live's own DSFs carry too (1,201 x 1,201 posts
a square, about 90 m apart), read once a square in the background and kept as the highest post of
each cell of 1/CELLS degree (about 5.5 km north-south), as a minimum safe altitude does. Read on
Live's mesh in the Alps: the highest post of +45+007, 4,588 m, is Monte Rosa's (45.94 N, 7.87 E).
"""

from __future__ import annotations

import itertools
import math
import queue
import struct
import threading
from collections.abc import Callable
from pathlib import Path

import numpy as np

from orthostudio.dsf.container import DsfFormatError, parse_dsf
from orthostudio.dsf.xp12 import read_global_scenery_dsf
from orthostudio.errors import OsxpError
from orthostudio.model import TileRef

CELLS = 20  # a square's side in cells: 1/20 degree, 5.6 km north-south
_DEM_INFO = struct.Struct("<BBHIIff")  # DEMI: version, bytes per post, flags, width, height, ...
# DEMI's number format (its flags' two low bits: float, signed, unsigned) and bytes per post
_DTYPES = {(0, 4): "<f4", (1, 1): "i1", (1, 2): "<i2", (1, 4): "<i4", (2, 1): "u1", (2, 2): "<u2"}

Square = tuple[int, int]


def highest_cells(data: bytes) -> np.ndarray | None:
    """The highest post of each cell (rows from the south), metres, of the ``elevation`` raster
    of an unpacked DSF; None without one. A post on a cell's edge counts for both cells."""
    try:
        dsf = parse_dsf(data)
    except DsfFormatError:
        return None
    demn, dems = dsf.find("DEFN/DEMN"), dsf.find("DEMS")
    if demn is None or dems is None or not dems.children:
        return None
    names = demn.payload(data).split(b"\0")
    if b"elevation" not in names:
        return None
    rasters = [
        (info, raster)
        for info, raster in zip(dems.children[::2], dems.children[1::2], strict=False)
        if info.name == "DEMI" and raster.name == "DEMD"
    ]
    k = names.index(b"elevation")
    if k >= len(rasters):
        return None
    info, raster = rasters[k]
    _, size, flags, width, height, scale, offset = _DEM_INFO.unpack(info.payload(data))
    dtype = _DTYPES.get((flags & 3, size))
    payload = raster.payload(data)
    if dtype is None or width < 2 or height < 2 or len(payload) < width * height * size:
        return None
    posts = np.frombuffer(payload, dtype, count=width * height).reshape(height, width)
    posts = posts.astype(np.float32) * scale + offset
    rows = np.round(np.linspace(0, height - 1, CELLS + 1)).astype(int)
    cols = np.round(np.linspace(0, width - 1, CELLS + 1)).astype(int)
    by_row = np.stack([posts[a : b + 1].max(axis=0) for a, b in itertools.pairwise(rows)])
    return np.stack([by_row[:, a : b + 1].max(axis=1) for a, b in itertools.pairwise(cols)], axis=1)


class Ground:
    """The squares' highest cells (:func:`highest_cells`), each read once in a background thread
    at its first question, from the DSF ``dsf_of`` gives it (Live's own: the pack takes it);
    nothing meanwhile, nor for a square without one (another mesh, no elevation raster)."""

    def __init__(self, dsf_of: Callable[[Square], Path | None]):
        self._dsf_of = dsf_of
        self._cells: dict[Square, np.ndarray] = {}
        self._asked: set[Square] = set()
        self._todo: queue.Queue[Square] = queue.Queue()
        self._thread: threading.Thread | None = None

    def highest_m(self, lat: float, lon: float) -> float | None:
        """The highest ground of the cell round (lat, lon), metres; None while unknown."""
        square = (math.floor(lat), math.floor(lon))
        cells = self._cells.get(square)
        if cells is None:
            if square not in self._asked:
                self._asked.add(square)
                self._todo.put(square)
                if self._thread is None:
                    self._thread = threading.Thread(
                        target=self._read_all, name="live-ground", daemon=True
                    )
                    self._thread.start()
            return None
        row = min(CELLS - 1, int((lat - square[0]) * CELLS))
        col = min(CELLS - 1, int((lon - square[1]) * CELLS))
        return float(cells[row, col])

    def _read_all(self) -> None:
        while True:
            square = self._todo.get()
            cells = self.read(square)
            if cells is not None:
                self._cells[square] = cells

    def read(self, square: Square) -> np.ndarray | None:
        """``square``'s highest cells from its DSF, unpacked in memory (0.6 s in the Alps)."""
        path = self._dsf_of(square)
        if path is None:
            return None
        try:
            return highest_cells(read_global_scenery_dsf(path, TileRef(*square)))
        except (OsxpError, OSError):
            return None
