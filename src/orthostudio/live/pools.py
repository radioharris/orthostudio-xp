# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Live's encoding processes: forked from a small process of their own, and a pool started again
when it loses one.

A process started from Live's own may die before it runs anything (2026-09-28, a comparison flight
from LFBO): OrthoStudio XP's engine, which Live's process loads, keeps PROJ's database open, PROJ
closes it in every new process, and macOS's log crashed it there. The pool of the first 8192 px
texture of the flight was broken for good, the builder stopped, and Live with it. So on a Mac and
on Linux the encoders are forked by a fork server (:func:`context`): a bare Python, started from
Live's process once, as early as it can (:func:`start_server`, before the engine is loaded), where
forking is safe. Windows forks nothing: each encoder is a new Python there, which imports what it
runs and nothing of Live's process. And a pool that loses a process all the same, to a crash or to
a system short of memory, starts again (:class:`RenewingPool`): the textures it was encoding fail
and are queued again, and Live goes on. Nor does Live's process fork commands while it streams: the
system's list of processes says whether X-Plane runs, and posix_spawn, which does not fork,
launches it on a Mac (orthostudio.live.scenery), and the pause's guard (orthostudio.live.pause).

Every process started from here leaves as soon as the one that started it is gone, as the engine's
workers do (orthostudio.parentwatch): neither its pool's queue nor the fork server's pipe tells it
that Live was killed.

On a Mac with little memory (``machine.SMALL_RAM_GB``) the fork server starts in
:data:`SERVER_ENV`, without macOS's cache of large blocks, and so does every process it forks: an
encoder gives back a texture's big buffers once it is built instead of keeping its largest one, for
a little more processor time, as X-Plane's square makers do. A larger Mac, short of nothing, keeps
the cache.
"""

from __future__ import annotations

import contextlib
import os
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from multiprocessing import forkserver
from multiprocessing.context import BaseContext, SpawnContext, SpawnProcess
from typing import Any

from orthostudio.live import machine
from orthostudio.parentwatch import leave_with_parent

RENEW_WINDOW_S = 60.0
MAX_RENEWALS = 5  # pools lost within RENEW_WINDOW_S beyond which something else is wrong


class _LeavesWithParent:
    """A process of Live's, which ends as soon as the one that started it is gone."""

    def run(self) -> None:
        leave_with_parent()
        super().run()  # type: ignore[misc]


class _SpawnProcess(_LeavesWithParent, SpawnProcess):
    pass


class _SpawnContext(SpawnContext):
    Process = _SpawnProcess


if sys.platform != "win32":
    from multiprocessing.context import ForkServerContext, ForkServerProcess

    class _ForkServerProcess(_LeavesWithParent, ForkServerProcess):
        def start(self) -> None:
            with _builders_env():  # a fork server this start brings up again after it died
                super().start()

    class _ForkServerContext(ForkServerContext):
        Process = _ForkServerProcess


SERVER_ENV = (
    {"MallocLargeCache": "0"}
    if sys.platform == "darwin" and machine.small_ram(machine.machine()[1])
    else {}
)
"""The fork server's environment beside Live's own, read by macOS's allocator as a process starts
(the module's docstring); put in the C environment while each of its processes starts (one may
bring the server up again), never in ``os.environ``: a program another thread starts at that
moment may start with it too."""

_ENV_LOCK = threading.Lock()


@contextlib.contextmanager
def _builders_env():
    """:data:`SERVER_ENV` in the C environment while a process of the fork server's, or the server,
    starts; as it was after."""
    with _ENV_LOCK:
        try:
            for key, value in SERVER_ENV.items():
                os.putenv(key, value)
            yield
        finally:
            for key in SERVER_ENV:
                if key in os.environ:
                    os.putenv(key, os.environ[key])
                else:
                    os.unsetenv(key)


def context(spawn: bool = False) -> BaseContext:
    """The fork server's, with nothing loaded in it: each process it forks imports what it runs.
    On Windows, which has no fork, or with ``spawn``, a new Python for each process, which does the
    same. Each of its processes leaves when the one that started it is gone."""
    if spawn or sys.platform == "win32":
        return _SpawnContext()
    ctx = _ForkServerContext()
    ctx.set_forkserver_preload([])
    return ctx


def start_server() -> None:
    """Start the fork server now, while Live's process is small: the first pool would start it
    otherwise, from a process that may have loaded PROJ by then, and starts it again if it died.
    Nothing to start on Windows."""
    if sys.platform == "win32":
        return
    context()
    with _builders_env(), contextlib.suppress(OSError):
        forkserver.ensure_running()


class RenewingPool:
    """A process pool that starts again when it has lost a process: what it was running fails
    (``BrokenProcessPool``), what is submitted next goes to a new pool. More than MAX_RENEWALS
    pools lost within RENEW_WINDOW_S: the error, as a plain pool gives it."""

    def __init__(self, make: Callable[[], ProcessPoolExecutor], log: Callable[[str], None]) -> None:
        self._make = make
        self._log = log
        self._pool = make()
        self._lost: list[float] = []
        self.renewals = 0

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future:
        while True:
            try:
                return self._pool.submit(fn, *args, **kwargs)
            except (BrokenProcessPool, OSError) as e:  # OSError: the fork server did not start
                self._renew(e)

    def _renew(self, cause: BaseException) -> None:
        now = time.monotonic()
        self._lost = [t for t in self._lost if now - t < RENEW_WINDOW_S] + [now]
        if len(self._lost) > MAX_RENEWALS:
            raise BrokenProcessPool(
                f"{len(self._lost)} encoding pools lost within {RENEW_WINDOW_S:.0f} s"
            ) from cause
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._pool = self._make()
        self.renewals += 1
        self._log(f"  an encoding process died ({cause}): its pool started again")

    def shutdown(self, wait: bool = True, cancel_futures: bool = False) -> None:
        self._pool.shutdown(wait=wait, cancel_futures=cancel_futures)

    def __enter__(self) -> RenewingPool:
        return self

    def __exit__(self, *exc: object) -> None:
        self.shutdown()
