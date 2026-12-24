# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Rule ``orthostudio.dem@1``: the tile elevation raster as a keyed ``kind=dir`` artefact.


The rule is a graph root: its real input is external state (the elevation files on disk), so it is
keyed by its params alone. Everything the computation needs beyond those params -- where the
elevation files live, how to reach the network, the negative memo -- comes from a :class:`DemJob`
bound with :func:`dem_job`, the same pattern as the masks and OSM rules.
"""

from __future__ import annotations

import contextlib
import functools
import threading
from collections.abc import Callable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from orthostudio.dem.dem import Dem
from orthostudio.dem.raster import FillNodata
from orthostudio.dem.sources import (
    DownloadFn,
    EnsureOptions,
    NegativeMemo,
    RangesFn,
    default_elevation_dir,
    default_memo_path,
    http_download,
    http_ranges,
    no_download,
)
from orthostudio.dem.xplane import XP12_INPUTS
from orthostudio.errors import OsxpError
from orthostudio.graph import Rule, RuleParams, RunContext, rule
from orthostudio.model import TileRef

__all__ = ["DEM_RULE", "DemJob", "DemParams", "build_dem", "dem_job"]


class DemParams(RuleParams):
    """Exactly what the elevation computation consumes -- nothing else enters the key."""

    tile: str = ""
    """``"+43+005"``; the raster depends on it. ``dem_job`` fills it when left empty."""

    custom_dem: str = ""
    """Ortho4XP's ``custom_dem`` (``O4_Config_Utils.py``): empty, a source name, a file path, or
    ``"base;overlay1;overlay2"``. ``{latlon}`` expands to ``N43E005``. OrthoStudio XP adds the
    source ``"XP12"``, X-Plane 12's own relief, which the pipeline writes here by default (decision
    0007): an empty value keeps Ortho4XP's meaning (``<cell>.tif`` if present, else ``View``)."""

    fill_nodata: bool = True
    """Ortho4XP's boolean: True = nearest neighbour, False = every void to 0 m."""

    own_relief_first: bool = False
    """OrthoStudio XP's: a file of one's own in the folder of Settings is laid even where it is
    coarser than the relief chosen there (idea 9, 2026-10-11); off, the finest wins."""

    dem1_local_fallback: bool = False
    """osxp-only, TODO (blocker B2): reuse a local 3" file when the 1" archive is
    unavailable. Off by default: turning it on changes ``Data<tile>.alt`` and the mesh."""

    own_stamp: str = ""
    """What the overlays of a composite ``custom_dem`` bring to this square, when it has any (the
    pipeline fills it; empty otherwise). A file of one's own is named with what it weighed and
    when it was last written, ``2:N47E011.hgt:25934402:1789841044000000000``, because the path
    alone would not do: replacing a file with a better version of itself leaves the path as it
    was, and the tile would come back from the store unchanged. An overlay that is a source is
    named as it is, ``2:HRDEM``. The leading number is how the overlays are put together
    (``pipeline/build.py`` ``LAID_IN``): they are written into the raster from 0.1.7, and a tile
    built when they were kept beside it is not the tile this rule now writes."""

    @property
    def fill(self) -> FillNodata:
        return "nearest" if self.fill_nodata else "zero"


@dataclass(slots=True)
class DemJob:
    """Where the elevation files live and how (or whether) to download the missing ones."""

    tile: TileRef
    elevation_dir: Path = field(default_factory=default_elevation_dir)
    download: DownloadFn | None = None
    """``None`` means :func:`orthostudio.dem.sources.http_download`; pass :func:`no_download` to
    forbid the network, or a stub in tests."""
    memo_path: Path | None = field(default_factory=default_memo_path)
    memo_ttl_s: float | None = None
    on_event: Callable[[OsxpError], None] | None = None
    cancel: threading.Event | None = None
    ranges: RangesFn | None = None
    """``None`` means :func:`orthostudio.dem.sources.http_ranges`: how ANADEM's zones of 2 GB are
    read a square at a time. Pass :func:`no_ranges` to forbid the network."""
    global_scenery_dir: Path | None = None
    """X-Plane 12 Global Scenery, for ``custom_dem = "XP12"`` when :func:`build_dem` is called
    directly. The rule ignores it and reads only the DSFs of its inputs."""
    ortho4xp_form: bool = True
    """Write Ortho4XP's ``Data<tile>.alt`` beside ``dem.npy``, the same raster, which versions
    before this one read; not in a compacted cache (``Store.compacted``)."""
    lidar_root: Path | None = None
    """Where ``LiDAR`` packs (``redzikowski.com/msfs-map``) live (``dem/redzikowski.py``)."""
    lidar_auto_download: bool = False
    """Allow ``LiDAR`` to download missing packs on demand."""
    lidar_tier: Literal["lo", "hi"] = "lo"
    """Preferred tier (``'lo'`` or ``'hi'``) for ``LiDAR``."""
    lidar_stream_download: Callable[[str, Path], None] | None = None
    """Optional streaming download hook for ``LiDAR`` (injected in tests)."""

    def options(self, *, dem1_local_fallback: bool = False) -> EnsureOptions:
        """The :class:`EnsureOptions` this job implies."""
        return EnsureOptions(
            elevation_dir=self.elevation_dir,
            download=(
                self.download
                if self.download is not None
                else functools.partial(http_download, cancel=self.cancel)
            ),
            ranges=self.ranges if self.ranges is not None else http_ranges,
            memo=NegativeMemo(self.memo_path, ttl_s=self.memo_ttl_s),
            dem1_local_fallback=dem1_local_fallback,
            cancel=self.cancel,
            lidar_root=self.lidar_root,
            lidar_auto_download=self.lidar_auto_download,
            lidar_tier=self.lidar_tier,
            lidar_stream_download=self.lidar_stream_download,
        )


