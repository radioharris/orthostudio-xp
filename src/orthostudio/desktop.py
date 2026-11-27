# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""What the installed app starts: ``osxp serve --open``, its output in a log file.

The launchers of the installers run ``python -m orthostudio.desktop``.
Started from the Finder, the Start menu or a desktop menu, the engine has no terminal to write to
(``pythonw`` on Windows gives it none at all), so its output goes to ``serve.log`` in the
platform's log folder: ``~/Library/Logs/OrthoStudio XP`` on macOS,
``%LOCALAPPDATA%\\OrthoStudio XP\\Logs`` on Windows, ``~/.orthostudio/log`` on
Linux. Opening the app while OrthoStudio XP runs opens the running one's page, at once when it is
this same installation (:func:`open_running`). The app stops by itself a while after its last page
closed, unless a build runs (``--quit-when-closed``, :mod:`orthostudio.api.presence`): nothing else
shows it once the page is gone.

Until the engine answers, the browser shows a page saying OrthoStudio XP is opening
(:func:`open_while_starting`): the engine takes a few seconds to start, much longer on a first
launch or in a virtual machine, and the app showed nothing meanwhile (a user asked, 2026-09-15).
"""

from __future__ import annotations

import contextlib
import http.server
import json
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import IO, Any

from platformdirs import user_log_dir

from orthostudio import STARTED_AT, __version__
from orthostudio.codemark import code_mark
from orthostudio.home import osxp_home
from orthostudio.startclock import LAUNCHED_ENV, WINDOW_HOLDS_ENV, parts, process_started_at, span

__all__ = [
    "APP_NAME",
    "DEFAULT_ARGS",
    "ENGINE_ARGS",
    "ENGINE_PORT",
    "LOG_NAME",
    "a_build_runs",
    "engine_here",
    "in_a_window",
    "log_path",
    "main",
    "on_close",
    "open_running",
    "open_while_starting",
    "opening_page",
    "start_engine",
    "time_to_close",
    "window_opens",
]

APP_NAME = "OrthoStudio XP"
LOG_NAME = os.environ.get("OSXP_LOG_NAME") or "serve.log"
"""``OSXP_LOG_NAME``: another log, for an app running another checkout beside this one (OrthoStudio
XP Live's preview, ``tools/package/live_preview_app.py``)."""
LOG_MAX_BYTES = 8 * 1024 * 1024
"""How large ``serve.log`` may grow before the run before it is set aside as ``serve.log.1``.

It is appended to for ever, and since it holds every stage of every build a user asked to
send it was being asked for a file without an end (found in review, 2026-09-23). One previous
log is kept, which is what a report needs: the run that went wrong, and the one before it."""
ENGINE_PORT = int(os.environ.get("OSXP_PORT") or 8641)
"""The port the app's engine listens on (``orthostudio.api.serve.DEFAULT_PORT``; a test keeps the
two equal). ``OSXP_PORT``: another, for an app running another checkout beside this one without
either stopping the other (OrthoStudio XP Live's preview)."""
_PORT_ARGS = ("--port", str(ENGINE_PORT)) if ENGINE_PORT != 8641 else ()
DEFAULT_ARGS = ("serve", "--open", "--quit-when-closed", *_PORT_ARGS)
ENGINE_ARGS = ("serve", "--no-open", "--quit-when-closed", *_PORT_ARGS)
"""What the engine of a window is started with: the window shows the page, not the browser."""
OPENING_SERVED_S = 120.0
"""How long the opening page stays served: once loaded, it waits for the engine on its own."""

_OPENING_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>OrthoStudio XP</title>
<style>
:root { color-scheme: light dark; --bg: #f6f7f9; --fg: #1d2330; --muted: #5b6475; --ring: #2f6fde; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #14171d; --fg: #e7eaf0; --muted: #9aa3b2; --ring: #6c9cff; }
}
body { margin: 0; min-height: 100vh; display: grid; place-items: center; background: var(--bg);
  color: var(--fg); font: 15px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
main { text-align: center; padding: 24px; max-width: 36em; }
.spinner { width: 34px; height: 34px; margin: 0 auto 18px; border-radius: 50%;
  border: 3px solid rgba(128, 128, 128, 0.25); border-top-color: var(--ring);
  animation: spin 0.9s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .spinner { animation: none; } }
h1 { font-size: 20px; margin: 0 0 6px; }
p { margin: 0; color: var(--muted); }
#slow { margin-top: 14px; overflow-wrap: anywhere; }
</style>
</head>
<body>
<main>
<div class="spinner" aria-hidden="true"></div>
<h1 id="title">Opening OrthoStudio XP…</h1>
<p id="text">Its page shows as soon as it is ready.</p>
<p id="slow" hidden></p>
</main>
<script>
const ENGINE = "http://127.0.0.1:%PORT%/";
const LOG = %LOG%;
const fr = (navigator.language || "").toLowerCase().startsWith("fr");
const $ = (id) => document.getElementById(id);
if (fr) {
  document.documentElement.lang = "fr";
  $("title").textContent = "Ouverture d'OrthoStudio XP…";
  $("text").textContent = "Sa page s'affiche dès qu'elle est prête.";
}
const started = Date.now();
async function poll() {
  try {
    // any answer of the engine's port means it listens (no-cors: the answer itself is not read)
    await fetch(ENGINE + "api/status", { mode: "no-cors", cache: "no-store" });
    location.replace(ENGINE);
    return;
  } catch (_err) {
    // not listening yet
  }
  if (Date.now() - started > 45000 && $("slow").hidden) {
    $("slow").hidden = false;
    $("slow").textContent = fr
      ? "Le démarrage est long. S'il n'aboutit pas, le journal " + LOG + " dit pourquoi."
      : "Starting takes long. If it does not end, the log " + LOG + " says why.";
  }
  setTimeout(poll, 400);
}
poll();
</script>
</body>
</html>
"""


def log_path() -> Path:
    """``serve.log`` where the user of this platform would look for it (not created).

    macOS and Windows each have one place people know, ``~/Library/Logs`` and
    ``%LOCALAPPDATA%``, and the platform's own answer is the right one there. Linux's is
    ``~/.local/state/OrthoStudio XP/log``, which nobody finds: a user looked in
    ``~/.orthostudio``, where everything else of ours already lives, found nothing, and said so
    (2026-09-23). On Linux the log is therefore beside the rest, under ``$OSXP_HOME``.
    """
    if sys.platform.startswith("linux"):
        return osxp_home() / "log" / LOG_NAME
    return Path(user_log_dir(APP_NAME, appauthor=False)) / LOG_NAME


def roll_log(path: Path, limit: int = LOG_MAX_BYTES) -> None:
    """Set the log aside as ``<name>.1`` when it has grown past ``limit``, keeping one.

    Nothing here may stop the app from starting: a log that cannot be moved is simply appended
    to, which is what happened before this existed.
    """
    with contextlib.suppress(OSError):
        if path.stat().st_size <= limit:
            return
        path.replace(path.with_name(path.name + ".1"))


def opening_page(port: int, log: Path, *, path: str = "", name: str = APP_NAME) -> bytes:
    """The page the browser shows while the engine starts: it asks the engine's ``port`` again
    every 0.4 s and goes to its page once it answers; after 45 s it names the ``log``. ``path`` and
    ``name``: another page of that port, and what opens, which OrthoStudio XP Live's window shows
    the same way (:func:`orthostudio.live.web.open_window`)."""
    literal = json.dumps(str(log)).replace("</", "<\\/")
    page = _OPENING_PAGE.replace("OrthoStudio XP", name)
    if path:
        page = page.replace(
            "location.replace(ENGINE)", f"location.replace(ENGINE + {json.dumps(path)})"
        )
    return page.replace("%PORT%", str(port)).replace("%LOG%", literal).encode("utf-8")


def _listening(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def engine_here(port: int = ENGINE_PORT, *, timeout_s: float = 5.0) -> bool:
    """Whether the OrthoStudio XP already serving ``port`` is this installation at this version,
    running the files on disk (``GET /api/engine``: the same package folder, the same version, the
    same mark of its code, :mod:`orthostudio.codemark`). ``False`` when another one, an older one,
    one started before its files changed, or something else holds the port: the usual start then
    decides (it is asked to stop, :func:`orthostudio.api.serve.take_over`).

    Asked before the engine's imports, which take seconds: a user on Windows who closed the
    browser and opened the app again saw nothing come, and ended the engine in the Task Manager
    (2026-09-17).
    """
    if not _listening(port):
        return False
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/engine", timeout=timeout_s
        ) as answer:
            doc = json.load(answer)
        engine = doc.get("engine") if isinstance(doc, dict) else None
        root = engine.get("root") if isinstance(engine, dict) else None
        return (
            doc.get("version") == __version__
            and isinstance(root, str)
            and Path(root).resolve() == Path(__file__).resolve().parent
            and engine.get("code") == code_mark()
        )
    except (OSError, ValueError, AttributeError):
        return False


def open_running(
    port: int = ENGINE_PORT,
    *,
    browser: Callable[[str], object] = webbrowser.open,
    timeout_s: float = 5.0,
) -> bool:
    """Open the page of the OrthoStudio XP already serving ``port``, when :func:`engine_here`;
    ``False``, and nothing opened, otherwise."""
    if not engine_here(port, timeout_s=timeout_s):
        return False
    browser(f"http://127.0.0.1:{port}/")
    return True


def open_while_starting(
    port: int = ENGINE_PORT,
    *,
    log: Path,
    browser: Callable[[str], object] = webbrowser.open,
    path: str = "",
    name: str = APP_NAME,
) -> bool:
    """Show the opening page (:func:`opening_page`, ``path`` and ``name`` its own) at once, before
    the engine's long imports: served from a free port of the loopback for
    :data:`OPENING_SERVED_S`, opened in ``browser``.

    ``False``, and nothing shown, when something already listens on the engine's ``port``: the
    usual start opens the running OrthoStudio XP, or asks an older one to stop first. The page is
    on another port than the engine's, so that the engine takes its port without waiting for it.
    """
    if _listening(port):
        return False
    body = opening_page(port, log, path=path, name=name)

    class Opening(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return  # the engine's log is for the engine

    try:
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Opening)
    except OSError:
        return False
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="opening-page", daemon=True).start()
    stop = threading.Timer(OPENING_SERVED_S, server.shutdown)
    stop.daemon = True
    stop.start()
    browser(f"http://127.0.0.1:{server.server_address[1]}/")
    return True


def _note(log: Path, text: str) -> None:
    """One line in the log, in the shape the engine's own starts have."""
    with log.open("a", encoding="utf-8") as out:
        out.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} {APP_NAME}: {text}\n")


FILE_APPEND_DATA = 0x0004
SYNCHRONIZE = 0x00100000
FILE_SHARE_ALL = 0x0007  # read, write and delete: the window's own writes go on beside it
OPEN_ALWAYS = 4
FILE_ATTRIBUTE_NORMAL = 0x80


def append_only(log: Path) -> IO[str]:
    """``log`` opened to write at its end only, whoever else writes there, and so the process it is
    handed to: what ``O_APPEND`` gives on macOS and Linux. On Windows ``open(..., "a")`` only moves
    to the end before each write of its own, in this process: the engine handed that file wrote
    where its own last line had ended, over a line the window had added to the log meanwhile
    ("its window closed"), whose head was lost (a Windows 11, 2026-10-02). A Windows handle opened
    for appending alone (``FILE_APPEND_DATA``) writes at the end, whatever writes."""
    if sys.platform != "win32":
        return log.open("a", encoding="utf-8")
    import _winapi
    import msvcrt

    handle = _winapi.CreateFile(
        str(log),
        FILE_APPEND_DATA | SYNCHRONIZE,
        FILE_SHARE_ALL,
        0,
        OPEN_ALWAYS,
        FILE_ATTRIBUTE_NORMAL,
        0,
    )
    return open(msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_APPEND), "a", encoding="utf-8")


