# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The ground's highest point round a place, for the 8192 px photos (``Streamer.height_passing``),
an airport's textures (``Streamer.airport_km``) and a jump's destination
(``orthostudio.live.jump``): the elevation raster X-Plane 12's DSFs carry, which Live's own DSFs
carry too (1,201 x 1,201 posts a square, about 90 m apart), read once a square (``dem.xplane``, the
one reader of that raster), in the background or, for a jump, at once
(:meth:`Ground.highest_round_m`), and kept as the highest post of each cell of 1/CELLS degree
(about 5.5 km north-south), as a minimum safe altitude does.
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

from .route import wrap_lon

CELLS = 20  # a square's side in cells: 1/20 degree, 5.6 km north-south

Square = tuple[int, int]


def highest_cells(posts: np.ndarray) -> np.ndarray:
    """The highest post of each cell (rows from the south), metres, of a square's elevation posts
    as ``dem.xplane.read_elevation_posts`` gives them (rows from the north, a void
    :data:`NODATA_I16`); -inf for a cell of voids alone. A post on a cell's edge counts for both
    cells."""
    south = posts[::-1]
    south = np.where(south == NODATA_I16, -np.inf, south)
    height, width = south.shape
    rows = np.round(np.linspace(0, height - 1, CELLS + 1)).astype(int)
    cols = np.round(np.linspace(0, width - 1, CELLS + 1)).astype(int)
    by_row = np.stack([south[a : b + 1].max(axis=0) for a, b in itertools.pairwise(rows)])
    return np.stack([by_row[:, a : b + 1].max(axis=1) for a, b in itertools.pairwise(cols)], axis=1)


def _cell(cells: np.ndarray, square: Square, lat: float, lon: float) -> float | None:
    """The highest ground of the cell of ``square``'s ``cells`` round (lat, lon); None for voids."""
    row = min(CELLS - 1, int((lat - square[0]) * CELLS))
    col = min(CELLS - 1, int((lon - square[1]) * CELLS))
    highest = float(cells[row, col])
    return highest if math.isfinite(highest) else None


class Ground:
    """The squares' highest cells (:func:`highest_cells`), read in a background thread at their
    first question, or at once for a jump (:meth:`highest_round_m`), and kept once read, from the
    DSF ``dsf_of`` gives it (Live's own: the pack takes it);
    nothing meanwhile, nor for a square without one (another mesh, no elevation raster, a DSF
    that does not read), nor for a cell of voids alone."""

    def __init__(self, dsf_of: Callable[[Square], Path | None]):
        self._dsf_of = dsf_of
        self._cells: dict[Square, np.ndarray] = {}
        self._asked: set[Square] = set()
        self._todo: queue.Queue[Square | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._closed = False
        self._asking = threading.Lock()  # the plan's thread and the test flights' audit ask

    def highest_m(self, lat: float, lon: float) -> float | None:
        """The highest ground of the cell round (lat, lon), metres; None while unknown."""
        square = (math.floor(lat), math.floor(lon))
        cells = self._cells.get(square)
        if cells is None:
            with self._asking:
                if square not in self._asked and not self._closed:
                    self._asked.add(square)
                    self._todo.put(square)
                    if self._thread is None:
                        self._thread = threading.Thread(
                            target=self._read_all, name="live-ground", daemon=True
                        )
                        self._thread.start()
            return None
        return _cell(cells, square, lat, lon)

    def highest_round_m(self, lat: float, lon: float) -> float | None:
        """The highest ground of the cell round (lat, lon) and of the eight round it, metres, read
        now where not kept yet (a jump's destination, decided at once); None where no DSF says."""
        step = 1.0 / CELLS
        found, unknown = [], set()
        for dlat, dlon in itertools.product((-step, 0.0, step), repeat=2):
            y, x = lat + dlat, wrap_lon(lon + dlon)  # 180.01 is -179.99
            square = (math.floor(y), math.floor(x))
            cells = self._cells.get(square)
            if cells is None and square not in unknown:
                cells = self._read_now(square)
            if cells is None:
                unknown.add(square)  # read once a question
                continue
            if (value := _cell(cells, square, y, x)) is not None:
                found.append(value)
        return max(found, default=None)

    def close(self) -> None:
        """End the background thread."""
        with self._asking:
            self._closed = True
            self._todo.put(None)

    def _read_all(self) -> None:
        while (square := self._todo.get()) is not None and not self._closed:
            self._read_now(square)

    def _read_now(self, square: Square) -> np.ndarray | None:
        """``square``'s highest cells read now and kept; None without a DSF, or where it does not
        read (cut short, not one: that square skipped)."""
        try:
            cells = self.read(square)
        except Exception:
            return None
        if cells is not None:
            self._cells[square] = cells
        return cells

    def read(self, square: Square) -> np.ndarray | None:
        """``square``'s highest cells from its DSF, read by pieces; None without one. Raises
        where the DSF does not read."""
        path = self._dsf_of(square)
        if path is None:
            return None
        return highest_cells(read_elevation_posts(path, *square))
