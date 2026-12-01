# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""``build_overlay``: one overlay DSF from the Global Scenery DSF of a tile.

The source is read in memory (a 7z archive decompressed there), its roads, forests and buildings
cut out of its atoms in binary (:func:`orthostudio.overlays.dsfcut.overlay_dsf`, the cut Live
makes too), and the result put in place atomically under
``<out_root>/yOrthoStudio_Overlays/Earth nav data/<10x10>/<tile>.dsf``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from orthostudio.dsf.container import DsfFormatError
from orthostudio.dsf.xp12 import SEVENZIP_MAGIC, read_global_scenery_dsf
from orthostudio.errors import OsxpError
from orthostudio.fsutil import atomic_write_bytes
from orthostudio.meter import written
from orthostudio.model import OVERLAY_PACK, TileRef
from orthostudio.overlays.dsfcut import overlay_dsf
from orthostudio.overlays.exclusions import OverlayExclusions
from orthostudio.overlays.source import overlay_source_path
from orthostudio.tilefiles.paths import round_latlon, short_latlon

__all__ = [
    "OVERLAY_PACK",
    "OverlayResult",
    "OverlayStats",
    "TileLike",
    "build_overlay",
    "build_overlay_detailed",
    "overlay_dsf_path",
]


class TileLike(Protocol):
    """What the builder needs of a tile: ``orthostudio.model.TileRef`` or the local fallback."""

    @property
    def lat(self) -> int: ...

    @property
    def lon(self) -> int: ...


@dataclass(slots=True)
class OverlayStats:
    """Sizes, counts and timings of one build."""

    tile: str
    source: str
    source_size: int
    compressed: bool
    extracted_size: int | None
    output_size: int
    seconds_extract: float
    seconds_cut: float
    seconds_total: float
    cut: dict[str, int] = field(default_factory=dict)
    """What the cut kept and left out (:class:`orthostudio.overlays.dsfcut.OverlayDsf`'s
    statistics): objects, polygons and road chains kept, each with its count left out, the
    terrain patches left out, the pools kept, the overlay's size."""

    def to_dict(self) -> dict[str, object]:
        return {
            "tile": self.tile,
            "source": self.source,
            "source_size": self.source_size,
            "compressed": self.compressed,
            "extracted_size": self.extracted_size,
            "output_size": self.output_size,
            "seconds": {
                "extract": round(self.seconds_extract, 3),
                "cut": round(self.seconds_cut, 3),
                "total": round(self.seconds_total, 3),
            },
            "cut": dict(self.cut),
        }


@dataclass(slots=True)
class OverlayResult:
    """The overlay DSF written and how it was made."""

    path: Path
    stats: OverlayStats


def overlay_dsf_path(out_root: Path, tile: TileLike) -> Path:
    """``<out_root>/yOrthoStudio_Overlays/Earth nav data/+40+000/+43+005.dsf``."""
    return (
        Path(out_root)
        / OVERLAY_PACK
        / "Earth nav data"
        / round_latlon(tile.lat, tile.lon)
        / (short_latlon(tile.lat, tile.lon) + ".dsf")
    )


def build_overlay_detailed(
    global_scenery_dir: Path,
    tile: TileLike,
    exclusions: OverlayExclusions | None = None,
    *,
    out_root: Path,
) -> OverlayResult:
    """Build the overlay DSF of ``tile`` and return its path with the build statistics.

    Errors are ``OsxpError`` (``DSF_OVERLAY_SOURCE_MISSING``, ``DSF_GLOBAL_SCENERY_COPY_FAILED``,
    ``DSF_SOURCE_DECOMPRESS_FAILED``, ``DSF_SOURCE_CORRUPTED``, ``DSF_ACTIVATION_FAILED``).
    """
    exclusions = exclusions if exclusions is not None else OverlayExclusions()
    name = short_latlon(tile.lat, tile.lon)
    src = overlay_source_path(global_scenery_dir, tile.lat, tile.lon)
    final = overlay_dsf_path(out_root, tile)
    t_start = time.perf_counter()
    if not src.is_file():
        raise OsxpError("DSF_OVERLAY_SOURCE_MISSING", context={"tile": name, "path": str(src)})
    with open(src, "rb") as f:
        compressed = f.read(len(SEVENZIP_MAGIC)) == SEVENZIP_MAGIC
    data = read_global_scenery_dsf(src, TileRef(tile.lat, tile.lon))
    t_extract = time.perf_counter() - t_start

    t0 = time.perf_counter()
    try:
        cut = overlay_dsf(data, exclusions)
    except DsfFormatError as exc:
        raise OsxpError(
            "DSF_SOURCE_CORRUPTED",
            context={"tile": name, "path": str(src), "reason": str(exc)},
        ) from exc
    t_cut = time.perf_counter() - t0

    try:
        atomic_write_bytes(final, cut.data)
    except OSError as exc:
        raise _activation_error(name, final, exc) from exc
    written(len(cut.data))
    stats = OverlayStats(
        tile=name,
        source=str(src),
        source_size=src.stat().st_size,
        compressed=compressed,
        extracted_size=len(data) if compressed else None,
        output_size=len(cut.data),
        seconds_extract=t_extract,
        seconds_cut=t_cut,
        seconds_total=time.perf_counter() - t_start,
        cut=cut.stats,
    )
    return OverlayResult(final, stats)


def _activation_error(name: str, final: Path, exc: OSError) -> OsxpError:
    """``DSF_ACTIVATION_FAILED`` for the overlay DSF (same code as the tile DSF)."""
    return OsxpError(
        "DSF_ACTIVATION_FAILED",
        context={"tile": name, "path": str(final), "reason": f"{type(exc).__name__}: {exc}"},
        message=f"Overlay DSF of tile {name} could not be moved into place at {final} ({exc}).",
    )


def build_overlay(
    global_scenery_dir: Path,
    tile: TileLike,
    exclusions: OverlayExclusions | None = None,
    *,
    out_root: Path,
) -> Path:
    """P2 contract entry point: the overlay DSF path
    (``<out_root>/yOrthoStudio_Overlays/Earth nav data/<10x10>/<tile>.dsf``)."""
    return build_overlay_detailed(global_scenery_dir, tile, exclusions, out_root=out_root).path
