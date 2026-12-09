# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
import os
import subprocess
import sys

from orthostudio import __version__


def test_version_is_set() -> None:
    assert __version__


def test_numpy_s_matrix_library_on_one_thread_unless_set_before() -> None:
    """The program sets it as its package loads, before numpy; a value given before is kept."""
    env = {k: v for k, v in os.environ.items() if k != "OPENBLAS_NUM_THREADS"}
    script = "import orthostudio, os; print(os.environ['OPENBLAS_NUM_THREADS'])"

    def run(extra: dict[str, str]) -> str:
        return subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            env=env | extra,
            timeout=60,
        ).stdout.strip()

    assert run({}) == "1"
    assert run({"OPENBLAS_NUM_THREADS": "4"}) == "4"