def window_opens(now: float | None = None) -> str:
    """What the window says as it starts its engine: how long Python took to start (known on
    Windows alone, :func:`orthostudio.startclock.process_started_at`), then how long the window
    took to load up to ``now``. That is pywebview, the toolkit under it and, on Windows, .NET
    and the web view's own files.

    The time a start takes is in ``serve.log`` because a cloud PC took more than 45 s to open
    after an install, and the log could not say where the time went (2026-10-02).
    """
    now = time.time() if now is None else now
    said = parts(
        ("Python", span(process_started_at(), STARTED_AT)),
        ("loading the window", span(STARTED_AT, now)),
    )
    return f"its window opens: {said}" if said else "its window opens"


_HELD_ENGINES: list[Any] = []
"""The engines this window started (:func:`start_engine`), their pipes open while it lives."""


def start_engine(log: Path) -> None:
    """Start the engine in a process of its own, apart from this one, its output in ``log``.

    The window is held by the app's own process, which macOS knows by the app it came from; a
    window opened by a process started aside is called Python and carries Python's icon (measured,
    2026-09-20). The engine is the one put aside, and outlives the window on purpose: closing the
    window leaves a build running, and the engine stops by itself a while after its last page
    (``--quit-when-closed``).

    Its output is UTF-8, as the rest of the log is. On Windows a Python writing to a file uses the
    system's code page unless told otherwise: the engine's lines and tracebacks went into
    ``serve.log`` in cp1252, among the app's UTF-8 ones, and Windows' French "a dû être fermée"
    (WinError 10054) left there a byte that a UTF-8 reader refuses or shows as garbage: the
    installer's check failed on it (a French Windows 11, 2026-10-02). ``PYTHONIOENCODING`` sets the
    output alone, and the engine's own processes inherit it. UTF-8 mode (``PYTHONUTF8``) would
    change more: every file and every program's output the engine reads or writes without naming
    an encoding.

    It writes at the log's end, whatever else writes there (:func:`append_only`). It is handed the
    time it was started at (:data:`orthostudio.startclock.LAUNCHED_ENV`), from which it counts its
    own start once it listens, Python's included (``api/serve.py``).

    Its standard input is a pipe this process holds open for as long as it lives
    (:data:`orthostudio.api.presence.WINDOW_HOLDS_ENV`): the engine counts the window as an open
    page until it ends. Its page alone said so every 30 s, and with the Mac's display off WebKit
    stopped the page's timers: five minutes later the engine stopped and took the window with it,
    the app gone from an idle Mac (2026-11-04).
    """
    import subprocess

    from orthostudio.fsutil import NO_CONSOLE_WINDOW

    with append_only(log) as out:
        out.write(
            f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} {APP_NAME}: orthostudio "
            f"{' '.join(ENGINE_ARGS)} (for its own window)\n"
        )
        out.flush()
        engine = subprocess.Popen(
            [sys.executable, "-m", "orthostudio", *ENGINE_ARGS],
            stdin=subprocess.PIPE,
            stdout=out,
            stderr=out,
            # the log's encoding, not the system's code page (cp1252 on a French Windows); the
            # time it is started at, from which it counts its start; and that this window holds it
            env={
                **os.environ,
                "PYTHONIOENCODING": "utf-8",
                LAUNCHED_ENV: repr(time.time()),
                WINDOW_HOLDS_ENV: "1",
            },
            start_new_session=True,
            # pythonw has no console, and a console program it starts flashes a window
            creationflags=NO_CONSOLE_WINDOW,
        )
    # kept, and its pipe with it, for as long as this process lives: let go, the pipe would close
    _HELD_ENGINES.append(engine)


