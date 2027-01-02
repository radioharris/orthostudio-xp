# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Stream ortho textures to X-Plane as real files: follow the aircraft, build ahead, rename() in.

Every two seconds the planner takes the aircraft's position, track and speed (X-Plane's UDP;
from its last two positions when X-Plane says no speed while it moves:
:func:`motion_from_positions`) and, for every texture within 300 km, the level X-Plane will read of
it over the next minutes: the rings of ``orthostudio.live.rings`` applied to its distance from the
path ahead. Textures built coarser than that are queued, the most urgent first: those nearest to
the ring where X-Plane will want them.
A builder thread downloads their pieces (the chunk cache, then the downloader), encodes them in a
process pool (``orthostudio.live.pools``: forked by a small process of their own, started again if
it loses one) and replaces each file with rename(). X-Plane opens a texture again for every sharper
level, so it reads the new file at its next ring.

At a flight's start, OrthoStudio XP Live's X-Plane plugin holds X-Plane on its loading screen until
everything it will read there is built (``orthostudio.live.gate``). The streamer starts building
when the user clicks Start Flight. Without the plugin, or after a jump it did not see coming,
X-Plane loaded the area before its textures were there: once everything it may already show is
built, the log says what it read before stays the neutral colour until it loads that place again
(no reload is asked of it).

External views take the camera away from the aircraft, but X-Plane takes each texture's levels
for the aircraft alone, when it loads a flight and as the aircraft moves: a camera taken
kilometres out, near the ground, shows what it took there (2026-10-20).
So nothing is built for the camera: the rings are round the aircraft and its path,
widened by ``reach_km`` (0 by default). At a start, the airport's whole block of ZL18 textures is
built at 4096 px before X-Plane goes on (:meth:`Streamer._airport_block`).

One zoom above the mesh's (AutoOrtho's max_zoom 17, or 19 near airports), a texture's file is
8192 px from the pack's layout on (``orthostudio.live.region``), and X-Plane reads it as such from
the start. Its photos are built as those of a 4096 px file, at the same distances: X-Plane, which
counts a file's levels from its top, reads each level a ring earlier, and finds there its photos
already or, for the far levels, their copy (``orthostudio.live.texture``). The 8192 px level
itself gets its photos, one zoom above the mesh's, 11 % past ring 0 (13.6 km at ZL16, 3.4 km at
ZL18; X-Plane's own near 14 km at ZL16; the rings' margin, at a start too), all around the
aircraft and its path ahead, in three dimensions as X-Plane measures, so not from high up. At a
start, X-Plane waits for all of them. In flight, photos late as X-Plane is about to read them get
the 4096 px level copied up in their place first (:attr:`Streamer.copied_up`): the ortho as at
ZL16, never the neutral colour.
"""

from __future__ import annotations

import contextlib
import heapq
import math
import operator
import os
import queue
import sqlite3
import threading
import time
from collections import ChainMap, Counter, defaultdict, deque
from collections.abc import Callable, Collection, Iterable, Iterator
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import dds, evict, machine, pools, profiler, writes, xpsquares
from .cache import IMAGE, NO_IMAGERY, ChunkCache, Key
from .downloader import BACKUP, FAILED
from .evict import EVICT_SAFE_KM, TARGET, XPlaneWindow, pick, tiles_of, usage, xplane_tiles
from .flightplan import MOVING_MS, FlightPlan, last_plan
from .gate import jump_state
from .geo import bearing_deg, dsf_rel_path, haversine_m, parse_texture_name, tile_name
from .ground import Ground
from .jump import (
    FT_PER_M,
    PSEUDO_POINTS,
    UNDER_WAY,
    JumpRefusedError,
    destination,
    km_a_minute,
    plan_here,
    refusal,
    tod_refusal,
    too_low_for_ground,
)
from .look import DEFAULT_LOOKS, FADED, Look, look_at, season_at
from .mapdata import route_points, shown
from .meshmap import REGION_NAMES, REGION_NAMES_FR, region_of
from .names import (
    KEEP,
    RING,
    Entry,
    Names,
    RegionTextures,
    Square,
    SquareTextures,
    built_files,
    entries_on,
    holds_square,
    named_by,
    own_mesh,
    square_list,
    squares_round,
    wrap,
)
from .nightwork import ROADS_KEPT_MB, NightWork
from .pack import copies_in, live_root, load_built, save_built
from .providers import FILLED, cells_under, covers, has_map, registry, see_through
from .region import (
    NEUTRAL_LEVEL,
    Zooms,
    ensure_neutral,
    front_of_pack,
    neutral_file,
    night_block,
    night_on,
    pack_held,
    soft_banks,
    sources_of_pack,
    ter_lines_on,
    water_record,
)
from .rings import (
    AIRPORT_ZOOM,
    DEFAULT_MARGIN,
    LOAD_LEVEL,
    MIN_LEVEL,
    ring_km,
    screen_scale,
    shown_8192_m,
    top_level_for,
)
from .route import KM_PER_DEG, Route, ahead_km
from .texture import (
    MIN_PHOTO_ZL,
    parent_keys,
    photo_floor,
    piece_keys,
    pieces_of,
    worker_ignores_ctrl_c,
)
from .waterphoto import is_water_name, water_name

PLACEHOLDER_KM = 300.0  # every texture within this has at least its 256 px level
LOAD_KM = (
    230.0  # X-Plane loads a tile's DSF, reading 256 px, from about this far (probe: 130-230 km)
)
# The path ahead the planner looks along, straight on the track, and along the pilot's SimBrief
# route while they fly it (ten minutes until 2026-10-12, which nothing measured as needed). Two
# minutes: the same turning
# flight at ZL17/19, twice each (2026-10-12), had 4 textures' 8192 px photos late with 90 seconds
# and none with two or two and a half minutes, for 6 % and 14 % more downloaded; the frames alike.
# Five minutes made a turn sweep 38 km of path all around the aircraft: 233 textures at 8192 px
# where X-Plane read 133, and the encoding cost frames (the mountain test pair of 2026-09-28).
LOOKAHEAD_MIN = 2.0
# The path ahead bends with the aircraft's turn (path_ahead), followed this far at most, then
# straight on; each plan takes the turn again as it is then. Slower than TURN_MIN_DEG_S, straight.
TURN_MAX_DEG = 180.0
TURN_MIN_DEG_S = 0.3
PATH_STEP_S = 10.0  # a point of the path ahead this often where it bends
PLAN_ASK_EVERY_S = 60.0  # SimBrief is asked for the pilot's last plan at most this often
JUMP_KM = 20.0  # a position this far from the last one is a new start: a teleport, a new flight
PLAN_EVERY_S = 2.0
REPORT_EVERY_S = 1.0  # what the Live window is told, this often
# X-Plane held while Live told it to wait this recently
HELD_FRESH_S = 2.0
WRITES_EVERY_S = 300.0  # what Live wrote, by kind, in the log this often (writes.py)
# what the pack's record says its textures follow (texture.photo_floor): ZL13, ZL14 for the sources
# whose ZL13 is other imagery; a record of before has their far textures built again
PHOTO_FLOOR_RULE = "13-or-source"
# what the pack's record says its textures follow (providers.empty_map): Bing's photos where a
# source has none; a record of before has those textures built again
WHITE_FILL_RULE = FILLED
# pieces awaited this long and none arriving: no internet, X-Plane is let go, after its night
# textures, NIGHT_WAIT_S at most (start_count)
STALL_S = 60.0
PAUSE_UNREAD_S = 10.0  # X-Plane paused for a new start in flight that Live cannot read: let go
# A piece of a texture X-Plane waits for (urgency <= 0), awaited this long: the texture is built
# without it, from the zoom below where it is in, as a piece that failed, and built again later
# with it; at a start, see give_up_stuck.
STUCK_S = 10.0
PATCH_RETRY_S = 60.0  # a texture built without such pieces is built again after this, doubled
PATCH_RETRY_MAX_S = 1800.0  # each time they still do not come, up to this
LEVELS = range(MIN_LEVEL, LOAD_LEVEL + 1)  # -1 (8192 px) to 4 (256 px)
BATCH_PIECES = 1024
WHERE_S = 10.0  # test flights: where the late textures wait, in the log this often (_where_late)
WINDOW_PIECES = 1024  # pieces asked for that may come now (Streamer.holds), across textures
# pieces the builder holds for textures on their way (their photos in memory): past this it takes
# only textures X-Plane may be showing already. It counted textures until 2026-09-30: textures that
# could not be encoded while X-Plane loaded scenery filled it, and urgent ones waited behind them
# (Norway flights: 49 and 103 late 8192 px levels given the copy of their 4096 px one)
HELD_PIECES = 8 * BATCH_PIECES
EVICT_EVERY_S = 10.0
FLUSH_S = 1.0  # between two writes of new pieces to the imagery cache
FLUSH_AT_MOST_S = 30.0  # the same while writes fail
# textures encoded at once while X-Plane flies, all workers while it waits: by default the share of
# a computer of 14 cores, each computer's own from its cores (orthostudio.live.machine)
FLIGHT_ENCODES = 4
# At a start X-Plane is held for, textures go to an encoder in batches of up to this many, this
# many pieces at most (a 4096 px texture alone), each batch one round trip to its encoder
START_BATCH = 8
START_BATCH_PIECES = 256
# At a start X-Plane is held for, a texture waits for its square's files this long at most before
# it is encoded: its water photo's place is then there, and its encoder makes the water photo
FILES_FIRST_S = 30.0
# A start whose squares' grounds are being made shows them first, this share of its bar going with
# them (Arrival.progress)
GROUND_SHARE = 0.3


def _batches(items: list) -> Iterator[list]:
    """``items`` (job, arguments), in their order, in batches of :data:`START_BATCH` textures at
    most and :data:`START_BATCH_PIECES` pieces at most: a texture of more alone."""
    group: list = []
    pieces = 0
    for item in items:
        n = len(item[0].keys)
        if group and (len(group) >= START_BATCH or pieces + n > START_BATCH_PIECES):
            yield group
            group, pieces = [], 0
        group.append(item)
        pieces += n
    if group:
        yield group


def _settle(whole: Future, each: list[Future]) -> None:
    """A batch's textures, each given its own result (``texture.build_jobs``), or the batch's
    failure: their futures are the builder's alone, never cancelled nor set elsewhere."""
    try:
        results = whole.result()
    except BaseException as e:  # its process lost: each of its textures failed with it
        results = [(False, f"{type(e).__name__}: {e}")] * len(each)
    for fut, (ok, got) in zip(each, results, strict=True):
        if ok:
            fut.set_result(got)
        else:
            fut.set_exception(RuntimeError(got))


# 8192 px textures encoded at once at most, each in a process of its own, which ends with it and
# gives its memory back: twelve workers kept 14 GB after such textures, and a user's Mac, short of
# memory, froze X-Plane (2026-09-28). By default a computer of 48 GB's, each one's own from its
# memory.
SHARP_WORKERS = 4
# The photos of the levels this sharp and sharper (4096 and 8192 px) are not kept in the imagery
# cache: the texture built holds them, and they took most of what the cache wrote (2026-09-28).
# Built again after being made coarser, a texture downloads them again, as the first time. One built
# without some of its photos (patchy) retains the good photos so only those missing are fetched
# again.
UNCACHED_FROM = 0
COPY_UP_AT = 1.1  # an 8192 px level not built yet this near where X-Plane reads it: late
# At a start, the airport's block is followed this far from the start at most: airports near each
# other make one block of ZL18 textures (London's), which would grow on and on
BLOCK_KM = 10.0
# the notice worked out again this often over the same square: a region installed meanwhile
NOTICE_AGAIN_S = 30.0
STUTTER_MS = 100  # a frame of X-Plane this long, as its plugin measures it, is logged as a stutter
BETWEEN_S = 5.0  # how often the stream looks at what may change between two flights (own tiles)
# textures made coarser per round, a round every EVICT_EVERY_S: small rounds, never while X-Plane
# loads scenery (only_urgent)
EVICT_BATCH = 50
ROADS_SHARE = 0.05
"""Live's disk space the roads kept for the night take at most, when it is on, and never more than
orthostudio.live.nightwork.ROADS_KEPT_MB (the night's loop keeps them to it): a fixed share of a
200 GB space set 10 GB aside for 1 GB of roads (the review of 2026-11-11). The night textures are
counted each by itself (evict.usage)."""
# textures with wrong photos, or named by a record lost (stale): made neutral a few at a time, at
# most this long every STALE_EVERY_S, those X-Plane may read built again first by the planner
STALE_EVERY_S = 1.0
STALE_WORK_S = 0.2
FRESH_S = (
    2.0  # X-Plane's position is live if it came this recently: X-Plane is running, not loading
)
ELSEWHERE_S = 10.0  # X-Plane flying away from an expected start this long: it is not coming there
LOADING_S = 120.0  # a click on Start Flight this recent: X-Plane is loading that flight
DATAREFS = [
    ("lat", "sim/flightmodel/position/latitude"),
    ("lon", "sim/flightmodel/position/longitude"),
    ("alt_m", "sim/flightmodel/position/elevation"),
    ("gs_ms", "sim/flightmodel/position/groundspeed"),
    ("trk_deg", "sim/flightmodel/position/hpath"),
    ("px", "sim/flightmodel/position/local_x"),
    ("py", "sim/flightmodel/position/local_y"),
    ("pz", "sim/flightmodel/position/local_z"),
    ("vx", "sim/graphics/view/view_x"),
    ("vy", "sim/graphics/view/view_y"),
    ("vz", "sim/graphics/view/view_z"),
    ("agl_m", "sim/flightmodel/position/y_agl"),
    ("win_w", "sim/graphics/view/window_width"),  # X-Plane's image: what the rings scale with
    ("fov", "sim/graphics/view/field_of_view_deg"),
    ("scenery_loading", "sim/graphics/scenery/async_scenery_load_in_progress"),
    # the aircraft's true heading, for the window's map: as X-Plane's, where its track leaves it
    # (wind, the ground, a position set from outside that gives it no speed: a user, 2026-09-29)
    ("hdg_deg", "sim/flightmodel/position/psi"),
    # X-Plane's day of the year and UTC time: the night textures are made from two hours before
    # sunset to sunrise, by the aircraft's solar time (orthostudio.live.nightwork.night_at)
    ("day", "sim/time/local_date_days"),
    ("zulu_s", "sim/time/zulu_time_sec"),
]
# X-Plane loading scenery in flight (its flag above), and this long after: Live works only on what
# X-Plane reads (Streamer.only_urgent), the rest waits. At most YIELD_MAX_S of each load, counted
# again from each move of X-Plane's window while its flag stays up.
YIELD_AFTER_S = 5.0
# ... and lets through what X-Plane will read within this many km of its distance, about a minute at
# cruise
PAUSE_AHEAD_KM = 15.0
YIELD_MAX_S = 120.0
# A test flight's (fly.py --freeze-in-flight, 2026-10-01): Live builds nothing once the aircraft
# flies, paused from the start's end to the path's, only the squares' files X-Plane needs made; to
# see whether X-Plane still waits minutes for a column's third tile without Live's work. Set for
# Live's process by the test flights alone (OSXP_LIVE_FROZEN_IN_FLIGHT).
FROZEN_IN_FLIGHT = os.environ.get("OSXP_LIVE_FROZEN_IN_FLIGHT") == "1"
# Live's pause, asked in its window in flight (Streamer.standby; not orthostudio.live.pause, which
# pauses X-Plane at a new location): no square laid, X-Plane's window alone kept. FINISHING while
# some texture X-Plane will read on the squares it holds, along the way the aircraft flies now, is
# not built; PAUSED (frozen, as a test flight's freeze) while none is; FINISHING again as soon as a
# turn needs more: X-Plane never reads an unbuilt level of Live's ground while Live is paused.
# WAITING while a square Live would lay round the aircraft lacks X-Plane's own scenery
# (Streamer._bare_near), where a pause would leave X-Plane no ground: Live works as without a pause
# until X-Plane has its own all round, then finishes again.
FINISHING, PAUSED, WAITING = "finishing", "paused", "waiting"
# X-Plane's background workers (machine.xplane_pool), read every POOL_EVERY_S in flight: when on
# average over the last POOL_WINDOW readings all but one of them run, Live stops all but what
# X-Plane shows now: nothing downloaded, encoded or made coarser ahead of time. It starts again once
# two and a half of them on average are idle, POOL_HOLD_S at least after it stopped, so that X-Plane
# catches up. X-Plane loads a column only once its workers have done what they were doing (placing
# trees above all): on a hot Mac with Live at work they were all busy 61 % of a flight and before
# each load (6 to 6.9 of 7 running), its tiles 44 to 135 s after the loads began; with Live idle,
# 16 % and 3.1 to 4.5 of 7, its tiles 16 to 85 s; X-Plane alone 13 % (Norway, 2026-10-01). Live
# only holding back what was ahead, its downloads and its main process going on, left them all busy.
# The pause during X-Plane's loads came too late: their backlog was there before the load began.
POOL_EVERY_S = 1.0
POOL_WINDOW = 5
POOL_HOLD_S = 10.0
# the system's word on its memory, read this often in flight (machine.memory_pressure): short of
# it, one texture encoded at once and no 8192 px one ahead of time; very short, only what X-Plane
# reads now
PRESSURE_EVERY_S = 1.0


@dataclass
class Fix:
    lat: float
    lon: float
    alt_m: float = 0.0
    gs_ms: float = 0.0
    trk_deg: float = 0.0
    cam_lat: float | None = None  # the camera, which external views take away from the aircraft
    cam_lon: float | None = None
    agl_m: float = 0.0  # the aircraft's height above the ground
    cam_agl_m: float | None = None  # the camera's
    vs_ms: float = 0.0  # its vertical speed, negative descending (motion_from_positions)


def camera_position(lat: float, lon: float, plane_xyz, view_xyz) -> tuple[float, float]:
    """Where the camera is, from the aircraft's position and both in X-Plane's OpenGL frame
    (x east, y up, z south, metres)."""
    east = view_xyz[0] - plane_xyz[0]
    north = -(view_xyz[2] - plane_xyz[2])
    k = KM_PER_DEG * 1000.0
    return lat + north / k, lon + east / (k * max(0.01, math.cos(math.radians(lat))))


def camera_said(fix: Fix) -> str:
    """Return the camera's position for the log, or "" when unknown or near the aircraft."""
    if fix.cam_lat is None or fix.cam_lon is None:
        return ""
    km = haversine_m(fix.lat, fix.lon, fix.cam_lat, fix.cam_lon) / 1000.0
    return f" (camera {fix.cam_lat:.4f} {fix.cam_lon:.4f}, {km:.1f} km away)" if km > 0.5 else ""


# faster between two positions: a jump, not a flight (Mach 3)
MAX_MOVING_MS = 1000.0


def motion_from_positions(before: Fix | None, before_at: float, fix: Fix, at: float) -> None:
    """``fix``'s vertical speed from its last two heights, and its ground speed and track from its
    last two positions while it moves between them: X-Plane's own do not follow a position set
    from outside (a drone, a replay). X-Plane's own speed and track stay for an aircraft standing
    still between the two (parked, paused), and nothing comes from a jump. No new packet since
    ``before``: its motion as it was worked out."""
    if before is None:
        return
    if at - before_at < 0.5:
        fix.gs_ms, fix.trk_deg, fix.vs_ms = before.gs_ms, before.trk_deg, before.vs_ms
        return
    speed = haversine_m(before.lat, before.lon, fix.lat, fix.lon) / (at - before_at)
    climb = (fix.alt_m - before.alt_m) / (at - before_at)
    if speed >= MAX_MOVING_MS or abs(climb) >= MAX_MOVING_MS:
        return
    fix.vs_ms = climb
    if speed > MOVING_MS:
        fix.gs_ms = speed
        fix.trk_deg = bearing_deg(before.lat, before.lon, fix.lat, fix.lon)


def ahead(fix: Fix, minutes: float) -> tuple[float, float]:
    """Where the aircraft will be in ``minutes`` on its track at its ground speed."""
    return ahead_km(fix.lat, fix.lon, fix.trk_deg, max(fix.gs_ms, 0.0) * minutes * 60.0 / 1000.0)


def path_ahead(fix: Fix, minutes: float, turn_deg_s: float = 0.0) -> list[tuple[float, float]]:
    """The points the aircraft passes in ``minutes`` at its ground speed, from where it is: on
    its track, bending at ``turn_deg_s`` (its turn now, positive to the right) up to TURN_MAX_DEG
    of turn and straight on after, a point every PATH_STEP_S; straight on where it turns slower
    than TURN_MIN_DEG_S."""
    if abs(turn_deg_s) < TURN_MIN_DEG_S:
        return [(fix.lat, fix.lon), ahead(fix, minutes)]
    points = [(fix.lat, fix.lon)]
    lat, lon, trk, turned, left = fix.lat, fix.lon, fix.trk_deg, 0.0, minutes * 60.0
    while left > 0 and abs(turned) < TURN_MAX_DEG:
        dt = min(PATH_STEP_S, left)
        turn = max(-TURN_MAX_DEG - turned, min(TURN_MAX_DEG - turned, turn_deg_s * dt))
        here = Fix(lat, lon, gs_ms=fix.gs_ms, trk_deg=trk + turn / 2)  # the step's mean track
        lat, lon = ahead(here, dt / 60.0)
        trk, turned, left = trk + turn, turned + turn, left - dt
        points.append((lat, lon))
    if left > 0:
        points.append(ahead(Fix(lat, lon, gs_ms=fix.gs_ms, trk_deg=trk), left / 60.0))
    return points


def cached(rows) -> int:
    """The photos' bytes in rows put in the imagery cache."""
    return sum(len(body) for _, _, body in rows if body)


@dataclass
class _Job:
    """One texture on its way: pieces, then parents for the pieces without imagery, then
    encoding."""

    name: str
    level: int
    urgency: float
    keys: list[Key]
    pieces: dict[Key, bytes | None]
    missing: set[Key]
    parents: dict[Key, bytes | None] = field(default_factory=dict)
    parents_missing: set[Key] = field(default_factory=set)
    stage: str = "pieces"
    # pieces not the source's: the zoom below's where they did not come, or the backup's
    patched: set[Key] = field(default_factory=set)
    lacking: bool = False  # some of them with no photo at all: the zoom below's, or none
    # good pieces not cached yet: cached only if others are missing for rebuilding the texture
    unkept: list[Key] = field(default_factory=list)
    look: Look | None = None  # the colours it was encoded in
    top: int = 0  # its file's sharpest level, and the level it held when sent (writes.py)
    built: int | None = None
    read_now: bool = False  # encoded as one X-Plane reads now (Streamer.choose_encodes)
    squares: frozenset | None = None  # the squares it lies on (Streamer._files_first)
    held_since: float | None = None  # waiting for its square's files since (Streamer._files_first)


