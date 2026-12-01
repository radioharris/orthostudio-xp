# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Where DSFTool (Laminar Research's X-Plane scenery tools) is, which the installers ship for the
8K test kit (``tools/8k-test``)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from orthostudio.programs import installed_program

__all__ = ["dsftool_platform_dir", "find_dsftool"]

DSFTOOL_DIR = Path(__file__).resolve().parents[3] / "native" / "dsftool"
"""OrthoStudio XP's own DSFTool binaries, one per platform (``native/dsftool/README.md``)."""


def dsftool_platform_dir() -> str:
    """``mac``, ``win`` or ``lin``: the sub-directory of the binary for this platform, the same
    names as Ortho4XP's ``Utils/`` (``O4_Overlay_Utils.py:17-25``)."""
    if sys.platform == "darwin":
        return "mac"
    if sys.platform.startswith("win"):
        return "win"
    return "lin"


def find_dsftool(*, own_dir: Path | None = None) -> Path | None:
    """OrthoStudio XP's DSFTool for this platform, if it is there and executable: the installer's
    copy, else ``native/dsftool/<os>/DSFTool[.exe]`` of the repository (or of ``own_dir`` in
    tests)."""
    if own_dir is None:
        installed = installed_program("DSFTool")
        if installed is not None:
            return installed
    sub = dsftool_platform_dir()
    exe = "DSFTool.exe" if sub == "win" else "DSFTool"
    path = (DSFTOOL_DIR if own_dir is None else Path(own_dir)) / sub / exe
    return path if path.is_file() and os.access(path, os.X_OK) else None