def holds_an_engine() -> bool:
    """Whether an engine this process started (:func:`start_engine`) still runs."""
    return any(engine.poll() is None for engine in _HELD_ENGINES)


def time_to_close(port: int = ENGINE_PORT) -> Callable[[], bool]:
    """Whether the window has nothing left to show; asked while it is open.

    Yes once the engine has answered and then stopped, which is *Quit* from the page: the window
    would otherwise stand on a page with nothing behind it. No while the engine is still coming
    up, so that a slow start does not take the window away from under the opening page.

    Nothing else closes it. An app put away is still an app, and it stays in the Dock until the
    person who opened it says otherwise: OrthoStudio XP does not disappear from under them.
    """
    answered = False

    def close_now() -> bool:
        nonlocal answered
        if _listening(port):
            answered = True
            return False
        return answered

    return close_now


def may_quit() -> bool:
    """What Cmd+Q, the Quit of the app's own menu and the Quit of its Dock menu do.

    They must not take the app away from under a build without a word. The page already has the
    question, in the user's language, with what a build and a queue are worth: the window comes
    back in front, put away or not, and its own Quit button is pressed
    (``orthostudio.window.ask_the_page_to_quit``). This answers no meanwhile; what stops the app
    is the engine stopping, which the page does once the user has said yes (:func:`time_to_close`).

    Yes, at once, when no engine answers: there is nothing to ask about, and nothing to stop.
    """
    from orthostudio import window

    if not _listening(ENGINE_PORT):
        return True
    window.to_the_front(window.PLACE_NAME)
    threading.Thread(
        target=window.ask_the_page_to_quit,
        args=(window.PLACE_NAME,),
        name="ask-the-page-to-quit",
        daemon=True,
    ).start()
    return False