class TextureIndex:
    """The region's textures by the 1-degree tile of their centre (``names.Entry``: where each
    is, the files it takes and the regions they come from). From the regions' lists (``region``),
    a tile's worked out the first time it is asked for (``names.SquareTextures``); from names, all
    at once, no files."""

    def __init__(self, textures: Iterable = (), region: RegionTextures | None = None):
        if region is not None:
            self.by_tile: SquareTextures | defaultdict = SquareTextures(region)
            self.zooms, self._count = set(region.zooms), len(region)
            return
        self.by_tile = defaultdict(list)
        for item in textures:
            if isinstance(item, str):
                tex = parse_texture_name(item)
                if tex is None:
                    continue
                lat, lon = tex.center
                item = Entry(item, lat, lon, tex.zoom, 0, {})
            self.by_tile[(math.floor(item[1]), math.floor(item[2]))].append(item)
        self.zooms = {entry[3] for textures in self.by_tile.values() for entry in textures}
        self._count = sum(len(v) for v in self.by_tile.values())

    def __len__(self) -> int:
        return self._count

    def around(self, lat: float, lon: float, km: float) -> Iterator[Entry]:
        """The textures in a box round ``(lat, lon)``, some beyond ``km``, so callers measure
        them; the box goes round at 180 degrees."""
        dlat = km / KM_PER_DEG + 1
        dlon = km / (KM_PER_DEG * max(0.05, math.cos(math.radians(min(89.0, abs(lat) + dlat))))) + 1
        columns = [wrap(c) for c in range(math.floor(lon - dlon), math.floor(lon + dlon) + 1)]
        for tl in range(math.floor(lat - dlat), math.floor(lat + dlat) + 1):
            for tn in columns:
                yield from self.by_tile.get((tl, tn), ())


