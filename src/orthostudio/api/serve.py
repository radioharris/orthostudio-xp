# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""``osxp serve``: the API and the page on ``127.0.0.1``.

``main`` is what ``cli.py`` wires; it never binds another address than the loopback.
"""

from __future__ import annotations

import contextlib
import logging
import os
import socket
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from orthostudio import STARTED_AT, launch
from orthostudio.api import presence
from orthostudio.codemark import code_mark
from orthostudio.errors import OsxpError
from orthostudio.home import make_patches_dir
from orthostudio.logs import setup_logging
from orthostudio.startclock import launched_at, parts, span

__all__ = [
    "DEFAULT_PORT",
    "ENGINE_WAIT_S",
    "HOST",
    "QUIT_API_LEVEL",
    "STATUS_WAIT_S",
    "check",
    "default_ui_dir",
    "listening_line",
    "main",
    "package_root",
    "running_osxp",
    "serve",
    "take_over",
]

HOST = "127.0.0.1"
DEFAULT_PORT = 8641
QUIT_API_LEVEL = 8
"""The first engine that can be stopped from outside (``POST /api/quit``)."""
ENGINE_WAIT_S = 5.0
"""How long a launch waits for the running engine to say which it is (``GET /api/engine``)."""
STATUS_WAIT_S = 20.0
"""How long it waits for an engine older than ``/api/engine`` to give its ``/api/status``, which
measures the store and lists the processes first."""

log = logging.getLogger(__name__)


def listening_line(launched: float | None, loaded: float, made: float, now: float) -> str:
    """What the engine says once its port is open (``orthostudio.startclock``): how long after the
    window started it (``launched``), or after its own code started without one, and the parts.
    Those are Python's own start, the loading of its code (``loaded``: the imports done), its
    setting up (``made``: the application made, an older engine asked to quit included) and the
    opening of its port (``now``)."""
    total = span(STARTED_AT if launched is None else launched, now)
    since = "its code started" if launched is None else "the window started it"
    head = "listening" if total is None else f"listening, {total:.1f} s after {since}"
    said = parts(
        ("Python", span(launched, STARTED_AT)),
        ("loading", span(STARTED_AT, loaded)),
        ("setting up", span(loaded, made)),
        ("opening its port", span(made, now)),
    )
    return f"{head}: {said}" if said else head


def default_ui_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "ui"


def package_root() -> Path:
    """The folder of the ``orthostudio`` package this engine runs: tells an installation from
    another (an app, a checkout) in ``/api/status``'s ``engine``."""
    return Path(__file__).resolve().parent.parent