BUILDING_ON_QUIT = (
    "A build is running. Quit OrthoStudio XP and stop it?\n\n"
    "What it has already built is kept: starting the build again carries on from there."
)
"""Asked by the close button where closing quits the app, and only when a build runs.

Closing a window on Windows means quitting the app (a user, 2026-09-20), so the engine goes with
it rather than living on behind a window that is gone: an app that keeps working where nothing
shows it is the very thing this window was made to end. A build is the one thing worth asking
about, and the answer says what it costs, which is the time since its last finished step and not
the work before it (the store is keyed by content: a build started again takes what is there)."""


def a_build_runs(port: int = ENGINE_PORT, *, timeout_s: float = 1.5) -> bool:
    """Whether the engine on ``port`` has a build running or waiting (``GET /api/engine``).

    Asked on the thread that draws, when the close button is pressed, so it does not wait long:
    the engine is on the loopback, and a slow answer is one the user would feel.
    """
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/engine", timeout=timeout_s
        ) as answer:
            doc = json.load(answer)
    except (OSError, ValueError):
        return False
    return isinstance(doc, dict) and doc.get("active_job") is not None


def stop_the_engine(
    port: int = ENGINE_PORT, *, force: bool = False, timeout_s: float = 3.0
) -> bool:
    """Ask the engine on ``port`` to stop (``POST /api/quit``); whether it answered.

    A build running is stopped only with ``force``, which is what the page itself passes once the
    user has said so.
    """
    body = json.dumps({"force": force}).encode("utf-8")
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/quit",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as answer:
            return 200 <= int(answer.status) < 300
    except OSError:
        return False


