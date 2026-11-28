# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Where Live's threads spend their time, for test flights only: ``OSXP_LIVE_PROFILE`` names a
file, and a thread of its own looks at every thread's Python stack every SAMPLE_S, then writes the
counts there every WRITE_S and at the end, by thread: the lines each one stood on most, with the
calls above them, down to a request's handler.

macOS's own sampler sees the threads waiting for Python's lock but not the Python lines behind it
(the builder waited half its time, 2026-11-27): this sees the lines, not the lock. A line a thread
stands on while it waits for the lock, or for a socket, a query or a queue, counts as its time
there. The sampler takes the lock itself at each look, about one per cent of it at SAMPLE_S.
"""

from __future__ import annotations

import gc
import os
import sys
import threading
import time
from collections import Counter, defaultdict
from pathlib import Path

from .filesystem import replace

ENV = "OSXP_LIVE_PROFILE"
SAMPLE_S = 0.02
WRITE_S = 30.0
DEPTH = 10  # the line itself and the nine calls above it: a request thread's down to its handler
SHOWN = 12  # lines shown a thread


class Profiler:
    def __init__(self, path: Path, sample_s: float = SAMPLE_S, write_s: float = WRITE_S):
        self.path, self.sample_s, self.write_s = path, sample_s, write_s
        self.counts: dict[str, Counter[tuple[str, ...]]] = defaultdict(Counter)
        self.looks = 0
        self.began = time.monotonic()
        self.stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="live-profiler", daemon=True)
        # Python's collections of its objects, which stop every thread: how many, the longest
        self.collections = 0
        self.collected_s = self.longest_s = 0.0
        self._collecting = 0.0

    def start(self) -> Profiler:
        gc.callbacks.append(self._gc)
        self._thread.start()
        return self

    def _gc(self, phase: str, info: dict) -> None:
        if phase == "start":
            self._collecting = time.perf_counter()
            return
        took = time.perf_counter() - self._collecting
        self.collections += 1
        self.collected_s += took
        self.longest_s = max(self.longest_s, took)

    def close(self) -> None:
        if self._gc in gc.callbacks:
            gc.callbacks.remove(self._gc)
        self.stop.set()
        self._thread.join(timeout=2.0)
        self.write()

    def look(self) -> None:
        """One look at every thread's stack but this one's."""
        names = {t.ident: t.name for t in threading.enumerate()}
        me = threading.get_ident()
        for ident, frame in sys._current_frames().items():
            if ident == me:
                continue
            where = []
            while frame is not None and len(where) < DEPTH:
                code = frame.f_code
                where.append(f"{code.co_name} ({Path(code.co_filename).name}:{frame.f_lineno})")
                frame = frame.f_back
            self.counts[names.get(ident, str(ident))][tuple(where)] += 1
        self.looks += 1

    def write(self) -> None:
        took = time.monotonic() - self.began
        lines = [
            f"{self.looks} looks in {took:.0f} s, one every {self.sample_s * 1000:.0f} ms",
            f"Python's collections: {self.collections}, {self.collected_s:.1f} s in all, the "
            f"longest {self.longest_s * 1000:.0f} ms (every thread stopped meanwhile)",
            "",
        ]
        for name in sorted(self.counts, key=lambda n: -sum(self.counts[n].values())):
            seen = self.counts[name]
            total = sum(seen.values())
            lines.append(f"== {name}: {total} looks")
            for where, n in seen.most_common(SHOWN):
                lines.append(f"  {100 * n / total:5.1f} %  " + "  <  ".join(where))
            lines.append("")
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text("\n".join(lines), encoding="utf-8")
        replace(tmp, self.path)

    def _run(self) -> None:
        last = time.monotonic()
        while not self.stop.wait(self.sample_s):
            self.look()
            if time.monotonic() - last >= self.write_s:
                last = time.monotonic()
                self.write()


def from_env() -> Profiler | None:
    """A profiler writing where ``OSXP_LIVE_PROFILE`` says, started; None without it."""
    path = os.environ.get(ENV)
    return Profiler(Path(path)).start() if path else None
