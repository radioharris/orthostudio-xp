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
import os
import queue
import threading
import time
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Collection, Iterable, Iterator
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from orthostudio.airports import tiles_within

from . import dds, evict, machine, pools, profiler, writes
from .cache import IMAGE, NO_IMAGERY, ChunkCache, Key
from .evict import EVICT_SAFE_KM, TARGET, XPlaneWindow, pick, tiles_of, usage, xplane_tiles
from .flightplan import MOVING_MS, FlightPlan, last_plan
from .geo import bearing_deg, dsf_rel_path, haversine_m, parse_texture_name, tile_name
from .look import DEFAULT_LOOKS, Look
from .mapdata import route_points, shown
from .meshfetch import MeshFetcher
from .names import (
    KEEP,
    RING,
    Entry,
    Names,
    RegionTextures,
    SquareTextures,
    built_files,
    distance,
    named_by,
    own_mesh,
    square_list,
    squares_round,
)
from .nightwork import ROADS_KEPT_MB, NightWork
from .pack import copies_in, load_built, save_built
from .region import (
    NEUTRAL_LEVEL,
    Zooms,
    ensure_neutral,
    front_of_pack,
    neutral_file,
    night_block,
    night_on,
    pack_held,
    sources_of_pack,
    water_record,
)
from .rings import (
    AIRPORT_ZOOM,
    DEFAULT_MARGIN,
    LOAD_LEVEL,
    MIN_LEVEL,
    ring_km,
    screen_scale,
    top_level_for,
)
from .route import KM_PER_DEG, Route
from .texture import (
    MIN_PHOTO_ZL,
    parent_keys,
    photo_floor,
    piece_keys,
    pieces_of,
    worker_ignores_ctrl_c,
)
from .waterphoto import is_water_name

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
# The path ahead bends with the aircraft's turn (path_ahead): straight on, a turn swept the
# textures of a path never flown and left those of the one flown for later. Followed this far at
# most, then straight on: the turn's end is not known ahead, and each plan, two seconds on, takes
# the turn again as it is then. Slower than TURN_MIN_DEG_S, straight on.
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
# pieces awaited this long and none arriving: no internet, X-Plane is let go, after its night
# textures, NIGHT_WAIT_S at most (start_count)
STALL_S = 60.0
PAUSE_UNREAD_S = 10.0  # X-Plane paused for a new start in flight that Live cannot read: let go
# A piece of a texture X-Plane waits for (urgency <= 0), awaited this long: the texture is built
# without it, from the zoom below where it is in, as a piece that failed, and built again later
# with it.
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
# textures encoded at once while X-Plane flies, all workers while it waits: by default the share of
# a computer of 14 cores, each computer's own from its cores (orthostudio.live.machine)
FLIGHT_ENCODES = 4
# 8192 px textures encoded at once at most, each in a process of its own, which ends with it and
# gives its memory back: twelve workers kept 14 GB after such textures, and a user's Mac, short of
# memory, froze X-Plane (2026-09-28). By default a computer of 48 GB's, each one's own from its
# memory.
SHARP_WORKERS = 4
# The photos of the levels this sharp and sharper (4096 and 8192 px) are not kept in the imagery
# cache: the texture built holds them, and they took most of what the cache wrote (2026-09-28).
# Built again after being made coarser, a texture downloads them again, as the first time.
UNCACHED_FROM = 0
COPY_UP_AT = 1.1  # an 8192 px level not built yet this near where X-Plane reads it: late
# At a start, the airport's block is followed this far from the start at most: airports near each
# other make one block of ZL18 textures (London's), which would grow on and on
BLOCK_KM = 10.0
# Above CRUISE_ON_M from the ground (the aircraft's height, or a camera's lower down), no 8192 px
# level gets its photos (ZL17, ZL19 near airports), only the copy of its 4096 px one, as X-Plane is
# about to read it; again below CRUISE_OFF_M. The screen cannot show that level from there: from
# 18,000 ft a pixel of a 4K screen covers 1.2 to 2 m of the ground right below (45 to 65 degrees
# of view), ZL17 0.84 m in France, ZL16 1.7; the graphics card samples the smaller levels. At
# FL300 those levels were about half of what Live downloaded and encoded in flight, and with them
# X-Plane's background workers were all busy 61 % of a flight on a hot Mac (the user's rule,
# 2026-10-01). The copy, not the neutral colour: a 4K screen at 45 degrees still blends a little
# of that level in just above 18,000 ft.
CRUISE_ON_M = 18_500 * 0.3048
CRUISE_OFF_M = 17_500 * 0.3048
# Descending, the photos come again CRUISE_AHEAD_S before the aircraft is CRUISE_SEEN_M from the
# ground, where an 8192 px level begins to show on the most demanding screen reckoned (4K, 45
# degrees of view): Live then has the time to catch up. After the switch at 17,500 ft on a descent
# at 2,500 ft a minute, 17 levels were late, the last near 15,000 ft, none under 10,000 (Oslo,
# 2026-10-01); at 4,000 ft a minute, 17,500 to 10,000 ft takes under two minutes. The user's
# wish: higher, to anticipate. Five minutes since 2026-11-28: with three, a descent at 3,800 ft
# a minute over the Alps took the photos again 24,200 ft from the ground, in a turn just before
# X-Plane loaded scenery, and for two minutes X-Plane read the copy under the aircraft while some
# twenty 8192 px levels, 1,024 pieces each, waited for theirs (17/19). At 2,500 ft a minute about
# 25,500 ft, at 4,000 about 33,000; not again until it is 1.5 times that far ahead, or level.
CRUISE_SEEN_M = 13_000 * 0.3048
CRUISE_AHEAD_S = 300.0
STUTTER_MS = 100  # a frame of X-Plane this long, as its plugin measures it, is logged as a stutter
BETWEEN_S = 5.0  # how often the stream looks at what may change between two flights (own tiles)
# textures made coarser per round, a round every EVICT_EVERY_S: small rounds, never while X-Plane
# loads scenery (only_urgent), since a round of 500 files rewritten met a hitch of 387 ms
# (2026-09-28)
EVICT_BATCH = 50
ROADS_SHARE = 0.05
"""Live's disk space the roads kept for the night take at most, when it is on, and never more than
orthostudio.live.nightwork.ROADS_KEPT_MB (the night's loop keeps them to it): a fixed share of a
200 GB space set 10 GB aside for 1 GB of roads (the review of 2026-11-11). The night textures are
counted each by itself (evict.usage)."""
# textures built in another season (stale): their files made neutral again a few at a time, at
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
# X-Plane reads (Streamer.only_urgent), the rest waits. Over Norway, Live's work during X-Plane's
# loads delayed the third tile of a column by 1 to 7.5 minutes in each of five flights; paused, none
# came more than 24 s after the first, near X-Plane alone's 19 s (2026-09-30). Until then Live held
# back only its encoding, for 30 s, after the mountain test pair's hitches as X-Plane loaded DSFs
# (Live 146 and 387 ms while it encoded and evicted, AutoOrtho none over 40 ms, 2026-09-28). At most
# YIELD_MAX_S of each load, so that one X-Plane would not end for another reason holds Live no
# longer; counted again from each move of X-Plane's window while its flag stays up: one flag of 519
# s over three columns, Live back at work after 120 s, the second column's last tile came after 237
# s (2026-09-30). The flight paused had followed three hours of rest, the others minutes: the Mac's
# heat before a flight foretells X-Plane's overload as well, so the pause's own share is not known
# yet (2026-10-01).
YIELD_AFTER_S = 5.0
# ... and lets through what X-Plane will read within this many km of its distance, about a minute at
# cruise (490 kt, 15 km a minute): what it read already alone, the others' pieces came too late,
# and with AutoOrtho's Alps HD in front X-Plane read sharp levels neutral (2026-11-27)
PAUSE_AHEAD_KM = 15.0
YIELD_MAX_S = 120.0
# A test flight's (fly.py --freeze-in-flight, 2026-10-01): Live builds nothing once the aircraft
# flies, paused from the start's end to the path's, only the squares' files X-Plane needs made; to
# see whether X-Plane still waits minutes for a column's third tile without Live's work. Set for
# Live's process by the test flights alone (OSXP_LIVE_FROZEN_IN_FLIGHT).
FROZEN_IN_FLIGHT = os.environ.get("OSXP_LIVE_FROZEN_IN_FLIGHT") == "1"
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