def on_close() -> Callable[[], bool] | None:
    """What the close button does, which is not the same thing everywhere.

    On macOS it puts the window away: closing a window there does not quit its app, which stays in
    the Dock for the click that brings it back. On Windows and Linux it quits, which is what
    closing a window means there, and the engine stops with it: leaving it to work on behind a
    window that is gone, with nothing to show for it, is the very thing the window was made to
    end. A build is worth asking about first (:data:`BUILDING_ON_QUIT`), and only a build; the
    question is asked aside, and this answers no meanwhile, because the box cannot be drawn by the
    thread waiting for this answer.
    """
    from orthostudio import window

    if window.puts_away_on_close():

        def keep() -> bool:
            window.away(window.PLACE_NAME)
            return False  # the window stays, out of sight, and the icon stays in the Dock

        return keep

    said_yes = [False]

    def quit_the_app() -> bool:
        if said_yes[0]:
            return True  # asked and answered: closing must not ask the same question again
        if not a_build_runs(ENGINE_PORT):
            stop_the_engine(ENGINE_PORT)  # nothing to ask about, and nothing left behind
            return True

        def aside() -> None:
            """Closing the window comes back through here, which is why the answer is kept."""
            if window.ask(APP_NAME, BUILDING_ON_QUIT, name=window.PLACE_NAME):
                stop_the_engine(ENGINE_PORT, force=True)
                said_yes[0] = True
                window.close_now(window.PLACE_NAME)

        threading.Thread(target=aside, name="ask-before-quitting", daemon=True).start()
        return False

    return quit_the_app


def _osxp_window(log: Path, *, beside: bool = False) -> dict[str, Any]:
    """What OrthoStudio XP's window is shown with, the app's first or beside its other window: its
    page, the opening one while the engine starts (which goes to the engine's by itself), and what
    it does at its close, at the app's Quit and once its engine is gone."""
    running = engine_here(ENGINE_PORT)
    url = f"http://127.0.0.1:{ENGINE_PORT}/"
    if not running:
        shown: list[str] = []
        if open_while_starting(ENGINE_PORT, log=log, browser=shown.append) and shown:
            url = shown[0]  # the opening page, which goes to the engine's by itself

    def opens() -> None:
        # what the window's start took; a line that cannot be written must not keep the engine
        # from starting
        with contextlib.suppress(Exception):
            _note(log, "its window opens, beside the app's other one" if beside else window_opens())
        start_engine(log)

    return {
        "url": url,
        "title": APP_NAME,
        "on_shown": None if running else opens,
        "closes_when": time_to_close(ENGINE_PORT),
        "on_close": on_close(),
        "note": lambda text: _note(log, text),
    }


