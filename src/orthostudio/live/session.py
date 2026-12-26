# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""One stream, from its checks to X-Plane quitting: what ``python -m orthostudio.live stream``
and the Live window both run.

:func:`prepare` checks, sets the region up once, and puts the pack and the plugin in X-Plane; it
refuses (:class:`RefusedError`) before installing anything, and a start that fails after unchecks
Live's line again. :func:`follow` streams until asked to stop. :func:`finish` unchecks Live's
lines, but only once X-Plane has quit: it reads its textures through the link, and a pack left
checked would lose the pilot's place, the plugin taking it out of an X-Plane started without the
streamer. :func:`remove` takes Live out of X-Plane for good.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import threading
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orthostudio.errors import OsxpError
from orthostudio.live.filesystem import is_folder_link
from orthostudio.live.flightplan import PLAN_WAIT_S, last_plan
from orthostudio.live.gate import read_flight_time
from orthostudio.live.pack import (
    LIGHTS_LINK_NAME,
    LINK_NAME,
    LINK_NAMES,
    OVERLAY_LINK_NAME,
    default_cache_path,
    default_pack_dir,
    folder_problem,
    live_root,
)
from orthostudio.live.rings import DEFAULT_MARGIN
from orthostudio.live.scenery import (
    WAIT_FOR_XPLANE_S,
    Meshes,
    OtherFolder,
    OtherMeshes,
    chosen_unused,
    default_meshes,
    find_xplane,
    install_link,
    is_installed,
    list_live,
    live_held,
    ortho_streamers,
    other_mesh_said,
    own_sources,
    quality_said,
    start_meshes,
    uninstall_link,
    unlist_live,
    xplane_port,
    xplane_running,
    xplane_screen,
    xplane_texture_quality,
)
from orthostudio.live.sharpairports import EVERY, AirportChoice, Which, choose
from orthostudio.live.startwork import StartWork

if TYPE_CHECKING:
    from orthostudio.live.region import Zooms

Log = Callable[[str], None]

BETWEEN_RETRY_S = 60.0  # retry delay, unless own_ground_watch sees a scenery change


class RefusedError(Exception):
    """Streaming cannot start; the message says why, and what to do."""


def held_open(error: OSError) -> str:
    """A file of Live's pack the system refuses to move, change or delete (Windows, while another
    program holds it open; elsewhere a file Live may not change), in one sentence naming the one
    there: a file replaced is its destination, a folder set aside its source, whose destination
    does not exist yet. Nothing of the start's set-up recorded: the next start does it again."""
    there = error.filename2 if error.filename2 and os.path.lexists(error.filename2) else None
    name = there or error.filename or error
    return (
        f"a file of Live's scenery could not be moved or changed ({name}): another program may "
        "hold it open, or Live may not change it. Free it, then try again"
    )


def refuse_redo(
    sources: Sequence[Path], pack_dir: Path, front: dict, held: dict, force: bool = False
) -> None:
    """A start, or the command line's ``setup``, refused while X-Plane runs on a pack to set up
    again (``region.pack_to_redo``: a region, another tool's mesh, the squares in front of Live, a
    pack an update lays out anew; or ``force``), which X-Plane may be reading: the one rule of
    both, in one sentence, the disk to connect said only when a mesh the pack was last set up from
    is no longer on the disk, else a disk is not the cause. Raises :class:`RefusedError`."""
    from orthostudio.live.region import pack_to_redo, sources_of_pack

    if xplane_running() and (force or pack_to_redo(sources, pack_dir, front, held=held)):
        unplugged = any(not s.is_dir() for s in sources_of_pack(pack_dir))
        disk = ", or connect the disk holding a mesh" if unplugged else ""
        raise RefusedError(
            "Live's scenery must be set up again since its last start (a mesh it streams onto "
            "changed, or Live was updated), and X-Plane may be reading the one of before. Quit "
            f"X-Plane{disk}, then start again"
        )


def default_workers() -> int:
    """Encoding processes: every core of this computer but two, one for each 3 GB of its memory at
    most (:mod:`orthostudio.live.machine`)."""
    from orthostudio.live import machine

    return machine.encoders(*machine.machine())


@dataclass
class Options:
    """What a stream is asked for: the command line's options, or the window's settings."""

    xplane: Path | None = None  # X-Plane 12's folder; None: the one OrthoStudio XP detects
    pack: Path | None = None  # None: <data folder>/live/pack
    start: str | None = None  # an airport (or lat,lon) to build around straight away
    provider: str = "BI"
    max_zoom: int = 16
    max_zoom_airports: int = 18
    airports: Which = "icao"  # which airports get it
    simbrief_user: str = ""  # whose last SimBrief plan the path ahead follows; empty: none
    overlays: str = "auto"  # AutoOrtho's roads, forests and buildings where none are: "off"
    language: str = "en"  # the Live window's: the plugin's words in X-Plane
    margin: float = DEFAULT_MARGIN
    # the user's choice, 2026-10-19: none. The rings' margin covers a camera near the aircraft, and
    # one taken far is built round where it is (external views zoomed out at 17 to 84 km over
    # LGAV and LFLL: a few levels late, caught up within seconds, no neutral colour seen). 2 km
    # earlier that day, 10 from a test flight of 2026-09-29, 20 before, 25 until 2026-09-28
    camera_reach_km: float = 0.0
    workers: int = field(default_factory=default_workers)
    port: int | None = None  # X-Plane's UDP port; None: the one X-Plane's settings give
    source: Path | None = None  # None: every AutoOrtho region installed, AutoOrtho's or Live's
    no_plugin: bool = False
    fresh: bool = False  # as the first time: every texture and all imagery forgotten
    disk_budget_gb: float = 20.0
    cache_budget_gb: float = 10.0
    tint_8192: bool = False  # the test: the 8192 px levels built pink, where X-Plane shows them
    season: str = "auto"  # the photos' season: "auto" (X-Plane's date), or spring... winter
    looks: dict | None = None  # each season's colours (orthostudio.live.look.Look); None: Live's
    decal: str | None = None  # the land's decal on Live's squares; "" none; None: as the region has
    # how matte the land against a low sun (orthostudio.textures.ter.with_roughness); None: as the
    # region has
    ground_roughness: float | None = None
    own_tiles: str = "first"  # the pilot's own tiles first, or "under" Live's pack while it runs
    night: bool = False  # the towns' lights at night (orthostudio.live.night); the app: on
    night_light: str = "normal"  # their strength, a key of orthostudio.live.night.LIGHTS
    # rivers and lakes faded at their banks through their masks (orthostudio.live.waterphoto), or
    # evenly see-through; the sea always fades
    rivers_fade: bool = False
    # what the start does that takes long, as it goes: the window says it (control.status)
    work: StartWork = field(default_factory=StartWork, compare=False, repr=False)


