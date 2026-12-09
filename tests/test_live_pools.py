# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Live's process forks nothing while X-Plane runs (orthostudio.live.pools): its encoders are forked
by a fork server (new Pythons on Windows, tests/test_live_systems.py), a pool that loses one starts
again, X-Plane is found in the system's list of processes and started by posix_spawn on a Mac."""

import os
import select
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

import pytest

from orthostudio.live import pause, pools, scenery


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot fork")
def test_the_encoders_are_forked_by_a_fork_server():
    assert pools.context().get_start_method() == "forkserver"


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS's allocator")
def test_on_a_small_mac_the_fork_server_s_processes_start_without_macos_s_cache():
    """On a Mac of 16 GB (:func:`machine.small_ram`) the fork server's processes start without
    macOS's cache of large blocks, a fork server a pool's start brings up again after it died
    included; a new Python started from Live's process keeps Live's environment, before and after.
    In a Python of its own: a fork server started by another test would be found running."""
    script = (
        "import os, signal, time\n"
        "from concurrent.futures import ProcessPoolExecutor\n"
        "from multiprocessing import forkserver\n"
        "from orthostudio.live import pools\n"
        "pools.start_server()\n"
        "key = 'MallocLargeCache'\n"
        "for spawn in (False, True):\n"
        "    with ProcessPoolExecutor(1, mp_context=pools.context(spawn)) as ex:\n"
        "        print(ex.submit(os.getenv, key).result(timeout=60))\n"
        "with ProcessPoolExecutor(1, mp_context=pools.context()) as ex:\n"
        "    os.kill(forkserver._forkserver._forkserver_pid, signal.SIGKILL)\n"
        "    time.sleep(0.5)\n"
        "    print(ex.submit(os.getenv, key).result(timeout=60))\n"
        "with ProcessPoolExecutor(1, mp_context=pools.context(True)) as ex:\n"
        "    print(ex.submit(os.getenv, key).result(timeout=60))\n"
    )
    env = {k: v for k, v in os.environ.items() if k != "MallocLargeCache"}
    env["OSXP_LIVE_MACHINE"] = "8,16"  # this many cores and GB, whatever this Mac has
    out = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, env=env, timeout=120
    )
    assert out.stdout.split("\n")[:4] == ["0", "None", "0", "None"], out.stderr


def test_a_pool_that_loses_a_process_starts_again():
    lines = []
    make = lambda: ProcessPoolExecutor(max_workers=1, mp_context=pools.context())  # noqa: E731
    with pools.RenewingPool(make, lines.append) as pool:
        died = pool.submit(os._exit, 1)  # a process that dies, as one crashed at a fork
        with pytest.raises(BrokenProcessPool):
            died.result(timeout=60)
        assert pool.submit(pow, 2, 5).result(timeout=60) == 32
    assert pool.renewals == 1
    assert any("its pool started again" in line for line in lines)


class _Lost:
    """A pool that has lost its processes, as every new one would."""

    def submit(self, *args, **kwargs):
        raise BrokenProcessPool("lost")

    def shutdown(self, wait=True, cancel_futures=False):
        pass


def test_pools_lost_again_and_again_stop_the_builder():
    pool = pools.RenewingPool(_Lost, lambda line: None)
    with pytest.raises(BrokenProcessPool):
        pool.submit(pow, 2, 5)
    assert pool.renewals == pools.MAX_RENEWALS


def test_x_plane_is_found_in_the_list_of_processes(monkeypatch):
    monkeypatch.setattr(scenery, "_xplane_running", lambda: pytest.fail("ps was run"))
    monkeypatch.setattr(scenery, "_processes", lambda: {1: ("launchd", 0.0), 7: ("X-Plane", 9.5)})
    assert scenery.xplane_running()
    assert scenery.xplane_started_at() == 9.5
    two = {9: ("X-Plane", 9.5), 7: ("X-Plane", 30.0)}  # one quitting, the next one starting
    monkeypatch.setattr(scenery, "_processes", lambda: two)
    assert scenery.xplane_started_at() == 30.0
    assert scenery.xplane_pid() == 7  # the newest's, whatever its number
    monkeypatch.setattr(scenery, "_processes", lambda: {1: ("launchd", 0.0), 8: ("Finder", 1.0)})
    assert not scenery.xplane_running()
    assert scenery.xplane_started_at() is None


def test_without_that_list_osxp_answers(monkeypatch):
    monkeypatch.setattr(scenery, "_processes", lambda: None)
    monkeypatch.setattr(scenery, "_xplane_running", lambda: True)
    assert scenery.xplane_running()


def test_the_list_of_processes_holds_this_one():
    name, started = scenery._processes()[os.getpid()]
    assert name
    assert 0 < started <= time.time()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS's posix_spawn")
def test_a_command_is_started_without_a_fork(monkeypatch):
    """X-Plane and the pause's guard: neither forks Live's process; the guard keeps nothing else of
    Live's open, a pipe another thread was making as it started included."""
    monkeypatch.setattr(subprocess, "_fork_exec", lambda *a: pytest.fail("Live's process forked"))
    assert scenery._spawn(["/usr/bin/true"]).wait(timeout=30) == 0
    r, w = os.pipe()
    os.set_inheritable(w, True)
    guard = pause.start_guard(os.getpid())
    try:
        os.close(w)
        assert select.select([r], [], [], 5)[0] and os.read(r, 1) == b""  # the guard let it go
    finally:
        os.close(r)
        pause.stop_guard(guard)
    assert guard.poll() is not None
