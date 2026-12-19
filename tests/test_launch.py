# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Every program the app starts goes through ``orthostudio.launch``, which never forks the app's
process on a Mac."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from orthostudio import launch

SRC = Path(__file__).resolve().parents[1] / "src" / "orthostudio"
LAUNCHERS = {
    "subprocess": {"run", "Popen", "call", "check_call", "check_output", "getoutput"},
    "webbrowser": {"open", "open_new", "open_new_tab"},
    "os": {"system", "popen", "fork", "posix_spawn", "posix_spawnp", "spawnv", "spawnvp"},
    "asyncio": {"create_subprocess_exec", "create_subprocess_shell"},
}

on_a_mac = pytest.mark.skipif(sys.platform != "darwin", reason="posix_spawn is the Mac's rule")


def test_no_program_is_started_but_through_launch() -> None:
    elsewhere: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        if path.name == "launch.py" and path.parent == SRC:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                names = {a.name for a in node.names}
                module = node.module
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
            ):
                names, module = {node.func.attr}, node.func.value.id
            else:
                continue
            if names & LAUNCHERS.get(module or "", set()):
                elsewhere.append(f"{path.relative_to(SRC)}:{node.lineno}")
    assert elsewhere == [], f"programs started without orthostudio.launch: {elsewhere}"


@pytest.fixture
def no_fork(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make a fork of this process fail, as the fork handlers of a loaded library can."""

    def forked(*args: Any, **kw: Any) -> None:
        raise AssertionError("the process forked")

    monkeypatch.setattr(subprocess, "_fork_exec", forked)


@on_a_mac
@pytest.mark.usefixtures("no_fork")
def test_a_program_named_without_its_folder_starts_without_a_fork() -> None:
    done = launch.run(["echo", "hello"], capture_output=True, text=True)
    assert done.stdout == "hello\n"


@on_a_mac
@pytest.mark.usefixtures("no_fork")
def test_pipes_both_ways_work_without_a_fork() -> None:
    with launch.popen(["cat"], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        out, _ = child.communicate(b"through the pipe", timeout=30)
    assert out == b"through the pipe"


@on_a_mac
@pytest.mark.usefixtures("no_fork")
def test_a_working_folder_and_a_new_session_are_set_without_a_fork(tmp_path: Path) -> None:
    says = "import os, sys; print(os.getcwd(), os.getsid(0) == os.getpid(), sys.argv[1], sep='\\n')"
    done = launch.run(
        [sys.executable, "-c", says, "kept"],
        cwd=tmp_path,
        start_new_session=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    folder, leads, argument = done.stdout.splitlines()
    assert Path(folder).resolve() == tmp_path.resolve()
    assert leads == "True" and argument == "kept"


@on_a_mac
@pytest.mark.usefixtures("no_fork")
def test_the_environment_given_reaches_the_program(tmp_path: Path) -> None:
    env = {**os.environ, "OSXP_LAUNCH_TEST": "given"}
    for cwd in (None, tmp_path):
        echo = ["/bin/sh", "-c", "echo $OSXP_LAUNCH_TEST"]
        done = launch.run(echo, env=env, cwd=cwd, capture_output=True, text=True)
        assert done.stdout == "given\n"


@on_a_mac
@pytest.mark.usefixtures("no_fork")
def test_a_missing_program_or_folder_is_said_missing(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        launch.run(["osxp-no-such-program"])
    with pytest.raises(FileNotFoundError):
        launch.run(["echo"], cwd=tmp_path / "gone")


@on_a_mac
@pytest.mark.usefixtures("no_fork")
def test_the_program_inherits_nothing_but_its_three_streams() -> None:
    """Another thread's pipe, inheritable for an instant on a Mac, never reaches the program."""
    read, write = os.pipe()
    os.set_inheritable(write, True)
    try:
        says = f"import os\ntry:\n    os.fstat({write})\nexcept OSError:\n    print('closed')"
        done = launch.run([sys.executable, "-c", says], capture_output=True, text=True, timeout=60)
    finally:
        os.close(read)
        os.close(write)
    assert done.stdout == "closed\n"


@on_a_mac
@pytest.mark.usefixtures("no_fork")
def test_a_broken_pipe_stops_the_program_as_usual() -> None:
    pipe = ["/bin/bash", "-c", "yes | head -1 > /dev/null; echo ${PIPESTATUS[0]}"]
    done = launch.run(pipe, capture_output=True, text=True, timeout=60)
    assert done.stdout == "141\n"  # 128 + SIGPIPE, not "Broken pipe" from an ignored signal


def test_every_launch_asks_for_no_console_window(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(
        subprocess, "Popen", lambda args, **kw: seen.append(kw) or SimpleNamespace()
    )
    launch.popen([sys.executable, "-c", "pass"])
    launch.popen([sys.executable, "-c", "pass"], creationflags=8)
    assert [kw["creationflags"] for kw in seen] == [launch.NO_CONSOLE_WINDOW, 8]


def test_elsewhere_the_call_is_left_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[list[str], dict[str, Any]]] = []
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: seen.append((args, kw)))
    launch.popen(["echo", "x"], cwd="/", start_new_session=True)
    kw = {"cwd": "/", "start_new_session": True, "creationflags": launch.NO_CONSOLE_WINDOW}
    assert seen == [(["echo", "x"], kw)]


@on_a_mac
@pytest.mark.usefixtures("no_fork")
def test_errors_name_the_program_not_the_python_in_between() -> None:
    with launch.popen(["sleep", "0"]) as child:
        assert child.args == ["sleep", "0"]
    with pytest.raises(subprocess.TimeoutExpired) as late:
        launch.run(["sleep", "5"], timeout=0.5)
    assert late.value.cmd == ["sleep", "5"]
    assert launch.run(["true"]).args == ["true"]


@on_a_mac
@pytest.mark.usefixtures("no_fork")
def test_a_program_that_cannot_run_says_why(tmp_path: Path) -> None:
    program = tmp_path / "not-a-program"
    program.write_bytes(b"\x00\x01\x02")
    program.chmod(0o755)
    done = launch.run([str(program)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 127
    assert done.stderr == f"{program}: Exec format error\n"
