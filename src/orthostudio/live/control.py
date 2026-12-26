# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The Live window's stream: started and stopped from its page, run in a thread of its own.

It runs what ``python -m orthostudio.live stream`` runs (:mod:`orthostudio.live.session`), and
keeps for the page what the terminal would have shown: the state, the figures of the last second
(:func:`orthostudio.live.streamer.progress_report`), and the log.

The states:

- ``idle``: nothing streams;
- ``starting``: the checks, the region set up (installed, updated or changed: once each), on
  Windows the night textures made before compressed (once), the pack and the plugin put in
  X-Plane;
- ``streaming``: following X-Plane;
- ``stopping``: asked to stop, the builder finishing its textures;
- ``leaving``: stopped while X-Plane still runs; it reads its textures from the pack, whose line
  is unchecked once X-Plane quits, unless the user leaves it installed;
- ``deleting``: the built textures, the downloaded imagery or both being forgotten, nothing
  streaming.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NamedTuple

from orthostudio.decals import DECALS
from orthostudio.errors import OsxpError
from orthostudio.install.xplane import other_xplane_dirs
from orthostudio.live import aoregions, meshstore, osxpregions, session, supported
from orthostudio.live.evict import usage
from orthostudio.live.meshmap import REGION_NAMES, squares_of
from orthostudio.live.pack import (
    LINK_NAME,
    copies_in,
    default_live_root,
    default_pack_dir,
    folder_problem,
    live_root,
    load_built,
)
from orthostudio.live.region import drop_dsfs_of, file_tops, night_block, night_on
from orthostudio.live.scenery import (
    Meshes,
    OtherMeshes,
    autoortho_mounted,
    autoortho_scenery,
    chosen_unused,
    default_meshes,
    is_installed,
    launch_xplane,
    named_xplane,
    ortho_streamers,
    osxp_regions,
    other_mesh_found,
    other_mesh_front,
    other_mesh_said,
    save_named_xplane,
    xplane_running,
    xplane_texture_quality,
)
from orthostudio.live.settings import (
    LiveSettings,
    SettingsFileError,
    load_settings,
    save_language,
    saved_with,
)
from orthostudio.textures.ter import ROUGHNESS_STEPS

API = 3  # the page's /api/live answers, as the page reads them
CHECKS_S = 3.0  # the checks are looked at again this often: pgrep and disks, not every second
LISTS_S = 600.0  # the host's entry of Live's own mesh, and its regions' lists, read this often
OWN_S = 30.0  # the user's own tiles looked for again this often, or when X-Plane's list changes
DOWNLOAD_STOP_S = 30.0  # a download told to stop is waited this long at most (squares under way)
LOG_LINES = 2000
IDLE, STARTING, STREAMING = "idle", "starting", "streaming"
STOPPING, LEAVING, DELETING = "stopping", "leaving", "deleting"
SUGGEST_S = 300.0  # the departure of the pilot's last SimBrief plan, asked at most this often
FRESH_S = 30.0  # as often, while the window looks for a new plan (the pilot back from simbrief.com)
NOW_S = 5.0  # as often, asked by the button of the window's plan line: at once, but no faster


class Refusal(NamedTuple):
    """A departure the window's "Prepare" cannot take: why ("empty", "unknown" or "busy") and what
    to say."""

    why: str
    what: str


class Queued(NamedTuple):
    """A region's Install or Update in the window's queue: a turn of its own, told apart from a
    later click on the same region (``LiveControl._start``)."""

    region: str


def resolve_departure(text: str) -> tuple[float, float]:
    """Where a departure the window asks to prepare is: an airport X-Plane knows (its ICAO code),
    or "lat,lon". Raises ValueError, saying why, where there is none."""
    from orthostudio.live.route import Route

    try:
        return Route.resolve(session.xplane_dir(None), [text]).points[0]
    except (SystemExit, session.RefusedError) as e:
        raise ValueError(str(e)) from e


LEAVE_HINT = "Leave it installed, in the window, to stop waiting"
STOP_HINT = "Stop in the window to end"


SOURCE_ENV = "OSXP_LIVE_SOURCE"
"""The region a test flight's Live streams onto, as ``stream --source`` names it: a cold run of the
app (``tools/live/flights/fly.py --streamer app --cold``), whose folder of its own holds no region
(a Shadow PC without AutoOrtho, 2026-10-04). Set for the app's process by the test flights alone."""


def stream_meshes(xp: Path) -> Meshes:
    """The meshes the stream lays its photos on: a test flight's region (SOURCE_ENV), else those
    installed (:func:`default_meshes`). The checks read the same."""
    named = os.environ.get(SOURCE_ENV)
    return Meshes([Path(named)], {}) if named else default_meshes(xp)


def options_for(settings: LiveSettings) -> session.Options:
    named = os.environ.get(SOURCE_ENV)
    return session.Options(
        source=Path(named) if named else None,
        provider=settings.provider,
        disk_budget_gb=settings.textures_gb,  # Live's one disk space, shared
        cache_budget_gb=settings.imagery_gb,
        max_zoom=settings.max_zoom,
        max_zoom_airports=settings.max_zoom_airports,
        airports=settings.airports,
        simbrief_user=settings.simbrief_user,
        overlays=settings.overlays,
        language=settings.language,
        tint_8192=settings.tint_8192,
        season=settings.season,
        looks=settings.seasons.looks(),
        decal=settings.decal,
        ground_roughness=settings.ground_roughness,
        own_tiles=settings.own_tiles,
        night=settings.night,
        night_light=settings.night_light,
        rivers_fade=settings.rivers_fade,
    )


def _osxp_simbrief() -> str | None:
    try:
        from orthostudio.config.store import load_settings as osxp_settings

        return (osxp_settings().essential.simbrief_user or "").strip() or None
    except Exception:  # OrthoStudio XP's settings unreadable: nothing to offer
        return None


OwnTiles = dict[tuple[int, int], tuple[str, str]]
_own: tuple[float, tuple[str, float, str], OwnTiles] = (0.0, ("", -1.0, ""), {})


def own_tiles(xp: Path, choice: str = "first") -> OwnTiles:
    """``{(lat, lon): (pack, kind)}``: the squares X-Plane takes from the user's own scenery (a
    tile OrthoStudio XP built, one imported from Ortho4XP, another ortho, a mesh without its
    photos), Live stopped or not (:func:`orthostudio.live.covered.own_squares`, ``choice`` the
    setting own_tiles), each pack with its kind: "mesh" for a mesh without its photos
    (``covered.without_photos``: X-Plane stops on it), else who made it (:func:`made_by`). Looked
    for again when X-Plane's list of packs or the choice changes, else every OWN_S: about 0.1 s
    each time, where the checks are every 3 s."""
    global _own
    from orthostudio.live.covered import own_squares, without_photos
    from orthostudio.live.scenery import _ini

    try:
        seen = (str(xp), _ini(xp).stat().st_mtime, choice)
    except OSError:
        return {}
    at, was, got = _own
    if was == seen and time.monotonic() - at < OWN_S:
        return got
    try:
        squares = own_squares(xp, LINK_NAME, choice)
        meshes = without_photos(xp, LINK_NAME, set(squares.values()), choice)
    except OSError:
        squares, meshes = {}, frozenset()
    got = {
        square: (pack, "mesh" if pack in meshes else made_by(pack))
        for square, pack in squares.items()
    }
    _own = (time.monotonic(), seen, got)
    return got


