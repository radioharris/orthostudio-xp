# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The ``yOrthoStudio_Overlays`` pack: X-Plane's own overlays, without the mesh.

Ortho4XP's step 4 (``O4_Overlay_Utils.py``) cut in binary out of the DSF's atoms, the 7z
decompressed in memory, with by-name exclusions.
"""

from __future__ import annotations

from orthostudio.model import TileRef
from orthostudio.overlays.build import (
    OVERLAY_PACK,
    OverlayResult,
    OverlayStats,
    TileLike,
    build_overlay,
    build_overlay_detailed,
    overlay_dsf_path,
)
from orthostudio.overlays.dsfcut import OverlayDsf, overlay_dsf
from orthostudio.overlays.dsftool import find_dsftool
from orthostudio.overlays.exclusions import (
    DEFAULT_EXCLUDED_POLYGONS,
    OverlayExclusions,
    exclusions_by_name,
    resolve_network_exclusions,
    resolve_polygon_exclusions,
)
from orthostudio.overlays.source import overlay_source_path, resolve_global_scenery_dir

__all__ = [
    "DEFAULT_EXCLUDED_POLYGONS",
    "OVERLAY_PACK",
    "OverlayDsf",
    "OverlayExclusions",
    "OverlayResult",
    "OverlayStats",
    "TileLike",
    "TileRef",
    "build_overlay",
    "build_overlay_detailed",
    "exclusions_by_name",
    "find_dsftool",
    "overlay_dsf",
    "overlay_dsf_path",
    "overlay_source_path",
    "resolve_global_scenery_dir",
    "resolve_network_exclusions",
    "resolve_polygon_exclusions",
]