class StartClock:
    """How long each step of a start took, said in one line once Live streams: where a slow start's
    seconds go (the user, 2026-10-31: « 10 secondes AU MOINS »)."""

    def __init__(self, now: Callable[[], float] = time.monotonic) -> None:
        self.now = now
        self.at = now()
        self.steps: list[tuple[str, float]] = []

    def done(self, step: str) -> None:
        now = self.now()
        self.steps.append((step, now - self.at))
        self.at = now

    def line(self) -> str:
        total = sum(s for _, s in self.steps)
        return f"start in {total:.2f} s: " + ", ".join(f"{n} {s:.2f}" for n, s in self.steps)


@dataclass
class Prepared:
    """What :func:`prepare` set up, for :func:`follow` and :func:`finish`."""

    xplane: Path
    pack: Path
    gate: Any  # orthostudio.live.gate.Gate, or None: X-Plane will not wait
    fix: Any  # orthostudio.live.streamer.Fix to build around at once, or None
    # {(lat, lon): pack}: squares whose ground X-Plane takes from the user's own tiles
    covered: dict = field(default_factory=dict)
    sources: list = field(default_factory=list)  # the regions the pack is made of
    # the overlay packs of another tool's mesh, as the start found them with its mesh
    other_overlays: list = field(default_factory=list)
    clock: StartClock = field(default_factory=StartClock)  # the start's steps, timed
    # the overlay packs of another tool's mesh chosen as the ground: before Live's own
    chosen_overlays: list = field(default_factory=list)
    # the squares whose roads another pack draws, and those lit by the pilot's own tiles
    drawn: set = field(default_factory=set)
    tiles_lit: set = field(default_factory=set)
    airports: AirportChoice = EVERY  # airports to make sharper


def xplane_dir(explicit: Path | None) -> Path:
    try:
        return find_xplane(explicit)
    except OsxpError as exc:
        raise RefusedError(f"{exc.message} {exc.remedy}") from exc


def xplane_or_none() -> Path | None:
    """X-Plane's folder found by itself, None where it is not."""
    try:
        return xplane_dir(None)
    except RefusedError:
        return None


def _recorded_sources(pack: Path) -> list[str]:
    from orthostudio.live.region import REGION_MARKER, sources_of

    try:
        return sources_of(json.loads((pack / REGION_MARKER).read_text()))
    except (OSError, ValueError):
        return []


def airport_choice(options: Options, log: Log) -> AirportChoice:
    """The airports this start makes sharper (:func:`orthostudio.live.sharpairports.choose`). A
    test flight's own region has them all."""
    if options.source is not None:
        return EVERY
    return choose(
        options.max_zoom,
        options.max_zoom_airports,
        options.airports,
        options.simbrief_user,
        lambda user: last_plan(user, PLAN_WAIT_S),
        log,
    )


def pack_zooms(options: Options, airports: AirportChoice, ready_made: bool, log: Log) -> Zooms:
    """The zooms this start lays the pack out for. The choice of ``airports`` is part of them where
    some squares are ``ready_made`` (:mod:`orthostudio.live.sharpairports`)."""
    from orthostudio.airports import default_index_path
    from orthostudio.live.region import Zooms

    zooms = Zooms(options.max_zoom, options.max_zoom_airports)
    if airports == EVERY or not airports.remake or not ready_made:
        return zooms
    if not default_index_path().is_file():
        log(f"airports: no airport list ({default_index_path()}), every airport made sharper")
        return zooms
    return replace(zooms, airports=airports)


def region_ready(pack: Path, meshes: Meshes) -> bool:
    """Whether ``pack`` holds the meshes a start sets it up from already (``meshes``: the regions
    in their order, the squares in front of Live): set up from them, nothing to set up again
    (:func:`orthostudio.live.region.pack_to_redo`: a region updated, the squares in front
    changed). Else the start sets it up, as the window's checks say before it. A region that
    cannot be read now (a DSF of another tool's mesh gone, a broken link): not ready, the start
    stops on it naming the file, the window still answering."""
    from orthostudio.live.region import pack_to_redo

    wanted = [str(s) for s in meshes.sources]
    if not wanted or _recorded_sources(pack) != wanted:
        return False
    try:
        held = live_held(live_root(), pack)
        return not pack_to_redo(meshes.sources, pack, meshes.front, held=held)
    except OSError:
        return False


def relayout_due(options: Options) -> bool:
    """Whether a start with ``options`` lays the pack out again for their zoom before anything
    else (:func:`orthostudio.live.region.relayout`): the window says so while it does, some
    seconds after a zoom changed (the user, 2026-10-10: it said it put the pack in X-Plane). A
    pack not set up yet: no."""
    from orthostudio.live.region import LAYOUT_FIXED, REGION_MARKER, region_layout

    pack_dir = options.pack or default_pack_dir()
    if not (pack_dir / REGION_MARKER).is_file():
        return False
    laid_out, layout = region_layout(pack_dir)
    return (laid_out.max_zoom, laid_out.max_zoom_airports, layout) != (
        options.max_zoom,
        options.max_zoom_airports,
        LAYOUT_FIXED,
    )


def nights_due(options: Options) -> bool:
    """Whether a start with ``options`` compresses the night textures made before it
    (:func:`orthostudio.live.region.nights_to_compress`): the window says so while it does; not
    while the start takes the night textures away, the lights turned off."""
    from orthostudio.live.region import nights_to_compress

    return options.night and nights_to_compress(options.pack or default_pack_dir())


def imagery_bytes() -> int:
    """The disk the downloaded imagery takes: the database and its -wal and -shm."""
    cache = default_cache_path()
    total = 0
    for f in cache.parent.glob(cache.name + "*"):
        with contextlib.suppress(OSError):
            total += f.stat().st_size
    return total