class Streamer:
    def __init__(
        self,
        pack_dir: Path,
        cache: ChunkCache,
        downloader_factory: Callable,
        max_zoom: int = 16,
        max_zoom_airports: int = 18,
        margin: float = DEFAULT_MARGIN,
        workers: int = 4,
        xplane=None,
        provider: str = "BI",
        disk_budget: int = 20 * 10**9,
        cache_budget: int = 10 * 10**9,
        reach_km: float = 0.0,
        log: Callable[[str], None] = print,
        covered: Collection[tuple[int, int]] = (),
        simbrief_user: str = "",
        overlay_of: Callable[[tuple[int, int]], tuple[Path, Path] | None] | None = None,
        lights_of: Callable[[tuple[int, int]], tuple[Path | None, Path] | None] | None = None,
        installed_here: Callable[[str, tuple[int, int]], bool] = lambda region, square: False,
        tint_8192: bool = False,
        looks: dict[str, Look] | None = None,
        season: str = "summer",
        north: str | None = None,
        flight_encodes: int = FLIGHT_ENCODES,
        sharp_builds: int = SHARP_WORKERS,
        memory_pressure: Callable[[], int] = machine.memory_pressure,
        region_lists: Path | None = None,
        night: NightWork | None = None,
        xplane_squares: Callable[[], Collection[tuple[int, int]]] | None = None,
        screen: tuple[float, float] | None = None,
    ):
        """``downloader_factory(on_piece)`` makes the downloader
        (``orthostudio.live.downloader.Downloader``) the
        builder feeds: ``submit(key, priority)``, ``close()``, and its counters. ``region_lists``:
        where each region's textures are kept from one start to the next (``names.one_region``).
        ``looks``: each season's colours (``orthostudio.live.look``); ``season``: the one the
        textures are built in, until :meth:`choose_season` changes it, and ``north``: the northern
        hemisphere's, when each texture follows its own latitude. ``overlay_of``: where a
        square of Live's own mesh has its overlay put, (its source, its place), by a start's rule
        (``session._overlay_of``); None: none. ``lights_of``: a square's night lights, (their
        source, None until its night file comes, their place), by a start's rule too
        (``session._lights_rule``); None: none. ``installed_here``: whether a region of Live's
        own mesh has a square on the disk, for the notice where none is under the aircraft
        (:meth:`notice_at`). ``xplane_squares``: the squares X-Plane has scenery of on this
        computer, read once as the stream starts, in a thread of its own
        (:meth:`_read_xplane_squares`), for Live's pause (:meth:`_bare_near`); None, or not read:
        the pause waits wherever Live lays its ground. ``screen``: the width and the field of view
        of X-Plane's image as its settings give them, for a pack X-Plane has not flown yet."""
        self.pack_dir = pack_dir
        # the disk's step for the night textures, set at the start (region.compress_nights)
        self.night_block = night_block(pack_dir)
        self.cache = cache
        self.downloader_factory = downloader_factory
        self.downloader = None
        self.provider = provider
        self.from_cache = 0
        self.pieces_pending = 0
        self.max_zoom = max_zoom
        self.max_zoom_airports = max_zoom_airports
        self.margin = margin
        self.reach_km = reach_km  # how far from the aircraft an external view may take the camera
        self.workers = workers
        # this computer's share while X-Plane flies, and of 8192 px builds (live.machine)
        self.flight_encodes = flight_encodes
        self.sharp_builds = sharp_builds
        self._memory_pressure = memory_pressure
        self.pressure = machine.NORMAL  # the system's word on its memory, in flight
        self._pressure_at = -PRESSURE_EVERY_S
        self.xp = xplane  # anything with .command(name): the UDP link, or a test's stand-in
        self.log = log
        self.tint_8192 = tint_8192  # the test: the 8192 px levels built pink (texture.tinted)
        # X-Plane flies (not waiting on a start, not away): the encoders leave it its cores
        self.flying = False
        self.starting = False  # the plugin holds X-Plane, at a start or a jump: expect to arrived
        # the plugin holding X-Plane on its loading screen for it, not a jump in flight: the
        # squares' files before their textures, those in batches
        self.start_held = False
        self.jumping = False  # whether the plugin holds X-Plane for a jump
        self.early: set[Square] = set()  # the squares to make early, at the top of descent
        self.at_rest = False  # whether Live had finished all its work when the last plan began
        # when squares stop waiting for their masks (xpsquares.MASKS_WAIT_S), except the early ones.
        # Not reset on arrival, because some squares are still being made then
        self.masks_until = 0.0
        self.load_until = 0.0  # monotonic: Live holds back until then (x_plane_loads)
        self._pool: deque[int] = deque(maxlen=POOL_WINDOW)  # X-Plane's workers running, read
        self._busy_since: float | None = None  # monotonic: Live stopped for them then
        self._load_since: float | None = None
        self._load_long = False  # the pause going on passed YIELD_MAX_S: said once
        self._load_cut = False  # the load going on outlasted a pause: said at its end
        self._hold_from: float | None = None  # the pause's start: the flag up, or the window moved
        self._window = XPlaneWindow()  # where X-Plane's window is (follow_window)
        self._last_track: tuple[float, float] | None = None  # (time, track) of the last plan
        self.encoding_now = 0  # textures being encoded, for the log of a stutter
        self.ready_now = 0  # textures with all their photos, waiting for an encoder
        self.profiler: profiler.Profiler | None = None  # where the threads spend their time
        self.photos_in_names: frozenset[str] = frozenset()  # all their photos: waiting or encoded
        # 8192 px levels whose photos are late: the 4096 px level copied up into them meanwhile
        # (orthostudio.live.texture.copy_up), so that X-Plane never reads the neutral colour there
        self.to_copy: set[str] = set()
        lost: list[str] = []  # why the record did not read, when it did not
        self.meta = load_built(pack_dir, damaged=lost.append)
        self.built: dict[str, int] = dict(self.meta.get("textures", {}))
        # recorded with them: on the disk until their file is written again (evict.usage)
        self.copied_up: set[str] = set(copies_in(self.meta))
        # the water photos holding a photo (orthostudio.live.waterphoto), by the level of the land
        # they follow, a stale texture's too: on the disk with it (evict.usage)
        water = self.meta.get("water")
        self.water: dict[str, int] = {
            n: lv
            for n, lv in (water if isinstance(water, dict) else {}).items()
            if isinstance(lv, int)
        }
        self._water_said = False  # a water photo that could not be made, said once
        self.built_version = 0  # one more at each change of built: the window's map
        # built without some of the source's photos (the zoom below's, or the backup's): when to
        # build them again, how many times, and whether some photo lacks (not only the backup's
        # in place of the source's), as the record says (each lacking where it has no such list)
        lacking = self.meta.get("lacking")
        lacking = None if not isinstance(lacking, list) else set(lacking)
        self.patchy: dict[str, tuple[float, int, bool]] = {
            n: (0.0, 0, lacking is None or n in lacking)
            for n in self.meta.get("patchy", [])
            if n in self.built
        }
        self.seen: dict[str, float] = dict(
            self.meta.get("seen", {})
        )  # when a built texture was last in reach
        # The seasons' colours (orthostudio.live.look). ``north``: the season in the northern
        # hemisphere, each texture then in the colours of its own latitude; None: ``season``'s
        # colours everywhere, as chosen in the settings.
        self.looks: dict[str, Look] = {**DEFAULT_LOOKS, **(looks or {})}
        self.season, self.north = season, north
        self._season_said: tuple[str, str] | None = None  # the last start's in the log, and why
        self._looks_of: dict[str, Look] = {}  # look_of's answers, for this season
        # Built textures in other colours than their place's now, and which. Kept for the season
        # they suit, but built again where X-Plane needs them now. None: colours unknown.
        self.other_look: dict[str, Look | None] = {}
        # Textures to build again whatever the season: their files are made neutral (drop_stale)
        self.stale: dict[str, int] = {
            n: lv for n, lv in self.meta.get("stale", {}).items() if isinstance(lv, int)
        }
        if lost:  # what it named, on the disk still: uncounted, never freed otherwise
            n = self._make_stale(dict.fromkeys(built_files(pack_dir), 0))  # level read nowhere
            log(
                f"{lost[0]}: {n} textures built before counted stale, built again as X-Plane "
                "needs them, the others made neutral again"
            )
        self._sort_looks(self._recorded_looks())
        if self.other_look:
            log(f"season {season}: {self._other_said()}")
        if rewritten := self._written_since_saved():
            log(
                f"Live did not close properly: {len(rewritten)} textures may be in the wrong "
                "colours, built again where X-Plane needs them"
            )
            self.other_look.update(dict.fromkeys(rewritten))
        if self.meta.get("photo_floor") != PHOTO_FLOOR_RULE and self.built:
            # built before the floor (texture.MIN_PHOTO_ZL): the far ones from Bing's ZL12, of
            # other colours, built again as X-Plane comes; the sharper ones are right as they are
            coarse = {
                n: lv
                for n, lv in self.built.items()
                if lv >= 0 and (t := parse_texture_name(n)).zoom - lv < photo_floor(t.provider)
            }
            if coarse:
                log(
                    f"{len(coarse)} textures built from photos coarser than their source's floor "
                    f"(ZL{MIN_PHOTO_ZL}, ZL14 for some), of other colours: built again as X-Plane "
                    "comes"
                )
                self._make_stale(coarse)
        # the dates differ when an older version has built textures since
        if (
            self.meta.get("white_fill") != [WHITE_FILL_RULE, self.meta.get("updated")]
            and self.built
        ):
            # texture names do not say which source built them, so pick them by place: those in
            # a map's bounds where it says border or none
            mapped = [p for p in registry().values() if has_map(p)]
            white = {
                n: lv
                for n, lv in self.built.items()
                if (t := parse_texture_name(n)) is not None
                and any(
                    covers(p, t.x >> 4, t.y >> 4, t.zoom - 4)
                    and (c := cells_under(p, (t.zoom - 4, t.x >> 4, t.y >> 4))) is not None
                    and bool((c > 0).any())
                    for p in mapped
                )
            }
            if white:
                log(
                    f"{len(white)} textures where a source has a map of where it has no photo: "
                    "built again as X-Plane comes, Bing's photos there"
                )
                self._make_stale(white)
        self.disk_budget = disk_budget
        self.cache_budget = cache_budget
        self._cache_size = 0  # the imagery cache's disk, as the last eviction round measured it
        self.evicted = 0
        self.cache_freed = 0
        self._cache_faults: set[str] = set()  # errors already in the log
        # the region's textures, from its regions' terrain folders: the pack makes their files per
        # square round the aircraft (orthostudio.live.names)
        self.sources = sources_of_pack(pack_dir)
        per_square = bool(self.sources)
        t0 = time.monotonic()
        region = (
            RegionTextures(
                self.sources,
                lists=region_lists,
                front=front_of_pack(pack_dir),
                held=pack_held(pack_dir),  # a flight uses the squares its pack was set up with
            )
            if per_square
            else None
        )
        self.region = region
        # the ground's highest point near the path and round an airport's textures, for the
        # 8192 px photos (height_passing) and an airport's every level (airport_km)
        self.ground = Ground(self._dsf_for)
        # a start's longest step where a disk is slow: its time, for the log (session.follow)
        self.region_note: str | None = None
        if region is not None:
            listed = ", ".join(source.name for source in region.listed)
            folders = "its folder" if len(region.listed) == 1 else "their folders"
            unkept = region.keep_error
            self.region_note = (
                f"the regions' {len(region)} textures in {time.monotonic() - t0:.1f} s: "
                + (f"{listed} listed from {folders}" if listed else "read from their lists")
                + (f" (a list could not be kept: {unkept})" if unkept else "")
            )
        self.index = (
            TextureIndex(region=region)
            if region is not None
            else TextureIndex(
                e.name
                for e in os.scandir(pack_dir / "textures")
                if e.name.endswith(".dds") and not is_water_name(e.name)
            )
        )
        others = region.others if region is not None else None  # the rest of it freed
        # the zoom set: each texture's file is laid out for it (region.relayout), smaller below the
        # mesh's zoom, 8192 px one zoom above
        self.zooms = Zooms(max_zoom, max_zoom_airports)
        self._tops: dict[str, int] = {}  # each texture's file size, once known (top_of)
        for top in {self.zooms.top(z) for z in self.index.zooms}:  # the neutral of every size
            ensure_neutral(pack_dir, top)  # a file may take (one of a region come later: names)
        # the pilot's last SimBrief plan, the path ahead while the aircraft is on it
        self.simbrief_user = simbrief_user.strip()
        self.flight_plan: FlightPlan | None = None
        # a jump the window asked (orthostudio.live.jump): where it is, and whether one can be
        # made now, as the plugin's last ASK said (None: no plugin that can jump spoke)
        self.jump: dict = {"state": "idle"}
        self.jump_can: dict | None = None
        # Live's pause (begin_standby): None, FINISHING, PAUSED or WAITING; the textures still to
        # finish as the last plan counted them
        self.standby: str | None = None
        self.standby_left = 0
        self._xplane_squares = xplane_squares
        self._xplane_has: frozenset[tuple[int, int]] = frozenset()  # none known until read
        self.on_route = False
        self._plan_asked = -math.inf
        # X-Plane's image, the last it said, from one run to the next: every ring scales with it
        self.screen: dict | None = None
        self.scale = 1.0
        said = self.meta.get("screen")
        if isinstance(said, dict):
            self.set_screen(said.get("width"), said.get("fov"), quiet=True)
        elif screen is not None:  # until X-Plane says it: the record keeps only what it said
            self.scale = screen_scale(*screen)
            if self.scale > 1.05:
                log(
                    f"  X-Plane's image, from its settings: {screen[0]:.0f} px, field of view "
                    f"{screen[1]:.0f} deg (distances x{self.scale:.2f})"
                )
        # squares whose ground X-Plane takes from the user's own tiles (orthostudio.live.covered):
        # a texture only there is never read, and never built
        self.covered = set(covered)
        self.theirs = self._theirs(self.covered)
        # where no region of Live's mesh on the disk has the square below: the region to install,
        # for the window and X-Plane (notice_at)
        self.installed_here = installed_here
        self.notice: dict | None = None
        self._notice_square: tuple[int, int] | None = None
        self._notice_at = 0.0  # when the notice was last worked out (time.monotonic)
        self.lock = threading.Lock()
        self._named: dict[tuple[int, int], tuple[int, frozenset[str]]] = {}  # shows, by square
        self.queue: dict[str, tuple[float, int]] = {}  # name -> (urgency km, level)
        self.in_flight: dict[str, tuple[float, int]] = {}
        self.stop = threading.Event()
        self.read_early = False
        self.last_fix: Fix | None = None
        self.done = Counter()
        self.patched_built = 0  # of them, built without some pieces: built again later
        self.errors = 0
        self.crashed: BaseException | None = None
        self.last_progress = time.monotonic()  # a piece arrived, or none was awaited
        self._thread: threading.Thread | None = None
        # the plans begun, and the number of the last one done (plans)
        self._plans_begun = self._plans_done = 0
        # the squares of X-Plane's own mesh made on this computer, in Live's disk space whatever
        # the mesh; where Live streams onto it, made as their files go in
        self.xplane_mesh = xpsquares.Maker.among(
            self.sources,
            live_root(),
            region.owner if region is not None else (lambda square: None),
            self.index.by_tile.add if region is not None else (lambda square, i: None),
            log,
            self.plans,
            soft_banks=soft_banks(pack_dir),
            wait_until=lambda: self.masks_until,
            early=lambda square: square in self.early,
            at_once=self.squares_at_once,
        )
        # the files of the squares round the aircraft, a start and the camera (_want_squares)
        self.names: Names | None = None
        if others is not None:
            self.names = Names(
                pack_dir,
                self.index.by_tile,
                self.sources,
                self.top_of,
                self.lock,
                busy=self._holds,
                forget=self._forget_missing,
                log=log,
                others=others,
                building=lambda name: name in self.in_flight,  # taken: being written soon
                level_of=self.built.get,
                refit=self._refit,
                # as the pack's .ter files say, not as the settings, which may change while
                # X-Plane runs; the same for the decal and the roughness
                lines=ter_lines_on(pack_dir),
                night=night_on(pack_dir),
                # the same for the water: what the pack's record says its terrain files name
                water=water_record(pack_dir),
                watered=self._watered,
                # a square's DSF after its files, its overlay with them, whatever mesh gives it
                ground=region.dsf_of if region is not None else (lambda square: None),
                overlay=overlay_of or (lambda square: None),
                lights=lights_of or (lambda square: None),
                come=self.xplane_mesh.come,
            )
            self.names.x_plane_may_load = self.x_plane_may_load
        self.night = night  # the night textures of Live's textures (live.nightwork)
        if night is not None:
            night.team = self.workers  # the start's team: as many as the encoders, idle by then
            night.top_of = self.top_of  # its levels counted from its file's top, as X-Plane does
            night.reads_km = self.reads_km  # to make the most urgent ones first
            night.resting = lambda: self.standby == PAUSED  # none made while Live is paused
            if self.names is not None:  # a night whose day file went: its name with its .ter
                night.day_gone = self.names.day_gone
                self.names.named_now = night.named  # the land's .ter: near night alone
                night.lights_came = self.names.lights_came  # their lights with them
            lit = self.meta.get("lit")
            night.lit = dict(lit) if isinstance(lit, dict) else {}  # made before (evict.usage)
            night.recall(self.meta)
        self._points: dict[str, tuple[float, float]] = {}  # "aircraft", "start", "hold"

    # --- the season ---------------------------------------------------------------------------

    def look_of(self, name: str) -> Look:
        """The colours texture ``name`` is to be in this season, by its own latitude."""
        if self.north is None:
            return self.looks.get(self.season, Look())
        look = self._looks_of.get(name)
        if look is None:
            tex = parse_texture_name(name)
            lat = tex.center[0] if tex is not None else 0.0
            look = self._looks_of[name] = look_at(self.looks, self.north, lat)
        return look

    def _colours_by_place(self) -> list[Look]:
        """This season's colours from south to north, every step of the fade."""
        if self.north is None:
            return [self.looks.get(self.season, Look())] * (int(FADED) * 4 + 1)
        return [look_at(self.looks, self.north, lat / 2) for lat in range(-60, 61)]

    def _recorded_looks(self) -> dict[str, Look | None]:
        """The colours each built texture is in, as the record says. A record of before the
        seasons: as delivered. Unknown (None) for some if an older Live saved the record since: it
        may have built them again."""
        recorded = self.meta.get("look")
        most = Look(*recorded) if isinstance(recorded, list) and len(recorded) == 5 else Look()
        looks: dict[str, Look | None] = dict.fromkeys(self.built, most)
        known = self.meta.get("other_looks_with") == self.meta.get("updated")
        for values, names in self.meta.get("other_looks", []):
            look = Look(*values) if known and values is not None else None
            looks.update((name, look) for name in names if name in self.built)
        return looks

    def _looks_now(self) -> dict[str, Look | None]:
        """The colours each built texture is in. Under ``self.lock``."""
        return {
            n: self.other_look[n] if n in self.other_look else self.look_of(n) for n in self.built
        }

    def _sort_looks(self, looks: dict[str, Look | None]) -> None:
        """``other_look`` made from the colours each texture is in. Under ``self.lock``."""
        self.other_look = {n: look for n, look in looks.items() if look != self.look_of(n)}

    def _other_said(self) -> str:
        return (
            f"{len(self.other_look)} textures built in another season kept, built again only where "
            "X-Plane needs them."
        )

    def _written_since_saved(self) -> list[str]:
        """After a crash, the built textures whose files are newer than the record: it may give
        them the wrong colours and level. Empty if Live closed: its last save is complete."""
        updated = self.meta.get("updated")
        if not self.built or not updated or self.meta.get("closed_with") == updated:
            return []
        try:
            saved = datetime.strptime(updated, "%Y-%m-%dT%H:%M:%S%z").timestamp()
        except ValueError:
            return []
        newer = []
        for name in self.built:
            with contextlib.suppress(OSError):  # its file gone: _forget_missing
                if os.stat(self.pack_dir / "textures" / name).st_mtime >= saved:
                    newer.append(name)
        return newer

    def _mark_open(self) -> None:
        """The record no longer says Live closed: a crash before the next save is then noticed."""
        meta = load_built(self.pack_dir)
        if meta.pop("closed_with", None) is None:
            return
        try:
            save_built(self.pack_dir, meta)
        except OSError as e:
            self.log(f"  Live's record of its textures not saved ({e}): saved whole next time")

    def _looks_record(self) -> tuple[Look, list[tuple[list[float] | None, list[str]]]]:
        """For the record: the colours most textures are in, and the others' names by colours.
        Unknown (None) for one being built again: its file may be written already. Under
        ``self.lock``."""
        groups: dict[Look | None, list[str]] = defaultdict(list)
        for name, look in self._looks_now().items():
            again = name in self.other_look and name in self.in_flight
            groups[None if again else look].append(name)
        known = [look for look in groups if look is not None]
        most = max(known, key=lambda look: len(groups[look]), default=Look())
        return most, [
            (None if look is None else list(look.values()), names)
            for look, names in groups.items()
            if look != most
        ]

    def _make_stale(self, names: dict[str, int]) -> int:
        """Textures ``names`` forgotten as built, their files kept until built again or made
        neutral (:meth:`drop_stale`): built from photos below the floor, or named by a record
        lost. Under ``self.lock`` once the streamer runs. Returns how many."""
        self.stale.update(names)
        for name in names:
            self.built.pop(name, None)
            self.other_look.pop(name, None)
            self.seen.pop(name, None)
            self.patchy.pop(name, None)
            self.copied_up.discard(name)
            self.to_copy.discard(name)
        self.built_version += 1
        return len(names)

    def choose_season(self, season: str, why: str, north: str | None = None) -> bool:
        """Build in ``season`` from now on, or with ``north`` in the season of each texture's own
        latitude (``season``: the start's). Textures in other colours stay on the disk, built again
        only where X-Plane needs them: far levels from the imagery kept, 4096 and 8192 px ones
        downloaded again (``UNCACHED_FROM``). Chosen at a start, never in flight (the user,
        2026-10-13): called as a start is expected, more than once for some: the log says each
        season and its reason once. Whether any colours changed."""
        with self.lock:
            before, looks = self._colours_by_place(), self._looks_now()
            self.season, self.north = season, north
            changed = self._colours_by_place() != before
            if changed:
                self._looks_of = {}
                others = set(self.other_look)
                self._sort_looks(looks)
                back = len(others - set(self.other_look))
                said = f"{self._other_said()} {back} built in this one before used again."
            else:
                said = "the colours of each place stay as they were"
        if changed or self._season_said != (season, why):
            self.log(f"season {season} ({why}): {said}")
        self._season_said = (season, why)
        return changed

    def season_here(self) -> str:
        """The season where the aircraft is, for the window."""
        fix = self.last_fix
        if self.north is None or fix is None:
            return self.season
        return season_at(self.north, fix.lat)

    def drop_stale(self, budget_s: float = STALE_WORK_S) -> int:
        """Files of stale textures (:meth:`_make_stale`) made neutral again, as the disk budget
        does (:meth:`evict`), for at most ``budget_s``: the disk they take is no longer counted.
        Never one queued or building: the planner wants it, and its new file is on its way.
        Builder thread. Returns how many."""
        with self.lock:
            if not self.stale:
                return 0
            busy = set(self.in_flight) | set(self.queue)
            names = [n for n in self.stale if n not in busy]
        t0 = time.monotonic()
        done = 0
        for name in names:
            if time.monotonic() - t0 > budget_s:
                break
            if not self._take(name, NEUTRAL_LEVEL):  # its square sets it, or a build has it
                continue
            try:
                self._neutral(name)
            except OSError as e:
                self.log(f"  could not make {name} neutral again: {e}")
                continue
            finally:
                self._leave_flight(name)
            with self.lock:
                self.stale.pop(name, None)
            done += 1
        return done

    def _night_black(self, name: str) -> None:
        """A texture's night black again (NightWork.back_to_black): a texture made coarser or
        neutral, set to a new zoom's size, or a night texture the disk budget takes on its own.
        Windows refusing a file X-Plane holds open: said, and left as it was."""
        if self.night is None:
            return
        try:
            self.night.back_to_black(name)
        except OSError as e:
            self.log(f"  the night texture of {name} stays as it was: {e}")

    def _neutral(self, name: str) -> None:
        """``name`` back to the neutral texture (its square made: X-Plane may read it), or gone (far
        from every square made), and its night black again, its name gone with its square's
        (NightWork._black): one way for the disk budget and a season's change. Raises ``OSError``
        for the day file; the night's is said and left (Windows refusing a file X-Plane holds
        open), the day texture neutral all the same."""
        from . import waterphoto

        path = self.pack_dir / "textures" / name
        held = self.names is not None and self.names.holds(name)
        if held:
            self.names.pool.replace(self.top_of(name), path)  # type: ignore[union-attr]
            waterphoto.follow(path, None)  # its water photo back to X-Plane's water alone
        else:
            path.unlink(missing_ok=True)
            waterphoto.drop(path)  # and its mask: no square names them
        with self.lock:
            self.water.pop(name, None)
        self._night_black(name)

    # --- the squares' files -------------------------------------------------------------------

    def _holds(self, name: str) -> bool:
        """Under ``self.lock``: whether a texture is built, queued or building, its file never
        taken away with its square's (orthostudio.live.names)."""
        return name in self.built or name in self.queue or name in self.in_flight

    def _refit(self, name: str, level: int) -> None:
        """Under ``self.lock``: a texture set to a new zoom's size as its square was made
        (orthostudio.live.names), the level its new file keeps; its night black
        (:meth:`_night_black`)."""
        if name in self.built:
            self.built[name] = level
            self.copied_up.discard(name)  # its file written again: no copy there any more
            self.water.pop(name, None)  # made again at its size: said by _watered
            self._night_black(name)

    def _watered(self, name: str, level: int) -> None:
        """Under ``self.lock``: a texture's water photo holds its land's photo, from ``level``, as
        its square's files found or made it (orthostudio.live.names): counted (evict.usage)."""
        self.water[name] = level

    def _fitting(self, name: str) -> bool:
        """Whether a texture is being set to a new zoom's size: not written meanwhile."""
        return self.names is not None and name in self.names.fitting

    def _forget_missing(self, name: str) -> None:
        """Under ``self.lock``: a texture recorded as built whose file was gone (taken away by
        hand), its name made again from the neutral texture, is forgotten, so that the planner
        builds it again. Not one the builder wrote over that new name meanwhile, its file its own:
        at a start the names are made while the first textures are built, and 168 good ones were
        built twice (Norway, 2026-09-30)."""
        if name not in self.built:
            return
        if self.names is not None and not self.names.leads_to_neutral(name):
            return
        self.built.pop(name)
        self.other_look.pop(name, None)
        self.seen.pop(name, None)
        self.patchy.pop(name, None)
        self.built_version += 1
        self.log(f"  {name} was built but its file is gone: built again")

    def _want_squares(self, fix: Fix, starting: bool) -> None:
        """The squares whose files the pack holds: X-Plane's window and a ring round the aircraft
        and a start X-Plane is loading, all kept until the flight is there (:meth:`arrived`); the
        rest a ring farther taken away (orthostudio.live.names). While Live's pause holds
        (FINISHING, PAUSED), none made and X-Plane's window round the aircraft alone kept
        (:meth:`begin_standby`); while it waits, as without it. The squares at the top of descent
        are made early, one at a time, when Live has nothing else to do (:meth:`may_prepare`)."""
        if self.names is None:
            return
        if starting:
            self._points["start"] = (fix.lat, fix.lon)
        else:
            self._points["aircraft"] = (fix.lat, fix.lon)
        self._want((fix.lat, fix.lon))

    def _want(self, center: tuple[float, float]) -> None:
        points = list(self._points.values())
        if self.standby in (FINISHING, PAUSED):  # no square laid, X-Plane's window alone kept
            self.names.want(set(), squares_round(points, 0), center)
            return
        near, descent = squares_round(points, RING), self.descent_squares()
        self.early = descent - near
        if self.may_prepare(near):
            near |= self.names.next_to_make(self.early)
        self.names.want(
            near,
            squares_round(points, KEEP) | descent,  # those made early wait for the aircraft
            center,
            first=squares_round(points, 0),  # X-Plane's window before the ring
        )

    def descent_squares(self) -> set[Square]:
        """Return the squares a jump to the top of descent needs, or none if there is no such jump
        on this flight."""
        here, fix = self._points.get("aircraft"), self.last_fix
        if here is None or fix is None:
            return set()
        try:
            to = destination("tod", None, self.flight_plan, *here, fix.trk_deg, fix.gs_ms)
        except JumpRefusedError:
            return set()
        return squares_round([(to.lat, to.lon)], 0, lag=0)

    def may_prepare(self, near: set[Square]) -> bool:
        """Return whether Live may make a square at the top of descent now. Nobody is waiting for
        it, so everything else comes first, including the squares ``near`` the aircraft."""
        return (
            self.on_route
            and "tod" in self.jumps_open()
            and self._load_since is None  # a long load may go on after Live is back to work
            and not self.only_urgent()
            and self.at_rest
            and not self.names.waiting(near, say=False)
        )

    def hold_at(self, lat: float, lon: float) -> None:
        """Where X-Plane says it loads the flight it holds (the plugin's HOLD): its squares made
        too, whatever start the click gave, which a start from the map or a saved situation may
        miss (the review of 2026-09-30)."""
        if self.names is not None:
            self._points["hold"] = (lat, lon)
            self._want((lat, lon))

    def arrived(self) -> None:
        """The start X-Plane loaded is where it flies now, or it did not go there: its squares are
        kept only as the aircraft's."""
        self._points.pop("start", None)
        self._points.pop("hold", None)
        self.starting = self.start_held = self.jumping = False
        if self.night is not None:  # its team, if any, ends with its jobs
            self.night.arrived()

    def grounds_left(self, *points: tuple[float, float]) -> int:
        """At a start the plugin holds X-Plane for, how many of its squares (its window and the
        ring round it) still have their textures unknown, their ground being made from X-Plane's
        mesh on this computer (``xpsquares.Maker.grounds_left``): what it shows first, its
        textures counted once they are all known, never a count going up. Those failing or
        waiting past ``names.GIVE_UP_S`` not counted (``Names.waiting``, unsaid); none at a jump
        or in flight. ``points``: the start's, as :meth:`squares_left`'s."""
        names = self.names
        if not self.start_held or names is None or names.crashed is not None:
            return 0
        squares = names.waiting(squares_round(points, RING), say=False)
        return self.xplane_mesh.grounds_left(squares)

    def squares_at_once(self, square: Square) -> float:
        """Return how many squares may be in progress for ``square`` to be started too."""
        if not self.starting:
            return xpsquares.MAKERS  # X-Plane is flying, so leave it most of the cores
        if self.jumping and square not in self.start_window():
            return 0  # X-Plane does not need this one to finish the jump, so it can wait
        return math.inf  # X-Plane is on hold and needs this square to go on

    def start_window(self) -> set[Square]:
        """Return the squares X-Plane needs around the start or the jump's destination."""
        points = dict(self._points)
        points.pop("aircraft", None)
        return squares_round(points.values(), 0, lag=0)

    def squares_left(self, *points: tuple[float, float]) -> int:
        """How many squares of X-Plane's window round the ``points`` a start waits for have files
        not made yet, which the plugin waits for before it lets X-Plane go: the window X-Plane
        takes at a start, from the aircraft's position (``lag`` 0: 12 squares). None where making
        them failed (``Names.waiting``: the log says it), nor in a pack of before, which has every
        file. Its loading window counts them down once every texture is built."""
        names = self.names
        if names is None or names.crashed is not None:
            return 0
        return len(names.waiting(squares_round(points, 0, lag=0), patient=self.starting))

    # --- planning -----------------------------------------------------------------------------

    def refresh_flight_plan(self) -> None:
        """Ask SimBrief for the pilot's last plan, in a thread of its own, at most once a minute:
        when a flight starts, or X-Plane is found flying somewhere new (a new plan may have been
        made meanwhile). Used only while the aircraft flies it."""
        if not self.simbrief_user or time.monotonic() - self._plan_asked < PLAN_ASK_EVERY_S:
            return
        self._plan_asked = time.monotonic()

        def fetch() -> None:
            plan, why = last_plan(self.simbrief_user)
            if plan is None:
                self.log(f"  SimBrief: {why}; Live looks {LOOKAHEAD_MIN * 60:.0f} s straight ahead")
                return
            known = self.flight_plan
            self.flight_plan = plan
            if known is None or known.points != plan.points:
                self.log(
                    f"  SimBrief: your last plan, {plan.name}: Live follows it while the aircraft "
                    f"is on it"
                )

        threading.Thread(target=fetch, name="live-simbrief", daemon=True).start()

    def set_screen(self, width: float | None, fov: float | None, quiet: bool = False) -> None:
        """X-Plane's image, as it says it (``window_width``, ``field_of_view_deg``): the rings grow
        with it (:func:`orthostudio.live.rings.screen_scale`)."""
        if not width or not fov:
            return
        scale = screen_scale(width, fov)
        before, self.scale = self.scale, scale
        self.screen = {"width": round(width), "fov": round(fov, 1)}
        if not quiet and abs(scale - before) > 0.05:
            self.log(
                f"  X-Plane's image: {round(width)} px, field of view {fov:.0f} deg: X-Plane reads "
                f"4096 px up to {ring_km(0, 16) * scale:.0f} km (distances x{scale:.2f})"
            )

    def set_covered(self, covered: Collection[tuple[int, int]]) -> None:
        """The pilot's own squares changed between two flights (``session.own_ground_watch``)."""
        covered = set(covered)
        theirs = self._theirs(covered)
        with self.lock:
            self.covered, self.theirs = covered, theirs

    def _theirs(self, covered: set[tuple[int, int]]) -> set[str]:
        """The textures whose every square is in ``covered``: X-Plane draws another pack there. A
        texture reaching into another square is built, for that square's sake."""
        out = set()
        for square in covered:
            for name, *_ in self.index.by_tile.get(square, ()):
                tex = parse_texture_name(name)
                south, west, north, east = tex.bounds
                squares = {
                    (lat, lon)
                    for lat in range(math.floor(south), math.ceil(north))
                    for lon in range(math.floor(west), math.ceil(east))
                }
                if squares <= covered:
                    out.add(name)
        return out

    def level_of(self, name: str) -> int:
        """The level built in this season's colours; one in other colours counts as not built."""
        return NEUTRAL_LEVEL if name in self.other_look else self.built.get(name, NEUTRAL_LEVEL)

    def encode_cap(self, held: bool | None = None) -> int:
        """Textures encoded at once: all the workers while X-Plane is away or waits on a jump, two
        batches an encoder's worth at a start it is held for (``submit_ready``),
        this computer's share while it flies (``flight_encodes``), its cores left to it; one while
        the computer is short of memory (:meth:`memory_state`). ``held``: the start's state as
        the caller read it once (``submit_ready``), else read now."""
        held = self.start_held if held is None else held
        if not self.flying:  # a start's in batches (submit_ready): up to two batches an encoder
            return self.workers * START_BATCH * 2 if held else self.workers
        if self.memory_state() >= machine.SHORT:
            return 1
        return min(self.workers, self.flight_encodes)

    @contextlib.contextmanager
    def _cache_may_fail(self) -> Iterator[None]:
        """Go on when the imagery cache cannot be used: its pieces can be downloaded again."""
        try:
            yield
        except sqlite3.Error as e:
            if str(e) not in self._cache_faults:
                self._cache_faults.add(str(e))
                self.log(f"  the photos kept on the disk cannot be used ({e}): Live goes on")

    def cached_pieces(self, keys: Iterable[Key]) -> dict[Key, tuple[int, bytes | None]]:
        """The pieces the cache holds, {key: (status, body)}; never a see-through one kept as a
        photo (``providers.see_through``): asked again, so that Bing completes it."""
        got: dict[Key, tuple[int, bytes | None]] = {}
        with self._cache_may_fail():
            got = self.cache.get_many(self.provider, keys)
        return {k: v for k, v in got.items() if v[0] != IMAGE or not v[1] or not see_through(v[1])}

    def sharp_at_once(self) -> int:
        """How many 8192 px levels are encoded at once: their own pool's size."""
        return min(self.sharp_builds, self.workers)

    def _files_first(self, job: _Job) -> bool:
        """Whether a texture waits for its square's files before it is encoded: at a start X-Plane
        is held for, on a square wanted whose files are not made yet (``Names.awaits_files``),
        :data:`FILES_FIRST_S` at most, never one built before (its file there, of any size)."""
        if not self.start_held or self.names is None or self.xplane_mesh.masks is None:
            return False  # no water photo to make with it: nothing gained by waiting
        if job.name in self.built:
            return False
        if job.squares is None:
            tex = parse_texture_name(job.name)
            job.squares = frozenset(tiles_of(tex)) if tex is not None else frozenset()
        if not self.names.awaits_files(job.squares):
            return False
        now = time.monotonic()
        if job.held_since is None:
            job.held_since = now
        return now - job.held_since < FILES_FIRST_S

    def choose_encodes(
        self,
        ready: list,
        running: Iterable = (),
        skip: Collection[str] = (),
        held: bool | None = None,
    ) -> list:
        """The most urgent of the textures ``ready`` (all their photos in) to encode now, beside
        those ``running`` (their ``read_now`` and ``level``). Those X-Plane reads now (urgency
        <= 0) take every encoder there is, in the pool at X-Plane's own priority
        (``texture.worker_ignores_ctrl_c``), whatever the rest holds. The rest, as many as the
        encoders may take beside them (:meth:`encode_cap`), none while one read now waits for an
        encoder. One budget for all while X-Plane waits on a start (every encoder, two batches
        each at a start it is held for) or the computer is short of memory (one at a time); never
        one waiting for its square's files (:meth:`_files_first`). An 8192 px level in its own pool
        (:meth:`sharp_at_once`), chosen apart so that those waiting for it never hold the others'
        places: read now in flight, beside what X-Plane reads now; farther, counted with the rest
        too. Never one in ``skip`` (getting its copy up), being set to a new zoom's size or held
        (:meth:`may_encode`). Two partial sorts: thousands may wait."""
        cap = self.encode_cap(held)  # the memory's state read with it (self.pressure)
        shared = not self.flying or self.pressure >= machine.SHORT
        running = list(running)
        busy_now = sum(j.read_now and j.level >= 0 for j in running)
        busy_ahead = sum(not j.read_now for j in running)
        sharp_room = self.sharp_at_once() - sum(j.level < 0 for j in running)
        if shared:
            now_room = ahead_room = cap - len(running)
        else:
            now_room, ahead_room = self.workers - busy_now, cap - busy_ahead
        if not ready or (now_room <= 0 and ahead_room <= 0 and (shared or sharp_room <= 0)):
            return []  # every place taken: nothing looked at
        fit = [
            j
            for j in ready
            if j.name not in skip
            and not self._fitting(j.name)
            and self.may_encode(j.urgency, j.level)
            and not self._files_first(j)
        ]
        urgency = operator.attrgetter("urgency")
        sharp_jobs = heapq.nsmallest(
            max(sharp_room, 0), (j for j in fit if j.level < 0), key=urgency
        )
        chosen = []
        if not shared:  # read now in flight: in their own pool, beside what X-Plane reads now
            chosen = [j for j in sharp_jobs if j.urgency <= 0]
            sharp_jobs = [j for j in sharp_jobs if j.urgency > 0]
        others = heapq.nsmallest(
            max(now_room, 0) + max(ahead_room, 0) + 1, (j for j in fit if j.level >= 0), key=urgency
        )
        for j in sorted(sharp_jobs + others, key=urgency):
            now = j.urgency <= 0
            if (now_room if now else ahead_room) <= 0:
                break  # sorted: one read now waits, or none after it is read now either
            chosen.append(j)
            if shared:
                now_room, ahead_room = now_room - 1, ahead_room - 1
            elif now:
                now_room -= 1
            else:
                ahead_room -= 1
        return chosen

    def memory_state(self, now: float | None = None) -> int:
        """In flight, the system's word on its memory (``machine.memory_pressure``), read at most
        every PRESSURE_EVERY_S, a change logged; NORMAL while X-Plane waits on a start or is away,
        where nothing is drawn to stutter."""
        if not self.flying:
            self.pressure = machine.NORMAL
            return self.pressure
        now = time.monotonic() if now is None else now
        if now - self._pressure_at >= PRESSURE_EVERY_S:
            self._pressure_at = now
            level = self._memory_pressure()
            if level != self.pressure:
                self.log(
                    "  this computer is very short of memory: Live encodes only what X-Plane reads"
                    " now, one texture at a time"
                    if level >= machine.VERY_SHORT
                    else "  this computer is short of memory: Live encodes one texture at a time,"
                    " no 8192 px one ahead of time"
                    if level >= machine.SHORT
                    else "  memory back: Live encodes as this computer's share allows"
                )
                self.pressure = level
        return self.pressure

    def may_encode(self, urgency: float, level: int) -> bool:
        """Whether a texture ready to encode may start now: not while it waits (:meth:`holds`);
        what X-Plane reads already always, the rest not while the computer is
        very short of memory, an 8192 px level ahead of time not while it is short."""
        if self.holds(urgency):
            return False
        if urgency <= 0:
            return True
        if self.pressure >= machine.VERY_SHORT:
            return False
        return not (level < 0 and self.pressure >= machine.SHORT)

    def x_plane_loads(self, loading: bool, now: float | None = None) -> None:
        """X-Plane's scenery load flag, in flight: Live works only on what X-Plane reads
        (:meth:`loading`, :meth:`only_urgent`) while it is up and YIELD_AFTER_S after, for at most
        YIELD_MAX_S from the flag going up or X-Plane's window moving (:meth:`follow_window`). The
        log says how long X-Plane loaded and whether Live held back all of it."""
        now = time.monotonic() if now is None else now
        if not (loading and self.flying):
            if self._load_since is not None:
                took = now - self._load_since
                self.log(
                    f"  X-Plane loaded scenery in {took:.0f} s: Live worked only on what X-Plane "
                    "reads, "
                    + (
                        f"at most {YIELD_MAX_S:.0f} s from each move of its window"
                        if self._load_cut
                        else "meanwhile"
                    )
                )
            self._load_since = self._hold_from = None
            self._load_long = self._load_cut = False
            return
        if self._load_since is None:
            self._load_since = self._hold_from = now
        if self._hold_from is not None and now - self._hold_from < YIELD_MAX_S:
            self.load_until = now + YIELD_AFTER_S
        elif not self._load_long:
            self._load_long = self._load_cut = True
            self.log(
                f"  X-Plane still loads scenery {YIELD_MAX_S:.0f} s on: Live works again until "
                "its window moves"
            )

    def follow_window(self, fix: Fix, now: float | None = None) -> None:
        """In flight, X-Plane's window followed (orthostudio.live.evict.XPlaneWindow): moved while
        its load flag is still up, Live holds back again, YIELD_MAX_S from there."""
        now = time.monotonic() if now is None else now
        if not self.flying:
            self._window = XPlaneWindow()  # a start: taken again from where X-Plane loads
            return
        if self._window.follow(fix.lat, fix.lon) and self._load_since is not None:
            self._hold_from = now
            self._load_long = False
            self.load_until = max(self.load_until, now + YIELD_AFTER_S)

    def x_plane_pool(self, reading: tuple[int, int] | None, now: float | None = None) -> None:
        """X-Plane's background workers in flight (machine.xplane_pool: running, all), every
        POOL_EVERY_S: all but one running on average over POOL_WINDOW readings, Live stops all but
        what X-Plane shows (:meth:`x_plane_busy`) until two and a half of them are idle on average
        again, POOL_HOLD_S at least after. The log says when, and how long. Never at a start, nor
        where they cannot be read or X-Plane names none so."""
        now = time.monotonic() if now is None else now
        if not self.flying or reading is None or reading[1] < 2:
            self._pool.clear()
            self._busy_since = None
            return
        running, total = reading
        self._pool.append(running)
        if len(self._pool) < POOL_WINDOW:
            return
        mean = sum(self._pool) / len(self._pool)
        if self._busy_since is None:
            if mean >= total - 1:
                self._busy_since = now
                self.log("  X-Plane's background workers all busy: Live stops but what it shows")
        elif mean <= total - 2.5 and now - self._busy_since >= POOL_HOLD_S:
            self.log(
                f"  X-Plane's background workers free again: Live works again after "
                f"{now - self._busy_since:.0f} s"
            )
            self._busy_since = None

    def x_plane_busy(self) -> bool:
        """Whether Live stops for X-Plane's background workers (:meth:`x_plane_pool`)."""
        return self._busy_since is not None

    def holds(self, urgency: float) -> bool:
        """Whether a texture this urgent waits, and its pieces (:meth:`hold_above`)."""
        return urgency > self.hold_above()

    def hold_above(self) -> float:
        """The urgency beyond which a texture waits, and its pieces (the downloader's, which runs
        in a process of its own and takes this number): every one while frozen (:meth:`frozen`:
        Live paused, a test flight's freeze); while Live works only on what X-Plane reads
        (:meth:`only_urgent`), those X-Plane will not read within PAUSE_AHEAD_KM; else none."""
        if self.frozen():
            return -math.inf
        return PAUSE_AHEAD_KM if self.only_urgent() else math.inf

    def only_urgent(self) -> bool:
        """Whether Live works only on what X-Plane reads already: X-Plane loading scenery in flight
        (:meth:`loading`), or its background workers all busy (:meth:`x_plane_busy`); the rest
        waits, as YIELD_AFTER_S's comment says."""
        return self.loading() or self.x_plane_busy()

    def loading(self) -> bool:
        """X-Plane's scenery load in flight, as Live follows it (:meth:`x_plane_loads`): its flag
        up and YIELD_AFTER_S after, at most YIELD_MAX_S from each move of its window."""
        return time.monotonic() < self.load_until

    def frozen(self) -> bool:
        """Nothing built, downloaded, encoded, copied up or made coarser: Live paused
        (:meth:`begin_standby`), or a test flight's freeze (:meth:`_test_freeze`)."""
        return self.standby == PAUSED or self._test_freeze()

    def _test_freeze(self) -> bool:
        """A test flight's freeze (FROZEN_IN_FLIGHT), once the aircraft flies."""
        return FROZEN_IN_FLIGHT and self.flying

    def x_plane_may_load(self) -> bool:
        """Whether X-Plane may be loading scenery, so that no square's files go (orthostudio.live.
        names): a test flight's freeze, its load as Live follows it (:meth:`loading`, at most
        YIELD_MAX_S from each move of its window), or not flying, at a start or silent for
        FRESH_S. Never Live's pause alone: the squares X-Plane leaves behind go meanwhile."""
        return self._test_freeze() or self.loading() or not self.flying

    def top_of(self, name: str) -> int:
        """The sharpest level of a texture's file, its size as the pack lays it out (0: 4096 px,
        1: 2048, -1: 8192)."""
        top = self._tops.get(name)
        if top is None:
            tex = parse_texture_name(name)
            top = self._tops[name] = self.zooms.top(tex.zoom) if tex is not None else 0
        return top

    def neutral_for(self, top: int) -> str | None:
        """The neutral texture of a file whose sharpest level is ``top``: what it is built over."""
        path = self.pack_dir / neutral_file(top)
        return str(path) if path.exists() else None

    def reads_km(self, level: int, zoom: int) -> float:
        """Return the distance in km within which X-Plane reads ``level`` of a texture of ``zoom``,
        for the levels under :data:`LOAD_LEVEL`."""
        return ring_km(level, zoom) * self.scale + self.reach_km

    def _level(self, distance_km: float, zoom: int, top: int, finest: int) -> tuple[int, float]:
        """The level a texture needs built at ``distance_km`` from the aircraft (in X-Plane's
        image), and how far out X-Plane reads that level of it (km, with the margin, before the
        image's scale). X-Plane counts a file's levels from its top, so it reads each level of an
        8192 px file (``top`` -1) where it reads the next smaller one of a 4096 px file, a ring
        farther out: its 4096 px and 2048 px levels are built that ring earlier (its 8192 px
        level is :meth:`_sharpest`'s; its farther levels have the copy above them,
        ``texture.needs_copy``). With the rings' margin (:attr:`margin`), always."""
        margin = self.margin
        level = top_level_for(distance_km, zoom, finest, margin)
        ahead = top < 0 and 0 < level <= 2 and level - 1 >= max(finest, 0)
        if ahead:
            level -= 1
        read = ring_km(level + (1 if ahead else 0), zoom) if level < LOAD_LEVEL else LOAD_KM
        return level, read * margin

    def _sharpest(self, zoom: int, s: float, s_now: float, starting: bool) -> float | None:
        """Whether an 8192 px file gets the photos of its 8192 px level now, and how urgent they
        are (as :meth:`plan` counts it); None: the copy of its 4096 px level stays there for now.

        X-Plane reads that level where it reads a 4096 px file's 4096 px one (ring 0: 13.6 km at
        ZL16, 3.4 km at ZL18; X-Plane's own near 14 km at ZL16). The photos come within the margin
        (11 % more, at a start too) of the path ahead of the aircraft (``s``), urgent once X-Plane
        reads them (``s_now``: from the aircraft). Both are in three dimensions, from the heights
        above the ground, as X-Plane measures: none from high up. At a start, X-Plane waits for all
        of them."""
        read = ring_km(0, zoom) * self.scale  # X-Plane's image: the rings grow with it
        built = read * self.margin  # a start too (plan)
        if s > built:
            return None
        return s_now - (built if starting else read)

    def _airport_block(self, lat: float, lon: float) -> set[str]:
        """At a start, the airport's whole block of ZL18 textures (the mesh's, round its outline):
        those X-Plane reads at 4096 px from there, and every one touching them, on to BLOCK_KM. All
        get their 4096 px level before X-Plane goes on: a camera taken anywhere over the airport
        finds them built, whatever the runway or the stand. Live's start is the airport's own point
        (its apt.dat datum), 2 km from the threshold of LSGG's runway 04: a texture of the block
        3.5 km from it was built at 2048 px, 1.5 km from the aircraft, and X-Plane read its 4096 px
        level a second before Live wrote it, the neutral colour (2026-10-20)."""
        near: dict[tuple[int, int, str], str] = {}
        seeds = []
        read = ring_km(0, AIRPORT_ZOOM) * self.scale
        for name, tlat, tlon, zoom, *_ in self.index.around(lat, lon, BLOCK_KM):
            if zoom != AIRPORT_ZOOM or (tex := parse_texture_name(name)) is None:
                continue
            d = haversine_m(lat, lon, tlat, tlon) / 1000.0
            if d <= BLOCK_KM:
                near[(tex.y, tex.x, tex.provider)] = name
                if d <= read:
                    seeds.append((tex.y, tex.x, tex.provider))
        block, todo = set(seeds), list(seeds)
        while todo:
            y, x, provider = todo.pop()
            for dy in (-16, 0, 16):
                for dx in (-16, 0, 16):
                    # the tiles' x go round: 0 is east of the last, at 180
                    key = (y + dy, (x + dx) % (1 << AIRPORT_ZOOM), provider)
                    if key in near and key not in block:
                        block.add(key)
                        todo.append(key)
        return {near[key] for key in block}

    @staticmethod
    def passing(
        fix: Fix, path: Route, route: Route | None, lat: float, lon: float
    ) -> tuple[float, float, float]:
        """Where the aircraft passes closest to (lat, lon), on the path ahead or on the flight
        plan it follows where nearer, and in how long: (seconds, lat, lon)."""
        d, along, plat, plon = path.nearest(lat, lon)
        if route is not None:
            on_route = route.nearest(lat, lon)
            if on_route[0] < d:
                _, along, plat, plon = on_route
        return (along * 1000.0 / fix.gs_ms if fix.gs_ms > MOVING_MS else 0.0), plat, plon

    def height_passing(
        self, fix: Fix, path: Route, route: Route | None, lat: float, lon: float
    ) -> float:
        """The aircraft's height above the ground, metres, where it passes closest to (lat, lon)
        (:meth:`passing`, :meth:`height_over`), or above the ground under it now where that place's
        is not known; 0 at least. The aircraft's, never a camera's: X-Plane takes the levels for
        the aircraft."""
        t, plat, plon = self.passing(fix, path, route, lat, lon)
        height = self.height_over(fix, plat, plon, t)
        return max(0.0, fix.agl_m + fix.vs_ms * t) if height is None else height

    def height_over(self, fix: Fix, lat: float, lon: float, t: float = 0.0) -> float | None:
        """The aircraft's height, metres, ``t`` seconds from now with its vertical speed, above the
        ground's highest point round (lat, lon) (:class:`Ground`, as a minimum safe altitude: no
        more than above the place itself), 0 at least; None while that is not known."""
        ground = self.ground.highest_m(lat, lon)
        return None if ground is None else max(0.0, fix.alt_m + fix.vs_ms * t - ground)

    def airport_km(
        self, fix: Fix, lat: float, lon: float, d: float, t: float = 0.0
    ) -> tuple[float, float | None]:
        """An airport's texture at (lat, lon), ``d`` km away along the ground: its distance in
        three dimensions, as X-Plane measures, at the aircraft's height above its own ground ``t``
        seconds from now (:meth:`height_over`), and that height; along the ground, None, while
        that ground is not known."""
        above = self.height_over(fix, lat, lon, t)
        return (d if above is None else math.hypot(d, above / 1000.0)), above

    def _dsf_for(self, square: tuple[int, int]) -> Path | None:
        """The DSF the pack takes for ``square``, whose elevation raster gives :class:`Ground`."""
        if self.region is not None:
            return self.region.dsf_of(square)
        dsf = self.pack_dir / dsf_rel_path(*square)
        return dsf if dsf.is_file() else None

    def turn_rate(self, fix: Fix, now: float) -> float:
        """The aircraft's turn in degrees a second, positive to the right, from its track at this
        plan and the last one moving (``now``: time.monotonic); none standing, nor over more than
        10 s. A plan standing (a start's, with no speed) forgets the track: a start's track of 0
        then a flight's of 333 is no turn."""
        last, self._last_track = self._last_track, (now, fix.trk_deg)
        if fix.gs_ms <= MOVING_MS:
            self._last_track = None
            return 0.0
        if last is None or not 0.5 <= now - last[0] <= 10.0:
            return 0.0
        return ((fix.trk_deg - last[1] + 180.0) % 360.0 - 180.0) / (now - last[0])

    def plan(
        self, fix: Fix, x_plane_there: bool = True, starting: bool = False
    ) -> dict[str, tuple[float, int]]:
        """Queue every texture within reach built coarser than X-Plane will read it.

        ``x_plane_there`` False: no read-early flag from this plan, its caller deciding (a start
        X-Plane has not loaded yet, a place prepared with ``--from``, X-Plane still elsewhere while
        a start is awaited; X-Plane arrived there, :func:`may_have_read_early`). ``starting``: a
        start X-Plane has read nothing of yet: it waits for every 8192 px level around
        (:meth:`_sharpest`).

        While Live's pause holds (:meth:`begin_standby`), only the textures on the squares X-Plane
        may hold now, along the path ahead until the aircraft leaves them, as far as its turn
        keeps it near (:meth:`_held_lookahead`): what X-Plane will read while Live is paused, as
        the aircraft flies now; while it waits, as without it.
        """
        with self.lock:
            self._plans_begun += 1
            number = self._plans_begun
            # read now, because this plan is about to add more work
            night = self.night is not None and self.night.busy()
            self.at_rest = not (self.queue or self.in_flight or self.to_copy or night)
        came_from = self.last_fix
        jumped = x_plane_there and (
            self.last_fix is None
            or haversine_m(fix.lat, fix.lon, self.last_fix.lat, self.last_fix.lon) > JUMP_KM * 1000
        )
        turn = self.turn_rate(fix, time.monotonic())
        held = None  # while Live's pause holds, the squares X-Plane may hold now
        lookahead = LOOKAHEAD_MIN
        if self.standby is not None:
            held, leave_km = self._held_now(fix)
            if self._standby_waits(fix, held):
                held = None  # as without a pause meanwhile
            else:
                lookahead = self._held_lookahead(fix, leave_km, turn)
        points = path_ahead(fix, lookahead, turn)
        path = Route(["now"] + ["ahead"] * (len(points) - 1), points)
        route = None  # the flight plan ahead, when the aircraft follows it, beside the track
        plan = self.flight_plan
        if plan is not None and not starting:
            km = max(fix.gs_ms, 0.0) * lookahead * 60.0 / 1000.0  # as far as the track
            track = fix.trk_deg if fix.gs_ms > MOVING_MS else None
            along = plan.ahead(fix.lat, fix.lon, km, track)
            if along is not None:
                route = Route(["route"] * (len(along) + 1), [(fix.lat, fix.lon), *along])
        self.on_route = route is not None
        reach = self.reach_km
        now = time.time()
        # the rings with their margin always (_level): it anticipates the aircraft's moves, and
        # covers X-Plane's own 4096 px ring, which lies within a few hundred metres of 14 km, past
        # the 13.6 of the rings: a texture 13.9 km from a start near LAX was read at 4096 px
        # before Live built it, black at night, in every flight (2026-11-11). Standing without it,
        # as until 2026-11-12, took the same risk after a jump X-Plane did not wait for (the
        # review of that day): one rule since
        # heights above the ground: X-Plane measures from the aircraft in three dimensions, and
        # at cruise a texture right under the aircraft is 10 km away, too far for its 8192 px.
        # Never from the camera: X-Plane reads nothing again for it, in the drone view or the
        # circle view, 25 km out near the ground
        h = max(0.0, fix.agl_m) / 1000.0
        jobs: dict[str, tuple[float, int]] = {}
        late: list[str] = []  # 8192 px levels to copy the 4096 px one into now (copied_up)
        block = self._airport_block(fix.lat, fix.lon) if starting else set()
        night = self.night
        # the chosen source down: a texture built again now would take the backup's photos again,
        # or fail them again; it waits for the source to answer
        dl = self.downloader
        source_down = bool(dl is not None and hasattr(dl, "down") and dl.down())
        waiting = 0  # while the pause holds, textures lacking photos to build again later
        for name, lat, lon, zoom, *_ in self._within_reach(fix, held):
            if name in self.theirs:  # X-Plane shows the user's own tile there
                continue
            d_now = haversine_m(fix.lat, fix.lon, lat, lon) / 1000.0
            if d_now > PLACEHOLDER_KM and held is None:
                continue
            d = path.distance_km(lat, lon)
            if route is not None:
                d = min(d, route.distance_km(lat, lon))
            top = self.top_of(name)
            finest = top  # every level the zoom chosen gives, whatever X-Plane's texture quality
            # the aircraft and its path: the camera may be anywhere within the reach of them, near
            # the ground, a moment after the cockpit, so the rings are widened by it, along the
            # ground
            level, read_km = self._level(max(0.0, d - reach) / self.scale, zoom, top, finest)
            far, far_now, above = d, d_now, None
            if zoom == AIRPORT_ZOOM and level < LOAD_LEVEL:
                # an airport's in three dimensions, above its own ground (airport_km): where the
                # aircraft passes, its descent counted, and now
                t = self.passing(fix, path, route, lat, lon)[0]
                far, above = self.airport_km(fix, lat, lon, d, t)
                far_now = self.airport_km(fix, lat, lon, d_now)[0]
                far = min(far, far_now)  # climbing: the path's no farther than the aircraft now
                level, read_km = self._level(max(0.0, far - reach) / self.scale, zoom, top, finest)
            ring = LOAD_KM if level == LOAD_LEVEL else read_km * self.scale + reach
            urgency = far_now - ring
            if name in block and level > max(finest, 0):  # the airport's, all at 4096 px
                level, urgency = max(finest, 0), min(urgency, 0.0)
            if level == 0 and self.zooms.top(zoom) == MIN_LEVEL:  # built in an 8192 px file
                s, s_now = far, far_now
                if above is None:  # the others', and an airport's while its ground is not known:
                    # that level alone in three dimensions, from the path at that height, from the
                    # aircraft now
                    above = self.height_passing(fix, path, route, lat, lon)
                    s, s_now = math.hypot(d, above / 1000.0), math.hypot(d_now, h)
                sharp = self._sharpest(zoom, s, s_now, starting)
                if sharp is not None:
                    # higher, the copy alone: the screen cannot show that level from there
                    # (rings.shown_8192_m)
                    if starting or above < shown_8192_m(zoom, lat, self.scale):
                        level, urgency = MIN_LEVEL, sharp
                    # about to be read: from the aircraft now; while the pause holds, anywhere
                    # along the path ahead
                    near = s_now if held is None else s
                    if (  # photos late or not wanted, X-Plane about to read that level: the copy
                        not starting
                        and self.level_of(name) == 0
                        and name not in self.copied_up
                        and near <= ring_km(0, zoom) * self.scale * COPY_UP_AT
                    ):
                        late.append(name)
            if urgency > 0:
                # the levels X-Plane reads now come first: while the sharpest level is not due,
                # the one X-Plane reads at the aircraft's distance now, if not built yet, is built
                # now, up to it
                read_now, now_km = self._level(
                    max(0.0, far_now - reach) / self.scale, zoom, top, finest
                )
                if self.level_of(name) > read_now:
                    ring_now = LOAD_KM if read_now == LOAD_LEVEL else now_km * self.scale + reach
                    level, urgency = read_now, far_now - ring_now
            if night is not None:  # its night texture at that level, at night (NightWork.want)
                night.want(name, level)
            if name in self.built and level <= self.built[name]:
                self.seen[name] = now  # X-Plane will read it as sharp as it is: still needed so
            if self.level_of(name) <= level:
                patch = self.patchy.get(name)
                if patch is None:
                    continue
                retry_at, _, lacking = patch
                # the backup's photos in place of the source's: again once the source answers,
                # never while the pause holds, X-Plane showing them whole; some photo lacking (the
                # zoom below's, or the neutral colour): again when due, the pause waiting for it
                if held is not None and not lacking:
                    continue
                if retry_at > now or source_down:
                    if held is not None:
                        waiting += 1
                    continue
                # built without some of the source's photos: again, as sharp, never waited for
                level, urgency = self.level_of(name), max(urgency, 1.0)
            jobs[name] = (urgency, level)
        # the queue and the read-early flag together: the builder must not see one without the other
        with self.lock:
            self.queue = {
                n: j
                for n, j in jobs.items()
                if not (n in self.in_flight and self.in_flight[n][1] <= j[1])
            }
            self.to_copy.update(late)
            for n, (
                u,
                lv,
            ) in self.in_flight.items():  # urgent as this plan says, not as the one that took it
                self.in_flight[n] = (jobs[n][0] if n in jobs else max(u, 1.0), lv)
            if jumped:
                self.read_early = True
                self.refresh_flight_plan()  # X-Plane flying somewhere new: its plan may be new
            self.last_fix = fix
            self._plans_done = max(self._plans_done, number)
            left = len(jobs) + len(self.to_copy) + waiting
        if jumped and came_from is not None:
            self._say_ground_at_jump(fix)
        if held is not None:
            self._standby_counted(left)
        self._want_squares(fix, starting)
        return jobs

    # --- Live's pause -------------------------------------------------------------------------

    def begin_standby(self) -> bool:
        """Live's pause, asked in its window while it follows the aircraft (:attr:`flying`: not at
        a start nor in a jump, X-Plane flying): whether it begins. No square is laid any more and
        those beyond X-Plane's window go as squares left behind do (:meth:`_want`); each plan
        looks at what X-Plane will read on the squares it may hold now, its window round the
        aircraft wherever its lag may have left it, along the flight plan while the aircraft
        follows it, else its track (:meth:`plan`). FINISHING or PAUSED by what is left of it
        (:meth:`_standby_counted`); PAUSED is :meth:`frozen`: nothing built, downloaded, encoded,
        copied up or made coarser, no night texture made, the squares X-Plane leaves behind still
        taken away. From either, WAITING while a square round the aircraft has no ground at all
        (:meth:`_standby_waits`). A new start ends it (:meth:`end_standby`)."""
        if self.standby is not None:
            return True
        if not self.flying:
            self.log(
                "  pause asked while Live does not follow the aircraft (a start, a jump, X-Plane "
                "silent): not made"
            )
            return False
        self.standby, self.standby_left = FINISHING, 0
        self.log(
            "  pause asked: what X-Plane will read on the squares it holds is built first, until "
            "the aircraft leaves them; then Live pauses"
        )
        return True

    def end_standby(self, why: str) -> None:
        """Live's pause over (``why``, for the log), whatever its phase: its work goes on as before,
        the squares ahead laid again at the next plan. Those X-Plane loaded meanwhile keep its own
        scenery until the aircraft leaves them: no reload of X-Plane's scenery is asked."""
        if self.standby is None:
            return
        self.standby = None
        self.last_progress = time.monotonic()  # nothing awaited meanwhile: never a stall at a start
        self.log(
            f"  Live resumes ({why}): the squares ahead laid and built again; those X-Plane loaded "
            "meanwhile keep its own scenery until the aircraft leaves them"
        )

    def _held_now(self, fix: Fix) -> tuple[set[tuple[int, int]], float]:
        """While Live pauses: the squares X-Plane may hold now round the aircraft (its window
        wherever its lag may have left it, as the pack keeps them), and how far the aircraft flies
        at most before it leaves them, km: the farthest of their corners."""
        held = squares_round([(fix.lat, fix.lon)], 0)
        far = max(
            haversine_m(fix.lat, fix.lon, lat + dlat, lon + dlon)
            for lat, lon in held
            for dlat in (0, 1)
            for dlon in (0, 1)
        )
        return held, far / 1000.0

    def _held_lookahead(self, fix: Fix, km: float, turn: float) -> float:
        """While Live's pause holds: how far ahead a plan looks, minutes: until the aircraft leaves
        the squares X-Plane holds (``km`` at most), as far as its ``turn`` (deg/s) keeps it within
        X-Plane's 4096 px ring of the way it flies now (an arc's offset from its tangent,
        gs·ω·t²/2), LOOKAHEAD_MIN at least, as in flight; LOOKAHEAD_MIN at MOVING_MS or slower,
        where the track says nothing of the way."""
        if fix.gs_ms <= MOVING_MS:
            return LOOKAHEAD_MIN
        ring_m = ring_km(0, 16) * self.scale * 1000.0
        omega = abs(math.radians(turn))
        kept_s = math.sqrt(2.0 * ring_m / (fix.gs_ms * omega)) if omega else math.inf
        return max(LOOKAHEAD_MIN, min(km * 1000.0 / fix.gs_ms, kept_s) / 60.0)

    def _within_reach(self, fix: Fix, held: set[tuple[int, int]] | None) -> Iterable[Entry]:
        """The textures a plan looks at: those within PLACEHOLDER_KM of the aircraft; while Live's
        pause holds, those on the squares X-Plane may hold now (``held``) whose DSF is in the pack,
        however far: X-Plane shows its own scenery on the others, the ring taken away as the pause
        was asked."""
        if held is None:
            return self.index.around(fix.lat, fix.lon, PLACEHOLDER_KM)
        if self.names is not None:
            held = held & self.names.grounded()
        return entries_on(self.index.by_tile, held)

    def _standby_waits(self, fix: Fix, held: set[tuple[int, int]]) -> bool:
        """A plan while Live's pause is asked: whether it waits (WAITING), a square round the
        aircraft having no ground but Live's (:meth:`_bare_near`): from the ring Live lays, until
        none is left as far as Live keeps its squares (RING, then KEEP: as ``Names``, a hold over
        the edge of a square never flipping it). Meanwhile Live lays its squares and builds as
        without a pause. Then the pause finishes again, and pauses (:meth:`_standby_counted`), the
        squares Live laid beyond X-Plane's window going as squares left behind do."""
        bare = self._bare_near(fix, held, KEEP if self.standby == WAITING else RING)
        if bare and self.standby != WAITING:
            self.standby, self.standby_left = WAITING, 0
            self.log(
                "  the pause waits: X-Plane has no scenery of its own round the aircraft and would "
                "stop the flight there; Live lays its own as without a pause"
            )
        elif not bare and self.standby == WAITING:
            self.standby = FINISHING
            self.log(
                "  X-Plane has its own scenery all round the aircraft: what it will read on the "
                "squares it holds is built, then Live pauses"
            )
        return bare

    def _standby_counted(self, left: int) -> None:
        """A plan while Live's pause holds: ``left``, the textures X-Plane will read on the
        squares it holds, as the aircraft flies now, still to build, copy up or build again for
        photos they lack, which the window counts. None left, Live pauses (PAUSED); some, it
        finishes them first (FINISHING), again after a turn, or once a square Live left in the
        pack comes into X-Plane's window. It waits as long as it takes (no internet: until the
        photos come again), so that X-Plane never reads Live's ground unbuilt."""
        self.standby_left = left
        phase = FINISHING if left else PAUSED
        if phase == self.standby:
            return
        self.standby = phase
        self.log(
            "  Live paused: everything X-Plane will read on the squares it holds is built; "
            "nothing downloaded, built or laid until the aircraft's way needs more, or it resumes"
            if phase == PAUSED
            else f"  {left} textures X-Plane will read on the squares it holds, as the aircraft "
            "flies now, built before Live pauses again"
        )

    def _bare_near(self, fix: Fix, held: set[tuple[int, int]], ring: int) -> bool:
        """Whether, on a square of X-Plane's window round the aircraft and ``ring`` more (those
        Live lays without its pause, :meth:`_want`), X-Plane may load no ground but Live's: a
        square the pack's regions give a DSF where X-Plane has none of its own
        (:meth:`_read_xplane_squares`; not read, or not readable, none known), nor the pilot's
        tiles above Live's line (:attr:`covered`); a square X-Plane holds now only while Live's
        DSF is not in the pack (:meth:`_ground_missing`: the window's squares stay while the pause
        holds, the ring's go). A mesh checked under Live's line is not looked at: the pause waits
        there too."""
        if self.region is None:
            return False
        return any(
            square not in self._xplane_has
            and square not in self.covered
            and (self._ground_missing(square) if square in held else self.region.dsf_of(square))
            for square in squares_round([(fix.lat, fix.lon)], ring)
        )

    def _read_xplane_squares(self) -> None:
        """The squares X-Plane has scenery of (``xplane_squares``), read once in a thread of its
        own as the stream starts, never in its loop, which answers the plugin. Not readable: said,
        and none known (:meth:`_bare_near`)."""
        try:
            self._xplane_has = frozenset(self._xplane_squares())
        except Exception as e:  # any failure: the pause waits, the flight goes on
            self.log(
                f"  X-Plane's own scenery could not be read ({e}): Live's pause waits wherever "
                "Live lays its ground"
            )

    def plans(self) -> tuple[int, int]:
        """How many plans have begun, and the number of the last one done (:meth:`plan`): a square
        of X-Plane's mesh made waits for a plan begun after it (``xpsquares.Maker.come``)."""
        return self._plans_begun, self._plans_done

    @property
    def on_xplane_mesh(self) -> bool:
        """Whether Live streams onto X-Plane's own mesh, as its start set the pack up."""
        return self.xplane_mesh.index is not None

    def _ground_missing(self, square: tuple[int, int]) -> bool:
        """Whether the pack lacks the DSF a region on the disk gives ``square``, its files not made
        yet (``RegionTextures.dsf_of``). X-Plane loading it now shows its own ground there."""
        if os.path.lexists(self.pack_dir / dsf_rel_path(*square)):
            return False
        return self.region is not None and self.region.dsf_of(square) is not None

    def _say_ground_at_jump(self, fix: Fix) -> None:
        """A jump in flight X-Plane did not wait for (its map, a plugin placing the aircraft): the
        squares of its window whose DSF was not in the pack yet (:meth:`_ground_missing`), in the
        log, so that what X-Plane shows there is said. A square's DSF, whatever mesh gives it,
        comes into the pack with its files and leaves first (``Names.make``,
        ``Names.take_ground``)."""
        window = squares_round([(fix.lat, fix.lon)], 0, lag=0)
        missing = sorted(filter(self._ground_missing, window))
        if missing:
            self.log(
                f"  X-Plane jumped to {fix.lat:.3f} {fix.lon:.3f} without waiting: no ground in "
                f"Live's pack yet on {len(missing)} squares "
                f"({' '.join(tile_name(*sq) for sq in missing)}): X-Plane shows its own ground "
                "there if it loaded them first, until it loads them again"
            )

    def shows(self, name: str, held: Collection[tuple[int, int]], seen: dict | None = None) -> bool:
        """Whether a DSF of the squares ``held`` names texture ``name``: a square of Live's own
        mesh by its list (``names.named_by``, kept until that list changes), never every texture
        on it, one on its edge being named by the square beside it alone; a square of another
        region every texture on it, its region's files not saying which DSF names which; none on a
        square no mesh gives, where X-Plane shows its own ground. ``seen``: what a count of many
        textures read already, each region's kind and each square's list read once for all of
        them (:meth:`snapshot`)."""
        texture = parse_texture_name(name)
        if texture is None or self.region is None:
            return False
        seen = {} if seen is None else seen
        owns, named_on = seen.setdefault("own", {}), seen.setdefault("named", {})
        for square in tiles_of(texture) & set(held):
            i = self.region.owner(square)
            if i is None:
                continue  # no mesh gives it: X-Plane shows its own ground there
            if i not in owns:
                owns[i] = own_mesh(self.region.sources[i])
            if not owns[i]:
                return True
            if square not in named_on:
                named_on[square] = self._named_on(self.region.sources[i], square)
            named = named_on[square]
            if named is not None and name in named:
                return True
        return False

    def _named_on(self, source: Path, square: tuple[int, int]):
        """The textures a square of Live's own mesh names (``names.named_by``), kept until its
        list changes; None where it has none yet (not come, X-Plane showing its own ground there,
        or not readable yet)."""
        try:
            stamp = square_list(source, square).stat().st_mtime_ns
            kept = self._named.get(square)
            if kept is None or kept[0] != stamp:
                kept = self._named[square] = (stamp, named_by(source, square))
        except OSError:
            return None
        return kept[1]

    def x_plane_holds(self) -> set[tuple[int, int]]:
        """The squares X-Plane may hold now: its window round the aircraft, wherever its lag may
        have left it, and round a start it loads (:meth:`start_window`)."""
        at = self._points.get("aircraft")
        return squares_round([at] if at else [], 0) | self.start_window()

    def urgent_building(self) -> int:
        """Of the textures X-Plane may already be showing, those with all their photos, being
        built: what a start's wait says apart from those still waiting for theirs."""
        with self.lock:
            urgent = self._urgent_locked()
            return sum(1 for name in urgent if name in self.photos_in_names)

    def take_batch(
        self, max_pieces: int = BATCH_PIECES, upto: float | None = None
    ) -> list[tuple[str, int, float]]:
        """The most urgent queued textures, up to ``max_pieces`` pieces (at least one texture);
        ``upto``: only those at most this urgent (0: those X-Plane may be showing already)."""
        with self.lock:
            batch: list[tuple[str, int, float]] = []
            pieces = 0
            for name, (urgency, level) in sorted(self.queue.items(), key=lambda kv: kv[1][0]):
                if upto is not None and urgency > upto:
                    break  # sorted: none after it is urgent enough either
                if name in self.in_flight:  # one build at a time: its file is the last one's
                    continue
                tex = parse_texture_name(name)
                n = pieces_of(level, tex.zoom, photo_floor(tex.provider))
                if batch and pieces + n > max_pieces:
                    break
                batch.append((name, level, urgency))
                self.in_flight[name] = (urgency, level)
                pieces += n
            for name, _, _ in batch:
                del self.queue[name]
        return batch

    def _urgent_locked(self) -> dict[str, int]:
        """The textures X-Plane may already be showing (urgency <= 0), queued or being built, each
        once (queued sharper while built coarser, too), with the level it is wanted at. Under
        ``self.lock``."""
        out = {n: lv for n, (u, lv) in self.in_flight.items() if u <= 0}
        out.update((n, lv) for n, (u, lv) in self.queue.items() if u <= 0)
        return out

    def _urgent(self) -> dict[str, int]:
        with self.lock:
            return self._urgent_locked()

    def _audit_late(self) -> str:
        """Test flights' (the profiler on): the textures X-Plane reads sharper than they are built
        now, by the rings alone (the aircraft's distance on the ground, in three dimensions for an
        airport's as the plan counts them, no margin, no reach), and of those the ones Late does
        not count, by why: the plan gives them another urgency or another level, or none."""
        fix = self.last_fix
        if fix is None:
            return "  audit: no position yet"
        with self.lock:
            queue, in_flight = dict(self.queue), dict(self.in_flight)
            built = {n: lv for n, lv in self.built.items() if n not in self.other_look}
        why: Counter[str] = Counter()
        examples: list[tuple[float, str]] = []
        due = 0
        for name, lat, lon, zoom, *_ in self.index.around(fix.lat, fix.lon, PLACEHOLDER_KM):
            if name in self.theirs:
                continue
            d = haversine_m(fix.lat, fix.lon, lat, lon) / 1000.0
            if d > PLACEHOLDER_KM:
                continue
            top = self.top_of(name)
            needed = top_level_for(d / self.scale, zoom, max(top, 0), 1.0)
            if zoom == AIRPORT_ZOOM and needed < LOAD_LEVEL:
                d = self.airport_km(fix, lat, lon, d)[0]
                needed = top_level_for(d / self.scale, zoom, max(top, 0), 1.0)
            if needed == LOAD_LEVEL and d > LOAD_KM:
                continue  # read at the DSF's load, as the planner counts it
            have = built.get(name, NEUTRAL_LEVEL)
            if have <= needed:
                continue
            due += 1
            planned = in_flight.get(name) or queue.get(name)
            if planned is not None and planned[0] <= 0:
                continue  # counted late
            if planned is None:
                reason = "not planned"
            elif planned[1] > needed:
                reason = "planned coarser"
            else:
                reason = "planned not urgent"
            why[reason] += 1
            examples.append(
                (
                    d,
                    f"{name} z{zoom} {d:.1f} km needs {dds.size_of(needed)} px has "
                    f"{'none' if have >= NEUTRAL_LEVEL else dds.size_of(have)} plan {planned}",
                )
            )
        said = ", ".join(f"{n} {w}" for w, n in why.most_common()) or "all counted"
        near = sorted(examples)[:4]  # the nearest: those X-Plane shows largest
        return f"  audit: {due} read sharper than built; not counted late: {said}" + (
            f" ({'; '.join(text for _, text in near)})" if near else ""
        )

    def _where_late(self, jobs: dict, copying: Collection[str]) -> str:
        """Test flights' (the profiler on): where the textures X-Plane may show already wait, for
        the log every WHERE_S."""
        with self.lock:
            late = self._urgent_locked()
            queued = {n for n, (u, _) in self.queue.items() if u <= 0}
            behind = {n for n in queued if n in self.in_flight}
        where: Counter[str] = Counter()
        for name in late:
            job = jobs.get(name)
            if name in behind:
                where["queued behind a coarser build of theirs"] += 1
            elif name in queued:
                where["queued, not taken"] += 1
            elif job is None:
                where["taken, not in the builder"] += 1
            elif job.stage in ("pieces", "parents"):
                where[f"waiting for their {job.stage}"] += 1
            elif job.stage == "encoding":
                where["encoding"] += 1
            elif name in copying:
                where["ready, getting their copy"] += 1
            elif self._fitting(name):
                where["ready, being set to a zoom's size"] += 1
            elif job.urgency > 0:
                where["ready, not urgent for the builder (the plan's urgency at most 0)"] += 1
            elif not self.may_encode(job.urgency, job.level):
                where["ready, refused by may_encode"] += 1
            else:
                where["ready, free to go"] += 1
        said = ", ".join(f"{n} {why}" for why, n in where.most_common()) or "none"
        return f"  late {len(late)}: {said}; encoders {self.encoding_now} busy"

    def urgent_left(self) -> int:
        """Textures X-Plane may already be showing (urgency <= 0), queued or being built."""
        return len(self._urgent())

    def covers(self, lat: float, lon: float) -> bool:
        """Whether the region set up has textures near there (AutoOrtho's z_ao_eur: Europe), or a
        mesh of the pack gives the square there (X-Plane's own, its squares and their textures
        made as X-Plane comes)."""
        square = (math.floor(lat), math.floor(lon))
        if self.region is not None and self.region.owner(square) is not None:
            return True
        return any(
            haversine_m(lat, lon, tlat, tlon) < 100_000
            for _, tlat, tlon, *_ in self.index.around(lat, lon, 100.0)
        )

    def notice_at(self, lat: float | None, lon: float | None) -> dict | None:
        """Where the pack has no mesh but a region of Live's own has one: {"id", "region",
        "installed", "xplane"}, the region to install, or installed since Live started (used from
        its next start: a start sets the pack up from the regions on the disk); ``xplane`` on
        X-Plane's own mesh, whose scenery X-Plane lacks there. None over the pack's mesh,
        and where no region has any (the open sea). Looked at again when the position enters
        another square, and every NOTICE_AGAIN_S over the same one (a region installed
        meanwhile)."""
        if lat is None or lon is None:
            self.notice, self._notice_square = None, None
            return None
        square = (math.floor(lat), math.floor(lon))
        now = time.monotonic()
        if square == self._notice_square and now - self._notice_at < NOTICE_AGAIN_S:
            return self.notice
        self._notice_square, self._notice_at = square, now
        region = None if self.covers(lat, lon) else region_of(lat, lon)
        # its square on the disk since the start, not the region alone, which may lack it
        installed = region is not None and self.installed_here(region, square)
        if region is None:
            self.notice = None
        elif self.notice is None or (self.notice["region"], self.notice["installed"]) != (
            region,
            installed,
        ):
            self.notice = {
                "id": int(time.time()) % 1_000_000_000,
                "region": region,
                "installed": installed,
                # on X-Plane's own mesh: X-Plane's scenery missing there too
                "xplane": self.on_xplane_mesh,
            }
        return self.notice

    def stalled_s(self) -> float:
        """How long pieces have been awaited with none arriving (0 while they arrive)."""
        return time.monotonic() - self.last_progress

    def maybe_say_built(self) -> bool:
        """X-Plane read the area before its textures were built (a start it did not wait for, a
        jump): once they are, the log says what shows. No reload of the scenery is asked: X-Plane's
        keeps the textures it holds (2026-09-27; the user, 2026-09-29: "ça ne fait rien")."""
        with self.lock:  # the queue and the flag as one plan left them
            urgent = len(self._urgent_locked())
            due = self.read_early and self.last_fix is not None and urgent == 0
            if due:
                self.read_early = False
        if due:
            self.log(
                "everything X-Plane may show is built; what it read before stays the neutral "
                "colour until it loads that place again (a new flight there, or X-Plane restarted)"
            )
        return due

    def built_now(self, known: int = -1) -> tuple[int, dict[str, int] | None]:
        """(version, textures built), copied under the lock for the window's map; nothing copied
        when ``known`` is the version already: the map asks every few seconds."""
        with self.lock:
            if known == self.built_version:
                return self.built_version, None
            return self.built_version, dict(self.built)

    def facts_now(self) -> tuple[dict[str, int], set[str], dict[str, float]]:
        """(built, patchy, seen), copied under the lock: the map's tooltip."""
        with self.lock:
            return dict(self.built), set(self.patchy), dict(self.seen)

    # --- building -----------------------------------------------------------------------------

    def _finished(
        self,
        fut: Future,
        name: str,
        level: int,
        patched: bool = False,
        look: Look | None = None,
        lacking: bool = False,
    ) -> None:
        """A build over, its texture recorded. ``look``: the colours it was encoded in, its
        place's now when None."""
        missed = None  # a land built whose build found no name to make its water photo in
        try:
            got = fut.result()
            water = got[4] if isinstance(got, tuple) and len(got) > 4 else None
            if water is None:
                missed = level
            self._water_built(name, water)
            with self.lock:  # the status line and the save copy them whole, from the main thread
                if look is None or look == self.look_of(name):
                    self.other_look.pop(name, None)
                else:  # the season changed while it was encoded
                    self.other_look[name] = look
                self.stale.pop(name, None)  # its file written again, whole
                self.built[name] = level
                self.built_version += 1
                self.done[level] += 1
                self.copied_up.discard(name)  # its file written again: no copy there any more
                if patched:  # built again later, a little later each time
                    self.patched_built += 1
                    tries = self.patchy.get(name, (0.0, 0, True))[1]
                    wait = min(PATCH_RETRY_MAX_S, PATCH_RETRY_S * 2**tries)
                    self.patchy[name] = (time.time() + wait, tries + 1, lacking)
                else:
                    self.patchy.pop(name, None)
        except Exception as e:  # the planner queues it again
            self.errors += 1
            self.log(f"  failed to build {name} at {dds.size_of(level)} px: {e}")
        finally:
            self._leave_flight(name, missed)

    def _water_built(self, name: str, water: int | str | None) -> None:
        """A texture's water photo as its land's write left it (``texture.build_job``,
        ``waterphoto.follow``): recorded with the level it follows, or as holding none (None, a
        build's finding no name too: looked for again as it leaves, :meth:`_leave_flight`), and
        why it could not be made said once."""
        if isinstance(water, str):
            if not self._water_said:
                self._water_said = True
                self.log(
                    f"  the water photo of {name} could not be made ({water}): its water shows "
                    "X-Plane's alone (said once)"
                )
            water = None
        if water is not None:
            writes.add("water photos", evict.water_bytes(water, self.top_of(name)))
        with self.lock:
            if water is None:
                self.water.pop(name, None)
            else:
                self.water[name] = water

    def _take(self, name: str, level: int) -> bool:
        """``name`` taken in flight, at ``level``, the one it is made, while the disk budget or the
        stale textures' removal writes its land (:meth:`evict`, :meth:`drop_stale`), until
        :meth:`_leave_flight`: never while its square sets it (``fitting``) or a build has it, both
        tested in the same hold of the lock. A square made meanwhile leaves its water photo to that
        write, as to a build (``Names.make``): no water photo is made from a land half written, nor
        of a level its file does not hold."""
        with self.lock:
            if name in self.in_flight or self._fitting(name):
                return False
            self.in_flight[name] = (math.inf, level)
            return True

    def _leave_flight(self, name: str, missed: int | None = None) -> None:
        """``name`` out of flight, its land written (a build, :meth:`_take`). ``missed``: the level
        of the land just written, whose water photo had no name to be made in. The name is looked
        for again under the lock, in the same hold as the leaving when it is not there: a square
        naming it later finds the land out of flight and makes it (``Names._claim_built``); a
        square that named it meanwhile left it to this write, which makes it here, still in
        flight, no other build writing the land meanwhile. Either way it is made, once."""
        from . import waterphoto

        land = self.pack_dir / "textures" / name
        with self.lock:
            if missed is None or not os.path.lexists(land.with_name(water_name(name))):
                self.in_flight.pop(name, None)
                return
        try:
            self._water_built(name, waterphoto.follow(land, missed))
        finally:
            with self.lock:
                self.in_flight.pop(name, None)

    def build_loop(self) -> None:
        try:
            self._build_loop()
        except BaseException as e:  # the planner must not go on queueing for nobody
            import traceback

            self.crashed = e
            self.log("the builder stopped:\n" + "".join(traceback.format_exception(e)))
            self.stop.set()

    def _build_loop(self) -> None:
        """Each texture on its own: its pieces from the cache or asked for, then parents for pieces
        without imagery, then the encoding pool as soon as it has them all."""
        from .texture import build_job, build_jobs, copy_up

        answers: queue.Queue[tuple[Key, int, bytes | None] | None] = queue.Queue()
        self.downloader = self.downloader_factory(
            lambda key, status, body: answers.put((key, status, body))
        )
        if hasattr(self.downloader, "hold_above"):
            self.downloader.hold_above = self.hold_above
        jobs: dict[str, _Job] = {}
        waiting: dict[Key, set[str]] = defaultdict(set)
        asked_with: dict[Key, float] = {}  # each piece awaited: its most urgent texture's urgency
        asked_at: dict[Key, float] = {}  # and since when it waits (give_up_stuck)
        encoding: dict[Future, _Job] = {}
        ready: list[_Job] = []  # pieces all in, waiting for an encoder (submit_ready)
        copying: dict[str, Future] = {}  # late 8192 px levels getting their copy (copy_late)
        to_cache: list[tuple[Key, int, bytes | None]] = []

        def known(keys: list[Key]) -> dict[Key, bytes | None]:
            got = self.cached_pieces(keys)
            self.from_cache += len(got)
            if got:
                self.last_progress = time.monotonic()
            return {k: (body if status == IMAGE else None) for k, (status, body) in got.items()}

        def ask(job: _Job, keys) -> None:
            """Each piece asked at its texture's urgency, again for a texture more urgent (the
            downloader keeps the most urgent ask); one asked ahead waits from then."""
            for k in keys:
                waiting[k].add(job.name)
                before = asked_with.get(k, math.inf)
                if job.urgency < before:
                    if before > 0:
                        asked_at[k] = time.monotonic()
                    asked_with[k] = job.urgency
                    self.downloader.submit(k, job.urgency)

        def follow() -> None:
            """Each texture's urgency as the last plan says (``in_flight``), its pieces asked
            again once it comes within PAUSE_AHEAD_KM (a pause lets them through from there) and
            once X-Plane reads it, asked ahead as they were."""
            with self.lock:
                plan = {n: u for n, (u, _) in self.in_flight.items()}
            for job in jobs.values():
                urgency = plan.get(job.name, job.urgency)
                crossed = any(job.urgency > line >= urgency for line in (PAUSE_AHEAD_KM, 0.0))
                job.urgency = urgency
                if crossed:
                    ask(job, job.missing | job.parents_missing)

        def store() -> None:
            """Write the pieces waiting to the cache. When it fails, keep them for the next try,
            each one later than the last."""
            nonlocal last_flush, flush_s
            flush_s = min(flush_s * 2, FLUSH_AT_MOST_S)
            with self._cache_may_fail():
                self.cache.put_many(self.provider, to_cache)
                writes.add(
                    "photo cache (the file about 1.4 times)", cached(to_cache), len(to_cache)
                )
                to_cache.clear()
                flush_s = FLUSH_S
            last_flush = time.monotonic()
            del to_cache[:-HELD_PIECES]  # the memory stays bounded

        def keep(job: _Job) -> None:
            """The job's good pieces not cached yet (``_Job.unkept``) put in the cache after all."""
            to_cache.extend((k, IMAGE, job.pieces[k]) for k in job.unkept)
            job.unkept.clear()

        def advance(job: _Job, pool) -> None:
            if job.stage == "pieces" and not job.missing:
                lacking = [k for k in job.keys if job.pieces.get(k) is None]
                floor = photo_floor(parse_texture_name(job.name).provider)
                pkeys = list(
                    dict.fromkeys(pk for k in lacking for pk in parent_keys(k, floor=floor))
                )
                job.parents = known(pkeys) if pkeys else {}
                job.parents_missing = set(pkeys) - set(job.parents)
                job.stage = "parents"
                ask(job, job.parents_missing)
            if job.stage == "parents" and not job.parents_missing:
                job.stage = "ready"
                if job.patched:  # built again later: only the missing pieces are asked for
                    keep(job)
                ready.append(job)  # encoded from the pass's end (submit_ready)

        def submit_ready(pool) -> None:
            """The textures to encode now (:meth:`choose_encodes`), once a pass; an 8192 px level
            in a process of its own (``sharp_pool``, ``sharp_builds`` of them), one getting its
            copy only once it has it. Urgent as the last plan says (``follow``)."""
            held = self.start_held  # read once: the cap and the batches alike
            chosen = self.choose_encodes(ready, encoding.values(), copying, held)
            if not chosen:
                return
            taken = {id(j) for j in chosen}
            ready[:] = [j for j in ready if id(j) not in taken]
            batched: list[tuple] = []  # a start's: [(job, its arguments)], one pool for them
            for job in chosen:
                job.stage = "encoding"
                top = self.top_of(job.name)
                with self.lock:
                    look = job.look = self.look_of(job.name)
                    # its levels kept below a sharper build, but for a texture built without
                    # some of its photos (patchy: the zoom below's, or the backup's) or in
                    # another season's colours: written whole
                    afresh = job.name in self.patchy or job.name in self.other_look
                    built = None if afresh else self.built.get(job.name)
                job.top, job.built = top, built
                job.read_now = job.urgency <= 0
                target = sharp_pool if job.level < 0 else urgent_pool if job.read_now else pool
                args = (
                    job.name,
                    job.level,
                    job.pieces,
                    job.parents,
                    str(self.pack_dir / "textures" / job.name),
                    self.neutral_for(top),
                    top,
                    self.tint_8192,
                    built,
                    None if look.unchanged else look.values(),
                )
                if held and job.level >= 0:  # X-Plane waiting: all in the urgent pool
                    batched.append((job, args))
                    continue
                fut = target.submit(build_job, args)
                encoding[fut] = job
                fut.add_done_callback(lambda _: answers.put(None))  # the loop woken
            for group in _batches(batched):
                whole = urgent_pool.submit(build_jobs, [args for _, args in group])
                each = []
                for job, _ in group:
                    fut = Future()  # each texture's own, as if encoded alone
                    encoding[fut] = job
                    fut.add_done_callback(lambda _: answers.put(None))
                    each.append(fut)
                whole.add_done_callback(lambda w, each=each: _settle(w, each))

        def copy_late(pool) -> None:
            """The late 8192 px levels the planner found (``to_copy``): the 4096 px level copied
            up into each, in a worker, before its photos are encoded; not once they are being."""
            with self.lock:
                late = [n for n in self.to_copy if n not in copying]
            busy = {job.name for job in encoding.values()}
            for name in late:
                if self._fitting(name):
                    continue  # set to the zoom's size first, copied up after
                if name in busy or self.level_of(name) != 0:
                    with self.lock:
                        self.to_copy.discard(name)
                    continue
                top = self.top_of(name)
                neutral = self.neutral_for(top)
                with self.lock:  # counted from now: a Live stopped meanwhile writes it all the same
                    self.copied_up.add(name)
                copying[name] = pool.submit(
                    copy_up,
                    self.pack_dir / "textures" / name,
                    None if neutral is None else Path(neutral),
                    top,
                )

        def count_written(job: _Job) -> None:
            """A texture's levels written, by its sharpest level (writes.py)."""
            from .texture import needs_copy

            again = job.built is not None and job.built <= job.level
            body, copy = writes.texture_bytes(
                job.level, job.top, needs_copy(job.level, job.top), job.built
            )
            px = dds.size_of(job.level)
            writes.add(f"textures {px} px" + (" again" if again else ""), body)
            if copy:
                writes.add("copies above a far level", copy)

        def copies_done() -> None:
            for name in [n for n, f in copying.items() if f.done()]:
                fut = copying.pop(name)
                with self.lock:
                    self.to_copy.discard(name)
                try:
                    fut.result()
                except Exception as e:
                    self.log(f"  could not copy up the 4096 px level of {name}: {e}")
                    with self.lock:
                        self.copied_up.discard(name)
                    continue
                writes.add("8192 px copies of the 4096 px level", dds.level_layout(-1)[0][1])
                self.log(
                    f"  {name}: its 8192 px photos late, its 4096 px level copied up meanwhile"
                )

        def answer(key: Key, status: int, body: bytes | None, pool) -> None:
            nonlocal start_photo
            if self.starting and x_plane_awaits(key):
                if status == FAILED:  # asked again, its clock kept (give_up_stuck)
                    self.downloader.submit(key, asked_with.get(key, 0.0))
                    return
                start_photo = time.monotonic()
            asked_with.pop(key, None)
            asked_at.pop(key, None)
            value = body if status in (IMAGE, BACKUP) else None
            # not the source's own answer: every try failed, or the backup's photo stands in for
            # it (never kept); the texture is built again later
            again = status not in (IMAGE, NO_IMAGERY)
            names = waiting.pop(key, set())
            if status == IMAGE and baked_in(key, names):
                for name in names:
                    jobs[name].unkept.append(key)  # kept after all if it is patched (advance)
            elif not again:
                to_cache.append((key, status, value))
            if status != FAILED:
                self.last_progress = time.monotonic()
            for name in names:
                job = jobs.get(name)
                if job is not None:
                    without(job, key, value, again, pool)

        def baked_in(key: Key, names: set[str]) -> bool:
            """A photo only textures built to UNCACHED_FROM or sharper asked for, as one of their
            own pieces (not a parent): not kept, the texture built holds it, unless one of them
            is built with missing pieces (``_Job.unkept``)."""
            wanting = [jobs.get(name) for name in names]
            return bool(wanting) and all(
                job is not None and job.level <= UNCACHED_FROM and key in job.missing
                for job in wanting
            )

        def without(job: _Job, key: Key, value: bytes | None, again: bool, pool) -> None:
            """The piece's answer to the job, or its absence; ``again``: not the source's own
            answer (none, or the backup's photo), the texture built again later."""
            if key in job.missing:
                job.missing.discard(key)
                job.pieces[key] = value
            if key in job.parents_missing:
                job.parents_missing.discard(key)
                job.parents[key] = value
            if again:
                job.patched.add(key)
                job.lacking = job.lacking or value is None
            advance(job, pool)

        def x_plane_awaits(key: Key) -> bool:
            """Whether a texture X-Plane waits for awaits the piece ``key``."""
            return any(
                (job := jobs.get(name)) is not None and job.urgency <= 0
                for name in waiting.get(key, ())
            )

        def give_up_stuck(pool) -> None:
            """Pieces awaited more than STUCK_S by a texture X-Plane waits for: it is built without
            them, from the zoom below where it is in, and built again later (``patchy``); the
            status line counts such builds. The downloader goes on, and what it brings is cached
            for the texture's next build. At a start, only once no photo X-Plane waits for has
            come for STUCK_S, the textures waiting aside till then, never built with a hole (on a
            slow line, photos queued that long are not late); a piece's clock never starts again,
            or one failing faster than STUCK_S would never be given up."""
            now = time.monotonic()
            stuck = [k for k, t in asked_at.items() if now - t > STUCK_S]
            if not stuck:
                return
            if self.starting and now - start_photo < STUCK_S:
                return
            for key in stuck:
                for name in list(waiting.get(key, ())):
                    job = jobs.get(name)
                    if job is not None and job.urgency <= 0:
                        waiting[key].discard(name)
                        without(job, key, None, True, pool)

        last_flush = last_evict = last_stale = last_where = time.monotonic()
        flush_s = FLUSH_S  # longer while the cache refuses writes (store)
        start_photo = last_flush  # the last photo a start's textures took (give_up_stuck)
        with (
            pools.RenewingPool(
                lambda: ProcessPoolExecutor(
                    max_workers=self.workers,
                    initializer=worker_ignores_ctrl_c,
                    mp_context=pools.context(),
                ),
                self.log,
            ) as pool,
            pools.RenewingPool(  # what X-Plane reads now, at X-Plane's own priority
                lambda: ProcessPoolExecutor(
                    max_workers=self.workers,
                    initializer=worker_ignores_ctrl_c,
                    initargs=(False,),
                    mp_context=pools.context(),
                ),
                self.log,
            ) as urgent_pool,
            pools.RenewingPool(
                lambda: ProcessPoolExecutor(
                    max_workers=self.sharp_at_once(),
                    initializer=worker_ignores_ctrl_c,
                    mp_context=pools.context(),
                    max_tasks_per_child=1,
                ),
                self.log,
            ) as sharp_pool,
        ):
            try:
                while not self.stop.is_set() or encoding:
                    if not self.stop.is_set() and not self.frozen():
                        held = sum(len(j.keys) for j in jobs.values())
                        # the window: the pieces asked that may come now
                        room = WINDOW_PIECES - sum(
                            1 for u in asked_with.values() if not self.holds(u)
                        )
                        if room > 0:
                            batch = (
                                self.take_batch(
                                    min(room, HELD_PIECES - held),
                                    PAUSE_AHEAD_KM if self.only_urgent() else None,
                                )
                                if held < HELD_PIECES
                                else self.take_batch(room, 0.0)  # what X-Plane shows
                            )
                            for name, level, urgency in batch:
                                keys = piece_keys(parse_texture_name(name), level)
                                have = known(keys)
                                job = _Job(
                                    name, level, urgency, keys, dict(have), set(keys) - set(have)
                                )
                                jobs[name] = job
                                ask(job, job.missing)
                                advance(job, pool)
                    try:  # a piece, or None: an encoding finished (submit_ready)
                        got = answers.get(timeout=0.05)
                        while True:
                            if got is not None:
                                answer(*got, pool)
                            got = answers.get_nowait()
                    except queue.Empty:
                        pass
                    follow()  # after the answers: a piece answered in this pass is not asked again
                    give_up_stuck(pool)
                    copies_done()
                    if not self.frozen():  # a copy is of a level X-Plane is about to read
                        copy_late(pool)
                    for fut in [f for f in encoding if f.done()]:
                        job = encoding.pop(fut)
                        jobs.pop(job.name, None)
                        if not fut.cancelled() and fut.exception() is None:
                            count_written(job)
                        self._finished(
                            fut, job.name, job.level, bool(job.patched), job.look, job.lacking
                        )
                    submit_ready(pool)
                    self.encoding_now = len(encoding)
                    self.ready_now = len(ready)
                    self.photos_in_names = frozenset(j.name for j in ready) | frozenset(
                        j.name for j in encoding.values()
                    )
                    self.pieces_pending = len(asked_with)
                    if not asked_with:  # nothing awaited: nothing stalled
                        self.last_progress = time.monotonic()
                    if self.profiler is not None and time.monotonic() - last_where > WHERE_S:
                        self.log(self._where_late(jobs, copying))
                        self.log(self._audit_late())
                        last_where = time.monotonic()
                    if to_cache and time.monotonic() - last_flush > flush_s:
                        store()
                    self.maybe_say_built()
                    if (
                        time.monotonic() - last_evict > EVICT_EVERY_S
                        and not self.frozen()
                        and not self.only_urgent()
                    ):
                        self.evict()
                        last_evict = time.monotonic()
                    if (
                        self.stale
                        and not self.frozen()  # X-Plane may hold it: never neutral meanwhile
                        and time.monotonic() - last_stale > STALE_EVERY_S
                    ):
                        self.drop_stale()
                        last_stale = time.monotonic()
                    if self.stop.is_set() and not encoding:
                        break
            finally:
                for job in jobs.values():
                    if job.patched:  # stopped before it had every piece: the good ones kept too
                        keep(job)
                if to_cache:
                    store()
                self.downloader.close()
                with (
                    self.lock
                ):  # textures still waiting for pieces are dropped: the planner asks again
                    for name, job in jobs.items():
                        if job.stage != "encoding":
                            self.in_flight.pop(name, None)

    def may_coarsen(self, name: str) -> bool:
        """Whether a sharp texture may go back to 256 px (orthostudio.live.evict): X-Plane holds
        none of the tiles it lies on round the aircraft or the camera, and reads only its 256 px
        level from there, beyond its 512 px ring and the camera's reach."""
        fix = self.last_fix
        if fix is None:
            return True
        tex = parse_texture_name(name)
        if tex is None:
            return False
        points = [(fix.lat, fix.lon)] + (
            [(fix.cam_lat, fix.cam_lon)] if fix.cam_lat is not None else []
        )
        held = set().union(*(xplane_tiles(lat, lon) for lat, lon in points))
        if tiles_of(tex) & held:
            return False
        lat, lon = tex.center
        read_km = ring_km(3, tex.zoom) * self.margin * self.scale + self.reach_km
        return all(haversine_m(p[0], p[1], lat, lon) > read_km * 1000 for p in points)

    def far(self, name: str) -> bool:
        """Beyond anything X-Plane has loaded: more than 300 km from the aircraft and the camera.
        A 256 px texture may go back to the neutral clone there (orthostudio.live.evict)."""
        fix = self.last_fix
        if fix is None:
            return True
        tex = parse_texture_name(name)
        if tex is None:
            return False
        lat, lon = tex.center
        points = [(fix.lat, fix.lon)] + (
            [(fix.cam_lat, fix.cam_lon)] if fix.cam_lat is not None else []
        )
        return all(haversine_m(p[0], p[1], lat, lon) > EVICT_SAFE_KM * 1000 for p in points)

    def behind(self, name: str) -> bool:
        """Whether a texture, or a square of X-Plane's mesh made here (by its name), lies behind
        the aircraft, its track taken as ahead: what the disk budget takes first. Nothing is
        behind an aircraft that does not move."""
        from orthostudio.install.library import tile_from_name

        fix = self.last_fix
        tex = parse_texture_name(name)
        square = None if tex is not None else tile_from_name(name)
        if fix is None or fix.gs_ms <= MOVING_MS or (tex is None and square is None):
            return False
        lat, lon = tex.center if tex is not None else (square.lat + 0.5, square.lon + 0.5)
        turn = (bearing_deg(fix.lat, fix.lon, lat, lon) - fix.trk_deg + 180.0) % 360.0 - 180.0
        return abs(turn) > 90.0

    def _made_squares(
        self,
    ) -> tuple[dict[str, tuple[int, int]], dict[str, int], dict[str, float]]:
        """The squares of X-Plane's mesh made here on the disk, whatever the mesh Live streams
        onto (``xpsquares.Maker.kept``), by name: each square, its bytes, its last use."""
        kept = self.xplane_mesh.kept()
        where = {tile_name(*sq): sq for sq in kept}
        sizes = {name: kept[sq][0] for name, sq in where.items()}
        return where, sizes, {name: kept[sq][1] for name, sq in where.items()}

    def texture_budget(self) -> int:
        """The textures' share of Live's disk space, with the room the imagery cache leaves in its
        own: one space, as the user sets it; the roads' share kept aside when the night is on
        (:data:`ROADS_SHARE`)."""
        budget = self.disk_budget + max(0, self.cache_budget - self._cache_size)
        if self.night is None:
            return budget
        self.night.roads_cap = min(int(budget * ROADS_SHARE), ROADS_KEPT_MB * 10**6)
        return budget - self.night.roads_cap

    def evict(self) -> int:
        """Keep the pack, with the squares of X-Plane's mesh made here, under its disk budget and
        the imagery cache under its own. Builder thread."""
        from .texture import downgrade

        with self.lock:
            busy = set(self.in_flight) | set(self.queue)
            built = dict(self.built)
            copied = set(self.copied_up)
            other = set(self.other_look)
        with self._cache_may_fail():
            self._cache_size = self.cache.size_bytes()
        made, sizes, used = self._made_squares()
        held = self.x_plane_holds() if made else set()
        names = self.names
        wanted = names.held() if names is not None and made else set()

        def may_go(square: tuple[int, int], stream: set[tuple[int, int]]) -> bool:
            """A square made here is never taken off the disk while X-Plane may hold it or the
            pack holds it, or is to (``stream``, the stream's squares: read once for the
            candidates, ``wanted``, again for a square taken off, under the maker's lock)."""
            if square in held:
                return False
            if names is None:
                return True
            return not holds_square(names.pack_dir, square, stream)

        dropped = 0
        picks = pick(
            built,
            ChainMap(used, self.seen),
            lambda n: n not in busy and self.may_coarsen(n),
            self.texture_budget(),
            self.top_of,
            neutral=lambda n: n not in busy and self.far(n),
            behind=self.behind,
            lit=self._lit(),
            copied=copied,
            water=self._water_now(),
            night_block=self.night_block,
            squares=sizes,
            drop=lambda n: may_go(made[n], wanted),
            other_season=other,
        )
        for name, level in picks[:EVICT_BATCH]:
            if name in made:
                if self.xplane_mesh.drop(
                    made[name],
                    lambda sq: may_go(sq, names.held() if names is not None else set()),
                ):
                    dropped += 1
                    self.evicted += 1
                continue
            if name not in self.built:
                self._night_black(name)
                self.evicted += 1
                continue
            path = self.pack_dir / "textures" / name
            if not self._take(name, level):  # its square sets it, or a build has it
                continue
            missed = None  # a land made coarser whose water photo had no name to follow it in
            try:
                if level >= NEUTRAL_LEVEL and self.names is not None:
                    self._neutral(name)
                else:
                    top = dds.read_top(path)  # the file's size from its header: it keeps it
                    water = downgrade(path, level, self.pack_dir / neutral_file(top), file_top=top)
                    kept = max(level, top) if level <= 4 else None  # past 4: neutral (downgrade)
                    if water is None:  # its name may come after downgrade looked: looked again
                        missed = kept
                    self._water_built(name, water)
                    self._night_black(name)
                    if kept is not None:
                        from .texture import needs_copy

                        body, copy = writes.texture_bytes(kept, top, needs_copy(kept, top), None)
                        writes.add("textures made coarser (disk budget)", body + copy)
                with self.lock:  # before it leaves flight: a square then reads its level
                    self.built_version += 1
                    self.copied_up.discard(name)
                    if level >= NEUTRAL_LEVEL:
                        self.built.pop(name, None)
                        self.other_look.pop(name, None)
                        self.seen.pop(name, None)
                        self.patchy.pop(name, None)
                    else:  # its coarser levels still made without some photos: built again later
                        self.built[name] = level
            except OSError as e:
                self.log(f"  could not make {name} coarser: {e}")
                continue
            finally:
                self._leave_flight(name, missed)
            self.evicted += 1
        if picks:
            coarser = sum(1 for name, _ in picks[:EVICT_BATCH] if name not in made)
            old = sum(1 for name, _ in picks[:EVICT_BATCH] if name in other)
            seasons = f" ({old} of another season)" if old else ""
            gone = (
                f", {dropped} square{'' if dropped == 1 else 's'} of X-Plane's mesh taken off the "
                "disk, made again as X-Plane comes"
                if dropped
                else ""
            )
            self.log(
                f"  disk budget: {coarser} textures made coarser{seasons}{gone}, "
                f"{self.disk_used() / 1e9:.1f} GB of "  # after the eviction
                f"{self.texture_budget() / 1e9:.0f} GB now"
            )
        if self._cache_size > self.cache_budget:
            # the file's pages asked, the pieces' bytes counted: a little more goes
            with self._cache_may_fail():
                self.cache_freed += self.cache.evict_oldest(
                    self._cache_size - int(self.cache_budget * TARGET)
                )
        return len(picks)

    def start(self) -> None:
        self._mark_open()
        self.profiler = profiler.from_env()  # test flights only (OSXP_LIVE_PROFILE)
        self._thread = threading.Thread(target=self.build_loop, name="live-builder", daemon=True)
        self._thread.start()
        if self._xplane_squares is not None:  # X-Plane's own scenery, read aside (_bare_near)
            threading.Thread(
                target=self._read_xplane_squares, name="live-xplane-squares", daemon=True
            ).start()
        if self.names is not None:
            self.names.start()

    def built_copy(self) -> dict[str, int]:
        """The textures built and their levels, a copy."""
        with self.lock:
            return dict(self.built)

    def close(self) -> None:
        self.stop.set()
        self.ground.close()
        if self._thread is not None:
            self._thread.join()
        if self.names is not None:
            self.names.close()
        self.xplane_mesh.close()  # once nothing asks for a square any more
        if self.night is not None:
            self.night.close()
        if self.profiler is not None:
            self.profiler.close()
        self.save(closed=True)

    def _lit(self) -> dict[str, int]:
        """The night textures the disk counts, by level (orthostudio.live.nightwork)."""
        return {} if self.night is None else self.night.counted()

    def _water_now(self) -> dict[str, int]:
        """The water photos the disk counts, by the level they follow, a copy: the squares'
        thread changes them meanwhile."""
        with self.lock:
            return dict(self.water)

    def disk_used(self, built: dict[str, int] | None = None) -> int:
        """The disk of the textures built, as their files hold them, and of the squares of
        X-Plane's mesh made here (evict.usage)."""
        with self.lock:  # other threads change both while they are counted
            built = dict(self.built) if built is None else built
            copied = set(self.copied_up)
        return usage(
            built,
            self.top_of,
            self._lit(),
            copied,
            self._water_now(),
            self.night_block,
            self._made_squares()[1],
        )

    def save(self, closed: bool = False) -> None:
        """The record written. ``closed``: the last save, nothing written after it."""
        with self.lock:  # the builder changes them meanwhile
            textures = dict(self.built)
            seen = {n: round(t) for n, t in self.seen.items() if n in textures}
            patchy = sorted(n for n in self.patchy if n in textures)
            lacking = [n for n in patchy if self.patchy[n][2]]
            stale = dict(self.stale)
            season, north = self.season, self.north
            copied = sorted(n for n in self.copied_up if n in textures)
            water = dict(self.water)
            look, other_looks = self._looks_record()
        lit = self._lit()  # the stale ones' too: their night is on the disk until put back black
        try:
            meta = load_built(self.pack_dir)
            meta["look"] = list(look.values())  # the season colours most textures have
            meta["other_looks"] = other_looks  # the textures with other colours, and which
            meta["season"], meta["north"] = season, north
            meta["stale"] = stale
            meta["photo_floor"] = PHOTO_FLOOR_RULE  # the textures recorded follow the floors
            if self.screen is not None:
                meta["screen"] = self.screen
            meta["textures"] = textures
            meta["seen"] = seen
            meta.pop("grown", None)  # a pack's record from when textures grew
            meta["patchy"], meta["lacking"] = patchy, lacking
            meta["lit"], meta["copied"] = lit, copied  # what their files hold besides (evict.usage)
            meta["water"] = water
            meta["updated"] = meta["copied_with"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            meta["other_looks_with"] = meta["updated"]
            meta["closed_with"] = meta["updated"] if closed else None
            meta["white_fill"] = [WHITE_FILL_RULE, meta["updated"]]
            if self.night is not None:  # made still at the next start (NightWork.recall)
                meta["nights"] = self.night.record(meta["updated"])
            size = save_built(self.pack_dir, meta)
        except OSError as e:  # held by another program: as a stop between two saves, never fatal
            self.log(f"  Live's record of its textures not saved ({e}): saved whole next time")
            return
        writes.add("Live's record of its textures", size)

    def snapshot(self) -> dict:
        """What the streamer is doing, counted by level (0 the sharpest, 4 the 256 px one): the
        status line's figures, and the Live window's. ``urgent``, what its « Late » says: the
        urgent textures not built yet (:meth:`_urgent_locked`, those a start waits for), queued or
        on their way (photos coming, waiting for an encoder or encoding), that a DSF X-Plane may
        hold names (:meth:`shows`), those it may be showing now."""
        held = self.x_plane_holds()
        with self.lock:  # counted here: the builder changes all of them meanwhile
            queued = Counter(level for _, level in self.queue.values())
            pressing = self._urgent_locked()
            flying = len(self.in_flight)
            built = dict(self.built)
            done = dict(self.done)
            patched = self.patched_built
        seen: dict = {}
        urgent = sum(1 for name in pressing if self.shows(name, held, seen))
        dl = self.downloader
        return {
            "first_level": MIN_LEVEL,  # the lists below: levels -1 (8192 px) to 4 (256 px)
            "queued": [queued.get(lv, 0) for lv in LEVELS],
            "urgent": urgent,
            "building": flying,
            "ready": self.ready_now,  # of those, their photos in, waiting for an encoder
            "encoding": self.encoding_now,  # and being encoded
            "pieces_awaited": self.pieces_pending,
            "built": [done.get(lv, 0) for lv in LEVELS],  # since the streamer started
            "downloaded": getattr(dl, "downloaded", 0),
            "downloaded_bytes": getattr(dl, "bytes", 0),
            "from_cache": self.from_cache,
            "failed": getattr(dl, "failed", 0),
            "backups": getattr(dl, "backups", 0),  # pieces from the backup where the source failed
            "patched": patched,  # of the built, those without some pieces: built again later
            # the sources whose server refuses this computer (Downloader.refusing), the chosen one
            # while it answers nothing (unanswered), and whether downloads fail now (failing):
            # the window says so
            "refused_by": dl.refusing() if hasattr(dl, "refusing") else [],
            "unanswered": dl.unanswered() if hasattr(dl, "unanswered") else None,
            # the backup's name while the photos come from it, the chosen source down
            "backing": dl.backing() if hasattr(dl, "backing") else None,
            "failing": dl.failing() if hasattr(dl, "failing") else False,
            "disk_bytes": self.disk_used(built),
            "disk_budget": self.texture_budget(),
            "read_early": self.read_early,
            # their 8192 px photos, those X-Plane shows (mapdata.shown)
            "at_8192": sum(
                1 for name, level in built.items() if shown(level, self.top_of(name)) < 0
            ),
            "tint_8192": self.tint_8192,
            "season": self.season_here(),
            "stale": len(self.stale),
            "flight_plan": None
            if self.flight_plan is None
            else {
                "name": self.flight_plan.name,
                "following": self.on_route,
                "points": route_points(self.flight_plan.points),  # the window's map draws it
            },
            # a jump: the window's ask and how it went, whether one can be made now and which,
            # and the plan's points still ahead of the aircraft, the window's choices
            "jump": {
                **self.jump,
                "can": self.jump_can,
                **self.points_ahead(),
                "open": self.jumps_open(),
            },
            # Live's pause: its phase (None, "finishing", "paused", or "waiting" while X-Plane has
            # no scenery of its own round the aircraft), whether it may begin now (Live following
            # the aircraft), the textures still to finish
            "standby": {
                "state": self.standby,
                "can": self.flying,
                "left": self.standby_left,
            },
            # X-Plane's image, and how far it reads 4096 px of a ZL16 texture there
            "screen": None
            if self.screen is None
            else {**self.screen, "scale": self.scale, "km_4096": ring_km(0, 16) * self.scale},
        }

    def points_ahead(self) -> dict:
        """A jump's choices (orthostudio.live.jump): the flight plan's points still ahead of the
        aircraft, ``points`` [{"index", "ident", "min", "marker"}]: the minutes to each at the
        ground speed (None too slow), and to the plan's end, ``minutes_left``, beyond which a jump
        of minutes is refused; SimBrief's TOC and TOD only markers of where they lie (no
        place an FMS knows; the top of descent has its own button, which ``tod_why`` says why it
        cannot take, None when it can: "no-tod", "tod-near" or the plan's reason); none without a
        position or a plan of this flight, and ``plan_why`` says why: "no-data" (no position from
        X-Plane yet), "no-plan", or "off-plan" (another flight's, far or flown the other way)."""
        here, fix = self._points.get("aircraft"), self.last_fix
        if here is None or fix is None:
            return {"points": [], "minutes_left": None, "tod_why": "no-data", "plan_why": "no-data"}
        plan, why = plan_here(self.flight_plan, *here, fix.trk_deg, fix.gs_ms)
        if plan is None:
            return {"points": [], "minutes_left": None, "tod_why": why, "plan_why": why}
        done = plan.km_at(*here)
        ahead = [i for i in range(len(plan.points)) if plan.km_of(i) > done]
        idents = [plan.idents[i] if i < len(plan.idents) else str(i) for i in ahead]
        per_min = km_a_minute(fix.gs_ms)
        return {
            "points": [
                {
                    "index": i,
                    "ident": ident,
                    "min": None if per_min is None else round((plan.km_of(i) - done) / per_min),
                    "marker": ident in PSEUDO_POINTS,
                }
                for i, ident in zip(ahead, idents, strict=True)
            ],
            "minutes_left": None
            if per_min is None
            else (plan.km_of(len(plan.points) - 1) - done) / per_min,
            "tod_why": tod_refusal(plan, done),
            "plan_why": None,
        }

    def jumps_open(self) -> list[str]:
        """The jumps that can be made now (orthostudio.live.jump), which the window's buttons and
        X-Plane's Plugins menu offer alike: none while the plugin says the aircraft cannot jump or
        one is under way; else the top of descent where a jump to it can be made, a point where
        one is ahead (:meth:`points_ahead`), the minutes fast enough to count them."""
        if not (self.jump_can or {}).get("ok") or self.jump.get("state") in UNDER_WAY:
            return []
        ahead, fix = self.points_ahead(), self.last_fix
        return [
            kind
            for kind, ok in (
                ("tod", ahead["tod_why"] is None),
                ("point", any(not p["marker"] for p in ahead["points"])),
                ("minutes", fix is not None and km_a_minute(fix.gs_ms) is not None),
            )
            if ok
        ]

    def status(self) -> str:
        s = self.snapshot()

        def by_level(counts: list[int]) -> str:  # "4096 px: 3, 2048 px: 12"
            return ", ".join(
                f"{dds.size_of(lv)} px: {n}" for lv, n in zip(LEVELS, counts, strict=True) if n
            )

        q = by_level(s["queued"]) or "empty"
        d = by_level(s["built"]) or "nothing yet"
        night_late = self.night.late() if self.night is not None else 0
        return (
            f"late {s['urgent']} | queue {q}, building {s['building']} "
            f"({s['ready']} ready to encode), "
            f"{s['pieces_awaited']} pieces awaited | built {d} | "
            f"pieces {s['downloaded']} downloaded ({s['downloaded_bytes'] / 1e6:.0f} MB), "
            f"{s['from_cache']} from cache"
            + (f", {s['failed']} failed" if s["failed"] else "")
            + (f", {s['backups']} from the backup source" if s["backups"] else "")
            + (f" | built without some pieces: {s['patched']}" if s["patched"] else "")
            + f" | disk {s['disk_bytes'] / 1e9:.1f}/{s['disk_budget'] / 1e9:.0f} GB"
            + (f" | night late {night_late}" if night_late else "")
            + (" | X-Plane read early" if s["read_early"] else "")
            + (
                " | Live paused"
                if self.standby == PAUSED
                else f" | pausing, {self.standby_left} textures to finish"
                if self.standby == FINISHING and self.standby_left
                else " | pausing"
                if self.standby == FINISHING
                else " | pause waiting: X-Plane has no scenery of its own round the aircraft"
                if self.standby == WAITING
                else ""
            )
        )


def why_nothing_comes(downloader) -> str:
    """Why no piece comes, for the log: the sources refusing this computer, else how the requests
    fail in curl's words, else the internet."""
    refusing = downloader.refusing() if hasattr(downloader, "refusing") else []
    if refusing:
        verb = "refuses" if len(refusing) == 1 else "refuse"
        return f"{' and '.join(refusing)} {verb} this computer: access denied"
    failing = getattr(downloader, "last_error", "")
    return f"the requests fail: {failing}" if failing else "is the internet there?"


def read_before_ready(ready_at: float | None, xplane_started: float | None) -> bool:
    """With ``--from``, whether X-Plane may have read textures before they were built: it started
    before the area was ready (or we cannot tell). Then the log says so once everything is."""
    return ready_at is None or xplane_started is None or xplane_started < ready_at


@dataclass
class Arrival:
    """A flight X-Plane is about to load, or is loading: where, and what the plugin was told."""

    lat: float
    lon: float
    name: str
    # "from" (--from), "click" (Freeflight.prf), "plugin", "jump" (Live's window, the plugin
    # moving the aircraft once held: orthostudio.live.jump)
    how: str
    since: float
    ready_at: float | None = None  # when everything X-Plane will read there was built
    held: bool = False  # the plugin held X-Plane for it, once at least (may_have_read_early)
    # a jump's: once Live's GO let the plugin move the aircraft, the time its turn's packets were
    # read (math.inf during that turn: a packet X-Plane sent before the hold may wait in the
    # socket); a packet after it is X-Plane at the destination
    go_at: float | None = None
    released: bool = False  # the plugin or the pause let X-Plane go with everything built
    stalled: bool = False  # ... or because nothing downloaded any more
    told_wait: float = 0.0  # when Live last told X-Plane to wait for it, 0 once told to go

    elsewhere_since: float | None = None  # X-Plane running somewhere else since then
    # the most textures and night textures seen left for it while wanted: the bar's whole
    most: int = 0
    most_night: int = 0
    bar: float = 0.0  # the bar as last shown, which never goes back (progress)
    most_grounds: int = 0  # the most squares seen with their ground being made
    # what is left, as the plugin, the pause window and Live's window all show it (start_count)
    shown: dict | None = None
    counted: float = 0.0  # when it was worked out
    # the flight's day of the year from 0 and UTC hours, as the plugin read them in X-Plane
    held_time: tuple[float, float] | None = None
    # where X-Plane says it loads the flight (the plugin's HOLD): its squares waited for too
    held_at: tuple[float, float] | None = None
    loading: bool = (
        True  # X-Plane went through a load since: its position stopped, or the plugin spoke
    )
    # where X-Plane flew last as this start was chosen, and when it said so: the position its
    # plugin may still read while it loads the start, after a teleport
    left_from: tuple[float, float] | None = None
    left_at: float = 0.0

    def progress(
        self, left: int, night_left: int, night: bool, squares: int = 0, grounds: int = 0
    ) -> float:
        """The bar: the share done of the count the start shows, its textures and, while it waits
        for them, its night ones, each part's whole the most seen while it is wanted, never full
        with work left or while ``squares`` round it have files not made yet. It never goes back:
        work added holds it until the share done passes it. The night found at the HOLD is a new
        whole: the bar starts again from it, never full or held while every night texture is to
        make. While ``grounds`` squares have their ground being made (X-Plane's mesh made on this
        computer), its first :data:`GROUND_SHARE` goes with them, the textures' after it."""
        if grounds:
            self.most_grounds = max(self.most_grounds, grounds)
            self.bar = max(self.bar, GROUND_SHARE * (1.0 - grounds / self.most_grounds))
            return self.bar
        base = GROUND_SHARE if self.most_grounds else 0.0
        if night and night_left and not self.most_night:
            self.bar = base  # the night found: a new whole
        self.most = max(self.most, left)
        self.most_night = max(self.most_night, night_left) if night else 0
        whole = self.most + self.most_night
        done = 1.0 - (left + night_left) / whole if whole else 1.0
        done = base + (1.0 - base) * done
        if left + night_left or squares:
            done = min(done, 0.99)
        self.bar = max(self.bar, done)
        return self.bar

    def count(
        self,
        left: int,
        building: int,
        night_left: int,
        done: float,
        squares: int = 0,
        nothing_comes: bool = False,
    ) -> dict:
        """What a start waits for: its textures and its night ones, those all of whose photos are
        in, its progress, the squares round it whose files are not made yet; ready when no texture
        and no square is left. No piece for STALL_S (``nothing_comes``, :func:`start_count`): the
        night textures counted alone, NIGHT_WAIT_S at most, then ``stalled``. The plugin, the
        pause window and Live's window say what is left from ``left``, ``building``, ``night`` and
        ``squares``, each by its own rule."""
        nights_only = nothing_comes and night_left > 0
        self.shown = {
            "left": night_left if nights_only else left + night_left,
            "building": night_left if nights_only else building + night_left,
            "night": night_left,
            "progress": done,
            "squares": squares,
            "ready": left + night_left == 0 and squares == 0,
            "stalled": nothing_comes and not night_left,
        }
        return self.shown

    def holding(self, now: float) -> bool:
        """X-Plane waits for it now: Live told it to wait, at the plugin's HOLD or in its pause,
        less than HELD_FRESH_S ago, and not to go since."""
        return 0.0 <= now - self.told_wait < HELD_FRESH_S

    def near(self, lat: float, lon: float) -> bool:
        return haversine_m(self.lat, self.lon, lat, lon) <= JUMP_KM * 1000.0

    def holds_for(self, lat: float, lon: float) -> bool:
        """The plugin's position is this start's: near it, or where the same X-Plane flew last as
        it was chosen, which the plugin may still read after a teleport. Anywhere else is where
        X-Plane loads the flight: a click is no proof, X-Plane writes Freeflight.prf as it quits
        too, and a flight it then loads through its web API saves none (a flight to Lyon answered
        for Geneva, 2026-11-11); nor is an X-Plane started since, which a situation saved there
        may bring back (the review of 2026-11-11)."""
        if self.near(lat, lon):
            return True
        old = self.left_from
        if old is None or haversine_m(*old, lat, lon) > JUMP_KM * 1000.0:
            return False
        from .scenery import xplane_started_at  # the X-Plane that said it, not one started since

        started = xplane_started_at()
        return started is None or started <= self.left_at

    def certain(self, now: float) -> bool:
        """Said by X-Plane itself (a click just now), by ``--from`` or by Live (a jump, which the
        plugin makes): X-Plane goes there, even while it still runs where it was."""
        return self.how in ("from", "jump") or (
            self.how == "click" and now - self.since < LOADING_S
        )


def longest_frame(said: str) -> int | None:
    """The longest frame of the second the plugin's ask says (``max=123 n=45``: 123 ms, 45 frames),
    None when it says none (an older plugin)."""
    for word in said.split():
        if word.startswith("max="):
            with contextlib.suppress(ValueError):
                return int(word[4:])
    return None


COUNT_EVERY_S = 1.0
"""A start's count kept this long for Live's window (8,000 textures: 7 ms to count)."""


def start_count(streamer: Streamer, arrival: Arrival, now: float, fresh: bool = False) -> dict:
    """What a start waits for, worked out in this one place: the textures X-Plane may show there
    and, at night, the night ones round it, those all of whose photos are in, its progress, and
    the squares of X-Plane's window round it and round where X-Plane says it loads whose files are
    not made yet (:meth:`Streamer.squares_left`, ``sq=``). The plugin, the
    pause window and the start's readiness take it as it is (``fresh``), Live's window as it was
    at most :data:`COUNT_EVERY_S` before, X-Plane held or not; the start is ready when no texture
    and no square is left. No piece for STALL_S: NIGHT_WAIT_S at most, then stalled
    (:meth:`Arrival.count`). The start is planned again at once (:meth:`Streamer.plan`) before it
    is counted where the night begins here (the time the plugin read)."""
    if not fresh and arrival.shown is not None and now - arrival.counted < COUNT_EVERY_S:
        return arrival.shown
    arrival.counted = now
    began = False
    if streamer.night is not None:
        was = streamer.night.night
        streamer.night.tick((arrival.lat, arrival.lon), arrival.held_time, streamer.built_copy)
        began = streamer.night.night and not was
    if began:
        streamer.plan(Fix(arrival.lat, arrival.lon), x_plane_there=False, starting=True)
    left = streamer.urgent_left()
    nothing_comes = left > 0 and streamer.stalled_s() > STALL_S
    night_left, night = 0, False
    if streamer.night is not None:
        night_left = streamer.night.start_left(0 if nothing_comes else left)
        night = streamer.night.start_night
    held_at = [arrival.held_at] if arrival.held_at is not None else []
    grounds = streamer.grounds_left((arrival.lat, arrival.lon), *held_at)
    if grounds:  # its textures not all known: the squares whose ground is being made, alone
        done = arrival.progress(0, 0, night, grounds=grounds)
        return arrival.count(0, 0, 0, done, grounds, False)
    squares = streamer.squares_left((arrival.lat, arrival.lon), *held_at)
    done = arrival.progress(left, night_left, night, squares)
    return arrival.count(left, streamer.urgent_building(), night_left, done, squares, nothing_comes)


def may_have_read_early(arrival: Arrival, xplane_started: float | None) -> bool:
    """Whether X-Plane, now there, may have read textures of the start before they were built."""
    if arrival.released:
        return False  # the plugin held it until everything was built
    if arrival.ready_at is not None and arrival.ready_at - arrival.since < 1.0:
        return False  # already built when X-Plane was told to start there
    if arrival.how == "from" and not arrival.held:
        return read_before_ready(arrival.ready_at, xplane_started)
    return True


def notice_text(notice: dict) -> str:
    """The notice as the log says it, and the plugin in English (:func:`plugin_note`); the
    window has its own words."""
    name = REGION_NAMES.get(notice["region"], notice["region"])
    if notice.get("installed"):
        return f"{name} is installed: used from Live's next start with X-Plane closed"
    if notice.get("xplane"):  # both ways in a few words: the window says them in full
        return f"no mesh here: add {name} (X-Plane or Live)"
    return f"no mesh here: install {name} in the Live window"


def plugin_note(notice: dict, language: str) -> str:
    """The notice as the plugin shows it in X-Plane, in the Live window's language, on the one
    line of its box."""
    if language != "fr":
        return f"Live: {notice_text(notice)}"
    name = REGION_NAMES_FR.get(notice["region"], notice["region"])
    if notice.get("installed"):
        return f"Live : {name} installée, servira au prochain démarrage de Live, X-Plane fermé"
    if notice.get("xplane"):
        return f"Live : pas de mesh ici, ajoutez {name} (X-Plane ou Live)"
    return f"Live : pas de mesh ici, installez {name} dans Live"


_EXPECTED = {
    "from": "building around {} before X-Plane loads it",
    "click": "X-Plane is starting a flight at {}: building there",
    # X-Plane also saves its start when it quits, and nothing tells the two apart yet
    "click_running": (
        "X-Plane's next start is {} (a new flight, or X-Plane quitting): building there"
    ),
    "plugin": "X-Plane is loading a flight at {}: building there",
    "jump": "jumping to {}: X-Plane waits while the ground there is built",
}


class Rate:
    """The download rate over the last few seconds, in megabytes a second."""

    def __init__(self, window_s: float = 3.0):
        self.window_s = window_s
        self.samples: list[tuple[float, int]] = []

    def mbs(self, now: float, total_bytes: int) -> float:
        self.samples.append((now, total_bytes))
        while len(self.samples) > 2 and now - self.samples[1][0] >= self.window_s:
            self.samples.pop(0)
        t0, b0 = self.samples[0]
        return (total_bytes - b0) / 1e6 / (now - t0) if now > t0 else 0.0


def progress_report(
    streamer: Streamer,
    values: dict[str, float],
    arrival: Arrival | None,
    now: float,
    last_packet: float,
    mbs: float,
) -> dict:
    """What the Live window shows: what X-Plane sends, the start it loads, the streamer's figures.

    ``data`` is ``none`` before X-Plane sends its position, ``fresh`` while it does, and ``stale``
    once it stops: X-Plane loads a flight, or has quit."""
    aircraft = None
    if values.get("lat"):
        aircraft = {
            "lat": values["lat"],
            "lon": values.get("lon", 0.0),
            "alt_ft": values.get("alt_m", 0.0) * 3.28084,
            "gs_kt": values.get("gs_ms", 0.0) * 1.94384,
            "trk": values.get("trk_deg", 0.0),
            "hdg": values.get("hdg_deg", values.get("trk_deg", 0.0)),
        }
    fix = streamer.last_fix
    camera_km = None
    camera = None
    if fix is not None and fix.cam_lat is not None and fix.cam_lon is not None:
        camera_km = haversine_m(fix.lat, fix.lon, fix.cam_lat, fix.cam_lon) / 1000.0
        # the ground under the camera from the aircraft, as X-Plane counts it to choose the
        # levels it takes there: in three dimensions, with the aircraft's height (the map's line)
        camera = {
            "lat": fix.cam_lat,
            "lon": fix.cam_lon,
            "from_aircraft_km": math.hypot(camera_km, max(0.0, fix.agl_m) / 1000.0),
        }
    start = None
    if arrival is not None:
        start = {
            "name": arrival.name,
            "jump": arrival.how == "jump",  # a jump in flight (orthostudio.live.jump), not a start
            "held": arrival.holding(now),  # X-Plane waits on its loading screen
            **start_count(streamer, arrival, now),
            # ready once everything was (ready_at), the window's card gone for good
            "ready": arrival.ready_at is not None,
            "seconds": now - arrival.since,
        }
    fresh = now - last_packet < FRESH_S
    if aircraft is not None and fresh:
        here = (aircraft["lat"], aircraft["lon"])
    elif arrival is not None:
        here = (arrival.lat, arrival.lon)
    else:
        here = (None, None)
    return {
        "data": "none" if aircraft is None else "fresh" if fresh else "stale",
        "aircraft": aircraft,
        "camera_km": camera_km,
        "camera": camera,
        "start": start,
        "mbs": mbs,
        "notice": streamer.notice_at(*here),
        "streamer": streamer.snapshot(),
    }


def xplane_time(values: dict) -> tuple[float, float] | None:
    """X-Plane's day of the year and UTC hours, as its datarefs say (None before they come)."""
    if "day" not in values or "zulu_s" not in values:
        return None
    return float(values["day"]), float(values["zulu_s"]) / 3600.0


def run(
    streamer: Streamer,
    xp,
    start: Fix | None = None,
    should_stop: Callable[[], bool] = lambda: False,
    log: Callable[[str], None] = print,
    gate=None,
    start_name: str | None = None,
    report: Callable[[dict], None] | None = None,
    language: Callable[[], str] = lambda: "en",
    departure: Callable[[], tuple[float, float, str] | None] = lambda: None,
    season_for: Callable[..., tuple[str, str, str]] | None = None,
    between: Callable[[], None] = lambda: None,
    pauser=None,
    jump: Callable[[], tuple[str, object] | None] = lambda: None,
    standby: Callable[[], bool | None] = lambda: None,
) -> None:
    """Follow X-Plane over UDP until Ctrl-C (or ``should_stop``), planning every two seconds.

    ``gate`` (``orthostudio.live.gate.Gate``) hears of a flight's start from Freeflight.prf and
    from the plugin,
    and holds X-Plane until everything it will read there is built. ``report`` is given every
    second what the Live window shows (:func:`progress_report`). ``departure``: a start the Live
    window asks to prepare before X-Plane loads it (lat, lon, its name), as ``--from``.
    ``season_for(lat, day=None)``: the season of a start at that latitude, why, and the northern
    hemisphere's (each texture then follows its own latitude), when it follows X-Plane's date
    (``day``: the flight's, as the plugin gives it while X-Plane loads it; else the one X-Plane
    saved); None: the season chosen stays. ``between``: asked every BETWEEN_S whether
    anything changed between two flights (``session.own_ground_watch``). ``pauser``
    (``orthostudio.live.pause.Pauser``) pauses X-Plane at a new location chosen in flight, which
    the plugin cannot hold: kept paused, with Live's own loading window over it, as the plugin's
    HOLD is held. ``jump``: a jump the Live window asks (``orthostudio.live.jump``), taken once;
    ``standby``: its Pause (True) or Resume (False), taken once (:meth:`Streamer.begin_standby`),
    which a new start ends too."""
    from .gate import place_in
    from .pause import start_key
    from .pause import start_name as prefs_start_name  # start_name: the --from start's
    from .pause_window import PauseWindow, lines
    from .scenery import xplane_pid, xplane_started_at

    pause_window: PauseWindow | None = None

    fields = [name for name, _ in DATAREFS]
    values: dict[str, float] = {}
    arrival: Arrival | None = None
    last_plan = last_status = last_save = last_packet = last_subscribe = last_wait = 0.0
    last_writes = time.monotonic()
    last_pool = last_between = 0.0
    wanted_jump: tuple[str, object] | None = None  # the window's jump, until the plugin asks
    before: tuple[Fix, float] | None = None  # the last position planned, and when X-Plane sent it
    last_report = 0.0

    rate = Rate()
    xplane: dict[str, int | None] = {"pid": None}

    def pool_now() -> tuple[int, int] | None:
        """X-Plane's background workers now (machine.xplane_pool), its process looked up again
        when not known or when it shows none."""
        pid = xplane["pid"]
        reading = machine.xplane_pool(pid) if pid else None
        if reading is None or reading[1] == 0:
            pid = xplane["pid"] = xplane_pid()
            reading = machine.xplane_pool(pid) if pid else None
        return reading

    if FROZEN_IN_FLIGHT:
        log("  a test flight's: Live builds nothing once the aircraft flies (frozen in flight)")

    def ground_refused(name: str, lat: float, lon: float) -> bool:
        """A jump's destination whose highest ground comes within GROUND_MARGIN_FT of the
        aircraft: refused, said and logged. Checked as soon as its heights are known: at the click
        where they are on the disk (a region of Live's mesh, a square made before), else once the
        hold made its squares (orthostudio.live.jump)."""
        highest = streamer.ground.highest_round_m(lat, lon)
        if not too_low_for_ground(float(values.get("alt_m", 0.0)), highest):
            return False
        ground_ft = round((highest or 0.0) * FT_PER_M)
        streamer.jump = {"state": "refused", "code": "ground", "to": name, "ground_ft": ground_ft}
        log(f"  jump to {name} refused: the ground there reaches {ground_ft} ft; it stays")
        return True

    def jump_gone() -> None:
        """A jump asked or held for, gone without the move (X-Plane on elsewhere, another start,
        X-Plane quit before its ask): the window may ask again."""
        nonlocal wanted_jump
        wanted_jump = None
        if streamer.jump.get("state") in UNDER_WAY:
            streamer.jump = {"state": "refused", "code": "off"}

    def take_jump(asked: tuple[str, object]) -> None:
        """A jump the pilot asked, one at a time: the window's made at the plugin's next ASK, the
        Plugins menu's in the answer to the ASK it comes with."""
        nonlocal wanted_jump
        if streamer.jump.get("state") in UNDER_WAY:
            log(f"  jump {asked[0]} asked while one is under way: not made")
            return
        wanted_jump = asked
        streamer.jump = {"state": "asked", "kind": asked[0]}

    def start_season(how: str, lat: float, day: int | None) -> bool:
        """A start's season, never one in flight, a jump's included: the date X-Plane saved at
        the click, or the one the plugin gives as X-Plane holds; a flight X-Plane loads unclicked
        (its web API, a situation) saves none, so its LOAD waits for the HOLD's date. Whether it
        changed."""
        if season_for is None or how == "jump" or (day is None and how == "plugin"):
            return False
        return streamer.choose_season(*season_for(lat, day))

    def expect(lat: float, lon: float, name: str, how: str, day: int | None = None) -> None:
        nonlocal arrival
        streamer.end_standby(f"a new start at {name}")  # the start as any start
        if how != "jump":
            jump_gone()
        # A click while X-Plane runs is a start only once X-Plane stops to load it: X-Plane also
        # writes Freeflight.prf when it quits.
        arrival = Arrival(
            lat,
            lon,
            name,
            how,
            time.time(),
            loading=not ("lat" in values and time.time() - last_packet < FRESH_S),
            # the last position X-Plane sent, however old: the click may be read late
            left_from=(values["lat"], values["lon"]) if "lat" in values else None,
            left_at=last_packet,
        )
        if gate is not None:  # the gate's word to a waiting X-Plane while this start is planned
            gate.hold_at(name, language())
        # set these before the plan, because the plan asks for the squares
        held = gate is not None
        streamer.starting = held
        streamer.jumping = held and how == "jump"
        streamer.start_held = held and not streamer.jumping
        streamer.masks_until = time.time() + xpsquares.MASKS_WAIT_S if held else 0.0
        start_season(how, lat, day)
        if streamer.night is not None:  # night at the start's time: its lights made first
            streamer.night.start(lat, lon, streamer.built_copy)
        streamer.plan(Fix(lat, lon), x_plane_there=False, starting=True)
        if how != "jump":
            streamer.refresh_flight_plan()  # a new flight may have a new plan
        if streamer.covers(lat, lon):
            said = "click_running" if how == "click" and not arrival.loading else how
            log(_EXPECTED[said].format(name))
        else:
            notice = streamer.notice_at(lat, lon)
            what = notice_text(notice) if notice else "no region has a mesh there"
            log(f"{name}: {what}")

    from .cameralog import CameraLog

    camera = CameraLog(  # how far external views go, and the reach they needed
        streamer.pack_dir / "_live" / "camera.json",
        first_ring=1 if streamer.zooms.top(16) == MIN_LEVEL else 0,
    )
    # Nothing guessed: the start is the one the user chooses in X-Plane (the click, or the plugin
    # as the flight loads), or gives with --from. X-Plane's last start was built at once, and the
    # last SimBrief plan asked for and drawn, as if the user meant to fly them again (a user,
    # 2026-09-27: "nothing says I want to fly my last flight").
    streamer.start()
    if start is not None:
        expect(start.lat, start.lon, start_name or f"{start.lat:.3f} {start.lon:.3f}", "from")
    try:
        while not should_stop():
            if streamer.crashed is not None:
                raise SystemExit(f"the streamer stopped: {streamer.crashed!r}")
            if streamer.names is not None and streamer.names.crashed is not None:
                raise SystemExit(f"the squares' files stopped: {streamer.names.crashed!r}")
            now = time.time()
            if now - last_between >= BETWEEN_S:
                last_between = now
                between()
            mbs = rate.mbs(now, getattr(streamer.downloader, "bytes", 0))
            if streamer.night is not None:  # its night textures, X-Plane running or not yet
                streamer.night.pump()
            # X-Plane flying, no start pending: the encoders leave it its cores (submit_ready)
            streamer.flying = "lat" in values and now - last_packet < FRESH_S and arrival is None
            if (
                pauser is not None
            ):  # its pause is for a flight X-Plane flies, the loads are the plugin's
                pauser.flying = "lat" in values and now - last_packet < FRESH_S
            wanted = departure()  # the window's Preload: a start before X-Plane loads it
            asked_jump = jump()  # the window's jump
            if asked_jump is not None:
                take_jump(asked_jump)
            asked_standby = standby()  # the window's Pause or Resume, planned at once
            if asked_standby is not None:
                if asked_standby:
                    streamer.begin_standby()
                else:
                    streamer.end_standby("Resume, in Live's window")
                last_plan = 0.0
            if wanted is not None:
                expect(*wanted, "from")
            if gate is not None:
                clicked = gate.new_start()
                if clicked is not None:
                    expect(*clicked, "click")
                running = "lat" in values and now - last_packet < FRESH_S
                requests = gate.requests()
                late = gate.stood_in()
                if late:
                    log(
                        f"  Live was busy {max(late):.1f} s: the gate told X-Plane to wait "
                        f"meanwhile ({len(late)} times)"
                    )
                for kind, lat, lon, addr, why in requests:
                    if kind == "ASK":  # the plugin, every second of a flight: a notice for it?
                        frame = longest_frame(why)  # and its longest frame that second
                        if frame is not None and frame >= STUTTER_MS:
                            log(
                                f"  X-Plane stuttered: a frame of {frame} ms; Live was encoding "
                                f"{streamer.encoding_now} textures, downloading {mbs:.1f} MB/s"
                            )
                        state = jump_state(why)
                        if state is None:
                            streamer.jump_can = None
                        else:
                            code = refusal(
                                values.get("alt_m"),
                                not state["air"],
                                state["paused"],
                                state["replay"],
                                state["net"],
                                standby=streamer.standby is not None,
                            )
                            streamer.jump_can = {"ok": code is None, "why": code}
                            if state["dirto"] and streamer.jump.get("state") == "done":
                                streamer.jump["fms"] = state["dirto"]  # its DIRECT TO, tried
                            if state["want"] is not None:  # clicked in X-Plane's Plugins menu
                                take_jump(state["want"])
                        if wanted_jump is not None:
                            kind_asked, value = wanted_jump
                            wanted_jump = None
                            code = "plugin" if state is None else streamer.jump_can["why"]
                            try:
                                if code is not None or "lat" not in values:
                                    raise JumpRefusedError(code or "no-data")
                                moving = streamer.last_fix  # track and speed as Live works
                                # them out (motion_from_positions), as the window's points
                                to = destination(
                                    kind_asked,
                                    value,
                                    streamer.flight_plan,
                                    values["lat"],
                                    values["lon"],
                                    moving.trk_deg if moving else values.get("trk_deg", 0.0),
                                    moving.gs_ms if moving else values.get("gs_ms", 0.0),
                                )
                            except JumpRefusedError as e:
                                streamer.jump = {"state": "refused", "code": e.code}
                                log(f"  jump refused: {e.code}")
                            else:
                                if not ground_refused(to.name, to.lat, to.lon):
                                    expect(to.lat, to.lon, to.name, "jump")
                                    streamer.jump = {  # before the plugin hears it
                                        "state": "holding",
                                        "to": to.name,
                                        "direct_to": to.direct_to,
                                    }
                                    gate.jump(addr, to.lat, to.lon, to.track_deg, to.direct_to)
                                    continue
                        notice, lang = streamer.notice, language()
                        note = plugin_note(notice, lang) if notice else None
                        gate.note(addr, note, notice, lang=lang)
                        if state is not None:  # a plugin with the menu, or one that ignores it
                            left = streamer.points_ahead()["minutes_left"]
                            gate.menu(addr, streamer.jumps_open(), left)
                        continue
                    if why == "jump" and (arrival is None or arrival.how != "jump"):
                        # a jump's hold with no jump of Live's under way: called off (its ground),
                        # or Live gone meanwhile. Each ask gets STAY again, as WAIT and GO are (the
                        # plugin drops an answer that comes after its quarter of a second): never a
                        # move without the ground Live built.
                        gate.stay(addr, streamer.jump.get("code") or "off")
                        continue
                    if running and not (arrival is not None and arrival.certain(now)):
                        if kind == "HOLD":  # a livery changed in flight: nothing loads
                            gate.answer(addr, True, 0, lang=language())
                        continue
                    # the flight's date as X-Plane loads it: its season, over the one saved
                    day = gate.held_day if kind == "HOLD" else None
                    # where X-Plane loads the flight (Arrival.holds_for)
                    if arrival is None or not arrival.holds_for(lat, lon):
                        expect(lat, lon, f"{lat:.3f} {lon:.3f}", "plugin", day)
                    elif day is not None and start_season(arrival.how, arrival.lat, day):
                        # built in another season: planned again before X-Plane is answered (it
                        # went on after 1 s with every texture still summer's, 2026-10-13)
                        streamer.plan(
                            Fix(arrival.lat, arrival.lon), x_plane_there=False, starting=True
                        )
                    arrival.loading = True
                    if kind == "HOLD":
                        streamer.hold_at(lat, lon)
                        arrival.held_at = (lat, lon)
                        if gate.held_day is not None and gate.held_utc is not None:
                            if arrival.held_time is None:
                                utc = int(gate.held_utc) // 60
                                log(
                                    f"  X-Plane loads the flight at {utc // 60:02d}:{utc % 60:02d} "
                                    f"UTC, day {gate.held_day} of the year"
                                )
                            arrival.held_time = (gate.held_day - 1, gate.held_utc / 3600.0)
                        took = now - arrival.since
                        arrival.held = True
                        # one count for the plugin, the pause window and Live's window: the night
                        # textures with the day ones, those all of whose photos are in apart (the
                        # plugin said 0 textures to build, 0.0 MB/s, 25 s while the night ones
                        # were made, LSGG 2026-11-10; 0.0 MB/s once every photo was in, read as
                        # stuck, the user's Shadow, 2026-10-11)
                        shown = start_count(streamer, arrival, now, fresh=True)
                        night_left = shown["night"]
                        left, building = shown["left"] - night_left, shown["building"] - night_left
                        done = shown["progress"]
                        # no time limit: X-Plane waits while pieces arrive, however long a start
                        # takes, and goes on only once nothing has arrived for a minute, then
                        # NIGHT_WAIT_S at most for its night textures (start_count)
                        stalled = shown["stalled"]
                        # and the files of its squares made (orthostudio.live.names), where the
                        # start was chosen and where X-Plane says it loads it (shown["squares"],
                        # which the plugin counts down once every texture is built)
                        squares, ready = shown["squares"], shown["ready"]
                        # never finish a jump without its squares, even without internet
                        go = ready or (stalled and not (arrival.how == "jump" and squares))
                        if go and arrival.how == "jump":  # the ground there, before the move
                            if ground_refused(arrival.name, arrival.lat, arrival.lon):
                                gate.stay(addr, "ground")
                                streamer.arrived()
                                arrival = None
                                continue
                            if arrival.go_at is None:
                                arrival.go_at = math.inf
                                streamer.jump = {
                                    "state": "done",
                                    "to": arrival.name,
                                    "direct_to": streamer.jump.get("direct_to", ""),
                                }
                                log(
                                    f"  jump to {arrival.name}: everything there is built, it moves"
                                )
                        arrival.told_wait = 0.0 if go else time.time()  # after its plans
                        gate.answer(
                            addr,
                            go,
                            shown["left"],
                            arrival.name,
                            shown["progress"],
                            took,
                            mbs,
                            lang=language(),
                            building=shown["building"],
                            night=shown["night"],
                            squares=squares,
                        )
                        if go:
                            if stalled and not arrival.stalled:
                                arrival.stalled = True
                                log(
                                    f"  nothing downloaded for {streamer.stalled_s():.0f} s: "
                                    f"X-Plane goes on with {left} textures to build around "
                                    f"{arrival.name} ({why_nothing_comes(streamer.downloader)})"
                                )
                            elif ready and not arrival.released:
                                arrival.released = True
                                log(
                                    f"  X-Plane goes on after {took:.0f} s: everything it reads "
                                    f"around {arrival.name} is built"
                                )
                        elif now - last_wait >= 5:
                            last_wait = now
                            if left:
                                log(
                                    f"  X-Plane waits on its loading screen: {left} textures to "
                                    f"build around {arrival.name}, {left - building} of them "
                                    f"waiting for their photos ({done:.0%}, {took:.0f} s, "
                                    f"{mbs:.1f} MB/s)"
                                )
                            elif night_left:
                                log(
                                    f"  X-Plane waits on its loading screen: {night_left} night "
                                    f"textures to make around {arrival.name} ({took:.0f} s)"
                                )
                            else:
                                log(
                                    f"  X-Plane waits on its loading screen: the files of "
                                    f"{squares} squares around {arrival.name} are being made"
                                )
            if pauser is not None and pauser.paused_for is not None:
                # X-Plane paused at a new location chosen in flight: its start is the click read in
                # Freeflight.prf just above (gate.new_start), held as the plugin's HOLD is: until
                # everything X-Plane will read there is built, or nothing downloads any more
                lang = language()
                key = start_key(pauser.paused_for)
                took = now - pauser.paused_since
                if pause_window is None:
                    pause_window = PauseWindow(xplane["pid"] or xplane_pid())
                if arrival is not None and arrival.how == "click" and key and key in arrival.name:
                    arrival.loading = True
                    shown = start_count(streamer, arrival, now, fresh=True)
                    night_left = shown["night"]
                    left, building = shown["left"] - night_left, shown["building"] - night_left
                    done = shown["progress"]
                    stalled = shown["stalled"]
                    squares, ready = shown["squares"], shown["ready"]
                    go = ready or stalled
                    arrival.told_wait = 0.0 if go else time.time()  # after its plans
                    pause_window.show(
                        *lines(
                            place_in(arrival.name, lang),
                            shown["left"],
                            shown["building"],
                            mbs,
                            took,
                            lang,
                            shown["night"],
                            squares,
                        ),
                        shown["progress"],
                    )
                    if go:
                        pauser.resume()
                        pause_window.close()
                        pause_window = None  # the next pause asks for a new one
                        if stalled:
                            arrival.stalled = True
                            log(
                                f"  nothing downloaded for {streamer.stalled_s():.0f} s: X-Plane "
                                f"goes on with {left} textures to build around {arrival.name} "
                                f"({why_nothing_comes(streamer.downloader)})"
                            )
                        else:
                            arrival.released = True
                            log(
                                f"  X-Plane goes on after {took:.0f} s: everything it reads "
                                f"around {arrival.name} is built"
                            )
                    elif now - last_wait >= 5 and left:
                        last_wait = now
                        log(
                            f"  X-Plane waits, paused: {left} textures to build around "
                            f"{arrival.name}, {left - building} of them waiting for their photos "
                            f"({done:.0%}, {took:.0f} s, {mbs:.1f} MB/s)"
                        )
                    elif now - last_wait >= 5 and night_left:
                        last_wait = now
                        log(
                            f"  X-Plane waits, paused: {night_left} night textures to make around "
                            f"{arrival.name} ({took:.0f} s)"
                        )
                    elif now - last_wait >= 5:
                        last_wait = now
                        log(
                            f"  X-Plane waits, paused: the files of {squares} squares around "
                            f"{arrival.name} are being made"
                        )
                elif took > PAUSE_UNREAD_S:  # the click never read: never X-Plane kept for nothing
                    pauser.resume()
                    pause_window.close()
                    pause_window = None  # the next pause asks for a new one
                    log(f"  X-Plane goes on: its new start was not read in {PAUSE_UNREAD_S:.0f} s")
                else:  # the click not planned yet: its name as X-Plane wrote it, the files to come
                    where = place_in(prefs_start_name(pauser.paused_for), lang)
                    pause_window.show(*lines(where, 0, 0, mbs, took, lang), 0.0)
            elif pause_window is not None:
                # The Pauser cleared paused_for itself (X-Plane ended, watch error), not via the
                # go/unread paths above, which already closed it and set it to None.
                pause_window.close()
                pause_window = None
            if (
                arrival is not None
                and arrival.ready_at is None
                and streamer.urgent_left() == 0
                and start_count(streamer, arrival, now, fresh=True)["ready"]  # night, squares too
            ):
                arrival.ready_at = now
                streamer.start_held = False  # X-Plane loads its scenery now: no more batches
                log(f"  everything X-Plane will read around {arrival.name} is built")
            if now - last_packet > 5 and now - last_subscribe > 5:
                xp.subscribe()
                last_subscribe = now
            packet = xp.receive(timeout=0.2)
            now = time.time()
            if packet:
                if now - last_packet >= FRESH_S:  # back from a silence: its squares planned at once
                    last_plan = 0.0
                last_packet = now
                for idx, v in packet.items():
                    if 0 <= idx < len(fields):
                        values[fields[idx]] = v
                streamer.x_plane_loads(values.get("scenery_loading", 0.0) >= 0.5)
            if arrival is not None and arrival.go_at == math.inf:  # the GO's turn, read
                arrival.go_at = now
            if now - last_pool >= POOL_EVERY_S:
                last_pool = now
                streamer.x_plane_pool(pool_now() if streamer.flying else None)
            if now - last_plan >= PLAN_EVERY_S and (values.get("lat") or arrival is not None):
                last_plan = now
                streamer.set_screen(values.get("win_w"), values.get("fov"))
                if now - last_packet < FRESH_S and arrival is None:  # flying, not loading
                    camera.note(values, now, streamer.scale)
                fix = None
                if values.get("lat") and values.get("lon"):
                    fix = Fix(
                        values["lat"],
                        values["lon"],
                        values.get("alt_m", 0.0),
                        values.get("gs_ms", 0.0),
                        values.get("trk_deg", 0.0),
                        agl_m=values.get("agl_m", 0.0),
                    )
                    if all(k in values for k in ("px", "pz", "vx", "vz")):
                        fix.cam_lat, fix.cam_lon = camera_position(
                            fix.lat,
                            fix.lon,
                            (values["px"], values.get("py", 0.0), values["pz"]),
                            (values["vx"], values.get("vy", 0.0), values["vz"]),
                        )
                        # the camera's height: the aircraft's, and how far above it the camera is
                        fix.cam_agl_m = fix.agl_m + values.get("vy", 0.0) - values.get("py", 0.0)
                    # timed by X-Plane's last packet, which they come from: after a silence the
                    # height it lost meanwhile, over the time it took
                    motion_from_positions(*(before or (None, 0.0)), fix, last_packet)
                    before = (fix, last_packet)
                running = fix is not None and now - last_packet < FRESH_S
                if streamer.night is not None and running:  # a start's time is its own
                    when = xplane_time(values) if arrival is None else None
                    streamer.night.tick((fix.lat, fix.lon), when, streamer.built_copy)
                if arrival is not None and not running:
                    arrival.loading = True  # X-Plane stopped sending its position: it is loading
                if arrival is None:
                    if fix is not None:
                        streamer.plan(
                            fix
                        )  # a jump is a new start: X-Plane read it before it was built
                        streamer.follow_window(fix)
                elif (  # X-Plane is there; for a jump, only by a position sent after Live's GO:
                    # a position near the destination sent before GO is no arrival
                    running
                    and arrival.near(fix.lat, fix.lon)
                    and (
                        arrival.how != "jump"
                        or (arrival.go_at is not None and arrival.go_at < last_packet)
                    )
                ):
                    if arrival.loading and may_have_read_early(arrival, xplane_started_at()):
                        streamer.read_early = True  # (never loading: X-Plane was there all along)
                    streamer.plan(fix, x_plane_there=False)
                    streamer.arrived()
                    arrival = None
                elif running:  # X-Plane runs somewhere else
                    if arrival.elsewhere_since is None:
                        arrival.elsewhere_since = now
                    elif now - arrival.elsewhere_since > ELSEWHERE_S:
                        log(f"  X-Plane did not start at {arrival.name}")
                        streamer.arrived()
                        if arrival.how == "jump":
                            jump_gone()
                        arrival = None
                    if arrival is not None and arrival.certain(
                        now
                    ):  # it is about to leave for there
                        streamer.plan(
                            Fix(arrival.lat, arrival.lon), x_plane_there=False, starting=True
                        )
                    else:
                        streamer.plan(fix, x_plane_there=False)
                else:  # X-Plane is loading the flight, or not there yet
                    streamer.plan(Fix(arrival.lat, arrival.lon), x_plane_there=False, starting=True)
            if now - last_status >= 10:
                last_status = now
                where = (
                    f"{values['lat']:.3f} {values['lon']:.3f} "
                    f"{values.get('alt_m', 0) * 3.28084:6.0f} ft "
                    f"{values.get('gs_ms', 0) * 1.94384:4.0f} kt"
                    if values.get("lat")
                    else "waiting for X-Plane"
                )
                if arrival is not None:
                    where += (
                        f" (start {arrival.name}"
                        + (", X-Plane held" if arrival.holding(now) else "")
                        + ")"
                    )
                elif streamer.last_fix is not None:
                    where += camera_said(streamer.last_fix)
                log(f"  {where} | {streamer.status()} | {mbs:.1f} MB/s")
            if report is not None and now - last_report >= REPORT_EVERY_S:
                last_report = now
                report(progress_report(streamer, values, arrival, now, last_packet, mbs))
            if now - last_save >= 30:
                streamer.save()
                camera.save()
                last_save = now
            if now - last_writes >= WRITES_EVERY_S:
                log(f"  {writes.summary()}")
                last_writes = now
    except KeyboardInterrupt:
        pass
    finally:
        if pause_window is not None:
            pause_window.close()
        streamer.close()
        camera.save()
        log(f"  {writes.summary()}")
        for line in camera.summary():
            log(f"  {line}")
