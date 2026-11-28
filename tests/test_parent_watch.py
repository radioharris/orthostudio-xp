# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The engine's worker processes, and Live's, leave when the process that started them is gone.

Killed during a build, the engine left 11 workers behind, idle, holding about 7.3 GB of memory and
files on the data disk (2026-10-15); Live's app killed at the end of test flights left 10 fork
servers behind, with 202 idle encoders (2026-11-28). Here a real parent starts a pool the way the
engine does (``spawn``), or the way Live does (its fork server, orthostudio.live.pools) with the
downloads' process, is killed from outside, and what it started must be gone a few seconds later;
the same pool without the watch, killed at the same time, keeps its processes, which proves the
test sees the difference.
"""

from __future__ import annotations

import contextlib
import inspect
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from orthostudio.masks import build as masks_build
from orthostudio.parentwatch import leave_with_parent
from orthostudio.pipeline import textures
from orthostudio.sched import workers

PARENT = textwrap.dedent(
    """
    import multiprocessing as mp, os, sys, time
    from concurrent.futures import ProcessPoolExecutor
    from orthostudio.parentwatch import leave_with_parent

    def plain():
        pass

    def pid(_):
        time.sleep(0.05)
        return os.getpid()

    if __name__ == "__main__":
        init = leave_with_parent if sys.argv[1] == "watch" else plain
        pool = ProcessPoolExecutor(2, mp_context=mp.get_context("spawn"), initializer=init)
        list(pool.map(pid, range(8)))
        with open(sys.argv[2], "w") as f:  # every worker the pool started, busy or not
            f.write(" ".join(map(str, sorted(pool._processes))))
        time.sleep(120)
    """
)

LIVE_PARENT = textwrap.dedent(
    """
    import multiprocessing, sys, time
    from concurrent.futures import ProcessPoolExecutor
    from multiprocessing import forkserver
    from orthostudio.live import pools
    from orthostudio.live.downloader import DownloadProcess
    from orthostudio.live.providers import Provider

    if __name__ == "__main__":
        pools.start_server()
        ctx = pools.context()
        if sys.argv[1] == "plain":  # the same start method without the watch
            ctx = multiprocessing.get_context(ctx.get_start_method())
        pool = ProcessPoolExecutor(2, mp_context=ctx)
        list(pool.map(time.sleep, [0.05] * 8))
        pids = sorted(pool._processes)
        if sys.argv[1] == "watch":
            p = Provider(code="LOCAL", url_template="http://127.0.0.1:9/{zoom}/{x}/{y}", max_zl=19)
            downloads = DownloadProcess(p, lambda *a: None, max_in_flight=1, fallback=None)
            pids.append(downloads._process.pid)
        if sys.platform != "win32":  # the fork server waits for every process it forked
            pids.append(forkserver._forkserver._forkserver_pid)
        with open(sys.argv[2], "w") as f:
            f.write(" ".join(map(str, pids)))
        time.sleep(120)
    """
)


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, check=False
        ).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _left_after_kill(tmp_path: Path, parent_code: str) -> dict[str, list[int]]:
    """A parent with the watch and one without, killed together: what each started that is still
    there once the first's are gone, or 15 s later."""
    script = tmp_path / "parent.py"
    script.write_text(parent_code, encoding="utf-8")
    modes = ("watch", "plain")
    outs = {mode: tmp_path / f"{mode}.pids" for mode in modes}
    parents = {
        mode: subprocess.Popen(
            [sys.executable, str(script), mode, str(outs[mode])], env=os.environ.copy()
        )
        for mode in modes
    }
    pids: dict[str, list[int]] = {}
    try:
        deadline = time.monotonic() + 60
        for mode in modes:
            while not (outs[mode].is_file() and outs[mode].read_text().strip()):
                assert time.monotonic() < deadline, f"the {mode} pool never answered"
                assert parents[mode].poll() is None, f"the {mode} parent ended on its own"
                time.sleep(0.1)
            pids[mode] = [int(p) for p in outs[mode].read_text().split()]
    finally:
        for parent in parents.values():
            if sys.platform == "win32":
                parent.kill()
            else:
                os.kill(parent.pid, signal.SIGKILL)  # as a crash: nothing runs in the parent
            parent.wait()
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and any(_alive(p) for p in pids.get("watch", ())):
        time.sleep(0.2)
    left = {mode: [p for p in got if _alive(p)] for mode, got in pids.items()}
    for p in [p for got in left.values() for p in got]:  # never leave them behind
        with contextlib.suppress(OSError):
            os.kill(p, signal.SIGTERM)
    return left


def test_workers_leave_when_their_parent_is_killed(tmp_path: Path) -> None:
    left = _left_after_kill(tmp_path, PARENT)
    assert left["plain"], "without the watch the workers stay: the control"
    assert left["watch"] == []


def test_live_s_processes_leave_when_live_is_killed(tmp_path: Path) -> None:
    """The encoders, the downloads' process and, on a Mac and on Linux, the fork server."""
    left = _left_after_kill(tmp_path, LIVE_PARENT)
    assert left["plain"], "without the watch the encoders and the fork server stay: the control"
    assert left["watch"] == []


def test_the_engine_s_three_pools_watch_their_parent() -> None:
    assert "leave_with_parent()" in inspect.getsource(workers.cpu_init)
    assert "leave_with_parent()" in inspect.getsource(textures._worker_init)
    assert "initializer=leave_with_parent" in inspect.getsource(masks_build)


def test_the_main_process_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine itself has no parent of ours: nothing to watch, nothing started."""
    started: list[object] = []
    monkeypatch.setattr("threading.Thread.start", lambda self: started.append(self))
    leave_with_parent()
    assert started == []