def forget_textures(pack: Path, log: Log) -> None:
    """Every built texture back to the neutral one, as the first time: built again when flown to.
    The squares of X-Plane's mesh made on this computer, counted with them, taken off the disk
    too, but those the pack holds: made again as X-Plane comes."""
    from orthostudio.live import xpsquares
    from orthostudio.live.names import holds_square, squares_in_pack
    from orthostudio.live.region import reset_built

    if xplane_running():
        raise RefusedError("X-Plane is running and reads these textures: quit it first")
    reset_built(pack, log=log)
    held = functools.cache(lambda: squares_in_pack(pack))  # read once, if a square is made
    freed = xpsquares.forget(live_root(), lambda sq: holds_square(pack, sq, held()))
    if freed:
        log(f"squares of X-Plane's mesh deleted ({freed / 1e9:.1f} GB)")


def forget_imagery(log: Log) -> None:
    """The downloaded imagery deleted: downloaded again when needed. Never while a stream runs."""
    cache = default_cache_path()
    removed = 0
    for f in cache.parent.glob(cache.name + "*"):  # the database and its -wal, -shm
        removed += f.stat().st_size
        f.unlink()
    log(f"downloaded imagery deleted ({removed / 1e9:.1f} GB)")


def keep_region_lists(xplane: Path | None, log: Log) -> None:
    """Each region a start would stream onto read into its list, where that list is missing or
    older than its folder (``orthostudio.live.names.one_region``): the Windows setup does it for
    the regions already there, Live's window as it opens for one installed meanwhile (AutoOrtho's),
    so that a start reads lists only. Without X-Plane, Live's own regions alone."""
    from orthostudio.live import aoregions
    from orthostudio.live.names import one_region, region_list_file
    from orthostudio.live.region import sources_of_pack

    root = live_root()
    lists = aoregions.lists_dir(root)
    found = sources_of_pack(default_pack_dir()) + (
        default_meshes(xplane, root).sources
        if xplane is not None
        else [aoregions.mesh_dir(root, region) for region in sorted(aoregions.installed(root))]
    )
    seen: set[Path] = set()
    for source in found:
        kept = region_list_file(lists, source)
        if kept in seen or not source.exists():  # a region of Live's own mesh with no square yet
            continue
        seen.add(kept)
        t0 = time.monotonic()
        try:
            one = one_region(source, lists)
        except OSError as e:  # a start lists it then
            log(f"{source.name}: its textures not listed: {e}")
            continue
        if one.listed:
            state = f"its list not kept: {one.keep_error}" if one.keep_error else "its list kept"
            took = time.monotonic() - t0
            log(f"{source.name}: {one.count} textures listed in {took:.1f} s, {state}")


def reset(pack: Path, log: Log) -> None:
    """The pack and the imagery as the first time, to try a start in a new area."""
    forget_textures(pack, log)
    forget_imagery(log)