def made_by(pack: str) -> str:
    """Who made a pack of the user's: "osxp" (a tile OrthoStudio XP built), "ortho4xp" (one
    imported from Ortho4XP), "other" (another scenery's ground)."""
    from orthostudio.install.scenery_packs import IMPORTED_PACK_PREFIX, ORTHO_PREFIX

    if pack.startswith(ORTHO_PREFIX):
        return "osxp"
    return "ortho4xp" if pack.startswith(IMPORTED_PACK_PREFIX) else "other"


def _same_folder(one: str, other: str | None) -> bool:
    try:
        return other is not None and os.path.samefile(one, other)
    except OSError:  # one of them gone: not the same as far as anyone can tell
        return False


def _textures_bytes(pack: Path) -> int:
    """The disk of the textures built, Live stopped: as the streamer counts it, from its record
    (evict.usage), the night textures, the 8192 px copies and the water photos with them, and the
    squares of X-Plane's mesh made on this computer (``xpsquares.disk_bytes``)."""
    from orthostudio.live import xpsquares

    meta = load_built(pack)
    lit = meta.get("lit")
    lit = lit if isinstance(lit, dict) and night_on(pack) else {}  # lights off: their files gone
    water = meta.get("water")
    water = water if isinstance(water, dict) else {}
    textures = meta.get("textures", {})
    built = usage(textures, file_tops(pack), lit, copies_in(meta), water, night_block(pack))
    return built + xpsquares.disk_bytes(live_root())


def region_id(folder_name: str) -> str:
    """A region as the window names it: Live's and AutoOrtho's by their region ("eur" for
    z_osxp_eur and z_ao_eur), X-Plane's own mesh made here "xplane", another tool's mesh by its
    folder's name."""
    from orthostudio.live.xpsquares import MESH

    return "xplane" if folder_name == MESH else re.sub(r"^z_(?:ao|osxp)_", "", folder_name)


def gather_checks() -> dict[str, Any]:
    """What streaming needs, as the page lists it."""
    from orthostudio.live import machine, plugin, xpsquares

    cores, ram_gb = machine.machine()
    out: dict[str, Any] = {
        # this computer, and the memory ZL17 and ZL19 want: the page warns below it
        "machine": {"cores": cores, "ram_gb": round(ram_gb), "sharp_ram_gb": machine.SHARP_RAM_GB},
        "supported": supported(),
        "xplane": None,
        "xplane_problem": None,
        "xplane_running": xplane_running(),
        "xplane_quality": None,  # its texture quality, 0 to 4: the page says what High costs
        "mesh": None,
        "mesh_found": False,
        "region_ready": False,
        "autoortho_mounted": False,
        "ortho_streamers": [],  # the other programs streaming ortho that run (XPME, AutoOrtho)
        "installed": False,
        "plugin": plugin.availability(),
        "folder": str(live_root()),
        "folder_default": str(default_live_root()),
        # the folders of other tools' meshes chosen in the Settings, what Live takes there and not
        "other_meshes": None,  # said below with X-Plane's folder, once it is found
        "chosen_mesh": None,  # another tool's mesh chosen as the ground: what Live takes there
        "folder_problem": None,
        "textures_bytes": _textures_bytes(default_pack_dir()),
        # the SimBrief name OrthoStudio XP has, which the window offers to take: never asked of
        # simbrief.com unless the pilot takes it into Live's settings
        "osxp_simbrief": _osxp_simbrief(),
        "imagery_bytes": session.imagery_bytes(),
        # how much X-Plane's scenery covers on this computer, which its own mesh needs
        "xplane_scenery": None,  # said below with X-Plane's folder, once it is found
    }
    try:
        xp = session.xplane_dir(None)
    except session.RefusedError as e:
        out["xplane_problem"] = str(e)
        out["other_meshes"] = _other_meshes_said(None)
        out["chosen_mesh"] = _chosen_said(None)
        out["folder_problem"] = folder_problem(live_root(), None)
        return out
    out["folder_problem"] = folder_problem(live_root(), xp)
    meshes = stream_meshes(xp)
    sources = meshes.sources
    out["other_meshes"] = _other_meshes_said(xp)
    out["chosen_mesh"] = _chosen_said(xp)
    out.update(
        xplane=str(xp),
        xplane_quality=xplane_texture_quality(xp),
        # the regions installed, by name, or where they would be
        mesh=", ".join(s.name for s in sources) if sources else str(autoortho_scenery(xp)),
        # by region (region_id), once each: Live's Europe and AutoOrtho's both said "Europe,
        # Europe"
        mesh_regions=list(dict.fromkeys(region_id(s.name) for s in sources)),
        mesh_found=bool(sources),
        region_ready=session.region_ready(default_pack_dir(), meshes),
        autoortho_mounted=autoortho_mounted(xp),
        ortho_streamers=ortho_streamers(xp),
        installed=is_installed(xp, LINK_NAME),
        xplane_scenery=xpsquares.scenery_cover(xp),
        # the squares X-Plane takes from the user's own tiles: Live downloads nothing there
        own_tiles=[
            [lat, lon, pack, kind]
            for (lat, lon), (pack, kind) in sorted(own_tiles(xp, load_settings().own_tiles).items())
        ],
    )
    return out


def _other_meshes_said(xp: Path | None) -> dict[str, Any] | None:
    """The folders of other tools' meshes as the Settings list them, top first, each as
    :func:`other_mesh_said` says it, with whether its meshes wait for Live's next start (not in
    the pack yet); how many of the squares put in front of Live no folder there gives
    (``front_unseen``), which a folder not there may have given: its Remove leaves them in front.
    None without a folder. One of them left checked above Live in X-Plane's list is one of the
    user's own tiles of the kind "mesh" (:func:`own_tiles`)."""
    found = other_mesh_found(xp, live_root(), pack=default_pack_dir())
    if not found.folders:
        return None
    in_pack = set(session._recorded_sources(default_pack_dir()))
    folders = [
        {
            **other_mesh_said(one, found),
            "next_start": any(str(p) not in in_pack for p in one.found.meshes),
        }
        for one in found.folders
    ]
    return {
        "folders": folders,
        "front_unseen": len(other_mesh_front(load_settings()).difference(found.front)),
    }


def _chosen_said(xp: Path | None) -> dict[str, Any] | None:
    """Another tool's mesh chosen as the ground, as the Settings say it under its choice, every
    fact decided here: its folder, how many squares its ground has, its roads by name, and why it
    gives nothing (``unused``, :func:`chosen_unused`), on which a start refuses it; None on Live's
    or X-Plane's mesh."""
    one = other_mesh_found(xp, live_root(), pack=default_pack_dir()).chosen
    if one is None:
        return None
    return {
        "folder": str(one.folder),
        "squares": len(one.found.ground),
        "overlays": [p.name for p in one.found.overlays],
        "unused": chosen_unused(one),
    }


def our_regions(root: Path, lists: dict | None = None) -> list[dict[str, Any]]:
    """Live's own mesh as the page lists it: each region on the disk (``regions/z_osxp_<id>``, a
    folder or a link to one on another disk) with how many squares it holds and their size, as its
    list gives it (``meshstore.size_of``), else as its marker holds it (a region a released Live
    installed, its list not read yet)."""
    out = []
    for folder in osxp_regions(root):
        region = folder.name.removeprefix("z_osxp_")
        listed = (lists or {}).get(region)
        marker = meshstore.read_marker(folder)
        out.append(
            {
                "id": region,
                # None for a region a released Live installed, read by square at the next start
                "squares": None if meshstore.unread(marker) else len(marker.get("squares") or {}),
                "size": meshstore.size_of(folder, listed) if listed else _size_of(folder),
                "elsewhere": folder.is_symlink(),
                # where it really is: the folder holding it, the link's target's for one elsewhere
                "folder": str(folder.resolve().parent),
            }
        )
    return out