def _app_quit() -> Callable[[], bool]:
    """What the app's Quit does: OrthoStudio XP's own (:func:`may_quit`), or, OrthoStudio XP Live
    switched on, the one that closes both windows, the two being one program
    (``orthostudio.live.web.app_may_quit``)."""
    try:
        from orthostudio.live import enabled
        from orthostudio.live.web import app_may_quit
    except ImportError:
        return may_quit
    return app_may_quit if enabled() else may_quit


def in_a_window(log: Path, *, show: Callable[..., None] | None = None) -> bool:
    """Show the app in a window of its own, and return ``True`` once that window is closed.

    ``False``, and nothing started, when this system has no window to give: the caller opens the
    browser, as every version before 0.1.8 did, and the doctor's ``window`` check says in the page
    what to install for one. The engine starts only once the window is up, behind the page that
    says so, so that a system without one is left as it was found. The app's other window may open
    beside it, in this program (``orthostudio.live``): the call returns once both are closed.
    """
    from orthostudio import window

    stop_listening: Callable[[], None] | None = None
    menu: list[tuple[str, Callable[[], None]]] | None = None
    quits: Callable[[], bool] = may_quit
    if show is None:
        if not window.possible():
            _note(log, window.hint() or "no window of its own on this system")
            return False
        show = window.show
        stop_listening = _brought_by_live(log)
        menu = _window_menu(log)
        quits = _app_quit()
    shown = _osxp_window(log)
    try:
        show(
            shown.pop("url"),
            **shown,
            may_quit=quits,
            **({"menu": menu} if menu is not None else {}),
        )
    except Exception:
        _note(log, "its window could not be shown: the browser opens instead")
        return False
    finally:
        if stop_listening is not None:
            stop_listening()
        _live_ends(log)
    _note(log, "its window closed")
    return True


def open_osxp_here(log: Path | None = None) -> bool:
    """OrthoStudio XP's window in this program, beside the app's other window: brought to the
    front when it is up, else opened, its engine started behind the opening page as at the app's
    start. ``False``, nothing done, when this program shows no window to open it beside: it then
    opens in a program of its own (``orthostudio.live.app_start.open_osxp``)."""
    from orthostudio import window

    if not window.running():
        return False
    if window.shown(window.PLACE_NAME):
        window.to_the_front(window.PLACE_NAME)
        return True
    shown = _osxp_window(log or log_path(), beside=True)
    window.open_another(shown.pop("url"), **shown, place=window.PLACE_NAME)
    return True


def _window_menu(log: Path) -> list[tuple[str, Callable[[], None]]] | None:
    """The Window menu's entries when the app has two windows (OrthoStudio XP Live switched on):
    each brings its window back, or opens it; None, the window's own entry alone, without it."""
    try:
        from orthostudio.live.web import menu_entry
    except ImportError:
        return None
    try:
        live = menu_entry(log)
    except Exception:  # never in the way of the window itself
        return None
    if live is None:
        return None
    return [(APP_NAME, lambda: open_osxp_here(log) and None), live]


def _live_ends(log: Path) -> None:
    """OrthoStudio XP Live opened beside this window, in this program: stopped with the app, its
    page no longer served (``orthostudio.live.web.end_here``)."""
    try:
        from orthostudio.live.web import end_here
    except ImportError:
        return
    try:
        end_here()
    except Exception as exc:
        _note(log, f"OrthoStudio XP Live could not be stopped ({type(exc).__name__}: {exc})")