def prepare(options: Options, log: Log) -> Prepared:
    """Check, set the region up (once), and put the pack and the plugin in X-Plane.

    Raises :class:`RefusedError` when streaming cannot start: before installing anything, or, past
    Live's line, with the line it checked unchecked again. Without the plugin (``no_plugin``, or
    one that cannot be installed), an earlier one is taken out of an X-Plane not running."""
    from orthostudio.airports import default_index_path
    from orthostudio.live import plugin
    from orthostudio.live.gate import GATE_PORT, Gate
    from orthostudio.live.region import (
        LAYOUT_FIXED,
        TerLines,
        compress_nights,
        needs_relayout,
        new_airports_list,
        night_smaller,
        region_layout,
        relayout,
        remove_aside,
        remove_temps,
        set_night,
        set_ter_lines,
        set_water,
        set_zooms,
        setup_region,
        soft_banks,
        squares_cut_here,
    )
    from orthostudio.live.route import AirportIndex, Route, airport_files, apt_dat
    from orthostudio.live.streamer import Fix

    # where a start's wait begins, in the log: the window's Start or Prepare
    log("starting" + (f" for a departure from {options.start}" if options.start else ""))
    clock = StartClock()
    xp_dir = xplane_dir(options.xplane)
    pack_dir = options.pack or default_pack_dir()
    link = xp_dir / "Custom Scenery" / LINK_NAME
    already = (
        is_folder_link(link)
        and link.resolve() == pack_dir.resolve()
        and is_installed(xp_dir, LINK_NAME)
    )
    if xplane_running() and not already:  # first: X-Plane lists scenery packs as it starts
        raise RefusedError(
            "X-Plane is running and would not see the pack: quit it, start the streamer, then "
            "X-Plane"
        )
    others = ortho_streamers(xp_dir)
    if others:
        verb, pronoun = ("is", "it") if len(others) == 1 else ("are", "them")
        who = " and ".join(others)
        raise RefusedError(
            f"{who[0].upper()}{who[1:]} {verb} running: quit {pronoun} first, only one program "
            "may stream ortho to X-Plane"
        )
    from orthostudio.live.imaging import check_levels

    try:  # every texture's smaller levels come from it: no texture built without it
        check_levels()
    except RuntimeError as exc:
        raise RefusedError(str(exc)) from exc
    problem = folder_problem(live_root(), xp_dir, create=True)
    if problem is not None:
        raise RefusedError(f"Live's folder: {problem}. Choose another in the Live window.")
    from orthostudio.live import winsearch

    winsearch.keep_out(live_root(), log)  # Windows: its files too many for the indexer
    # Live's regions as a stop left them made right, an update or a kept old mesh a released Live
    # left deleted (orthostudio.live.osxpregions.settle); then, X-Plane not running, each region in
    # today's form, read by square, and its squares' new files put in place
    # (orthostudio.live.meshstore): else Live flies the regions of before, the updates waiting
    from orthostudio.live import aoregions, meshstore, osxpregions

    try:
        osxpregions.settle(live_root(), log, swap=not xplane_running())
        if not xplane_running():
            meshstore.settle(live_root(), log, options.work)
    except OSError as e:  # the regions as they are: the checks below say what is missing
        log(f"Live's regions could not be checked: {e}")
    airports = airport_choice(options, log)
    # what Live's own regions hold, the other tools' meshes as they are now (their meshes and
    # their roads go together) and the meshes in their order, once for the start: its flight reads
    # what the pack was set up with (scenery.start_meshes, region.start_held)
    held, other, (sources, front) = start_meshes(
        xp_dir, pack_dir, options.source, log, options.rivers_fade, airports
    )
    from orthostudio.live.names import terrain_folder

    if other.chosen is not None:  # the mesh chosen as the ground: there, with a mesh, or no start
        _chosen_or_refuse(other.chosen, log)
    for one in other.folders:  # said at each start: a disk unplugged went unnoticed otherwise
        log(_other_said(one, other))
    unplugged = [str(one.folder) for one in other.folders if not one.there]
    if not sources and unplugged:
        which = (
            f"the folder of another tool's mesh, {unplugged[0]}, is"
            if len(unplugged) == 1
            else f"the folders of other tools' meshes, {', '.join(unplugged)}, are"
        )
        raise RefusedError(
            f"no mesh: {which} not there (its disk unplugged?), and no region is installed. Plug "
            "it in, or install the region you fly over in the Live window (Settings, The mesh, "
            "by region)"
        )
    # the files the DSFs name come from the regions while Live streams, round the aircraft
    # (orthostudio.live.names): a region taken away leaves nothing to make them from
    own = set() if options.source else set(own_sources(live_root()))
    gone = [str(s) for s in sources if s not in own and not terrain_folder(s).is_dir()]
    if gone:
        raise RefusedError(
            f"the AutoOrtho region {gone[0]} is gone or incomplete: install it again with "
            "`python -m orthostudio.live regions install <region>`"
        )
    if not sources:
        raise RefusedError(
            "no mesh yet: install the region you fly over, in the Live window (Settings, The "
            "mesh, by region)"
            + ("" if other.folders else "; or choose another tool's mesh in its Settings")
        )
    clock.done("checks")
    fix = None
    if options.start:
        try:
            lat, lon = Route.resolve(xp_dir, [options.start]).points[0]
        except SystemExit as e:  # an airport X-Plane does not know
            raise RefusedError(str(e)) from e
        fix = Fix(lat, lon)
        clock.done("departure")
    every, cut_here = squares_cut_here(sources, held, front)
    zooms = pack_zooms(options, airports, len(cut_here) < every, log)
    listed = default_index_path()
    try:  # the pack laid out for this start
        refuse_redo(sources, pack_dir, front, held)
        setup_region(
            sources,
            pack_dir,
            log=log,
            zooms=zooms,
            lists=aoregions.lists_dir(live_root()),
            front=front,
            held=held,
            work=options.work,
        )
        options.work.over()
        clock.done("pack")  # its set-up apart: where a slow start's seconds went
        if night_smaller(pack_dir) and options.night and xplane_running():
            raise RefusedError(
                "the night textures have a new size and X-Plane is running: it keeps a texture at "
                "the size it first read. Quit X-Plane, then start again"
            )
        lines = TerLines(options.decal, options.ground_roughness)
        set_ter_lines(pack_dir, lines, log=log, xplane_running=xplane_running)
        set_night(pack_dir, options.night, log=log, xplane_running=xplane_running)
        set_water(pack_dir, options.rivers_fade, log=log, xplane_running=xplane_running)
        log(f"Soft banks: {'on' if soft_banks(pack_dir) else 'off'}")
        clock.done("terrain")
        left = remove_temps(pack_dir)  # before anything writes there
        if left:
            log(f"{left} unfinished files a stopped Live left among the textures removed")
        compress_nights(pack_dir, log)
        laid_out, layout = region_layout(pack_dir)
        if xplane_running() and laid_out.airports != zooms.airports:
            # X-Plane keeps a texture at the size it first read
            log("airports: the ones made sharper stay as they were until a start without X-Plane")
            zooms = replace(zooms, airports=laid_out.airports)
        fresh_list = not xplane_running() and new_airports_list(pack_dir, zooms, listed)
        if (laid_out, layout) != (zooms, LAYOUT_FIXED) or fresh_list:  # each at its new size
            if xplane_running() and needs_relayout(pack_dir, zooms):
                raise RefusedError(
                    "the zoom changed and X-Plane is running: it keeps a texture at the size it "
                    "first read. Quit X-Plane, then start again"
                )
            if layout < LAYOUT_FIXED:  # a pack of before: laid out once, every texture
                from orthostudio.live import machine

                relayout(pack_dir, zooms, log, machine.share().encoders, listed)
            else:  # each texture as its square is made (region.set_zooms)
                set_zooms(pack_dir, zooms, log, listed)
    except PermissionError as e:  # a file the system refuses to move, in a sentence
        raise RefusedError(held_open(e)) from e
    finally:  # what this start, or one that stopped, set aside (region._terrain_out)
        threading.Thread(
            target=remove_aside, args=(pack_dir,), name="live-terrain-aside", daemon=True
        ).start()
    if options.fresh:
        reset(pack_dir, log)
    clock.done("region")
    covered = own_ground(xp_dir, pack_dir, options, log)
    try:
        clock.done("own tiles")
        _overlays(
            xp_dir,
            pack_dir,
            sources,
            covered,
            options.overlays,
            xplane_running(),
            log,
            other.overlays,
            other.chosen_overlays,
        )
        drawn, tiles_lit = _drawn_by_others(xp_dir, [*other.chosen_overlays, *other.overlays])
        _lights(
            xp_dir,
            pack_dir,
            _lights_rule(lambda: covered, lambda: tiles_lit, options.night),
            options.night,
            xplane_running(),
            log,
        )
        clock.done("overlays")
        gate = None
        # X-Plane loads plugins at start-up: if it is running, only one already there counts
        if not options.no_plugin and (
            plugin.installed(xp_dir) if xplane_running() else plugin.install(xp_dir, log=log)
        ):
            try:
                gate = Gate(
                    xp_dir,
                    AirportIndex(apt_dat(xp_dir), airport_files(xp_dir)),
                    lang=options.language,
                )
            except OSError as e:
                # never streaming without it: the plugin, finding nobody there as X-Plane starts,
                # would take Live's scenery out of X-Plane (the review of 2026-10-01)
                raise RefusedError(
                    f"Live's port for its X-Plane plugin (UDP {GATE_PORT}) is taken: another Live "
                    "runs on this computer, or the system keeps the port for itself (on Windows, "
                    f"Hyper-V or WSL may): {e}"
                ) from e
            log(
                "X-Plane plugin installed: while a flight loads, X-Plane waits until the ortho "
                "around the start is built"
            )
        elif not xplane_running() and plugin.installed(xp_dir):
            # without the gate, one left from an earlier start would find nobody on Live's port
            # as X-Plane starts and take Live's scenery out of X-Plane (the review of 2026-11-13)
            if not plugin.uninstall(xp_dir):
                log("an earlier X-Plane plugin of Live's could not be taken out of X-Plane")
        clock.done("plugin")
        # every level of the zoom chosen, whatever X-Plane's texture quality: at High X-Plane shows
        # each texture one size smaller, which the pilot's photos then make the sharpest it can be
        # (the user, 2026-11-13: « on télécharge ce que l'utilisateur choisi 16/18 ou 17/19 »)
        log(
            f"X-Plane texture quality: {quality_said(xplane_texture_quality(xp_dir))}, Live builds "
            "every level of the zoom chosen; "
            f"sharp up to {options.camera_reach_km:.0f} km farther for external views"
        )
        return Prepared(
            xp_dir,
            pack_dir,
            gate,
            fix,
            covered,
            list(sources),
            list(other.overlays),
            clock,
            list(other.chosen_overlays),
            drawn,
            tiles_lit,
            airports,
        )
    except BaseException:
        # a start that ends here unchecks the line it checked, as a stop does: left checked, it
        # would lose its place at X-Plane's next start; one checked before it (another Live, or
        # a running X-Plane this start rejoined) stays as it was (the reviews of 2026-11-13)
        if not already:
            unlist_live(xp_dir, log=log)
        raise


