# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The night textures of Live's textures, made while it is night in X-Plane.

Each of the streamer's textures (orthostudio.live.streamer) gets its night texture
(orthostudio.live.night, :meth:`NightWork.want`), 2048 px across, where it may hold a light
(orthostudio.live.nightmap). Night, for Live, is from
:data:`NIGHT_AHEAD_H` before sunset to sunrise, by X-Plane's time at the aircraft
(:func:`night_at`).

:meth:`NightWork.pump`, at each turn of the streamer's loop, decides how many processes make the
night textures, which textures they get, and what is done with what they made. A texture's night
is drawn from X-Plane's roads of its squares (the Global Scenery's DSF, else the overlays of
Live's regions) and from the square's night file (:class:`NightFiles`), else from the square's
grid in its region's ``night`` folder. A night texture is kept from one start of Live to the next
while what it is drawn from and the lights are the same (:meth:`NightWork.recall`).
``OSXP_LIVE_NIGHT_GRIDS`` names another folder of grids, looked in first for a square without a
night file.
"""

from __future__ import annotations

import contextlib
import functools
import json
import math
import os
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ProcessPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from . import meshstore
from .evict import tiles_of, xplane_tiles
from .geo import Texture, haversine_m, parse_texture_name
from .nightmap import may_hold_light, read_map
from .rings import LOAD_LEVEL

if TYPE_CHECKING:
    from .names import NightPool

NIGHT_AHEAD_H = 2.0
"""The night textures are made from this many hours before sunset until sunrise, so that they are
ready before X-Plane lights its towns."""

MARGIN_DEG = 0.1
"""How far round its square a density grid reaches, so a texture on an edge finds its grid."""

GRID_STEP_DEG = 1.0 / 240.0
"""A density grid's cell, in degrees."""

NIGHT_WAIT_S = 180.0
"""How long a start waits for its night textures, at most, once its day ones are built; the rest is
made in flight."""

FILE_WAIT_S = 10.0
"""How long to wait for a square's night file before drawing without it. Its textures are drawn
again once it comes."""

TEAM_MAX = 8
"""The most processes that make the night textures at a start at night, and no more than Live's
encoders; one in flight."""

JOB_WORK = 4.0
"""The most work in a job (:func:`_work`), small enough that an urgent texture never waits long
for a process."""

TRIES = 2
"""A night texture that failed this many times is left for the flight (the log says why)."""

LOST_MAX = 5
"""Processes lost within a minute past which the night stops for the flight, never Live."""

_ROADS: dict = {}  # a process's roads (orthostudio.live.night.Roads), by DSF
_ROADS_KEPT = 9  # the squares round the aircraft, 3 x 3: each read once while it flies there


def sun_height(day: float, solar: float, lat: float) -> float:
    """The sun's height in degrees on ``day`` of the year at ``solar`` hours of mean solar time."""
    decl = -23.44 * math.cos(math.radians(360.0 / 365.0 * (day + 10)))
    hour_angle = math.radians(15.0 * (solar - 12.0))
    phi, d = math.radians(lat), math.radians(decl)
    s = math.sin(phi) * math.sin(d) + math.cos(phi) * math.cos(d) * math.cos(hour_angle)
    return math.degrees(math.asin(max(-1.0, min(1.0, s))))


def night_at(day: float, solar: float, lat: float, unsure_h: float = 0.0) -> bool:
    """Night for Live: the sun below the horizon at ``solar`` hours, or within
    :data:`NIGHT_AHEAD_H`; ``unsure_h``: the time known to that many hours earlier too."""
    when = (solar - unsure_h, solar, solar + NIGHT_AHEAD_H)
    return min(sun_height(day, h, lat) for h in when) < 0.0


START_UNSURE_H = 2.0
"""How many hours a start's saved local time may be ahead of the sun's: a start is night if it is
night at any of those hours, until X-Plane's own time is known (:meth:`NightWork.tick`)."""