def _check_port(port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            # Windows: SO_REUSEADDR lets a socket bind a port another one is listening on, so the
            # check passed and uvicorn then failed on the busy port. Exclusive use refuses it.
            s.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((HOST, port))
        except OSError as exc:
            raise OsxpError(
                "SYS_RESOURCE_MISSING",
                context={"path": f"{HOST}:{port}"},
                message=f"Port {port} on {HOST} is already in use ({exc.strerror or exc}).",
                remedy="Close the other osxp serve, or give --port.",
            ) from None


def running_osxp(
    port: int, timeout_s: float = ENGINE_WAIT_S, status_timeout_s: float = STATUS_WAIT_S
) -> dict | None:
    """What the OrthoStudio XP already serving on ``port`` says of itself (``api_level``, and its
    ``engine`` when it says), or ``None``: nothing answers, or not OrthoStudio XP.

    ``GET /api/engine`` answers at once. The launch used to ask ``/api/status`` and wait 1.5 s:
    on Windows the running engine took longer (it lists the processes and measures the store
    first), the launch took it for another program and ended, and the app showed nothing until
    the engine was stopped in the Task Manager (2026-09-17). An engine older than
    ``/api/engine`` is asked its status, and given longer.
    """
    import httpx

    answer = _document(httpx, f"http://{HOST}:{port}/api/engine", timeout_s)
    if answer is None:
        return None  # nothing answered in time
    if answer:
        return answer
    return _document(httpx, f"http://{HOST}:{port}/api/status", status_timeout_s) or None


def _document(httpx: Any, url: str, timeout_s: float) -> dict | None:
    """The OrthoStudio XP document ``url`` answers (a dict holding ``api_level``); ``{}`` for an
    answer that is not one (an older engine's 404, another program); ``None`` when nothing
    answers in ``timeout_s``."""
    try:
        r = httpx.get(url, timeout=timeout_s)
    except httpx.HTTPError:
        return None
    try:
        doc = r.json() if r.status_code == 200 else None
    except ValueError:
        doc = None
    return doc if isinstance(doc, dict) and "api_level" in doc else {}


def running_root(status: dict) -> Path | None:
    """The package folder of the OrthoStudio XP whose ``/api/status`` this is, when it says."""
    engine = status.get("engine")
    root = engine.get("root") if isinstance(engine, dict) else None
    return Path(root) if isinstance(root, str) and root else None


def take_over(port: int, status: dict, *, timeout_s: float = 15.0) -> bool:
    """Whether the OrthoStudio XP running on ``port`` stopped when asked, leaving the port free.

    It is asked to quit, without stopping a build, when it is older than this one, when it runs
    another installation (another package folder, or one that does not say: the app and a
    checkout), or when it started before the files of this one changed (another mark,
    :mod:`orthostudio.codemark`). An older engine serves this version's page next to its own
    routes, and the page can only ask to restart it; another installation made a user who ran a
    checkout's ``osxp serve --open`` get the app's page and code, told only that it was already
    running (2026-09-14); a checkout opened again after a change showed the engine started before
    it, and a pilot tested a fix that was not running (2026-09-25). The same installation, as
    recent and with the same files, stays: opening the app twice shows the running one. It stays
    too, and ``False`` is returned, when a build runs in it, when it is older than
    ``POST /api/quit``, or when the port is not free in ``timeout_s``.
    """
    import httpx

    from orthostudio.api.app import API_LEVEL

    try:
        level = int(status.get("api_level", 1))
    except (TypeError, ValueError):
        level = 1
    root = running_root(status)
    other = root is None or root.resolve() != package_root()
    engine = status.get("engine")
    changed = not isinstance(engine, dict) or engine.get("code") != code_mark()
    if level >= API_LEVEL and not other and not changed:
        return False
    if level < API_LEVEL:
        which = "An older OrthoStudio XP"
    elif other:
        which = "Another OrthoStudio XP"
    else:
        which = "An OrthoStudio XP started before its code changed"
    where = f" ({root})" if other and root is not None else ""
    if level < QUIT_API_LEVEL:
        print(f"{which} is running{where}: quit it, then open OrthoStudio XP again.")
        return False
    try:
        answer = httpx.post(f"http://{HOST}:{port}/api/quit", json={}, timeout=3.0)
    except httpx.HTTPError:
        return False
    if answer.status_code != 200:
        print(
            f"{which} is running{where} and did not stop (a build may be running in it): quit it "
            "once it is done, then open OrthoStudio XP again."
        )
        return False
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            _check_port(port)
        except OsxpError:
            time.sleep(0.2)
            continue
        print(f"{which} was running{where}: it stopped, this one starts.")
        return True
    return False


def serve(
    *,
    port: int = DEFAULT_PORT,
    open_browser: bool = True,
    ui_dir: Path | None = None,
    log_level: str = "info",
    quit_when_closed: bool = False,
    mock: bool = False,
) -> None:
    """Run uvicorn on ``127.0.0.1:port`` until interrupted, quit from the page, or, with
    ``quit_when_closed`` (the app's own start), a while after its last page closed
    (:mod:`orthostudio.api.presence`).

    When an OrthoStudio XP already serves the port, its page is opened instead: launching the app
    twice shows the running OrthoStudio XP rather than an error. An older one, or another
    installation, is asked to stop first (:func:`take_over`), so that the OrthoStudio XP opened is
    the one that runs. When what serves the port does not say it is OrthoStudio XP, its address
    still opens, with ``open_browser``: the error goes to the log, and the page shows what is
    there rather than nothing.
    """
    import uvicorn

    from orthostudio.api.app import create_app
    from orthostudio.pipeline.lights import sync_at_start
    from orthostudio.pipeline.night import sweep_cut_short

    loaded = time.time()
    launched = launched_at()
    # what the engine does goes to serve.log beside uvicorn's own lines: a build that stopped on
    # the Data stage left no trace there at all (a user on Linux, 2026-09-22)
    setup_logging(log_level)
    url = f"http://{HOST}:{port}/" + ("?mock=1" if mock else "")
    try:
        _check_port(port)
    except OsxpError:
        status = running_osxp(port)
        if status is None:
            if open_browser:
                launch.open_url(url)
            raise
        if not take_over(port, status):
            print(f"OrthoStudio XP is already running: {url}")
            if open_browser:
                launch.open_url(url)
            return
    ui = Path(ui_dir) if ui_dir is not None else default_ui_dir()
    make_patches_dir()
    holder: dict[str, uvicorn.Server] = {}

    def shutdown() -> None:
        server = holder.get("server")
        if server is not None:
            server.should_exit = True

    app = create_app(ui_dir=ui if ui.is_dir() else None, shutdown=shutdown)
    made = time.time()
    # what nights cut short left in the tiles' folders, aside: a hard disk's tiles take a while
    threading.Thread(target=sweep_cut_short, name="night-tidy", daemon=True).start()
    sync_at_start()

    def listening() -> None:
        now = time.time()
        app.state.orthostudio["listening_at"] = now  # the page's first word counts from here
        log.info(listening_line(launched, loaded, made, now))

    class Server(uvicorn.Server):
        """uvicorn's server, which says when its port is open (``orthostudio.startclock``)."""

        async def startup(self, sockets: list[socket.socket] | None = None) -> None:
            await super().startup(sockets=sockets)
            if self.started:
                listening()

    if open_browser:
        timer = threading.Timer(0.8, lambda: launch.open_url(url))
        timer.daemon = True
        timer.start()
    stopping = threading.Event()
    if quit_when_closed:
        state = app.state.orthostudio
        if os.environ.get(presence.WINDOW_HOLDS_ENV) == "1":
            # the app's own window: its pipe on standard input, open for as long as it lives
            threading.Thread(
                target=presence.held_by_window,
                args=(state["presence"], lambda: os.read(0, 1024)),
                name="held-by-window",
                daemon=True,
            ).start()
        threading.Thread(
            target=presence.quit_when_closed,
            args=(state["presence"], lambda: _busy(state), shutdown),
            kwargs={"wait": stopping.wait},
            name="quit-when-closed",
            daemon=True,
        ).start()
    try:
        server = Server(uvicorn.Config(app, host=HOST, port=port, log_level=log_level))
        holder["server"] = server
        server.run()
    finally:
        stopping.set()
        manager = app.state.orthostudio["jobs"]
        with contextlib.suppress(Exception):
            manager.close(timeout=5.0)
        clouds = app.state.orthostudio.get("clouds")
        if clouds is not None:
            with contextlib.suppress(Exception):
                clouds.tasks.end()  # an Apply ends what it began, the others stop


def _busy(state: Mapping[str, Any]) -> bool:
    """Whether the engine works for nobody's page: a build, or a task of the cloud mode (a search,
    an Apply), which ends whether a page is open or not."""
    clouds = state.get("clouds")
    return state["jobs"].active() is not None or bool(clouds is not None and clouds.tasks.busy())


def check(*, port: int = DEFAULT_PORT, ui_dir: Path | None = None, timeout_s: float = 20.0) -> dict:
    """Start the real server, read ``/api/status`` over HTTP, stop it. Returns the status.

    This is what CI runs: it proves the port binds, uvicorn serves, the page directory is
    mounted and the job manager shuts down, without leaving a process behind.
    """
    import time

    import httpx
    import uvicorn

    from orthostudio.api.app import create_app

    _check_port(port)
    ui = Path(ui_dir) if ui_dir is not None else default_ui_dir()
    app = create_app(ui_dir=ui if ui.is_dir() else None)
    config = uvicorn.Config(app, host=HOST, port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="osxp-serve-check", daemon=True)
    thread.start()
    deadline = time.monotonic() + timeout_s
    last: Exception | None = None
    try:
        while time.monotonic() < deadline:
            if not thread.is_alive():
                raise OsxpError(
                    "SYS_INTERNAL_ERROR",
                    message="the server thread stopped before answering",
                    remedy="Run osxp serve to see the traceback.",
                )
            try:
                r = httpx.get(f"http://{HOST}:{port}/api/status", timeout=2.0)
                r.raise_for_status()
                payload = r.json()
                page = httpx.get(f"http://{HOST}:{port}/", timeout=2.0)
                payload["page_status"] = page.status_code
                return payload
            except Exception as exc:  # not up yet
                last = exc
                time.sleep(0.1)
        raise OsxpError(
            "NET_TIMEOUT",
            message=f"the server did not answer on {HOST}:{port} within {timeout_s:g} s ({last})",
            remedy="Check that no firewall blocks the loopback interface.",
        )
    finally:
        server.should_exit = True
        thread.join(timeout=10.0)
        manager = app.state.orthostudio["jobs"]
        with contextlib.suppress(Exception):
            manager.close(timeout=5.0)


def main(
    port: int = DEFAULT_PORT,
    open_browser: bool = True,
    ui_dir: Path | None = None,
    quit_when_closed: bool = False,
    mock: bool = False,
) -> int:
    """Entry point for ``cli.py``; returns the exit status."""
    try:
        serve(
            port=port,
            open_browser=open_browser,
            ui_dir=ui_dir,
            quit_when_closed=quit_when_closed,
            mock=mock,
        )
    except OsxpError as exc:
        import sys

        print(f"error {exc.code}: {exc.message}", file=sys.stderr)
        if exc.remedy:
            print(f"  remedy: {exc.remedy}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0