def _chosen_or_refuse(chosen: OtherFolder, log: Log) -> None:
    """Another tool's mesh chosen as the ground, said at the start: what Live takes there, or the
    start refused, never another mesh in its place without a word: its folder not there (its disk
    unplugged), or no mesh Live can use in it (a folder chosen one level too deep, say)."""
    folder, found = chosen.folder, chosen.found
    unused = chosen_unused(chosen)
    if unused == "unnamed":
        raise RefusedError(
            "another tool's mesh is chosen without its folder: choose it in the Live window "
            "(Settings, The mesh, by region)"
        )
    if unused == "gone":
        raise RefusedError(
            f"the mesh chosen, {folder}, is not there (its disk unplugged?): plug it in, or choose "
            "another mesh in the Live window (Settings, The mesh, by region)"
        )
    unreadable = [name for name, why in found.refused if why == "unreadable"]
    if unused == "no_mesh" and unreadable:  # a broken link, a file gone: not the wrong folder
        raise RefusedError(
            f"the mesh chosen, {folder}: a DSF of {', '.join(unreadable)} cannot be read (a broken "
            "link, a file gone?): check that folder, or choose another mesh in the Live window"
        )
    if unused == "no_mesh":
        aside = "; ".join(f"{name} ({why})" for name, why in found.refused) or "no scenery pack"
        raise RefusedError(
            f"the mesh chosen, {folder}, holds no mesh Live can use ({aside}): choose the folder "
            "that holds its packs in the Live window (Settings, The mesh, by region)"
        )
    roads = ", ".join(p.name for p in found.overlays) or "none from it"
    log(
        f"the mesh chosen: {folder}: {', '.join(p.name for p in found.meshes)}; roads, forests "
        f"and buildings: {roads}"
    )


def _other_said(one: OtherFolder, every: OtherMeshes) -> str:
    """The start's line on a folder of another tool's mesh (``one`` of ``every``), what its window
    says (:func:`other_mesh_said`) in words, by the same case (``unused``): not there; the squares
    it gives, then its squares all behind Live's mesh, all given by folders above it, no mesh Live
    can use, or what it takes there; with those left aside and those in front of Live."""
    said = other_mesh_said(one, every)
    chosen, unused = one.folder, said["unused"]
    if unused == "gone":
        return f"another tool's mesh: {chosen} is not there (its disk unplugged?): left out"
    given = said["squares"]
    line = f"another tool's mesh in {chosen}: {given} square{'' if given == 1 else 's'} given"
    if unused == "behind":
        line += ", all behind Live's mesh"
    elif unused == "above":
        line += ", folders higher in the list have them all"
    elif unused == "no_mesh":
        line += "; no mesh Live can use"
    else:
        line += f"; uses {', '.join(said['meshes'])}"
        if said["overlays"]:
            line += f"; roads, forests and buildings: {', '.join(said['overlays'])}"
        else:
            line += "; no roads, forests or buildings taken from it"
    if said["refused"]:
        line += "; left aside: " + ", ".join(f"{r['name']} ({r['why']})" for r in said["refused"])
    if said["front"]:
        line += "; in front of Live: " + ", ".join(said["front"])
    return line


def own_ground(
    xp_dir: Path, pack_dir: Path, options: Options, log: Log
) -> dict[tuple[int, int], str]:
    """Live's line in X-Plane's list of sceneries (:func:`orthostudio.live.scenery.list_live`:
    checked where it is listed, never moved), and the squares whose ground X-Plane takes from the
    packs listed above it then (``{(lat, lon): pack}``), wherever they lie. At a start, and again
    between two flights when that list changed (:func:`follow`). A mesh of them without its photos
    is said apart: X-Plane stops on it (``covered.without_photos``)."""
    from orthostudio.live.covered import covered_squares, without_photos

    list_live(xp_dir, pack_dir, options.own_tiles, log=log)
    covered = covered_squares(xp_dir, LINK_NAME)
    squares = Counter(covered.values())  # each pack's squares
    meshes = without_photos(xp_dir, LINK_NAME, set(squares))
    packs = sorted(pack for pack in squares if pack not in meshes)
    if packs:
        log(
            f"your own scenery covers {sum(squares[p] for p in packs)} squares "
            f"({', '.join(packs[:3])}"
            + (f" and {len(packs) - 3} more" if len(packs) > 3 else "")
            + "): X-Plane shows it there, and Live downloads nothing there"
        )
    for mesh in sorted(meshes):
        log(
            f"{mesh}, checked above Live in X-Plane's list, covers {squares[mesh]} squares: a mesh "
            "without its photos. X-Plane stops on it: uncheck it there or move it out of Custom "
            "Scenery, and choose its folder in Live's Settings, under Mesh or Other meshes"
        )
    return covered