class StartSquares(NamedTuple):
    """The squares of X-Plane's window round a start (:meth:`Streamer.squares_left`): ``left``,
    those X-Plane waits for, their files not made yet or Live's mesh not in the pack; ``mesh``,
    those whose Live mesh it waits for, ``mesh_in`` of them in the pack."""

    left: int = 0
    mesh_in: int = 0
    mesh: int = 0


NO_SQUARES = StartSquares()  # a start waiting for no square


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


# faster between two positions: a jump, not a flight (Mach 3)
MAX_MOVING_MS = 1000.0


def motion_from_positions(before: Fix | None, before_at: float, fix: Fix, at: float) -> None:
    """``fix``'s vertical speed from its last two heights, and its ground speed and track from its
    last two positions while it moves between them: X-Plane's own stay where they were when the
    position is set from outside (a drone, a replay, the test pilot). X-Plane said 0 kt at 600 kt,
    and the ZL17 photos came under the aircraft only (the user: "le vert devant l'avion arrive
    tard", 2026-09-29); it said the start's track of 333 degrees and -3,826 ft a minute all along
    an Alps flight, and the 8192 px photos were planned along a path the aircraft never flew, 20 to
    40 km beside its own, and back from cruise height at once (2026-11-28). X-Plane's own speed and
    track stay for an aircraft standing still between the two (parked, paused), and nothing comes
    from a jump."""
    if before is None or at - before_at < 0.5:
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
    d = max(fix.gs_ms, 0.0) * minutes * 60.0 / 1000.0
    t = math.radians(fix.trk_deg)
    lat = fix.lat + d * math.cos(t) / KM_PER_DEG
    lon = fix.lon + d * math.sin(t) / (KM_PER_DEG * max(0.01, math.cos(math.radians(fix.lat))))
    return lat, lon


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
    patched: set[Key] = field(default_factory=set)  # pieces that did not come: the zoom below's
    gen: int = 0  # the season it was encoded in (Streamer.look_gen)
    top: int = 0  # its file's sharpest level, and the level it held when sent (writes.py)
    built: int | None = None
    read_now: bool = False  # encoded as one X-Plane reads now (Streamer.choose_encodes)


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
        dlat = km / KM_PER_DEG + 1
        dlon = km / (KM_PER_DEG * max(0.05, math.cos(math.radians(min(89.0, abs(lat) + dlat))))) + 1
        for tl in range(math.floor(lat - dlat), math.floor(lat + dlat) + 1):
            for tn in range(math.floor(lon - dlon), math.floor(lon + dlon) + 1):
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
        mesh_fetcher: Callable[..., MeshFetcher] | None = None,
        overlay_of: Callable[[tuple[int, int]], tuple[Path, Path] | None] | None = None,
        tint_8192: bool = False,
        looks: dict[str, Look] | None = None,
        season: str = "summer",
        decal: str | None = None,
        flight_encodes: int = FLIGHT_ENCODES,
        sharp_builds: int = SHARP_WORKERS,
        memory_pressure: Callable[[], int] = machine.memory_pressure,
        region_lists: Path | None = None,
        night: NightWork | None = None,
    ):
        """``downloader_factory(on_piece)`` makes the downloader
        (``orthostudio.live.downloader.Downloader``) the
        builder feeds: ``submit(key, priority)``, ``close()``, and its counters. ``region_lists``:
        where each region's textures are kept from one start to the next (``names.one_region``).
        ``looks``: each season's colours (``orthostudio.live.look``); ``season``: the one the
        textures are built in, until :meth:`choose_season` changes it. ``mesh_fetcher``: what makes
        the downloads of Live's own mesh (``meshfetch.MeshFetcher``), given the streamer's word
        on a square's ground and its arrivals; None: none downloaded. ``overlay_of``: where a
        square of it has its overlay put, (its source, its place), by a start's rule
        (``session._overlay_of``); None: none."""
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
        self.cruising = False  # high enough that no 8192 px level gets its photos (_cruise_height)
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
        # built without pieces that did not come: when to build them again, and how many times
        self.patchy: dict[str, tuple[float, int]] = {
            n: (0.0, 0) for n in self.meta.get("patchy", []) if n in self.built
        }
        self.seen: dict[str, float] = dict(
            self.meta.get("seen", {})
        )  # when a built texture was last in reach
        # The season's colours (orthostudio.live.look). Textures built in another season are
        # stale: forgotten as built, so that the planner builds them again (their 4096 and 8192
        # px photos downloaded again, UNCACHED_FROM), their files the old season's until then or
        # until made neutral again (drop_stale).
        self.looks: dict[str, Look] = {**DEFAULT_LOOKS, **(looks or {})}
        self.season = season
        self.look = self.looks.get(season, Look())
        self.look_gen = 0  # one more at each change of season: a texture encoded before is stale
        self.stale: dict[str, int] = {
            n: lv for n, lv in self.meta.get("stale", {}).items() if isinstance(lv, int)
        }
        if lost:  # what it named, on the disk still: uncounted, never freed otherwise
            n = self._make_stale(dict.fromkeys(built_files(pack_dir), 0))  # level read nowhere
            log(
                f"{lost[0]}: {n} textures built before counted stale, built again as X-Plane "
                "needs them, the others made neutral again"
            )
        recorded = self.meta.get("look")
        was = Look(*recorded) if isinstance(recorded, list) and len(recorded) == 5 else Look()
        if was != self.look and self.built:  # a pack of before the seasons: its photos as delivered
            log(
                f"season {season}: the {len(self.built)} textures built in another season built "
                "again as X-Plane comes (their 4096 and 8192 px photos downloaded again)"
            )
            self._make_stale()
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
        self.disk_budget = disk_budget
        self.cache_budget = cache_budget
        self._cache_size = 0  # the imagery cache's disk, as the last eviction round measured it
        self.evicted = 0
        self.cache_freed = 0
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
                held=pack_held(pack_dir),  # a flight uses the claims its pack was set up with
            )
            if per_square
            else None
        )
        self.region = region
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
        self.on_route = False
        self._plan_asked = -math.inf
        # X-Plane's image, the last it said, from one run to the next: every ring scales with it
        self.screen: dict | None = None
        self.scale = 1.0
        screen = self.meta.get("screen")
        if isinstance(screen, dict):
            self.set_screen(screen.get("width"), screen.get("fov"), quiet=True)
        # squares whose ground X-Plane takes from the user's own tiles (orthostudio.live.covered):
        # a texture only there is never read, and never built, nor Live's mesh downloaded there
        self.covered = set(covered)
        self.theirs = self._theirs(self.covered)
        # Live's own mesh downloaded square by square as X-Plane comes (orthostudio.live.meshfetch)
        self.fetcher = (
            mesh_fetcher(wants=self.wants_mesh, arrived=self.mesh_arrived, held=region.held)
            if mesh_fetcher is not None and region is not None
            else None
        )
        # where Live's mesh of the square below did not come: why, for the window and X-Plane
        self.notice: dict | None = None
        self._said_own_ground: float | None = None  # the start whose own ground was said
        self.lock = threading.Lock()
        # squares whose textures came into the index (mesh_arrived), and of them those the last
        # plan saw: a start counts its textures from a plan that has them all (plan_behind)
        self.grown = 0
        self.planned_grown = 0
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
                decal=decal,
                # as the pack's .ter files say, not as the settings: turned off while X-Plane ran,
                # then on again, squares flown meanwhile stayed without night for good (the review
                # of 2026-11-11)
                night=night_on(pack_dir),
                # the same for the water: what the pack's record says its terrain files name
                water=water_record(pack_dir),
                watered=self._watered,
                # Live's own mesh in flight: a square's DSF after its files, its overlay with
                # them, its rivers' terrain files once its river masks are there
                ground=region.dsf_of if region is not None else (lambda square: None),
                overlay=overlay_of or (lambda square: None),
                rivers_coming=self.fetcher.rivers_coming
                if self.fetcher is not None
                else (lambda square: False),
            )
            self.names.x_plane_may_load = self.x_plane_may_load
        self.night = night  # the night textures of Live's textures (live.nightwork)
        if night is not None:
            night.team = self.workers  # the start's team: as many as the encoders, idle by then
            night.top_of = self.top_of  # its levels counted from its file's top, as X-Plane does
            if self.names is not None:  # a night whose day file went: its name with its .ter
                night.day_gone = self.names.day_gone
            lit = self.meta.get("lit")
            night.lit = dict(lit) if isinstance(lit, dict) else {}  # made before (evict.usage)
        self._points: dict[str, tuple[float, float]] = {}  # "aircraft", "start", "hold"

    # --- the season ---------------------------------------------------------------------------

    def _make_stale(self, only: dict[str, int] | None = None) -> int:
        """Every texture built (or those of ``only``) forgotten as built, its file kept until
        built again or made neutral (:meth:`drop_stale`): built in another season, from photos
        below the floor, or named by a record lost. Under ``self.lock`` once the streamer runs.
        Returns how many."""
        names = dict(self.built) if only is None else only
        self.stale.update(names)
        for name in names:
            self.built.pop(name, None)
            self.seen.pop(name, None)
            self.patchy.pop(name, None)
            self.copied_up.discard(name)
            self.to_copy.discard(name)
        self.built_version += 1
        return len(names)

    def choose_season(self, season: str, why: str) -> bool:
        """Build in ``season`` from now on: what was built in another look is built again as
        X-Plane comes, its far levels from the imagery kept, its 4096 and 8192 px ones downloaded
        again (``UNCACHED_FROM``: their photos are not kept). A start's season, never one in
        flight (the user, 2026-10-13): called as a start is expected. Whether the look changed."""
        look = self.looks.get(season, Look())
        with self.lock:
            self.season = season
            if look == self.look:
                return False
            self.look = look
            self.look_gen += 1
            n = self._make_stale()
        self.log(
            f"season {season} ({why}): {n} textures built in another season, built again as "
            "X-Plane comes (their 4096 and 8192 px photos downloaded again)"
        )
        return True

    def drop_stale(self, budget_s: float = STALE_WORK_S) -> int:
        """Files of textures built in another season made neutral again, as the disk budget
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
            if self._fitting(name):
                continue
            try:
                self._neutral(name)
            except OSError as e:
                self.log(f"  could not make {name} neutral again: {e}")
                continue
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
        self.seen.pop(name, None)
        self.patchy.pop(name, None)
        self.built_version += 1
        self.log(f"  {name} was built but its file is gone: built again")

    def _want_squares(self, fix: Fix, starting: bool) -> None:
        """The squares whose files the pack holds: X-Plane's window and a ring round the aircraft
        and a start X-Plane is loading, all kept until the flight is there (:meth:`arrived`); the
        rest a ring farther taken away (orthostudio.live.names)."""
        if self.names is None:
            return
        if starting:
            self._points["start"] = (fix.lat, fix.lon)
        else:
            self._points["aircraft"] = (fix.lat, fix.lon)
        self._want((fix.lat, fix.lon))

    def _want(self, center: tuple[float, float]) -> None:
        points = list(self._points.values())
        self.names.want(squares_round(points, RING), squares_round(points, KEEP), center)
        if self.fetcher is not None:
            # the squares within PLACEHOLDER_KM, those whose textures the planner builds: those
            # X-Plane may hold first (x_plane_holds, as Late counts), nearest first (nearest first
            # alone, squares out of the window came before 2 of it, which missed the start's
            # minute, Geneva, 2026-11-26), then the route. Two rings round the window took 72
            # squares at LFPG where 50 lie within the textures' reach, and left some of it out at
            # 60 N (2026-11-26)
            window = self.x_plane_holds()
            near = sorted(
                window | {(t.lat, t.lon) for p in points for t in tiles_within(*p, PLACEHOLDER_KM)},
                key=lambda sq: (sq not in window, distance(sq, center)),
            )
            route = []
            if self.flight_plan is not None and self.on_route:
                route = sorted(
                    squares_round(self.flight_plan.points, 0), key=lambda sq: distance(sq, center)
                )
            self.fetcher.want(near + route)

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
        if self.night is not None:  # its team, if any, ends with its jobs
            self.night.arrived()

    def squares_left(
        self, *points: tuple[float, float], since: float | None = None, now: float | None = None
    ) -> StartSquares:
        """The squares of X-Plane's window round the ``points`` a start waits for, which the
        plugin waits for before it lets X-Plane go: the window X-Plane takes at a start, from the
        aircraft's position (``lag`` 0: 12 squares). Those whose files are not made yet
        (``Names.waiting``: none where making them failed, the log says it, nor in a pack of
        before, which has every file), and, read from the pack itself, those whose mesh Live's own
        has (``MeshFetcher.offers``) and whose DSF is not in the pack yet, while it comes, as the
        photos are waited for: none of it for :data:`STALL_S` since the start begun at ``since``
        (``time.time``) or its last bytes (``MeshFetcher.came_at``), X-Plane goes on with its own
        ground there for that start, said once. A fixed minute let X-Plane go with its own ground
        on half the squares on a line of 1 MB/s, 150 MB of mesh still coming (2026-11-26). Its
        loading window says the mesh come while some is awaited, then the textures, then the
        squares whose files are being made."""
        names = self.names
        if names is None or names.crashed is not None:
            return NO_SQUARES
        window = squares_round(points, 0, lag=0)
        left = names.waiting(window)
        fetcher = self.fetcher
        offered: set[tuple[int, int]] = set()
        missing: set[tuple[int, int]] = set()
        if fetcher is not None:
            offered = {sq for sq in window if fetcher.offers(sq)}
            missing = set(filter(self._ground_missing, offered))
            given_up = since is not None and self._said_own_ground == since
            if missing and not given_up and since is not None:
                last = max([since, *map(fetcher.came_at, offered)])
                if (now or time.time()) - last >= STALL_S:
                    self._said_own_ground, given_up = since, True
                    why = next(filter(None, map(fetcher.why, sorted(missing))), None)
                    self.log(
                        f"  X-Plane goes on with its own ground on {len(missing)} squares: none "
                        f"of their mesh came for {STALL_S:.0f} s" + (f" ({why})" if why else "")
                    )
            if given_up:
                offered, missing = set(), set()
            left |= missing
        return StartSquares(len(left), len(offered) - len(missing), len(offered))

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
        theirs = self._theirs(set(covered))
        with self.lock:
            self.covered = set(covered)
            self.theirs = theirs

    # --- Live's own mesh downloaded in flight -----------------------------------------------

    def wants_mesh(self, square: tuple[int, int]) -> bool:
        """Whether the pack takes ``square``'s ground from Live's own mesh: not where the pilot's
        own tile gives it, nor where the pack was set up with another region or tool's mesh, a
        square put in front of Live included (``RegionTextures.owner``: Live's own regions first,
        on the squares they held as the pack was set up); nothing is downloaded where another
        ground wins (``meshfetch``)."""
        if square in self.covered or self.region is None or self.fetcher is None:
            return False
        i = self.region.owner(square)
        return i is None or self.region.sources[i] in self.fetcher.regions.values()

    def mesh_arrived(self, folder: Path, square: tuple[int, int], came: list[str]) -> None:
        """Files of ``square`` of Live's own mesh came into ``folder`` (``meshfetch``): its region's
        list grown where its mesh came (``SquareTextures.grow``), and the square made again, which
        adds what the pack lacks, its DSF last (``Names.arrived``)."""
        if self.fetcher is None or folder not in self.fetcher.regions.values():
            return  # a region the start did not take: listed since
        if "mesh" in came and isinstance(self.index.by_tile, SquareTextures):
            self.index.by_tile.grow(folder, square)
            with self.lock:
                self.grown += 1
        if self.names is not None:
            self.names.arrived(square)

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
        return self.built.get(name, NEUTRAL_LEVEL)

    def encode_cap(self) -> int:
        """Textures encoded at once: all the workers while X-Plane waits on a start or is away,
        this computer's share while it flies (``flight_encodes``), its cores left to it; one while
        the computer is short of memory (:meth:`memory_state`)."""
        if not self.flying:
            return self.workers
        if self.memory_state() >= machine.SHORT:
            return 1
        return min(self.workers, self.flight_encodes)

    def choose_encodes(
        self, ready: list, busy_now: int, busy_ahead: int, skip: Collection[str] = ()
    ) -> list:
        """The most urgent of the textures ``ready`` (all their photos in) to encode now,
        ``busy_now`` of those X-Plane reads now (urgency <= 0) being encoded and ``busy_ahead`` of
        the rest. Those read now take every encoder there is, in the pool at X-Plane's own
        priority (``texture.worker_ignores_ctrl_c``), whatever the rest holds: four at once in
        flight let 56 of them wait over AutoOrtho's Alps (2026-11-27), and counted with the rest
        they had eight encoders of twelve while four farther ones, slow at the lower priority
        with X-Plane busy, kept theirs (17/19 over the Alps, 2026-11-28). The rest, as many as
        the encoders may take beside them (:meth:`encode_cap`), none while one read now waits for
        an encoder. One budget for both while X-Plane waits on a start (every encoder) or the
        computer is short of memory (one at a time). Never one in ``skip`` (getting its copy
        up), being set to a new zoom's size or held (:meth:`may_encode`). Sorted once: thousands
        may wait."""
        cap = self.encode_cap()  # the memory's state read with it (self.pressure)
        shared = not self.flying or self.pressure >= machine.SHORT
        if shared:
            now_room = ahead_room = cap - busy_now - busy_ahead
        else:
            now_room, ahead_room = self.workers - busy_now, cap - busy_ahead
        if max(now_room, ahead_room) <= 0 or not ready:
            return []
        chosen = []
        for j in heapq.nsmallest(
            max(now_room, 0) + max(ahead_room, 0) + 1,
            (
                j
                for j in ready
                if j.name not in skip
                and not self._fitting(j.name)
                and self.may_encode(j.urgency, j.level)
            ),
            key=lambda j: j.urgency,
        ):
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
        log says how long X-Plane loaded and whether Live held back all of it: the load's length
        alone read as Live's pause, 597 s where Live had held back 35 (Norway, 2026-09-30)."""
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
        in a process of its own and takes this number): every one in a test flight's freeze;
        while Live works only on what X-Plane reads (:meth:`only_urgent`), those X-Plane will not
        read within PAUSE_AHEAD_KM; else none."""
        if self.frozen():
            return -math.inf
        return PAUSE_AHEAD_KM if self.only_urgent() else math.inf

    def only_urgent(self) -> bool:
        """Whether Live works only on what X-Plane reads already: X-Plane loading scenery in flight
        (:meth:`loading`), or its background workers all busy (:meth:`x_plane_busy`); the rest
        waits, as YIELD_AFTER_S's comment says. A load paused even that until 2026-11-27: with
        AutoOrtho's mesh the aircraft flew over sharp levels X-Plane read neutral (Alps)."""
        return self.loading() or self.x_plane_busy()

    def loading(self) -> bool:
        """X-Plane's scenery load in flight, as Live follows it (:meth:`x_plane_loads`): its flag
        up and YIELD_AFTER_S after, at most YIELD_MAX_S from each move of its window."""
        return time.monotonic() < self.load_until

    def frozen(self) -> bool:
        """A test flight's freeze (FROZEN_IN_FLIGHT): nothing built once the aircraft flies."""
        return FROZEN_IN_FLIGHT and self.flying

    def x_plane_may_load(self) -> bool:
        """Whether X-Plane may be loading scenery, so that no square's files go (orthostudio.live.
        names): a test flight's freeze, its load as Live follows it (:meth:`loading`, at most
        YIELD_MAX_S from each move of its window), or not flying, at a start or silent for
        FRESH_S. Frozen in a jump's load, 28 to 116 s, X-Plane sends nothing, and Live,
        its aircraft still the old one, took away the squares X-Plane was loading (Alps,
        2026-11-27)."""
        return self.frozen() or self.loading() or not self.flying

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
                    key = (y + dy, x + dx, provider)
                    if key in near and key not in block:
                        block.add(key)
                        todo.append(key)
        return {near[key] for key in block}

    def _cruise_height(self, fix: Fix, starting: bool) -> None:
        """Whether the eye is so high above the ground that the screen cannot show an 8192 px level
        (:attr:`cruising`, CRUISE_ON_M): the aircraft's height, X-Plane taking the levels for the
        aircraft, never for a camera lower down; until it is
        below CRUISE_OFF_M, or descending CRUISE_AHEAD_S from CRUISE_SEEN_M. Never at a start:
        X-Plane gives no height while it loads one."""
        eye = fix.agl_m
        # seconds before the eye is where those levels begin to show, at the rate it descends
        ahead = (eye - CRUISE_SEEN_M) / -fix.vs_ms if fix.vs_ms < -1.0 else math.inf
        if starting:
            self.cruising = False
        elif not self.cruising and eye > CRUISE_ON_M and ahead > 1.5 * CRUISE_AHEAD_S:
            self.cruising = True
            self.log(
                "  above 18,500 ft from the ground: the 8192 px levels (ZL17, ZL19 near airports) "
                "get the copy of the 4096 px one, not their photos: the screen cannot show them"
            )
        elif self.cruising and eye < CRUISE_OFF_M:
            self.cruising = False
            self.log("  below 17,500 ft from the ground: the 8192 px levels get their photos again")
        elif self.cruising and ahead < CRUISE_AHEAD_S:
            self.cruising = False
            self.log(
                f"  descending at {-fix.vs_ms / 0.3048 * 60:.0f} ft a minute, "
                f"{eye / 0.3048:.0f} ft from the ground: the 8192 px levels get their photos "
                f"again, {CRUISE_AHEAD_S / 60:.0f} min before 13,000 ft"
            )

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
        """
        grown = self.grown  # what this plan sees of the index (plan_behind)
        came_from = self.last_fix
        jumped = x_plane_there and (
            self.last_fix is None
            or haversine_m(fix.lat, fix.lon, self.last_fix.lat, self.last_fix.lon) > JUMP_KM * 1000
        )
        points = path_ahead(fix, LOOKAHEAD_MIN, self.turn_rate(fix, time.monotonic()))
        path = Route(["now"] + ["ahead"] * (len(points) - 1), points)
        route = None  # the flight plan ahead, when the aircraft follows it, beside the track
        plan = self.flight_plan
        if plan is not None and not starting:
            km = max(fix.gs_ms, 0.0) * LOOKAHEAD_MIN * 60.0 / 1000.0  # as far as the track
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
        # descending, the path ahead lies lower: the 8192 px levels (_sharpest) are measured from
        # the height the aircraft reaches within the path's minutes, as the distance along the
        # ground is from the path. At 3,800 ft a minute it is 2.3 km lower in two; measured from
        # the height now, those levels came due all at once under the aircraft as it got down,
        # while X-Plane loaded scenery (17/19, a fast descent over the Alps, 2026-11-28: 25 to 30
        # of them queued, 92 textures late). Their urgency stays from the height now
        h_path = max(0.0, h + min(0.0, fix.vs_ms) * LOOKAHEAD_MIN * 60.0 / 1000.0)
        self._cruise_height(fix, starting)
        jobs: dict[str, tuple[float, int]] = {}
        late: list[str] = []  # 8192 px levels to copy the 4096 px one into now (copied_up)
        block = self._airport_block(fix.lat, fix.lon) if starting else set()
        night = self.night
        for name, lat, lon, zoom, *_ in self.index.around(fix.lat, fix.lon, PLACEHOLDER_KM):
            if name in self.theirs:  # X-Plane shows the user's own tile there
                continue
            d_now = haversine_m(fix.lat, fix.lon, lat, lon) / 1000.0
            if d_now > PLACEHOLDER_KM:
                continue
            d = path.distance_km(lat, lon)
            if route is not None:
                d = min(d, route.distance_km(lat, lon))
            s, s_now = math.hypot(d, h_path), math.hypot(d_now, h)  # the same in three dimensions
            top = self.top_of(name)
            finest = top  # every level the zoom chosen gives, whatever X-Plane's texture quality
            # the aircraft and its path: the camera may be anywhere within the reach of them, near
            # the ground, a moment after the cockpit, so the rings are widened by it, along the
            # ground
            level, read_km = self._level(max(0.0, d - reach) / self.scale, zoom, top, finest)
            ring = LOAD_KM if level == LOAD_LEVEL else read_km * self.scale + reach
            urgency = d_now - ring
            if name in block and level > max(finest, 0):  # the airport's, all at 4096 px
                level, urgency = max(finest, 0), min(urgency, 0.0)
            if level == 0 and self.zooms.top(zoom) == MIN_LEVEL:  # built in an 8192 px file
                sharp = self._sharpest(zoom, s, s_now, starting)
                if sharp is not None:
                    if not self.cruising:  # at cruise height, the copy alone (CRUISE_ON_M)
                        level, urgency = MIN_LEVEL, sharp
                    if (  # photos late or not wanted, X-Plane about to read that level: the copy
                        not starting
                        and self.level_of(name) == 0
                        and name not in self.copied_up
                        and s_now <= ring_km(0, zoom) * self.scale * COPY_UP_AT
                    ):
                        late.append(name)
            if urgency > 0:
                # the levels X-Plane reads now come first: X-Plane reads a file's levels in turn as
                # it nears, and those above what is built are neutral. While the sharpest level is
                # not due, one X-Plane reads at the aircraft's distance now and not built yet is
                # built now, up to it. Urgent only once the sharpest was due, a ZL18 texture built
                # at 256 px showed neutral from 20 km (its 512 px) to 4 km (its 4096 px) while
                # Late said 0 (Alps, 2026-11-28)
                now, now_km = self._level(max(0.0, d_now - reach) / self.scale, zoom, top, finest)
                if self.level_of(name) > now:
                    ring_now = LOAD_KM if now == LOAD_LEVEL else now_km * self.scale + reach
                    level, urgency = now, d_now - ring_now
            if night is not None:  # its night texture at that level, at night (NightWork.want)
                night.want(name, level)
            if name in self.built and level <= self.built[name]:
                self.seen[name] = now  # X-Plane will read it as sharp as it is: still needed so
            if self.level_of(name) <= level:
                patch = self.patchy.get(name)
                if patch is None or patch[0] > now:
                    continue
                # built without pieces that did not come: again, as sharp, never waited for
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
            self.planned_grown = grown
        if jumped and came_from is not None:
            self._say_ground_at_jump(fix)
        self._want_squares(fix, starting)
        return jobs

    def _ground_missing(self, square: tuple[int, int]) -> bool:
        """Whether the pack lacks the DSF a mesh gives ``square``: Live's own, offered, still to
        come or its files not made yet (``MeshFetcher.offers``), another region's, its files not
        made yet (``RegionTextures.dsf_of``). X-Plane loading it now shows its own ground there."""
        if os.path.lexists(self.pack_dir / dsf_rel_path(*square)):
            return False
        if self.fetcher is not None and self.fetcher.offers(square):
            return True
        return self.region is not None and self.region.dsf_of(square) is not None

    def _say_ground_at_jump(self, fix: Fix) -> None:
        """A jump in flight X-Plane did not wait for (its map, a plugin placing the aircraft): the
        squares of its window whose DSF was not in the pack yet (:meth:`_ground_missing`), in the
        log, so that what X-Plane shows there is said: its own ground where it loaded them first,
        until it loads them again. No error in X-Plane: a square's DSF, whatever mesh gives it,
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

    def shows(self, name: str, held: Collection[tuple[int, int]]) -> bool:
        """Whether a DSF of the squares ``held`` names texture ``name``: a square of Live's own
        mesh by its list (``names.named_by``, kept until that list changes), never every texture
        on it, one on its edge being named by the square beside it alone, which came after the
        start and put 2 to 4 of them in « Late » a second (LFPG, 2026-11-26); a square of another
        region every texture on it, its region's files not saying which DSF names which."""
        texture = parse_texture_name(name)
        if texture is None or self.region is None:
            return False
        for square in tiles_of(texture) & set(held):
            i = self.region.owner(square)
            if i is None or not own_mesh(self.region.sources[i]):
                return True
            source = self.region.sources[i]
            try:
                stamp = square_list(source, square).stat().st_mtime_ns
            except OSError:
                continue  # not come: X-Plane shows its own ground there
            kept = self._named.get(square)
            if kept is None or kept[0] != stamp:
                kept = self._named[square] = (stamp, named_by(source, square))
            if name in kept[1]:
                return True
        return False

    def x_plane_holds(self) -> set[tuple[int, int]]:
        """The squares X-Plane may hold now: its window round the aircraft, wherever its lag may
        have left it, and round a start it loads, which it takes from the aircraft's position there
        (``lag`` 0: the squares the start waits for, :meth:`squares_left`). With the lag round a
        start too, a Prepare at Geneva counted a row more, its mesh come after it was ready, and
        said « Late » (2026-11-26)."""
        points = dict(self._points)
        aircraft = [points.pop("aircraft")] if "aircraft" in points else []
        return squares_round(aircraft, 0) | squares_round(points.values(), 0, lag=0)

    def plan_behind(self) -> bool:
        """Whether a square's textures came into the index since the last plan: a start's count
        from that plan lacks them. X-Plane went on at LFPG the second the last square of its
        window came, its 322 textures built after (2026-11-26)."""
        with self.lock:
            return self.planned_grown != self.grown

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
        now, by the rings alone (the aircraft's distance on the ground, no margin, no reach), and
        of those the ones Late does not count, by why: the plan gives them another urgency or
        another level, or none. Over AutoOrtho's Alps X-Plane showed neutral textures while Late
        said 0 (2026-11-28)."""
        fix = self.last_fix
        if fix is None:
            return "  audit: no position yet"
        with self.lock:
            queue, in_flight = dict(self.queue), dict(self.in_flight)
            built = dict(self.built)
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
        the log every WHERE_S. Over AutoOrtho's Alps 300 of them stayed 3 minutes with the
        encoders idle and nothing to download, which a bench of the same pause did not repeat
        (2026-11-28)."""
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
        """Whether the region set up has textures near there (AutoOrtho's z_ao_eur: Europe)."""
        return any(
            haversine_m(lat, lon, tlat, tlon) < 100_000
            for _, tlat, tlon, *_ in self.index.around(lat, lon, 100.0)
        )

    def notice_at(self, lat: float | None, lon: float | None) -> dict | None:
        """Where Live's own mesh of the square below could not come, its DSF missing from the pack
        and X-Plane showing its own scenery there: {"id", "why"}, the reason its download failed
        (``MeshFetcher.why``) or its files could not be made (``Names.why``). None elsewhere: over
        Live's mesh (its overlay missing, say), over the open sea; a new one as the reason
        changes."""
        why = None
        if lat is not None and lon is not None and self.fetcher is not None:
            square = (math.floor(lat), math.floor(lon))
            if not os.path.lexists(self.pack_dir / dsf_rel_path(*square)):
                why = self.fetcher.why(square)
                if why is None and self.names is not None and self.fetcher.offers(square):
                    why = self.names.why(square)
        if why is None:
            self.notice = None
        elif self.notice is None or self.notice["why"] != why:
            self.notice = {"id": int(time.time()) % 1_000_000_000, "why": why}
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
        self, fut: Future, name: str, level: int, patched: bool = False, gen: int | None = None
    ) -> None:
        try:
            got = fut.result()
            self._water_built(
                name, level, got[4] if isinstance(got, tuple) and len(got) > 4 else None
            )
            with self.lock:  # the status line and the save copy them whole, from the main thread
                if gen is not None and gen != self.look_gen:  # encoded in the season before
                    self.stale[name] = level
                    return
                self.stale.pop(name, None)  # its file written again, whole
                self.built[name] = level
                self.built_version += 1
                self.done[level] += 1
                self.copied_up.discard(name)  # its file written again: no copy there any more
                if patched:  # built again later, a little later each time
                    self.patched_built += 1
                    tries = self.patchy.get(name, (0.0, 0))[1]
                    wait = min(PATCH_RETRY_MAX_S, PATCH_RETRY_S * 2**tries)
                    self.patchy[name] = (time.time() + wait, tries + 1)
                else:
                    self.patchy.pop(name, None)
        except Exception as e:  # the planner queues it again
            self.errors += 1
            self.log(f"  failed to build {name} at {dds.size_of(level)} px: {e}")
        finally:
            with self.lock:
                self.in_flight.pop(name, None)

    def _water_built(self, name: str, level: int, water: int | str | None) -> None:
        """A texture's water photo as its build left it (``texture.build_job``): recorded with the
        level it follows, or not, and why it could not be made said once. Its name made between
        the build's look for it and now (its square's files, ``orthostudio.live.names``) is made
        here, from the land just built: rare, never left empty while the land holds a photo."""
        from . import waterphoto

        if isinstance(water, str):
            if not self._water_said:
                self._water_said = True
                self.log(
                    f"  the water photo of {name} could not be made ({water}): its water shows "
                    "X-Plane's alone (said once)"
                )
            water = None
        elif water is None:
            land = self.pack_dir / "textures" / name
            if os.path.lexists(land.with_name(waterphoto.water_name(name))):
                water = waterphoto.follow(land, level)
        if water is not None:
            writes.add("water photos", evict.water_bytes(level, self.top_of(name)))
        with self.lock:
            if water is None:
                self.water.pop(name, None)
            else:
                self.water[name] = water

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
        from .texture import build_job, copy_up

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
            got = self.cache.get_many(self.provider, keys)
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
                ready.append(job)  # encoded from the pass's end (submit_ready)

        def submit_ready(pool) -> None:
            """The textures to encode now (:meth:`choose_encodes`), once a pass; an 8192 px level
            in a process of its own (``sharp_pool``, ``sharp_builds`` of them), one getting its
            copy only once it has it. Urgent as the last plan says (``follow``)."""
            busy_now = sum(j.read_now for j in encoding.values())
            chosen = self.choose_encodes(ready, busy_now, len(encoding) - busy_now, copying)
            if not chosen:
                return
            taken = {id(j) for j in chosen}
            ready[:] = [j for j in ready if id(j) not in taken]
            for job in chosen:
                job.stage = "encoding"
                top = self.top_of(job.name)
                with self.lock:
                    look, job.gen = self.look, self.look_gen
                    built = self.built.get(job.name)  # its levels kept below a sharper build
                job.top, job.built = top, built
                job.read_now = job.urgency <= 0
                fut = (
                    sharp_pool if job.level < 0 else urgent_pool if job.read_now else pool
                ).submit(
                    build_job,
                    (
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
                    ),
                )
                encoding[fut] = job
                fut.add_done_callback(lambda _: answers.put(None))  # the loop woken

        def copy_late(pool) -> None:
            """The late 8192 px levels the planner found (``to_copy``): the 4096 px level copied
            up into each, in a worker, before its photos are encoded; not once they are being."""
            with self.lock:
                late = [n for n in self.to_copy if n not in copying]
            busy = {job.name for job in encoding.values()}
            for name in late:
                if self._fitting(name):
                    continue  # set to the zoom's size first, copied up after
                if name in busy or self.built.get(name) != 0:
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
            asked_with.pop(key, None)
            asked_at.pop(key, None)
            value = body if status == IMAGE else None
            failed = status not in (IMAGE, NO_IMAGERY)  # every try failed: not "no imagery here"
            names = waiting.pop(key, set())
            if not failed:
                if status != IMAGE or not baked_in(key, names):
                    to_cache.append((key, status, value))
                self.last_progress = time.monotonic()
            for name in names:
                job = jobs.get(name)
                if job is not None:
                    without(job, key, value, failed, pool)

        def baked_in(key: Key, names: set[str]) -> bool:
            """A photo only textures built to UNCACHED_FROM or sharper asked for, as one of their
            own pieces (not a parent): not kept, the texture built holds it."""
            wanting = [jobs.get(name) for name in names]
            return bool(wanting) and all(
                job is not None and job.level <= UNCACHED_FROM and key in job.missing
                for job in wanting
            )

        def without(job: _Job, key: Key, value: bytes | None, failed: bool, pool) -> None:
            """The piece's answer to the job, or its absence (``failed``: built again later)."""
            if key in job.missing:
                job.missing.discard(key)
                job.pieces[key] = value
            if key in job.parents_missing:
                job.parents_missing.discard(key)
                job.parents[key] = value
            if failed:
                job.patched.add(key)
            advance(job, pool)

        def give_up_stuck(pool) -> None:
            """Pieces awaited more than STUCK_S by a texture X-Plane waits for: it is built without
            them, from the zoom below where it is in, and built again later (``patchy``); the
            status line counts such builds. The downloader goes on, and what it brings is cached
            for the texture's next build."""
            now = time.monotonic()
            stuck = [k for k, t in asked_at.items() if now - t > STUCK_S]
            if not stuck:
                return
            for key in stuck:
                for name in list(waiting.get(key, ())):
                    job = jobs.get(name)
                    if job is not None and job.urgency <= 0:
                        waiting[key].discard(name)
                        without(job, key, None, True, pool)

        last_flush = last_evict = last_stale = last_where = time.monotonic()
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
                    max_workers=min(self.sharp_builds, self.workers),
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
                        self._finished(fut, job.name, job.level, bool(job.patched), job.gen)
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
                    if to_cache and (len(to_cache) >= 256 or time.monotonic() - last_flush > 1.0):
                        self.cache.put_many(self.provider, to_cache)
                        writes.add(
                            "photo cache (the file about 1.4 times)",
                            cached(to_cache),
                            len(to_cache),
                        )
                        to_cache.clear()
                        last_flush = time.monotonic()
                    self.maybe_say_built()
                    if (
                        time.monotonic() - last_evict > EVICT_EVERY_S
                        and not self.frozen()
                        and not self.only_urgent()
                    ):
                        self.evict()
                        last_evict = time.monotonic()
                    if self.stale and time.monotonic() - last_stale > STALE_EVERY_S:
                        self.drop_stale()
                        last_stale = time.monotonic()
                    if self.stop.is_set() and not encoding:
                        break
            finally:
                if to_cache:
                    self.cache.put_many(self.provider, to_cache)
                    writes.add(
                        "photo cache (the file about 1.4 times)", cached(to_cache), len(to_cache)
                    )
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
        """Whether a texture lies behind the aircraft, its track taken as ahead: what the disk
        budget makes coarser first. Nothing is behind an aircraft that does not move."""
        fix = self.last_fix
        tex = parse_texture_name(name)
        if fix is None or tex is None or fix.gs_ms <= MOVING_MS:
            return False
        lat, lon = tex.center
        turn = (bearing_deg(fix.lat, fix.lon, lat, lon) - fix.trk_deg + 180.0) % 360.0 - 180.0
        return abs(turn) > 90.0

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
        """Keep the pack under its disk budget and the imagery cache under its own. Builder
        thread."""
        from .texture import downgrade

        with self.lock:
            busy = set(self.in_flight) | set(self.queue)
        self._cache_size = self.cache.size_bytes()
        picks = pick(
            self.built,
            self.seen,
            lambda n: n not in busy and self.may_coarsen(n),
            self.texture_budget(),
            self.top_of,
            neutral=lambda n: n not in busy and self.far(n),
            behind=self.behind,
            lit=self._lit(),
            copied=self.copied_up,
            water=self._water_now(),
            night_block=self.night_block,
        )
        for name, level in picks[:EVICT_BATCH]:
            if name not in self.built:
                self._night_black(name)
                self.evicted += 1
                continue
            path = self.pack_dir / "textures" / name
            if self._fitting(name):  # its square's files set it, and its water photo, meanwhile
                continue
            try:
                if level >= NEUTRAL_LEVEL and self.names is not None:
                    self._neutral(name)
                else:
                    top = dds.read_top(path)  # the file's size from its header: it keeps it
                    water = downgrade(path, level, self.pack_dir / neutral_file(top), file_top=top)
                    with self.lock:
                        if water is None:
                            self.water.pop(name, None)
                        else:
                            self.water[name] = water
                    self._night_black(name)
                    if level <= 4:
                        from .texture import needs_copy

                        body, copy = writes.texture_bytes(
                            max(level, top), top, needs_copy(max(level, top), top), None
                        )
                        writes.add("textures made coarser (disk budget)", body + copy)
            except OSError as e:
                self.log(f"  could not make {name} coarser: {e}")
                continue
            with self.lock:
                self.built_version += 1
                self.patchy.pop(name, None)
                self.copied_up.discard(name)
                if level >= NEUTRAL_LEVEL:
                    self.built.pop(name, None)
                    self.seen.pop(name, None)
                else:
                    self.built[name] = level
            self.evicted += 1
        if picks:
            self.log(
                f"  disk budget: {min(len(picks), EVICT_BATCH)} textures made coarser, "
                f"{self.disk_used() / 1e9:.1f} GB of "
                f"{self.texture_budget() / 1e9:.0f} GB now"
            )
        if self._cache_size > self.cache_budget:
            # the file's pages asked, the pieces' bytes counted: a little more goes
            self.cache_freed += self.cache.evict_oldest(
                self._cache_size - int(self.cache_budget * TARGET)
            )
        return len(picks)

    def start(self) -> None:
        self.profiler = profiler.from_env()  # test flights only (OSXP_LIVE_PROFILE)
        self._thread = threading.Thread(target=self.build_loop, name="live-builder", daemon=True)
        self._thread.start()
        if self.names is not None:
            self.names.start()

    def built_copy(self) -> dict[str, int]:
        """The textures built and their levels, a copy."""
        with self.lock:
            return dict(self.built)

    def close(self) -> None:
        self.stop.set()
        if self._thread is not None:
            self._thread.join()
        if self.names is not None:
            self.names.close()
        if self.night is not None:
            self.night.close()
        if self.profiler is not None:
            self.profiler.close()
        self.save()

    def _lit(self) -> dict[str, int]:
        """The night textures the disk counts, by level (orthostudio.live.nightwork)."""
        return {} if self.night is None else self.night.counted()

    def _water_now(self) -> dict[str, int]:
        """The water photos the disk counts, by the level they follow, a copy: the squares'
        thread changes them meanwhile."""
        with self.lock:
            return dict(self.water)

    def disk_used(self, built: dict[str, int] | None = None) -> int:
        """The disk of the textures built, as their files hold them (evict.usage)."""
        return usage(
            self.built if built is None else built,
            self.top_of,
            self._lit(),
            self.copied_up,
            self._water_now(),
            self.night_block,
        )

    def save(self) -> None:
        with self.lock:  # the builder changes them meanwhile
            textures = dict(self.built)
            seen = {n: round(t) for n, t in self.seen.items() if n in textures}
            patchy = sorted(n for n in self.patchy if n in textures)
            stale = dict(self.stale)
            look, season = self.look, self.season
            copied = sorted(n for n in self.copied_up if n in textures)
            water = dict(self.water)
        lit = self._lit()  # the stale ones' too: their night is on the disk until put back black
        try:
            meta = load_built(self.pack_dir)
            meta["look"] = list(look.values())  # what the textures recorded are built in
            meta["season"] = season
            meta["stale"] = stale
            meta["photo_floor"] = PHOTO_FLOOR_RULE  # the textures recorded follow the floors
            if self.screen is not None:
                meta["screen"] = self.screen
            meta["textures"] = textures
            meta["seen"] = seen
            meta.pop("grown", None)  # a pack's record from when textures grew
            meta["patchy"] = patchy
            meta["lit"], meta["copied"] = lit, copied  # what their files hold besides (evict.usage)
            meta["water"] = water
            meta["updated"] = meta["copied_with"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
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
        hold names (:meth:`shows`), those it may be showing now. Queued alone, it said 0 to 13 while
        2,400 textures waited for an encoder and X-Plane showed some neutral (AutoOrtho's Alps in
        front, 2026-11-27). Urgency alone takes in every 256 px level within LOAD_KM, squares
        X-Plane holds not yet among them: their mesh coming after a start, the window said
        « Late » for nothing X-Plane showed (2026-11-26)."""
        held = self.x_plane_holds()
        with self.lock:  # counted here: the builder changes all of them meanwhile
            queued = Counter(level for _, level in self.queue.values())
            pressing = self._urgent_locked()
            flying = len(self.in_flight)
            built = dict(self.built)
            done = dict(self.done)
            patched = self.patched_built
        urgent = sum(1 for name in pressing if self.shows(name, held))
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
            "patched": patched,  # of the built, those without some pieces: built again later
            # the sources whose server refuses this computer (Downloader.refusing), the chosen one
            # while it answers nothing (unanswered), and whether downloads fail now (failing):
            # the window says so
            "refused_by": dl.refusing() if hasattr(dl, "refusing") else [],
            "unanswered": dl.unanswered() if hasattr(dl, "unanswered") else None,
            "failing": dl.failing() if hasattr(dl, "failing") else False,
            "disk_bytes": self.disk_used(built),
            "disk_budget": self.texture_budget(),
            "read_early": self.read_early,
            # their 8192 px photos, those X-Plane shows (mapdata.shown)
            "at_8192": sum(
                1 for name, level in built.items() if shown(level, self.top_of(name)) < 0
            ),
            "tint_8192": self.tint_8192,
            "season": self.season,  # the textures' colours (choose_season): the window says it
            "stale": len(self.stale),
            "flight_plan": None
            if self.flight_plan is None
            else {
                "name": self.flight_plan.name,
                "following": self.on_route,
                "points": route_points(self.flight_plan.points),  # the window's map draws it
            },
            # X-Plane's image, and how far it reads 4096 px of a ZL16 texture there
            "screen": None
            if self.screen is None
            else {**self.screen, "scale": self.scale, "km_4096": ring_km(0, 16) * self.scale},
        }

    def status(self) -> str:
        s = self.snapshot()

        def by_level(counts: list[int]) -> str:  # "4096 px: 3, 2048 px: 12"
            return ", ".join(
                f"{dds.size_of(lv)} px: {n}" for lv, n in zip(LEVELS, counts, strict=True) if n
            )

        q = by_level(s["queued"]) or "empty"
        d = by_level(s["built"]) or "nothing yet"
        return (
            f"late {s['urgent']} | queue {q}, building {s['building']} "
            f"({s['ready']} ready to encode), "
            f"{s['pieces_awaited']} pieces awaited | built {d} | "
            f"pieces {s['downloaded']} downloaded ({s['downloaded_bytes'] / 1e6:.0f} MB), "
            f"{s['from_cache']} from cache"
            + (f", {s['failed']} failed" if s["failed"] else "")
            + (f" | built without some pieces: {s['patched']}" if s["patched"] else "")
            + f" | disk {s['disk_bytes'] / 1e9:.1f}/{s['disk_budget'] / 1e9:.0f} GB"
            + (" | X-Plane read early" if s["read_early"] else "")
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
    # "from" (--from), "click" (Freeflight.prf), "plugin"
    how: str
    since: float
    ready_at: float | None = None  # when everything X-Plane will read there was built
    held: bool = False  # the plugin held X-Plane for it, once at least (may_have_read_early)
    released: bool = False  # the plugin or the pause let X-Plane go with everything built
    stalled: bool = False  # ... or because nothing downloaded any more
    told_wait: float = 0.0  # when Live last told X-Plane to wait for it, 0 once told to go

    elsewhere_since: float | None = None  # X-Plane running somewhere else since then
    # the most textures and night textures seen left for it while wanted: the bar's whole
    most: int = 0
    most_night: int = 0
    bar: float = 0.0  # the bar as last shown, which never goes back (progress)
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
        self, left: int, night_left: int, night: bool, squares: StartSquares = NO_SQUARES
    ) -> float:
        """The bar: the share done of the count the start shows, its textures and, while it waits
        for them, its night ones, each part's whole the most seen while it is wanted; while Live's
        mesh of some ``squares`` is awaited, no farther than the share of them come. It never goes
        back: work added holds it until the share done passes it. Each square of mesh come brings
        its textures, and the bar went back at each (67, 51, 87, 28 %, Geneva, 2026-11-26). The
        night found at the HOLD is a new whole: the bar starts again from it, never full or held
        while every night texture is to make. With
        the photos 40 % of it by their image pieces and the night textures the rest once the
        photos were built, it stood at 38 % while the count fell from 3,560 to 24, then went to
        100 % at once (Toulouse, the campaign of 2026-11-11); with the night of a start found to be
        day at the HOLD kept in the whole, at 90 % with every photo to build (the review of
        2026-11-11). Never full with work left: 6 textures of 1,008 read 100 % (Nice,
        2026-11-11)."""
        if night and night_left and not self.most_night:
            self.bar = 0.0  # the night found: a new whole
        self.most = max(self.most, left)
        self.most_night = max(self.most_night, night_left) if night else 0
        whole = self.most + self.most_night
        done = 1.0 - (left + night_left) / whole if whole else 1.0
        if squares.mesh:
            done = min(done, squares.mesh_in / squares.mesh)
        if left + night_left or squares.left:
            done = min(done, 0.99)
        self.bar = max(self.bar, done)
        return self.bar

    def count(
        self,
        left: int,
        building: int,
        night_left: int,
        done: float,
        squares: StartSquares = NO_SQUARES,
        nothing_comes: bool = False,
    ) -> dict:
        """What a start waits for: its textures and its night ones, those all of whose photos are
        in, its progress, the squares round it whose files are not made yet or whose Live mesh is
        awaited, and that mesh as [come, awaited]; ready when no texture and no square is left. No
        piece for STALL_S (``nothing_comes``, :func:`start_count`): the night textures counted
        alone, NIGHT_WAIT_S at most, then ``stalled``. The plugin, the pause window and Live's
        window say what is left from ``mesh``, ``left``, ``building`` and ``night``, each by its
        own rule."""
        nights_only = nothing_comes and night_left > 0
        self.shown = {
            "left": night_left if nights_only else left + night_left,
            "building": night_left if nights_only else building + night_left,
            "night": night_left,
            "progress": done,
            "squares": squares.left,
            "mesh": [squares.mesh_in, squares.mesh],
            "ready": left + night_left == 0 and squares.left == 0,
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
        """Said by X-Plane itself (a click just now) or by the user (``--from``): X-Plane goes
        there,
        even while it still runs where it was."""
        return self.how == "from" or (self.how == "click" and now - self.since < LOADING_S)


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
    is counted where what it waits for changed since the last plan: the night beginning here (the
    time the plugin read), or a square's textures come (:meth:`Streamer.plan_behind`)."""
    if not fresh and arrival.shown is not None and now - arrival.counted < COUNT_EVERY_S:
        return arrival.shown
    arrival.counted = now
    began = False
    if streamer.night is not None:
        was = streamer.night.night
        streamer.night.tick((arrival.lat, arrival.lon), arrival.held_time, streamer.built_copy)
        began = streamer.night.night and not was
    if began or streamer.plan_behind():
        streamer.plan(Fix(arrival.lat, arrival.lon), x_plane_there=False, starting=True)
    left = streamer.urgent_left()
    nothing_comes = left > 0 and streamer.stalled_s() > STALL_S
    night_left, night = 0, False
    if streamer.night is not None:
        night_left = streamer.night.start_left(0 if nothing_comes else left)
        night = streamer.night.start_night
    held_at = [arrival.held_at] if arrival.held_at is not None else []
    squares = streamer.squares_left(
        (arrival.lat, arrival.lon), *held_at, since=arrival.since, now=now
    )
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
    """The notice as the log says it (the window and the plugin have their own words): one
    sentence, its reason filled in."""
    return (
        f"the mesh of this square could not be downloaded ({notice['why']}): X-Plane shows its own "
        "scenery here"
    )


def plugin_note(notice: dict, language: str) -> str:
    """The notice as the plugin shows it in X-Plane, in the Live window's language; its reason in
    English, as every error of Live's."""
    if language != "fr":
        return f"Live: {notice_text(notice)}"
    return (
        f"Live : le mesh de ce carré n'a pas pu être téléchargé ({notice['why']}) : X-Plane "
        "affiche sa propre scène ici"
    )


_EXPECTED = {
    "from": "building around {} before X-Plane loads it",
    "click": "X-Plane is starting a flight at {}: building there",
    # X-Plane also saves its start when it quits, and nothing tells the two apart yet
    "click_running": (
        "X-Plane's next start is {} (a new flight, or X-Plane quitting): building there"
    ),
    "plugin": "X-Plane is loading a flight at {}: building there",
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
    season_for: Callable[..., tuple[str, str]] | None = None,
    between: Callable[[], None] = lambda: None,
    pauser=None,
) -> None:
    """Follow X-Plane over UDP until Ctrl-C (or ``should_stop``), planning every two seconds.

    ``gate`` (``orthostudio.live.gate.Gate``) hears of a flight's start from Freeflight.prf and
    from the plugin,
    and holds X-Plane until everything it will read there is built. ``report`` is given every
    second what the Live window shows (:func:`progress_report`). ``departure``: a start the Live
    window asks to prepare before X-Plane loads it (lat, lon, its name), as ``--from``.
    ``season_for(lat, day=None)``: the season of a start at that latitude and why, when it follows
    X-Plane's date (``day``: the flight's, as the plugin gives it while X-Plane loads it; else the
    one X-Plane saved); None: the season chosen stays. ``between``: asked every BETWEEN_S whether
    anything changed between two flights (``session.own_ground_watch``). ``pauser``
    (``orthostudio.live.pause.Pauser``) pauses X-Plane at a new location chosen in flight, which
    the plugin cannot hold: kept paused, with Live's own loading window over it, as the plugin's
    HOLD is held."""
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

    def expect(lat: float, lon: float, name: str, how: str, day: int | None = None) -> None:
        nonlocal arrival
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
        # A start's season, never one in flight: the date X-Plane saved at the click, or the one
        # the plugin gives as X-Plane holds; a flight X-Plane loads unclicked (its web API, a
        # situation) saves none, so its LOAD waits for the HOLD's date
        if season_for is not None and (day is not None or how != "plugin"):
            streamer.choose_season(*season_for(lat, day))
        if streamer.night is not None:  # night at the start's time: its lights made first
            streamer.night.start(lat, lon, streamer.built_copy)
        streamer.plan(Fix(lat, lon), x_plane_there=False, starting=True)
        streamer.refresh_flight_plan()  # a new flight may have a new plan
        if streamer.covers(lat, lon):
            said = "click_running" if how == "click" and not arrival.loading else how
            log(_EXPECTED[said].format(name))
        elif streamer.fetcher is not None and streamer.fetcher.offers(
            (math.floor(lat), math.floor(lon))
        ):
            log(f"{name}: Live's mesh there downloaded first, square by square, then built")
        else:
            log(f"{name}: no mesh there, X-Plane shows its own scenery (no region has one there)")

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
            # everything Live downloads: the photos and its mesh
            mesh = streamer.fetcher.bytes if streamer.fetcher is not None else 0
            mbs = rate.mbs(now, getattr(streamer.downloader, "bytes", 0) + mesh)
            if streamer.night is not None:  # its night textures, X-Plane running or not yet
                streamer.night.pump()
            # X-Plane flying, no start pending: the encoders leave it its cores (submit_ready)
            streamer.flying = "lat" in values and now - last_packet < FRESH_S and arrival is None
            if (
                pauser is not None
            ):  # its pause is for a flight X-Plane flies, the loads are the plugin's
                pauser.flying = "lat" in values and now - last_packet < FRESH_S
            wanted = departure()  # the window's Prepare: a start before X-Plane loads it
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
                        notice, lang = streamer.notice, language()
                        note = plugin_note(notice, lang) if notice else None
                        gate.note(addr, note, notice, lang=lang)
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
                    elif (
                        season_for is not None
                        and day is not None
                        and streamer.choose_season(*season_for(arrival.lat, day))
                    ):  # built in another season: planned again before X-Plane is answered (it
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
                        go = ready or stalled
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
                            mesh=shown["mesh"],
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
                            mesh_in, mesh = shown["mesh"]
                            if mesh_in < mesh:
                                log(
                                    f"  X-Plane waits on its loading screen: Live's mesh of "
                                    f"{mesh_in} of {mesh} squares around {arrival.name} come, "
                                    f"{left} textures to build ({done:.0%}, {took:.0f} s)"
                                )
                            elif left:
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
                            shown["mesh"],
                        ),
                        shown["progress"],
                    )
                    if go:
                        pauser.resume()
                        pause_window.hide()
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
                    pause_window.hide()
                    log(f"  X-Plane goes on: its new start was not read in {PAUSE_UNREAD_S:.0f} s")
                else:  # the click not planned yet: its name as X-Plane wrote it, the files to come
                    where = place_in(prefs_start_name(pauser.paused_for), lang)
                    pause_window.show(*lines(where, 0, 0, mbs, took, lang), 0.0)
            if (
                arrival is not None
                and arrival.ready_at is None
                and streamer.urgent_left() == 0
                and start_count(streamer, arrival, now, fresh=True)["ready"]  # night, squares too
            ):
                arrival.ready_at = now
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
                elif running and arrival.near(fix.lat, fix.lon):  # X-Plane is there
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
                elif streamer.last_fix is not None and streamer.last_fix.cam_lat is not None:
                    cam_km = (
                        haversine_m(
                            streamer.last_fix.lat,
                            streamer.last_fix.lon,
                            streamer.last_fix.cam_lat,
                            streamer.last_fix.cam_lon,
                        )
                        / 1000.0
                    )
                    if cam_km > 0.5:
                        where += f" (camera {cam_km:.1f} km away)"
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
        streamer.close()
        camera.save()
        log(f"  {writes.summary()}")
        for line in camera.summary():
            log(f"  {line}")
