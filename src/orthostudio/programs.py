# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Where OrthoStudio XP finds the two programs it ships, Triangle4XP, which builds its meshes, and
DSFTool, which the 8K test kit runs (``tools/8k-test``), and the library that makes Live's smaller
levels of a texture and finishes its BC1 blocks, those of Build's night textures too
(``osxp_levels``, ``orthostudio.live.imaging``).

An installer puts them in ``orthostudio/bin``, next to this module.
A checkout of the repository builds Triangle4XP into ``native/triangle4xp/build`` and the library
into ``native/levels/build``, and ships DSFTool in ``native/dsftool/<os>``; Triangle4XP's finder,
the library's and the kit fall back on those.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

__all__ = ["PACKAGE_BIN", "executable_name", "installed_program", "library_name", "native_library"]

PACKAGE_BIN = Path(__file__).resolve().parent / "bin"
"""The programs an installer ships with the package; absent from a checkout."""

NATIVE = Path(__file__).resolve().parents[2] / "native"
"""A checkout's native sources and builds."""


def executable_name(name: str) -> str:
    """``Triangle4XP``, or ``Triangle4XP.exe`` on Windows."""
    return f"{name}.exe" if sys.platform == "win32" else name


def installed_program(name: str, *, bin_dir: Path | None = None) -> Path | None:
    """The program ``name`` an installer put in ``orthostudio/bin`` (or ``bin_dir`` in tests), if
    it is there and executable."""
    path = (PACKAGE_BIN if bin_dir is None else Path(bin_dir)) / executable_name(name)
    return path if path.is_file() and os.access(path, os.X_OK) else None


def library_name(name: str, platform: str = sys.platform) -> str:
    """``osxp_levels.dylib`` on a Mac, ``.dll`` on Windows, ``.so`` elsewhere."""
    return name + {"darwin": ".dylib", "win32": ".dll"}.get(platform, ".so")


def native_library(name: str, folder: str, *, bin_dir: Path | None = None) -> Path | None:
    """The library ``name`` an installer put in ``orthostudio/bin`` (or ``bin_dir`` in tests), else
    a checkout's build of it in ``native/<folder>/build``; None where neither is there."""
    for where in (PACKAGE_BIN if bin_dir is None else Path(bin_dir), NATIVE / folder / "build"):
        path = where / library_name(name)
        if path.is_file():
            return path
    return None