_JOB: ContextVar[DemJob | None] = ContextVar("osxp_dem_job", default=None)


@contextlib.contextmanager
def dem_job(job: DemJob) -> Iterator[DemJob]:
    """Bind ``job`` for the ``orthostudio.dem`` rules run inside the block."""
    token = _JOB.set(job)
    try:
        yield job
    finally:
        _JOB.reset(token)


def _job() -> DemJob:
    job = _JOB.get()
    if job is None:
        raise RuntimeError("rule orthostudio.dem needs a job: use dem_job(DemJob(...))")
    return job


def build_dem(
    params: DemParams, job: DemJob, *, xp12_dsfs: Mapping[tuple[int, int], Path] | None = None
) -> Dem:
    """The pure(ish) function behind the rule: build the raster of one tile.

    Exposed separately so a caller that wants the object rather than the artefact (the CLI,
    a notebook, the airport smoothing of P4) does not have to go through the store.
    ``xp12_dsfs`` (``(lat, lon) -> DSF``) is what the rule passes; without it the X-Plane
    relief is looked up under ``job.global_scenery_dir``.
    """
    tile = TileRef.parse(params.tile) if params.tile else job.tile
    if params.tile and job.tile is not None and tile != job.tile:
        raise ValueError(f"params.tile is {params.tile!r} but the job builds {job.tile.name!r}")
    opts = job.options(dem1_local_fallback=params.dem1_local_fallback)
    if xp12_dsfs is not None:
        opts.xp12_dsfs = dict(xp12_dsfs)
    else:
        opts.global_scenery_dir = job.global_scenery_dir
    try:
        return Dem.build(
            tile,
            opts,
            custom_dem=params.custom_dem,
            fill_nodata=params.fill,
            on_event=job.on_event,
            own_first=params.own_relief_first,
        )
    finally:
        opts.memo.save()


def xp12_dsfs_of(ctx: RunContext, tile: TileRef) -> dict[tuple[int, int], Path]:
    """``(lat, lon) -> DSF`` of the present ``xp12*`` inputs of a run of the rule."""
    out: dict[tuple[int, int], Path] = {}
    for name, (dlat, dlon) in XP12_INPUTS.items():
        inp = ctx.inputs.get(name)
        if inp is not None and inp.present and inp.path is not None:
            cell = tile.neighbour(dlat, dlon)
            out[(cell.lat, cell.lon)] = inp.path
    return out


@rule(
    name="orthostudio.dem",
    version=1,
    params=DemParams,
    inputs=tuple(XP12_INPUTS),
    kind="dir",
    ram_mb=600,
)
def _dem_rule(ctx: RunContext) -> None:
    """Elevation raster of one tile: ``Data<tile>.alt``, ``dem.npy``, ``meta.json``, without the
    ``.alt`` in a compacted cache (``DemJob.ortho4xp_form``).

    The nine ``xp12*`` inputs are the Global Scenery DSFs of the 3x3 block when the relief is
    X-Plane's (``custom_dem = "XP12"``), all absent otherwise: the root of the graph is keyed
    by its params alone for the files under ``Elevation_data/``, by content for X-Plane's.
    """
    params = ctx.params
    assert isinstance(params, DemParams)
    job = _job()
    tile = TileRef.parse(params.tile) if params.tile else job.tile
    dem = build_dem(params, job, xp12_dsfs=xp12_dsfs_of(ctx, tile))
    dem.save(ctx.out, alt=job.ortho4xp_form)


DEM_RULE: Rule = _dem_rule
"""``orthostudio.dem@1``."""


def dem_params(
    tile: TileRef,
    *,
    custom_dem: str = "",
    fill_nodata: bool = True,
    dem1_local_fallback: bool = False,
) -> DemParams:
    """Params for one tile, with the tile name filled in."""
    return DemParams(
        tile=tile.name,
        custom_dem=custom_dem,
        fill_nodata=fill_nodata,
        dem1_local_fallback=dem1_local_fallback,
    )


OFFLINE_DOWNLOAD: DownloadFn = no_download
"""Convenience alias for a job that must not touch the network."""