def own_ground_watch(
    prepared: Prepared, options: Options, streamer: Any, log: Log
) -> Callable[[], None]:
    """What the stream does between two flights: once X-Plane's list of sceneries changed (a tile
    built, taken out or put back in OrthoStudio XP), or the squares whose roads or lights others
    draw (:func:`_drawn_by_others`), and X-Plane is not running, the pilot's own
    squares are found again (:func:`own_ground`) and the streamer told, then Live's overlays and
    night lights made for them.

    A failure (a folder where Live's link goes, the list or an overlay held open by another
    program) never stops the stream: it is said once, with what the attempt said, and tried again
    :data:`BETWEEN_RETRY_S` later, or as soon as the list changes again, silent until it goes
    through. The streamer is told the squares found even where the overlays then fail: each
    square's overlay comes with its ground as it is made (:func:`_overlay_of`)."""
    from orthostudio.live.scenery import _ini

    ini = _ini(prepared.xplane)
    taken = [*prepared.chosen_overlays, *prepared.other_overlays]

    def stamp() -> int:
        try:
            return ini.stat().st_mtime_ns
        except OSError:
            return 0

    seen = [stamp()]
    # the list's stamp at the last failure, and when to try again
    failed: list[int | None] = [None]
    retry_at = [0.0]

    def rescan() -> None:
        now = stamp()
        if xplane_running():
            return
        # a tile's night added or removed leaves the list as it is
        others = _drawn_by_others(prepared.xplane, taken)
        if now == seen[0] and others == (prepared.drawn, prepared.tiles_lit):
            return
        again = now == failed[0]
        if again and time.monotonic() < retry_at[0]:
            return
        what_changed = "What your tiles bring" if now == seen[0] else "X-Plane's list of sceneries"
        said: list[str] = [f"{what_changed} changed: your own sceneries are being looked for again"]
        step = "your own sceneries were not looked for again"
        try:
            covered = own_ground(prepared.xplane, prepared.pack, options, said.append)
            if covered != prepared.covered:
                streamer.set_covered(covered)
                prepared.covered = covered
                if not covered:
                    said.append(
                        "your own sceneries cover none of Live's squares now: Live draws them all"
                    )
            prepared.drawn, prepared.tiles_lit = _drawn_by_others(prepared.xplane, taken)
            step = "Live's roads, forests and buildings were not brought up to date"
            _overlays(
                prepared.xplane,
                prepared.pack,
                prepared.sources,
                covered,
                options.overlays,
                False,
                said.append,
                prepared.other_overlays,
                prepared.chosen_overlays,
            )
            step = "Live's night lights were not brought up to date"
            rule = _lights_rule(lambda: covered, lambda: prepared.tiles_lit, options.night)
            _lights(prepared.xplane, prepared.pack, rule, options.night, False, said.append)
        except (OsxpError, OSError) as exc:
            what = exc.message if isinstance(exc, OsxpError) else str(exc)
            seen[0], failed[0] = -1, stamp()  # tried again even if the list's earlier date returns
            retry_at[0] = time.monotonic() + BETWEEN_RETRY_S
            if not again:  # a failure said once, never at each attempt
                for line in said:
                    log(line)
                log(
                    f"{step} ({what}): the stream goes on, and it is tried again in "
                    f"{BETWEEN_RETRY_S:.0f} s, or as soon as the list changes again"
                )
            return
        failed[0] = None
        seen[0] = stamp()  # its own lines just written in it
        for line in said:
            log(line)

    return rescan


def overlay_dir() -> Path:
    """Live's overlay pack (orthostudio.live.overlays), beside its pack in Live's folder."""
    return live_root() / "overlays"


def _overlays(
    xp_dir: Path,
    pack_dir: Path,
    sources: Sequence[Path],
    covered: dict,
    setting: str,
    running: bool,
    log: Log,
    others: Sequence[Path] = (),
    first: Sequence[Path] = (),
) -> None:
    """The roads, forests and buildings of Live's squares where nothing else draws them, in a pack
    of their own listed above the ortho, each square's coming with its ground as it is made
    (``Names.make``): the pack listed while they are on, X-Plane reading those that come; out of
    X-Plane when they are off. Made again only while X-Plane is not running: it reads the overlays
    it has loaded."""
    from orthostudio.live import overlays

    folder = overlay_dir()
    if running:  # the pack stays as X-Plane found it
        return
    overlays.build(
        xp_dir, pack_dir, folder, sources, live_root(), covered, setting, log, others, first
    )
    if setting != "off":
        # right above Live's pack, wherever "Live everywhere" put it, and back there at each start:
        # listed under it, X-Plane read none of them (2026-10-26)
        install_link(
            xp_dir, folder, OVERLAY_LINK_NAME, log=log, kind="overlay", above=LINK_NAME, again=True
        )
    elif is_installed(xp_dir, OVERLAY_LINK_NAME) or is_folder_link(
        xp_dir / "Custom Scenery" / OVERLAY_LINK_NAME
    ):
        uninstall_link(xp_dir, OVERLAY_LINK_NAME, log=log)


def lights_dir() -> Path:
    """Live's lights pack (orthostudio.live.lights), beside its pack in Live's folder."""
    return live_root() / "lights"


def _drawn_by_others(xplane: Path, taken: Sequence[Path]) -> tuple[set, set]:
    """The squares whose roads another pack than Live's draws (``overlays.other_overlays``), and
    those lit by the pilot's own tiles (``lights.tiles_lit``)."""
    from orthostudio.live import lights, overlays

    return set(overlays.other_overlays(xplane, taken)), lights.tiles_lit(xplane)


def _lights_rule(
    covered: Callable[[], Any], tiles: Callable[[], Any], on: bool
) -> Callable[[tuple[int, int]], tuple[Path | None, Path] | None]:
    """A square's lights (its source in its night file, None until it comes, and its place in
    Live's lights pack) by the one rule of a start and of a square made in flight
    (``overlays.gives``): None with the night lights off, where the pilot's own tile gives the
    ground (``covered``) or the tiles' lights pack lights the square (``tiles``), both read at
    each call because they change between two flights."""
    from orthostudio.live import lights, overlays
    from orthostudio.live.nightwork import night_files

    if not on:
        return lambda square: None
    files, folder = night_files(live_root()), lights_dir()

    def lit(square: tuple[int, int]) -> tuple[Path | None, Path] | None:
        if not overlays.gives(square, covered(), tiles()):
            return None
        return lights.source(files, square), lights.place_of(folder, square)

    return lit


