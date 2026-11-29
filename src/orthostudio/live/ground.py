# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The ground's highest point round a place, for the 8192 px photos (``Streamer.height_passing``):
the elevation raster X-Plane 12's DSFs carry, which Live's own DSFs carry too (1,201 x 1,201 posts
a square, about 90 m apart), read once a square in the background (``dem.xplane``, the one reader
of that raster) and kept as the highest post of each cell of 1/CELLS degree (about 5.5 km
north-south), as a minimum safe altitude does. Read on Live's mesh in the Alps: the highest post of
+45+007, 4,588 m, is Monte Rosa's (45.94 N, 7.87 E).
"""

from __future__ import annotations

import itertools
import math
import queue
import threading
from collections.abc import Callable
from pathlib import Path

import numpy as np

from orthostudio.dem.xplane import NODATA_I16, read_elevation_posts

CELLS = 20  # a square's side in cells: 1/20 degree, 5.6 km north-south

Square = tuple[int, int]


def highest_cells(posts: np.ndarray) -> np.ndarray:
    """The highest post of each cell (rows from the south), metres, of a square's elevation posts
    as ``dem.xplane.elevation_posts`` gives them (rows from the north, a void
    :data:`NODATA_I16`); -inf for a cell of voids alone. A post on a cell's edge counts for both
    cells."""
    south = posts[::-1]
    south = np.where(south == NODATA_I16, -np.inf, south)
    height, width = south.shape
    rows = np.round(np.linspace(0, height - 1, CELLS + 1)).astype(int)
    cols = np.round(np.linspace(0, width - 1, CELLS + 1)).astype(int)
    by_row = np.stack([south[a : b + 1].max(axis=0) for a, b in itertools.pairwise(rows)])
    return np.stack([by_row[:, a : b + 1].max(axis=1) for a, b in itertools.pairwise(cols)], axis=1)


class Ground:
    """The squares' highest cells (:func:`highest_cells`), each read once in a background thread
    at its first question, from the DSF ``dsf_of`` gives it (Live's own: the pack takes it);
    nothing meanwhile, nor for a square without one (another mesh, no elevation raster, a DSF
    that does not read), nor for a cell of voids alone."""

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
        highest = float(cells[row, col])
        return highest if math.isfinite(highest) else None

    def _read_all(self) -> None:
        while True:
            square = self._todo.get()
            try:
                cells = self.read(square)
            except Exception:  # a DSF cut short or not one: that square skipped, the next read
                cells = None
            if cells is not None:
                self._cells[square] = cells

    def read(self, square: Square) -> np.ndarray | None:
        """``square``'s highest cells from its DSF, unpacked in memory (0.6 s in the Alps); None
        without one. Raises where the DSF does not read."""
        path = self._dsf_of(square)
        if path is None:
            return None
        return highest_cells(read_elevation_posts(path, *square))
