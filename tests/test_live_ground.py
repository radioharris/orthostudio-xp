# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Live's ground under the 8192 px photos (``orthostudio.live.ground``): the highest post of each
cell of a square, read from its DSF's elevation raster by ``dem.xplane``."""

from __future__ import annotations

import gc
import hashlib
import struct
import threading
import time
import weakref
from pathlib import Path

import numpy as np

from orthostudio.live.cache import ChunkCache
from orthostudio.live.ground import CELLS, Ground, highest_cells
from orthostudio.live.streamer import Streamer


def _atom(name: str, payload: bytes) -> bytes:
    return name[::-1].encode() + struct.pack("<I", 8 + len(payload)) + payload


def _dsf(posts_from_south: np.ndarray) -> bytes:
    """A DSF holding only an elevation raster of these posts, 16-bit signed, post-centred."""
    height, width = posts_from_south.shape
    body = (
        b"XPLNEDSF"
        + struct.pack("<I", 1)
        + _atom("DEFN", _atom("DEMN", b"elevation\0sea_level\0"))
        + _atom(
            "DEMS",
            _atom("DEMI", struct.pack("<BBHIIff", 1, 2, 5, width, height, 1.0, 0.0))
            + _atom("DEMD", posts_from_south.astype("<i2").tobytes()),
        )
    )
    return body + hashlib.md5(body).digest()


def _known(ground: Ground, lat: float, lon: float) -> float | None:
    """``ground.highest_m`` once its background read is done, or None after 5 s."""
    for _ in range(100):
        if (found := ground.highest_m(lat, lon)) is not None:
            return found
        time.sleep(0.05)
    return None


def test_the_ground_is_the_highest_post_of_each_cell(tmp_path: Path) -> None:
    """Ground reads the elevation raster of a square's DSF (X-Plane 12's, which Live's mesh
    carries) once, and keeps the highest post of each 1/20 degree cell; a post on a cell's edge
    counts for both. A square without a DSF gives nothing."""
    posts = np.zeros((41, 41), dtype="<i2")  # 41 posts a side: two a cell
    posts[30, 10] = 3_000  # row 30 from the south: on the edge of cells 14 and 15
    dsf = tmp_path / "+45+007.dsf"
    dsf.write_bytes(_dsf(posts))
    ground = Ground(lambda square: dsf if square == (45, 7) else None)
    cells = ground.read((45, 7))
    assert cells is not None and cells.shape == (CELLS, CELLS)
    assert cells[15, 5] == cells[14, 5] == 3_000.0 and cells[0, 0] == 0.0
    assert ground.highest_m(45.775, 7.275) is None  # asked: read in the background
    assert _known(ground, 45.775, 7.275) == 3_000.0
    assert ground.highest_m(45.01, 7.01) == 0.0
    assert ground.highest_m(46.5, 7.5) is None and ground.read((46, 7)) is None


def test_a_cell_of_voids_alone_is_not_known() -> None:
    """A void post (the raster's most negative value) is no ground: a cell of voids alone gives
    nothing, a cell with one post known gives that post."""
    posts = np.zeros((41, 41), dtype=np.float32)
    posts[:3, :3] = -32768.0  # rows from the north: the north-west cell's posts
    posts[0, 0] = 120.0
    posts[38:, 38:] = -32768.0  # the south-east cell's posts
    cells = highest_cells(posts)
    assert cells[CELLS - 1, 0] == 120.0  # north-west: rows from the south
    assert cells[0, CELLS - 1] == -np.inf


def test_a_dsf_that_does_not_read_skips_its_square_alone(tmp_path: Path) -> None:
    """A DSF cut short (a download stopped, a disk failing) leaves its square unknown; the
    background thread goes on with the next square asked."""
    cut = tmp_path / "+45+007.dsf"
    cut.write_bytes(_dsf(np.zeros((41, 41)))[:100])
    good = tmp_path / "+45+008.dsf"
    good.write_bytes(_dsf(np.full((41, 41), 900)))
    ground = Ground(lambda square: {(45, 7): cut, (45, 8): good}.get(square))
    assert ground.highest_m(45.5, 7.5) is None
    assert _known(ground, 45.5, 8.5) == 900.0
    assert ground.highest_m(45.5, 7.5) is None


def test_the_ground_closed_ends_its_thread() -> None:
    """Closed, its background thread ends after the square it is reading, those still to read left,
    and a square asked after starts no other."""
    reading, go_on = threading.Event(), threading.Event()
    read = []

    def slow(square):
        read.append(square)
        reading.set()
        go_on.wait(30)

    ground = Ground(lambda square: None)
    ground.read = slow
    assert ground.highest_m(45.5, 7.5) is None and reading.wait(30)
    assert ground.highest_m(45.5, 8.5) is None  # waits its turn
    thread = ground._thread
    ground.close()
    go_on.set()
    thread.join(30)
    assert not thread.is_alive()
    assert ground.highest_m(45.5, 9.5) is None and ground._thread is thread
    assert read == [(45, 7)]
    Ground(lambda square: None).close()  # nothing ever asked: nothing to end


def test_live_stopped_leaves_nothing_of_its_stream_in_memory(tmp_path: Path) -> None:
    """The ground asked, then the stream closed: nothing holds it any more. The ground's thread,
    waiting for good, held each one stopped, its regions' lists with it, until the app quit."""
    (tmp_path / "textures").mkdir()
    (tmp_path / "_live").mkdir()
    cache = ChunkCache(tmp_path / "c.sqlite")
    s = Streamer(tmp_path, cache, None, log=lambda _: None)
    assert s.ground.highest_m(45.5, 7.5) is None
    thread, stream = s.ground._thread, weakref.ref(s)
    assert thread.is_alive()
    s.close()
    cache.close()
    thread.join(30)
    del s
    gc.collect()
    assert stream() is None


def test_a_jump_s_destination_reads_its_ground_at_once() -> None:
    """A jump decided at once (orthostudio.live.jump): its cell and the eight round it, read now
    where not kept yet, then kept."""
    cells = np.zeros((CELLS, CELLS))
    cells[5, 10] = 4000.0  # a summit of 4,000 m in one cell of square (46, 6)
    ground = Ground(lambda square: None)
    ground.read = {(46, 6): cells}.get  # its DSFs' highest cells
    lat, lon = 46 + 5.5 / CELLS, 6 + 10.5 / CELLS
    assert ground.highest_round_m(lat, lon) == 4000.0
    assert ground.highest_round_m(lat + 0.04, lon) == 4000.0  # a cell away: still counted
    assert ground.highest_round_m(46.9, 6.9) == 0.0
    assert ground.highest_round_m(10.0, 10.0) is None  # no DSF there
    assert ground.highest_m(lat, lon) == 4000.0  # kept, not read again


def test_the_ground_round_a_point_goes_round_at_180() -> None:
    """Beside the 180th meridian, the cells across the line count too."""
    cells = np.zeros((CELLS, CELLS))
    cells[5, 0] = 1200.0  # in square (-17, -180), its westmost column
    ground = Ground(lambda square: None)
    ground.read = {(-17, 179): np.zeros((CELLS, CELLS)), (-17, -180): cells}.get
    assert ground.highest_round_m(-17 + 5.5 / CELLS, 180 - 0.5 / CELLS) == 1200.0