def _solar_at_start(prefs: Path) -> tuple[float, float, float] | None:
    """Return the start X-Plane saved in ``Freeflight.prf`` (``_time``) as (day of the year, solar
    hours, latitude), or None. The solar time comes from the zone the longitude falls in, so it
    can be an hour or two out until the flight's own time sets it right
    (:meth:`NightWork.tick`)."""
    try:
        with open(prefs, encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("_time "):
                    lt = json.loads(line[len("_time ") :]).get("local_time", {})
                    lon = float(lt["longitude"])
                    solar = float(lt["time_in_24_hours"]) + lon / 15.0 - round(lon / 15.0)
                    return float(lt["day_of_year"]), solar, float(lt["latitude"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return None


def square_name(lat: int, lon: int) -> str:
    return f"{lat:+03d}{lon:+04d}"


# a folder of density grids for test flights, looked in first where a square has no night file
GRIDS_ENV = "OSXP_LIVE_NIGHT_GRIDS"


def grid_dirs(regions: Iterable[Path]) -> list[Path]:
    """Where the density grids are looked for: :data:`GRIDS_ENV`'s folder, each region's
    ``night`` folder, then Live's own."""
    from .pack import live_root

    first = [Path(os.environ[GRIDS_ENV])] if os.environ.get(GRIDS_ENV) else []
    return first + [Path(r) / "night" for r in regions] + [live_root() / "night"]


NIGHT_FILES = ".night"
"""The folder, in Live's regions folder, of the squares' night files (:class:`NightFiles`), each in
a folder of its own: its density grid (``<square>.png``) and its layers
(``orthostudio.live.night.LAYERS``)."""


def night_files(root: Path) -> Path:
    """The folder of the squares' night files in Live's folder ``root``."""
    from .aoregions import regions_dir

    return regions_dir(root) / NIGHT_FILES


LEFT_ASIDE_S = 3600.0  # how old a download's leftover is before it is swept


def file_grid(folder: Path, square: tuple[int, int]) -> tuple[bool, Path | None]:
    """Whether ``square`` has a night file in ``folder`` (:func:`night_files`) and, if so, the grid
    it is drawn with: the file's own, or none where the file holds none, never a grid of before,
    which its layers do not match."""
    from .night import square_folder

    here = square_folder(folder, *square)
    if meshstore.folder_state(here)[1] is None:
        return False, None
    grid = here / f"{square_name(*square)}.png"
    return True, grid if grid.is_file() else None


class NightFiles(meshstore.SquareFiles):
    """The squares' night files, fetched ahead (:class:`meshstore.SquareFiles`) into their folders
    under :func:`night_files`."""

    KINDS = ("night",)
    WHAT = "night files"
    WHERE = "night lights"
    WITHOUT = "their squares drawn as before"

    def __init__(self, root: Path, log: Callable[[str], None]):
        import shutil

        from .night import square_folder

        self.folder = folder = night_files(root)
        # sweep what a download cut short left aside, once old enough that no other download
        # (Live's or Build's, which share the folder) can still be using it
        old = time.time() - LEFT_ASIDE_S
        for left in [*folder.glob(".*.part"), *folder.glob(".*.old")]:
            with contextlib.suppress(OSError):
                if left.stat().st_mtime < old:
                    shutil.rmtree(left, ignore_errors=True)
        super().__init__(lambda square: square_folder(folder, *square), root, log)


def density_of(path: Path, lat: int, lon: int):
    """The density grid of square ``lat``, ``lon`` (orthostudio.live.night.Density), or None."""
    from PIL import Image

    from .night import Density

    try:
        grid = np.asarray(Image.open(path).convert("L"))
    except (OSError, ValueError):
        return None
    return Density(grid, lon - MARGIN_DEG, lat + 1 + MARGIN_DEG, GRID_STEP_DEG)


ROADS_FOLDER = Path("_live") / "roads"
"""Each square's roads, kept in the pack once read from its DSF (:func:`roads_file`), because
reading the DSF again is much slower."""

ROADS_LOCK_S = 30.0
"""How long a process waits, at most, for another one reading the same square. A lock left by a
process that died goes at Live's next start (orthostudio.live.region.remove_temps)."""

ROADS_KEPT_MB = 1000
"""The roads' files kept at most, in MB, the oldest dropped first, within Live's share for them
(orthostudio.live.streamer.ROADS_SHARE)."""


def roads_file(pack: Path, dsf: Path) -> Path:
    """Where the roads of ``dsf`` are kept in the pack: named after the DSF, its size and its
    time, so a Global Scenery updated is read again. Raises ``OSError`` for a DSF gone."""
    import hashlib

    st = os.stat(dsf)
    key = hashlib.sha1(f"{Path(dsf).resolve()}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()
    return pack / ROADS_FOLDER / f"{Path(dsf).stem}-{key[:12]}.npz"


def roads_from(paths: Iterable[Path], pack: Path | None = None, apart: bool = True):
    """X-Plane's roads of the DSFs given, a :class:`orthostudio.live.night.Roads` each: from their
    file in ``pack`` (:func:`roads_file`), else read and their file written; the last few kept in
    memory (:data:`_ROADS_KEPT`). ``apart``: a DSF read in a Python of its own
    (:func:`_read_apart`), for a process that lives the whole flight."""
    parts = []
    for path in paths:
        key = str(path)
        if key not in _ROADS:
            if len(_ROADS) >= _ROADS_KEPT:
                _ROADS.pop(next(iter(_ROADS)))
            try:
                _ROADS[key] = _roads_of(Path(path), pack, apart)
            except Exception as e:  # its job's other textures fail at once (night_batch)
                _ROADS[key] = e.with_traceback(None)  # the traceback would keep the read's memory
        roads = _ROADS[key]
        if isinstance(roads, Exception):
            raise roads
        if len(roads):
            parts.append(roads)
    return parts


def _roads_of(dsf: Path, pack: Path | None, apart: bool = True):
    def read():
        return _read_apart(dsf) if apart else read_roads(str(dsf))

    if pack is None:
        return read()
    file = roads_file(pack, dsf)  # raises for a DSF gone: not a square without roads
    roads = _load_roads(file)
    if roads is not None:
        return roads
    # one process reads a square while the others wait for its file
    file.parent.mkdir(parents=True, exist_ok=True)
    lock = _lock_square(file)
    try:
        roads = _load_roads(file)  # another process may have written it meanwhile
        if roads is not None:
            return roads
        roads = read()  # only a read that worked is kept: one that failed raises
        with contextlib.suppress(OSError):  # the disk full: read it again next time
            roads.save(file)
        return roads
    finally:
        if lock is not None:
            with contextlib.suppress(OSError):
                os.unlink(lock)


def _load_roads(file: Path):
    from .night import Roads

    if not file.is_file():
        return None
    try:
        roads = Roads.load(file)
    except Exception:  # damaged or cut short, so read it again
        return None
    with contextlib.suppress(OSError):
        os.utime(file)  # used now, so kept the longest
    return roads


def _lock_square(file: Path) -> Path | None:
    """The square's lock (a file made only if none is there), waited for while another process
    reads it, until its roads' file is there; :data:`ROADS_LOCK_S` at most from the lock's own
    time: one a process that died left is not waited for (a team whose process died: Python ends
    the others with it). None when it could not be had: the square read all the same."""
    lock = file.with_suffix(".lock")
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return lock
        except FileExistsError:
            try:
                old = time.time() - os.stat(lock).st_mtime > ROADS_LOCK_S
            except OSError:  # gone meanwhile: taken at the next turn
                old = False
            if file.is_file() or old:
                return None
            time.sleep(0.05)
        except OSError:
            return None


def prune_roads(folder: Path, cap: int) -> int:
    """The oldest roads' files dropped past ``cap`` bytes; returns the bytes kept."""
    files = []
    with contextlib.suppress(OSError):
        for entry in os.scandir(folder):
            if entry.name.endswith(".npz"):
                with contextlib.suppress(OSError):
                    st = entry.stat()
                    files.append((st.st_mtime, st.st_size, entry.path))
    total = sum(size for _, size, _ in files)
    for _, size, path in sorted(files):
        if total <= cap:
            break
        with contextlib.suppress(OSError):
            os.unlink(path)
            total -= size
    return total


def _read_apart(path: Path):
    """Return the roads of a DSF read in a Python process of its own, which ends with it, so that
    the night's process does not keep the read's memory."""
    from . import pools
    from .texture import worker_ignores_ctrl_c

    with ProcessPoolExecutor(
        1,
        mp_context=pools.context(spawn=True),
        max_tasks_per_child=1,
        initializer=worker_ignores_ctrl_c,  # a Ctrl-C is Live's to take, not a trace of its own
    ) as pool:
        return pool.submit(read_roads, str(path)).result()


def read_roads(path: str):
    """Return the roads of the DSF at ``path`` (the Global Scenery's, or an overlay of Live's). A
    read that fails raises and is tried again, so that a passing failure never leaves the square
    dark."""
    from orthostudio.dsf.xp12 import read_global_scenery_dsf
    from orthostudio.model import TileRef

    from .geo import dsf_tile_of
    from .night import roads_of

    tile = TileRef(*(dsf_tile_of(path) or (0, 0)))
    return roads_of(read_global_scenery_dsf(Path(path), tile))


def _work(level: int) -> float:
    """Return the work of a night texture, 1 when it is drawn at its full side."""
    return 1.0 if level <= 1 else 1 / 16


def make_night(
    pack: Path,
    name: str,
    level: int,
    dsfs,
    grid: str | None,
    gain: float | None = None,
    apart: bool = True,
    files: str | None = None,
    smallest: bool = False,
) -> bool:
    """The night texture of ``name`` made from level ``level`` (counted from the top of the
    texture's file) and written over its black name, from its level down; ``gain`` of its lights
    (:data:`orthostudio.live.night.GAIN` when None); ``files``: the folder of the squares' night
    files where its square has one (:func:`night_files`). False: no light there, its black name
    kept, which takes no disk.

    ``smallest``: write a 1024 px file where that is enough (Build's tiles). Live's files all have
    the same size."""
    from orthostudio.textures.ter import night_name

    from .imaging import encode_bc1
    from .night import (
        GAIN,
        LIT_SIDE,
        doubled,
        draw,
        large_lots,
        lit_levels,
        matched,
        night_rgb,
        seed_of,
        warm_bc1,
        with_glow,
    )
    from .region import NIGHT_FOLDER, NIGHT_TOP, ensure_night_neutral
    from .texture import write_sparse

    tex = parse_texture_name(name)
    if tex is None:
        raise ValueError(f"not a texture: {name}")
    level = max(0, level)
    density = None
    if grid is not None:
        lat, lon = (int(v) for v in Path(grid).stem.replace("+", " +").replace("-", " -").split())
        density = density_of(Path(grid), lat, lon)
    roads = roads_from((Path(d) for d in dsfs), pack, apart)
    night_folder, place = Path(files) if files else None, (tex.x, tex.y, tex.zoom)

    @functools.cache
    def town(side: int) -> tuple[np.ndarray, np.ndarray | None] | None:
        """Return the lights at ``side`` and their glow apart, drawn only once; None without any."""
        return draw(roads, density, *place, side, seed_of(tex.x, tex.y), night_folder)

    def drawn(side: int, glow: bool) -> np.ndarray:
        """Return the lights at ``side``, with the ``glow`` of car parks and pitches or not."""
        found = town(side)
        if found is None:
            return np.zeros((side, side, 3), dtype=np.uint8)
        rgb, grounds = found
        lights = with_glow(rgb, grounds if glow else None)
        if density is None:
            lights *= np.float32(0.85)
        return night_rgb(lights, GAIN if gain is None else gain)

    def levels_from(first: int, glow: bool = True) -> list[np.ndarray]:
        """Return the levels from ``first`` on, counted from the 1024 px one."""
        half = drawn(LIT_SIDE // 2, glow)
        if first > 0:
            return lit_levels(half)[first - 1 :]
        return [matched(drawn(LIT_SIDE, glow), half), *lit_levels(half)]

    @functools.cache
    def large() -> bool:
        """Return whether a large car park or pitch lies here, read only where it matters."""
        return large_lots(night_folder, *place)

    file_top = NIGHT_TOP + (smallest and not (tex.zoom == 16 and large()))
    first = level + file_top - NIGHT_TOP - 1  # -1: the 2048 px level
    start = max(0, first)
    rgbs = levels_from(start)
    out = pack / NIGHT_FOLDER / night_name(name)
    ensure_night_neutral(pack)
    out.parent.mkdir(parents=True, exist_ok=True)
    if not any(lv.any() for lv in rgbs):  # no light: the black name, which takes no disk
        from .names import NightPool

        NightPool(pack).replace(0, out)
        return False
    dark = tex.zoom - 16
    near = levels_from(start, glow=False) if first < dark and large() else rgbs
    bare = max(0, dark - start)
    rgbs = [*near[:bare], *rgbs[bare:]]
    if first < 0:
        rgbs.insert(0, doubled(near[0]))
    levels = [warm_bc1(encode_bc1(lv)) for lv in rgbs]
    # its larger levels are a hole in the file, which reads as black and costs nothing to read
    write_sparse(out, file_top + level, levels, file_top=file_top)
    return True


def night_batch(jobs: list[tuple]) -> list[tuple]:
    """In a night process: the night textures of a job, one after the other. ``jobs``: (pack,
    name, level, the DSFs of its squares, its density grid or None, the lights' gain, apart, the
    night files' folder or None) each. Returns (name, seconds, whether it holds lights) each, or
    (name, the error, False) for one that failed."""
    out: list[tuple] = []
    for pack, name, level, dsfs, grid, gain, apart, files in jobs:
        t = time.monotonic()
        try:
            lit = make_night(Path(pack), name, level, dsfs, grid, gain, apart, files)
        except Exception as e:  # the other textures are made all the same
            out.append((name, f"{type(e).__name__}: {e}", False))
        else:
            out.append((name, time.monotonic() - t, lit))
    # forget the reads that failed, so that their squares are read again at their next job
    for key in [k for k, roads in _ROADS.items() if isinstance(roads, Exception)]:
        del _ROADS[key]
    return out


def _pool(size: int):
    """The night's processes: ``size`` of them, forked as the encoders are (orthostudio.live.pools:
    never from Live's own process), at their lower priority."""
    from . import pools
    from .texture import worker_ignores_ctrl_c

    return ProcessPoolExecutor(size, initializer=worker_ignores_ctrl_c, mp_context=pools.context())


class NightWork:
    """The streamer's night textures: which are wanted, being made, made; one rule in
    :meth:`pump`."""

    def __init__(
        self,
        pack_dir: Path,
        global_scenery: Path | None,
        overlays: Path | None,
        grids: Iterable[Path],
        log: Callable[[str], None] = print,
        make_pool: Callable[[int], Any] | None = None,
        prefs: Path | None = None,
        gain: float | None = None,
        lights: bool = True,
        files: NightFiles | None = None,
    ):
        self.pack_dir = pack_dir
        # downloads each square's night file before its textures are drawn; None draws from the
        # grids alone
        self.files = files
        self._files_at: tuple[int, int] | None = None  # the square whose files were last asked
        self._file_awaited: dict[tuple[int, int], float] = {}  # since when each square waits
        self.global_scenery = global_scenery
        self.overlays = overlays
        self.grids = list(grids)  # where the density grids are: each region's night folder
        self.log = log
        self.prefs = prefs  # X-Plane's Freeflight.prf: the time of a start
        self.gain = gain  # the lights' strength (orthostudio.live.night.LIGHTS); None: GAIN
        # off in the settings while the pack's terrain files still name night textures (turned off
        # while X-Plane ran, region.set_night): none made, those there counted and followed
        self.lights = lights
        # the level each night texture holding lights was made from (kept in the textures'
        # record): what came back from its job; gone once put back black with none running
        # (Windows refusing it: still lit). Counted with those being made (:meth:`counted`)
        self.lit: dict[str, int] = {}
        self.team = 1  # the processes at a start at night: Live's encoders (the streamer's)
        self.top_of: Callable[[str], int] = lambda name: 0  # a file's sharpest level (streamer's)
        # the distance in km within which X-Plane reads a level, given its zoom (the streamer's)
        self.reads_km: Callable[[int, int], float] = lambda level, zoom: 0.0
        # a texture whose day file went: its night's name dropped with its land .ter, by the
        # squares' files (the streamer's: orthostudio.live.names.Names.day_gone)
        self.day_gone: Callable[[str], None] = lambda name: None
        # given the squares whose night file came, to place their lights (Names.lights_came)
        self.lights_came: Callable[[set], None] = lambda squares: None
        self.night = False
        self.known = False  # X-Plane's time read once (:meth:`_set_night`): night or day is known
        self.lock = threading.Lock()
        self.wanted: dict[str, int] = {}  # name: the level its night is wanted from
        self.running: dict[str, int] = {}
        self.made: dict[str, int] = {}  # with lights or none: kept in the record (:meth:`record`)
        self.changed: set[str] = set()  # made neutral or coarser while its night was being made
        self._outdated: set[str] = set()  # being made when its square's night file came
        self.tries: dict[str, int] = {}
        self.this_session: set[str] = set()  # those made since Live started, for its log
        self.failed = 0
        self.seconds = 0.0
        self.broken = False  # processes lost too often: no more night for the flight
        self.closed = False
        # whether Live is paused (the streamer's): no process, those under way ended, what they
        # made recorded; the textures wanted stay wanted, made once it resumes
        self.resting: Callable[[], bool] = lambda: False
        self._make_pool = make_pool or _pool
        self._pool: Any = None
        self._size = 0
        self._jobs: dict[Any, int] = {}  # each pool's jobs not ended yet
        self._ended: list[tuple] = []  # (future, its names and levels, its pool): pump reads them
        self._lost: list[float] = []
        self._pumped = 0.0
        self.roads_cap = ROADS_KEPT_MB * 10**6  # the streamer's share for them (ROADS_SHARE)
        self._pruned = 0.0
        self._at: tuple[float, float] | None = None  # where the aircraft is
        self._textures: dict[str, Texture | None] = {}
        self._dsfs: dict[tuple[int, int], Path | None] = {}
        # :meth:`_drawn_from`, read once, and again when its square's night file comes
        self._drawn: dict[tuple[int, int], str] = {}
        self._pool_names: NightPool | None = None
        # a start: where, X-Plane's squares round it, since when only its nights are awaited
        self.start_at: tuple[float, float] | None = None
        self._window: set[tuple[int, int]] | None = None
        self._waited_since: float | None = None
        self.gave_up = False
        self.waiting = False  # the start waits for its photos or its night textures: the team
        if read_map() is None:
            self.log("the night map is missing or damaged: every texture gets a night one")

    # --- from one start of Live to the next ------------------------------------------------

    def record(self, saved: str) -> dict[str, Any]:
        """For the textures' record saved at ``saved``: the night textures made, each with its level
        and whether it has lights, and what their squares were drawn from (:meth:`_drawn_from`)."""
        with self.lock:
            made = {name: [level, name in self.lit] for name, level in self.made.items()}
            drawn = {square_name(*sq): what for sq, what in self._drawn.items()}
        return {"saved": saved, "made": made, "drawn": drawn}

    def recall(self, meta: dict[str, Any]) -> None:
        """The night textures of the textures' record ``meta`` still made (:meth:`record`): their
        squares would be drawn from the same now, and the file of one with lights has them still.
        None from a record an older Live saved since: it does not follow them. Those that may hold
        no light are left out."""
        from .names import NIGHT_BLACK, _inodes

        nights = meta.get("nights")
        if not isinstance(nights, dict) or nights.get("saved") != meta.get("updated"):
            return
        dark = _inodes(self.pack_dir, NIGHT_BLACK)
        made = {name: how for name, how in nights["made"].items() if may_hold_light(name)}
        for name, (level, lights) in made.items():
            same = all(
                nights["drawn"].get(square_name(*sq)) == self._drawn_from(sq)
                for sq in self._squares(name)
            )
            if same and (not lights or self._holds_lights(name, dark)):
                self.made[name] = level
                if lights:  # counted, whatever the record's other list says
                    self.lit.setdefault(name, level)
        if made:
            self.log(f"night textures made before: {len(self.made)} of {len(made)} kept")

    def _file(self, name: str) -> Path:
        """``name``'s night file."""
        from orthostudio.textures.ter import night_name

        from .region import NIGHT_FOLDER

        return self.pack_dir / NIGHT_FOLDER / night_name(name)

    def _holds_lights(self, name: str, dark: set[tuple[int, int]]) -> bool:
        """Whether ``name``'s night file is there and is none of the black ones, ``dark``."""
        try:
            st = os.stat(self._file(name))
        except OSError:
            return False
        return (st.st_dev, st.st_ino) not in dark

    @staticmethod
    @functools.lru_cache(maxsize=1 << 16)
    def _squares(name: str) -> tuple[tuple[int, int], ...]:
        """The squares whose roads a night texture is drawn from."""
        tex = parse_texture_name(name)
        return tuple(sorted(tiles_of(tex))) if tex is not None else ()

    def _drawn_from(self, square: tuple[int, int]) -> str:
        """What a square's night textures are drawn from, read once (and again when its night file
        comes, :meth:`_files_came`): the drawing's version, the lights' strength, its roads' DSF and
        its density grid, by their path, size and time, and its night file's world where it has
        one."""
        from .night import DRAWN

        if square not in self._drawn:
            parts = [str(DRAWN), str(self.gain)]
            for path in (self._dsf(*square), self._grid(*square)):
                try:
                    st = None if path is None else os.stat(path)
                except OSError:
                    st = None
                parts.append("none" if st is None else f"{path} {st.st_size} {st.st_mtime_ns}")
            stamp = self._file_stamp(square)
            if stamp is not None:  # a square without one keeps its night textures
                parts.append(f"night file {stamp}")
            with self.lock:
                self._drawn[square] = " | ".join(parts)
        return self._drawn[square]

    # --- what the streamer says ------------------------------------------------------------

    def want(self, name: str, level: int) -> None:
        """``name``'s night wanted at ``level``, at night only and where it may hold a light; the
        lock is taken only for a change (:meth:`_asked`)."""
        if not self.night or not may_hold_light(name):
            return
        level = max(0, level - max(0, self.top_of(name)))
        if self._asked(name, level):  # read without the lock first
            return
        with self.lock:
            if not self._asked(name, level):
                self.wanted[name] = min(level, self.wanted.get(name, 99))

    def _asked(self, name: str, level: int) -> bool:
        """Whether ``name``'s night is made, being made (not changed meanwhile) or wanted from
        ``level`` or sharper, or was left for the flight after :data:`TRIES` failures."""
        return (
            self.made.get(name, 99) <= level
            or (name not in self.changed and self.running.get(name, 99) <= level)
            or self.wanted.get(name, 99) <= level
            or self.tries.get(name, 0) >= TRIES
        )

    def tick(
        self,
        at: tuple[float, float] | None,
        when: tuple[float, float] | None,
        built: Callable[[], dict[str, int]],
    ) -> None:
        """Where the aircraft is, or the start, and X-Plane's day of the year and UTC hours there
        (``when``, None when not known): when night comes, every texture built is wanted. The
        caller gives the time that is right: in flight X-Plane's own; at a start the one the
        plugin read in X-Plane as it loads it (orthostudio.live.gate), never the one X-Plane sends
        meanwhile, which is the flight before's."""
        if at is not None:
            self._at = at
        if when is None or self._at is None:
            return
        solar = (when[1] + self._at[1] / 15.0) % 24.0  # UTC to the aircraft's solar time
        self._set_night(night_at(when[0], solar, self._at[0]), built, "in X-Plane")
        square = (math.floor(self._at[0]), math.floor(self._at[1]))
        if self.night and self.files is not None and square != self._files_at:
            self._files_at = square  # its night file and its neighbours', for those kept too
            self.files.ask(square)

    def start(
        self, lat: float, lon: float, built: Callable[[], dict[str, int]] | None = None
    ) -> None:
        """A start planned there: night there by the time X-Plane saved for it, its night textures
        then made before X-Plane goes on, those of X-Plane's squares round it
        (:meth:`start_left`)."""
        self.start_at = (lat, lon)
        self._window = xplane_tiles(lat, lon)
        self._waited_since, self.gave_up = None, False
        self.waiting = True
        saved = _solar_at_start(self.prefs) if self.prefs is not None else None
        if saved is not None:
            self._set_night(night_at(*saved, unsure_h=START_UNSURE_H), built, "at the start")

    def arrived(self) -> None:
        """The start is over (X-Plane flies there, or went elsewhere: the streamer's ``arrived``):
        one process again."""
        self.start_at = self._window = None

    @property
    def start_night(self) -> bool:
        """A start that waits for its night textures: at night there, its processes working, not
        given up (:meth:`start_left`); the start's bar counts them only then."""
        return self.start_at is not None and self.night and not self.gave_up and not self.broken

    def named(self) -> bool:
        """Whether the land's terrain files name their night textures that may hold a light now
        (``orthostudio.live.names.Names.named_now``): at night as :func:`night_at` says, from
        :data:`NIGHT_AHEAD_H` before sunset, or while X-Plane's time is not known; with the lights
        off in the settings, never once it is known (:meth:`_set_night`)."""
        return self.night or not self.known

    def busy(self) -> bool:
        """Return whether night textures are being made or will be soon. Those still wanted by day
        do not count, because none is made then."""
        return bool(self.running or (self.wanted and self.night and not self.broken))

    def start_left(self, day_left: int = 0) -> int:
        """Night textures still to make which a start waits for (0 by day): those of X-Plane's
        squares round it, wanted or being made. ``day_left``: the start's day textures still to
        build; once none is, :data:`NIGHT_WAIT_S` at most."""
        if not self.start_night:
            return 0
        with self.lock:
            left = sum(1 for n in {*self.wanted, *self.running} if self._in_window(n))
        self.waiting = left > 0 or day_left > 0
        if left == 0 or day_left > 0:
            self._waited_since = None
            return left
        now = time.monotonic()
        if self._waited_since is None:
            self._waited_since = now
        if now - self._waited_since > NIGHT_WAIT_S:
            self.gave_up, self.waiting = True, False
            self.log(
                f"  the start waits no more for its night textures: {left} not made in "
                f"{NIGHT_WAIT_S:.0f} s, made in flight"
            )
            return 0
        return left

    def back_to_black(self, name: str) -> None:
        """``name`` made neutral or coarser: its night black (:meth:`_black`), made again once
        wanted again (:meth:`want`). One being made meanwhile is not counted made, and is put back
        black once made (:meth:`pump`)."""
        with self.lock:
            self.made.pop(name, None)
            self.wanted.pop(name, None)
            self.tries.pop(name, None)  # asked again, its failures forgotten
            if name in self.running:
                self.changed.add(name)
        self._black(name)

    # --- the one rule ------------------------------------------------------------------------

    def pump(self) -> None:
        """At each turn of the streamer's loop, X-Plane running or not yet: what the processes
        made recorded; as many processes as the moment wants (a team while a start at night waits,
        until it waits for none; one in flight; none by day, nor while Live is paused); and two
        jobs a process, a few textures of a square each (:meth:`_order`). Jobs are given here
        only."""
        now = time.monotonic()
        if now - self._pumped < 0.25:
            return
        self._pumped = now
        self._collect()
        self._files_came()
        if now - self._pruned > 60.0:  # the roads kept within their share
            self._pruned = now
            prune_roads(self.pack_dir / ROADS_FOLDER, self.roads_cap)
        size = 0
        if self.night and not self.broken and not self.closed and not self.resting():
            # the team only while the start waits, so that its memory is freed once it is done
            starting = self.start_at is not None and self.waiting
            size = min(max(1, self.team), TEAM_MAX) if starting else 1
        idle = not self._jobs.get(self._pool)
        if self._pool is not None and self._size != size and (idle or size > self._size):
            # do not wait: its processes end with their jobs, and the next ones can start now
            self._pool.shutdown(wait=False)
            if idle:
                self._jobs.pop(self._pool, None)
            self._pool = None
        if self._pool is None and size:
            try:
                self._pool, self._size = self._make_pool(size), size
            except OSError as e:  # the fork server did not start
                self._lost_one(None, e)
                return
            if size > 1:
                self.log(f"  {size} processes make the start's night textures")
        if self._pool is not None and self._size == size:
            self._give(size)

    def _files_came(self) -> None:
        """Make again the night textures of a square whose night file came, or changed, since they
        were drawn: those made, kept from before or not, and those being made, once they end. Each
        is wanted at the sharpest level it has or is being made at."""
        if self.files is None:
            return
        changed, came = set(), self.files.came()
        if came:  # so that Names places the lights of those already made
            self.lights_came(came)
        for square in came:
            with self.lock:
                before = self._drawn.pop(square, None)
            if before is not None and before != self._drawn_from(square):
                changed.add(square)
        if not changed:
            return
        with self.lock:
            for name in {*self.made, *self.running} - self.changed:
                if changed.isdisjoint(self._squares(name)):
                    continue
                if name in self.running:
                    self._outdated.add(name)
                level = min(self.made.pop(name, 99), self.running.get(name, 99))
                self.wanted[name] = min(level, self.wanted.get(name, 99))

    def _collect(self) -> None:
        with self.lock:
            ended, self._ended = self._ended, []
        black: list[str] = []
        for fut, batch, pool in ended:
            try:
                results = fut.result()
            except BaseException as e:  # its pool lost or closed: the textures given again
                results = None
                if not self.closed:
                    self._lost_one(pool, e)
            with self.lock:
                self._ended_job(pool)
                for i, (name, level) in enumerate(batch):
                    self.running.pop(name, None)
                    outdated = name in self._outdated
                    self._outdated.discard(name)
                    said, lit = (None, False) if results is None else results[i][1:]
                    if name in self.changed:  # neutral or coarser meanwhile: put back black
                        self.changed.discard(name)
                        black.append(name)
                    elif said is None:
                        self.wanted[name] = min(level, self.wanted.get(name, 99))
                    elif isinstance(said, str):
                        self._failed(name, level, said)
                    else:
                        if not outdated:  # drawn before its night file came, so not made
                            self.made[name] = min(level, self.made.get(name, 99))
                        self.tries.pop(name, None)
                        self.this_session.add(name)
                        self.seconds += said
                        if lit:  # its file written again: what it holds now
                            self.lit[name] = level
                        else:  # the black name, which takes nothing
                            self.lit.pop(name, None)
        for name in black:
            with contextlib.suppress(OSError):  # black again at its next eviction
                self._black(name)

    def _ended_job(self, pool: Any) -> None:
        """One job of ``pool`` less, ``self.lock`` held: a pool no longer used forgotten with its
        last."""
        left = self._jobs[pool] = self._jobs.get(pool, 0) - 1
        if left <= 0 and pool is not self._pool:
            del self._jobs[pool]

    def _failed(self, name: str, level: int, error: str) -> None:
        """A night texture that failed, ``self.lock`` held: given again once, then left."""
        self.failed += 1
        tries = self.tries[name] = self.tries.get(name, 0) + 1
        if self.failed <= 5:
            again = "tried again" if tries < TRIES else "left for this flight"
            self.log(f"  the night texture of {name} failed ({error}): {again}")
        if tries < TRIES:
            self.wanted[name] = min(level, self.wanted.get(name, 99))

    def _lost_one(self, pool: Any, why: BaseException) -> None:
        """A process lost (the memory short, or it crashed): its pool closed, a new one made at
        the next turn; past :data:`LOST_MAX` in a minute, no more night for the flight."""
        if pool is not None and pool is self._pool:
            self._pool = None
            pool.shutdown(wait=False, cancel_futures=True)
        elif pool is not None:
            return  # its pool is gone already: one loss, said once
        now = time.monotonic()
        self._lost = [t for t in self._lost if now - t < 60.0] + [now]
        if len(self._lost) > LOST_MAX:
            self.broken = True
            self.log(f"  the night's processes keep stopping ({why}): no more night textures")
        else:
            self.log(f"  a night process stopped ({type(why).__name__}): started again")

    def _give(self, size: int) -> None:
        """Give two jobs to each process, the most urgent textures first (:meth:`_order`). A job
        holds textures of one square, up to :data:`JOB_WORK`, and none that is already being made,
        since two jobs could write it in either order."""
        pool = self._pool
        with self.lock:
            room = 2 * size - self._jobs.get(pool, 0)
            if room <= 0 or not self.wanted:
                return
            free = [n for n in self.wanted if n not in self.running]
        # sorted outside the lock: the streamer's threads want textures meanwhile
        at = self._at or self.start_at
        names = sorted(free, key=lambda n: self._order(n, at))
        coming: dict[tuple[int, int], bool] = {}
        with self.lock:
            order: list[list[tuple[str, int]]] = []
            filling: dict[tuple[int, int] | None, tuple[list[tuple[str, int]], list[float]]] = {}
            open_jobs = 0  # jobs that may take more: none, and no room, the rest waits
            for name in names:
                if len(order) >= room and not open_jobs:
                    break  # stop early rather than walk every texture under the lock
                level = self.wanted.get(name)
                if level is None or name in self.running:  # made neutral meanwhile
                    continue
                if self._files_coming(name, coming):
                    continue
                centre = self._centre(name)
                square = (math.floor(centre[0]), math.floor(centre[1])) if centre else None
                job, work = filling.get(square, (None, [0.0]))
                if job is None or work[0] >= JOB_WORK:
                    if len(order) >= room:
                        continue
                    job, work = [], [0.0]
                    order.append(job)
                    filling[square] = (job, work)
                    open_jobs += 1
                job.append((name, level))
                work[0] += _work(level)
                if work[0] >= JOB_WORK:
                    open_jobs -= 1
            for batch in order:
                for name, level in batch:
                    del self.wanted[name]
                    self.running[name] = level
            self._jobs[pool] = self._jobs.get(pool, 0) + len(order)
        apart = size == 1  # one process lives the whole flight: a DSF read apart (_read_apart)
        for i, batch in enumerate(order):
            jobs = [self._job(name, level, apart) for name, level in batch]
            try:
                fut = pool.submit(night_batch, jobs)
            except Exception as e:  # its pool lost: what is left wanted again
                with self.lock:
                    for _ in order[i:]:
                        self._ended_job(pool)
                    for rest in order[i:]:
                        for name, level in rest:
                            self.running.pop(name, None)
                            self.wanted[name] = min(level, self.wanted.get(name, 99))
                self._lost_one(pool, e)
                return
            fut.add_done_callback(lambda f, b=batch, p=pool: self._end(f, b, p))

    def _end(self, fut: Future, batch: list[tuple[str, int]], pool: Any) -> None:
        """A job ended: said, nothing more (its pool's own thread)."""
        with self.lock:
            self._ended.append((fut, batch, pool))

    # --- helpers ------------------------------------------------------------------------------

    def _set_night(self, night: bool, built: Callable[[], dict[str, int]] | None, why: str) -> None:
        night = night and self.lights
        was, self.night = self.night, night
        self.known = True
        if night and not was and built is not None:
            textures = built()
            for name, level in textures.items():
                self.want(name, level)
            self.log(f"  night {why}: its towns lit first, {len(textures)} textures built")

    def _in_window(self, name: str) -> bool:
        """Whether ``name`` lies in X-Plane's squares round the start (every name, no start)."""
        if self._window is None:
            return True
        centre = self._centre(name)
        return centre is not None and (
            (math.floor(centre[0]), math.floor(centre[1])) in self._window
        )

    def _black(self, name: str) -> None:
        """Make ``name``'s night black, never deleted here, because a square made meanwhile may
        still name it. If its day file is gone, its name goes where its land ``.ter`` is gone,
        else with it (:attr:`day_gone`)."""
        from .names import NightPool

        path = self._file(name)
        if path.exists():
            if self._pool_names is None:
                self._pool_names = NightPool(self.pack_dir)
            self._pool_names.replace(0, path)
            if not (self.pack_dir / "textures" / name).exists():
                self.day_gone(name)
        with self.lock:  # once done (refused, Windows: it still holds its lights), none running
            if name not in self.running:  # (one running writes its lights after: pump then)
                self.lit.pop(name, None)
                self.made.pop(name, None)  # made again while Windows held its file

    def _job(self, name: str, level: int, apart: bool) -> tuple:
        squares = self._squares(name)
        for square in squares:
            self._drawn_from(square)  # before it is read
        dsfs = [str(p) for p in (self._dsf(lat, lon) for lat, lon in squares) if p is not None]
        centre = self._centre(name)
        square = (math.floor(centre[0]), math.floor(centre[1])) if centre is not None else None
        grid = self._grid(*square) if square is not None else None
        files = square is not None and self._file_stamp(square) is not None
        return (
            str(self.pack_dir),
            name,
            level,
            dsfs,
            str(grid) if grid else None,
            self.gain,
            apart,
            str(self.files.folder) if files else None,
        )

    def _dsf(self, lat: int, lon: int) -> Path | None:
        """The DSF with a square's roads: X-Plane's, its Demo Areas' included, else Live's."""
        from orthostudio.dsf.xp12 import global_scenery_dsf
        from orthostudio.model import TileRef

        from .geo import dsf_rel_path

        if (lat, lon) in self._dsfs:
            return self._dsfs[(lat, lon)]
        paths = []
        if self.global_scenery is not None:
            paths.append(global_scenery_dsf(self.global_scenery, TileRef(lat, lon)))
        if self.overlays is not None:
            paths.append(self.overlays / dsf_rel_path(lat, lon))
        found = self._dsfs[(lat, lon)] = next((path for path in paths if path.is_file()), None)
        return found

    def _grid(self, lat: int, lon: int) -> Path | None:
        """The density grid of a square: its night file's where it has one, else the first of
        :attr:`grids`."""
        if self.files is not None:
            has, grid = file_grid(self.files.folder, (lat, lon))
            if has:
                return grid
        file = f"{square_name(lat, lon)}.png"
        return next((d / file for d in self.grids if (d / file).is_file()), None)

    def _file_stamp(self, square: tuple[int, int]) -> str | None:
        """Return the world of a square's night file on the disk, None without one."""
        if self.files is None:
            return None
        return meshstore.folder_state(self.files.folder_of(square))[1]

    def _files_coming(self, name: str, coming: dict[tuple[int, int], bool]) -> bool:
        """Return whether a square of ``name`` still waits for its night file, :data:`FILE_WAIT_S`
        at most, asking for each. ``coming`` keeps the answers of this turn."""
        if self.files is None:
            return False
        now = time.monotonic()
        squares = self._squares(name)
        for square in squares:
            if square not in coming:
                self.files.ask(square)
                waits = self.files.coming(square)
                if waits:
                    waits = now - self._file_awaited.setdefault(square, now) < FILE_WAIT_S
                else:
                    self._file_awaited.pop(square, None)
                coming[square] = waits
        return any(coming[square] for square in squares)

    def _order(self, name: str, at: tuple[float, float] | None) -> tuple:
        """Return the sort key: the start's squares first, then what X-Plane needs soonest."""
        return (not self._in_window(name), self._due(name, self._distance(name, at)))

    def _due(self, name: str, km: float) -> float:
        """Return how many km are left, from ``km`` away, before X-Plane needs a level ``name``
        does not have yet, 0 or less if now. A texture never made counts as having the coarsest
        level, so that the far ones wait."""
        has = self.made.get(name, self.lit.get(name, LOAD_LEVEL))
        texture = self._texture(name)
        if texture is None:
            return km
        return km - self.reads_km(max(has - 1, 0), texture.zoom)

    def late(self) -> int:
        """Return how many textures X-Plane may need now and are still to make. Far ones never made
        do not count."""
        if not self.busy():  # by day none is made
            return 0
        with self.lock:
            left = {*self.wanted, *self.running}
        at = self._at or self.start_at
        return sum(1 for name in left if self._due(name, self._distance(name, at)) <= 0)

    def _texture(self, name: str) -> Texture | None:
        if name not in self._textures:
            self._textures[name] = parse_texture_name(name)
        return self._textures[name]

    def _centre(self, name: str) -> tuple[float, float] | None:
        texture = self._texture(name)
        return texture.center if texture is not None else None

    def _distance(self, name: str, at: tuple[float, float] | None) -> float:
        """Return the distance from ``at`` to ``name``, in km."""
        centre = self._centre(name)
        if centre is None or at is None:
            return 0.0
        return haversine_m(*centre, *at) / 1000.0

    def counted(self) -> dict[str, int]:
        """The night textures the disk counts, at the sharpest level each may hold: those made
        with lights, and those being made, which may be written whatever happens to Live (a job
        that fails writes nothing)."""
        with self.lock:
            out = dict(self.lit)
            for name, level in self.running.items():
                out[name] = min(level, out.get(name, level))
        return out

    def close(self) -> None:
        if self.files is not None:
            self.files.close()
        with self.lock:
            self.closed = True
            made, failed = len(self.this_session), self.failed
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
        if made:
            self.log(f"  {made} night textures made")
        if failed > 5:
            self.log(f"  {failed} night textures failed (the first five are said above)")