def _lights(
    xp_dir: Path,
    pack_dir: Path,
    lit: Callable[[tuple[int, int]], tuple[Path | None, Path] | None],
    on: bool,
    running: bool,
    log: Log,
) -> None:
    """The night lights of Live's squares in a pack of their own listed right under the airports,
    each square's placed as it is made near night (``Names.make``), out of X-Plane with the night
    lights off. Made again only while X-Plane is not running: it reads the lights it has
    loaded."""
    from orthostudio.live import lights, overlays

    if running:
        return
    folder = lights_dir()
    wanted = lights.wanted_of(overlays.squares_of(pack_dir), lit) if on else {}
    _, gone = lights.lay(folder, wanted, place=False)
    if gone:
        log(f"night lights: {gone} squares' taken away since the last start")
    if on:
        lights.objects_in(folder)  # its squares' lights placed in flight name them
        install_link(xp_dir, folder, LIGHTS_LINK_NAME, log=log, kind="lights", again=True)
    elif is_installed(xp_dir, LIGHTS_LINK_NAME) or is_folder_link(
        xp_dir / "Custom Scenery" / LIGHTS_LINK_NAME
    ):
        uninstall_link(xp_dir, LIGHTS_LINK_NAME, log=log)


def follow(
    prepared: Prepared,
    options: Options,
    log: Log,
    *,
    should_stop: Callable[[], bool] = lambda: False,
    report: Callable[[dict], None] | None = None,
    stop_hint: str = "Ctrl-C here to stop",
    language: Callable[[], str] | None = None,
    attach: Callable[[Any], None] | None = None,
    departure: Callable[[], tuple[float, float, str] | None] | None = None,
    jump: Callable[[], tuple[str, object] | None] | None = None,
    standby: Callable[[], bool | None] | None = None,
) -> None:
    """Follow X-Plane and keep the textures ahead of the aircraft built, until ``should_stop``
    (or Ctrl-C). The pack stays installed: :func:`finish` takes it out. ``language``: the Live
    window's, asked each time the plugin is answered (``options.language`` by default).
    ``attach``: told of the streamer once it runs, and of None once it stops (the window's map
    reads what it builds from its memory). ``departure``: a start the window asks to prepare
    before X-Plane loads it (``streamer.run``); ``jump``: a jump it asks
    (``orthostudio.live.jump``), taken once; ``standby``: its Pause or Resume, taken once
    (``Streamer.begin_standby``)."""
    from orthostudio.live import aoregions, machine
    from orthostudio.live.cache import ChunkCache
    from orthostudio.live.downloader import DownloadProcess
    from orthostudio.live.providers import cache_key
    from orthostudio.live.region import night_on
    from orthostudio.live.streamer import DATAREFS, Streamer, run
    from orthostudio.live.xpudp import XPlaneUDP

    clock = prepared.clock
    computer = machine.share(options.workers)
    for line in computer.notes(options.max_zoom, options.max_zoom_airports):
        log(line)
    clock.done("computer")
    season_for = None
    if options.season == "auto":
        from orthostudio.live.look import SEASONS
        from orthostudio.live.pack import load_built

        season_for = _season_for(prepared.xplane)
        built_in = load_built(prepared.pack).get("season")
        if prepared.fix is None and built_in in SEASONS:
            # no start yet: the textures built keep their season until a flight's date says
            # another (a guess from the date saved last threw them away, then built them again)
            season, why = built_in, "the textures built, until a flight's date"
        else:
            saved = read_flight_time(_freeflight(prepared.xplane))
            lat = prepared.fix.lat if prepared.fix is not None else (saved and saved[1])
            season, why = season_for(lat if lat is not None else 45.0)
    else:
        season, why = options.season, "chosen in Live's settings"
    log(f"season: {season} ({why})")
    clock.done("season")
    try:
        port = options.port or xplane_port(prepared.xplane)
        log(f"X-Plane's UDP port: {port}")
        xp = XPlaneUDP([d for _, d in DATAREFS], port=port)
        try:
            path = default_cache_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            cache = ChunkCache(path)
            clock.done("photos")
            try:
                streamer = Streamer(
                    prepared.pack,
                    cache,
                    lambda on_piece: DownloadProcess(options.provider, on_piece, log=log),
                    options.max_zoom,
                    options.max_zoom_airports,
                    options.margin,
                    computer.encoders,  # --workers, 61 at most on Windows
                    xplane=xp,
                    screen=xplane_screen(prepared.xplane),
                    provider=cache_key(options.provider),
                    disk_budget=int(options.disk_budget_gb * 1e9),
                    cache_budget=int(options.cache_budget_gb * 1e9),
                    reach_km=options.camera_reach_km,
                    log=log,
                    covered=prepared.covered,
                    simbrief_user=options.simbrief_user,
                    airports=prepared.airports,
                    # no need when airports use the ground's zoom
                    airports_follow=options.airports == "flight" and prepared.airports.remake,
                    tint_8192=options.tint_8192,
                    looks=options.looks,
                    season=season,
                    flight_encodes=computer.flight_encodes,
                    sharp_builds=computer.sharp_builds,
                    overlay_of=_overlay_of(prepared, options),
                    lights_of=_lights_rule(
                        lambda: prepared.covered, lambda: prepared.tiles_lit, options.night
                    ),
                    installed_here=_installed_here,
                    region_lists=aoregions.lists_dir(live_root()),
                    # as the pack's terrain files name them, made only when the settings say so:
                    # turned off while X-Plane ran, those made before were neither counted nor
                    # followed (the review of 2026-11-11)
                    night=_night_work(prepared, log, options.night_light, options.night)
                    if night_on(prepared.pack)
                    else None,
                    xplane_squares=lambda: _xplane_squares(prepared.xplane),
                )
                clock.done("textures")
                if streamer.region_note:
                    log(streamer.region_note)
                log(
                    f"streaming into {prepared.pack} ({len(streamer.index)} textures): "
                    f"start X-Plane, {stop_hint}"
                )
                log(f"  {clock.line()}")
                if options.tint_8192:
                    log("test: the 8192 px textures are built pink, where X-Plane shows them")
                if attach is not None:
                    attach(streamer)
                rescan = own_ground_watch(prepared, options, streamer, log)
                # a new location chosen in flight loads no aircraft, which the plugin would hold:
                # Live pauses X-Plane itself then (orthostudio.live.pause)
                pauser = None
                if prepared.gate is not None:
                    from orthostudio.live.pause import Pauser
                    from orthostudio.live.scenery import xplane_pid

                    pauser = Pauser(prepared.gate.prefs, xplane_pid, log)
                    pauser.start()
                try:
                    run(
                        streamer,
                        xp,
                        prepared.fix,
                        should_stop=should_stop,
                        gate=prepared.gate,
                        start_name=options.start,
                        log=log,
                        report=report,
                        language=language or (lambda: options.language),
                        departure=departure or (lambda: None),
                        season_for=season_for,
                        between=rescan,
                        pauser=pauser,
                        jump=jump or (lambda: None),
                        standby=standby or (lambda: None),
                    )
                finally:
                    if pauser is not None:
                        pauser.stop()  # X-Plane never left paused by a Live that stops
            finally:
                if attach is not None:
                    attach(None)
                cache.close()
        finally:
            xp.close()
    finally:
        if prepared.gate is not None:
            prepared.gate.close()


