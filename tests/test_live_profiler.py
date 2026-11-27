# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The test flights' profiler: each thread's lines, written by thread name."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from orthostudio.live import profiler


def spin(stop: threading.Event) -> None:
    while not stop.is_set():
        sum(range(1000))


def test_the_lines_a_thread_stands_on_are_counted_under_its_name(tmp_path: Path, monkeypatch):
    out = tmp_path / "profile.txt"
    monkeypatch.setenv(profiler.ENV, str(out))
    stop = threading.Event()
    busy = threading.Thread(target=spin, args=(stop,), name="live-busy")
    busy.start()
    p = profiler.from_env()
    assert p is not None
    try:
        time.sleep(0.3)
    finally:
        p.close()
        stop.set()
        busy.join()
    text = out.read_text()
    assert "== live-busy:" in text and "spin (test_live_profiler.py:" in text
    assert p.looks > 0


def test_nothing_without_the_variable(monkeypatch):
    monkeypatch.delenv(profiler.ENV, raising=False)
    assert profiler.from_env() is None
