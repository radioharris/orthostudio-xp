# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The local HTTP API of the page.

``create_app`` returns a FastAPI application bound to nothing yet (``serve.py`` binds
``127.0.0.1``); tests drive it through ``httpx.ASGITransport``. Every error is one JSON
shape: ``{"error": {code, message, remedy, severity, action, ...}}``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import sqlite3
import stat
import subprocess
import threading
import time
import tomllib
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import ValidationError

from orthostudio import __version__, config, self_update
from orthostudio.airports import default_index as default_airport_index
from orthostudio.api.basemap import basemap_router
from orthostudio.api.clouds_api import CloudHooks, clouds_router
from orthostudio.api.guard import (
    ALLOWED_FETCH_SITES,
    DEFAULT_ALLOWED_HOSTS,
    MAX_BODY_BYTES,
    _GuardMiddleware,
    _plain_error,
    _RevalidatedStaticFiles,
)
from orthostudio.api.jobs import Job, JobBusyError, JobManager, TileInBuildError, error_json
from orthostudio.api.map_api import TileClient, TileFetch, map_router
from orthostudio.api.models import (
    ChooseFolderRequest,
    CleanRequest,
    DeleteRequest,
    FilePlanRequest,
    FileRequest,
    FindRequest,
    ForgetRequest,
    ImportRequest,
    InstallRequest,
    JobRequest,
    NewProfileRequest,
    NightRequest,
    OverlaysRequest,
    PlanRequest,
    ProfileRenameRequest,
    ProfileRequest,
    QuitRequest,
    RetryRequest,
    RevealRequest,
    SourceRequest,
    SourceTestRequest,
    UninstallRequest,
)
from orthostudio.api.page_kept import kept_page, page_kept_router
from orthostudio.api.presence import Presence
from orthostudio.api.serve import package_root
from orthostudio.api.simbrief import simbrief_router
from orthostudio.api.specs import (
    check_ortho4xp_folder,
    make_specs,
    patches_dir_of,
    plan_answer,
    resolve_xplane,
    where_now,
)
from orthostudio.api.update_banner import (
    UpdateInstallRequest,
    install_refused,
    later_router,
)
from orthostudio.api.zones_api import zones_router
from orthostudio.clean import GRACE_S, clean, disk_bytes, pack_disk_bytes
from orthostudio.clouds import opencv
from orthostudio.clouds.laying import puts_back
from orthostudio.codemark import code_mark
from orthostudio.config import profiles as config_profiles
from orthostudio.config.profiles import ProfileError
from orthostudio.dem.sources import default_elevation_dir
from orthostudio.doctor import run_doctor
from orthostudio.errors import Action, OsxpError, Severity, wrap
from orthostudio.fsutil import choose_folder, platform_name, reveal_in_file_manager
from orthostudio.graph import GraphError, Store
from orthostudio.graph.errors import IncompatibleIndexError, UnreadableIndexError
from orthostudio.imagery.grid import wgs84_to_tile
from orthostudio.imagery.providers import (
    USER_SOURCE_IN_FLIGHT,
    Provider,
    is_placeholder,
    load_registry,
    new_source_code,
    provider_json,
    read_user_sources,
    save_user_sources,
    tile_url,
)
from orthostudio.install import (
    Library,
    LibraryEntry,
    custom_scenery_dir,
    default_library_path,
    install_pack,
    is_link,
    other_xplane_dirs,
    packs_of_their_own,
    xplane_running,
)
from orthostudio.install.library import PackFacts, ortho4xp_searched, own_searched, pack_tile
from orthostudio.model import TileRef, pack_dir_name
from orthostudio.net.fetch import FetchRequest
from orthostudio.pipeline.build import BuildEnv, library_night_workers, patched_tiles
from orthostudio.pipeline.filing import (
    ROOM_MARGIN,
    FilingStoppedError,
    check_destination,
    file_tile,
    filing_plan,
)
from orthostudio.pipeline.home import (
    check_data_dir,
    data_root,
    data_root_missing,
    default_chunks_root,
    default_mapcache_root,
    default_store_root,
    default_tiles_root,
    disk_absent,
    osxp_home,
)
from orthostudio.pipeline.night import TILES_AT_ONCE, add_night, remove_night
from orthostudio.pipeline.pack import (
    LEFT_OVERLAY,
    MANIFEST_NAME,
    PackManifest,
    delete_receipt,
    find_again_receipt,
    find_tiles_receipt,
    install_receipt,
    is_installed,
    leave_overlay,
    library_pack,
    links_to,
    overlay_link,
    overlay_states,
    pack_to_delete,
    read_manifest,
    take_back_overlay,
    uninstall_receipt,
)
from orthostudio.startclock import SLOW_S
from orthostudio.zones import default_zones_path, read_saved_zones

__all__ = [
    "ALLOWED_FETCH_SITES",
    "API_LEVEL",
    "DEFAULT_ALLOWED_HOSTS",
    "MAX_BODY_BYTES",
    "create_app",
    "sse_message",
]

API_LEVEL = 60
"""What this engine's API offers, for the page: 1 = P2b, 2 = zones (``/api/zones``) and the base map
(``/api/map``), 3 = deleting a tile (``POST /api/library/{name}/delete``) and the sizes of the
library, 4 = the disk space of the Library (``GET /api/disk``, ``POST /api/clean``), 5 = clearing
the job list (``POST /api/jobs/clear``), 6 = the setting ``essential.overlays`` (an older engine
refuses a settings document that holds it), 7 = ``POST /api/library/import-ortho4xp`` and
``built_by = "ortho4xp"``, 8 = ``POST /api/quit``, ``POST /api/reveal`` and ``platform`` in the
status, 9 = the ``zOrthoStudio_`` pack names (decision 0011), the import's ``folder`` and the
settings schema's ``ortho4xp`` key, 10 = builds that wait in a queue (``queue`` in ``POST
/api/jobs`` and in a retry, ``queue_position`` in their answer) and ``SYS_TILE_IN_BUILD``, 11 = what
each imagery source covers in ``GET /api/providers`` (``extent``, ``extent_bounds``, ``same_as``,
``custom``) and the sources a user adds (``/api/sources``), 12 = the overlays of other packs
(``overlay`` in the library, ``POST /api/library/overlays``) and ``POST /api/choose-folder``, 13 =
the setting ``essential.data_dir`` (an older engine refuses a settings document that holds it),
``data_dir`` in the status and ``CFG_DATA_DIR_*``, 14 = ``GET /api/engine`` (who serves the
port, answered at once) and ``POST /api/presence`` (a page is open), 15 = ``others`` in the
status's ``xplane`` (the other X-Plane 12 folders of the machine), 16 = ``relief`` in a job
(which relief its tiles are built on), 17 = ``GET /api/photo-sample``, 18 = the squares' own
colours in the zones document, 19 = ``POST /api/library/{name}/forget`` and ``GET /api/patches``,
20 = ``GET /api/sizes`` (the sizes of the store and of the downloaded images, no longer in the
status), 21 = the setting ``essential.simbrief_user`` (an older engine refuses a settings document
that holds it), ``GET /api/simbrief`` and ``tiles_zl`` in a plan or a job (the detail level of some
squares alone), 22 = ``DELETE /api/jobs/{id}`` (one finished build leaves the list), 23 =
``GET /api/flightplan/simbrief`` (the plan's line and its squares, computed here) in place of
``GET /api/simbrief``, 24 = ``POST /api/flightplan`` (a route the page kept, its squares computed
again) and ``radius_km`` in a flight plan, 25 = the setting ``expert.decal`` (an older engine
refuses a settings document that holds it), 26 = the stages ``osm`` and ``relief`` in place of
``data``, whose tracing (``vectors``) joined ``terrain``, 27 = finding a tile again (``POST
/api/library/{name}/find``) and ``disk_absent`` in the library, 28 = filing tiles elsewhere (``POST
/api/library/file-plan``, ``POST /api/library/{name}/file``, ``GET /api/library/filing``, ``POST
/api/library/filing/stop``), 29 = the cache of the tiles filed outside the atelier in ``GET
/api/disk`` (``filed_tiles``, ``filed_bytes``, ``filed_images_bytes``) and ``POST /api/clean``
(``filed``, ``filed_freed_bytes``), 30 = the setting ``expert.flatten_helipads`` and the answer
``roads`` of ``essential.overlays`` (an older engine refuses a settings document that holds them),
and ``POST /api/flightplan/file`` (a Little Navmap or X-Plane plan file), 31 = ``POST
/api/zones/cells`` (the squares each zone takes, drawn on the map), 32 = ``POST
/api/library/find-in-workshop`` and ``own`` in the import's answer (the tiles OrthoStudio XP built
in a folder, taken back), 33 = ``shared_bytes`` in ``GET /api/sizes`` and ``GET /api/disk`` (the
store's files that are the tiles' own too, counted once), 34 = ``held_bytes`` in ``GET /api/disk``
and ``held_freed_bytes`` in ``POST /api/clean`` (a development build's, never released, gone at
36), 35 = ``twice_bytes`` in ``GET /api/disk`` and ``twice_freed_bytes`` in ``POST /api/clean``
(the relief and mesh kept in a second form, which Free space trims whatever the choices), 36 = the
choice ``apart`` of ``POST /api/clean`` and its ``apart_freed_bytes``, with ``apart_tiles``,
``apart_bytes`` and ``filed_apart_bytes`` in ``GET /api/disk`` (the store's
copy of the images of the tiles on another disk or partition, deleted only on request), 37 = ``GET
/api/older`` and ``POST /api/older`` (a development build's, never released, gone at 38), 38 = the
choice ``compact`` of ``POST /api/clean`` and ``compacted`` in its answer and in ``GET /api/disk``
(the relief and the mesh kept in one form, which a version before this one refuses; ``twice_bytes``
trimmed only then), with ``twice_filed_bytes``, the share of the tiles filed outside, and
``atelier_tiles``, the tiles whose data the page's first line keeps, 39 = ``levels`` in a job's
summary (how many of its tiles at each detail level, which Works writes), 40 = ``doubles_bytes`` in
``GET /api/disk`` and ``doubles_freed_bytes`` in ``POST /api/clean`` (the atelier's tiles' copies of
the store's files, made one file with them whatever the choices), 41 = the setting
``expert.road_smoothing`` (an older engine refuses a settings document that holds it), 42 = the
setting ``expert.rounded_road_ends`` (likewise), 43 = the settings profiles (``/api/profiles``)
and ``profile`` in a job's summary, 50 = the replaced clouds (``/api/clouds``); 44
to 49 were test builds of the clouds (1.4.0 rc), never released, whose routes were other, 51 = what
runs of a tile's clouds (``GET /api/clouds/{tile}/tasks``), 52 = ``working`` in a cloud's row (its
spinner from its task's start to its end), 53 = ``named`` in ``/api/profiles`` (the profile to
name, from the second one on), 54 = a cloud's level (``level``, ``levels`` in its row, ``base``
and ``level`` in its menu, the ``level`` pick) and ``short`` in ``GET /api/providers``, 55 =
the Library's Find clouds (``/api/cloud-searches``; ``found``, ``find`` and ``failed`` in a
Clouds cell), 56 = the app's own update (``/api/update/install``; ``installable`` and
``last_try`` in ``GET /api/update``), 57 = *Not now* kept for both pages
(``POST /api/update/later``, ``later`` in ``GET /api/update``), 58 = the setting
``expert.clouds_half_processor`` (an older engine leaves it out of a settings document) and
``settings_not_here`` in the status, 59 = the Library's Night (``POST /api/library/{name}/night``)
and the cloud mode's tile state ``night``, 60 = the setting ``expert.ground_roughness`` (an older
engine leaves it out of a settings document). A page
served by an engine older than itself (a ``osxp serve`` started before an update: the page's files
are read from disk at each load, the routes were imported at start) asks the user to restart
OrthoStudio XP instead of showing "Not Found"."""

DOCTOR_TTL_S = 60.0
SSE_POLL_MIN_S = 0.05
SSE_POLL_MAX_S = 0.25
SSE_KEEPALIVE_S = 15.0

_STATUS_BY_CODE = {
    "SYS_RESOURCE_MISSING": 503,
    "XP_RUNNING": 409,
    "XP_PACK_CONFLICT": 409,
    "ZONE_CONFLICT": 409,
    "SYS_PACK_NOT_OSXP": 409,
    "SYS_STORE_NEWER": 409,
    "SYS_STORE_UNREADABLE": 409,
    "SYS_INTERNAL_ERROR": 500,
}


def _http_status(code: str) -> int:
    if code in _STATUS_BY_CODE:
        return _STATUS_BY_CODE[code]
    if code.startswith(("CFG_", "ZONE_")) or code in (
        "XP_DIR_NOT_FOUND",
        "XP_GLOBAL_SCENERY_NOT_FOUND",
        "SYS_WORKING_DIR_INVALID",
        "SYS_TILE_IN_CUSTOM_SCENERY",
        "SYS_FOLDER_GONE",
        "SYS_FOLDER_IN_CUSTOM_SCENERY",
        "SYS_FOLDER_IN_TILE",
        "SYS_FOLDER_IS_ATELIER",
        "SYS_TILE_NAME_TAKEN",
        "SYS_TILE_NOT_WHOLE",
        "SYS_TILE_INCOMPLETE",
        "SYS_TILE_NOT_IN_FOLDER",
        "SYS_TILE_OTHER_BUILD",
        "SYS_TILES_OPEN_SEA",
    ):
        return 422
    if code.startswith("NET_"):
        return 502
    return 400


def _error_response(err: OsxpError | dict[str, Any], status: int | None = None) -> JSONResponse:
    body = error_json(err)
    return JSONResponse({"error": body}, status_code=status or _http_status(str(body["code"])))


def _real_path(path: Path) -> str | None:
    """``path`` with its links followed, or None when the system cannot say."""
    try:
        return str(path.resolve())
    except (OSError, RuntimeError):
        return None


def sse_message(entry: dict[str, Any]) -> str:
    """One SSE message: ``id``, ``event``, ``data`` (JSON on one line)."""
    data = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
    return f"id: {entry['seq']}\nevent: {entry['event']}\ndata: {data}\n\n"


