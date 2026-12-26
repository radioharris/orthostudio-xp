# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The last flight plan of a pilot, from SimBrief, as squares to build.

``GET /api/flightplan/simbrief``, ``POST /api/flightplan`` for a route the page kept, and
``POST /api/flightplan/file`` for a plan file the user chooses (Little Navmap's ``.lnmpln`` or
X-Plane's ``.fms``, :mod:`orthostudio.planfile`, idea 11).

The Plan chooses the squares a flight goes over, and typing the airports is not what a pilot who
already filed a plan wants to do. SimBrief, which most of them use, serves the last plan of a user
without a key and without a password: one address, a name or a pilot ID, and the whole briefing
comes back (``https://www.simbrief.com/api/xml.fetcher.php?username=...&json=1``).

Only what the route needs is kept: the two airports and the points between them, with their
coordinates; :mod:`orthostudio.flightplan` turns them into the line and the squares, in one
computation, so the page draws exactly what it chooses. The engine asks, not the page, as for the
street map, so the page still talks to nothing but the address it was opened at. The name travels
to simbrief.com, which the Settings question says in plain words; nothing else of the user leaves
the machine, and nothing is kept on disk.

The page keeps the route between two visits, never its squares: at the next visit it sends the
route back (``POST /api/flightplan``) and the squares are computed again, by the rules of the
version that answers, without asking SimBrief. A page that kept the squares showed a plan read
before the corridor came with the line's squares alone, a reload after the update (2026-09-25).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from orthostudio.api.stages import error_json
from orthostudio.errors import OsxpError
from orthostudio.flightplan import has_scenery, plan_of
from orthostudio.fsutil import choose_file
from orthostudio.planfile import PLAN_SUFFIXES, read_plan_file

log = logging.getLogger("orthostudio.api.simbrief")

__all__ = ["SIMBRIEF_URL", "KeptRoute", "route_of", "simbrief_router", "simbrief_url"]

SIMBRIEF_URL = "https://www.simbrief.com/api/xml.fetcher.php"
"""Where the last plan comes from; ``json=1`` asks for JSON rather than the XML it was built on."""

DEADLINE_S = 20.0
"""No request outlives this: the button fails, it never hangs the page."""

MAX_POINTS = 400
"""A navigation log holds one line per fix; a long-haul plan stays well under this."""

RADIUS_KM = 15.0
"""Around the departure and the arrival, when the page does not say: the airport field's own."""

MAX_USER = 64
"""A SimBrief name or pilot ID is short; the Settings field takes no more."""


class RoutePoint(BaseModel):
    """One point of a kept route, as :func:`route_of` gave it."""

    model_config = ConfigDict(extra="forbid")
    ident: str = Field(default="", max_length=8)
    name: str = Field(default="", max_length=60)
    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)


class PlanFileRequest(BaseModel):
    """Open a flight plan file: the dialog's words, where it opens, the radius of the squares."""

    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(default="Open a flight plan", max_length=120)
    start: str | None = Field(default=None, max_length=1024)
    radius_km: float = Field(default=RADIUS_KM, ge=0.0, le=300.0)


def little_navmap_ini() -> Path:
    """Little Navmap's settings file: under ``%APPDATA%`` on Windows, ``~/.config`` elsewhere."""
    appdata = os.environ.get("APPDATA")
    base = Path(appdata) if sys.platform == "win32" and appdata else Path.home() / ".config"
    return base / "ABarthel" / "little_navmap.ini"


def little_navmap_folder(ini: Path | None = None) -> Path | None:
    """The folder Little Navmap last saved or opened a plan in (``LnmPlnFileDialogDir``), or None.

    A user's plans were in iCloud Drive, not in Little Navmap's own folder (2026-10-11): the dialog
    opens where Little Navmap's does."""
    try:
        text = (ini or little_navmap_ini()).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("LnmPlnFileDialogDir="):
            value = line.split("=", 1)[1].strip().strip('"')
            return Path(value) if value else None
    return None


def plan_folders(global_scenery: Path | None, ini: Path | None = None) -> list[Path]:
    """Where a pilot's plans are, in the order the dialog prefers them: the folder Little Navmap
    last used, its own plan folder, X-Plane's, then the home folder."""
    home = Path.home()
    last = little_navmap_folder(ini)
    out = [last] if last is not None else []
    out.append(home / "Documents" / "Little Navmap Files" / "Flight Plans")
    if global_scenery is not None:
        out.append(Path(global_scenery).parent / "Output" / "FMS plans")
    out.append(home)
    return out


class KeptRoute(BaseModel):
    """A route the page kept, and the radius its squares were chosen with: the squares themselves
    are not taken, only computed (see the module)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    from_: str = Field(default="", alias="from", max_length=8)
    to: str = Field(default="", max_length=8)
    points: list[RoutePoint] = Field(min_length=2, max_length=MAX_POINTS + 2)
    radius_km: float = Field(default=RADIUS_KM, ge=0.0, le=300.0)


def _number(value: Any) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if abs(out) <= 180.0 else None


def _point(ident: str, name: str, lat: Any, lon: Any) -> dict[str, Any] | None:
    """One point of the line, or ``None`` when the plan does not say where it is."""
    y, x = _number(lat), _number(lon)
    if y is None or x is None or not (-90.0 <= y <= 90.0) or not (-180.0 <= x <= 180.0):
        return None
    label = ident.strip().upper()[:8] or "?"
    return {"ident": label, "name": name.strip()[:60], "lat": y, "lon": x}


def route_of(doc: Any) -> dict[str, Any]:
    """The flight plan reduced to a line: ``{from, to, points: [{ident, name, lat, lon}]}``.

    The navigation log gives the real path, departure procedure and arrival included, which is what
    an aircraft flies and therefore which squares it flies over. A plan with no log, or one whose
    log says nothing of where its fixes are, still draws the leg between its two airports.
    """
    origin = doc.get("origin") or {}
    destination = doc.get("destination") or {}
    ends = [
        _point(
            str(end.get("icao_code") or end.get("iata_code") or "?"),
            str(end.get("name") or ""),
            end.get("pos_lat"),
            end.get("pos_long"),
        )
        for end in (origin, destination)
    ]
    navlog = (doc.get("navlog") or {}).get("fix") or []
    if isinstance(navlog, dict):  # a log of one fix comes back as an object, not a list
        navlog = [navlog]
    middle = []
    for fix in navlog[:MAX_POINTS]:
        if not isinstance(fix, dict):
            continue
        point = _point(
            str(fix.get("ident") or ""),
            str(fix.get("name") or ""),
            fix.get("pos_lat"),
            fix.get("pos_long"),
        )
        if point is not None:
            middle.append(point)
    points = [p for p in (ends[0], *middle, ends[1]) if p is not None]
    # The log usually ends on the destination and may open on the departure: no point twice over
    line: list[dict[str, Any]] = []
    for point in points:
        if line and (point["lat"], point["lon"]) == (line[-1]["lat"], line[-1]["lon"]):
            continue
        line.append(point)
    return {
        "from": (ends[0] or {}).get("ident") or (line[0]["ident"] if line else ""),
        "to": (ends[1] or {}).get("ident") or (line[-1]["ident"] if line else ""),
        "points": line,
    }


def _fetch(url: str, timeout_s: float = DEADLINE_S) -> tuple[bytes | None, str]:
    """One request through the fetcher the rest of the engine uses; never raises."""
    from orthostudio.net.fetch import FetchRequest, fetch_all

    results = fetch_all(
        [FetchRequest(key=url, url=url, host_group="simbrief")],
        timeout_s=timeout_s,
        max_attempts=1,
        # a 429 answered at once, not the imagery servers' patience: twelve more tries over up to
        # two minutes kept the button waiting 95 s (review of 2026-09-26)
        max_pushbacks=0,
        max_in_flight=1,
        start_in_flight=1,
    )
    if not results:
        return None, "NET_CONNECTION_FAILED"
    answer = results[0]
    if answer.error is not None:
        return None, answer.error
    if answer.status == 400:
        return None, _refused(answer.body)
    if not (200 <= answer.status < 300) or not answer.body:
        return None, f"HTTP {answer.status}"
    return answer.body, ""


UNKNOWN_USER = "unknown user"
NO_PLAN = "no flight plan on file"


def _refused(body: bytes | None) -> str:
    """Why SimBrief answered 400, from the status of its answer: a name it does not know
    ("Error: Unknown UserID"), or a known one with no plan ("Error: No flight plan on file for the
    specified user", which Live said was an unknown user, 2026-11-14); else that status. An answer
    with no status to read is the unknown name, as every 400 was taken before."""
    try:
        status = str(json.loads(body or b"")["fetch"]["status"])
    except (ValueError, KeyError, TypeError):
        return UNKNOWN_USER
    if "unknown user" in status.lower():
        return UNKNOWN_USER
    if "no flight plan" in status.lower():
        return NO_PLAN
    return status


def simbrief_url(user: str) -> str:
    """The fetcher's address for a SimBrief name, or for a pilot ID, which it takes under another
    key. The name is encoded: a space or an ``&`` in it changed the question (2026-09-23)."""
    key = "userid" if user.isdigit() else "username"
    return f"{SIMBRIEF_URL}?{key}={quote(user, safe='')}&json=1"


def _failed(code: str, status: int, context: dict[str, Any] | None = None) -> JSONResponse:
    """An answer in the engine's one error shape, with its code, words, remedy and context. The
    network's own code said "retried with backoff", which this button never does: SimBrief out of
    reach has a code of its own (``NET_SIMBRIEF_FAILED``)."""
    err = OsxpError(code, context=context)
    return JSONResponse({"error": error_json(err)}, status_code=status)


def _plain(code: str, message: str, remedy: str, status: int) -> JSONResponse:
    """An answer for a code the registry does not hold (``SYS_BUSY``, ``SYS_NO_FOLDER_DIALOG``),
    in the engine's one error shape, as ``api.app`` answers them for the folder dialog."""
    body = {
        "schema": 1,
        "code": code,
        "domain": code.split("_", 1)[0],
        "severity": "blocking",
        "action": "stop",
        "message": message,
        "remedy": remedy,
        "context": {},
        "cause": None,
    }
    return JSONResponse({"error": body}, status_code=status)


def simbrief_router(
    user_of: Callable[[], str | None],
    *,
    global_scenery_of: Callable[[], Path | None] = lambda: None,
    fetch: Callable[[str], tuple[bytes | None, str]] | None = None,
    file_dialog: Callable[[str, Path | None, tuple[str, ...]], Path | None] | None = None,
) -> APIRouter:
    """The router: ``app.include_router(simbrief_router(lambda: settings...simbrief_user, ...))``.

    ``user_of`` and ``global_scenery_of`` are called on each request, so a name or an X-Plane
    folder changed in Settings is honoured without a restart. ``fetch`` replaces the upstream
    request, which is how the tests run without a network; ``file_dialog`` replaces the platform's
    file dialog, which is how they run without one opening.
    """
    ask = fetch if fetch is not None else _fetch
    choose = file_dialog if file_dialog is not None else choose_file
    dialog_open = asyncio.Lock()
    router = APIRouter()

    async def answer(line: dict[str, Any], radius_km: float, how: str) -> dict[str, Any]:
        """A line's squares and path, by the rules of this version: both routes answer this."""
        scenery = global_scenery_of()
        plan = await asyncio.to_thread(
            plan_of,
            [(p["lat"], p["lon"]) for p in line["points"]],
            radius_km=radius_km,
            has_land=has_scenery(scenery) if scenery is not None else None,
        )
        log.info(
            "flight plan (%s): %s to %s, %d point(s), %d + %d square(s) within %g km, %d left out",
            how, line["from"], line["to"], len(line["points"]), len(plan["squares"]["ends"]),
            len(plan["squares"]["along"]), radius_km, plan["left_out"],
        )  # fmt: skip
        return {**line, **plan, "radius_km": radius_km, "scenery_checked": scenery is not None}

    @router.get("/api/flightplan/simbrief")
    async def flight_plan(
        radius_km: float = Query(RADIUS_KM, ge=0.0, le=300.0),
    ) -> Any:
        """The last plan of the SimBrief user named in Settings: its line and its squares."""
        user = (user_of() or "").strip()[:MAX_USER]
        if not user:
            return _failed("CFG_SIMBRIEF_USER_MISSING", 400)
        body, why = await asyncio.to_thread(ask, simbrief_url(user))
        if body is None:
            if why == UNKNOWN_USER:
                return _failed("CFG_SIMBRIEF_USER_UNKNOWN", 404, {"user": user})
            if why == NO_PLAN:
                return _failed("CFG_SIMBRIEF_NO_PLAN", 404, {"user": user})
            return _failed("NET_SIMBRIEF_FAILED", 502, {"reason": why})
        try:
            doc = json.loads(body)
        except ValueError:
            return _failed(
                "NET_SIMBRIEF_FAILED", 502, {"reason": "an answer this version cannot read"}
            )
        line = route_of(doc if isinstance(doc, dict) else {})
        if len(line["points"]) < 2:
            return _failed("CFG_SIMBRIEF_PLAN_EMPTY", 404)
        return await answer(line, radius_km, "SimBrief")

    @router.post("/api/flightplan")
    async def kept_flight_plan(route: KeptRoute) -> Any:
        """A route the page kept: its squares and its line computed again, SimBrief not asked."""
        line = {
            "from": route.from_,
            "to": route.to,
            "points": [p.model_dump() for p in route.points],
        }
        return await answer(line, route.radius_km, "kept")

    @router.post("/api/flightplan/file")
    async def plan_file(req: PlanFileRequest) -> Any:
        """A flight plan file the user chooses in the platform's dialog: its line and its squares.
        ``{chosen: false}`` when the dialog was cancelled; the file is read once, not kept, and
        its folder comes back so that the page opens the next dialog there."""
        if dialog_open.locked():
            return _plain(
                "SYS_BUSY",
                "A file dialog is already open.",
                "Answer it (it may be behind another window), then try again.",
                409,
            )
        wanted = Path(req.start).expanduser() if req.start else None
        candidates = [wanted] if wanted is not None else []
        candidates += plan_folders(global_scenery_of())
        start = next((p for p in candidates if p.is_dir()), None)
        async with dialog_open:
            try:
                chosen = await asyncio.to_thread(choose, req.prompt, start, PLAN_SUFFIXES)
            except (OSError, subprocess.SubprocessError) as exc:
                return _plain(
                    "SYS_NO_FOLDER_DIALOG",
                    f"No file dialog could be opened on this computer ({exc}).",
                    "On Linux, installing zenity gives the button its dialog.",
                    501,
                )
        if chosen is None:
            return {"chosen": False}
        try:
            line = await asyncio.to_thread(read_plan_file, chosen)
        except OsxpError as err:
            return JSONResponse({"error": error_json(err)}, status_code=422)
        answered = await answer(line, req.radius_km, "file")
        return {**answered, "chosen": True, "file": chosen.name, "folder": str(chosen.parent)}

    return router