def _brought_by_live(log: Path) -> Callable[[], None] | None:
    """OrthoStudio XP Live's Build tiles brings this window to the front, put away or not, rather
    than opening another, and this window's Live button opens Live's window beside it, in this
    program (:func:`orthostudio.live.app_start.osxp_window_listens`): the engine that has the
    button is a program of its own. Returns what stops listening; ``None``, nothing listened for,
    without Live or when listening fails."""
    try:
        from orthostudio import window
        from orthostudio.live.app_start import osxp_window_listens
    except ImportError:
        return None

    def live() -> None:
        from orthostudio.live.web import live_window_here

        live_window_here(log)

    try:
        return osxp_window_listens(
            ENGINE_PORT, lambda: window.to_the_front(window.PLACE_NAME), live=live
        )
    except Exception as exc:  # never in the way of the window itself
        _note(
            log, f"Live's Build tiles cannot bring this window back ({type(exc).__name__}: {exc})"
        )
        return None


def _live_first(log: Path) -> bool:
    """OrthoStudio XP Live, when it is switched on (``enabled`` in ``live.toml``): its window
    rather than this one when the pilot chose it, and the choice itself the first time
    (:func:`orthostudio.live.app_start.app_start`). ``False`` without it: this app, as ever."""
    try:
        from orthostudio.live.app_start import app_start
    except ImportError:
        return False
    try:
        return app_start(log)
    except Exception as exc:  # never in the way of the app itself
        _note(log, f"OrthoStudio XP Live could not open ({type(exc).__name__}: {exc})")
        return False


_ACTIVITY: list[object] = []  # the token macOS hands back, held while the app runs


def _no_app_nap() -> None:
    """On a Mac, the app tells macOS it does work the user asked for, latency critical: put
    behind X-Plane, an app is napped, its timers fired late, and Live's downloader stood still up
    to 4.9 s, 1,000 pieces awaited at 0 MB/s, where Live started from a terminal never did
    (2026-11-27). The computer may still sleep when idle."""
    if sys.platform != "darwin":
        return
    try:
        from Foundation import (  # type: ignore[import-not-found]
            NSActivityLatencyCritical,
            NSActivityUserInitiatedAllowingIdleSystemSleep,
            NSProcessInfo,
        )
    except ImportError:
        return
    _ACTIVITY.append(
        NSProcessInfo.processInfo().beginActivityWithOptions_reason_(
            NSActivityUserInitiatedAllowingIdleSystemSleep | NSActivityLatencyCritical,
            "OrthoStudio XP streams photos to X-Plane",
        )
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    log: Path | None = None,
    opening: Callable[..., bool] | None = None,
    running: Callable[[int], bool] | None = None,
    window: Callable[..., None] | bool | None = None,
) -> int:
    """Run the ``orthostudio`` command with ``argv`` (default :data:`DEFAULT_ARGS`), its output
    appended to ``log`` (default :func:`log_path`); returns its exit status.

    Without ``argv``, the app's own start: ``running`` (default :func:`open_running`) opens the
    page of this OrthoStudio XP when it runs already, and nothing starts; else ``opening``
    (default :func:`open_while_starting`) shows the opening page first, and the engine then does
    not open the page again."""
    path = log_path() if log is None else Path(log)
    path.parent.mkdir(parents=True, exist_ok=True)
    roll_log(path)
    starting = not argv
    # the app's own start only: never a test's, which hands in its log and its doubles
    if starting and log is None and window is None and running is None and _live_first(path):
        return 0
    if (
        starting
        and window is not False
        and in_a_window(path, show=window if callable(window) else None)
    ):
        return 0
    if starting and (open_running if running is None else running)(ENGINE_PORT):
        with path.open("a", encoding="utf-8") as out:
            out.write(
                f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} {APP_NAME}: already running, its page "
                "opened\n"
            )
        return 0
    args = list(argv) if argv else list(DEFAULT_ARGS)
    if starting and (open_while_starting if opening is None else opening)(ENGINE_PORT, log=path):
        # the opening page goes to the engine's page by itself
        args = ["serve", "--no-open", "--quit-when-closed", *_PORT_ARGS]

    from orthostudio.cli import app  # after the opening page: the imports are the long part

    if starting:
        _no_app_nap()

    saved = sys.stdout, sys.stderr
    with path.open("a", encoding="utf-8", buffering=1) as out:
        sys.stdout = sys.stderr = out
        try:
            print(
                f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} {APP_NAME}: orthostudio {' '.join(args)}"
            )
            try:
                app(args=args, prog_name="orthostudio")
            except SystemExit as exc:
                return exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
            return 0
        finally:
            sys.stdout, sys.stderr = saved


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