class _SlowAnswers:
    """Names in ``serve.log`` an answer of the API that took more than ``startclock.SLOW_S`` to
    begin, with its time: the page waits for it, and an app slow to show its page after the
    engine listens is slow there (``orthostudio.startclock``). The base map's tiles are left out:
    their time is the network's."""

    def __init__(self, app: Any, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.app = app
        self.clock = clock

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        path = scope.get("path", "") if scope["type"] == "http" else ""
        if not path.startswith("/api/") or path.startswith("/api/map/"):
            await self.app(scope, receive, send)
            return
        began = self.clock()
        timed = False

        async def send_timed(message: Any) -> None:
            nonlocal timed
            if not timed and message["type"] == "http.response.start":
                timed = True
                took = self.clock() - began
                if took > SLOW_S:
                    log.info("%s %s answered in %.1f s", scope.get("method", "?"), path, took)
            await send(message)

        await self.app(scope, receive, send_timed)


def _timed(name: str, fn: Callable[[], Any]) -> Callable[[], Any]:
    """``fn``, which names itself in ``serve.log`` when it takes more than ``startclock.SLOW_S``:
    a part of ``GET /api/status``, which the page waits for."""

    def run() -> Any:
        began = time.monotonic()
        try:
            return fn()
        finally:
            took = time.monotonic() - began
            if took > SLOW_S:
                log.info("the status's %s took %.1f s", name, took)

    return run


def _dir_bytes(path: Path, *, links: bool = True) -> int:
    """Bytes of the files under ``path`` on the disk (``orthostudio.clean.disk_bytes``); 0
    if unreadable."""
    try:
        return disk_bytes([path], links=links)
    except OSError:
        return 0


def _sizes() -> dict[str, int]:
    """``GET /api/sizes``: the store's bytes on the disk, those of them that are the tiles' own
    files too (:func:`_shared_bytes`), and the downloaded images'. The images are never
    hard-linked, so their sizes come from the folder listings alone (``links=False``): on Windows
    that saves opening each file."""
    return {
        "store_bytes": _store_bytes(default_store_root()),
        "shared_bytes": _shared_bytes(default_store_root()),
        "chunks_bytes": _dir_bytes(default_chunks_root(), links=False),
    }


def _store_born(root: Path) -> float | None:
    """When the store at ``root`` was made: its index's birth. ``None`` where the system does not
    say (Linux), or without an index."""
    try:
        return float((Path(root) / "index.sqlite").stat().st_birthtime)
    except (OSError, AttributeError):
        return None


def _measured_with(facts: PackFacts | None, store: str, born: float | None) -> bool:
    """Whether ``facts`` were measured against the store at ``store`` as it is now: at that path,
    and not before that store was made. One emptied by hand and made again at the same path (the
    remedy the page gives for a newer version's cache or a damaged one) shares nothing with the
    tiles yet: Disk space's folded note still said the data folder looked 3.5 GB bigger in the
    Finder (a campaign, 2026-10-25)."""
    if facts is None or facts.shared_with != store:
        return False
    return born is None or facts.measured_at >= born


def _shared_bytes(root: Path, within: Path | None = None) -> int:
    """The bytes of the store at ``root`` that are the files of the tiles in the Library too, one
    file under two names: the page counts them once, in the tiles' sizes, where the store's size
    counted them again (91 GB for a store adding 40 GB to the owner's 62 GB of tiles,
    2026-10-23). Read from what the Library remembers of each tile (``PackFacts.shared``), measured
    against this store, of the tiles whose folder is there: a tile moved off the disk by hand
    left the store's files alone, the store's own again. With ``within``, of the tiles inside that
    folder alone, links followed. 0 when nothing can say.

    A tile the Library measured against another data folder's store, or never, is measured
    against this one first, as the Library list does in the background: Disk space, opened
    after the data folder was set elsewhere and back, counted none of them (4.09 GB "to
    rebuild your 2 tiles" for 699 MB) until the Library was opened (a campaign, 2026-10-25)."""
    inside = _real_path(within) if within is not None else None
    if within is not None and inside is None:
        return 0
    try:
        with Library(default_library_path()) as lib:
            facts = lib.remembered_facts()
            packs = {row.path for row in lib.list(kind="ortho")}
            current = default_store_root()
            born = _store_born(current)
            with _PhotoStore() as photos:
                for pack in packs:
                    f = facts.get(str(pack))
                    if not _measured_with(f, str(current), born) and pack.is_dir():
                        measured = _measure_pack(lib, pack, photos)
                        if measured is not None:
                            facts[str(pack)] = measured
    except Exception:  # a figure of the page never stops the engine
        return 0
    store, born_here = str(root), _store_born(root)
    total = 0
    for pack in packs:
        f = facts.get(str(pack))
        if f is None or not f.shared or not _measured_with(f, store, born_here):
            continue
        if not pack.is_dir():
            continue
        if inside is not None:
            real = _real_path(pack)
            if real is None or not real.startswith(inside.rstrip("/\\") + os.sep):
                continue
        total += f.shared
    return total


def _finder_extra_bytes(root: Path, data: Path) -> int:
    """How much larger a file manager shows the data folder ``data`` than what it holds: it counts
    a file at each of its names. The store's tiles' textures folders hard-link its ``texture.dds``
    artefacts (``Store.total_size`` less ``disk_bytes``), and the tiles inside the data folder hold
    the store's textures and DSFs under their own names (``_shared_bytes`` within it). The page
    said the second alone, which is how much larger the store folder looks: the Finder showed the
    data folder of a test 5.98 GB larger, where the note said 3.03 GB (a campaign, 2026-10-24)."""
    if not root.is_dir():
        return 0
    try:
        with Store(root, sweep=False) as st:
            linked = max(0, st.total_size() - st.disk_bytes())
    except Exception:  # a figure of the page never stops the engine
        return 0
    return linked + _shared_bytes(root, within=data)


def _measure_grace(started_at: float | None, other_build: bool, now: float) -> float:
    """How recent what Disk space's measure leaves out is: while a build runs here, what it made
    since it began (its fresh data read as leftovers, and as the data of tiles filed elsewhere
    whose keys it shares, until it registered its tile: a campaign, 2026-10-24); while one runs in
    another process, the hour ``osxp clean`` gives; none otherwise, as Free space deletes."""
    if started_at is not None:
        return max(0.0, now - started_at) + 60.0
    return GRACE_S if other_build else 0.0


def _doctor_reads() -> tuple[bool, int | None]:
    """What the doctor's checks read of the data folder that can change between two statuses:
    whether the folder is there (its disk unplugged or plugged back), and the time of its
    store's index (one a newer version wrote, put in the Recycle Bin as the page says). A few
    stats, where the checks walk the downloaded images."""
    try:
        index = (default_store_root() / "index.sqlite").stat().st_mtime_ns
    except OSError:
        index = None
    return data_root_missing() is None, index


def _store_bytes(root: Path) -> int:
    """The store's size on the disk, from its index (:meth:`Store.disk_bytes`): each file once,
    the tiles' textures folders left out since they hard-link the textures counted already.

    Measuring its folders read every file of the store, which a user's hard disk took a minute or
    two over at each start of the app, beside the Library's own measures (2026-09-28); the
    index's plain sum counted a linked DDS twice (50.3 GB for a store ``du`` measured at 24 GB).
    The index is opened only when the folder exists (opening creates it), and without sweeping.
    """
    if not root.is_dir():
        return 0
    try:
        with Store(root, sweep=False) as st:
            return st.disk_bytes()
    except Exception:
        return 0


def _language(request: Request) -> str:
    header = request.headers.get("accept-language", "")
    first = header.split(",", 1)[0].strip().lower() if header else ""
    return "fr" if first.startswith("fr") else "en"


def _display_zl(kind: str, zl: int | None) -> int | None:
    """Zoom level to show, ``None`` when the row has none (dette D4).

    Only an ``ortho`` pack has a zoom level; an overlays pack carries ``0`` in
    the library, which the page used to render as "ZL 0". ``None`` is rendered as an em dash.
    """
    return zl if kind == "ortho" and zl else None


log = logging.getLogger("orthostudio.api")

PACK_SIZES_BUDGET_S = 0.5
"""How long a Library list measures the packs it has no size for before it answers with the
others pending: all of them on an SSD, where a pack measures in milliseconds."""
_PACK_SIZES_LOCK = threading.Lock()
_PACK_SIZES_MEASURING: set[Path] = set()


def _pack_stamp(pack: Path) -> str | None:
    """What changes whenever a pack's files do: the times of its manifest and of its folders (the
    pack's, ``textures``, ``terrain``, and the DSF's under ``Earth nav data``). A folder's time
    moves when a file is added, removed or replaced in it, as every write of a pack is (renamed
    into place), and reading these costs a few stats where measuring reads every file. ``None``
    when nothing of the pack can be read."""
    targets = [pack, pack / MANIFEST_NAME, pack / "textures", pack / "terrain"]
    earth = pack / "Earth nav data"
    with contextlib.suppress(OSError):
        targets += [earth, *sorted(p for p in earth.iterdir() if p.is_dir())]
    parts = []
    for target in targets:
        try:
            st = target.stat()
        except OSError:
            continue
        size = st.st_size if stat.S_ISREG(st.st_mode) else 0
        parts.append(f"{target.relative_to(pack)}:{st.st_mtime_ns}:{size}")
    return "|".join(parts) or None


def _pack_facts(
    lib: Library, rows: list[LibraryEntry], store: _PhotoStore
) -> tuple[dict[Path, PackFacts], list[tuple[Path, str | None]]]:
    """What the Library shows of the files of the packs of ``rows`` (their size, their colours,
    what they were built with) for those the library knows, and the packs left to the background
    (:func:`_measure_later`): with ``None`` those still to measure, whose size is pending, and
    with their stamp those to check.

    The Plan and the Library waited for every pack's files to be measured, a size column's
    figures: minutes at each start of the app on a user's hard disk (2026-09-28). A pack's facts
    are taken as the library remembers them when they were read after the pack was last
    registered (a build, an import, an install), and the list reads nothing of the pack for them:
    its stamp, eight stats a pack, took 2.5 s for 40 tiles on a cold hard disk, and its manifest
    4.3 s (2026-09-28). The stamps are checked in the background, for a pack changed outside the
    app, which the next list shows. A pack to read is read here for up to
    :data:`PACK_SIZES_BUDGET_S`, the rest in the background, its size pending: the list reads its
    manifest meanwhile, so that its colours and what it was built with are never missing."""
    registered: dict[Path, float] = {}  # a pack of several tiles has a row for each
    for row in rows:
        registered[row.path] = max(row.updated_at, registered.get(row.path, row.updated_at))
    remembered = lib.remembered_facts()
    known: dict[Path, PackFacts] = {}
    todo: list[Path] = []
    check: list[tuple[Path, str | None]] = []
    measured_with = str(default_store_root())
    born = _store_born(default_store_root())
    for pack, updated_at in registered.items():
        facts = remembered.get(str(pack))
        if facts is not None and facts.measured_at > updated_at:
            known[pack] = facts
            # measured before the files it shares with this store were (an older version, another
            # data folder, a store emptied since): measured again in the background, its size
            # shown meanwhile
            check.append((pack, facts.stamp if _measured_with(facts, measured_with, born) else ""))
        else:
            todo.append(pack)
    deadline = time.monotonic() + PACK_SIZES_BUDGET_S
    later: list[tuple[Path, str | None]] = []
    for pack in todo:
        with _PACK_SIZES_LOCK:
            busy = pack in _PACK_SIZES_MEASURING
        if busy or time.monotonic() >= deadline:
            later.append((pack, None))
            continue
        facts = _measure_pack(lib, pack, store)
        if facts is not None:
            known[pack] = facts
    return known, later + check  # those waited for first


def _measure_pack(
    lib: Library, pack: Path, store: _PhotoStore, known_stamp: str | None = None
) -> PackFacts | None:
    """Measure ``pack``, read its manifest and remember both, unless its stamp is still
    ``known_stamp``: then nothing is read but the stamp. ``None`` when unchanged or unreadable,
    or changed while it was read: then the measure that follows the change says it, or the next
    list, its size missing meanwhile. One read
    while the Library's Night changed the tile, and remembered after the measure that followed,
    left its row with its old size and no night (a campaign, 2026-11-29)."""
    at = time.time()  # before the stamp: a pack registered meanwhile is measured again
    stamp = _pack_stamp(pack)
    if stamp is None or stamp == known_stamp:
        return None
    root = default_store_root()
    sizes = _pack_bytes(pack, root)
    if sizes is None:
        return None
    photo = _pack_photos([pack], store)[pack]
    size, shared = sizes
    facts = PackFacts(stamp, size, photo, _pack_built([pack])[pack], at, shared, str(root))
    if _pack_stamp(pack) != stamp:
        return None
    lib.remember_facts(pack, facts)
    return facts


def _measured_before(came: Mapping[str, float]) -> list[Path]:
    """The packs of ``came`` the Library last measured before that time, or never."""
    with contextlib.suppress(Exception), Library(default_library_path()) as lib:
        facts = lib.remembered_facts()
        return [Path(p) for p, at in came.items() if p not in facts or facts[p].measured_at < at]
    return [Path(p) for p in came]


def _measure_again(packs: list[Path]) -> None:
    """Measure ``packs`` now, whatever the Library remembers of them."""
    try:
        with Library(default_library_path()) as lib, _PhotoStore() as store:
            for pack in packs:
                _measure_pack(lib, pack, store)
    except Exception:  # a figure of the page never stops the engine
        log.warning("measuring %s again failed", ", ".join(map(str, packs)), exc_info=True)


def _measure_later(library: Path, packs: list[tuple[Path, str | None]]) -> None:
    """Measure ``packs`` in a thread of their own, each once however often the page asks; a pack
    given with its stamp is only checked. ``library`` is the database the list read."""
    with _PACK_SIZES_LOCK:
        fresh = [(p, s) for p, s in packs if p not in _PACK_SIZES_MEASURING]
        _PACK_SIZES_MEASURING.update(p for p, _ in fresh)
    if fresh:
        threading.Thread(
            target=_measure_packs, args=(library, fresh), name="osxp-pack-sizes", daemon=True
        ).start()


def _measure_packs(library: Path, packs: list[tuple[Path, str | None]]) -> None:
    try:
        with Library(library) as lib, _PhotoStore() as store:
            for pack, known_stamp in packs:
                _measure_pack(lib, pack, store, known_stamp)
                with _PACK_SIZES_LOCK:
                    _PACK_SIZES_MEASURING.discard(pack)
    except Exception:  # a figure of the page never stops the engine
        log.warning("measuring the packs' sizes failed", exc_info=True)
    finally:
        with _PACK_SIZES_LOCK:
            _PACK_SIZES_MEASURING.difference_update(p for p, _ in packs)


def _pack_bytes(path: Path, store_root: Path) -> tuple[int, int] | None:
    """``size_bytes`` of an ortho row whose folder exists, its files on the disk, each inode
    once, and the bytes of them that are the store's files too (``clean.pack_disk_bytes``). A
    DDS hard-linked from the store counts in full although deleting the pack alone does not free
    it (the store clean after a delete does). ``None`` when the folder cannot be read."""
    try:
        return pack_disk_bytes(path, store_root)
    except OSError:
        return None


def _installed(target: Path | None, pack: Path) -> bool:
    """Whether ``target``, the row's name in Custom Scenery, is this row's pack.

    A link counts only when it leads to this pack (or to where it was, once deleted by hand): two
    builds of a tile in two output folders share the name, and only one of them is linked. A real
    folder of that name tells nothing of its origin: it counts for every row of the name, as it
    always did.
    """
    if target is None:
        return False
    if is_link(target):
        return links_to(target, pack)
    return target.exists()


def _overlay_json(state: Any) -> dict[str, Any]:
    return {"state": state.state, "others": list(state.others)}


def _same_pack(state: Any, path: Path) -> bool:
    """Whether the overlay state is that of the pack at ``path`` (the one X-Plane shows)."""
    return state is not None and os.path.realpath(path) == os.path.realpath(state.pack)


def _library_rows(cs: Path | None) -> list[dict[str, Any]]:
    with Library(default_library_path()) as lib, _PhotoStore() as store:
        rows = lib.list()
        present = {r.path: r.path.is_dir() for r in rows}
        packs = [r for r in rows if r.kind == "ortho" and present[r.path]]
        known, later = _pack_facts(lib, packs, store)
        # the colours and what it was built with of a pack the library does not know yet: its
        # manifest, read now
        unknown = list(dict.fromkeys(r.path for r in packs if r.path not in known))
        photos = {p: f.photo for p, f in known.items()} | _pack_photos(unknown, store)
    built = {p: f.built for p, f in known.items()} | _pack_built(unknown)
    pending = {pack for pack, stamp in later if stamp is None}
    # whose roads, forests and buildings X-Plane draws on the squares of the tiles it shows
    states = overlay_states(cs) if cs is not None and cs.is_dir() else {}
    shared_links: dict[Path, Path] = {}
    out: list[dict[str, Any]] = []
    for r in rows:
        state = states.get(r.tile.name) if r.kind == "ortho" else None
        target = None if cs is None else cs / r.path.name
        if cs is not None and r.kind == "overlay" and r.built_by == "osxp":
            # an overlays pack is in X-Plane under yOrthoStudio_Overlays, or _2... beside another
            if r.path not in shared_links:
                shared_links[r.path] = overlay_link(cs, r.path) or cs / r.path.name
            target = shared_links[r.path]
        installed = _installed(target, r.path)
        # an overlay pack is shared by the tiles: no size of its own
        facts = known.get(r.path) if present[r.path] and r.kind == "ortho" else None
        out.append(
            {
                "tile": r.tile.name,
                "kind": r.kind,
                "provider": r.provider,
                "zl": _display_zl(r.kind, r.zl),
                "path": str(r.path),
                "name": r.path.name,
                "built_by": r.built_by,
                "installed": installed,
                "keys": r.keys,
                "registered_at": r.registered_at,
                "updated_at": r.updated_at,
                "size_bytes": None if facts is None else facts.bytes,
                # being measured in the background: the page asks again (PACK_SIZES_BUDGET_S)
                "size_pending": r.path in pending,
                "present": present[r.path],
                # gone with its disk, or gone from a disk that is here (the atelier, step 2)
                "disk_absent": not present[r.path] and disk_absent(r.path),
                "photo": photos.get(r.path) if r.kind == "ortho" else None,
                # an imported tile's settings are Ortho4XP's, which nothing here can read
                "built": built.get(r.path) if r.kind == "ortho" and r.built_by == "osxp" else None,
                "overlay": _overlay_json(state) if _same_pack(state, r.path) else None,
            }
        )
    # once the list has read what it needed, which the disk then serves first
    _measure_later(lib.path, later)
    return out


def _searched(folder: Path) -> list[Path]:
    """The folders *Find tiles in a folder…* looked in, each once: Ortho4XP's ``Tiles`` and a
    data folder's ``tiles`` are one folder where names ignore the case (macOS, Windows)."""
    out = ortho4xp_searched(folder)
    for p in own_searched(folder):
        if p in out or not p.is_dir() or any(q.is_dir() and os.path.samefile(p, q) for q in out):
            continue
        out.append(p)
    return out


def _pack_built(pack_dirs: list[Path]) -> dict[Path, dict[str, Any] | None]:
    """What each of these packs was built with, and when: ``{"facts", "at"}``, None when
    nothing can say.

    ``facts`` is the manifest's ``[built]`` (``PackManifest.built``), empty for a pack written
    before 0.1.10, which the page says as such rather than guessing. ``at`` is the time the
    manifest was written, which is when the pack was assembled: the manifest carries no date of
    its own, so that two identical builds stay identical (a user asked where to see what a tile
    was built with, 2026-09-21).
    """
    out: dict[Path, dict[str, Any] | None] = {}
    for pack_dir in pack_dirs:
        out[pack_dir] = None
        manifest_path = pack_dir / MANIFEST_NAME
        try:
            manifest = PackManifest.from_toml(manifest_path.read_text(encoding="utf-8"))
            at = manifest_path.stat().st_mtime
        except (OSError, ValueError, KeyError, TypeError, tomllib.TOMLDecodeError):
            continue
        out[pack_dir] = {"facts": manifest.built, "at": at}
    return out


def _pack_photos(
    pack_dirs: list[Path], store: _PhotoStore | None = None
) -> dict[Path, dict[str, float] | None]:
    """The colours each of these packs was built with; ``None`` when nothing can say.

    The manifest holds them since 0.1.18 (it had the table from 2026-09-18, but ``declare`` left
    the colours out of the pack's params until 2026-09-26). Before that it did not, and a pack
    built bright then looked plain to the page, which said nothing while X-Plane showed a bright
    tile (a user, 2026-09-18): the textures artefact the manifest names is asked instead, since
    its recorded params are what the build encoded. The store is opened once, and only if an
    older pack needs it (``store``, which a caller measuring packs one by one keeps open). A build
    with the plain colours records none of the three, and a pack whose artefact has left the store
    cannot be asked: both answer ``None``, and the page says nothing.
    """
    photos: dict[Path, dict[str, float] | None] = {}
    with contextlib.ExitStack() as stack:
        asked = store if store is not None else stack.enter_context(_PhotoStore())
        for pack_dir in pack_dirs:
            photos[pack_dir] = None
            try:
                manifest = read_manifest(pack_dir)
            except (OSError, ValueError):
                continue
            if manifest.photo:
                photos[pack_dir] = dict(manifest.photo)
            elif (entry := manifest.artefacts.get("textures")) is not None:
                photos[pack_dir] = asked.photo(entry.key)
    return photos


class _PhotoStore:
    """The store, asked for the colours of packs built before 0.1.18 (:func:`_pack_photos`):
    opened at the first such pack, and once however many follow."""

    def __init__(self) -> None:
        self._store: Store | None = None
        self._tried = False

    def __enter__(self) -> _PhotoStore:
        return self

    def __exit__(self, *exc: object) -> None:
        if self._store is not None:
            self._store.close()

    def photo(self, key: str) -> dict[str, float] | None:
        if not self._tried:
            self._tried = True
            # no store to ask: the page says nothing rather than guessing "plain"
            with contextlib.suppress(OSError, GraphError):
                self._store = Store(default_store_root(), sweep=False)
        return None if self._store is None else _artefact_photo(self._store, key)


def _artefact_photo(store: Store, key: str) -> dict[str, float] | None:
    """The colours recorded in the params of a textures artefact, or ``None``."""
    try:
        params = store.why(key).params
    except (OSError, GraphError, ValueError):
        return None
    names = ("photo_brightness", "photo_contrast", "photo_saturation")
    if not any(name in params for name in names):
        return None  # built before the colours existed at all
    return {name.removeprefix("photo_"): float(params.get(name) or 0.0) for name in names}


_TILE_PLACE = (("{x}",), ("{y}", "{-y}", "{|y|}"), ("{zoom}", "{zoom:02d}"))


def check_source_template(template: str) -> Provider:
    """An address the user typed, as a provider (``CFG_VALUE_INVALID`` when it cannot be one):
    http(s), and the tile's place given by ``{x}`` ``{y}`` ``{zoom}`` or by ``{quadkey}``."""
    template = template.strip()

    def refuse(reason: str) -> OsxpError:
        return OsxpError(
            "CFG_VALUE_INVALID",
            context={
                "name": "url_template",
                "value": template[:120],
                "type": "tile address",
                "range": "http(s) with {x} {y} {zoom}, or {quadkey}",
            },
            message=f"The address of the source {reason}.",
            remedy="Give the address of one tile with {x}, {y} and {zoom} (or {quadkey}) in "
            "place of its numbers, for example https://host/tiles/{zoom}/{x}/{y}.jpg.",
        )

    if not template.startswith(("https://", "http://")):
        raise refuse("does not start with https:// or http://")
    if "{quadkey}" not in template and not all(
        any(p in template for p in group) for group in _TILE_PLACE
    ):
        raise refuse("does not say where the tile's numbers go")
    try:
        return Provider(code="Test", url_template=template, max_zl=19, custom=True)
    except ValidationError as exc:
        reason = str(exc.errors()[0].get("msg", "")).removeprefix("Value error, ")
        raise refuse(f"has a placeholder it cannot use ({reason})") from exc


def image_kind(body: bytes) -> str | None:
    """``jpeg``, ``png`` or ``webp`` from the first bytes of an answer, else ``None``."""
    if body.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if body.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return "webp"
    return None


IN_BUILD_PACK = "the end of that build decides what X-Plane shows of it: its pack stays as it is."
"""Why a pack OrthoStudio XP built is not added to or taken out of X-Plane while its tile builds."""


def _find_pack(name: str, path: str | None = None) -> tuple[Path, Any]:
    """The library row of ``name`` (a tile ``+43+005`` or ``zOrthoStudio_+43+005``) at ``path``, the
    row the page's button belongs to; without ``path``, the newest (``pack.library_pack``)."""
    entry = library_pack(name, path=path, library_path=default_library_path())
    return entry.path, entry.tile


def _live_status() -> dict[str, Any] | None:
    """OrthoStudio XP Live's status, which says whether it is at work and whether X-Plane runs
    (``orthostudio.live.app_start.live_status``); None without Live."""
    try:
        from orthostudio.live.app_start import live_status
    except ImportError:
        return None
    return live_status()


def _ask_live_to_quit() -> None:
    """Live asked to quit for the app's update (``orthostudio.live.app_start.ask_live_to_quit``)."""
    try:
        from orthostudio.live.app_start import ask_live_to_quit
    except ImportError:
        return
    ask_live_to_quit()


def create_app(
    *,
    env_factory: Callable[..., Any] | None = BuildEnv.create,
    jobs: JobManager | None = None,
    ui_dir: Path | None = None,
    airports: Any = None,
    settings_path: Path | None = None,
    allowed_hosts: Iterable[str] = DEFAULT_ALLOWED_HOSTS,
    map_fetch: Any = None,
    shutdown: Callable[[], None] | None = None,
    reveal: Callable[[Path], None] | None = None,
    source_fetch: TileFetch | None = None,
    folder_dialog: Callable[[str, Path | None], Path | None] | None = None,
    updater: self_update.Installer | None = None,
) -> FastAPI:
    """The application. ``jobs`` defaults to a manager on ``env_factory``.

    ``map_fetch`` replaces the base map's upstream fetch (``map_api.map_router``); tests pass a stub
    so that no request leaves the machine. ``shutdown`` stops the server (``osxp serve`` gives it;
    without it the page cannot quit OrthoStudio XP); ``reveal`` shows a path in the file manager
    (tests pass a recorder); ``source_fetch`` asks for the tile of a source the user tries
    (tests pass a stub, so that no request leaves the machine); ``folder_dialog`` asks for a folder
    in the platform's own dialog (tests pass a stub: no dialog opens); ``updater`` installs a newer
    version from the page (tests pass one with doubles: nothing is downloaded or handed over).
    """
    app = FastAPI(title="osxp", version=__version__, docs_url=None, redoc_url=None)
    app.add_middleware(_GuardMiddleware, allowed_hosts=tuple(allowed_hosts))
    # the answers the page waits for long, named in serve.log; added last, so the guard is timed too
    app.add_middleware(_SlowAnswers)
    # P5: the zones document and the base map. The map router carries
    # its own lifespan, which closes its upstream fetchers when the server stops.
    app.include_router(zones_router(mesh_zl_of=lambda: int(settings().expert.mesh_zl)))
    # what the page keeps from one visit to the next
    app.include_router(page_kept_router())
    app.include_router(map_router(fetch=map_fetch))
    app.include_router(basemap_router())
    manager = jobs if jobs is not None else JobManager(env_factory=env_factory)
    # Held while a tile is deleted: deletes run one at a time, and no build starts meanwhile, since
    # the store clean that ends a delete could take an artefact a new build is about to reuse.
    deleting = asyncio.Lock()
    # Held while a tile is filed elsewhere (the atelier, step 3): one at a time, and nothing else
    # changes a tile or starts a build meanwhile; the request lasts as long as the copy
    filing_lock = asyncio.Lock()
    # one change of the settings or of the profiles at a time: leaving a profile reads the settings
    # it keeps, then writes the next one's
    settings_lock = asyncio.Lock()
    filing_stop = threading.Event()
    filing_progress: dict[str, Any] = {}
    deleting_now: set[str] = set()  # the tiles being deleted, the cloud mode none of them
    # the folders whose night textures change (the Library's Night), by the row's path, each with
    # its tile: two at a time (``TILES_AT_ONCE``), never one folder twice, the cloud mode none of
    # them; nothing else changes a tile or starts a build meanwhile, as while a tile is filed
    night_now: dict[Path, str] = {}

    def tiles_changing() -> bool:
        """Whether a tile changes in its folder: filed elsewhere, or its night textures drawn or
        taken out. The one rule of the routes that change a tile or start a build."""
        return filing_lock.locked() or bool(night_now)

    def busy_changing() -> JSONResponse:
        if night_now:
            return _plain_error(
                "SYS_BUSY",
                "A tile's night textures are changing, and nothing else changes the tiles "
                "meanwhile.",
                "Wait for them to end, then try again.",
                status=409,
            )
        return _plain_error(
            "SYS_BUSY",
            "A tile is being filed elsewhere, and nothing else changes the tiles meanwhile.",
            "Wait for the filing to end, or stop it, then try again.",
            status=409,
        )

    async def built_here(name: str, path: str | None, imported: tuple[str, str]) -> Any:
        """The Library's row ``name`` (``path``) of a tile OrthoStudio XP built whose folder is
        where the row says, or the refusal to answer with: ``SYS_PACK_IMPORTED`` in the action's
        own words (``imported``: what follows the tile's name, and the remedy), or
        ``SYS_TILE_MISSING``. Filing a tile elsewhere and its night take only those."""
        entry = await asyncio.to_thread(
            library_pack, name, path=path, library_path=default_library_path()
        )
        context = {"tile": entry.tile.name, "path": str(entry.path)}
        if entry.built_by != "osxp":
            return _plain_error(
                "SYS_PACK_IMPORTED",
                f"{entry.tile.name} was imported from Ortho4XP: {imported[0]}",
                imported[1],
                status=409,
                context=context,
            )
        if not await asyncio.to_thread(Path(entry.path).is_dir):
            return tile_missing(entry)
        return entry

    def tile_missing(entry: LibraryEntry) -> JSONResponse:
        return _plain_error(
            "SYS_TILE_MISSING",
            f"{entry.tile.name} is not where the Library says, {entry.path}.",
            "Find it again first.",
            status=409,
            context={"tile": entry.tile.name, "path": str(entry.path)},
        )

    def busy_deleting() -> JSONResponse:
        return _plain_error(
            "SYS_BUSY",
            "A tile is being deleted, and a build starts only once that is done.",
            "Try again in a moment.",
            status=409,
        )

    def tile_in_build(err: TileInBuildError, why: str) -> JSONResponse:
        tiles = " ".join(err.tiles)
        verb = "is" if len(err.tiles) == 1 else "are"
        return _plain_error(
            "SYS_TILE_IN_BUILD",
            f"{tiles} {verb} in a build already, running or queued "
            f"({' '.join(err.job_ids)}): {why}",
            "Wait for that build to end (see Works), or cancel it, then try again.",
            status=409,
            context={"tiles": err.tiles, "jobs": err.job_ids},
        )

    def refuse_tile_in_build(pack_dir: Path, tile: Any) -> None:
        """A pack OrthoStudio XP built stays as it is while its tile is in a build, running or
        queued: the build's end decides what X-Plane shows of the tile."""
        job_id = manager.building_tiles().get(tile.name)
        if job_id is not None and (pack_dir / MANIFEST_NAME).is_file():
            raise TileInBuildError([tile.name], [job_id])

    # which installation serves, and the code it started with: a second launch of the same one,
    # its files unchanged, shows its page; another installation, or this one started before its
    # files changed, is asked to make way (serve.take_over, desktop.engine_here)
    this_engine = {"root": str(package_root()), "pid": os.getpid(), "code": code_mark()}
    state: dict[str, Any] = {
        "jobs": manager,
        "env_factory": env_factory,
        "airports": airports,
        "airports_tried": airports is not None,
        "settings_path": settings_path,
        "doctor": None,
        "doctor_at": 0.0,
        "doctor_read": None,
        # the measure of GET /api/sizes under way, shared by the pages that ask meanwhile
        "sizes": None,
        # and GET /api/disk's, minutes long on a hard disk
        "disk": None,
        # values of config.toml this version could not read, said by the status
        "settings_problems": [],
        # the first run reads what is installed once, then the file answers (see settings())
        "first_run_done": False,
        "ui_dir": Path(ui_dir) if ui_dir is not None else None,
        # when a page last said it was open: the app stops a while after the last one closed
        "presence": Presence(),
        # when the engine's port opened (osxp serve), and whether a page has said it is open
        # since: serve.log says how long the page took to come (orthostudio.startclock)
        "listening_at": None,
        "page_came": False,
    }
    app.state.orthostudio = state

    # -- errors ------------------------------------------------------------------------------

    @app.exception_handler(OsxpError)
    async def _osxp_error(_request: Request, exc: OsxpError) -> JSONResponse:
        return _error_response(exc)

    @app.exception_handler(IncompatibleIndexError)
    @app.exception_handler(UnreadableIndexError)
    async def _store_refused(_request: Request, exc: Exception) -> JSONResponse:
        # a cache a newer version made (SYS_STORE_NEWER), or a damaged one (SYS_STORE_UNREADABLE),
        # said as such: a bare 500 left Disk space blank and the Plan saying the engine did not
        # answer (campaigns, 2026-10-24 and 25)
        return _error_response(wrap(exc))

    @app.exception_handler(RequestValidationError)
    async def _validation(_request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = exc.errors()
        first = errors[0] if errors else {}
        loc = ".".join(str(p) for p in first.get("loc", ()) if p != "body")
        return _plain_error(
            "CFG_VALUE_INVALID",
            f"Field {loc or 'body'}: {first.get('msg', 'invalid value')}.",
            "Fix the field and send the request again.",
            status=422,
        )

    # -- helpers -----------------------------------------------------------------------------

    def settings() -> Any:
        path = Path(state["settings_path"] or config.default_config_path())
        if not state["first_run_done"] and not path.is_file():
            state["first_run_done"] = True
            fresh = _settings_of_a_first_run()
            if fresh is not None:
                return fresh
        problems: list[str] = []
        loaded = config.load_settings(state["settings_path"], problems)
        # Values this version cannot read are left at their default rather than refusing the file
        # (a user came back to an older version and every screen stayed empty, 2026-09-20); the
        # page says which ones, from the status.
        state["settings_problems"] = problems
        return loaded

    def _settings_of_a_first_run() -> Any:
        """The defaults adjusted to what is already installed, written once, or ``None``.

        A pack that brings its own roads, forests and buildings over the whole world (simHeaven
        X-World and its family) answers the overlay question: a user of the X-Plane.Org page who
        never opened Settings had everything drawn twice, ours over theirs (2026-09-20). Written
        to the file, not only shown, so that the page, a build and the command line agree; the
        page then shows *None* chosen, with the pack named beside it. Nothing is written when
        nothing was adjusted, and a file that cannot be written is not an error here.
        """
        xp = resolve_xplane(None, "")
        if xp is None or not packs_of_their_own(xp):
            return None
        fresh = config.Settings()
        chosen = fresh.model_copy(
            update={"essential": fresh.essential.model_copy(update={"overlays": "none"})}
        )
        with contextlib.suppress(OsxpError, OSError):
            config.save_settings(chosen, state["settings_path"])
        return chosen

    def xplane_dir(explicit: str | None = None) -> Path | None:
        return resolve_xplane(explicit, settings().essential.xplane_dir)

    def global_scenery() -> Path | None:
        """X-Plane 12's own scenery, which a flight plan asks square by square; ``None`` when no
        X-Plane folder is known, and then no square is left out for want of it."""
        xp = xplane_dir()
        if xp is None:
            return None
        from orthostudio.install.xplane import global_scenery_dir
        from orthostudio.overlays.source import resolve_global_scenery_dir

        return resolve_global_scenery_dir(global_scenery_dir(xp))

    # The Plan's flight plan: the name and the X-Plane folder are read on each request, so a change
    # in Settings counts at once, and nothing is asked of simbrief.com until the button is pressed.
    app.include_router(
        simbrief_router(
            lambda: settings().essential.simbrief_user, global_scenery_of=global_scenery
        )
    )

    # OrthoStudio XP Live's button in the top bar, where Live is (switched on in live.toml): whether
    # it streams, and a click opening its window (orthostudio/live/app_start.py).
    with contextlib.suppress(ImportError):
        from orthostudio.live.app_start import osxp_router

        app.include_router(osxp_router())

    def airport_index() -> Any:
        if state["airports"] is None and not state["airports_tried"]:
            state["airports_tried"] = True
            # The tests never build the 383 MB index of a real X-Plane.
            if not os.environ.get("OSXP_API_NO_AIRPORTS"):
                state["airports"] = default_airport_index(xplane_dir())
        return state["airports"]

    doctor_lock = threading.Lock()

    def doctor_checks() -> list[dict[str, Any]]:
        """The doctor's checks, kept :data:`DOCTOR_TTL_S` unless what they read of the data
        folder changed meanwhile (:func:`_doctor_reads`): its disk plugged back, the banner still
        said "not working: disk" for up to a minute, and the page reads the status only when
        something happens (a campaign, 2026-10-25).

        One run at a time: a status asked while the checks run waits for them and takes their
        answer. Each ran them again, and on a disk not read yet with a cache of 300 tiles the
        checks took 8 s alone and up to 30 s side by side (a campaign, 2026-10-25)."""
        with doctor_lock:
            now = time.monotonic()
            reads = _doctor_reads()
            if (
                state["doctor"] is None
                or now - state["doctor_at"] > DOCTOR_TTL_S
                or reads != state["doctor_read"]
            ):
                report = run_doctor(offline=True, xplane=xplane_dir())
                for name, took in report.took_s.items():
                    if took > SLOW_S:  # the status waits for them (orthostudio.startclock)
                        log.info("the doctor's %s check took %.1f s", name, took)
                state["doctor"] = [c.to_dict() for c in report.checks]
                state["doctor_at"] = now
                state["doctor_read"] = reads
            return list(state["doctor"])

    def job_or_404(job_id: str) -> Job | JSONResponse:
        job = manager.get(job_id)
        if job is None:
            return _plain_error(
                "SYS_WORKING_DIR_INVALID",
                f"No job {job_id}.",
                "List the jobs with GET /api/jobs.",
                status=404,
            )
        return job

    # -- status, providers -------------------------------------------------------------------

    def stop_work() -> list[str]:
        """What quitting stops before the engine goes, for ``POST /api/quit`` and the app's
        update alike: the builds, the waiting ones first so that none starts when the running one
        stops (``JobManager.cancel_all``), and what runs of the clouds (an Apply ends what it
        began). The ids of the builds cancelled."""
        cancelled = manager.cancel_all()
        clouds.tasks.end()
        return cancelled

    if updater is not None:
        state["update"] = updater

    def update_installer() -> self_update.Installer:
        """The page's *Install and relaunch* (``orthostudio.self_update``), made at its first use:
        the home it writes in is read then, as every other path of the engine is, and what earlier
        tries left is taken away. Only an engine that ``osxp serve`` started can quit for it, and
        only an app its installer put in place, where it can be written, can be replaced."""
        if "update" not in state:
            from orthostudio.desktop import log_path

            loop = asyncio.get_running_loop()

            def quit_app() -> None:
                # Live first, as the Windows installer asks it (stop_running.pas): its pack's line
                # is unchecked as it goes; then what POST /api/quit stops, then the engine
                _ask_live_to_quit()
                stop_work()
                if shutdown is not None:
                    loop.call_soon_threadsafe(loop.call_later, 0.3, shutdown)

            here = self_update.installed_here() if shutdown is not None else None
            # aside, never on the loop: a copy left whole beside the app is 300 MB to take away
            threading.Thread(
                target=self_update.tidy, args=(osxp_home(), here), name="update-tidy", daemon=True
            ).start()
            state["update"] = self_update.Installer(
                home=osxp_home(),
                here=here,
                log=log_path(),
                running=what_quitting_stops,
                quit_app=quit_app,
            )
        installer: self_update.Installer = state["update"]
        return installer

    def what_quitting_stops() -> self_update.Running:
        """What the app's quitting would stop now: a build running or waiting, Live at work (a
        stream, or a region's install), and whether X-Plane flies with it, which Live's own status
        says and the page's question too."""
        live = _live_status() or {}
        at_work = bool(live.get("busy"))
        checks = live.get("checks")
        flying = at_work and isinstance(checks, dict) and bool(checks.get("xplane_running"))
        return self_update.Running(build=manager.active() is not None, live=at_work, flying=flying)

    def offered(installer: Any) -> dict[str, Any]:
        return self_update.offer(
            osxp_home(),
            __version__,
            ask=settings().expert.check_updates,
            installable=installer.here is not None,
            busy=installer.busy(),
        )

    @app.get("/api/update")
    async def update_check() -> dict[str, Any]:
        """What the new version's banner says: :func:`orthostudio.self_update.offer`."""
        return await asyncio.to_thread(offered, update_installer())

    app.include_router(later_router())

    @app.post("/api/update/install", status_code=202)
    async def update_install(req: UpdateInstallRequest) -> Any:
        """*Install and relaunch*: the newer version downloaded, made ready, handed over, and the
        app quits (``orthostudio.self_update``). The try's state is the answer: ``ask`` while a
        build or Live runs that the app's quitting would stop, unless ``force`` (the page has
        asked); a try already under way goes on, and its state is the answer."""
        installer = update_installer()
        now = await asyncio.to_thread(offered, installer)
        refused = install_refused(now)
        if refused is not None:
            return refused
        # asking Live whether it is at work takes up to 1.5 s: never on the loop
        await asyncio.to_thread(installer.start, now["latest"], force=req.force)
        return installer.status()

    @app.get("/api/update/install")
    async def update_install_state() -> dict[str, Any]:
        """Where the page's *Install and relaunch* is (``self_update.Installer.status``)."""
        return update_installer().status()

    @app.delete("/api/update/install")
    async def update_install_cancel() -> dict[str, Any]:
        """The page's *Cancel* while the new version is made ready."""
        return {"cancelled": update_installer().cancel()}

    @app.get("/api/status")
    async def status(request: Request) -> dict[str, Any]:
        """What this machine looks like, for the page's screens and its status bar. What takes
        time runs side by side in worker threads, never on the loop: listing the processes there
        held every other request of the page. The sizes of the store and of the downloaded images
        are ``GET /api/sizes``, measured apart: on Windows each file of the store is opened, and
        some users saw the menu alone while the page waited for them (2026-09-22)."""
        xp = await asyncio.to_thread(_timed("X-Plane folder", xplane_dir))

        def library_count() -> int:
            # tiles, not rows: an installed OrthoStudio XP tile has an ortho row and an overlay row
            lib = default_library_path()
            if not lib.is_file():
                return 0
            with Library(lib) as library:
                return len({r.tile for r in library.list(kind="ortho")})

        root = data_root()
        checks, running, others, own, missing, tiles_real, count = await asyncio.gather(
            asyncio.to_thread(_timed("checks", doctor_checks)),
            asyncio.to_thread(
                _timed("X-Plane running", lambda: xp is not None and xplane_running())
            ),
            asyncio.to_thread(_timed("other X-Planes", lambda: other_xplane_dirs(xp))),
            asyncio.to_thread(
                _timed("packs of their own", lambda: [] if xp is None else packs_of_their_own(xp))
            ),
            asyncio.to_thread(_timed("data folder", data_root_missing)),
            # a network drive that stopped answering holds this one, not the loop (a review,
            # 2026-10-05)
            asyncio.to_thread(_timed("data folder links", lambda: _real_path(root / "tiles"))),
            asyncio.to_thread(_timed("library count", library_count)),
        )
        home = osxp_home()
        active = manager.active()
        return {
            "version": __version__,
            "api_level": API_LEVEL,
            "xplane": {
                "path": None if xp is None else str(xp),
                "detected": xp is not None,
                "running": running,
                # a user installed a tile into an X-Plane 12 he had forgotten (2026-09-17)
                "others": [str(p) for p in others],
                # packs that bring their own roads, forests and buildings: the Settings question
                # about the overlays answers itself when one of them is there (2026-09-20)
                "packs_of_their_own": own,
            },
            "doctor": checks,
            "settings_problems": list(state["settings_problems"]),
            "home": str(home),
            # the page writes the paths under it with "~"
            "user_home": str(Path.home()),
            # where the tiles and the downloads go: an external disk may be unplugged. Its tiles
            # folder also with its links followed: a tile built without installing it is listed
            # under that form, and the Library calls both the atelier (a review, 2026-10-05)
            "data_dir": {
                "path": str(root),
                "chosen": root != home,
                "present": missing is None,
                "tiles_real": tiles_real,
            },
            "library_count": count,
            "language": _language(request),
            "active_job": None if active is None else active.id,
            "platform": platform_name(),
            # the settings this computer does not offer, which the page leaves out
            "settings_not_here": [] if opencv.HALVES else ["expert.clouds_half_processor"],
            "can_quit": shutdown is not None,
            "engine": this_engine,
        }

    @app.get("/api/sizes")
    async def sizes() -> dict[str, Any]:
        """The bytes of the store and of the downloaded images on the disk, for the status bar,
        which shows them when they come: no screen waits for them (``GET /api/status``). Pages
        that ask while a measure runs share it."""
        task = state["sizes"]
        if task is None or task.done():
            task = state["sizes"] = asyncio.ensure_future(asyncio.to_thread(_sizes))
        return await asyncio.shield(task)

    @app.get("/api/engine")
    async def engine() -> dict[str, Any]:
        """Which OrthoStudio XP serves this port, answered at once: a second launch of the app
        recognises the running one with it (``serve.running_osxp``). ``/api/status`` measured the
        store and listed the processes first, which took longer on Windows than the launch waited,
        and the app showed nothing (2026-09-17)."""
        active = manager.active()
        return {
            "version": __version__,
            "api_level": API_LEVEL,
            "can_quit": shutdown is not None,
            "active_job": None if active is None else active.id,
            "engine": this_engine,
        }

    @app.post("/api/presence")
    async def presence() -> dict[str, Any]:
        """A page is open. The app started from its icon stops a while after the last word from a
        page, unless a build runs or waits (``orthostudio.api.presence``). The first word after
        the engine started says in ``serve.log`` how long the page took to come once the port
        was open (``orthostudio.startclock``)."""
        state["presence"].seen()
        listened = state["listening_at"]
        if not state["page_came"] and listened is not None:
            state["page_came"] = True
            log.info("its page is open, %.1f s after its port opened", time.time() - listened)
        return {"ok": True}

    @app.post("/api/quit")
    async def quit_engine(req: QuitRequest) -> Any:
        """Stop OrthoStudio XP from the page: a running build only when the page confirmed
        it (``force``)."""
        if shutdown is None:
            return _plain_error(
                "SYS_NOT_STOPPABLE",
                "This OrthoStudio XP was not started by osxp serve: the page cannot stop it.",
                "Stop it where it was started.",
                status=409,
            )
        active = manager.active()
        if active is not None and not req.force:
            return _plain_error(
                "SYS_BUSY",
                f"A build is running ({active.id}): quitting OrthoStudio XP stops it.",
                "Wait for the build to finish, or confirm that it may stop.",
                status=409,
            )
        cancelled = await asyncio.to_thread(stop_work)
        active_id = None if active is None else active.id
        # after the answer has left: the page learns that OrthoStudio XP is stopping
        asyncio.get_running_loop().call_later(0.3, shutdown)
        return {
            "stopping": True,
            "cancelled": active_id,
            "queued_cancelled": [job_id for job_id in cancelled if job_id != active_id],
        }

    def reveal_roots() -> list[Path]:
        """What the page may show in the file manager: OrthoStudio XP's folder, its data folder,
        the X-Plane folder and the folders of the library's tiles (an Ortho4XP tile lives
        elsewhere)."""
        roots = [osxp_home(), data_root()]
        xp = xplane_dir()
        if xp is not None:
            roots.append(xp)
        lib = default_library_path()
        if lib.is_file():
            with Library(lib) as library:
                roots.extend(r.path for r in library.list())
        return roots

    @app.post("/api/reveal")
    async def reveal_path(req: RevealRequest) -> Any:
        """Show a folder or a file of OrthoStudio XP, of X-Plane or of a library tile in the
        file manager."""
        target = Path(req.path).expanduser()
        roots = await asyncio.to_thread(reveal_roots)

        def within(root: Path) -> bool:
            try:
                target.resolve().relative_to(root.expanduser().resolve())
            except (OSError, ValueError):
                return False
            return True

        if not target.is_absolute() or not any(within(r) for r in roots):
            return _plain_error(
                "SYS_FORBIDDEN_PATH",
                f"{target} is not a folder of OrthoStudio XP, of X-Plane or of a tile of the "
                "library.",
                "The page only shows the folders OrthoStudio XP works with.",
                status=403,
            )
        if not target.exists():
            return _plain_error(
                "SYS_WORKING_DIR_INVALID",
                f"{target} does not exist (any more).",
                "Refresh the page: the folder may have been moved or deleted.",
                status=404,
            )
        show = reveal if reveal is not None else reveal_in_file_manager
        await asyncio.to_thread(show, target)
        return {"revealed": str(target)}

    dialog_open = asyncio.Lock()

    @app.post("/api/choose-folder")
    async def choose_folder_route(req: ChooseFolderRequest) -> Any:
        """Ask for a folder in the Finder, the File Explorer or the Linux file manager's dialog, on
        the computer OrthoStudio XP runs on (a user asked for a button instead of typing the X-Plane
        folder, 2026-09-15). ``{path}``, ``null`` when the user cancelled."""
        if dialog_open.locked():
            return _plain_error(
                "SYS_BUSY",
                "A folder dialog is already open.",
                "Answer it (it may be behind another window), then try again.",
                status=409,
            )
        start = Path(req.start).expanduser() if req.start else None
        if start is not None and not start.is_dir():
            start = None
        ask = folder_dialog if folder_dialog is not None else choose_folder
        async with dialog_open:
            try:
                chosen = await asyncio.to_thread(ask, req.prompt, start)
            except (OSError, subprocess.SubprocessError) as exc:
                return _plain_error(
                    "SYS_NO_FOLDER_DIALOG",
                    f"No folder dialog could be opened on this computer ({exc}).",
                    "Type the folder's path in the field (on Linux, installing zenity gives the "
                    "button its dialog).",
                    status=501,
                )
        return {"path": None if chosen is None else str(chosen)}

    @app.get("/api/providers")
    async def providers() -> list[dict[str, Any]]:
        # the registry's order (Bing Maps, then Esri), then the sources the user added
        return [provider_json(p) for p in (await asyncio.to_thread(load_registry)).values()]

    # -- the sources a user adds ---------------------------

    @app.post("/api/sources", status_code=201)
    async def add_source(req: SourceRequest) -> Any:
        """Add an imagery source of the user's to ``$OSXP_HOME/sources.toml``: OrthoStudio XP does
        not ship it, and its terms of use apply to that user."""

        def run() -> dict[str, Any]:
            checked = check_source_template(req.url_template)
            sources, _problems = read_user_sources()
            code = new_source_code(req.name, sources)
            name = req.name.strip()
            source = Provider(
                code=code,
                name=name,
                attribution=name,
                url_template=checked.url_template,
                max_zl=req.max_zl,
                max_in_flight=USER_SOURCE_IN_FLIGHT,
                custom=True,
            )
            save_user_sources({**sources, code: source})
            return provider_json(source)

        return await asyncio.to_thread(run)

    @app.get("/api/photo-sample")
    async def photo_sample(
        provider: str = Query("BI"),
        lat: float = Query(...),
        lon: float = Query(...),
        zl: int = Query(15, ge=10, le=18),
    ) -> Any:
        """One image of a provider where the page is looking, for the colours preview.

        The Settings screen shows what a tile will look like before a build downloads gigabytes
        (a user asked for the colours, 2026-09-18). One tile of the provider's own grid, at a
        modest zoom, cached by the browser; the answer is the image itself.
        """
        registry = await asyncio.to_thread(load_registry)
        source = registry.get(provider)
        if source is None:
            raise OsxpError(
                "CFG_VALUE_INVALID",
                context={"name": "provider", "value": provider, "type": "str", "range": "-"},
                message=f"No imagery source with the code {provider!r}.",
                remedy="Choose one of the sources of the Plan.",
            )
        level = min(zl, source.max_zl)
        x, y = wgs84_to_tile(lat, lon, level)
        url = tile_url(source, int(x), int(y), level)
        request = FetchRequest(key="photo-sample", url=url, host_group="photo-sample")
        if source_fetch is not None:
            result = await source_fetch(request)
        else:
            client = TileClient()
            try:
                result = await client.fetch(request)
            finally:
                await client.aclose()
        kind = image_kind(result.body) if result.status == 200 else None
        # Over open water Bing answers its own "no imagery" tile, 1033 bytes of flat grey with a
        # crossed-out picture on it, rather than a 404. Drawn as it came, the page showed it twice
        # under the words "the ground where the map is looking", and a user read that as a broken
        # preview (2026-09-20). The registry already holds the signals of such a tile, which the
        # build has always used to fall back to the parent level; the page says "no image here".
        empty = is_placeholder(source, result.headers, result.body) if kind else None
        if empty:
            raise OsxpError(
                "IMG_TILE_PLACEHOLDER",
                context={"provider": provider, "chunk": f"{level}/{int(x)}/{int(y)}"},
                message=f"{source.name} has no photo at this place.",
                remedy="Look at another place on the map; the colours still apply to a build.",
            )
        if kind is None:
            # NET_UNAVAILABLE stood here, which is not a code this program has: raising it threw
            # a ValueError out of the route, so a provider that answered nothing gave a traceback
            # rather than the error this line meant to give (2026-09-20). The host, not the whole
            # address, since a source of one's own can carry a key in it.
            raise OsxpError(
                "NET_UNEXPECTED_STATUS",
                context={
                    "provider": provider,
                    "status": str(result.status),
                    "url": url.split("/")[2] if "//" in url else provider,
                },
            )
        return Response(
            content=result.body,
            media_type=f"image/{kind}",
            headers={"Cache-Control": "private, max-age=3600"},
        )

    @app.post("/api/sources/test")
    async def try_source(req: SourceTestRequest) -> Any:
        """Ask for one tile through an address before it is added: at zoom 15 (or the source's
        maximum) at ``lat``/``lon``, the place the page is looking at."""
        checked = check_source_template(req.url_template)
        zl = min(15, req.max_zl)
        x, y = wgs84_to_tile(req.lat, req.lon, zl)
        url = tile_url(checked, int(x), int(y), zl)
        request = FetchRequest(key="source-test", url=url, host_group="source-test")
        if source_fetch is not None:
            result = await source_fetch(request)
        else:
            client = TileClient()
            try:
                result = await client.fetch(request)
            finally:
                await client.aclose()
        kind = image_kind(result.body) if result.status == 200 else None
        return {
            "ok": kind is not None,
            "status": result.status,
            "image": kind,
            "bytes": len(result.body),
            "url": url,
            "error": result.error,
        }

    @app.delete("/api/sources/{code}")
    async def remove_source(code: str) -> Any:
        """Remove a source the user added. Refused while a build under way or waiting uses it,
        or a zone does; step 1's saved source goes back to Bing Maps when it was this one."""

        def run() -> dict[str, Any] | JSONResponse:
            sources, _problems = read_user_sources()
            if code not in sources:
                return _plain_error(
                    "CFG_PROVIDER_UNKNOWN",
                    f"{code} is not a source you added.",
                    "Only the sources you added can be removed; list them in the Plan, step 1.",
                    status=404,
                )
            for job in manager.list():
                if job.finished:
                    continue
                used = any(
                    spec.provider == code
                    or any(entry[2] == code for entry in spec.config.get("zone_list") or [])
                    for spec in job.specs
                )
                if used:
                    return _plain_error(
                        "SYS_BUSY",
                        f"The build {job.id} uses the source {code}.",
                        "Wait for that build to end (see Works), or cancel it, then remove the "
                        "source again.",
                        status=409,
                    )
            saved = read_saved_zones(default_zones_path())
            zones = [zone.name or zone.id for zone in saved.zones if zone.provider == code]
            if zones:
                return _plain_error(
                    "SYS_SOURCE_IN_USE",
                    f"The source {code} is the imagery of zone(s) {', '.join(zones)}.",
                    "Give those zones another source (the Plan, step 2), then remove it again.",
                    status=409,
                    context={"zones": zones},
                )
            save_user_sources({k: v for k, v in sources.items() if k != code})
            reset = None
            current = settings()
            if current.essential.provider == code:
                data = current.model_dump(mode="json")
                data["essential"]["provider"] = "BI"
                config.save_settings(config.settings_from_dict(data), state["settings_path"])
                reset = "BI"
            # the profiles that take it take Bing too: one made current again would bring it back
            with contextlib.suppress(OsxpError, OSError):
                kept = read_profiles()
                others = config_profiles.replace_provider(kept, code, "BI")
                if others != kept:
                    config_profiles.save_profiles(others, profiles_path())
            return {"removed": code, "settings_provider": reset}

        return await asyncio.to_thread(run)

    # -- settings ----------------------------------------------------------------------------

    def new_data_dir(value: str | None, xplane: str | None) -> str | None:
        """The data folder to save: ``None`` for OrthoStudio XP's own folder, else a folder
        ``check_data_dir`` accepts. Nothing is moved: what was downloaded before stays where it is
        (the user who asked would delete it, 2026-09-15)."""
        if value is None:
            return None
        xp = resolve_xplane(None, xplane)
        scenery = None if xp is None else custom_scenery_dir(xp)
        folder = check_data_dir(value, custom_scenery=scenery)
        home = osxp_home()
        with contextlib.suppress(OSError):
            home = home.resolve()
        return None if folder == home else str(folder)

    @app.get("/api/settings")
    async def get_settings() -> Any:
        return settings().model_dump(mode="json")

    async def checked_settings(body: Mapping[str, Any]) -> Any:
        """The settings a page sends, as they will be saved, or the error to answer: what Save
        checks, and *Save as a new profile* too."""
        try:
            s = config.settings_from_dict(body)
        except ValueError as exc:
            raise OsxpError(
                "CFG_VALUE_INVALID",
                context={"name": "settings", "value": "-", "type": "-", "range": "-"},
                message=f"Settings rejected: {exc}",
                remedy="See GET /api/settings/schema for the accepted values.",
            ) from None
        previous = settings().essential
        before = previous.xplane_dir
        # checked when it changes: the other settings save while the disk of X-Plane is unplugged
        if s.essential.xplane_dir and s.essential.xplane_dir != before:
            from orthostudio.api.specs import check_xplane_dir

            xp = str(check_xplane_dir(s.essential.xplane_dir))
            essential = s.essential.model_copy(update={"xplane_dir": xp})
            s = s.model_copy(update={"essential": essential})
        data_dir = (s.essential.data_dir or "").strip() or None
        if data_dir != previous.data_dir:
            if manager.active() is not None:
                return _plain_error(
                    "SYS_BUSY",
                    "A build is running or waiting, and the data folder changes between builds.",
                    "Wait for the builds to finish, or cancel them, then save again.",
                    status=409,
                )
            data_dir = await asyncio.to_thread(new_data_dir, data_dir, s.essential.xplane_dir)
        return s.model_copy(
            update={"essential": s.essential.model_copy(update={"data_dir": data_dir})}
        )

    def settings_saved(s: Any, xplane_before: str | None) -> None:
        state["doctor"] = None
        if s.essential.xplane_dir != xplane_before and state["airports"] is None:
            # The airport search failed without X-Plane: it tries again with the folder just chosen.
            state["airports_tried"] = False

    @app.put("/api/settings")
    async def put_settings(body: dict[str, Any], profile: str | None = None) -> Any:
        """The settings saved, and kept by the current profile. ``profile`` is the one the page's
        Save names: another being current now, nothing is saved (``check_current``)."""
        async with settings_lock:
            if profile is not None:
                try:
                    config_profiles.check_current(read_profiles(), profile)
                except ProfileError as err:
                    return profile_error(err)
                except (OsxpError, OSError):
                    pass  # a profiles' file that cannot be read stops no save, as below
            before = settings().essential.xplane_dir
            s = await checked_settings(body)
            if isinstance(s, JSONResponse):
                return s
            config.save_settings(s, state["settings_path"])
            # what was saved is the current profile's from now on; the settings are saved
            # whatever becomes of the profiles' file
            try:
                kept = read_profiles()
                if kept.entries:
                    config_profiles.save_profiles(
                        config_profiles.remember(kept, s), profiles_path()
                    )
            except (OsxpError, OSError) as exc:
                log.warning("the current profile could not keep the settings saved: %s", exc)
            settings_saved(s, before)
            return s.model_dump(mode="json")

    @app.get("/api/settings/schema")
    async def settings_schema() -> Any:
        return config.settings_schema()

    # -- profiles ----------------------------------------------------------------------------

    def profiles_path() -> Path:
        return config_profiles.default_profiles_path(state["settings_path"])

    def read_profiles() -> config_profiles.Profiles:
        return config_profiles.load_profiles(profiles_path())

    def current_profile() -> str | None:
        """The name of the current profile, for a build's record; ``None`` when there is none to
        name (``Profiles.named``) or its file cannot be read (a build is not refused over it)."""
        try:
            return read_profiles().named
        except (OsxpError, OSError):
            return None

    def profile_error(err: ProfileError) -> JSONResponse:
        return _plain_error(
            err.code, err.message, err.remedy, status=err.status, context=err.context
        )

    @app.get("/api/profiles")
    async def get_profiles() -> Any:
        return read_profiles().answer()

    @app.post("/api/profiles", status_code=201)
    async def post_profile(req: NewProfileRequest) -> Any:
        """*Save as a new profile*: the settings sent, checked as Save checks them, saved and kept
        under ``name``, which becomes current; the profile left keeps what it held."""
        async with settings_lock:
            kept = read_profiles()
            before = settings()
            s = await checked_settings(req.settings)
            if isinstance(s, JSONResponse):
                return s
            try:
                kept = config_profiles.create(kept, req.name, before, s, req.first_name)
            except ProfileError as err:
                return profile_error(err)
            config_profiles.save_profiles(kept, profiles_path())
            config.save_settings(s, state["settings_path"])
            settings_saved(s, before.essential.xplane_dir)
            return {"settings": s.model_dump(mode="json"), **kept.answer()}

    @app.post("/api/profiles/current")
    async def post_profile_current(req: ProfileRequest) -> Any:
        """``name`` made current: its settings are saved as the settings, what belongs to this
        computer kept (``COMPUTER_SETTINGS``); the profile left keeps what it held."""
        async with settings_lock:
            try:
                kept, s, problems = config_profiles.switch(read_profiles(), req.name, settings())
            except ProfileError as err:
                return profile_error(err)
            config_profiles.save_profiles(kept, profiles_path())
            config.save_settings(s, state["settings_path"])
            return {"settings": s.model_dump(mode="json"), "problems": problems, **kept.answer()}

    @app.post("/api/profiles/rename")
    async def post_profile_rename(req: ProfileRenameRequest) -> Any:
        async with settings_lock:
            try:
                kept = config_profiles.rename(read_profiles(), req.name, req.new_name)
            except ProfileError as err:
                return profile_error(err)
            config_profiles.save_profiles(kept, profiles_path())
            return kept.answer()

    @app.post("/api/profiles/delete")
    async def post_profile_delete(req: ProfileRequest) -> Any:
        """``name`` deleted; the current one deleted, the first of the others becomes current and
        its settings are saved. The tiles built with it are not touched."""
        async with settings_lock:
            now = settings()
            try:
                kept, s, problems = config_profiles.delete(read_profiles(), req.name, now)
            except ProfileError as err:
                return profile_error(err)
            config_profiles.save_profiles(kept, profiles_path())
            if s is not None:
                config.save_settings(s, state["settings_path"])
            shown = s if s is not None else now
            return {
                "settings": shown.model_dump(mode="json"),
                "problems": problems,
                **kept.answer(),
            }

    # -- airports ----------------------------------------------------------------------------

    def _no_index() -> JSONResponse:
        return _plain_error(
            "SYS_RESOURCE_MISSING",
            "The airport index is not available on this machine.",
            "Set the X-Plane folder in Settings (apt.dat is needed), or give tiles.",
            status=503,
        )

    @app.get("/api/airports")
    async def airports_search(q: str = "", limit: int = 10) -> Any:
        q = q.strip()[:64]
        limit = max(1, min(50, limit))
        index = await asyncio.to_thread(airport_index)
        if index is None:
            return _no_index()
        if not q:
            return []
        rows = await asyncio.to_thread(index.search, q, limit)
        return [{"icao": a.icao, "name": a.name, "lat": a.lat, "lon": a.lon} for a in rows]

    @app.get("/api/airports/in")
    async def airports_in(
        west: float,
        south: float,
        east: float,
        north: float,
        limit: int = 400,
        icao_only: bool = False,
    ) -> Any:
        """The airports of a rectangle, for the map's layer (a user asked to see whether a square
        holds the airport he wants, 2026-09-19). Read from the index shipped with the app: no
        request leaves the machine, and it works over the aerial imagery."""
        index = await asyncio.to_thread(airport_index)
        if index is None:
            return _no_index()
        try:
            rows = await asyncio.to_thread(
                index.in_bounds,
                west,
                south,
                east,
                north,
                limit=max(1, min(2000, limit)),
                icao_only=icao_only,
            )
        except TypeError:  # an index of an older shape (the tests' own) knows no icao_only
            rows = await asyncio.to_thread(
                index.in_bounds, west, south, east, north, limit=max(1, min(2000, limit))
            )
        return [
            {
                "icao": a.icao,
                "name": a.name,
                "lat": a.lat,
                "lon": a.lon,
                "kind": getattr(a, "kind", "land"),
            }
            for a in rows
        ]

    @app.get("/api/airports/{icao}")
    async def airport_get(icao: str) -> Any:
        index = await asyncio.to_thread(airport_index)
        if index is None:
            return _no_index()
        a = await asyncio.to_thread(index.get, icao.strip().upper()[:7])
        if a is None:
            return _plain_error(
                "CFG_LATLON_INVALID", f"Airport {icao} is unknown.", "Check the ICAO code.",
                status=404,
            )  # fmt: skip
        return {"icao": a.icao, "name": a.name, "lat": a.lat, "lon": a.lon}

    # -- plan, jobs --------------------------------------------------------------------------

    def _specs(req: PlanRequest, *, install: bool, left_out: list[str] | None = None) -> list[Any]:
        return make_specs(
            req,
            settings=settings(),
            install=install,
            airports=airport_index() if req.airport is not None else None,
            config_module=config,
            left_out=left_out,
        )

    @app.post("/api/plan")
    async def plan(req: PlanRequest) -> Any:
        from orthostudio.estimate import estimate

        def run() -> dict[str, Any]:
            sea: list[str] = []
            specs = _specs(req, install=False, left_out=sea)
            factory = state["env_factory"]
            env = None
            if factory is not None:
                from orthostudio.api.jobs import _call_env_factory

                env = _call_env_factory(factory, specs)
            try:
                # the airports a build makes sharper, placed for a tile whose map data is not
                # read yet; X-Plane's list is asked only then, and a list that cannot be had
                # (no apt.dat, a disk error while it is made) leaves them uncounted, never the
                # Plan unanswered
                airports = None
                if any(
                    s.config.get("cover_airports_with_highres") in ("True", "ICAO") for s in specs
                ):
                    try:
                        airports = airport_index()
                    except (OsxpError, OSError, sqlite3.Error) as exc:
                        log.info("the Plan counts no airport of X-Plane's list: %s", exc)
                est = estimate(specs, online=req.online, env=env, airports=airports)
            finally:
                if isinstance(env, BuildEnv):
                    env.close()  # each plan opened the store's index and left it open
            answer = plan_answer(est, specs)
            # its replaced clouds that this build may show as photographed again
            cs = custom_scenery_dir(xp) if (xp := xplane_dir()) is not None else None
            back = [
                te.tile
                for te in est.tiles
                if puts_back(
                    TileRef.parse(te.tile),
                    next((n.key for n in te.nodes if n.role == "textures"), None),
                    custom_scenery=cs,
                )
            ]
            if back:
                answer["warnings"].append(
                    {
                        "code": "CLOUD_PUT_BACK",
                        "severity": "info",
                        "context": {"tiles": " ".join(back)},
                    }
                )
            if sea:  # left out, said as a line of its own (SYS_TILES_OPEN_SEA)
                answer["warnings"].append(
                    {
                        "code": "SYS_TILES_OPEN_SEA",
                        "severity": "info",
                        "context": {"tiles": " ".join(sea)},
                    }
                )
            return answer

        return await asyncio.to_thread(run)

    # the cloud mode: its tasks are the engine's, and Apply one of them. A tile's folder is the
    # cloud mode's only while nothing else holds it: a build, waiting for one, a filing; each of
    # them lets its cloud tasks end before it takes the folder (``Tasks.end``)
    def taken_now() -> dict[str, str]:
        out = {
            tile: "in_build" if how == "running" else "queued"
            for tile, how in manager.building_states().items()
        }
        filed = filing_progress.get("tile") if filing_lock.locked() else None
        if filed:
            out.setdefault(filed, "filing")
        for tile in list(deleting_now):
            out.setdefault(tile, "deleting")
        for tile in list(night_now.values()):
            out.setdefault(tile, "night")
        return out

    cloud_routes, clouds = clouds_router(
        CloudHooks(
            custom_scenery=lambda: (
                custom_scenery_dir(xp) if (xp := xplane_dir()) is not None else None
            ),
            taken=taken_now,
            changed=lambda folder: _measure_again([folder]),
        )
    )
    manager.make_way = lambda tiles: clouds.tasks.end(set(tiles))
    state["clouds"] = clouds  # what runs of the clouds keeps the engine up, as a build does
    app.include_router(cloud_routes)

    @app.post("/api/jobs", status_code=201)
    async def post_job(req: JobRequest) -> Any:
        def specs_and_profile() -> tuple[list[Any], str | None]:
            return _specs(req, install=req.install), current_profile()

        specs, profile = await asyncio.to_thread(specs_and_profile)
        request = req.model_dump(mode="json", exclude={"queue"})
        if profile is not None:
            # the profile the build takes its settings from, which Works names
            request["profile"] = profile
        if deleting.locked():
            return busy_deleting()
        if tiles_changing():
            return busy_changing()
        try:
            job = manager.start(specs, install=req.install, request=request, queue=req.queue)
        except JobBusyError as busy:
            return _plain_error(
                "SYS_BUSY",
                f"A build is already running ({busy}).",
                "Wait for it to finish, or cancel it.",
                status=409,
            )
        except TileInBuildError as err:
            return tile_in_build(err, "a tile is in one build at a time.")
        position = manager.queue_position(job.id)
        return {"job_id": job.id, "status": job.status, "queue_position": position}

    @app.get("/api/jobs")
    async def list_jobs() -> list[dict[str, Any]]:
        return [j.summary() for j in manager.list()]

    @app.post("/api/jobs/clear")
    async def clear_jobs() -> dict[str, Any]:
        return {"removed": await asyncio.to_thread(manager.forget_finished)}

    @app.delete("/api/jobs/{job_id}")
    async def forget_job(job_id: str) -> Any:
        """Remove one finished build from the list, its progress and its journal with it. The
        tiles it built stay, in the Library and in X-Plane. A build running or waiting is
        refused: cancel it first."""
        job = job_or_404(job_id)
        if isinstance(job, JSONResponse):
            return job
        if not await asyncio.to_thread(manager.forget, job_id):
            return _plain_error(
                "SYS_BUSY",
                f"Job {job_id} is {job.status}.",
                "Only a build that has finished can leave the list; cancel it first.",
                status=409,
            )
        return {"job_id": job_id, "removed": True}

    @app.get("/api/jobs/{job_id}")
    async def get_job(job_id: str) -> Any:
        job = job_or_404(job_id)
        if isinstance(job, JSONResponse):
            return job
        return job.state()

    @app.post("/api/jobs/{job_id}/cancel")
    async def cancel_job(job_id: str) -> Any:
        job = job_or_404(job_id)
        if isinstance(job, JSONResponse):
            return job
        if not manager.cancel(job_id):
            return _plain_error(
                "SYS_BUSY", f"Job {job_id} is already {job.status}.", "Nothing to cancel.",
                status=409,
            )  # fmt: skip
        return {"job_id": job.id, "status": job.status, "cancel_requested": True}

    @app.post("/api/jobs/{job_id}/retry", status_code=201)
    async def retry_job(job_id: str, req: RetryRequest | None = None) -> Any:
        req = req or RetryRequest()
        job = job_or_404(job_id)
        if isinstance(job, JSONResponse):
            return job
        # the same build, in the folders chosen now (data folder, X-Plane, patches): the data
        # folder's disk is checked as for a new build, not found by an internal error at its start
        where = await asyncio.to_thread(
            where_now,
            settings(),
            install=job.install,
            xplane_dir=(job.request or {}).get("xplane_dir"),
            global_scenery=any(spec.overlay or spec.xp12_rasters for spec in job.specs),
        )
        if deleting.locked():
            return busy_deleting()
        if tiles_changing():
            return busy_changing()
        try:
            new = manager.retry(job_id, where=where, queue=req.queue)
        except JobBusyError as busy:
            return _plain_error(
                "SYS_BUSY",
                f"A build is already running ({busy}).",
                "Wait for it to finish, or cancel it.",
                status=409,
            )
        except TileInBuildError as err:
            return tile_in_build(err, "a tile is in one build at a time.")
        return {
            "job_id": new.id,
            "status": new.status,
            "retry_of": job.id,
            "queue_position": manager.queue_position(new.id),
        }

    async def _stream(job: Job, after: int) -> AsyncIterator[str]:
        yield "retry: 2000\n\n"
        seq = after
        last = time.monotonic()
        delay = SSE_POLL_MIN_S
        while True:
            finished = job.finished
            events = job.events(seq)
            if events:
                for e in events:
                    seq = e["seq"]
                    yield sse_message(e)
                last = time.monotonic()
                delay = SSE_POLL_MIN_S
                if events[-1]["event"] == "finished":
                    return
                continue
            if finished:
                return
            if time.monotonic() - last >= SSE_KEEPALIVE_S:
                yield ": keepalive\n\n"
                last = time.monotonic()
            await asyncio.sleep(delay)
            delay = min(SSE_POLL_MAX_S, delay * 1.5)

    @app.get("/api/jobs/{job_id}/events")
    async def job_events(job_id: str, request: Request, after: int = 0) -> Any:
        job = job_or_404(job_id)
        if isinstance(job, JSONResponse):
            return job
        header = request.headers.get("last-event-id")
        if header is not None and header.strip().isdigit():
            after = int(header.strip())
        return StreamingResponse(
            _stream(job, max(0, after)),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # -- library -----------------------------------------------------------------------------

    @app.get("/api/library")
    async def library(xplane_dir_q: str | None = Query(default=None, alias="xplane_dir")) -> Any:
        """The library. ``installed`` is read against ``xplane_dir``, else the settings, else
        the detected X-Plane, so a page pointed at another install reports the truth."""
        xp = await asyncio.to_thread(xplane_dir, xplane_dir_q)
        cs = custom_scenery_dir(xp) if xp is not None else None
        return await asyncio.to_thread(_library_rows, cs)

    @app.get("/api/patches")
    async def patches(
        typed: str | None = Query(default=None, alias="dir", max_length=4096),
    ) -> Any:
        """The tiles the folder of hand-made mesh patches has something for, and what a build of
        each reads (``pipeline.build.patched_tiles``): for the Plan and Settings to name them
        before anything is built (a user took "Patches: none" in a report for his patch not being
        found, 2026-09-21). ``dir`` is the folder Settings shows before it is saved."""

        def run() -> dict[str, Any]:
            folder = patches_dir_of(settings(), typed)
            return {
                "dir": None if folder is None else str(folder),
                "exists": folder is not None and folder.is_dir(),
                "tiles": patched_tiles(folder),
            }

        return await asyncio.to_thread(run)

    @app.post("/api/library/import-ortho4xp")
    async def import_ortho4xp(req: ImportRequest) -> Any:
        """The Library's *Find tiles in a folder…*: the tiles Ortho4XP built in ``folder``,
        imported, and those OrthoStudio XP built, taken back where the Library lost them
        (``own``, ``pack.find_tiles_receipt``). Its name is the first version's, which imported
        Ortho4XP's alone. Refused while a tile is filed elsewhere, as *Find again…* is."""
        if tiles_changing():
            return busy_changing()

        def run() -> dict[str, Any]:
            # in the thread, not on the loop: it walks the folder, and a user's tiles live on
            # another disk that may be asleep or on the network (found in review, 2026-09-23)
            folder = check_ortho4xp_folder(req.folder)
            with Library(default_library_path()) as lib:
                rows = lib.import_ortho4xp(folder)
            own = find_tiles_receipt(
                folder,
                custom_sceneries=sceneries_of(None),
                library_path=default_library_path(),
                leave=manager.building_tiles(),
            )
            # where it looked as well as what it found: finding nothing then says where not
            return {
                "entries": [
                    {
                        "tile": r.tile.name,
                        "kind": r.kind,
                        "provider": r.provider,
                        "zl": _display_zl(r.kind, r.zl),
                        "path": str(r.path),
                        "name": r.path.name,
                        "built_by": r.built_by,
                    }
                    for r in rows
                ],
                "searched": [str(p) for p in _searched(folder)],
                "own": own,
            }

        return await asyncio.to_thread(run)

    workshop_scan = threading.Lock()

    @app.post("/api/library/find-in-workshop")
    async def library_find_in_workshop() -> Any:
        """The tiles of the workshop's tiles folder the Library does not list there, taken back
        (``pack.find_tiles_receipt``): the page asks whenever it reads the Library afresh, at its
        start and when the Library is opened. Nothing while a tile changes, filed elsewhere or its
        night textures (``skipped: "changing"``), or while another such look is under way
        (``skipped: "busy"``): the next one does it."""
        if tiles_changing():
            return {"skipped": "changing"}

        def run() -> dict[str, Any]:
            if not workshop_scan.acquire(blocking=False):
                return {"skipped": "busy"}
            try:
                return find_tiles_receipt(
                    default_tiles_root(),
                    custom_sceneries=sceneries_of(None),
                    library_path=default_library_path(),
                    leave=manager.building_tiles(),
                )
            finally:
                workshop_scan.release()

        return await asyncio.to_thread(run)

    @app.post("/api/library/{name}/install")
    async def library_install(name: str, req: InstallRequest | None = None) -> Any:
        if tiles_changing():
            return busy_changing()
        req = req or InstallRequest()

        def run() -> dict[str, Any]:
            xp = xplane_dir(req.xplane_dir)
            if xp is None:
                raise OsxpError(
                    "XP_DIR_NOT_FOUND",
                    context={"path": "<not detected>"},
                    remedy="Choose the X-Plane 12 folder in Settings.",
                )
            pack_dir, tile = _find_pack(name, req.path)
            refuse_tile_in_build(pack_dir, tile)
            cs = custom_scenery_dir(xp)
            if (pack_dir / MANIFEST_NAME).is_file():
                return install_receipt(
                    pack_dir, cs, tile=tile, link=req.link, library_path=default_library_path()
                )
            target = install_pack(pack_dir, cs, link=req.link)
            return {"pack": str(pack_dir), "target": str(target), "custom_scenery": str(cs)}

        try:
            return await asyncio.to_thread(run)
        except TileInBuildError as err:
            return tile_in_build(err, IN_BUILD_PACK)

    @app.post("/api/library/{name}/uninstall")
    async def library_uninstall(name: str, req: UninstallRequest | None = None) -> Any:
        if tiles_changing():
            return busy_changing()
        req = req or UninstallRequest()

        def run() -> dict[str, Any]:
            xp = xplane_dir(req.xplane_dir)
            if xp is None:
                raise OsxpError(
                    "XP_DIR_NOT_FOUND",
                    context={"path": "<not detected>"},
                    remedy="Choose the X-Plane 12 folder in Settings.",
                )
            pack_dir, tile = _find_pack(name, req.path)
            refuse_tile_in_build(pack_dir, tile)
            cs = custom_scenery_dir(xp)
            target = cs / pack_dir.name
            if (
                req.path is not None
                and os.path.lexists(target)
                and not is_installed(pack_dir, cs, library_path=default_library_path())
            ):
                # The row clicked is not what X-Plane shows under its name: two builds of a tile
                # in two output folders share the name, and only one of them is in Custom Scenery.
                if is_link(target):
                    what = f"its link leads to {os.path.realpath(target)}"
                else:
                    what = f"{target} is another folder"
                raise OsxpError(
                    "XP_PACK_CONFLICT",
                    context={"tile": pack_dir.name, "pack": str(target), "reason": "other pack"},
                    message=f"X-Plane shows another {pack_dir.name} than {pack_dir}: {what}. "
                    "Nothing was changed.",
                    remedy="If it belongs to another row of the library, use that row's button; "
                    "otherwise take it out of Custom Scenery by hand.",
                    severity=Severity.BLOCKING,
                    action=Action.STOP,
                )
            # the tile's overlay DSF goes with it (uninstall_receipt), else X-Plane keeps it
            return uninstall_receipt(pack_dir.name, cs)

        try:
            return await asyncio.to_thread(run)
        except TileInBuildError as err:
            return tile_in_build(err, IN_BUILD_PACK)

    @app.post("/api/library/overlays")
    async def library_overlays(req: OverlaysRequest) -> Any:
        """Leave the roads, forests and buildings of squares to the other packs' overlays
        (AutoOrtho's, XPME's, Ortho4XP's), or draw the tiles' own again.
        Refused while X-Plane runs, and for a tile in a build under way or waiting."""
        if tiles_changing():
            return busy_changing()

        def run() -> dict[str, Any]:
            xp = xplane_dir(req.xplane_dir)
            if xp is None:
                raise OsxpError(
                    "XP_DIR_NOT_FOUND",
                    context={"path": "<not detected>"},
                    remedy="Choose the X-Plane 12 folder in Settings.",
                )
            cs = custom_scenery_dir(xp)
            building = manager.building_tiles()
            busy = sorted({name for name in req.tiles if name in building})
            if busy:
                raise TileInBuildError(busy, sorted({building[name] for name in busy}))
            changed: list[str] = []
            for name in dict.fromkeys(req.tiles):
                tile = TileRef.parse(name)
                link = cs / pack_dir_name(tile)
                if not is_link(link):
                    continue
                pack_dir = Path(os.path.realpath(link))
                if not (pack_dir / MANIFEST_NAME).is_file():
                    continue
                if req.use == "others":
                    if leave_overlay(pack_dir, tile):
                        changed.append(name)
                elif (pack_dir / LEFT_OVERLAY).is_file():
                    take_back_overlay(pack_dir, cs, tile=tile, library_path=default_library_path())
                    changed.append(name)
            states = overlay_states(cs)
            return {
                "changed": changed,
                "states": {n: _overlay_json(s) for n, s in states.items() if n in req.tiles},
            }

        try:
            return await asyncio.to_thread(run)
        except TileInBuildError as err:
            return tile_in_build(err, IN_BUILD_PACK)

    @app.post("/api/library/{name}/forget")
    async def library_forget(name: str, req: ForgetRequest | None = None) -> Any:
        """Take a tile imported from Ortho4XP off the list, and touch nothing on the disk: the way
        back from an import (a user asked, 2026-09-21). Importing the folder again lists it again.

        Refused for a tile OrthoStudio XP built, whose way out is Delete; and while X-Plane shows
        the tile, whose link the Library would otherwise no longer know to take out.
        """
        if tiles_changing():
            return busy_changing()
        req = req or ForgetRequest()

        def look() -> tuple[Any, bool]:
            entry = library_pack(name, path=req.path, library_path=default_library_path())
            xp = xplane_dir(req.xplane_dir)
            cs = custom_scenery_dir(xp) if xp is not None else None
            shown = cs is not None and is_installed(
                entry.path, cs, library_path=default_library_path()
            )
            return entry, shown

        entry, shown = await asyncio.to_thread(look)
        if entry.built_by == "osxp":
            return _plain_error(
                "SYS_PACK_NOT_IMPORTED",
                f"{entry.tile.name} was built by OrthoStudio XP: Delete takes it away, and the "
                "list with it.",
                "Use Delete for a tile OrthoStudio XP built.",
                status=409,
                context={"tile": entry.tile.name, "path": str(entry.path)},
            )
        if shown:
            return _plain_error(
                "SYS_PACK_IN_XPLANE",
                f"{entry.tile.name} is in X-Plane: taken off the list now, the Library could no "
                "longer take it out.",
                "Remove it from X-Plane first, then remove it from the list.",
                status=409,
                context={"tile": entry.tile.name, "path": str(entry.path)},
            )

        def forget() -> dict[str, Any]:
            with Library(default_library_path()) as lib:
                n = lib.forget(entry.tile, kind="ortho", path=entry.path)
                # the overlay row the import wrote goes with the tile's last imported pack: a tile
                # imported from two Ortho4XP folders keeps it for the other
                ortho = lib.list(tile=entry.tile, kind="ortho")
                if not any(r.built_by == "ortho4xp" for r in ortho):
                    for row in lib.list(tile=entry.tile, kind="overlay"):
                        if row.built_by == "ortho4xp":
                            n += lib.forget(entry.tile, kind="overlay", path=row.path)
            return {"tile": entry.tile.name, "forgotten": n, "path": str(entry.path)}

        return await asyncio.to_thread(forget)

    @app.post("/api/library/{name}/find")
    async def library_find(name: str, req: FindRequest) -> Any:
        """Find again a tile OrthoStudio XP built whose folder was moved by hand: ``folder`` is the
        tile's own folder or the one holding it (``pack.find_again_receipt``, the atelier's step 2,
        2026-10-05). Every X-Plane of this computer whose link led to the old folder follows, and
        the Library row. Refused for an imported tile, which importing the folder it went to lists
        again; for a tile whose folder is where the Library says; and for a tile in a build under
        way or waiting, whose end decides what X-Plane shows of it."""
        if tiles_changing():
            return busy_changing()
        entry = await asyncio.to_thread(
            library_pack, name, path=req.path, library_path=default_library_path()
        )
        context = {"tile": entry.tile.name, "path": str(entry.path)}
        if entry.built_by != "osxp":
            return _plain_error(
                "SYS_PACK_IMPORTED",
                f"{entry.tile.name} was imported from Ortho4XP: importing the folder it was moved "
                "to lists it there.",
                "Import the folder you moved it to, then remove the missing one from the list.",
                status=409,
                context=context,
            )
        if await asyncio.to_thread(Path(entry.path).exists):
            return _plain_error(
                "SYS_TILE_NOT_MISSING",
                f"{entry.tile.name} is where the Library says, {entry.path}: nothing to find.",
                "Nothing to do.",
                status=409,
                context=context,
            )

        def run() -> dict[str, Any]:
            job_id = manager.building_tiles().get(entry.tile.name)
            if job_id is not None:
                raise TileInBuildError([entry.tile.name], [job_id])
            xp = xplane_dir(req.xplane_dir)
            xplanes = ([xp] if xp is not None else []) + other_xplane_dirs(xp)
            sceneries = [custom_scenery_dir(x) for x in xplanes]
            return find_again_receipt(
                entry,
                Path(req.folder).expanduser(),
                custom_sceneries=[cs for cs in sceneries if cs.is_dir()],
                library_path=default_library_path(),
            )

        try:
            return await asyncio.to_thread(run)
        except TileInBuildError as err:
            return tile_in_build(err, IN_BUILD_PACK)

    def sceneries_of(xplane_dir_q: str | None) -> list[Path]:
        """The Custom Scenery folders of the X-Plane of Settings (or ``xplane_dir_q``) and of the
        machine's others, those that are there: every X-Plane a tile moved may have shown in."""
        xp = xplane_dir(xplane_dir_q)
        xplanes = ([xp] if xp is not None else []) + other_xplane_dirs(xp)
        return [cs for cs in (custom_scenery_dir(x) for x in xplanes) if cs.is_dir()]

    @app.post("/api/library/file-plan")
    async def library_file_plan(req: FilePlanRequest) -> Any:
        """What filing these tiles into ``folder`` does, asked before it is done, reading only
        (``filing.filing_plan``, the atelier's step 3): per tile, ``how`` it goes (``move`` on one
        disk, ``copy`` to another with its ``bytes``, ``reuse`` a whole copy already there,
        ``there``, ``taken``) or why it does not (``not_whole``, ``imported``, ``missing``,
        ``in_build``); the bytes to copy, the free space there and whether there is ``room``. A
        folder no tile goes into is refused (``filing.check_destination``)."""

        def run() -> dict[str, Any]:
            dest = Path(req.folder).expanduser()
            check_destination(dest, sceneries_of(req.xplane_dir))
            building = manager.building_tiles()
            tiles: list[dict[str, Any]] = []
            for t in req.tiles:
                entry = library_pack(t.name, path=t.path, library_path=default_library_path())
                row: dict[str, Any] = {"tile": entry.tile.name, "path": str(entry.path)}
                if entry.built_by != "osxp":
                    row["how"] = "imported"
                elif not Path(entry.path).is_dir():
                    row["how"] = "missing"
                elif entry.tile.name in building:
                    row["how"] = "in_build"
                else:
                    row.update(filing_plan(entry, dest))
                tiles.append(row)
            copy_bytes = sum(int(r.get("bytes") or 0) for r in tiles if r["how"] == "copy")
            free = shutil.disk_usage(dest).free
            return {
                "folder": str(dest),
                "tiles": tiles,
                "copy_bytes": copy_bytes,
                "free_bytes": free,
                "room": copy_bytes + ROOM_MARGIN <= free,
            }

        return await asyncio.to_thread(run)

    @app.post("/api/library/{name}/file")
    async def library_file(name: str, req: FileRequest) -> Any:
        """File one tile OrthoStudio XP built into ``folder`` (``filing.file_tile``, the atelier's
        step 3): moved on one disk, else copied whole, read back, put in place; the Library and
        every X-Plane that showed it follow, and it leaves the folder it came from. The request
        lasts as long as the copy: ``GET /api/library/filing`` says how far it is, ``POST
        /api/library/filing/stop`` stops it before its next file. One at a time, and not while a
        build runs or waits, nor a tile is deleted."""
        if tiles_changing():
            return busy_changing()
        # held before anything is read: a build or a delete asked meanwhile is refused
        async with filing_lock:
            filing_stop.clear()  # before any wait: a Stop asked from now on is this filing's
            if deleting.locked() or manager.active() is not None:
                return _plain_error(
                    "SYS_BUSY",
                    "A build is running, and tiles are filed only between builds.",
                    "Wait for the build to finish, or cancel it, then file the tile again.",
                    status=409,
                )
            imported = (
                "its folder is Ortho4XP's to move.",
                "Move it by hand, then import the folder it went to.",
            )
            entry = await built_here(name, req.path, imported)
            if isinstance(entry, JSONResponse):
                return entry
            context = {"tile": entry.tile.name, "path": str(entry.path)}
            filing_progress.clear()
            filing_progress.update(tile=entry.tile.name, phase="start", done=0, total=0)
            await asyncio.to_thread(clouds.tasks.end, {entry.tile.name})  # its folder is moved

            def progress(phase: str, done: int, total: int) -> None:
                filing_progress.update(phase=phase, done=done, total=total)

            def run() -> dict[str, Any]:
                return file_tile(
                    entry,
                    Path(req.folder).expanduser(),
                    custom_sceneries=sceneries_of(req.xplane_dir),
                    library_path=default_library_path(),
                    progress=progress,
                    stop=filing_stop.is_set,
                )

            try:
                return await asyncio.to_thread(run)
            except FilingStoppedError:
                return _plain_error(
                    "SYS_FILING_STOPPED",
                    f"Filing {entry.tile.name} was stopped: it is where it was.",
                    "File it again when you wish.",
                    status=409,
                    context=context,
                )
            finally:
                filing_progress.clear()

    @app.get("/api/library/filing")
    async def library_filing() -> Any:
        """How far the tile being filed is: ``{tile, phase, done, total}`` (``copy`` then
        ``check``, in bytes), or ``null`` when no tile is being filed."""
        return {"progress": dict(filing_progress) if filing_lock.locked() else None}

    @app.post("/api/library/filing/stop")
    async def library_filing_stop() -> Any:
        """Stop the tile being filed before its next file: it stays where it was, whole."""
        filing_stop.set()
        return {"stopping": filing_lock.locked()}

    @app.post("/api/library/{name}/night")
    async def library_night(name: str, req: NightRequest) -> Any:
        """Give one tile OrthoStudio XP built its night textures, drawn in its folder as a build
        draws them, at Live's strength (``on``: ``night.add_night``), or take them out
        (``night.remove_night``); nothing else of the tile changes, and the Library reads it again.
        Returns ``{tile, night}``, how many night textures it holds. The request lasts as long as
        the drawing. Two folders at a time (``night.TILES_AT_ONCE``), never one folder twice,
        between builds and never while a tile is filed elsewhere (``tiles_changing``); not while
        its clouds are searched or applied."""
        if filing_lock.locked():
            return busy_changing()
        if len(night_now) >= TILES_AT_ONCE:
            return _plain_error(
                "SYS_BUSY",
                f"The night textures of {TILES_AT_ONCE} tiles are changing already, as many as "
                "change at once.",
                "Wait for one of them to end, then try again.",
                status=409,
            )
        key = Path(req.path)  # its folder, as Path compares them (case aside on Windows)
        if key in night_now:
            return _plain_error(
                "SYS_BUSY",
                f"The night textures of {name} are changing already.",
                "Wait for them to end, then try again.",
                status=409,
            )
        # taken before anything is read, from the cloud mode and from what changes a tile or
        # starts a build
        tile = pack_tile(name)
        night_now[key] = tile.name if tile is not None else name
        try:
            if deleting.locked() or manager.active() is not None:
                return _plain_error(
                    "SYS_BUSY",
                    "A build is running, and night textures change only between builds.",
                    "Wait for the build to finish, or cancel it, then try again.",
                    status=409,
                )
            imported = (
                "night textures go on the tiles OrthoStudio XP built.",
                "Build the tile with OrthoStudio XP to give it night textures.",
            )
            entry = await built_here(name, req.path, imported)
            if isinstance(entry, JSONResponse):
                return entry
            if clouds.tasks.busy(entry.tile.name):
                return _plain_error(
                    "SYS_BUSY",
                    f"The clouds of {entry.tile.name} are being searched or applied.",
                    "Wait for them to end, or stop them, then try again.",
                    status=409,
                    context={"tile": entry.tile.name, "path": str(entry.path)},
                )

            def run() -> int:
                if not req.on:
                    remove_night(entry.path)
                    return 0
                return add_night(
                    entry.path,
                    global_scenery=global_scenery(),
                    workers=library_night_workers(settings().expert.build_memory),
                )

            try:
                count = await asyncio.to_thread(run)
            except OSError as exc:
                # its folder gone meanwhile (its disk let go): said as before it began, not as an
                # engine that does not answer (a campaign, 2026-11-29)
                if not await asyncio.to_thread(Path(entry.path).is_dir):
                    return tile_missing(entry)
                raise wrap(exc) from exc
            finally:  # ended or failed, the Library reads it again: a failure may change it too
                await asyncio.to_thread(_measure_again, [Path(entry.path)])
        finally:
            night_now.pop(key, None)
        return {"tile": entry.tile.name, "night": count}

    @app.post("/api/library/{name}/delete")
    async def library_delete(name: str, req: DeleteRequest | None = None) -> Any:
        """Delete a tile OrthoStudio XP built, for good (``delete_receipt``): out of X-Plane when it
        is installed there, its folder, its library rows, and the store space no pack needs."""
        if tiles_changing():
            return busy_changing()
        req = req or DeleteRequest()

        def run() -> dict[str, Any]:
            xp = xplane_dir(req.xplane_dir)
            entry = pack_to_delete(name, path=req.path, library_path=default_library_path())
            cs = None if xp is None else custom_scenery_dir(xp)
            deleting_now.add(entry.tile.name)  # taken from the cloud mode, said first
            try:
                # its cloud tasks ended first (an Apply ends what it began); its list of clouds
                # kept: built again from the atelier, the tile gets them back, as all the rest
                clouds.let_go(entry.tile)
                return delete_receipt(
                    entry.path,
                    tile=entry.tile,
                    custom_scenery=cs,
                    library_path=default_library_path(),
                )
            finally:
                deleting_now.discard(entry.tile.name)

        async with deleting:  # a second delete waits for this one
            if manager.active() is not None:
                # the store clean that follows could take an artefact the build is about to reuse
                return _plain_error(
                    "SYS_BUSY",
                    "A build is running, and OrthoStudio XP deletes tiles only between builds.",
                    "Wait for the build to finish, or cancel it, then delete the tile again.",
                    status=409,
                )
            return await asyncio.to_thread(run)

    # -- disk space (the page's Disk space, "Free space") -------------------------------------

    def other_builds() -> set[int]:
        """Processes other than this one building into the store now (a CLI build)."""
        root = default_store_root()
        if not root.is_dir():
            return set()
        # a read: the abandoned build folders are left to the next build (``Store``'s sweep)
        with Store(root, sweep=False) as st:
            return st.building_pids()

    def collect(
        *,
        images: bool,
        relief: bool,
        filed: bool,
        dry_run: bool,
        apart: bool = False,
        compact: bool = False,
        grace_s: float = 0.0,
    ) -> Any:
        # No grace period to free space: the callers check first that nothing is building (osxp
        # clean --all); the measure may give one (``_measure_grace``).
        return clean(
            default_store_root(),
            default_chunks_root(),
            library_path=default_library_path(),
            tiles_root=default_tiles_root(),
            images=images,
            dry_run=dry_run,
            grace_s=grace_s,
            mapcache_root=default_mapcache_root(),
            elevation_root=default_elevation_dir(),
            relief=relief,
            filed=filed,
            apart=apart,
            compact=compact,
        )

    def busy_building(other: bool) -> JSONResponse:
        where = "in a terminal" if other else "in OrthoStudio XP"
        return _plain_error(
            "SYS_BUSY",
            f"A build is running {where}, and OrthoStudio XP frees space only between builds.",
            "Wait for the build to finish, or stop it, then try again.",
            status=409,
        )

    @app.get("/api/disk")
    async def disk() -> Any:
        """What "Free space", in Disk space, would give back, measured without deleting anything:
        the tile data no tile on disk needs (``unused_bytes``, whatever its age), the downloaded
        image pieces, the map background, the relief downloaded and kept, and the cache of the
        ``filed_tiles`` filed outside the atelier: the tile data only they need (``filed_bytes``,
        ``filed_apart_bytes`` once the next line went) and the image pieces only they use
        (``filed_images_bytes``, not in ``images_bytes``); the store's copy of the images of the
        ``apart_tiles`` on another disk or partition, which hold their own (``apart_bytes``); and
        the relief and mesh files the store keeps in a second form (``twice_bytes``), trimmed
        with the choice ``compact``, or whatever the choices once the cache is ``compacted``.

        Pages that ask while a measure runs share it, as ``/api/sizes``'s do: on a hard disk one
        takes minutes, and the Library asked again every five seconds while sizes were pending,
        each ask a new measure, until they took every thread and nothing else answered (review of
        0.1.19, 2026-09-29)."""
        task = state["disk"]
        if task is None or task.done():
            task = state["disk"] = asyncio.ensure_future(asyncio.to_thread(measure_disk))
        return await asyncio.shield(task)

    def measure_disk() -> dict[str, Any]:
        """``GET /api/disk``'s figures, measured once for every page waiting on them."""
        job = manager.active()
        other = bool(other_builds())
        # begun and not ended, whatever it is doing now (stopping still writes)
        started = job.started_at if job is not None and job.finished_at is None else None
        grace = _measure_grace(started, other and job is None, time.time())
        report = collect(images=True, relief=True, filed=True, dry_run=True, grace_s=grace)
        if report.doubles_since:
            # a tile holding copies shares less with the store than the Library remembers when it
            # was measured before they came: moved away by hand and back, it kept its files' dates,
            # its share was taken off the store and its copies again, and "used to rebuild your 3
            # tiles" read 0 MB (2026-10-25). One measured since is not measured again.
            _measure_again(_measured_before(report.doubles_since))
        return {
            "store_bytes": _store_bytes(default_store_root()),
            "shared_bytes": _shared_bytes(default_store_root()),
            "finder_extra_bytes": _finder_extra_bytes(default_store_root(), data_root()),
            "unused_bytes": report.freed_bytes,
            "doubles_bytes": report.doubles_bytes,
            "images_bytes": report.images_bytes - report.mapcache_bytes,
            "mapcache_bytes": report.mapcache_bytes,
            "relief_bytes": report.relief_bytes,
            "filed_tiles": report.filed_tiles,
            "filed_bytes": report.filed_bytes,
            "filed_images_bytes": report.filed_images_bytes,
            "apart_tiles": report.apart_tiles,
            "apart_bytes": report.apart_bytes,
            "filed_apart_bytes": report.filed_apart_bytes,
            # compacting alone trims the filed tiles' second forms too; with their own choice
            # ticked as well, they go whole with it (``twice_filed_bytes``, the page takes it off)
            "twice_bytes": report.twice_bytes + report.twice_filed_bytes,
            "twice_filed_bytes": report.twice_filed_bytes,
            "compacted": report.compacted,
            "tiles": len(report.packs),
            "atelier_tiles": report.atelier_tiles,
            "building": job is not None or other,
        }

    @app.post("/api/clean")
    async def free_space(req: CleanRequest | None = None) -> Any:
        """Free the space: every piece of tile data no tile on disk needs, with ``images`` the
        downloaded image pieces and the map background, with ``relief`` the elevation cells, with
        ``filed`` the cache of the tiles filed outside the atelier, with ``apart`` the store's copy
        of the images of the tiles on another disk or partition (``apart_freed_bytes``), and with
        ``compact`` the relief and mesh kept in a second form (``twice_freed_bytes``, whatever the
        choices once the cache is ``compacted``), the cache keeping one form. Refused while a build
        runs, here or in another process, since nothing protects what a build is about to use
        otherwise, and while a tile is filed elsewhere, which moves a tile out of the atelier."""
        req = req or CleanRequest()
        async with deleting:  # no build starts meanwhile, and deletes wait
            # asked once this lock is held: a filing that starts now finds it held and refuses
            if tiles_changing():
                return busy_changing()
            if manager.active() is not None:
                return busy_building(other=False)
            if await asyncio.to_thread(other_builds):
                return busy_building(other=True)
            report = await asyncio.to_thread(
                collect,
                images=req.images,
                relief=req.relief,
                filed=req.filed,
                apart=req.apart,
                compact=req.compact,
                dry_run=False,
            )
            filed = report.filed_bytes + report.filed_images_bytes
            if report.doubles_packs:
                # their files are one with the store's now: what they share with it, which Disk
                # space takes off the store's size, is measured again
                await asyncio.to_thread(_measure_again, [Path(p) for p in report.doubles_packs])
            return {
                "format": "osxp-clean-1",
                "freed_bytes": report.freed_bytes,
                "images_freed_bytes": report.images_bytes if req.images else 0,
                "relief_freed_bytes": report.relief_bytes if req.relief else 0,
                "filed_freed_bytes": filed if req.filed else 0,
                "apart_freed_bytes": report.apart_bytes if req.apart else 0,
                "twice_freed_bytes": report.twice_bytes if report.compacted else 0,
                "doubles_freed_bytes": report.doubles_bytes,
                "compacted": report.compacted,
                "removed": report.removed,
            }

    # -- the page ----------------------------------------------------------------------------

    ui = state["ui_dir"]
    if ui is not None and ui.is_dir():
        app.mount("/static", _RevalidatedStaticFiles(directory=str(ui)), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> Any:
        if ui is None or not (ui / "index.html").is_file():
            return _plain_error(
                "SYS_RESOURCE_MISSING",
                "The page (src/orthostudio/ui) is not installed.",
                "Use the API (/api/status) or reinstall OrthoStudio XP.",
                status=503,
            )
        return kept_page(ui / "index.html")  # with what the page keeps (api/page_kept.py)

    return app
