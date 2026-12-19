# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Start other programs: every launch of the app goes through here.

On a Mac a program is never started by forking the app's process: a fork runs the fork handlers
of the libraries already loaded, and some of them can kill the child before it runs the program.
A small Python is started instead with posix_spawn; it closes what it inherited, sets the session
and the folder asked for, then becomes the program. Elsewhere nothing changes. On Windows no
program opens a console window of its own (the app runs in ``pythonw``).
"""

from __future__ import annotations

import errno
import os
import shutil
import subprocess
import sys
import webbrowser
from typing import Any

__all__ = ["NO_CONSOLE_WINDOW", "open_url", "popen", "run"]

NO_CONSOLE_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)
"""``CREATE_NO_WINDOW`` on Windows, 0 elsewhere: the default ``creationflags`` of every launch."""

_IN_BETWEEN = """\
import os, signal, sys
session, folder, program, *cmd = sys.argv[1:]
for fd in os.listdir("/dev/fd"):
    if int(fd) > 2:
        try:
            os.close(int(fd))
        except OSError:
            pass
if session == "1":
    os.setsid()
signal.signal(signal.SIGPIPE, signal.SIG_DFL)
signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
try:
    if folder:
        os.chdir(folder)
    os.execv(program, cmd)
except OSError as e:
    os.write(2, f"{program}: {e.strerror}\\n".encode())
    os._exit(127)
"""
"""The small Python of a Mac. Pipes and sockets other threads were opening may have reached it,
so it closes all but the standard three; and it gives the program the signals Python ignores."""


def _missing(name: str) -> FileNotFoundError:
    return FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), name)


def _prepared(cmd: list[str], kw: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
    """The command and keywords for ``subprocess``: on a Mac, those that start it without a fork."""
    kw.setdefault("creationflags", NO_CONSOLE_WINDOW)
    args = [os.fspath(x) for x in cmd]
    if sys.platform != "darwin":
        return args, kw
    found = shutil.which(args[0], path=os.pathsep.join(os.get_exec_path(kw.get("env"))))
    if found is None:
        raise _missing(args[0])
    cwd = kw.pop("cwd", None)
    folder = os.fspath(cwd) if cwd is not None else ""
    if folder and not os.path.isdir(folder):
        raise _missing(folder)
    session = "1" if kw.pop("start_new_session", False) else "0"
    kw["close_fds"] = False  # the small Python closes them
    program = os.path.abspath(found)
    return [sys.executable, "-I", "-S", "-c", _IN_BETWEEN, session, folder, program, *args], kw


def popen(cmd: list[str], **kw: Any) -> subprocess.Popen:
    """Start ``cmd`` as :class:`subprocess.Popen` does, with the same keywords."""
    args, kw = _prepared(cmd, kw)
    child = subprocess.Popen(args, **kw)
    if sys.platform == "darwin":
        child.args = cmd  # what errors and logs show, not the small Python
    return child


def run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess:
    """Run ``cmd`` to its end as :func:`subprocess.run` does, with the same keywords."""
    args, kw = _prepared(cmd, kw)
    if sys.platform != "darwin":
        return subprocess.run(args, **kw)
    try:
        done = subprocess.run(args, **kw)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        e.cmd = cmd  # what errors and logs show, not the small Python
        raise
    done.args = cmd
    return done


def open_url(url: str) -> bool:
    """Open ``url`` in the default browser. True when the system took it."""
    if sys.platform != "darwin":
        return webbrowser.open(url)
    try:
        done = run(
            ["/usr/bin/open", url],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0