def _xplane_squares(xplane: Path) -> frozenset[tuple[int, int]]:
    """The squares X-Plane has scenery of on this computer, its Global Scenery's and its demo
    areas' (``xpsquares.scenery_squares``): what it shows where Live lays nothing, as while Live
    is paused (``Streamer._bare_near``)."""
    from orthostudio.install.xplane import global_scenery_dir
    from orthostudio.live.xpsquares import scenery_squares

    return scenery_squares(global_scenery_dir(xplane))


def _installed_here(region: str, square: tuple[int, int]) -> bool:
    """Whether ``square`` of a region of Live's own mesh is on the disk (its marker), for the
    notice over a square no mesh gives (``Streamer.notice_at``)."""
    from orthostudio.live import meshstore
    from orthostudio.live.geo import tile_name

    return tile_name(*square) in meshstore.squares_of(meshstore.mesh_dir(live_root(), region))


def _overlay_of(prepared: Prepared, options: Options) -> Callable[[tuple[int, int]], Any]:
    """Where a square made in flight has its overlay put, with its ground (its source, its place
    in Live's overlay pack), by the rules of a start (``overlays.gives``,
    ``overlays.overlay_source``: Live's overlay store first, where Live's own regions keep their
    squares' overlays, then AutoOrtho's and the other meshes'): None with them switched off,
    where the pilot's own tile gives the ground or another overlay pack draws its roads, or where
    none has one."""
    from orthostudio.live import overlays
    from orthostudio.live.geo import dsf_rel_path

    if options.overlays == "off":
        return lambda square: None
    folders = overlays.overlay_folders(
        prepared.xplane,
        prepared.sources,
        live_root(),
        prepared.other_overlays,
        prepared.chosen_overlays,
    )

    def overlay_of(square: tuple[int, int]) -> tuple[Path, Path] | None:
        if not overlays.gives(square, prepared.covered, prepared.drawn):
            return None
        src = overlays.overlay_source(square, folders)
        return None if src is None else (src, overlay_dir() / dsf_rel_path(*square))

    return overlay_of


def _night_work(prepared: Prepared, log: Log, light: str = "normal", lights: bool = True):
    """The night textures of Live's textures (orthostudio.live.nightwork): X-Plane's roads from
    its Global Scenery, else from the overlays of Live's regions, and each square's night file,
    else the grids of each region's night folder, else Live's; their lights as bright as
    ``light`` says; none made without ``lights``, those there counted and followed."""
    from orthostudio.live import aoregions
    from orthostudio.live.meshstore import OVERLAYS
    from orthostudio.live.night import GAIN, LIGHTS
    from orthostudio.live.nightwork import NightFiles, NightWork, grid_dirs

    return NightWork(
        prepared.pack,
        prepared.xplane / "Global Scenery" / "X-Plane 12 Global Scenery",
        aoregions.regions_dir(live_root()) / OVERLAYS,
        grid_dirs(prepared.sources),
        log=log,
        prefs=_freeflight(prepared.xplane),
        gain=LIGHTS.get(light, GAIN),
        lights=lights,
        files=NightFiles(live_root(), log),
    )


def _freeflight(xplane: Path) -> Path:
    return xplane / "Output" / "preferences" / "Freeflight.prf"


def _season_for(xplane: Path) -> Callable[..., tuple[str, str]]:
    """The season of a start at a latitude, and why, for the log: from ``day``, the flight's date
    the plugin gives as X-Plane loads it, else the date of the flight X-Plane saved last
    (``gate.read_flight_time``: the one it starts, read at the click), today's when none is
    saved."""
    import datetime

    from orthostudio.live.look import season_on, today

    prefs = _freeflight(xplane)

    def season_for(lat: float, day: int | None = None) -> tuple[str, str]:
        whose = "the flight's date in X-Plane"
        if day is None:
            saved = read_flight_time(prefs)
            day, whose = (today(), "today") if saved is None else (saved[0], "X-Plane's date")
        date = datetime.date(datetime.date.today().year, 1, 1) + datetime.timedelta(days=day - 1)
        return season_on(day, lat), f"{whose}, {date.day} {date:%b}, at {lat:.1f}°"

    return season_for


def uninstall(xplane: Path, log: Log) -> None:
    """Live out of X-Plane, at a stop and from the window: its lines unchecked where they are, their
    links kept (:func:`orthostudio.live.scenery.unlist_live`), so that X-Plane keeps the place the
    pilot gave them. The plugin stays, idle without Live: at X-Plane's start it takes Live's links
    out only when Live's line is checked or gone (``take_out_if_alone``). The pack itself stays."""
    unlist_live(xplane, log=log)


def remove(xplane: Path, log: Log) -> None:
    """Live out of X-Plane for good (the app uninstalled, ``python -m orthostudio.live
    uninstall``): its lines and links, and its plugin. The pack itself stays."""
    from orthostudio.live import plugin

    for name in LINK_NAMES:
        uninstall_link(xplane, name, log=log)
    if plugin.installed(xplane) and not plugin.uninstall(xplane):
        log("the OrthoStudio XP Live plugin stays in X-Plane: Windows still holds its file")


def finish(
    xplane: Path, log: Log, *, hint: str, give_up: Callable[[], bool] = lambda: False
) -> bool:
    """Live out of X-Plane once it has quit (:func:`uninstall`): it reads its textures through the
    link. False, Live's line left checked, when ``give_up`` says so first (``hint`` says how)."""
    if xplane_running():
        log(
            "X-Plane is still running and reads its textures from the pack: it stays until "
            f"X-Plane quits ({hint})"
        )
        while xplane_running():
            if give_up():
                return False
            time.sleep(WAIT_FOR_XPLANE_S)
    uninstall(xplane, log)
    return True
