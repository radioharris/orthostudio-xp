# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""What a start of Live does that takes long, said in the window while it goes: why the pack is
set up (a released Live's regions converted once after the update, a region installed or updated
since, the meshes otherwise changed), for which regions, and how far the step under way is, with a
bar. A first start after the update took 17.6 s on a Windows computer in the cloud, 3.5 s on a Mac,
under one line saying « it can take a while » (the user, 2026-11-29: say exactly what is done, and
that it is done once)."""

from __future__ import annotations

import threading
from typing import Any

UPDATE, REGION, MESHES = "update", "region", "meshes"
"""Why a start sets the pack up: a released Live's regions converted, once after the update
(``meshstore.settle``); regions installed, updated, or in a pack of before; the meshes otherwise
changed (a region deleted, a disk unplugged, another tool's mesh): ``region.setup_why``."""

CONVERT, LIST, SETUP = "convert", "list", "setup"
"""Its long steps, each counted: a released region turned into squares (``meshstore.convert``),
a region's terrain lists read (``names.one_region``), the pack's textures sorted
(``region._to_squares``)."""


class StartWork:
    """The start under way's long work, read by the window (``control.status``); a start nobody
    watches counts it all the same (:data:`UNSEEN`)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.why = ""
        self.regions: list[str] = []
        self.step = ""
        self.region = ""
        self.done = 0
        self.total = 0

    def said(self, why: str, regions: list[str]) -> None:
        """Why the pack is set up, and for which regions (their folders' names)."""
        with self._lock:
            self.why, self.regions = why, list(regions)

    def begin(self, step: str, region: str, total: int) -> None:
        """A step of ``total`` items begins, for ``region``."""
        with self._lock:
            self.step, self.region, self.done, self.total = step, region, 0, total

    def advance(self) -> None:
        """One more item of the step under way done."""
        with self._lock:
            self.done = min(self.done + 1, self.total)

    def over(self) -> None:
        """The long work done: the window says the start's next steps."""
        with self._lock:
            self.why, self.regions = "", []
            self.step, self.region, self.done, self.total = "", "", 0, 0

    def snapshot(self) -> dict[str, Any] | None:
        """What the window shows; None while no long work is said."""
        with self._lock:
            if not self.why:
                return None
            return {
                "why": self.why,
                "regions": list(self.regions),
                "step": self.step,
                "region": self.region,
                "done": self.done,
                "total": self.total,
            }


UNSEEN = StartWork()
"""The work of a start nobody watches (the command line, a region's own set-up): counted, never
shown."""