def _takes(settings: LiveSettings) -> tuple[str, ...]:
    """What a download of a region takes as the Settings say: its mesh, its overlays (X-Plane's
    roads, forests and buildings), its river masks (soft banks)."""
    return meshstore.wanted_kinds(settings.overlays != "off", settings.rivers_fade)


def mesh_lists(root: Path) -> tuple[meshstore.Host, dict[str, dict]]:
    """The host's entry of Live's own mesh and each region's list (``meshstore``), read for the
    page, the copies kept standing in; none of the lists for a Live older than the host's format
    asks (``Host.too_old``). Raises ``meshstore.HostError``."""
    url, token = osxpregions.shipped_host()
    if not url:
        raise meshstore.HostError("this build of Live carries no address for its mesh")
    with meshstore.client(token) as c:
        host = meshstore.read_host(root, c, url)
        if host.too_old():
            return host, {}
        return host, {r: meshstore.region_list(root, host, r, c, url) for r in host.lists}


def _size_of(folder: Path) -> int | None:
    """A region's size on the disk as its marker holds it; None without."""
    try:
        marker = json.loads((folder / aoregions.MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    size = marker.get("size") if isinstance(marker, dict) else None
    return size if isinstance(size, int) else None


def _join(thread: threading.Thread, timeout: float) -> None:
    """``thread.join(timeout)``, a thread not started yet waited for first."""
    end = time.monotonic() + timeout
    while thread.ident is None and time.monotonic() < end:
        time.sleep(0.01)
    if thread.ident is not None:
        thread.join(max(0.0, end - time.monotonic()))


class LiveControl:
    """One stream at a time, for the page. The session's steps and the checks can be replaced, for
    the tests."""

    def __init__(
        self,
        *,
        prepare: Callable[..., session.Prepared] = session.prepare,
        follow: Callable[..., None] = session.follow,
        finish: Callable[..., bool] = session.finish,
        uninstall: Callable[..., None] = session.uninstall,
        forget_textures: Callable[..., None] = session.forget_textures,
        forget_imagery: Callable[..., None] = session.forget_imagery,
        launch: Callable[..., None] = launch_xplane,
        checks: Callable[[], dict[str, Any]] = gather_checks,
        settings: Callable[[], LiveSettings] = load_settings,
        echo: Callable[[str], None] = print,
        lists: Callable[[Path], tuple[Any, dict]] | None = None,
        download: Callable[..., Any] | None = None,
        log_file: Path | None = None,
        resolve: Callable[[str], tuple[float, float]] = resolve_departure,
        simbrief: Callable[[str], tuple[Any, str]] | None = None,
    ) -> None:
        self._prepare = prepare
        self._follow = follow
        self._finish = finish
        self._uninstall = uninstall
        self._forget_textures = forget_textures
        self._forget_imagery = forget_imagery
        self._launch = launch
        self._checks = checks
        self._settings = settings
        self._echo = echo
        self._starting_with: session.Options | None = None  # the start under way's
        self._started_mesh = "live"  # the mesh setting the stream's start read (mesh())
        self.log_file = log_file  # where the log is kept as a file too (orthostudio.live.logfile)
        self._lock = threading.Lock()
        self._state = IDLE
        self._error: str | None = None
        self._report: dict | None = None
        self._lines: deque[tuple[int, str]] = deque(maxlen=LOG_LINES)
        self._seq = 0
        self._stop = threading.Event()
        self._leave = threading.Event()
        # why this window goes: "build", the welcome page's answer, for OrthoStudio XP's window;
        # "quit", the app being updated or removed (:meth:`quit`)
        self.leaving_for: str | None = None
        # the window's Quit, answered yes: it goes once the stream is out (:meth:`close`)
        self.closing = False
        # shown in the app's frame (orthostudio.live.frame): its page stays when the welcome's
        # answer is building, the frame showing OrthoStudio XP's part beside it
        self.in_frame = False
        # Live to be started as the app opens (``LiveSettings.auto_start_live``), until the page
        # takes it (:meth:`take_auto_start_live`)
        self.auto_start_live = False
        self._thread: threading.Thread | None = None
        self._checked: tuple[float, dict[str, Any] | None] = (0.0, None)
        self._checks_lock = threading.Lock()
        self._checks_stale = False  # set by checks_changed, until the checks are made again
        # Live's own mesh: the host's entry and its regions' lists, read in the background; the
        # downloads' one place (_download_thread), held by one region at a time, the others waiting
        # in the queue
        self._lists_of = lists or mesh_lists
        self._download_of = download or meshstore.Download
        self._host: Any = None
        self._lists: dict[str, dict] | None = None
        self._lists_error: str | None = None
        self._lists_at = 0.0
        self._lists_thread: threading.Thread | None = None
        self._rows: dict[str, tuple[tuple, dict, dict]] = {}  # each region's row, by what it reads
        self._download: Any = None
        self._download_thread: threading.Thread | None = None
        # the window's queue of regions to download (:meth:`download_region`): those waiting, and
        # the one taken from it whose download holds the place; and why each region's last
        # download failed, the one source the page reads (:meth:`_run_shown`, :meth:`_note_failed`),
        # cleared where the region is asked again: queued again (:meth:`download_region`), deleted
        # (:meth:`remove_region`), and at Live's start (:meth:`start`)
        self._queue: list[Queued] = []
        self._turn: Queued | None = None
        self._failed: dict[str, str] = {}
        # the window's "Prepare": a departure for the running stream, and SimBrief's suggestion
        self._resolve = resolve
        self._simbrief = simbrief
        self._departure: tuple[float, float, str] | None = None
        self._jump: tuple[str, object] | None = None  # the window's jump, for the running stream
        self._standby: bool | None = None  # the window's Pause (True) or Resume, for the stream
        self._suggested: tuple[float, str, dict[str, Any]] = (0.0, "", {})
        # the running streamer, for the map: what it has built, from its memory
        self.streamer: Any = None
        self._map_rows: tuple[int, list] = (-1, [])
        # the window's language, which the plugin's words in X-Plane follow while a stream runs
        try:
            self.language = self._settings().language
        except Exception:  # settings unreadable: the window says it elsewhere
            self.language = "en"

    # --- what the page reads -----------------------------------------------------------------

    @property
    def state(self) -> str:
        return self._state

    def log(self, text: str) -> None:
        """A line of the log: the page's, and the terminal's the window was opened from."""
        with self._lock:
            for line in text.splitlines() or [""]:
                self._seq += 1
                self._lines.append((self._seq, line))
        self._echo(text)

    def keep_region_lists_aside(self) -> threading.Thread:
        """As the window opens, in the background: the deletions of regions or stages a quit
        stopped taken up (``osxpregions.take_up_deletions``, once, before anything else), what a
        stop of a released Live's update left made right (``osxpregions.settle``),
        then each region read into its list where that list is missing or old
        (``session.keep_region_lists``), so that Start or Prepare reads lists only, or waits for
        the one being made."""

        def run() -> None:
            try:
                osxpregions.take_up_deletions(live_root())
                osxpregions.settle(live_root(), self.log, swap=False)
            except Exception as e:
                self.log(f"Live's regions could not be checked: {e}")
            xp = session.xplane_or_none()
            try:
                session.keep_region_lists(xp, self.log)
            except Exception as e:  # a start lists what is left
                self.log(f"the regions could not be read into their lists: {e}")

        thread = threading.Thread(target=run, name="live-region-lists", daemon=True)
        thread.start()
        return thread

    def checks(self, fresh: bool = False) -> dict[str, Any]:
        """Return the last checks, made again when they are old or ``fresh`` is asked. One thread
        makes them at a time, so that requests arriving together share the same ones."""
        with self._checks_lock:
            at, got = self._checked
            if fresh or self._checks_stale or got is None or time.monotonic() - at > CHECKS_S:
                # clear it first, so that a change made during the checks sets it again
                self._checks_stale = False
                got = self._checks()
                self._checked = (time.monotonic(), got)
            return got

    def status(self) -> dict[str, Any]:
        from orthostudio.fsutil import platform_name

        with self._lock:
            state, error, report, seq = self._state, self._error, self._report, self._seq
        return {
            "api": API,
            "state": state,
            "busy": self.busy(),  # a stream or a region's download: what quitting Live stops
            "auto_start_live": self.auto_start_live,  # the page to start Live
            "relayout": state == STARTING and self._starting(session.relayout_due),
            "nights": state == STARTING and self._starting(session.nights_due),
            "start_work": self._start_work() if state == STARTING else None,
            "error": error,
            "stream": report,
            "log_seq": seq,
            "log_file": None if self.log_file is None else str(self.log_file),
            "platform": platform_name(),  # mac, win or lin: what the file manager is called
            # what keeps Start back, a download of a region too (:meth:`start`)
            "checks": {**self.checks(), "downloading": self.downloading()},
            "settings": self._settings().model_dump(),
            "choices": self.choices(),
            "mesh": self.mesh(),
            "decals": list(DECALS),
            "roughness_steps": list(ROUGHNESS_STEPS),
            "regions": self.regions(),
        }

    def choices(self) -> dict[str, Any]:
        """The photo source, zooms and airport choice, named as in ``LiveSettings``: the ones Live
        was started with while it runs, else the saved ones."""
        options = self._starting_with  # still set after Live stops: ignored then
        if self._state in (IDLE, DELETING) or options is None:
            options = self._settings()
        return {
            "provider": options.provider,
            "max_zoom": options.max_zoom,
            "max_zoom_airports": options.max_zoom_airports,
            "airports": options.airports,
        }

    def mesh(self) -> str:
        """The ground under Live's photos as the window and its map show it, "live", "xplane" or
        "folder" (``LiveSettings.mesh``): while Live streams, the mesh its start took (a change of
        the setting waits for the next start), X-Plane's as its pack was set up, another tool's as
        its start read the setting (its meshes are regions of the pack as any other's); else as
        saved."""
        streamer = self.streamer
        if self._state == STREAMING and streamer is not None:
            if streamer.on_xplane_mesh:
                return "xplane"
            return "folder" if self._started_mesh == "folder" else "live"
        return self._settings().mesh

    def _starting(self, due: Callable[[session.Options], bool]) -> bool:
        """Whether the start under way does the work ``due`` reads from the pack each time asked
        (``session.relayout_due``, ``session.nights_due``): done, it says so at once."""
        options = self._starting_with
        if options is None:
            return False
        try:
            return due(options)
        except Exception:  # the pack unreadable this second: the start says the rest
            return False

    def _start_work(self) -> dict[str, Any] | None:
        """What the start under way does that takes long (``session.Options.work``), its regions
        by id ("eur"), as the window names them."""
        options = self._starting_with
        work = None if options is None else options.work.snapshot()
        if work is not None:
            work["regions"] = list(dict.fromkeys(region_id(name) for name in work["regions"]))
            work["region"] = region_id(work["region"])
        return work

    def log_after(self, after: int) -> dict[str, Any]:
        with self._lock:
            lines = [{"seq": s, "text": t} for s, t in self._lines if s > after]
            return {"lines": lines, "seq": self._seq}

    # --- what the page asks ------------------------------------------------------------------

    def start(self, *, departure: str | None = None) -> bool:
        """Start streaming, building round ``departure`` straight away where given (an airport's
        ICAO code, as ``--from``); False when a stream is already on its way (or on its way
        out). A region's download goes on meanwhile: it only adds files, its replacements waiting
        for a start with X-Plane not running (``meshstore``); the stream takes its squares from its
        next start, as a start sets the pack up from the regions on the disk."""
        settings = self._settings()
        options = options_for(settings)
        if departure:
            options.start = departure
        with self._lock:
            if self._state != IDLE:
                return False
            self._started_mesh = settings.mesh
            if self._download_thread is None:  # a download over ends with this start, and the
                self._download = None  # line of one stopped with it
            self._failed.clear()
            # with its options at once: the status never reads the start of before's work
            self._state, self._error, self._report = STARTING, None, None
            self._starting_with = options
            self._stop.clear()
            self._leave.clear()
            self._departure = self._standby = None
        self._thread = threading.Thread(
            target=self._run, args=(options,), name="live-stream", daemon=True
        )
        self._thread.start()
        return True

    def take_auto_start_live(self, go: bool) -> bool:
        """Start Live when the app opens and ``go`` permits it. Ask only once per run,
        even if the page reopens. Return whether it started."""
        with self._lock:
            wanted, self.auto_start_live = self.auto_start_live, False
        return wanted and go and self.start()

    def prepare_departure(self, text: str) -> tuple[float, float] | Refusal:
        """The window's "Prepare": the ortho round ``text`` (an airport's ICAO code, or lat,lon)
        built before X-Plane loads that flight, which then passes its loading screen at once;
        Live started for it where it does not run. Where it is (lat, lon), which the window's map
        is brought to, or a Refusal (why: "empty", "unknown" or "busy", what to say)."""
        text = " ".join(text.split()).upper()
        if not text:
            return Refusal("empty", "no departure given")
        try:
            lat, lon = self._resolve(text)
        except ValueError as e:
            return Refusal("unknown", str(e))
        with self._lock:
            state = self._state
            if state == STREAMING:
                self._departure = (lat, lon, text)
                return lat, lon
        if state == IDLE and self.start(departure=text):
            return lat, lon
        return Refusal("busy", "Live is starting or stopping: prepare it in a moment")

    def _take_departure(self) -> tuple[float, float, str] | None:
        """The departure the window asked for since the stream last looked, once."""
        with self._lock:
            wanted, self._departure = self._departure, None
        return wanted

    def ask_jump(self, kind: str, value: object = None) -> bool | Refusal:
        """The window's jump (``orthostudio.live.jump``): made at the plugin's next ask, the
        stream saying how it went in its report (``jump``). A Refusal (why: "unknown" or "busy")
        where it cannot be asked."""
        from orthostudio.live.jump import KINDS

        if kind not in KINDS:
            return Refusal("unknown", f"no jump of that kind: {kind}")
        with self._lock:
            if self._state != STREAMING:
                return Refusal("busy", "Live is not streaming: start it, then fly")
            self._jump = (kind, value)
        return True

    def _take_jump(self) -> tuple[str, object] | None:
        """The jump the window asked for since the stream last looked, once."""
        with self._lock:
            wanted, self._jump = self._jump, None
        return wanted

    def ask_standby(self, on: bool) -> bool | Refusal:
        """The window's Pause (``on``) or Resume (``Streamer.begin_standby``): taken at the stream's
        next turn, which says in its report how it goes (``standby``), and refuses a Pause while
        Live does not follow the aircraft. A Refusal (why: "busy") while Live does not stream."""
        with self._lock:
            if self._state != STREAMING:
                return Refusal("busy", "Live is not streaming: start it, then fly")
            self._standby = on
        return True

    def _take_standby(self) -> bool | None:
        """The Pause or Resume the window asked for since the stream last looked, once."""
        with self._lock:
            wanted, self._standby = self._standby, None
        return wanted

    def departure_suggestion(self, fresh: bool = False, now: bool = False) -> dict[str, Any]:
        """The departure of the pilot's last SimBrief plan, which the window's "Prepare" box
        offers: {"icao": "LFMN", "plan": "LFMN-LFPG", "briefing": "123456",
        "coordinates": [43.66, 7.22]}, the briefing telling the window a new plan from the one it
        shows; {} where no SimBrief name is set in Live's settings (nothing is asked of
        simbrief.com then) or no plan came. Asked at most every SUGGEST_S, FRESH_S when the window
        looks for a new plan (``fresh``), NOW_S when the pilot asks with the plan line's button
        (``now``)."""
        user = self._settings().simbrief_user.strip()
        if not user:
            return {}
        at, asked_for, got = self._suggested
        wait = NOW_S if now else FRESH_S if fresh else SUGGEST_S
        if asked_for == user and time.monotonic() - at < wait:
            return got
        if self._simbrief is not None:
            plan, _why = self._simbrief(user)
        else:
            from orthostudio.live.flightplan import last_plan

            plan, _why = last_plan(user)
        streamer = self.streamer
        if plan is not None and streamer is not None:  # a plan made since Live started
            streamer.take_airports(plan)
        got = (
            {}
            if plan is None
            else {
                "icao": plan.name.split("-")[0],
                "plan": plan.name,
                "briefing": plan.briefing or plan.name,
                "coordinates": list(plan.points[0]),
            }
        )
        self._suggested = (time.monotonic(), user, got)
        return got

    def stop(self) -> None:
        """Stop streaming. The pack comes out of X-Plane once X-Plane has quit."""
        with self._lock:
            if self._state in (STARTING, STREAMING):
                self._state = STOPPING
        self._stop.set()

    def leave(self) -> None:
        """Stop waiting for X-Plane to quit: Live's line stays checked."""
        self._leave.set()

    def busy(self) -> bool:
        """Whether a stream is on its way, in or out, or a region is being downloaded: the app,
        started from its icon, does not let Live's process go then (``orthostudio.live.web``)."""
        with self._lock:
            return self._state != IDLE or self._downloading()

    def downloading(self) -> bool:
        """Whether a region is being downloaded, or regions wait in the queue: the app, started
        from its icon, does not let Live's process go then (:meth:`busy`)."""
        with self._lock:
            return self._downloading()

    def _downloading(self) -> bool:
        """The lock held: the downloads' place held, a turn of the queue starting in it, or regions
        queued."""
        return bool(self._queue) or self._turn is not None or self._download_thread is not None

    def _may_settle(self) -> bool:
        """Whether a region's files kept for the next start may be put in place now: Live stopped
        and X-Plane not running, which may be reading them (``meshstore.install_newer``)."""
        return self._state == IDLE and not xplane_running()

    def quit(self, *, force: bool = False) -> bool:
        """The app is being updated or removed (the Windows installer, ``stop_running.pas``), or
        quit (``force``: the frame's Quit, the app's): stop, and let the window and its process
        go (``leaving_for``), whose end closes Live, its downloads too (:meth:`close`). False, and
        nothing done, while a stream feeds a running X-Plane, unless ``force``: the stream then
        stops without waiting for X-Plane, which flies on over what is on the disk, and Live's
        line stays checked; the plugin takes Live's links out of Custom Scenery at X-Plane's next
        start."""
        flying = self._state != IDLE and xplane_running()
        if flying and not force:
            return False
        self.leaving_for = "quit"
        self.stop()
        if flying:
            self.leave()
        return True

    def close(self) -> None:
        """The window's Quit, once the pilot said yes to its question, as OrthoStudio XP's, and
        every end of the process (``web``): a stream stops as Stop stops it (Live waits for
        X-Plane to quit when X-Plane reads the pack, which comes out then), the window goes once
        that is done (:meth:`gone`); the downloads stop as the window's Stop stops them, each going
        on from there the next time, waited for as the process ends (:meth:`wait_idle`)."""
        self.closing = True
        if self._state != IDLE:
            self.stop()
        self.cancel_download()

    def gone(self) -> bool:
        """Whether the window and its process go: the welcome's answer was OrthoStudio XP's
        window, the app asked Live to go (:meth:`quit`), or the pilot quit and nothing streams."""
        return self.leaving_for in ("build", "quit") or (self.closing and self._state == IDLE)

    def uninstall(self) -> bool:
        """Take out a pack left installed; False while a stream runs, or while X-Plane does."""
        checks = self.checks(fresh=True)
        if self._state != IDLE or checks["xplane_running"] or not checks["xplane"]:
            return False
        self._uninstall(Path(checks["xplane"]), self.log)  # the X-Plane the window shows
        self.checks(fresh=True)
        return True

    def xplane_folders(self) -> dict[str, Any]:
        """For the Settings: the folder named, and the other X-Planes of this computer."""
        used = self.checks().get("xplane")
        others = other_xplane_dirs(None if used is None else Path(used))
        return {"named": named_xplane(), "others": [str(p) for p in others]}

    def name_xplane(self, folder: str | None) -> None:
        """Name the X-Plane to work with, in the setting Build reads too (``None``: the one
        detected). Not while Live runs or X-Plane does: the pack is in use. The X-Plane left keeps
        Live's lines unchecked (:func:`orthostudio.live.session.uninstall`)."""
        folder = (folder or "").strip() or None
        if folder == named_xplane():
            return
        before = self.checks(fresh=True)
        if self._state != IDLE:
            raise session.RefusedError("Live is running: stop it first")
        if before["xplane_running"]:
            raise session.RefusedError("X-Plane is running: quit it first")
        try:
            if folder is not None:
                from orthostudio.api.specs import check_xplane_dir  # the engine's: only here

                folder = str(check_xplane_dir(folder))
            save_named_xplane(folder)
        except OsxpError as e:
            raise session.RefusedError(f"{e.message} {e.remedy}") from e
        after = self.checks(fresh=True)
        if before["installed"] and not _same_folder(before["xplane"], after["xplane"]):
            try:
                self._uninstall(Path(before["xplane"]), self.log)
            except (OSError, OsxpError) as e:  # harmless: without Live, they hold nothing
                self.log(f"the pack could not be taken out of {before['xplane']}: {e}")

    def delete(self, *, textures: bool, imagery: bool) -> None:
        """Forget the built textures (back to the neutral one, built again when flown to), the
        downloaded imagery (downloaded again when needed), or both. Only while nothing streams,
        and the textures only while X-Plane does not run: it reads them."""
        with self._lock:
            if self._state != IDLE:
                raise session.RefusedError("Live is streaming: stop it first")
            self._state = DELETING
        try:
            if textures:
                self._forget_textures(default_pack_dir(), self.log)
            if imagery:
                self._forget_imagery(self.log)
        finally:
            with self._lock:
                self._state = IDLE
            self.checks_changed()

    def launch_xplane(self) -> None:
        """Start X-Plane, once Live is ready for it: X-Plane sees the pack and loads the plugin only
        if they are there when it starts."""
        if self._state != STREAMING:
            raise session.RefusedError("Live is not ready: start it first")
        checks = self.checks(fresh=True)
        if checks["xplane_running"]:
            raise session.RefusedError("X-Plane is running already")
        self._launch(Path(checks["xplane"]))
        self.log("X-Plane is starting")
        self.checks_changed()

    def _attach(self, streamer: Any) -> None:
        self.streamer = streamer
        self._map_rows = (-1, [])

    def built_in(
        self, west: float, south: float, east: float, north: float, known: int = -1
    ) -> dict:
        """The textures built in the map's view: from the running streamer's memory, at once, with
        its version (``{"version", "same": true}`` when the map has it already); else from the
        pack's record, which the streamer writes every 30 s."""
        from orthostudio.live.mapdata import built_in, rows_of

        # where the user's own tiles are, X-Plane shows them: Live's textures there are left out
        theirs = {(t["lat"], t["lon"]) for t in self.own_tiles()}
        streamer = self.streamer
        if streamer is None:
            return built_in(default_pack_dir(), west, south, east, north, covered=theirs)
        version, textures = streamer.built_now(known)
        if textures is None:
            return {"version": version, "same": True}
        if self._map_rows[0] != version:  # the rectangles of this version, once
            self._map_rows = (version, rows_of(textures, streamer.top_of))
        out = built_in(
            default_pack_dir(), west, south, east, north, rows=self._map_rows[1], covered=theirs
        )
        return {**out, "version": version}

    def own_tiles(self) -> list[dict]:
        """The squares X-Plane takes from the user's own tiles, for the map: each with its pack and
        its kind (:func:`own_tiles`). None without X-Plane."""
        xp = self.checks().get("xplane")
        if not xp:
            return []
        return [
            {"lat": lat, "lon": lon, "pack": pack, "kind": kind}
            for (lat, lon), (pack, kind) in sorted(
                own_tiles(Path(xp), self._settings().own_tiles).items()
            )
        ]

    def other_found(self) -> OtherMeshes:
        """The folders of other tools' meshes and what they give, as last looked at
        (:func:`other_mesh_found`), with the X-Plane of the checks: what the map draws and a
        folder's buttons act on (``api.folder_gives``), read outside the settings' lock."""
        xp = self.checks().get("xplane")
        return other_mesh_found(Path(xp) if xp else None, live_root(), pack=default_pack_dir())

    def other_squares(self) -> list[dict]:
        """The squares of the folders of other tools' meshes, for the map: each one in front of
        Live or not (``LiveSettings.other_mesh_front``), with the name of the folder that gives
        it, the first in the list that has it (``OtherMeshes.ground``), its path for a drive's
        root, which has no name. Empty without a folder there."""
        found = self.other_found()
        return [
            {
                "lat": lat,
                "lon": lon,
                "front": (lat, lon) in found.front,
                "folder": folder.name or str(folder),
            }
            for (lat, lon), folder in sorted(found.ground.items())
        ]

    def checks_changed(self) -> None:
        """Have the checks made again at the next status, because what they say changed (a setting,
        X-Plane started, a region installed or deleted, the textures deleted, the pack taken
        out)."""
        self._checks_stale = True

    def textures_at(self, lat: float, lon: float) -> list[dict]:
        """The textures built under a point of the map, with their facts (its tooltip)."""
        from orthostudio.live.mapdata import record, textures_at, zoom_tops

        streamer = self.streamer
        if streamer is not None:
            built, patchy, seen = streamer.facts_now()
            top_of = shown_top = streamer.top_of
        else:
            meta = record(default_pack_dir())
            built, patchy = meta.get("textures", {}), set(meta.get("patchy", []))
            seen = meta.get("seen", {})
            top_of = file_tops(default_pack_dir())
            shown_top = zoom_tops(default_pack_dir())
        return textures_at(lat, lon, built, patchy, seen, time.time(), top_of, shown_top)

    def set_language(self, language: str) -> None:
        """The window's language, as its EN/FR selector has it: the plugin's words in X-Plane take
        it at once, and it is kept for the next starts (:func:`.settings.save_language`); a
        ``live.toml`` that cannot be read or does not parse is left as it is, the window's
        language changed all the same."""
        if language not in ("en", "fr"):
            raise ValueError(f"no language {language!r}")
        self.language = language
        with contextlib.suppress(OSError, SettingsFileError):  # live.toml left as it is
            save_language(language)

    def choose_home(self, home: str, *, remember: bool) -> None:
        """The welcome page's answer: Live's window, or OrthoStudio XP's (this window then closes
        and the app opens that one). Kept for the next starts when ``remember``."""
        if remember:
            saved_with(lambda _: {"app_home": home})
        if home == "build" and not self.in_frame:
            self.leaving_for = "build"

    # --- OrthoStudio XP's regions ------------------------------------------------------------

    def _read_lists(self) -> None:
        try:
            host, lists = self._lists_of(live_root())
            with self._lock:
                self._host, self._lists, self._lists_error = host, lists, None
        except Exception as e:
            with self._lock:
                self._lists_error = str(e)
        finally:
            with self._lock:
                self._lists_at = time.monotonic()

    def regions(self, *, fetch: bool = False) -> dict[str, Any]:
        """Live's own mesh as the page lists it: the regions on the disk (:func:`our_regions`, how
        many squares and their size, where), then every region of the host's entry with what
        its Install or Update downloads (``meshstore.todo``, as the Settings take the overlays and
        the river masks): ``download`` the bytes of all it lacks or has older, ``update`` those of
        the files it has from a world before (the window's Update where nothing else lacks),
        ``rivers_bytes`` what soft banks would download for the squares on the disk, ``waiting``
        whether files wait for Live's next start with X-Plane not running, its place in the window's
        queue (``queued``: 1 for the next to start, None where it does not wait) and why its last
        download failed (``failed``); whether this Live is too old for the host (``too_old``); the
        download under way, for its progress or its stop. With ``fetch`` (the page's own request,
        not its status), the host's entry is read again in the background when old."""
        with self._lock:
            reading = self._lists_thread is not None and self._lists_thread.is_alive()
            stale = time.monotonic() - self._lists_at > LISTS_S
            if fetch and not reading and (self._lists is None or stale):
                self._lists_thread = threading.Thread(
                    target=self._read_lists, name="live-regions", daemon=True
                )
                self._lists_thread.start()
            host, lists, error = self._host, self._lists, self._lists_error
            download = self._download
            queued = [q.region for q in self._queue]
            failed = dict(self._failed)
        root = live_root()
        kinds = _takes(self._settings())
        ours = our_regions(root, lists)
        mine = {r["id"] for r in ours}
        listed = []
        for region_id in REGION_NAMES:
            files = (lists or {}).get(region_id)
            if files is None and region_id not in mine:
                continue
            item: dict[str, Any] = {"id": region_id, "installed": region_id in mine}
            item["waiting"] = meshstore.waiting(root, region_id) > 0
            item["queued"] = queued.index(region_id) + 1 if region_id in queued else None
            item["failed"] = failed.get(region_id)
            if files is not None:
                item.update(self._row(root, region_id, files, kinds))
            listed.append(item)
        progress = download.snapshot() if download is not None else None
        return {
            "ours": ours,
            "list": listed,
            "error": error if lists is None else None,
            "too_old": host is not None and host.too_old(),
            "progress": progress,
        }

    def _row(self, root: Path, region_id: str, files: dict, kinds: tuple[str, ...]) -> dict:
        """What a region downloads (:meth:`regions`), worked out again only when its marker, its
        list or what the Settings take changed: its marker of a whole region is read and compared
        square by square. A region a released Live installed (``unread``) downloads nothing until
        Live's next start with X-Plane closed reads it by square (``meshstore.convert``)."""
        folder = meshstore.mesh_dir(root, region_id)
        try:
            st = os.stat(folder / aoregions.MARKER)
            stamp: tuple = (st.st_mtime_ns, st.st_size, st.st_ino)  # a new file at each write
        except OSError:
            stamp = ()
        key = (stamp, kinds)
        kept = self._rows.get(region_id)
        if kept is not None and kept[0] == key and kept[1] is files:  # a list read is a new one
            return kept[2]
        marker = meshstore.read_marker(folder)
        if meshstore.unread(marker):  # a released Live's, read by square at the next start
            row = {"unread": True, "download": 0, "update": 0, "rivers_bytes": 0}
            self._rows[region_id] = (key, files, row)
            return row
        todo = meshstore.todo(marker, files, kinds)
        on_disk = marker.get("squares") or {}
        row = {
            "unread": False,
            "download": sum(files[sq][k].size for sq, ks in todo.items() for k in ks),
            # of it, the files the disk has from a world before: an update where nothing else lacks
            "update": sum(
                files[sq][k].size
                for sq, ks in todo.items()
                for k in ks
                if k in meshstore.known(marker, sq)
            ),
            # what soft banks chosen would download for the squares on the disk: their river masks
            "rivers_bytes": sum(
                files[sq]["rivers"].size
                for sq, have in on_disk.items()
                if sq in files and "rivers" in files[sq] and "rivers" not in have
            ),
        }
        self._rows[region_id] = (key, files, row)
        return row

    def download_region(self, region_id: str) -> None:
        """The window's Install or Update of a region of Live's own mesh: refused at once by the
        checks of every download (:meth:`_may_download`), else put in the window's queue and
        started when the downloads' one place is free (:meth:`_start`), at once where it is;
        nothing more for a region queued already or whose download holds the place. What it
        downloads is worked out at its turn: what the disk has already is not downloaded again
        (``meshstore.todo``)."""
        self._may_download(region_id)
        with self._lock:
            if not self._in_queue(region_id):
                self._failed.pop(region_id, None)
                self._queue.append(Queued(region_id))
            turn = self._take_turn()
        self._start(turn)

    def _in_queue(self, region_id: str) -> bool:
        """The lock held: whether the region waits in the queue, or is the turn taken from it,
        starting or downloading, until a Stop forgets the turn while its download winds down
        (:meth:`_deleting` then still finds it by its download's region)."""
        queue = self._queue if self._turn is None else [self._turn, *self._queue]
        return any(q.region == region_id for q in queue)

    def _may_download(self, region_id: str) -> dict:
        """The checks of a region's download, at its click and again at its turn in the queue: the
        region in the host's entry, this Live not too old for it, Live's folder fit (never a region
        on the computer's own disk while the disk of Live's folder is unplugged), the region read by
        square. The region's list; refused (:class:`session.RefusedError`) otherwise."""
        with self._lock:
            host, files = self._host, (self._lists or {}).get(region_id)
        if host is not None and host.too_old():
            raise session.RefusedError(meshstore.TOO_OLD)
        if files is None:
            raise session.RefusedError(f"no region {region_id!r} in the list of Live's mesh")
        root = live_root()
        problem = folder_problem(root, session.xplane_or_none(), create=True)
        if problem is not None:
            raise session.RefusedError(f"Live's folder: {problem}")
        row = self._row(root, region_id, files, _takes(self._settings()))
        if row["unread"]:
            raise session.RefusedError(meshstore.UNREAD)
        return files

    def _take_turn(self) -> Queued | None:
        """The lock held: where the downloads' place is free, the region first in the queue takes
        it, held by the calling thread while its download starts (:meth:`_start`); None otherwise.
        Called wherever the queue grows or the place is freed, in the same hold of the lock, so
        that the place is never free while regions wait (one check and one taking)."""
        if self._download_thread is not None or not self._queue:
            return None
        self._turn = self._queue.pop(0)
        self._download_thread = threading.current_thread()
        return self._turn

    def _start(self, turn: Queued | None) -> None:
        """The one way a region's download starts, a click's and a turn in the queue alike, in the
        thread that took the place (:meth:`_take_turn`): the turn's download made, then its own
        thread holding the place, so that the click's answer shows the download under way. A turn
        refused, stopped as it started, or given no thread gives the place on (:meth:`_give_place`,
        which starts the next: at most as many as there are regions)."""
        if turn is None:
            return
        download = self._download_for(turn)
        thread = None
        with self._lock:
            if download is not None and self._turn is turn:
                thread = threading.Thread(
                    target=self._holding,
                    args=(self._run_download, download),
                    name="live-region-download",
                    daemon=True,
                )
                self._download, self._download_thread = download, thread
        if thread is None:
            self._give_place()
            return
        self._start_holder(thread, turn.region, download)

    def _start_holder(self, thread: threading.Thread, region_id: str, download: Any) -> None:
        """Start the thread of a region's download just given the downloads' place. None to be
        had: the place taken back by the calling thread and given on (:meth:`_give_place`), never
        held by a thread that never ran, the failure noted on the region."""
        try:
            thread.start()
        except RuntimeError as e:
            with self._lock:
                self._download_thread = threading.current_thread()
            self._note_failed(region_id, f"{type(e).__name__}: {e}", download)
            self._give_place()

    def _download_for(self, turn: Queued) -> Any:
        """A turn's download (``meshstore.Download``), once its checks are made again
        (:meth:`_may_download`); None where refused, which is noted as the region's failure."""
        try:
            self._may_download(turn.region)
            url, token = osxpregions.shipped_host()
            return self._download_of(
                live_root(),
                turn.region,
                _takes(self._settings()),
                url=url,
                token=token,
                log=self.log,
                may_settle=self._may_settle,
            )
        except Exception as e:  # said on its row: a turn's thread has nobody else to tell
            said = str(e) if isinstance(e, session.RefusedError) else f"{type(e).__name__}: {e}"
            self._note_failed(turn.region, said)
            return None

    def _run_download(self, download: Any) -> None:
        self._run_shown(download)
        self.checks_changed()

    def _run_shown(self, download: Any) -> None:
        """A region's download the page shows run: its failure kept as the region's (``failed``),
        in its download's words or, raised outside them (its client made, say), in the error's."""
        region_id = download.region_id
        try:
            download.run()
        except Exception as e:
            self._note_failed(region_id, f"{type(e).__name__}: {e}", download)
            return
        progress = download.snapshot()
        if progress.get("phase") == "failed":
            with self._lock:
                self._failed[region_id] = progress.get("error") or "failed"

    def _note_failed(self, region_id: str, said: str, download: Any = None) -> None:
        """A region's download that failed outside its download's own words (refused at its turn,
        given no thread, its run raising): the region's ``failed``, the download's progress no
        longer shown (nothing runs), and the log."""
        with self._lock:
            self._failed[region_id] = said
            if download is not None and self._download is download:
                self._download = None
        self.log(f"download of {region_id} failed: {said}")

    def _holding(self, work: Callable[..., None], *args: Any) -> None:
        """The body of every thread holding the downloads' one place (a region's download, a
        deletion): ``work``, then the place given on, however it ended."""
        try:
            work(*args)
        finally:
            self._give_place()

    def _give_place(self) -> None:
        """The one way the downloads' one place is freed: by the thread holding it, as it ends
        (:meth:`_holding`, a deletion) or gives up a turn it took (:meth:`_start`), never by that
        thread's death; and taken by the next region in the queue in the same hold of the lock
        (:meth:`_take_turn`)."""
        with self._lock:
            if self._download_thread is threading.current_thread():
                self._download_thread, self._turn = None, None
            turn = self._take_turn()
        self._start(turn)

    def cancel_download(self) -> None:
        """The window's Stop: the download under way, and every region waiting in the queue."""
        with self._lock:
            self._queue.clear()
            self._turn = None  # a download starting as Stop came does not start
            download = self._download
        if download is not None:
            download.cancel()

    def unqueue_region(self, region_id: str) -> None:
        """A region taken out of the window's queue, its download never started. Nothing done where
        it is not in it: its turn may have come as the window asked (its Stop then stops it)."""
        with self._lock:
            self._queue = [q for q in self._queue if q.region != region_id]

    @contextlib.contextmanager
    def _deleting(self, region_id: str) -> Iterator[None]:
        """The one rule of a region's deletion from the disk: not while Live streams, nor while the
        region is being downloaded or waits in the window's queue, whose turn would download it
        again, nor while X-Plane runs, which reads the region's roads, forests and buildings
        straight from it (:meth:`_may_settle`, ``osxpregions.XPLANE_READS``); a start with X-Plane
        running on a mesh that changed is refused (``region.pack_to_redo``). One check and one
        taking, as a download's: the downloads' one place is held meanwhile where it is free, and
        given on after (:meth:`_give_place`)."""
        with self._lock:
            running = self._download_thread
            if self._state != IDLE:
                raise session.RefusedError("Live is streaming: stop it first")
            if any(q.region == region_id for q in self._queue):
                raise session.RefusedError(
                    "this region waits in the queue: take it out of the queue first"
                )
            if self._in_queue(region_id) or (
                self._download is not None
                and running is not None
                and self._download.region_id == region_id
            ):
                raise session.RefusedError("this region is being downloaded: stop that first")
            taken = None if running is not None else threading.current_thread()
            if taken is not None:
                self._download_thread = taken
        try:
            if not self._may_settle():
                raise session.RefusedError(osxpregions.XPLANE_READS)
            yield
            self.checks_changed()
        finally:
            if taken is not None:
                self._give_place()  # a click meanwhile waited in the queue

    def remove_region(self, region_id: str) -> None:
        """The window's Delete on a region of Live's own mesh, by the rule of a deletion
        (:meth:`_deleting`): its squares deleted with their roads, forests and buildings
        (``osxpregions.remove``), and its files kept for the next start
        (``meshstore.forget_waiting``), freeing their room. X-Plane shows its own ground on its
        squares until the region is installed again, unless another mesh gives it there."""
        root = live_root()
        with self._deleting(region_id):
            if not osxpregions.present(root, region_id) and not meshstore.waiting(root, region_id):
                raise session.RefusedError(f"the region {region_id!r} is not on the disk")
            squares = squares_of({region_id}).get(region_id, [])
            try:  # its DSFs out of Live's pack first, while its folder says which squares it has
                gone = drop_dsfs_of(default_pack_dir(), meshstore.mesh_dir(root, region_id))
            except OSError as e:  # one held open: the region kept, its DSFs made again in flight
                raise session.RefusedError(
                    "a file of this region in Live's pack is held open by another program: try "
                    "again in a moment"
                ) from e
            if gone:
                self.log(f"  {gone} squares of {region_id} taken out of Live's pack")
            try:
                osxpregions.remove(
                    root, region_id, [(lat, lon) for lat, lon in squares], log=self.log
                )
            except osxpregions.InstallError as e:  # held open: the region kept
                raise session.RefusedError(str(e)) from e
            meshstore.forget_waiting(root, region_id)
            # its last download's failure and progress go with it, never a download of it that a
            # click queued meanwhile and that now runs
            with self._lock:
                self._failed.pop(region_id, None)
                over = self._download_thread in (None, threading.current_thread())
                if over and self._download is not None and self._download.region_id == region_id:
                    self._download = None

    def wait_idle(self, timeout: float | None = None) -> bool:
        """The stream's thread waited for, then whatever holds the downloads' place, told to stop
        (:meth:`close`), :data:`DOWNLOAD_STOP_S` at most; ``timeout`` for both. Whether nothing
        streams nor downloads."""
        given = None if timeout is None else time.monotonic() + timeout
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        end = time.monotonic() + DOWNLOAD_STOP_S
        if given is not None:
            end = min(end, given)
        while (left := end - time.monotonic()) > 0:
            # read again each time: a click's thread holds the place a moment as its download starts
            with self._lock:
                holder = self._download_thread
            if holder is None:
                break
            _join(holder, min(0.1, left))
        with self._lock:
            return self._state == IDLE and not self._downloading()

    # --- the stream's thread -----------------------------------------------------------------

    def _set(self, state: str) -> None:
        with self._lock:
            self._state = state

    def _reported(self, report: dict) -> None:
        with self._lock:
            self._report = report
            if self._state == STARTING:
                self._state = STREAMING

    def _run(self, options: session.Options) -> None:
        prepared = None
        try:
            prepared = self._prepare(options, self.log)
            if not self._stop.is_set():
                self._follow(
                    prepared,
                    options,
                    self.log,
                    should_stop=self._stop.is_set,
                    report=self._reported,
                    stop_hint=STOP_HINT,
                    language=lambda: self.language,
                    attach=self._attach,
                    departure=self._take_departure,
                    jump=self._take_jump,
                    standby=self._take_standby,
                )
        except session.RefusedError as e:
            self._error = str(e)
            self.log(str(e))
        except Exception as e:  # said in the page: the thread has nobody else to tell
            self._error = f"{type(e).__name__}: {e}"
            self.log("the streamer stopped:\n" + "".join(traceback.format_exception(e)))
        finally:
            if prepared is not None and prepared.gate is not None:
                # the plugin's port, which follow closes too: a Stop while the start was being
                # prepared skipped it, and the next Start found the port taken (2026-10-18)
                prepared.gate.close()
            try:
                if prepared is not None:
                    self._set(LEAVING if xplane_running() else STOPPING)
                    if not self._finish(
                        prepared.xplane, self.log, hint=LEAVE_HINT, give_up=self._leave.is_set
                    ):
                        self.log(
                            "the pack stays installed: take it out in the window once X-Plane "
                            "has quit"
                        )
            except Exception as e:
                self.log(
                    "the pack could not be taken out:\n" + "".join(traceback.format_exception(e))
                )
            finally:
                with self._lock:
                    self._state, self._report = IDLE, None
                self.checks_changed()
