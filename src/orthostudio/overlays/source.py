# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Locate the Global Scenery DSF of a tile.

The source folder is the one just above ``Earth nav data`` (Ortho4XP's ``custom_overlay_src``,
typically ``<X-Plane>/Global Scenery/X-Plane 12 Global Scenery``, or ``X-Plane 12 Demo Areas``
beside it for a tile only they have). X-Plane 12 ships its DSFs as 7z archives, read in memory
(``orthostudio.dsf.xp12.read_global_scenery_dsf``).
"""

from __future__ import annotations

from pathlib import Path

from orthostudio.dsf.xp12 import global_scenery_dsf
from orthostudio.model import TileRef

__all__ = [
    "XP12_GLOBAL_SCENERY",
    "overlay_source_path",
    "resolve_global_scenery_dir",
]

XP12_GLOBAL_SCENERY = Path("Global Scenery") / "X-Plane 12 Global Scenery"
EARTH_NAV_DATA = "Earth nav data"


def resolve_global_scenery_dir(global_scenery_dir: Path) -> Path:
    """The folder holding ``Earth nav data``.

    ``global_scenery_dir`` may be that folder itself, or an X-Plane root (then
    ``Global Scenery/X-Plane 12 Global Scenery`` under it). Returned unchanged when neither
    matches: the caller reports the missing file with its full path.
    """
    d = Path(global_scenery_dir)
    if (d / EARTH_NAV_DATA).is_dir():
        return d
    xp12 = d / XP12_GLOBAL_SCENERY
    if (xp12 / EARTH_NAV_DATA).is_dir():
        return xp12
    return d


def overlay_source_path(global_scenery_dir: Path, lat: int, lon: int) -> Path:
    """``<dir>/Earth nav data/+40+000/+43+005.dsf`` (``O4_Overlay_Utils.py:40-44``), or the one
    of X-Plane 12's Demo Areas (:func:`orthostudio.dsf.xp12.global_scenery_dsf`)."""
    root = resolve_global_scenery_dir(global_scenery_dir)
    return global_scenery_dsf(root, TileRef(lat, lon))
