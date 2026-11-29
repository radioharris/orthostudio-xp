# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""``osxp build``: the graph of one tile (or a batch) declared on the scheduler and run.

Per tile: the elevation, the vector stage, the mesh and
the masks (``orthostudio.dem``, ``orthostudio.vectors``, ``orthostudio.mesh``,
``orthostudio.masks``), the XP12 rasters, the DSF (``orthostudio.dsf``), the textures
(``build_textures`` of P1), the overlay (``orthostudio.overlays``), the pack and the optional
installation (``orthostudio.pipeline.pack``). Every node is a P0 ``Rule`` whose artefact is keyed on
its consumed parameters and input digests; the scheduler (``orthostudio.sched``) runs what the
store lacks.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import dataclasses
import datetime as dt
import json
import logging
import math
import os
import shutil
import signal
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache, partial
from pathlib import Path
from typing import Any, ClassVar, Literal, cast

import blake3
from pydantic import Field

from orthostudio import __version__
from orthostudio.decals import DECALS, DEFAULT_DECAL
from orthostudio.dem import sources as dem_sources
from orthostudio.dem.raster import read_elevation_from_file, readable_before
from orthostudio.dem.rule import DEM_RULE, DemJob, DemParams, dem_job
from orthostudio.dem.sources import (
    Download,
    cell_file_in_folder,
    default_elevation_dir,
    hem_latlon,
)
from orthostudio.dem.xplane import XP12_INPUTS, XP12_SOURCE, xp12_squares
from orthostudio.dsf import DsfParams, Xp12Rasters, airport_covers, build_dsf
from orthostudio.dsf.xp12 import global_scenery_dsf, rasters_from_dsf, read_global_scenery_dsf
from orthostudio.dsf.zones import lowest_zl
from orthostudio.errors import OsxpError, wrap
from orthostudio.graph import (
    ResolvedInput,
    Rule,
    RuleParams,
    RunContext,
    Store,
    digest_bytes,
    digest_file,
    key_for,
    rule,
)
from orthostudio.home import disk_absent
from orthostudio.imagery.grid import TextureId
from orthostudio.imagery.providers import Provider, load_registry
from orthostudio.install import Library, detect_xplane, global_scenery_dir
from orthostudio.install import packs as install_packs
from orthostudio.machine import (  # noqa: F401
    _windows_memory_mb,
    available_memory_mb,
    children_memory_mb,
    cpu_workers,
    physical_memory_mb,
    pool_size,
    subprocess_slots,
)
from orthostudio.masks.build import MAX_WORKERS as MASKS_MAX_WORKERS
from orthostudio.masks.build import env_workers as masks_env_workers
from orthostudio.masks.rule import MASKS as OSXP_MASKS
from orthostudio.masks.rule import (
    MASKS_BASE_MB,
    MasksJob,
    masks_job,
    masks_worker_mb,
    read_water_tris_artifact,
)
from orthostudio.masks.rule import MasksParams as OsxpMasksParams
from orthostudio.masks.water import NEIGHBOUR_OFFSETS, mask_cell_count
from orthostudio.mesh.build import mesh_file_name, steiner_budget
from orthostudio.mesh.mesh_file import as_written, read_mesh, read_mesh_npz
from orthostudio.mesh.rule import OSXP_MESH, MeshJob, mesh_job
from orthostudio.mesh.rule import MeshParams as OsxpMeshParams
from orthostudio.meter import counting
from orthostudio.model import OVERLAY_PACK, ArtifactRef, TileRef
from orthostudio.overlays import OverlayExclusions, build_overlay_detailed, find_dsftool
from orthostudio.overlays.source import resolve_global_scenery_dir
from orthostudio.pipeline import night as night_rules
from orthostudio.pipeline.filing import (
    OLD_SUFFIX,
    PART_SUFFIX,
    FilingStoppedError,
    pack_bytes,
    park_roads,
    put_back,
    same_disk,
    tile_home,
)
from orthostudio.pipeline.home import (
    default_chunks_root,
    default_store_root,
    default_work_root,
    require_data_root,
)
from orthostudio.pipeline.native import (
    COASTLINE_RULE,
    OSM_RULE,
    OSM_TIMEOUT_S,
    SNAPSHOT_JSON,
    CoastlineParams,
    OsmJob,
    OsmOutcome,
    OsmParams,
    StageChoice,
    artefact_layers,
    current_osm_job,
    osm_job,
    resolve_stages,
    snapshot_label_of,
    unusable_coastline,
)
from orthostudio.pipeline.pack import (
    PARKED_OVERLAY,
    TILE_INSTALL,
    TILE_PACK,
    InstallParams,
    PackEnv,
    PackManifest,
    PackParams,
    _delete_pack_dir,
    _own_overlay,
    _unpark_overlay,
    assemble_pack,
    install_is_intact,
    install_receipt,
    lays_the_same,
    let_go_of_roads,
    links_to,
    overlay_dsf_path,
    pack_dir_name,
    pack_env,
    pack_is_intact,
    write_manifest,
)
from orthostudio.pipeline.textures import (
    ProgressSnapshot,
    TextureOutcome,
    TexturesReport,
    TexturesSpec,
    build_textures,
    resolve_encoder,
    write_report,
)
from orthostudio.pipeline.textures import TextureJob as PipelineTextureJob
from orthostudio.sched import (
    Done,
    Event,
    Failed,
    Node,
    NodeContext,
    NodeKind,
    Progress,
    Scheduler,
    Started,
    run_p0_rule,
    run_p0_rule_apart,
)
from orthostudio.sched.apart import ProcessLink
from orthostudio.sched.costs import cost_name, timed_fraction
from orthostudio.sources.osm import SnapshotStore, layers_for
from orthostudio.textures.ter import GROUND_ROUGHNESS, ROUGHNESS_STEPS, TerKind, TerParams
from orthostudio.tilefiles import OSXP_PARAMETERS, masks_index, tile_cfg_text, tile_defaults
from orthostudio.vectors.roads import ROAD_SQUARES_FROM
from orthostudio.vectors.rule import VECTORS as OSXP_VECTORS
from orthostudio.vectors.rule import VectorsParams as OsxpVectorsParams
from orthostudio.vectors.rule import apart_job, vectors_rule

__all__ = [
    "OVERLAY_SETTINGS",
    "RELIEF_SOURCES",
    "TEXTURES_JSON",
    "TILE_DSF",
    "TILE_OVERLAY",
    "TILE_TEXTURES",
    "XP12_RASTERS",
    "BuildEnv",
    "BuildEvent",
    "BuildReport",
    "BuildSpec",
    "NodeOutcome",
    "OverlayParams",
    "Phase",
    "TileDsfParams",
    "TileNodes",
    "TileOutcome",
    "TileTexturesParams",
    "Xp12RastersParams",
    "build_tile",
    "build_tiles",
    "declare",
    "listed_texture",
    "parse_overlay_setting",
    "photo_zone_shapes",
    "resolve_global_scenery",
    "run_osm_phase",
    "source_ref",
    "texture_jobs_from_json",
    "textures_progress_message",
]

log = logging.getLogger("orthostudio.build")

TEXTURES_JSON = "textures.json"
TEXTURES_FORMAT = "osxp-dsf-textures-1"
MANIFEST_FORMAT = "osxp-textures-1"
PER_TEXTURE_COST = "tile.textures/texture"
"""Cost-model name of the learnt seconds per texture."""
DEFAULT_PER_TEXTURE_S = 0.5
OVERLAY_SETTINGS: tuple[str, ...] = ("ovl_exclude_pol", "ovl_exclude_net", "keep_objects")
"""The overlay settings accepted next to the 44 tile variables (``config`` / ``--set``): the
Ortho4XP *application* variables ``ovl_exclude_pol`` / ``ovl_exclude_net``
(``O4_Config_Utils.py:93-108``) and OrthoStudio XP's ``keep_objects``."""


# -- specification -------------------------------------------------------------------------------


RELIEF_ENV = "OSXP_RELIEF"
RELIEF_SOURCES = ("xplane", "view")
"""Where the native elevation stage takes its relief when ``custom_dem`` is empty (decision
0007): ``xplane`` = X-Plane 12's own (Global Scenery DSFs), ``view`` = the viewfinderpanoramas
cells Ortho4XP used by default."""


def default_relief() -> str:
    """``$OSXP_RELIEF``, else ``xplane``. The test suite sets ``view`` to match its references."""
    return os.environ.get(RELIEF_ENV, "").strip().lower() or "xplane"


def resolve_global_scenery(
    explicit: Path | None = None, *, xplane: Path | None = None
) -> Path | None:
    """The X-Plane 12 Global Scenery directory, or ``None``.

    Order: ``explicit`` (the Global Scenery folder or the X-Plane folder), ``xplane``, then
    ``detect_xplane()``.
    """
    candidates: list[Path] = []
    if explicit is not None:
        candidates.append(Path(explicit).expanduser())
    for xp in (xplane, detect_xplane()):
        if xp is not None:
            candidates.append(global_scenery_dir(Path(xp).expanduser()))
    for c in candidates:
        root = resolve_global_scenery_dir(c)
        if (root / "Earth nav data").is_dir():
            return root
    return None


def today() -> str:
    return dt.date.today().isoformat()


def parse_overlay_setting(name: str, raw: str) -> Any:
    """Type a ``--set`` / cfg value of an overlay setting like an Ortho4XP cfg line (no ``eval``).

    ``ovl_exclude_pol`` / ``ovl_exclude_net`` are Python list literals (``[0, ".for"]``,
    ``[22001]``); ``keep_objects`` is ``True`` / ``False``. Raises ``CFG_VALUE_INVALID``.
    """
    text = raw.strip()
    if name == "keep_objects":
        if text in ("True", "true", "1"):
            return True
        if text in ("False", "false", "0"):
            return False
        value: Any = None
    else:
        try:
            value = ast.literal_eval(text)
        except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
            value = None
    try:
        return _check_overlay_setting(name, value)
    except OsxpError:
        raise OsxpError(
            "CFG_VALUE_INVALID",
            context={
                "name": name,
                "value": raw,
                "type": "bool" if name == "keep_objects" else "list",
                "range": "-",
            },
            message=f"{name}={raw!r} is not a valid overlay setting.",
            remedy="ovl_exclude_pol / ovl_exclude_net take a list such as [0, '.for'] or "
            "[22001]; keep_objects takes True or False.",
        ) from None


def _check_overlay_setting(name: str, value: Any) -> Any:
    """Validate ``value`` through ``OverlayExclusions`` (its validators); returns it."""
    if name not in OVERLAY_SETTINGS:
        raise ValueError(name)
    try:
        checked = OverlayExclusions(**{name: value})
    except ValueError as exc:
        raise OsxpError(
            "CFG_VALUE_INVALID",
            context={"name": name, "value": value, "type": "-", "range": "-"},
            message=f"{name}={value!r}: {exc}",
        ) from None
    return getattr(checked, name)


NO_DECALS = {"use_decal_on_terrain": False, "decal_on_sea": False}
"""What the DSF and the textures are given of the decals: nothing. The pack writes them
(``PackParams.decal``), so that turning them on or off, or choosing another, assembles the pack
alone, as setdecal rewrites a tile already built (2026-09-26). ``False`` is what a tile built
without decals holds in its keys, so it does not move, unless *on the sea too* was ticked with the
decals off, which 0.1.17 let into them: that one, like a tile built with decals, is built again
once (review of 2026-09-26)."""


def _pack_decals(cfg: Mapping[str, Any]) -> tuple[str, bool]:
    """The decal the pack writes and whether on the sea too (``PackParams``); ``("", False)`` off.

    A name X-Plane 12 does not have (``--set decal=...``) is refused before anything is built.
    """
    if not cfg.get("use_decal_on_terrain"):
        return "", False
    decal = str(cfg.get("decal") or DEFAULT_DECAL)
    if decal not in DECALS:
        raise OsxpError(
            "CFG_VALUE_INVALID",
            context={"name": "decal", "value": decal, "type": "-", "range": "-"},
            message=f"decal={decal!r} is not one of the decals X-Plane 12 ships.",
            remedy="Choose one in Settings, For experts, Light and ground.",
        )
    return decal, bool(cfg.get("decal_on_sea"))


def _pack_roughness(cfg: Mapping[str, Any]) -> float:
    """How matte the pack makes the land against a low sun (``PackParams.roughness``), one of
    ``ROUGHNESS_STEPS``; another value (``--set ground_roughness=...``) is refused before anything
    is built, as a decal X-Plane does not have."""
    value = cfg.get("ground_roughness", GROUND_ROUGHNESS)
    try:
        roughness = round(float(value), 1)
    except (TypeError, ValueError):
        roughness = None
    if roughness not in ROUGHNESS_STEPS:
        raise OsxpError(
            "CFG_VALUE_INVALID",
            context={
                "name": "ground_roughness",
                "value": value,
                "type": "float",
                "range": "0.5-1.0",
            },
            message=f"ground_roughness={value!r} is not one of 0.5, 0.6 ... 1.0.",
            remedy="Choose one in Settings, For experts, Light and ground.",
        )
    return roughness


MEMORY_SHARES: dict[str, float] = {"high": 0.8, "medium": 0.7, "low": 0.6}
"""The share of the computer's memory the steps of a batch may reserve together, by the setting
``expert.build_memory`` ("Memory for building"): the rest is left for X-Plane opened during the
batch, the system and the other apps. 0.6 for every computer up to 1.2.1."""


@dataclass(slots=True)
class BuildSpec:
    """One tile to build. Paths are resolved by :class:`BuildEnv`."""

    tile: TileRef
    provider: str
    zl: int
    out_dir: Path
    global_scenery_dir: Path | None = None
    config: dict[str, Any] = field(default_factory=dict)
    """Overrides of the 44 tile variables of Ortho4XP (typed, ``tilefiles.TILE_PARAMETERS``)
    and of the overlay settings (``OVERLAY_SETTINGS``)."""
    ovl_exclude_pol: list[str | int] | None = None
    """Ortho4XP ``ovl_exclude_pol``; ``None`` = ``config``, else the OrthoStudio XP default
    (beaches by name)."""
    ovl_exclude_net: list[str | int] | None = None
    """Ortho4XP ``ovl_exclude_net`` (road types, ``22001`` = power lines); same resolution."""
    keep_objects: bool | None = None
    """Keep ``OBJECT`` lines in the overlay (OrthoStudio XP default True;
    Ortho4XP dropped them: ``False`` gives its exact output on sources with objects)."""
    dem: str = "vectors"
    """``vectors`` = the ``Data<tile>.alt`` of the vector stage (smoothed over the airports);
    ``native`` = the raw raster of the ``orthostudio.dem@1`` node."""
    osm_fetch: bool = True
    """Download the OSM layers the tile does not have yet."""
    osm_refresh: str = ""
    """Free label entering the OSM key: change it to ask for fresh OSM data."""
    patches_dir: Path | None = None
    """Folder of hand-made mesh patches: ``<patches_dir>/<tile>`` with its ``*.patch.osm``
    files, or the tree Ortho4XP uses, ``<patches_dir>/[Patches/]<10° cell>/<tile>``
    (:func:`patches_folder`; a user of the X-Plane.Org page publishes such patches and asked,
    2026-09-17). ``None``, or a tile without its own directory, builds without any."""
    relief: str = field(default_factory=default_relief)
    """``xplane`` / ``view`` (:data:`RELIEF_SOURCES`): the relief of the elevation stage when
    ``custom_dem`` is empty."""
    install: bool = False
    custom_scenery: Path | None = None
    overlay: bool = True
    xp12_rasters: bool = True
    creation_agent: str = "osxp"
    store_root: Path = field(default_factory=default_store_root)
    chunks_root: Path = field(default_factory=default_chunks_root)
    workdir: Path | None = None
    """Logs (default ``<OSXP_HOME>/work``)."""
    workers: int | None = None
    encoder: str = "auto"
    link: bool = True
    dsftool: Path | None = None
    library_path: Path | None = None
    registry_path: Path | None = None
    max_in_flight: int | None = None
    hedge_after_s: float = 1.0
    build_memory: str = "medium"
    """``expert.build_memory``, a key of :data:`MEMORY_SHARES`: how much of the computer's memory
    the batch may take."""

    @property
    def level(self) -> str:
        """``BI14``: the imagery level used in node ids."""
        return f"{self.provider}{self.zl}"

    def tile_config(self) -> dict[str, Any]:
        """The 44 tile variables (Ortho4XP defaults, provider and zl, then ``config``), plus the
        overlay settings given by ``config`` or the spec fields."""
        values = tile_defaults()
        values["default_website"] = self.provider
        values["default_zl"] = int(self.zl)
        for name, value in self.config.items():
            if name in OVERLAY_SETTINGS:
                values[name] = _check_overlay_setting(name, value)
                continue
            if name in OSXP_PARAMETERS:
                # OrthoStudio XP's own settings (the decals on the sea, the photo's colours):
                # read like a tile variable, absent from Ortho4XP's 44 and from tile_settings.cfg
                values[name] = value
                continue
            if name not in values:
                raise OsxpError(
                    "CFG_VALUE_INVALID",
                    context={"name": name, "value": value, "type": "-", "range": "-"},
                    message=f"{name!r} is not an Ortho4XP tile parameter.",
                    remedy="Use one of Ortho4XP's tile parameters "
                    f"(overlay settings: {', '.join(OVERLAY_SETTINGS)}; OrthoStudio XP's own: "
                    f"{', '.join(OSXP_PARAMETERS)}).",
                )
            values[name] = value
        for name in OVERLAY_SETTINGS:
            explicit = getattr(self, name)
            if explicit is not None:
                values[name] = _check_overlay_setting(name, explicit)
        # The coast fades on the masks' grid, and a texture coarser than it gets no mask: its
        # water showed X-Plane's own up to a sharp shore (a user built at ZL15 with the masks at
        # 16, 2026-11-02). A tile's masks are never finer than its coarsest texture.
        values["mask_zl"] = min(
            int(values["mask_zl"]),
            lowest_zl(
                self.tile, values["zone_list"], int(values["default_zl"]), int(values["mesh_zl"])
            ),
        )
        return values


# -- environment -----------------------------------------------------------------------------

_BATCH_FIELDS = (
    "store_root",
    "chunks_root",
    "workdir",
    "global_scenery_dir",
    "dsftool",
    "workers",
    "library_path",
    "registry_path",
    "max_in_flight",
    "hedge_after_s",
    "build_memory",
)
"""Spec fields resolved once per batch: they must agree across the specs (else ValueError)."""


def _prepared_chain(spec: BuildSpec, workdir: Path) -> Any:
    """The prepared sources of a batch, or ``None`` when the settings name none.

    Read from the first spec's settings, which the batch shares: where a tile's map data may come
    from is not a per-tile choice.
    """
    from orthostudio.sources.chain import Chain, settings_trouble, sources_from_settings

    config = spec.tile_config()
    try:
        for trouble in settings_trouble(config):
            # a folder that is not there, an address without a key: the setting then does
            # nothing, and looked exactly like a tile outside the library (review M4)
            log.warning("%s: %s %s", trouble.code, trouble.message, trouble.remedy)
        sources = sources_from_settings(config, cache_dir=workdir / "prepared")
    except Exception:  # a setting nobody can read is not a reason to fail a build
        log.warning("prepared sources could not be read from the settings; Overpass alone")
        return None
    return Chain(sources, unusable=unusable_coastline) if sources else None


@dataclass(slots=True)
class BuildEnv:
    """Resolved locations and lazily created tools shared by the nodes of a batch."""

    store: Store
    store_root: Path
    chunks_root: Path
    workdir: Path
    global_scenery: Path | None
    dsftool: Path | None
    registry: dict[str, Provider]
    workers: int
    library_path: Path | None
    max_in_flight: int | None = None
    hedge_after_s: float = 1.0
    memory_share: float = MEMORY_SHARES["medium"]
    """The batch's share of the computer's memory (:data:`MEMORY_SHARES`)."""
    prepared: Any = None
    """The prepared sources of this batch (``sources.chain.Chain``), asked before Overpass."""
    own_store: bool = False
    """Whether :meth:`create` opened ``store``, which :meth:`close` then closes."""

    @classmethod
    def create(cls, specs: Sequence[BuildSpec], *, store: Store | None = None) -> BuildEnv:
        if not specs:
            raise ValueError("no tile to build")
        first = specs[0]
        for s in specs[1:]:
            for name in _BATCH_FIELDS:
                if getattr(s, name) != getattr(first, name):
                    raise ValueError(
                        f"all tiles of a batch must share {name} "
                        f"({getattr(first, name)!r} != {getattr(s, name)!r} for {s.tile.name})"
                    )
        global_scenery = first.global_scenery_dir
        if global_scenery is None:
            global_scenery = resolve_global_scenery()
        elif not (resolve_global_scenery_dir(global_scenery) / "Earth nav data").is_dir():
            raise OsxpError("XP_GLOBAL_SCENERY_NOT_FOUND", context={"path": str(global_scenery)})
        else:
            global_scenery = resolve_global_scenery_dir(global_scenery)
        dsftool = first.dsftool or find_dsftool()
        if first.workdir is not None:
            workdir = Path(first.workdir)
        else:  # never on the computer's own disk while the data folder's disk is unplugged
            require_data_root()
            workdir = default_work_root()
        workdir.mkdir(parents=True, exist_ok=True)
        return cls(
            store=store if store is not None else Store(first.store_root),
            store_root=Path(first.store_root),
            chunks_root=Path(first.chunks_root),
            workdir=workdir,
            global_scenery=global_scenery,
            dsftool=dsftool,
            registry=load_registry(first.registry_path),
            workers=pool_size(first.workers) if first.workers is not None else cpu_workers(),
            library_path=first.library_path,
            max_in_flight=first.max_in_flight,
            hedge_after_s=first.hedge_after_s,
            memory_share=MEMORY_SHARES[first.build_memory],
            prepared=_prepared_chain(first, workdir),
            own_store=store is None,
        )

    def close(self) -> None:
        """Let go of the store's index when this environment opened it. Left open after each
        build and each plan, it was only closed when Python collected the environment: the disk of
        a data folder left for another could not be ejected while the app ran (2026-10-06)."""
        if self.own_store:
            self.store.close()

    @property
    def logs(self) -> Path:
        return self.workdir / "logs"

    def provider(self, code: str) -> Provider:
        try:
            return self.registry[code]
        except KeyError:
            known = ", ".join(sorted(self.registry))
            raise OsxpError(
                "CFG_PROVIDER_UNKNOWN",
                context={"provider": code, "known": known},
                message=f"Provider {code!r} is not in the registry ({known}).",
            ) from None


@dataclass(frozen=True, slots=True)
class _Active:
    env: BuildEnv
    ctx: NodeContext


_ACTIVE: ContextVar[_Active | None] = ContextVar("osxp_build_active", default=None)


@contextlib.contextmanager
def _active_env(env: BuildEnv, ctx: NodeContext) -> Iterator[_Active]:
    act = _Active(env, ctx)
    token = _ACTIVE.set(act)
    try:
        yield act
    finally:
        _ACTIVE.reset(token)


def _active() -> _Active:
    act = _ACTIVE.get()
    if act is None:
        raise RuntimeError("this rule runs under orthostudio.pipeline.build only")
    return act


# -- sources -------------------------------------------------------------------------------------


def patches_folder(patches_dir: Path | None, tile: TileRef) -> Path | None:
    """The tile's own directory inside a folder of patches, whichever layout it has.

    Ortho4XP keeps its patches under ``Patches/<10° cell>/<tile>``
    (``O4_File_Names.long_latlon``), and a pack published for it keeps that tree: the patch of
    SBCF a user sent is ``Ortho4XP/Patches/-20-050/-20-044/SBCF.patch.osm`` (2026-09-17). A
    folder made by hand is usually just ``<tile>``. Both are read, and so is a folder holding
    the ``Patches`` directory itself, which is what an unzipped pack gives, and the tile's own
    directory chosen as the folder: the one where the ``.patch.osm`` is seen, which
    ``how-it-works.md`` said would do and which found nothing (2026-09-22).
    """
    if patches_dir is None:
        return None
    root = Path(patches_dir).expanduser()
    candidates = [
        folder
        for base in (root, root / "Patches")
        for folder in (base / tile.name, base / tile.folder / tile.name)
    ]
    if root.name == tile.name:
        candidates.append(root)
    found = [f for f in candidates if f.is_dir() and not _is_cell_folder(f)]
    # a directory that holds something wins over an empty one left beside it
    with_files = [
        f for f in found if any(f.glob("*.patch.osm")) or any(p.is_dir() for p in f.iterdir())
    ]
    return (with_files or found)[0] if found else None


def _tile_named(name: str) -> TileRef | None:
    """The tile a directory is named after (``+46+006``), or ``None``."""
    try:
        ref = TileRef.parse(name)
    except ValueError:
        return None
    return ref if -90 <= ref.lat < 90 and -180 <= ref.lon < 180 else None


def _subdirs(folder: Path) -> list[Path]:
    try:
        return sorted(p for p in folder.iterdir() if p.is_dir())
    except OSError:
        return []


def _is_cell_folder(folder: Path) -> bool:
    """Whether ``folder`` is a 10° cell of an Ortho4XP tree rather than a tile's own folder.

    The tile at a cell's corner has the cell's name: ``-20-050`` is a tile, and the cell holding
    SBCF's ``-20-044``. Taken for the tile's folder, the cell gave the corner tile the patches of
    every tile in it. A cell holds tiles of its own, and no patch.
    """
    if any(folder.glob("*.patch.osm")):
        return False
    return any(
        (ref := _tile_named(d.name)) is not None and ref.folder == folder.name
        for d in _subdirs(folder)
    )


def patch_files(patches_dir: Path | None, tile: TileRef) -> list[Path]:
    """Every file of the tile's patch folder that a build reads, in a settled order.

    The ``*.patch.osm`` files first, then the OBJ8 objects of the directories beside them
    (``vectors/patches.py`` reads both). Empty when the tile has no folder, or an empty one.

    Sorted on the name, not on the ``Path``: ``PurePath`` compares without regard to case on
    Windows, so the same folder gave one order there and another on macOS, and with it a
    different key for the same patches (the Windows CI, 2026-09-20).
    """
    folder = patches_folder(patches_dir, tile)
    if folder is None:
        return []

    def in_order(paths: Iterable[Path]) -> list[Path]:
        return sorted(paths, key=lambda p: p.relative_to(folder).as_posix())

    files = in_order(p for p in folder.glob("*.patch.osm") if p.is_file())
    objects = in_order(
        p for d in folder.iterdir() if d.is_dir() for p in d.rglob("*") if p.is_file()
    )
    return files + objects


def patch_names(patches_dir: Path | None, tile: TileRef) -> list[str]:
    """What :func:`patch_files` found, named the way the user named them.

    For the report: a build that read a hand-made patch said so nowhere, so nobody could tell a
    tile built with its patches from one built without (a user, 2026-09-20).
    """
    folder = patches_folder(patches_dir, tile)
    if folder is None:
        return []
    return [str(p.relative_to(folder)) for p in patch_files(patches_dir, tile)]


def patched_tiles(patches_dir: Path | None) -> dict[str, list[str]]:
    """Every tile the folder of patches has something for, with what a build of it reads
    (:func:`patch_names`), tile by tile from south-west to north-east.

    For the page to name them before anything is built: a user saw "Patches: none" in a report
    and took it that his patch had not been found, when it was for another square (2026-09-21).
    The same layouts as :func:`patches_folder`: ``<tile>``, ``<10° cell>/<tile>``, each also
    under ``Patches``, and the tile's own directory.
    """
    if patches_dir is None:
        return {}
    root = Path(patches_dir).expanduser()
    seen: set[TileRef] = set()
    if (own := _tile_named(root.name)) is not None:  # :func:`patch_names` tells it from a cell
        seen.add(own)
    for base in (root, root / "Patches"):
        for child in _subdirs(base):
            ref = _tile_named(child.name)
            if ref is None:
                continue
            seen.add(ref)
            if ref.folder == child.name:  # perhaps a 10° cell: the tiles in it
                seen.update(
                    inner
                    for d in _subdirs(child)
                    if (inner := _tile_named(d.name)) is not None and inner.folder == child.name
                )
    found: dict[str, list[str]] = {}
    for ref in sorted(seen):
        names = patch_names(root, ref)
        if names:
            found[ref.name] = names
    return found


def patches_ref(patches_dir: Path | None, tile: TileRef) -> ArtifactRef | None:
    """The tile's patch folder as a graph input, keyed by what the files hold.

    The digest covers every file :func:`patch_files` lists, name and content, so that editing a
    patch builds the tile again and removing it comes back to the tile without patches.
    """
    folder = patches_folder(patches_dir, tile)
    files = patch_files(patches_dir, tile)
    if folder is None or not files:
        return None
    listing = "\n".join(f"{p.relative_to(folder)} {digest_file(p)}" for p in files)
    digest = digest_bytes(listing.encode("utf-8"))
    return ArtifactRef(
        digest, digest, folder, "patches", "dir", sum(p.stat().st_size for p in files)
    )


def source_ref(path: Path, *, label: str = "source", store: Store | None = None) -> ArtifactRef:
    """An external file as a graph input: key and digest are both its content digest, which
    ``store`` keeps while the file stays the same (``Store.file_digest``) when it is given.

    The store never holds that key, so the edge is recorded as a *source* (P0 ``Source``).
    """
    p = Path(path)
    digest = store.file_digest(p) if store is not None else digest_file(p)
    return ArtifactRef(digest, digest, p, label, "file", p.stat().st_size)


# -- params ------------------------------------------------------------------------------------


class Xp12RastersParams(RuleParams):
    tile: str


class TileDsfParams(DsfParams):
    """``DsfParams`` plus the tile and the ``sim/creation_agent`` property."""

    tile: str
    creation_agent: str = "osxp"


class TileTexturesParams(RuleParams):
    """What the textures artefact depends on beyond the DSF and masks digests."""

    tile: str
    encoder: str
    encoder_version: str
    mip_mode: str = "gamma22"
    refine_passes: int = 0
    sea_texture_blur: float = 0.0
    clean_halo: bool = False
    parent_levels: int = 5
    photo_brightness: float = 0.0
    photo_contrast: float = 0.0
    photo_saturation: float = 0.0
    photo_zones: list[Any] = Field(default_factory=list)
    """``[[ring, brightness, contrast, saturation], ...]`` of the zones that name their own
    colours (``zones.photo_zone_entries``): a texture whose centre falls in one takes them
    instead of the tile's (a user asked for colours per zone, 2026-09-18)."""
    mask_zl: int = 14
    water_tech: str = "XP11 + bathy"
    imprint_masks_to_dds: bool = True
    use_decal_on_terrain: bool = False
    decal_on_sea: bool = False
    terrain_casts_shadows: bool = True
    use_test_texture: bool = False

    PHOTO_ZONES_RULE: ClassVar[int] = 2
    """Which way the zone colours are applied. 1 coloured the whole texture file whose centre
    fell in a zone; 2 colours the shape that was drawn, replaces the tile's colours rather than
    adding to them, and lets the first zone of the list win where two overlap (2026-09-23).

    It rides in the key so that a tile already built with zones is built again with the colours
    it should have had: without it the step is a hit and the fix reaches nobody (found in review,
    2026-09-23). A tile with no zone of its own keeps the key it has and is not rebuilt."""

    def canonical(self) -> dict[str, Any]:
        doc = super().canonical()
        if not self.photo_zones:
            doc.pop("photo_zones", None)  # no zone of its own: the key of every tile built before
        else:
            doc["photo_zones_rule"] = self.PHOTO_ZONES_RULE
        return doc

    def ter_params(self) -> TerParams:
        return TerParams(
            water_tech=cast(Any, self.water_tech),
            imprint_masks_to_dds=self.imprint_masks_to_dds,
            mask_zl=self.mask_zl,
            use_decal_on_terrain=self.use_decal_on_terrain,
            decal_on_sea=self.decal_on_sea,
            terrain_casts_shadows=self.terrain_casts_shadows,
            use_test_texture=self.use_test_texture,
        )


class OverlayParams(OverlayExclusions):
    tile: str


# -- rules ------------------------------------------------------------------------------------


def _xp12_rasters(ctx: RunContext) -> None:
    """DEMN and clamped DEMS payloads of the Global Scenery DSF."""
    params = ctx.params
    assert isinstance(params, Xp12RastersParams)
    tile = TileRef.parse(params.tile)
    data = read_global_scenery_dsf(ctx.input_path("source"), tile)
    rasters = rasters_from_dsf(data, tile=tile)
    (ctx.out / "demn.bin").write_bytes(rasters.demn)
    (ctx.out / "dems.bin").write_bytes(rasters.dems)


def _read_rasters(path: Path) -> Xp12Rasters:
    return Xp12Rasters((path / "demn.bin").read_bytes(), (path / "dems.bin").read_bytes())


def _distance_lookup(masks_dir: Path) -> Callable[[int, int], Path | None] | None:
    """``(m_til_x, m_til_y) -> <y>_<x>_dist.png`` from the masks artefact, or ``None``."""
    index = masks_dir / "index.json"
    entries: dict[tuple[int, int], Path] = {}
    if index.is_file():
        with contextlib.suppress(ValueError, KeyError, TypeError):
            doc = json.loads(index.read_text(encoding="utf-8"))
            for m in doc.get("masks", []):
                if m.get("dist"):
                    entries[(int(m["til_x"]), int(m["til_y"]))] = masks_dir / str(m["dist"])
    if not entries:
        for p in masks_dir.glob("*_dist.png"):
            y, x, _ = p.name.split("_", 2)
            entries[(int(x), int(y))] = p
    if not entries:
        return None

    def lookup(m_til_x: int, m_til_y: int) -> Path | None:
        return entries.get((m_til_x, m_til_y))

    return lookup


def texture_jobs_to_json(jobs: Sequence[Any]) -> dict[str, Any]:
    """``textures.json`` of the DSF artefact from ``build_dsf``'s ``TextureJob`` list."""
    return {
        "format": TEXTURES_FORMAT,
        "textures": [
            {
                "til_x": j.texture.til_x,
                "til_y": j.texture.til_y,
                "zl": j.texture.zl,
                "provider": j.texture.provider,
                "kinds": sorted(k.value for k in j.kinds),
            }
            for j in jobs
        ],
    }


def texture_jobs_from_json(path: Path) -> list[PipelineTextureJob]:
    """The ``TextureJob`` list (pipeline flavour) of a DSF artefact's ``textures.json``."""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if doc.get("format") != TEXTURES_FORMAT:
        raise ValueError(f"{path}: not an {TEXTURES_FORMAT} document")
    return [
        PipelineTextureJob(
            TextureId(int(t["til_x"]), int(t["til_y"]), int(t["zl"]), str(t["provider"])),
            tuple(TerKind(k) for k in t["kinds"]),
        )
        for t in doc["textures"]
    ]


def _tile_dsf(ctx: RunContext) -> None:
    """The DSF of the tile (``build_dsf``), its ``.ter`` texts and the texture list.

    Pure function of params and inputs: runs in a worker process.
    """
    params = ctx.params
    assert isinstance(params, TileDsfParams)
    tile = TileRef.parse(params.tile)
    mesh_dir = ctx.input_path("mesh")
    mesh_text = mesh_dir / mesh_file_name(tile)
    npz = mesh_dir / "mesh.npz"
    # The mesh as Ortho4XP's step 3 reads it, from its text: `orthostudio.mesh` publishes an npz
    # carrying the *full precision* doubles of Triangle4XP, which the text truncates to 15
    # decimals of z/100000. That 5e-11 m is enough to move elevations across a u16 rounding
    # boundary: the DSF of +43+005 built from the npz as it is had the same size but differed
    # from Ortho4XP's on 23 bytes spread over several pools (the first is GEOD/POOL[5]). A
    # compacted cache keeps no text (the same mesh twice, 272 GB of a user's cache, 2026-10-23):
    # the npz is read as the text would have given it, bit for bit (`as_written`).
    mesh = read_mesh(mesh_text) if mesh_text.is_file() else as_written(read_mesh_npz(npz))
    masks_input = ctx.inputs["masks"]
    lookup = None
    distance = None
    if masks_input.path is not None:
        index = masks_index(masks_input.path, params.mask_zl)
        lookup = index if len(index) else None
        distance = _distance_lookup(masks_input.path)
    rasters_input = ctx.inputs["rasters"]
    rasters = _read_rasters(rasters_input.path) if rasters_input.path is not None else None
    airports: list[Any] = []
    cover = params.cover_airports_with_highres
    if cover == "Existing":
        raise OsxpError(
            "CFG_VALUE_INVALID",
            context={
                "name": "cover_airports_with_highres",
                "value": cover,
                "type": "str",
                "range": "False, True, ICAO",
            },
            message="cover_airports_with_highres=Existing is not supported by osxp build yet.",
            remedy="Use True or ICAO.",
        )
    vectors_input = ctx.inputs["vectors"]
    if cover in ("True", "ICAO") and vectors_input.path is not None:
        airports = airport_covers(vectors_input.path)
    out = build_dsf(
        tile,
        mesh,
        lookup,
        params,
        rasters,
        creation_agent=params.creation_agent,
        distance_masks=distance,
        airports=airports,
    )
    (ctx.out / f"{tile.name}.dsf").write_bytes(out.data)
    terrain = ctx.out / "terrain"
    terrain.mkdir()
    for name, text in out.ter_files.items():
        (terrain / name).write_text(text, encoding="ascii", newline="\n")
    (ctx.out / TEXTURES_JSON).write_text(
        json.dumps(texture_jobs_to_json(out.textures), indent=1) + "\n", encoding="utf-8"
    )
    stats = {
        k: v for k, v in out.stats.items() if not k.endswith("_s")
    }  # counts only: timings would defeat early cutoff
    stats["textures"] = len(out.textures)
    stats["terrains"] = len(out.terrains)
    (ctx.out / "stats.json").write_text(
        json.dumps(stats, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8"
    )


TEXTURES_RATE_WINDOW_S = 4.0
"""Seconds of progress reports the download rate in MB/s is measured over."""


def _missing_textures_remedy(codes: Sequence[str], logs: object) -> str:
    """What to do about textures that were not built, which depends on why.

    It said "run osxp build again" whatever had happened, so a user whose disk was full looped,
    downloading hundreds of megabytes each time (found in review, 2026-09-23).
    """
    if "SYS_DISK_FULL" in codes:
        return (
            "Free some space, or choose a working folder on another disk in Settings, then "
            f"build again: nothing already downloaded is lost. Details: {logs}."
        )
    if "SYS_WRITE_FAILED" in codes:
        return (
            "Check that the working folder can be written to, then build again: nothing already "
            f"downloaded is lost. Details: {logs}."
        )
    return (
        "Run osxp build again: only the missing tiles are downloaded and only the missing "
        f"textures encoded. Details: {logs}."
    )


def textures_progress_message(
    level: str, s: ProgressSnapshot, mb_per_s: float | None = None
) -> str:
    """The line the textures node reports: counts, rate, and the second pass in plain words.

    The page shows engine messages as they are, and the second pass pauses between its tries:
    say so ("asking again for 3 image piece(s), try 2 of 3, in 8 s"), or the step looks stuck.
    ``mb_per_s``, when known and above zero, is written as ", 21.6 MB/s" inside the brackets:
    the Works page reads it there to show the download rate of the Imagery step.

    With nothing to fetch -- a tile built again with other colours, whose image pieces are all in
    the cache -- the line says so instead of counting: "tiles 0/0 (0 req/s)" read like a download
    to a user who asked why building again downloaded the tile (2026-09-18).
    """
    rate = f"{s.req_per_s:.0f} req/s"
    if mb_per_s is not None and mb_per_s > 0:
        rate += f", {mb_per_s:.1f} MB/s"
    if s.tiles_total:
        message = (
            f"{level}: tiles {s.tiles_done}/{s.tiles_total}, textures "
            f"{s.built + s.hits}/{s.textures_total} ({rate})"
        )
    else:
        message = (
            f"{level}: textures {s.built + s.hits}/{s.textures_total}, "
            "nothing to download (the image pieces are in the cache)"
        )
    if s.pushed_back:
        # A source asking us to slow down looks exactly like a build that has stopped, for hours,
        # and the page said nothing of it. Said from ``throttled`` it was a lie: that flag is
        # mostly our own window being lowered, which a healthy download does constantly, so it
        # appeared beside 1 269 requests a second (a user's own screen, 2026-09-24). ``pushed_back``
        # is a server answering 429 and us waiting out the delay it asked for.
        message += ", the source is asking us to slow down"
    if s.second_pass_chunks and not s.second_pass_round:
        message += f", {s.second_pass_chunks} image piece(s) to ask for again"
    elif s.second_pass_chunks:
        wait = f", in {s.second_pass_wait_s:.0f} s" if s.second_pass_wait_s > 0 else ""
        message += (
            f", asking again for {s.second_pass_chunks} image piece(s), try "
            f"{s.second_pass_round} of {s.second_pass_rounds}{wait}"
        )
    return message


TEXTURE_PX = 4096
"""Side of a texture in pixels: the ring of a zone is given to the rule in these."""


def photo_zone_shapes(
    photo_zones: Sequence[Any], texture: TextureId
) -> tuple[tuple[tuple[float, ...], float, float, float], ...]:
    """The zones that reach into ``texture``, their rings in that texture's own pixels.

    ``photo_zones`` is what ``zones.photo_zone_entries`` produced (``[[lat0, lon0, ...],
    brightness, contrast, saturation]``). The colours are applied to the pixels inside the ring
    (``textures/colour.py``), so a zone of any size does what it looks like it does: colouring
    whole texture files by the zone at their centre left a zone smaller than a texture (6.4 km at
    ZL16) with no effect at all, and no word about it (a user, 2026-09-23).
    """
    if not photo_zones:
        return ()
    from orthostudio.imagery.grid import TEXTURE_TILES, wgs84_to_tile

    out: list[tuple[tuple[float, ...], float, float, float]] = []
    scale = TEXTURE_PX / TEXTURE_TILES
    for entry in photo_zones:
        ring, brightness, contrast, saturation = entry
        points: list[float] = []
        for i in range(0, len(ring) - 1, 2):
            lat, lon = float(ring[i]), float(ring[i + 1])
            x, y = wgs84_to_tile(lat, lon, texture.zl)
            points.extend(((x - texture.til_x) * scale, (y - texture.til_y) * scale))
        if len(points) < 6:
            continue
        # the ring's box against the texture's, not its corners against it: a texture in the
        # middle of a large zone has no corner of the ring anywhere near it, and asking whether
        # one is there gave a zone bigger than a texture its four corners coloured and nothing
        # else -- a checkerboard inside what the user drew as one area (2026-09-23)
        px, py = points[0::2], points[1::2]
        reaches = (
            min(px) <= TEXTURE_PX + scale
            and max(px) >= -scale
            and min(py) <= TEXTURE_PX + scale
            and max(py) >= -scale
        )
        if reaches:
            out.append((tuple(points), float(brightness), float(contrast), float(saturation)))
    # in the order they are applied, which is the page's reversed: it paints the last first so
    # that the first ends on top (decision M4), and applying them in document
    # order made the last one win instead
    return tuple(reversed(out))


def listed_texture(o: TextureOutcome) -> dict[str, Any]:
    """One image as the textures folder's ``manifest.json`` lists it: what the folder holds, not
    how the image came, prepared here or taken from the store as it was (a ``hit``), both
    ``built``. The list said which, and the same folder made again after Free space deleted it
    (the images of a tile on another disk) differed from the first by that alone: the pack took
    the tile for another build, and copied it all to its disk again, or was refused while X-Plane
    ran (a review, 2026-10-23)."""
    return {
        "name": o.name,
        "kinds": list(o.kinds),
        "status": "built" if o.status == "hit" else o.status,
        "fmt": o.fmt,
        "key": o.key,
        "digest": o.digest,
    }


def _tile_textures(ctx: RunContext) -> None:
    """Every texture the DSF references: ``build_textures`` (P1) per (provider, zl) group."""
    act = _active()
    env, node = act.env, act.ctx
    params = ctx.params
    assert isinstance(params, TileTexturesParams)
    tile = TileRef.parse(params.tile)
    jobs = texture_jobs_from_json(ctx.input_path("dsf") / TEXTURES_JSON)
    masks_input = ctx.inputs["masks"]
    lookup: Any = None
    if masks_input.path is not None:
        index = masks_index(masks_input.path, params.mask_zl)
        lookup = index if len(index) else None
    (ctx.out / "textures").mkdir(exist_ok=True)
    (ctx.out / "terrain").mkdir(exist_ok=True)
    shapes_by_texture = {
        job.texture: shapes
        for job in jobs
        if (shapes := photo_zone_shapes(params.photo_zones, job.texture))
    }
    groups: dict[tuple[str, int], list[PipelineTextureJob]] = {}
    for job in jobs:
        groups.setdefault((job.texture.provider, job.texture.zl), []).append(job)
    total = len(jobs)
    done_before = 0
    outcomes: list[dict[str, Any]] = []
    cancel = node.cancel_event
    stop = cancel if isinstance(cancel, threading.Event) else threading.Event()
    for (code, zl), group in sorted(groups.items()):
        provider = env.provider(code)
        n = len(group)
        base = done_before

        samples: deque[tuple[float, int]] = deque()

        def relay(
            s: ProgressSnapshot,
            n: int = n,
            base: int = base,
            level: str = f"{code}{zl}",
            samples: deque[tuple[float, int]] = samples,
        ) -> None:
            tiles = s.tiles_done / s.tiles_total if s.tiles_total else 1.0
            done_tex = s.built + s.hits + s.failed + s.incomplete
            tex = done_tex / s.textures_total if s.textures_total else 1.0
            fraction = (base + (0.5 * tiles + 0.5 * tex) * n) / max(1, total)
            # MB/s over the last few seconds of reports: s.bytes only grows within a run.
            now = time.perf_counter()
            samples.append((now, s.bytes))
            while len(samples) > 2 and now - samples[0][0] > TEXTURES_RATE_WINDOW_S:
                samples.popleft()
            since, bytes_then = samples[0]
            mb_per_s = (s.bytes - bytes_then) / (now - since) / 1e6 if now - since >= 1.0 else None
            node.progress(fraction, textures_progress_message(level, s, mb_per_s))

        spec = TexturesSpec(
            lat=tile.lat,
            lon=tile.lon,
            provider=provider,
            zl=zl,
            jobs=group,
            out_dir=ctx.out,
            chunks_root=env.chunks_root,
            store_root=env.store_root,
            mask_lookup=lookup,
            mask_zl=params.mask_zl,
            ter_params=params.ter_params(),
            sea_texture_blur=params.sea_texture_blur,
            clean_halo=params.clean_halo,
            photo_brightness=params.photo_brightness,
            photo_contrast=params.photo_contrast,
            photo_saturation=params.photo_saturation,
            photo_shapes_by_texture=shapes_by_texture,
            workers=env.workers,
            encoder=params.encoder,
            mip_mode=params.mip_mode,
            refine_passes=params.refine_passes,
            max_in_flight=env.max_in_flight,
            hedge_after_s=env.hedge_after_s,
            parent_levels=params.parent_levels,
            link=True,
            idle=node.set_idle,
            progress=relay,
            quiet=True,
            cancel=stop,
            fsync=env.store.fsync,
            wrote=node.wrote,
        )
        report: TexturesReport = build_textures(spec)
        # what this group really received and prepared, for Works' report: the pieces the cache
        # kept are counted as written (spec.wrote), the images the workers committed here
        node.fetched(int(report.network.get("bytes", 0) or 0))
        for o in report.outcomes:
            info = env.store.info(o.key) if o.status == "built" and o.key else None
            if info is not None:
                node.wrote(info.size)
        env.logs.mkdir(parents=True, exist_ok=True)
        write_report(report, env.logs / f"textures-{tile.name}-{code}{zl}-{ctx.key[:12]}.json")
        if report.cancelled:
            raise OsxpError("SYS_CANCELLED", context={"node": node.node_id})
        if not report.ok:
            missing = report.missing
            codes = sorted({str((o.error or {}).get("code", "?")) for o in missing})
            answered = _what_the_source_answered(missing)
            raise OsxpError(
                "TEX_MISSING",
                context={
                    "count": len(missing),
                    "tile": tile.name,
                    "codes": codes,
                    "answered": answered,
                    "textures": [o.name for o in missing][:20],
                },
                message=f"{len(missing)} of {len(group)} {code}{zl} texture(s) of tile "
                f"{tile.name} could not be built ({', '.join(codes)})"
                + (f"; the source answered {', '.join(answered)}" if answered else "")
                + "; nothing is committed.",
                remedy=_missing_textures_remedy(codes, env.logs),
            )
        outcomes.extend(listed_texture(o) for o in report.outcomes)
        done_before += n
    manifest = {
        "format": MANIFEST_FORMAT,
        "tile": tile.name,
        "textures": sorted(outcomes, key=lambda o: str(o["name"])),
    }
    (ctx.out / "manifest.json").write_text(
        json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )


def _tile_overlay(ctx: RunContext) -> None:
    """The overlay DSF of the tile from its Global Scenery source (``build_overlay``)."""
    act = _active()
    env = act.env
    params = ctx.params
    assert isinstance(params, OverlayParams)
    tile = TileRef.parse(params.tile)
    src = ctx.input_path("source")
    if env.dsftool is None:
        raise OsxpError(
            "SYS_TOOL_MISSING",
            context={"tool": "DSFTool"},
            remedy="Reinstall OrthoStudio XP: its DSFTool (native/dsftool/) is missing.",
        )
    exclusions = OverlayExclusions(
        ovl_exclude_pol=params.ovl_exclude_pol,
        ovl_exclude_net=params.ovl_exclude_net,
        keep_objects=params.keep_objects,
    )
    result = build_overlay_detailed(
        src.parents[2],
        tile,
        exclusions,
        dsftool=env.dsftool,
        out_root=ctx.scratch / "out",
        workdir=ctx.scratch,
    )
    os.replace(result.path, ctx.out)
    env.logs.mkdir(parents=True, exist_ok=True)
    (env.logs / f"overlay-{tile.name}-{ctx.key[:12]}.json").write_text(
        json.dumps(result.stats.to_dict(), indent=1) + "\n", encoding="utf-8"
    )


XP12_RASTERS: Rule = rule(
    name="xp12.rasters",
    version=1,
    params=Xp12RastersParams,
    inputs=("source",),
    ram_mb=200,
    kind="dir",
)(_xp12_rasters)
TILE_DSF: Rule = rule(
    name="tile.dsf",
    # 2: a zone takes every mesh cell it covers a part of (``dsf/zones.cells_touched``), where 1
    # read each cell at its centre: a tile built with zones kept its DSF from the store, and the
    # rule never reached it. A DSF of a tile without zones comes out the same, so what follows it
    # is taken again from the store.
    # 3: the triangles the rounding of the DSF leaves with no area or turned over are no longer
    # written (``dsf.encode._flat_or_reversed``): a tile built before keeps its vertical faces in
    # the store, and only a new key gets them out when it is built again (2026-10-09).
    # 4: a water node closer than 1 m to the shore is shallow (``dsf/bathy.near_shore``): the
    # deep ones there drew blue triangles and needles along Groom Lake's cut (KXTA, 2026-10-15).
    version=4,
    params=TileDsfParams,
    inputs=("mesh", "masks", "rasters", "vectors"),
    ram_mb=3000,
    kind="dir",
)(_tile_dsf)
TILE_TEXTURES: Rule = rule(
    name="tile.textures",
    version=1,
    params=TileTexturesParams,
    inputs=("dsf", "masks"),
    ram_mb=3000,
    kind="dir",
)(_tile_textures)
TILE_OVERLAY: Rule = rule(
    name="tile.overlay",
    # 2: the airport border lines of X-Plane 12 are dropped (``overlays/exclusions.py``), so an
    # overlay extracted before is not the overlay this rule now writes.
    version=2,
    params=OverlayParams,
    inputs=("source",),
    ram_mb=300,
    kind="file",
)(_tile_overlay)


# -- graph declaration ---------------------------------------------------------------------------


@dataclass(slots=True)
class TileNodes:
    """The nodes of one spec (some shared with other specs of the batch)."""

    spec: BuildSpec
    vectors: Node
    mesh: Node
    masks: Node
    xp12: Node | None
    dsf: Node
    textures: Node
    overlay: Node | None
    pack: Node
    install: Node | None
    dem: Node | None = None
    coastline: Node | None = None
    stages: StageChoice = field(default_factory=StageChoice)
    osm: Node | None = None
    """The tile's OSM download, when the graph downloads it (a stored snapshot is an input)."""
    night: Node | None = None
    """Its night textures, when they are asked for (``night_textures``)."""

    @property
    def target(self) -> Node:
        return self.install if self.install is not None else self.pack

    def all(self) -> list[Node]:
        nodes = [self.vectors, self.mesh, self.masks, self.dsf, self.textures, self.pack]
        others = (self.osm, self.dem, self.coastline, self.xp12, self.overlay, self.install)
        for n in (*others, self.night):
            if n is not None:
                nodes.append(n)
        return nodes

    @property
    def by_role(self) -> dict[str, Node]:
        roles = {
            "osm": self.osm,
            "dem": self.dem,
            "coastline": self.coastline,
            "vectors": self.vectors,
            "mesh": self.mesh,
            "masks": self.masks,
            "xp12": self.xp12,
            "dsf": self.dsf,
            "textures": self.textures,
            "night": self.night,
            "overlay": self.overlay,
            "pack": self.pack,
            "install": self.install,
        }
        return {k: v for k, v in roles.items() if v is not None}


class _Registry:
    """Node ids of a batch: one node per (base id, params, inputs); ``#n`` on conflicts.

    Nodes reach the scheduler in :meth:`register`, after the whole batch validated, so a
    declaration that raises leaves the scheduler untouched.
    """

    def __init__(self, scheduler: Scheduler) -> None:
        self.scheduler = scheduler
        self._by_base: dict[str, list[Node]] = {}

    def node(
        self,
        base_id: str,
        rule_: Rule,
        params: RuleParams,
        inputs: dict[str, Node | ArtifactRef | None],
        **kw: Any,
    ) -> Node:
        known = self._by_base.setdefault(base_id, [])
        for n in known:
            if n.rule is rule_ and n.params == params and n.inputs == dict(inputs):
                return n
        node_id = base_id if not known else f"{base_id}#{len(known) + 1}"
        node = Node(node_id, rule_, params, dict(inputs), **kw)
        known.append(node)
        return node

    def register(self) -> None:
        """Add every node to the scheduler, once the whole batch validated."""
        for nodes in self._by_base.values():
            for node in nodes:
                self.scheduler.add(node)


def dem_downloading_message(
    tile: TileRef,
    number: int,
    in_file: int,
    file_size: int | None,
    received: int,
    elapsed_s: float,
) -> str:
    """The line of a relief file as it arrives, ``+46+006: elevation, downloading file 1, 210 of
    430 MB (16.2 MB/s)``: the rate is every byte of the relief received since the node started, in
    the brackets where the Works page reads the rate of any step (a user asked for
    it wherever the network works). Before the first second, ``downloading file 1`` alone."""
    text = f"{tile.name}: elevation, downloading file {number}"
    if in_file > 0:
        size = f" of {file_size / 1e6:.0f}" if file_size else ""
        text += f", {in_file / 1e6:.0f}{size} MB"
    if received > 0 and elapsed_s > 0:
        text += f" ({received / 1e6 / elapsed_s:.1f} MB/s)"
    return text


def dem_reading_message(
    tile: TileRef, files: int = 0, received: int = 0, elapsed_s: float = 0.0
) -> str:
    """The line of a relief being read, ``+46+006: elevation, 2 file(s) at 3.1 MB/s, reading``, or
    ``+46+006: elevation, reading`` with nothing downloaded. The rate is kept for the log, out of
    the brackets: the page showed the last download's rate over the 45 s a USGS file of 430 MB
    took to read, and a user took the relief for stuck (2026-09-29)."""
    text = f"{tile.name}: elevation"
    if files:
        text += f", {files} file(s)"
        if received > 0 and elapsed_s > 0:
            text += f" at {received / 1e6 / elapsed_s:.1f} MB/s"
    return f"{text}, reading"


RELIEF_READ_MB_S = 9.5
"""How fast a downloaded relief is read on the reference Mac (M4 Pro): the USGS 1/3" file of
+34-116, 430 MB, in 45 s (2026-09-29)."""
RELIEF_TICK_S = 1.0
"""How often the bar of a relief being read moves."""


def dem_share(size: int, received: int, elapsed_s: float) -> float:
    """The share of a downloaded relief's time its download takes: the file at the rate it
    arrives, against reading it at :data:`RELIEF_READ_MB_S`. A USGS file of 430 MB came in 27 s
    and was read in 45 (2026-09-29): the download is 38 % of the bar, the reading the rest."""
    if size <= 0 or received <= 0 or elapsed_s <= 0:
        return 0.0
    download_s = size / (received / elapsed_s)
    read_s = size / (RELIEF_READ_MB_S * 1e6)
    return download_s / (download_s + read_s)


def _dem_run(env: BuildEnv, spec: BuildSpec) -> Callable[[NodeContext], Any]:
    """Bind the elevation job (where the cells live, how to download) for ``orthostudio.dem@1``.
    The node says what it does: reading, or downloading a file with the rate as it arrives, then
    reading what came (X-Plane's relief downloads nothing).

    A downloaded relief says how far it is as well, so that its bar moves (a user watched it sit
    at nothing for 48 to 80 s, 2026-09-29): the download fills its share of the bar
    (:func:`dem_share`) as the bytes arrive, then the reading the rest, by the time it takes
    against the time a file of that size usually takes (``sched.costs.timed_fraction``). A relief
    that downloads nothing says nothing, and the page moves its bar by the time the relief took
    on the last builds."""

    def run(ctx: NodeContext) -> ArtifactRef:
        start = time.perf_counter()
        got = [0, 0]  # files, bytes
        said = [0.0]  # the fraction said last: a bar never goes back
        share = [0.0]  # the downloads' share of the bar (dem_share)
        reading_from: list[float | None] = [None]  # when the files that came began to be read
        read_s = [0.0]  # how long reading them should take
        stop = threading.Event()

        def say(fraction: float, message: str) -> None:
            said[0] = max(said[0], min(0.99, fraction))
            ctx.progress(said[0], message)

        def reading() -> None:
            elapsed = time.perf_counter() - start
            if got[1] > 0:
                reading_from[0] = time.perf_counter()
                read_s[0] = got[1] / (RELIEF_READ_MB_S * 1e6)
            say(said[0], dem_reading_message(spec.tile, got[0], got[1], elapsed))

        def tick() -> None:
            while not stop.wait(RELIEF_TICK_S):
                since = reading_from[0]
                if since is None:
                    continue
                read = timed_fraction(time.perf_counter() - since, read_s[0])
                elapsed = time.perf_counter() - start
                say(
                    share[0] + (1.0 - share[0]) * read,
                    dem_reading_message(spec.tile, got[0], got[1], elapsed),
                )

        def download(url: str) -> Download:
            number = got[0] + 1
            reading_from[0] = None  # a second file: its bytes move the bar, not the time

            def arriving(in_file: int, size: int | None) -> None:
                elapsed = time.perf_counter() - start
                fraction = said[0]
                if size and in_file > 0:
                    share[0] = dem_share(size, got[1] + in_file, elapsed)
                    fraction = share[0] * min(1.0, in_file / size)
                say(
                    fraction,
                    dem_downloading_message(
                        spec.tile, number, in_file, size, got[1] + in_file, elapsed
                    ),
                )

            arriving(0, None)
            # the build's Cancel reaches the transfer: a file of 400 MB is no longer cut at 30 s,
            # so a cancel must not wait for its end
            answer = dem_sources.http_download(
                url, cancel=cast(Any, ctx.cancel_event), on_bytes=arriving
            )
            if answer.body:
                got[0] += 1
                got[1] += len(answer.body)
                ctx.fetched(len(answer.body))
            reading()
            return answer

        def ranges(url: str, parts: Any) -> list[bytes]:
            # ANADEM is read part by part: each part received counts like a file's bytes, so the
            # Works line shows the rate of a square as it does for a source served whole.
            elapsed = time.perf_counter() - start
            reading_from[0] = None
            say(said[0], dem_downloading_message(spec.tile, got[0] + 1, 0, None, got[1], elapsed))
            answers = dem_sources.http_ranges(url, parts)
            body = sum(len(b) for b in answers)
            if body:
                got[0] += 1
                got[1] += body
                ctx.fetched(body)
            reading()
            return answers

        heard: list[OsxpError] = []

        def hear(err: OsxpError) -> None:
            if err.code in RELIEF_SAID or err.code == "DEM_OVERLAY_UNAVAILABLE":
                heard.append(err)

        job = DemJob(
            tile=spec.tile,
            elevation_dir=default_elevation_dir(),
            download=download,
            ranges=ranges,
            cancel=cast(Any, ctx.cancel_event),
            on_event=hear,
            ortho4xp_form=not ctx.store.compacted(),
        )
        reading()  # a relief already on disk is read at once: the page says so from the start
        ticker = threading.Thread(target=tick, name=f"relief-{spec.tile.name}", daemon=True)
        ticker.start()
        try:
            # the relief files it writes beside the store count as this step's (meter.py)
            with dem_job(job), counting(wrote=ctx.wrote):
                ref = run_p0_rule(ctx)
        finally:
            stop.set()
            ticker.join(timeout=2 * RELIEF_TICK_S)
        if any(e.code in RELIEF_SAID for e in heard):
            # the node's last line, which the Works log keeps: one line, since two lines in the
            # same second keep only the second
            line = f"{spec.tile.name}: " + " ".join(e.message for e in heard)
            log.warning("%s", line)
            say(said[0], line)
        return ref

    return run


def _osm_run(env: BuildEnv) -> Callable[[NodeContext], Any]:
    """Bind the Overpass client (and the node's progress) for ``orthostudio.osm@1``.

    A binding made by the caller (``osm_job(...)``, which the tests use to inject a stub) is
    read *here*, in the declaring thread, and re-applied inside the node: the scheduler runs
    a ``net`` node in a pool thread, which does not inherit context variables.
    """
    outer = current_osm_job()

    def run(ctx: NodeContext) -> ArtifactRef:
        params = ctx.params
        if env.prepared is not None and env.prepared.say is None:
            # a source set aside costs every later tile a live download: the page says so once
            env.prepared.say = lambda message: ctx.progress(1.0, message)
        job = OsmJob(
            fetch=outer.fetch if outer is not None else None,
            # the job's own fifteen minutes: a build still gave 300 s until 1.0, which cut the
            # rounds a spent Overpass quota needs
            timeout_s=outer.timeout_s if outer is not None else OSM_TIMEOUT_S,
            cancel=cast(Any, ctx.cancel_event),
            progress=ctx.progress,
            chain=env.prepared,
            # what the user asked to be downloaded again is downloaded again: a prepared library
            # is weeks behind, which is the whole reason for pressing it
            refresh=bool(getattr(params, "refresh", "")),
        )
        # what the library or Overpass sends counts as this step's download, and the copy of the
        # library's manifest it keeps as written (meter.py)
        with osm_job(job), counting(ctx.fetched, ctx.wrote):
            return run_p0_rule(ctx)

    return run


def _env_run(env: BuildEnv) -> Callable[[NodeContext], Any]:
    def run(ctx: NodeContext) -> ArtifactRef:
        with _active_env(env, ctx):
            return run_p0_rule(ctx)

    return run


@dataclass(frozen=True, slots=True)
class _ApartEnv:
    """What the textures read of the build environment, taken to the process they run in: the
    store and the image cache by their folders, the sources, the pool and network settings."""

    store_root: Path
    fsync: bool
    chunks_root: Path
    workdir: Path
    registry: dict[str, Provider]
    workers: int
    max_in_flight: int | None
    hedge_after_s: float


@dataclass(slots=True)
class _ApartNode:
    """The engine's ``NodeContext`` as the textures see it in their process: what they tell it
    goes through the process's ``ProcessLink``."""

    node_id: str
    cancel_event: threading.Event
    progress: Callable[[float, str], None]
    set_idle: Callable[[bool], None]
    wrote: Callable[[int], None]
    fetched: Callable[[int], None]


@contextlib.contextmanager
def _textures_apart(fields: _ApartEnv, node_id: str, link: ProcessLink) -> Iterator[None]:
    """The build environment of the textures in their own process (``_textures_run``), its
    store opened there and closed after; the engine's cancel sets the token they poll."""
    env = BuildEnv(
        store=Store(fields.store_root, fsync=fields.fsync),
        store_root=fields.store_root,
        chunks_root=fields.chunks_root,
        workdir=fields.workdir,
        global_scenery=None,
        dsftool=None,
        registry=fields.registry,
        workers=fields.workers,
        library_path=None,
        max_in_flight=fields.max_in_flight,
        hedge_after_s=fields.hedge_after_s,
        own_store=True,
    )
    stop = threading.Event()
    threading.Thread(
        target=lambda: link.cancel.wait() and stop.set(), name="osxp-cancel", daemon=True
    ).start()
    node = _ApartNode(node_id, stop, link.progress, link.idle, link.wrote, link.fetched)
    try:
        with _active_env(env, cast(Any, node)):
            yield
    finally:
        env.close()


TEXTURES_CANCEL_GRACE_S = 60.0
"""How long the images' process may take to stop once the build is cancelled: it finishes the
textures it is encoding and saves the pieces of images it received, which the next build does not
ask again. In the engine's process (1.2.1) the build waited for that without a limit; the 3 s a
tracing is given (``sched.apart.CANCEL_GRACE_S``) could cut the save short on a slow disk (found
in review, 2026-10-28)."""


PHOTOS_BASE_MB = 350
"""The images' own process: the downloads, the pieces received, the textures in flight; 0.12 to
0.32 GB measured on twelve tiles at ZL14 (2026-10-28)."""

PHOTOS_ENCODER_MB = 550
"""One encoder of the images at its peak: 0.43 to 0.53 GB measured on the same tiles."""

PHOTOS_BUDGET_SHARE = 3
"""The images' encoders take at most a third of the RAM budget: beside them a big city's tracing
and a mesh still fit on a computer of 16 GB. A quarter gave one encoder on 8 GB, whose images then
took a fifth longer a tile than with twelve at ZL14 (182, 123 and 53 s for 144, 108 and 42,
2026-10-28); a third gives two, 1.45 GB, what the images took at most with twelve to use."""


def photos_workers(env: BuildEnv) -> int:
    """The encoders a tile's images start: the batch's workers, as many as a third of the RAM
    budget holds (:data:`PHOTOS_BUDGET_SHARE`), one at least. The images reserved 400 MB for each
    of the batch's workers, 4.8 GB on 14 cores, and took 0.6 to 1.5 GB with EOX at ZL14, one to
    four encoders busy: on a budget of 8 GB they waited 8 minutes for every other step to end,
    ready to start (2026-10-28). Fewer encoders on a small computer encode more slowly only where
    the line brings images faster than they encode."""
    if env.workers <= 0:
        return env.workers  # encoded in the images' own process
    return pool_workers(
        env.memory_share,
        env.workers,
        share=PHOTOS_BUDGET_SHARE,
        base_mb=PHOTOS_BASE_MB,
        worker_mb=PHOTOS_ENCODER_MB,
    )


def _photos_ram_mb(env: BuildEnv) -> int:
    """What a tile's images reserve: their process and the encoders :func:`photos_workers`
    gives them (one, in their own process, without a pool)."""
    return PHOTOS_BASE_MB + PHOTOS_ENCODER_MB * max(1, photos_workers(env))


DSF_BASE_MB = 600
DSF_MB_PER_MILLION_TRIANGLES = 610
"""A tile's DSF at its peak, from its mesh's triangles (``stats.json``, ``n_triangles``): the line
through the middle of 36 DSFs measured on 2026-10-28 on a Mac, each in a process of its own,
twelve tiles at ZL17, ZL18 and ZL19 (565 MB + 609 MB a million triangles, within 10 %, 5 % on
average): 3.2 GB for 4.8 million triangles, 5.7 to 6.3 GB for Atlanta's 8.9 million. The level
changes little. Every DSF reserved 3 GB, below what each of those twelve took."""


def cover_zl_caps(cfg: Mapping[str, Any], registry: Mapping[str, Provider]) -> dict[str, int]:
    """The sources of a tile, its own and its zones', that stop below the level its airports are
    raised to, with the level they stop at (``DsfParams.cover_zl_caps``); none when its airports
    are not raised."""
    if str(cfg.get("cover_airports_with_highres")) not in ("True", "ICAO"):
        return {}
    cover = int(cfg.get("cover_zl", 18))
    codes = {str(cfg.get("default_website") or "")}
    for entry in cfg.get("zone_list") or []:
        with contextlib.suppress(TypeError, ValueError):
            _coords, _zl, provider = entry
            codes.add(str(provider or cfg.get("default_website") or ""))
    return {
        code: source.max_zl
        for code in sorted(codes)
        if (source := registry.get(code)) is not None and source.max_zl < cover
    }


def dsf_ram_from(inputs: Mapping[str, ArtifactRef | None]) -> int:
    """The DSF node's ``ram_from``: :data:`DSF_MB_PER_MILLION_TRIANGLES` a million triangles of
    its mesh, rounded up to 100 MB; the 3 GB every DSF declared when the mesh does not say."""
    mesh = inputs.get("mesh")
    try:
        stats = json.loads((Path(mesh.path) / "stats.json").read_text(encoding="utf-8"))
        triangles = int(stats["n_triangles"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return TILE_DSF.ram_mb
    mb = DSF_BASE_MB + DSF_MB_PER_MILLION_TRIANGLES * triangles / 1e6
    return math.ceil(mb / 100) * 100


def _textures_run(env: BuildEnv) -> Callable[[NodeContext], Any]:
    """The images of a tile, downloaded and encoded in a process of its own
    (``orthostudio.sched.apart``): the engine's own Python work (the meshes' side of it, the OSM
    data) held the interpreter the download runs in, and the images of a batch came at two thirds
    of the line while the terrain was built (25 tiles at 0.3 MB/s, 2026-10-28)."""
    fields = _ApartEnv(
        store_root=env.store_root,
        fsync=env.store.fsync,
        chunks_root=env.chunks_root,
        workdir=env.workdir,
        registry=env.registry,
        workers=photos_workers(env),
        max_in_flight=env.max_in_flight,
        hedge_after_s=env.hedge_after_s,
    )

    def run(ctx: NodeContext) -> ArtifactRef:
        return run_p0_rule_apart(
            ctx,
            partial(_textures_apart, fields, ctx.node_id),
            cancel_grace_s=TEXTURES_CANCEL_GRACE_S,
        )

    return run


def _masks_run(env: BuildEnv, params: OsxpMasksParams) -> Callable[[NodeContext], Any]:
    """Bind the masks job: the pool size the node budgeted for, and the cancellation token.

    Review 4, findings C1 and M1: the rule used to read a module-level hook nothing ever set
    (no cancellation, shared between concurrent nodes) and no worker count at all (the pool
    started ``os.cpu_count()`` processes against a budget computed for ``min(8, workers)``).
    """
    workers = masks_workers(env, params)

    def run(ctx: NodeContext) -> ArtifactRef:
        job = MasksJob(workers=workers, cancel=cast(Any, ctx.cancel_event))
        with _active_env(env, ctx), masks_job(job):
            return run_p0_rule(ctx)

    return run


def night_workers(workers: int, memory_share: float) -> int:
    """Processes the night textures of a tile are drawn by (:func:`pool_workers`), of a build's
    ``workers`` and ``memory_share`` (``BuildEnv``) or the Library's."""
    return pool_workers(
        memory_share,
        min(night_rules.MAX_WORKERS, workers),
        share=night_rules.BUDGET_SHARE,
        base_mb=night_rules.BASE_MB,
        worker_mb=night_rules.WORKER_MB,
    )


def library_night_workers(build_memory: str) -> int:
    """Processes the Library's night of a tile is drawn by: a build's (:func:`night_workers`), of
    the computer's processors and Settings' memory for building (``expert.build_memory``), as a
    build without ``--workers`` takes them."""
    return night_workers(cpu_workers(), MEMORY_SHARES[build_memory])


def _night_run(env: BuildEnv, workers: int) -> Callable[[NodeContext], Any]:
    def run(ctx: NodeContext) -> ArtifactRef:
        with _active_env(env, ctx), night_rules.night_job(workers):
            return run_p0_rule(ctx)

    return run


def _mesh_run(env: BuildEnv) -> Callable[[NodeContext], Any]:
    """Bind the mesh job so that Triangle4XP can be interrupted (review 4, finding C4) and a
    compacted cache gets no text of the mesh, and say when the mesh reached its triangle budget
    (:func:`mesh_budget_line`)."""

    def run(ctx: NodeContext) -> ArtifactRef:
        job = MeshJob(cancel=cast(Any, ctx.cancel_event), ortho4xp_form=not ctx.store.compacted())
        with _active_env(env, ctx), mesh_job(job):
            ref = run_p0_rule(ctx)
        line = mesh_budget_line(ref.path, float(getattr(ctx.params, "limit_tris", 0) or 0))
        if line is not None:
            log.warning("%s", line)
            ctx.progress(0.99, line)
        return ref

    return run


def mesh_budget_line(mesh_dir: Path, limit_tris: float) -> str | None:
    """The line saying the mesh reached its triangle budget, or ``None``.

    The mesh stage found it (``MESH_TRIANGLE_BUDGET_REACHED``) and nobody was told: the warning
    stayed in the stage's result. A relief of one's own at 4 m makes it likely, since the mesher
    follows its curvature point by point (a lidar square of La Réunion, 2026-10-02): the tile is
    built, coarser where the relief is steepest, and the user can raise the budget.
    """
    try:
        stats = json.loads((mesh_dir / "stats.json").read_text(encoding="utf-8"))
        triangles = int(stats["n_triangles"])
        tile = str(stats["tile"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if limit_tris <= 0 or triangles < 0.99 * limit_tris * 1e6:
        return None
    return (
        f"{tile}: the mesh reached its budget of {limit_tris:g} million triangles "
        f"({triangles:,} triangles), so it is coarser than the relief asks where it is steepest. "
        "Advanced settings, Maximum triangles per tile, goes up to 5 million."
    )


def built_facts(spec: BuildSpec) -> dict[str, Any]:
    """What the build decided for this tile, for its manifest (``PackManifest.built``).

    The overlays of the relief that were *asked for*: the pack adds the relief really read, and the
    page tells the two apart (a lidar asked for where it never flew, 2026-09-20). The hand-made
    patches by name, and each zone that reached the tile by its level and its source.

    And who the imagery belongs to. A pack is a folder people pass around, and it carried the
    code of the source and nothing else: EOX's Sentinel-2 is CC BY-NC-SA, so its credit has to
    travel with the tile (found in review, 2026-09-23).
    """
    asked = [x for x in str(spec.config.get("custom_dem") or "").split(";")[1:] if x]
    zones = []
    for entry in spec.config.get("zone_list") or []:
        with contextlib.suppress(TypeError, ValueError):
            _coords, zl, provider = entry
            zones.append({"zl": int(zl), "provider": str(provider or spec.provider)})
    facts: dict[str, Any] = {
        "version": __version__,
        "relief_asked": asked,
        "patches": patch_names(spec.patches_dir, spec.tile),
        "zones": zones,
    }
    source = load_registry().get(spec.provider)
    if source is not None and source.attribution:
        facts["imagery_credit"] = source.attribution
    if source is not None and source.licence:
        facts["imagery_licence"] = source.licence
    if spec.config.get("night_textures"):  # built again from the Library, it keeps them
        facts["night_textures"] = True
    return facts


def _pack_run(env: BuildEnv, spec: BuildSpec) -> Callable[[NodeContext], Any]:
    penv = PackEnv(
        env.store,
        Path(spec.out_dir),
        spec.custom_scenery,
        env.library_path,
        built=built_facts(spec),
    )

    def run(ctx: NodeContext) -> ArtifactRef:
        # a file copied into the tile's folder (another disk than the store) counts as written
        with pack_env(penv), counting(wrote=ctx.wrote):
            return run_p0_rule(ctx)

    return run


def overlay_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    """The ``OverlayExclusions`` fields of a tile: ``cfg`` (spec fields / ``config``), else the
    OrthoStudio XP defaults."""
    defaults = OverlayExclusions()
    return {
        name: cfg[name] if name in cfg else getattr(defaults, name) for name in OVERLAY_SETTINGS
    }


def _refuse_pack_dir_conflict(
    seen: dict[tuple[str, str], tuple[BuildSpec, Node, Node]],
    spec: BuildSpec,
    out_dir: str,
    dsf: Node,
    textures: Node,
) -> None:
    """Two specs of a batch writing different content to the same ``<out>/zOrthoStudio_<tile>/``.

    The pack directory is named by the tile only (X-Plane loads one base mesh per square): the same
    tile at two zoom levels, or with two parameter sets, into one output directory would overwrite
    each other's DSF (``.bak``) and textures (removed as stale) and flip-flop at every run.
    ``CFG_VALUE_INVALID``; one level per output directory.
    """
    slot = (spec.tile.name, out_dir)
    prior = seen.get(slot)
    if prior is None:
        seen[slot] = (spec, dsf, textures)
        return
    other, other_dsf, other_textures = prior
    if other_dsf is dsf and other_textures is textures:
        return  # the same pack twice: one node, one execution
    raise OsxpError(
        "CFG_VALUE_INVALID",
        context={
            "name": "out_dir",
            "value": out_dir,
            "type": "-",
            "range": f"{other.level} and {spec.level} of {spec.tile.name}",
        },
        message=f"Tile {spec.tile.name} is requested twice ({other.level} and {spec.level}) "
        f"into the same output directory {out_dir}: both would write "
        f"{pack_dir_name(spec.tile)}/ and destroy each other.",
        remedy="Give each level its own --out directory (the pack is named by the tile, as in "
        "Ortho4XP), or build one level per run.",
    )


def stored_neighbour_mesh(store: Store, neighbour: TileRef) -> ArtifactRef | None:
    """The most recently used ``orthostudio.mesh`` artefact of ``neighbour``, as
    :func:`neighbour_meshes` finds them."""
    return neighbour_meshes(store).get(neighbour.name)


def neighbour_meshes(store: Store) -> dict[str, ArtifactRef]:
    """The most recently used ``orthostudio.mesh`` artefact of each tile: made for it (its
    recipe's tile) and holding its ``mesh.npz`` or its ``Data<tile>.mesh``, or, its recipe naming
    no tile, holding that text, which names it. Read once for a whole batch: looked for neighbour
    by neighbour, each went through every mesh of the store, 5.4 s for 60 tiles of a cache of
    1 400 (a user's, 2026-10-23). The text alone named the tile before: a mesh without it, as a
    compacted cache keeps it, was no neighbour's, and the shores along its border were drawn as if
    it did not exist."""
    best: dict[str, tuple[float, ArtifactRef]] = {}
    for info, made_for in store.iter_made(OSXP_MESH.name):
        tile = made_for.get("tile")
        if isinstance(tile, str) and tile:
            held = (info.path / "mesh.npz").is_file() or (info.path / f"Data{tile}.mesh").is_file()
            names = [tile] if held else []
        else:
            names = [p.name[len("Data") : -len(".mesh")] for p in info.path.glob("Data*.mesh")]
        for name in names:
            if name not in best or info.last_used_at > best[name][0]:
                ref = ArtifactRef(info.key, info.digest, info.path, info.rule, info.kind, info.size)
                best[name] = (info.last_used_at, ref)
    return {name: ref for name, (_used, ref) in best.items()}


def _masks_ram_mb(env: BuildEnv, params: OsxpMasksParams) -> int:
    """RAM of the native masks node with its whole pool, which it runs inside."""
    return MASKS_BASE_MB + masks_worker_mb(params) * masks_workers(env, params)


def masks_water_triangles(mesh: ArtifactRef | None, use_masks_for_inland: bool) -> int | None:
    """The triangles of a mesh the masks draw (``masks.water.water_triangles``: sea and the water
    marked like it, every water triangle with ``use_masks_for_inland``), from its ``stats.json``;
    ``None`` when it does not say."""
    if mesh is None:
        return 0
    try:
        stats = json.loads((Path(mesh.path) / "stats.json").read_text(encoding="utf-8"))
        counts = {int(bits): int(n) for bits, n in stats["water_bits_counts"].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return sum(
        n for bits, n in counts.items() if (bits != 0 if use_masks_for_inland else bits >= 2)
    )


def masks_ram_from(
    env: BuildEnv, params: OsxpMasksParams
) -> Callable[[Mapping[str, ArtifactRef | None]], int]:
    """The masks node's ``ram_from``: a worker for each cell with water to draw, as many as the
    pool has (``worker_count``), each at its profile's memory. The cells are counted from the
    ``water_tris.npz`` of the tile and its neighbours (``masks.water.mask_cell_count``), read only
    when their ``stats.json`` says there is such water. Every masks node reserved its whole pool,
    800 MB a worker: 5.1 GB on 8 threads and 6.7 on 14, for masks that took a second, inland with
    no cell and around a lake with two to twelve; on 16 GB no tile's masks, so no images,
    started while a big city was traced (a campaign of 12 tiles, 2026-10-28)."""
    tile = TileRef.parse(params.tile)
    worker_mb = masks_worker_mb(params)
    full = _masks_ram_mb(env, params)

    def ram_from(inputs: Mapping[str, ArtifactRef | None]) -> int:
        meshes = [
            ref
            for name, ref in inputs.items()
            if name not in ("dem", "custom_extent") and ref is not None
        ]
        waters = [masks_water_triangles(ref, params.use_masks_for_inland) for ref in meshes]
        if all(water == 0 for water in waters):
            return MASKS_BASE_MB
        try:
            tris = [read_water_tris_artifact(Path(ref.path)) for ref in meshes]
            if any(t is None for t in tris):
                return full
            cells = mask_cell_count(
                [t for t in tris if t is not None],
                tile,
                params.mask_zl,
                use_masks_for_inland=params.use_masks_for_inland,
            )
        except Exception:
            # read while the scheduler picks what to start: a damaged file raised there stopped
            # the whole batch (a truncated npz raises BadZipFile or EOFError); the masks step,
            # which reads it too, now fails alone, its tile's
            return full
        return MASKS_BASE_MB + worker_mb * min(masks_workers(env, params), cells)

    return ram_from


MASKS_BUDGET_SHARE = 2
"""A tile's masks take at most half of the RAM budget (:func:`pool_workers`): the images'
encoders a third beside them (:data:`PHOTOS_BUDGET_SHARE`). Eight workers of the heaviest profiles
would take nearly all a computer of 16 GB has (``soft``: 8 x 1,942 MB measured a worker,
2026-11-19), and a node above the budget only waits for every other step to end, then starts its
whole pool; ``sand``, the default, at sea, keeps its eight from 8 GB up at the medium share."""


def masks_workers(env: BuildEnv, params: OsxpMasksParams) -> int:
    """Processes ``orthostudio.masks`` may use: ``$OSXP_MASKS_WORKERS``, else the batch's workers
    (<= 8), as many as half of the RAM budget holds of ``params``' worker
    (:data:`MASKS_BUDGET_SHARE`).

    Eight is where the measured gain stops (0.74 s at 8 workers against 1.40 s
    alone, the pool start-up being 0.45 s of it). The environment variable is parsed by
    :func:`orthostudio.masks.build.env_workers` -- the single parser (review 4, finding M2) -- and
    the number returned here is **both** what ``_masks_ram_mb`` budgets and what the node hands the
    rule through :class:`MasksJob`, so the two can no longer disagree (finding M1).
    """
    explicit = masks_env_workers()
    if explicit is not None:
        return explicit
    return pool_workers(
        env.memory_share,
        min(MASKS_MAX_WORKERS, env.workers),
        share=MASKS_BUDGET_SHARE,
        base_mb=MASKS_BASE_MB,
        worker_mb=masks_worker_mb(params),
    )


def _coastline_node(reg: _Registry, spec: BuildSpec, osm_input: Node | ArtifactRef) -> Node:
    """The ``orthostudio.coastline`` node of a tile.

    It reads the OSM data the vector stage reads (``osm_input``): the tile's OSM node, a stored
    snapshot, or the placeholder of the layers still to fetch in an estimate.
    The mesh and the vector stage therefore never read two different extracts of the coast, and
    there always is one: the stage demands the ``coastline`` layer at every road level.
    """
    return reg.node(
        f"{spec.tile.name}/coastline",
        COASTLINE_RULE,
        CoastlineParams(tile=spec.tile.name),
        {"osm": osm_input},
        kind="io",
    )


def _vectors_osm_input(
    spec: BuildSpec,
    cfg: dict[str, Any],
    osm_ref: ArtifactRef | None,
    *,
    planning: bool = False,
) -> ArtifactRef:
    """The OSM layers ``orthostudio.vectors@1`` reads: the snapshot phase 0 produced.

    It must hold every layer of the tile's ``road_level``, ``airports`` included since the stage
    builds the aerodromes from it: without it the tile would have none, which is a different tile
    and not a lighter one. An estimate declares the graph *before* phase 0 runs, so a cold tile
    has no layers yet; that is not an error, and a placeholder makes the node plan as "to build".
    """
    tile = spec.tile
    road_level = int(cfg.get("road_level", 1) or 0)
    wanted = [s.name for s in layers_for(road_level)]
    have = set(artefact_layers(osm_ref.path)) if osm_ref is not None else set()
    if osm_ref is not None and set(wanted) <= have:
        return osm_ref
    if planning:
        label = f"osm-to-fetch:{tile.name}:{','.join(sorted(wanted))}"
        digest = blake3.blake3(label.encode()).hexdigest()
        return ArtifactRef(digest, digest, Path(), "osm_to_fetch", "dir", 0)
    missing = [name for name in wanted if name not in have]
    raise OsxpError(
        "OSM_LAYER_UNAVAILABLE",
        context={"layer": ", ".join(missing), "tile": tile.name, "attempts": "snapshot"},
        message=f"The vector stage needs the {', '.join(wanted)} layers of {tile.name}: "
        f"{', '.join(missing)} could not be downloaded.",
        remedy=(
            "Remove --no-osm-fetch: OrthoStudio XP downloads these layers itself before building."
            if not spec.osm_fetch
            else "OrthoStudio XP's OSM client could not get these layers from any mirror (see "
            "the osm step above). Check the network and run the build again, or add "
            "--osm-refresh to force a fresh download."
        ),
    )


def _vectors_run(env: BuildEnv, spec: BuildSpec) -> Callable[[NodeContext], Any]:
    """The tracing of a tile, in a process of its own (``orthostudio.sched.apart``): its memory
    goes back to the system when it ends, and the downloads of the batch keep the engine's
    interpreter. The process reports through the node's progress (``apart_job``)."""

    def run(ctx: NodeContext) -> ArtifactRef:
        with _active_env(env, ctx):
            return run_p0_rule_apart(ctx, apart_job)

    return run


def stage_choices(specs: Sequence[BuildSpec]) -> list[StageChoice]:
    """Check the settings of every spec of a batch against what the stages can build.

    Called by ``build_tiles`` **before** phase 0, so that a setting the stages cannot honour is
    refused before an OSM download (review 4, finding V1); ``declare`` reuses the result instead
    of resolving again.
    """
    for s in specs:
        if s.relief not in RELIEF_SOURCES:
            raise OsxpError(
                "CFG_VALUE_INVALID",
                context={
                    "name": "relief",
                    "value": s.relief,
                    "type": "str",
                    "range": " | ".join(RELIEF_SOURCES),
                },
            )
    return [resolve_stages(s.tile_config(), dem=s.dem) for s in specs]


def dem_declaration(
    spec: BuildSpec,
    cfg: Mapping[str, Any],
    global_source: Callable[[TileRef], ArtifactRef | None],
    global_scenery: Path | None,
) -> tuple[dict[str, Any], dict[str, Node | ArtifactRef | None]]:
    """Params config and inputs of the ``orthostudio.dem`` node of ``spec`` (decision 0007).

    With ``relief = xplane`` and no ``custom_dem``, the source is ``XP12`` and the nine inputs are
    the Global Scenery DSFs of the 3x3 block (absent for a cell X-Plane has no DSF for). The tile's
    own DSF is required: without it the relief would be flat, and OrthoStudio XP refuses that here,
    before anything runs, rather than in the node.
    """
    params: dict[str, Any] = {**cfg, "tile": spec.tile.name}
    inputs: dict[str, Node | ArtifactRef | None] = dict.fromkeys(XP12_INPUTS)
    # A folder of the user's own files rides in ``custom_dem`` as one more overlay, so the base
    # here is what comes before the first separator: ";/his/folder" is still the X-Plane relief.
    base, _, overlays = str(cfg.get("custom_dem") or "").partition(";")
    if spec.relief != "xplane" or base:
        return _stamp_own_file(params, spec), inputs
    if global_source(spec.tile) is None:
        missing = (
            global_scenery_dsf(global_scenery, spec.tile) if global_scenery is not None else None
        )
        where = (
            str(missing) if missing is not None else "no X-Plane 12 Global Scenery folder was found"
        )
        # the tile and its file named: a user without X-Plane read only "no relief" (2026-09-15)
        context = {
            "cell": hem_latlon(spec.tile.lat, spec.tile.lon),
            "source": XP12_SOURCE,
            "reason": f"no Global Scenery DSF: {where}",
            "tile": spec.tile.name,
        }
        if missing is not None:
            context["path"] = str(missing)
        raise OsxpError(
            "DEM_TILE_UNAVAILABLE",
            context=context,
            remedy="Install this region of the X-Plane 12 Global Scenery with the X-Plane "
            "installer (or give --global-scenery / --xplane), or build with --relief view.",
        )
    params["custom_dem"] = f"{XP12_SOURCE};{overlays}" if overlays else XP12_SOURCE
    inputs.update(xp12_block(spec.tile, global_source))
    return _stamp_own_file(params, spec), inputs


def xp12_block(
    tile: TileRef, global_source: Callable[[TileRef], ArtifactRef | None]
) -> dict[str, ArtifactRef | None]:
    """X-Plane's Global Scenery DSF of the tile and of each square round it (``XP12_INPUTS``):
    None past a pole, or where X-Plane has none."""
    squares = xp12_squares(tile)
    return {name: global_source(squares[name]) if name in squares else None for name in XP12_INPUTS}


LAID_IN = "2"
"""How a composite relief is put together, at the head of ``own_stamp``: from 0.1.7 the overlays
are written into the raster (``dem/dem.py`` ``_lay_into``). Up to 0.1.6 they were kept beside it
and never reached the scenery, so a tile of the store built then must be built again; a relief
without overlays keeps the key it has always had, and nothing else is rebuilt."""


@lru_cache(maxsize=512)
def _contents_of(path_s: str, _size: int, _mtime_ns: int) -> str:
    """``name:digest`` of a file, remembered while its size and date stay as they are."""
    return f"{Path(path_s).name}:{digest_file(path_s)[:16]}"


def _by_its_contents(path: Path) -> str | None:
    """What marks a file of the user's own in the key, or ``None`` when it cannot be read.

    Its size and the time it was last written used to be the mark, and a file restored from a
    backup, copied with ``cp -R`` or brought back by a cloud folder keeps every byte and changes
    its date: the relief, the mesh, the DSF and every texture were built again for nothing, which
    is hours (found in review, 2026-09-23). It also missed the other way, since a tool that keeps
    timestamps could change a file without changing the mark.

    The size and the date are still used, as the key of a small cache, so one file that covers
    five hundred squares is read once. Reading is not the cost: 25 MB measured in 2 ms.
    """
    try:
        stat = path.stat()
    except OSError:
        return None
    try:
        return _contents_of(str(path), stat.st_size, stat.st_mtime_ns)
    except OSError:
        return None


RELIEF_SAID = frozenset(
    {
        "DEM_FILE_UNREADABLE",
        "DEM_FILE_TOO_LARGE",
        "DEM_EPSG_UNSUPPORTED",
        "DEM_OVERLAY_NOT_REFINED",
        "DEM_OVERLAY_COARSER",
        "DEM_VIEW_COARSER",
    }
)
"""What the relief node says in Works, as its last line: a file it could not use, laid on a coarser
grid than its own, left aside for being coarser than the relief chosen, or a square
viewfinderpanoramas answers at 90 m where 30 m was chosen. The relief recorded them and nobody was
told, so a folder's file refused for its size left a user with a tile built on another relief and no
word of it (a user on La Réunion, 2026-10-01), and a file coarser than Copernicus gave another user
two reliefs out of one folder (2026-10-05).
``DEM_OVERLAY_UNAVAILABLE`` (the relief under it answers there) is said with them and never alone:
alone it is a folder or Canada's lidar with nothing for the square, which is how they are meant to
be, and a build that said nothing before says nothing now."""

RELIEF_RAM = {"dem": 1.3, "dem_overlay": 2.4, "vectors": 2.1}
"""Peak memory of a node, per MB of the raster one's own files give its tile. Measured on a lidar
square of 27 468 points a side (3.0 GB of floats, 2026-10-02): the relief 3.8 GB, 7.0 GB when a
folder's file is laid into the relief under it (the composite of 28 011 points a side beside the
file), the vectors 6.2 GB (the mapped raster and its copy smoothed over the airports). The mesh
weighs the raster it reads itself (:func:`mesh_ram_from`)."""

RELIEF_SOURCE_RAM = {"NED1/3": 1200, "ANADEM": 800}
"""What the relief node declares for a source whose step takes more than the rule's 600 MB.
Measured on 2026-10-15, the relief step alone in a process of its own, the same code on a Mac and
on a Windows PC of 16 GB: the USGS 1/3" (``+39-106``) 1 350 MB on Windows, 1 970 on the Mac (2 900
while its file downloads); ANADEM (``-23-047``) 310 and 697 MB; every other source within 600
(X-Plane 12's relief 313 and 493, Copernicus 300 and 392 to 553, the USGS 1" 160 and 348, Canada's
lidar 310 and 582). The Mac counts some 150 MB more for the same work, outside Python (whose own
count is the same on both). Set near the Windows peak rather than at the Mac's highest, the
owner's choice: a reservation only makes other steps wait, and a machine of 16 GB or more has
the room."""

TRACING_RAM: dict[tuple[bool, bool], tuple[int, int]] = {
    # (round ends, limit raised): MB without roads, MB per million road points
    (False, False): (1430, 900),
    (True, False): (1131, 1994),
    (False, True): (1202, 2139),
    (True, True): (908, 2166),
}
"""A tile's tracing at its peak, from the road points of its OSM data (:func:`road_points`): the
line through the middle of the tracings measured on 2026-10-28 on a Mac (the footprint macOS
counts, in the tracing's own process), Atlanta (``+33-085``) at every road level with both road
ends, at the default limit of road points and at 2 000 000, and twelve tiles around it at the
service roads, round ends, 2 000 000, three times each (beside other tracings twice, alone once).
Within 9 % of what they took on average, 20 % under at worst: the memory left free covers it
(:func:`ram_room_mb`). The line over every peak, 5 % above, reserved a country tile of 379 047
points 2.8 GB for the 1.7 it took; Atlanta's 6.6 GB for every tile (a table by road level) traced
a batch one tile at a time on 16 GB. The limit counts as raised past
``roads.ROAD_SQUARES_FROM``, where a large network is cut into squares."""

TRACING_WINDOWS_SHARE = 0.78
"""What a tracing takes on Windows of what :data:`TRACING_RAM` reserves on a Mac: the same twelve
tiles traced on a Windows computer of 16 GB took 71 to 84 % of it, 78 % on average, in private
bytes (what Task Manager shows), Atlanta 4.75 GB for 6.3; each tile within 1 % from one batch to
the next (2026-10-28). Reserved at the Mac's figure, Atlanta held back every other tracing there
for 8 minutes with half the memory free."""

UNKNOWN_ROAD_POINTS = 2_500_000
"""The road points taken when a tile's OSM data does not say: Atlanta's at the service roads."""


def road_points(osm: ArtifactRef | None, road_level: int) -> int | None:
    """The points of the road layers ``road_level`` reads (``layers_for``), from the counts of the
    OSM step's ``snapshot.json``; ``None`` when there is no such count to read."""
    if osm is None:
        return None
    path = Path(osm.path) / SNAPSHOT_JSON
    names = [s.name for s in layers_for(road_level) if s.name.endswith("roads")]
    try:
        counts = json.loads(path.read_text(encoding="utf-8"))["counts"]
        return sum(int(counts[name]["nodes"]) for name in names if name in counts)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def tracing_ram_mb(points: int, rounded: bool, raised: bool, *, windows: bool | None = None) -> int:
    """MB a tracing of ``points`` road points reserves (:data:`TRACING_RAM`, times
    :data:`TRACING_WINDOWS_SHARE` on Windows), rounded up to 100, never under its rule's 1.2 GB.
    ``windows`` is this computer's system unless said."""
    if windows is None:
        windows = os.name == "nt"
    base, per_million = TRACING_RAM[rounded, raised]
    mb = (base + per_million * points / 1e6) * (TRACING_WINDOWS_SHARE if windows else 1.0)
    return max(OSXP_VECTORS.ram_mb, math.ceil(mb / 100) * 100)


def tracing_ram_from(
    road_level: int, rounded: bool, max_levelled_segs: int
) -> Callable[[Mapping[str, ArtifactRef | None]], int]:
    """The tracing node's ``ram_from``: read once its OSM input is built, before it starts."""
    raised = max_levelled_segs > ROAD_SQUARES_FROM

    def ram_from(inputs: Mapping[str, ArtifactRef | None]) -> int:
        points = road_points(inputs.get("osm"), road_level)
        return tracing_ram_mb(UNKNOWN_ROAD_POINTS if points is None else points, rounded, raised)

    return ram_from


MESH_MB_PER_MILLION_TRIANGLES = 200
MESH_RASTER_FACTOR = 2.2
"""Triangle4XP at its peak: 200 MB a million triangles of the mesh it will make, and 2.2 times the
raster it reads (the heights and their curvature). Above all of eleven meshes measured on
2026-10-29 on a Mac, each tile alone, by 4 to 15 % for the dense ones, the USGS and the large file,
up to 48 % where the limit of triangles sets them: 0.4 to 1.8 GB on Copernicus (2.5 to 9 million
triangles), 1.5 GB on the USGS at 1/3" (a raster of 446 MB), 13.5 and 14.5 GB on a relief of one's
own of 6 GB. Every mesh reserved 0.9 GB, twice the raster and 0.6 GB with a large file of one's
own: below what the denser meshes, the USGS and the large file took."""


def mesh_ram_from(limit_tris: float) -> Callable[[Mapping[str, ArtifactRef | None]], int]:
    """The mesh node's ``ram_from``, read once the tracing is built: the triangles it will make,
    twice its input nodes (the tracing's ``stats.json``) and the Steiner points Triangle4XP may
    add (:func:`orthostudio.mesh.build.steiner_budget`), and the raster it reads (its ``.alt``).
    Rounded up to 100 MB. An unreadable file counts nothing: the node keeps its rule's 0.9 GB."""

    def ram_from(inputs: Mapping[str, ArtifactRef | None]) -> int:
        # read while the scheduler picks what to start: a damaged file must not stop the batch
        try:
            vectors = inputs.get("vectors")
            stats = json.loads((Path(vectors.path) / "stats.json").read_text(encoding="utf-8"))
            nodes = int(stats["nodes"])
        except Exception:
            nodes = 0
        try:
            dem = inputs.get("dem")
            raster_mb = sum(p.stat().st_size for p in Path(dem.path).glob("*.alt")) / 2**20
        except Exception:
            raster_mb = 0.0
        triangles = 2 * (nodes + steiner_budget(limit_tris, nodes))
        mb = MESH_MB_PER_MILLION_TRIANGLES * triangles / 1e6 + MESH_RASTER_FACTOR * raster_mb
        return math.ceil(mb / 100) * 100

    return ram_from


def own_relief_mb(custom_dem: str, tile: TileRef) -> tuple[float, bool]:
    """MB of the largest raster one's own files give ``tile``, and whether it is laid as an
    overlay (a folder's file, or a file after the first ``;``). ``(0, False)`` for sources: a
    lidar square is ten times the rasters the rules declare their memory for."""
    biggest, overlay = 0.0, False
    for index, part in enumerate(p for p in custom_dem.split(";") if p):
        path = Path(part)
        own = cell_file_in_folder(path, tile.lat, tile.lon) if path.is_dir() else path
        if own is None or not own.is_file():
            continue
        try:
            read = read_elevation_from_file(own, tile.lat, tile.lon, info_only=True)
        except Exception:  # a file the relief will refuse with its reason: nothing to weigh
            continue
        mb = read.nxdem * read.nydem * 4 / 2**20
        if mb > biggest:
            biggest, overlay = mb, index > 0
    return biggest, overlay


def relief_ram(rule_: Rule, relief_mb: float, factor: float, extra_mb: float = 0) -> dict[str, int]:
    """``ram_mb=`` for a node whose peak grows with a raster of one's own (:data:`RELIEF_RAM`),
    when that is more than its rule declares. Only for a raster larger than 0.1.19 read
    (:func:`orthostudio.dem.raster.readable_before`): the nodes of every build that ran before are
    scheduled as they were."""
    if relief_mb * 2**20 / 4 <= readable_before():
        return {}
    need = int(factor * relief_mb + extra_mb)
    return {"ram_mb": need} if need > rule_.ram_mb else {}


def dem_ram(custom_dem: str, relief_mb: float, laid_over: bool) -> dict[str, int]:
    """``ram_mb=`` for a tile's relief node: the larger of what its source asks
    (:data:`RELIEF_SOURCE_RAM`) and what a raster of one's own asks (:func:`relief_ram`), or
    nothing when the rule's own 600 MB stands."""
    by_source = max((RELIEF_SOURCE_RAM.get(p, 0) for p in custom_dem.split(";")), default=0)
    by_file = relief_ram(DEM_RULE, relief_mb, RELIEF_RAM["dem_overlay" if laid_over else "dem"])
    need = max(by_source, by_file.get("ram_mb", 0))
    return {"ram_mb": need} if need > DEM_RULE.ram_mb else {}


def _stamp_own_file(params: dict[str, Any], spec: BuildSpec) -> dict[str, Any]:
    """``params`` with the mark of what the overlays of a composite bring to this square.

    A folder of one's own rides in ``custom_dem`` as an overlay: the square it holds takes its
    file, every other square keeps the relief chosen (a user of the X-Plane.Org page has the lidar
    models of Europe by the hundred and asked to name the folder once, 2026-09-19). What that file
    weighs and when it was last written enters the key, because replacing a file with a better
    version of itself leaves its path as it was, and the tile would come back from the store
    unchanged. An overlay that is a source rather than a folder (Canada's lidar over Copernicus)
    is named as it is: what it holds for a square is the service's business, not ours.

    The same goes for the **base**, and it did not: *My own elevation file* in Settings puts the
    file there rather than among the overlays, and nothing weighed it. The path is all that
    reached the key, so a user who corrected his file, rebuilt and installed flew the relief he
    had replaced, with nothing to tell him (found in review, 2026-09-23). A base that names a
    source is still left out, so nobody using one is rebuilt for this.
    """
    marks = []
    for index, part in enumerate(p for p in str(params.get("custom_dem") or "").split(";") if p):
        path = Path(part)
        if path.is_dir():
            own = cell_file_in_folder(path, spec.tile.lat, spec.tile.lon)
            mark = None if own is None else _by_its_contents(own)
        elif path.is_file():
            mark = _by_its_contents(path)
        elif index == 0:
            continue  # a source named as the base (COP30, the X-Plane relief): not ours to weigh
        else:
            marks.append(part)  # a source named as an overlay (Canada's lidar), named as it is
            continue
        if mark is not None:
            marks.append(mark)
    if marks:
        params["own_stamp"] = f"{LAID_IN}:" + " ".join(marks)
    return params


def declare(
    specs: Sequence[BuildSpec],
    scheduler: Scheduler,
    env: BuildEnv,
    *,
    unavailable: Collection[TileRef] = (),
    osm_artefacts: Mapping[TileRef, ArtifactRef] | None = None,
    choices: Sequence[StageChoice] | None = None,
    planning: bool = False,
    fetch_osm: bool = False,
) -> list[TileNodes]:
    """Declare the graphs of ``specs`` on ``scheduler``; their nodes.

    ``unavailable`` names tiles of the batch whose mesh must not be wired as a neighbour (their
    stage failed in a first pass): the neighbour falls back to the store, else absent.
    ``osm_artefacts`` maps a tile to its stored ``orthostudio.osm`` artefact; the vector
    stage and the coastline node both read it. ``fetch_osm`` (a build) gives a tile without one,
    whose spec downloads, an OSM node of its own, on the Overpass lane, which the two read instead:
    the tile goes on as soon as its own layers are in. ``planning`` (an estimate) lets a tile
    without one plan its OSM layers as still to fetch. ``choices``
    are the stage choices already resolved by :func:`stage_choices` (the caller validates the
    settings before phase 0 runs); ``None`` resolves them here.
    """
    reg = _Registry(scheduler)
    configs = [s.tile_config() for s in specs]
    if choices is None:
        choices = [resolve_stages(cfg, dem=s.dem) for s, cfg in zip(specs, configs, strict=True)]
    elif len(choices) != len(specs):
        raise ValueError("choices must hold one StageChoice per spec")
    osm_refs = dict(osm_artefacts or {})
    source_cache: dict[TileRef, ArtifactRef | None] = {}

    def global_source(tile: TileRef) -> ArtifactRef | None:
        if tile not in source_cache:
            ref = None
            if env.global_scenery is not None:
                path = global_scenery_dsf(env.global_scenery, tile)
                if path.is_file():
                    # X-Plane's file read once while it stays the same: the Plan of 25 tiles
                    # read 172 of them, 1.1 GB, at each estimate (2026-10-23)
                    ref = source_ref(path, label="global_scenery", store=env.store)
            source_cache[tile] = ref
        return source_cache[tile]

    mesh_by_tile: dict[TileRef, Node] = {}
    osm_nodes: list[Node | None] = []
    vectors_nodes: list[Node] = []
    mesh_nodes: list[Node] = []
    dem_nodes: list[Node | None] = []
    coast_nodes: list[Node] = []
    final_choices: list[StageChoice] = []
    for spec, cfg, choice in zip(specs, configs, choices, strict=True):
        name = spec.tile.name
        # ``orthostudio.vectors@1`` needs the raw elevation as its input, whatever the mesh reads.
        dem_cfg, dem_inputs = dem_declaration(spec, cfg, global_source, env.global_scenery)
        if dem_cfg.get("custom_dem") == XP12_SOURCE:
            log.info("%s: relief from X-Plane 12's Global Scenery", name)
        relief_mb, laid_over = own_relief_mb(str(dem_cfg.get("custom_dem") or ""), spec.tile)
        dem = reg.node(
            f"{name}/dem",
            DEM_RULE,
            DemParams.subset_of(dem_cfg),
            dem_inputs,
            # X-Plane 12's relief is read from its own DSFs, not downloaded: it has no business
            # queueing on the imagery's network slot, where a batch's elevations ran one after
            # the other and the vector stages waited for them
            kind="subprocess" if dem_cfg.get("custom_dem") == XP12_SOURCE else "net",
            lane=None if dem_cfg.get("custom_dem") == XP12_SOURCE else RELIEF_LANE,
            run=_dem_run(env, spec),
            **dem_ram(str(dem_cfg.get("custom_dem") or ""), relief_mb, laid_over),
        )
        osm_ref = osm_refs.get(spec.tile)
        osm_input: Node | ArtifactRef
        osm: Node | None = None
        if fetch_osm and spec.osm_fetch and osm_ref is None:
            osm = osm_input = reg.node(
                f"{name}/osm",
                OSM_RULE,
                OsmParams(
                    tile=name,
                    road_level=int(cfg.get("road_level", 1) or 0),
                    refresh=spec.osm_refresh,
                ),
                {},
                kind="net",
                lane=OVERPASS_LANE,
                run=_osm_run(env),
            )
        else:
            osm_input = _vectors_osm_input(spec, cfg, osm_ref, planning=planning)
        rounded = bool(cfg.get("rounded_road_ends", False))
        vectors_params = OsxpVectorsParams.subset_of({**cfg, "tile": name})
        vectors = reg.node(
            f"{name}/vectors",
            # round or angular road ends: the rule's version says which, so that a tile 1.1.0
            # traced (12, angular) and one 1.2.0 traced (13, round) are both found as they are
            vectors_rule(rounded),
            vectors_params,
            {
                "osm": osm_input,
                "dem": dem,
                # Hand-made patches: the folder the user names in Settings, tile by tile
                # (decision 0010 stopped reading Ortho4XP's own folder; this one is chosen).
                "patches": patches_ref(spec.patches_dir, spec.tile),
                # Wave 2 builds the airports inside the stage, from the aeroway layer of
                # ``osm``; the input keeps its place in the key
                # and stays absent.
                "airports": None,
                # X-Plane's own land, which a coastline that would make the whole tile sea must
                # agree with (Tehran and Manaus, 2026-10).
                "global_scenery": global_source(spec.tile),
            },
            # Not "cpu": a cpu node is shipped to a pool's worker process, and this node's run
            # closure binds the build env -- every real build failed with a PicklingError before
            # the first layer was read (found by the review-6 fix pass). Its run starts a process
            # of its own for the tracing (``_vectors_run``), on a slot of the tracings' lane.
            kind="subprocess",
            lane=TRACING_LANE,
            run=_vectors_run(env, spec),
            # what its roads take, read from its OSM data before it starts, or a raster of
            # one's own when that takes more
            ram_from=tracing_ram_from(
                vectors_params.road_level, rounded, vectors_params.max_levelled_segs
            ),
            **relief_ram(OSXP_VECTORS, relief_mb, RELIEF_RAM["vectors"]),
        )
        coast = _coastline_node(reg, spec, osm_input)
        mesh_params = OsxpMeshParams.subset_of({**cfg, "tile": name})
        mesh = reg.node(
            f"{name}/mesh",
            OSXP_MESH,
            mesh_params,
            {
                "vectors": vectors,
                # ``--dem vectors`` (the default) is the vector stage's own raster, smoothed
                # over the airports; ``--dem native`` is the raw one of ``orthostudio.dem@1``.
                "dem": dem if choice.dem == "native" else vectors,
                "coastline": coast,
            },
            kind="subprocess",
            run=_mesh_run(env),
            # its triangles and the raster it reads, once the tracing has said its nodes
            ram_from=mesh_ram_from(mesh_params.limit_tris),
        )
        osm_nodes.append(osm)
        vectors_nodes.append(vectors)
        mesh_nodes.append(mesh)
        dem_nodes.append(dem)
        coast_nodes.append(coast)
        final_choices.append(choice)
        mesh_by_tile.setdefault(spec.tile, mesh)

    out: list[TileNodes] = []
    pack_dirs: dict[tuple[str, str], tuple[BuildSpec, Node, Node]] = {}
    stored_meshes: dict[str, ArtifactRef] | None = None
    night_lum = night_rules.luminance()  # Live's strength, which the night textures are named at
    for spec, cfg, choice, vectors, mesh, dem, coast, osm in zip(
        specs,
        configs,
        final_choices,
        vectors_nodes,
        mesh_nodes,
        dem_nodes,
        coast_nodes,
        osm_nodes,
        strict=True,
    ):
        tile, name = spec.tile, spec.tile.name
        neighbours: dict[str, Node | ArtifactRef | None] = {}
        for input_name, (dlat, dlon) in NEIGHBOUR_OFFSETS.items():
            nb = tile.neighbour(dlat, dlon)
            node_nb = None if nb in unavailable else mesh_by_tile.get(nb)
            if node_nb is None and stored_meshes is None:
                stored_meshes = neighbour_meshes(env.store)  # once for the whole batch
            neighbours[input_name] = (
                node_nb if node_nb is not None else (stored_meshes or {}).get(nb.name)
            )
        masks_params = OsxpMasksParams.subset_of({**cfg, "tile": name})
        masks = reg.node(
            f"{name}/masks",
            OSXP_MASKS,
            masks_params,
            {"mesh": mesh, **neighbours, "dem": None, "custom_extent": None},
            kind="subprocess",
            lane=COAST_LANE,
            # its pool's memory only once its meshes say there is water to draw
            ram_mb=MASKS_BASE_MB,
            ram_from=masks_ram_from(env, masks_params),
            run=_masks_run(env, masks_params),
        )
        xp12: Node | None = None
        overlay: Node | None = None
        if spec.xp12_rasters or spec.overlay:
            source = global_source(tile)
            if source is None:
                where = env.global_scenery or "<not found>"
                raise OsxpError(
                    "DSF_GLOBAL_SCENERY_MISSING",
                    context={"tile": name, "path": str(global_scenery_dsf(Path(where), tile))},
                    # plain words first: the page shows its own, the command line these (a
                    # user of the app read only the options below, 2026-09-22)
                    remedy=f"Install the region with {name} with X-Plane's installer (Add or "
                    "Remove Scenery). From the command line, --global-scenery or --xplane names "
                    "the folder, and --no-xp12-rasters --no-overlay builds without it (no XP12 "
                    "sea level, no overlay pack).",
                )
            if spec.xp12_rasters:
                xp12 = reg.node(
                    f"{name}/xp12",
                    XP12_RASTERS,
                    Xp12RastersParams(tile=name),
                    {"source": source},
                    kind="io",
                )
            if spec.overlay:
                overlay = reg.node(
                    f"{name}/overlay",
                    TILE_OVERLAY,
                    OverlayParams(tile=name, **overlay_settings(cfg)),
                    {"source": source},
                    kind="subprocess",
                    run=_env_run(env),
                )
        dsf_params = TileDsfParams.subset_of(
            {
                **cfg,
                **NO_DECALS,
                "tile": name,
                "creation_agent": spec.creation_agent,
                "cover_zl_caps": cover_zl_caps(cfg, env.registry),
            }
        )
        needs_apt = dsf_params.cover_airports_with_highres in ("True", "ICAO")
        dsf = reg.node(
            f"{name}/{spec.level}/dsf",
            TILE_DSF,
            dsf_params,
            {
                "mesh": mesh,
                "masks": masks,
                "rasters": xp12,
                "vectors": vectors if needs_apt else None,
            },
            kind="cpu",
            # what its mesh's triangles take, read from the mesh before it starts
            ram_mb=DSF_BASE_MB,
            ram_from=dsf_ram_from,
        )
        encoder, encoder_version = resolve_encoder(spec.encoder)
        tex_params = TileTexturesParams.subset_of(
            {
                **cfg,
                **NO_DECALS,
                "tile": name,
                "encoder": encoder,
                "encoder_version": encoder_version,
            }
        )
        textures = reg.node(
            f"{name}/{spec.level}/textures",
            TILE_TEXTURES,
            tex_params,
            {"dsf": dsf, "masks": masks},
            kind="net",
            # the encoders it starts, and the same number in its reservation
            ram_mb=_photos_ram_mb(env),
            run=_textures_run(env),
        )
        night: Node | None = None
        if cfg.get("night_textures"):
            workers = night_workers(env.workers, env.memory_share)
            night = reg.node(
                f"{name}/{spec.level}/night",
                night_rules.TILE_NIGHT,
                night_rules.NightParams(tile=name),
                # X-Plane's roads of the square and round it: a photo on the edge takes both
                {"dsf": dsf, **xp12_block(tile, global_source)},
                kind="subprocess",
                ram_mb=night_rules.BASE_MB + night_rules.WORKER_MB * workers,
                run=_night_run(env, workers),
            )
        out_dir = str(Path(spec.out_dir).expanduser().resolve())
        _refuse_pack_dir_conflict(pack_dirs, spec, out_dir, dsf, textures)
        decal, decal_on_sea = _pack_decals(cfg)
        pack = reg.node(
            f"{name}/{spec.level}/pack",
            TILE_PACK,
            PackParams(
                tile=name,
                provider=spec.provider,
                zl=spec.zl,
                out_dir=out_dir,
                link=spec.link,
                # the colours the textures are encoded with, which the manifest records for the
                # Library: none reached it before 2026-09-26, so no pack recorded any
                photo_brightness=tex_params.photo_brightness,
                photo_contrast=tex_params.photo_contrast,
                photo_saturation=tex_params.photo_saturation,
                tile_cfg=tile_cfg_text(cfg),
                decal=decal,
                decal_on_sea=decal_on_sea,
                roughness=_pack_roughness(cfg),
                night_lum=night_lum if night is not None else 0,
            ),
            {"dsf": dsf, "textures": textures, "overlay": overlay, "night": night},
            kind="io",
            run=_pack_run(env, spec),
        )
        install: Node | None = None
        if spec.install:
            if spec.custom_scenery is None:
                raise OsxpError(
                    "XP_DIR_NOT_FOUND",
                    context={"path": "<none>"},
                    message="--install needs the X-Plane folder (not detected).",
                    remedy="Give --xplane DIR (osxp doctor shows what was tried).",
                )
            install = reg.node(
                f"{name}/{spec.level}/install",
                TILE_INSTALL,
                InstallParams(
                    tile=name,
                    custom_scenery=str(Path(spec.custom_scenery).expanduser()),
                    link=spec.link,
                ),
                {"pack": pack},
                kind="io",
                run=_pack_run(env, spec),
            )
        out.append(
            TileNodes(
                spec,
                vectors,
                mesh,
                masks,
                xp12,
                dsf,
                textures,
                overlay,
                pack,
                install,
                dem=dem,
                coastline=coast,
                stages=choice,
                osm=osm,
                night=night,
            )
        )
    reg.register()
    return out


# -- running -------------------------------------------------------------------------------------


@dataclass(slots=True)
class NodeOutcome:
    id: str
    role: str
    rule: str
    key: str | None
    status: str
    """``hit`` / ``built`` / ``failed`` / ``skipped`` (upstream failure) / ``pending``."""
    wall_s: float = 0.0
    error: dict[str, Any] | None = None
    cause: str | None = None
    written: int = 0
    """Bytes the node put on the disk during the build, every pass and attempt summed: what it
    committed to the store, links to it left out, and what it wrote beside it (image pieces,
    relief files); 0 when it came from the store."""
    downloaded: int = 0
    """Bytes the node received from the network during the build."""


@dataclass(slots=True)
class TileOutcome:
    tile: str
    provider: str
    zl: int
    ok: bool
    pack_dir: str | None
    overlay_dsf: str | None
    installed: bool
    nodes: list[NodeOutcome] = field(default_factory=list)
    repaired: list[str] = field(default_factory=list)
    """Effects redone after a hit (``pack``, ``install``)."""
    stages: dict[str, Any] = field(default_factory=dict)
    """The elevation the mesh read."""
    osm: dict[str, Any] = field(default_factory=dict)
    """What phase 0 did for this tile."""
    patches: list[str] = field(default_factory=list)
    """The hand-made patch files this tile was built with, named as the user named them."""

    @property
    def error(self) -> NodeOutcome | None:
        """The first node that failed on its own (not because of an upstream)."""
        for n in self.nodes:
            if n.status == "failed" and n.cause is None:
                return n
        return None


@dataclass(slots=True)
class BuildReport:
    tiles: list[TileOutcome]
    elapsed_s: float
    built: int
    hits: int
    failed: int
    cancelled: bool
    store_root: str
    out_dir: str

    @property
    def ok(self) -> bool:
        return all(t.ok for t in self.tiles) and not self.cancelled

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": 1,
            "ok": self.ok,
            "elapsed_s": round(self.elapsed_s, 3),
            "built": self.built,
            "hits": self.hits,
            "failed": self.failed,
            "cancelled": self.cancelled,
            "store_root": self.store_root,
            "out_dir": self.out_dir,
            "tiles": [
                {
                    "tile": t.tile,
                    "provider": t.provider,
                    "zl": t.zl,
                    "ok": t.ok,
                    "pack_dir": t.pack_dir,
                    "overlay_dsf": t.overlay_dsf,
                    "installed": t.installed,
                    "repaired": t.repaired,
                    "stages": t.stages,
                    "osm": t.osm,
                    "patches": t.patches,
                    "nodes": [
                        {
                            "id": n.id,
                            "role": n.role,
                            "rule": n.rule,
                            "key": n.key,
                            "status": n.status,
                            "wall_s": round(n.wall_s, 3),
                            "error": n.error,
                            "cause": n.cause,
                            "written": n.written,
                            "downloaded": n.downloaded,
                        }
                        for n in t.nodes
                    ],
                }
                for t in self.tiles
            ],
        }


OVERPASS_LANE = "overpass"
"""The lane of the OSM downloads (``Node.lane``): one tile at a time, since the Overpass client
already takes its mirrors' quota (two requests a cluster), and apart from the imagery's network
slot, so that a tile's download never waits for another tile's images."""

RELIEF_LANE = "relief"
"""The lane of a downloaded relief (``Node.lane``): one tile at a time, apart from the imagery's
network slot. On that slot the batch's reliefs ran one after the other before any image, and
held it while their files were read: a user's first tile, ready at 4:01, had its images wait until
8:51 behind the batch's last three USGS reliefs, about 400 MB each (a build of 2026-09-26).
X-Plane 12's relief, read from its own DSFs, takes a subprocess slot and no lane."""

TRACING_LANE = "tracing"
"""The lane of the tracings (``Node.lane``), as wide as the subprocess slots and apart from them.
On the same slots, every slot that came free went to a tracing, whose path to the images is the
longest, so no mesh started before the batch's last tracing and no tile's images before that: on
25 tiles at the service roads, four neighbours were traced at 3 min 26 s, the first mesh started
at 8 min 34 s and the first images at 10 min 58 s (2026-10-28). Apart, a tile's mesh starts once
its tracing is done, and its images once its neighbours' meshes are."""

COAST_LANE = "coast"
"""The lane of the masks (``Node.lane``, the Coast step), one tile at a time, apart from the
subprocess slots. On those slots every slot that came free went to a mesh, whose path to the
images is the longer, so no tile's masks, and no images, started before the batch's last mesh: on
27 EOX tiles, +33-085 and its neighbours had their meshes at 64 s, its masks started at 104 s with
the batch's last mesh and the first images at 110 s (2026-10-29). One at a time: a tile's masks
already run a pool of up to eight processes (:func:`masks_workers`), for 0.2 to 18 s."""


MEMORY_KEEP_FREE_SHARE = 0.1
"""The share of the computer's memory a batch never takes, whatever is free: the system's own."""


def ram_budget_mb(share: float = MEMORY_SHARES["medium"]) -> int | None:
    """The scheduler's RAM budget, ``share`` of the memory (:data:`MEMORY_SHARES`), ``None`` when
    the platform does not say how much memory it has."""
    mem = physical_memory_mb()
    return None if mem is None else int(mem * share)


def pool_workers(
    memory_share: float, most: int, *, share: int, base_mb: int, worker_mb: int
) -> int:
    """The processes a step's pool starts: ``most`` at the most, as many as ``1 / share`` of the
    RAM budget (``memory_share`` of the memory) holds beside the step's own ``base_mb``, at
    ``worker_mb`` each, one at least;
    ``most`` when the system does not say how much memory it has. One rule for the images'
    encoders (:func:`photos_workers`), the masks' workers (:func:`masks_workers`) and the night's
    (:func:`night_workers`)."""
    budget = ram_budget_mb(memory_share)
    if budget is None:
        return max(1, most)
    return max(1, min(most, (budget // share - base_mb) // worker_mb))


def ram_room_mb() -> int | None:
    """What the steps of the batch may reserve together now, below their share: the memory free
    now, plus what the batch's own processes hold (their reservations count it already), less
    :data:`MEMORY_KEEP_FREE_SHARE` of the memory. What the other apps hold, X-Plane's or the
    browser's, and the engine's own memory (5.3 GB measured during the OSM downloads, reserved by
    no step) are not free, so they are left out. ``None`` when the system does not say."""
    free, held, mem = available_memory_mb(), children_memory_mb(), physical_memory_mb()
    if free is None or held is None or mem is None:
        return None
    return free + held - int(mem * MEMORY_KEEP_FREE_SHARE)


def make_scheduler(
    store: Store,
    env: BuildEnv,
    *,
    cpu_workers: int | None = None,
    cpu_in_threads: bool = False,
) -> Scheduler:
    """The batch scheduler with its pool sizes."""
    if physical_memory_mb() is None:
        log.warning(
            "this platform does not report its physical memory: the scheduler runs without a "
            "RAM budget, so the ram_mb of the mask and mesh nodes is not enforced"
        )
    return Scheduler(
        store,
        cpu_workers=cpu_workers if cpu_workers is not None else env.workers,
        subprocess_slots=subprocess_slots(),
        net_slots=1,
        io_slots=2,
        ram_budget_mb=ram_budget_mb(env.memory_share),
        ram_room_mb=ram_room_mb,
        workdir=env.workdir / "sched",
        cpu_in_threads=cpu_in_threads,
        lanes={
            OVERPASS_LANE: 1,
            RELIEF_LANE: 1,
            TRACING_LANE: subprocess_slots(),
            COAST_LANE: 1,
        },
    )


@dataclass(frozen=True, slots=True)
class Phase:
    """The batch enters a phase. ``build_tiles`` emits it through
    ``on_event``, next to the scheduler's events; the scheduler never does.

    ``check`` comes first, and only after a build cut short: the store reads again what that
    build left (``Store.recover``), ``checked`` of ``total`` artefacts so far. ``data`` is phase
    0, the OSM downloads on a scheduler of their own; ``build`` is the main graph. Each
    scheduler's ``Stats`` only knows its own nodes, so a consumer that shows the whole job needs
    to know where one phase ends and which nodes the next one declared.

    ``nodes`` holds ``(node id, kind, rule name)`` of every node the phase declared, or is
    ``None`` when the phase has begun but not declared yet (``build`` is announced as soon as
    phase 0 returns). ``reused`` names the rows that will not run because what they produce is
    already there -- the ``osm`` row of a tile whose snapshot the store already holds -- with the
    key of that snapshot; they are known before any download starts.
    """

    name: Literal["check", "data", "build"]
    nodes: tuple[tuple[str, NodeKind, str], ...] | None = None
    reused: tuple[tuple[str, str | None], ...] = ()
    learned: tuple[tuple[str, float], ...] = ()
    """``(node id, seconds)``: how long the node's rule takes on this computer, the average the
    scheduler learnt over its last runs (``sched.costs``), for the rules it has seen run
    :data:`LEARNED_MIN` times at least; the textures are weighed by their images instead. What a
    step that reports nothing shows while it runs is its time against this one
    (``sched.costs.timed_fraction``)."""
    checked: int = 0
    total: int = 0
    """``check`` only: the artefacts read so far, of how many."""


BuildEvent = Event | Phase
"""What ``build_tiles`` hands ``on_event``: the scheduler's events and :class:`Phase`."""


def _emit_phase(on_event: Callable[[BuildEvent], None] | None, phase: Phase) -> None:
    if on_event is not None:
        on_event(phase)


CHECK_SAID_EVERY_S = 0.5
"""How often ``Phase("check")`` tells how far the check of an interrupted build is, the first and
the last count always said."""


def _check_progress(
    on_event: Callable[[BuildEvent], None] | None,
) -> Callable[[int, int], None] | None:
    """``Store.recover``'s ``on_progress``: ``Phase("check")`` at most every
    :data:`CHECK_SAID_EVERY_S`, so that Works says the build reads again what an interrupted one
    left rather than standing at 0 % for minutes on a hard disk."""
    if on_event is None:
        return None
    said = [-math.inf]

    def say(checked: int, total: int) -> None:
        now = time.monotonic()
        if checked not in (0, total) and now - said[0] < CHECK_SAID_EVERY_S:
            return
        said[0] = now
        on_event(Phase("check", checked=checked, total=total))

    return say


def _declared(scheduler: Scheduler) -> tuple[tuple[str, NodeKind, str], ...]:
    return tuple((n.id, n.kind, n.rule.name) for n in scheduler.nodes.values())


LEARNED_MIN = 3
"""Runs of a rule on this computer before the scheduler's average stands for its time: one run
may have been a first, cold one."""


def _learned(scheduler: Scheduler) -> tuple[tuple[str, float], ...]:
    """:attr:`Phase.learned` of the nodes ``scheduler`` declared."""
    out: list[tuple[str, float]] = []
    for n in scheduler.nodes.values():
        if n.rule is TILE_TEXTURES:
            continue
        entry = scheduler.costs.entry(cost_name(n.rule))
        if entry is not None and entry.n >= LEARNED_MIN and entry.ewma > 0:
            out.append((n.id, round(entry.ewma, 3)))
    return tuple(out)


async def _run_phase0(
    scheduler: Scheduler,
    nodes: Mapping[TileRef, Node],
    collector: _Collector,
    *,
    handle_sigint: bool,
) -> dict[str, ArtifactRef]:
    """Run the OSM nodes under a SIGINT handler of phase 0's own (review 4, finding V2).

    ``build_tiles`` installs its handler inside the *main* run; a Ctrl-C during phase 0 used
    to escape as a ``KeyboardInterrupt`` while the download thread kept the process alive.
    Same shape as the main handler: first Ctrl-C cancels the scheduler, a second one cancels
    the task.
    """
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    installed = False

    def on_sigint() -> None:
        if not scheduler.cancelled:
            scheduler.cancel()
        elif task is not None:
            task.cancel()

    previous: Any = None
    if handle_sigint:
        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError, AttributeError):
            loop.add_signal_handler(signal.SIGINT, on_sigint)
            installed = True
        if not installed:
            with contextlib.suppress(ValueError, OSError, AttributeError):
                previous = signal.signal(signal.SIGINT, lambda *_: on_sigint())
    try:
        return await scheduler.run([n.id for n in nodes.values()], on_event=collector)
    finally:
        if installed:
            loop.remove_signal_handler(signal.SIGINT)
        if previous is not None:
            with contextlib.suppress(ValueError, OSError):
                signal.signal(signal.SIGINT, previous)


def run_osm_phase(
    specs: Sequence[BuildSpec],
    env: BuildEnv,
    *,
    on_event: Callable[[BuildEvent], None] | None = None,
    handle_sigint: bool = True,
) -> dict[TileRef, OsmOutcome]:
    """Phase 0: download the OSM layers a tile does not have yet.

    Runs on a scheduler of its own because what it produced decides the graph: which OSM data
    the vector stage and the coastline read (``_vectors_osm_input``), and whether a tile can be
    built at all. Tiles whose snapshot the store already holds are not even declared: it is why a
    warm tile sends nothing.

    A tile whose download fails is reported here and fails at its vector stage, which names the
    missing layers.

    ``on_event`` first receives ``Phase("data")``: the OSM rows that will download, and those
    that will not because the tile's data is already there (``reused``).
    """
    outcomes, todo = osm_plan(specs, env)
    reused = _reused_osm_rows(outcomes)
    if todo or reused:
        declared: tuple[tuple[str, NodeKind, str], ...] = tuple(
            (f"{tile.name}/osm", "net", OSM_RULE.name) for tile in todo
        )
        _emit_phase(on_event, Phase("data", nodes=declared, reused=tuple(reused)))
    if not todo:
        return outcomes
    scheduler = make_scheduler(env.store, env, cpu_in_threads=True)
    nodes: dict[TileRef, Node] = {}
    for tile, (road_level, refresh) in todo.items():
        node = Node(
            f"{tile.name}/osm",
            OSM_RULE,
            OsmParams(tile=tile.name, road_level=road_level, refresh=refresh),
            {},
            kind="net",
            lane=OVERPASS_LANE,
            run=_osm_run(env),
        )
        scheduler.add(node)
        nodes[tile] = node
    collector = _Collector(on_event)
    with contextlib.suppress(asyncio.CancelledError):
        asyncio.run(_run_phase0(scheduler, nodes, collector, handle_sigint=handle_sigint))
    for tile, node in nodes.items():
        road_level = todo[tile][0]
        done = collector.done.get(node.id)
        if done is None:
            failed = collector.failed.get(node.id)
            outcomes[tile] = OsmOutcome(tile, error=failed.error if failed is not None else None)
            log.warning("%s: the OSM download failed", tile.name)
            continue
        outcome = OsmOutcome(
            tile,
            label=snapshot_label_of(done.ref.path),
            artefact=done.ref.path,
            ref=done.ref,
            wall_s=done.wall_s,
            hit=done.hit,
        )
        outcomes[tile] = outcome
    return outcomes


def osm_plan(
    specs: Sequence[BuildSpec], env: BuildEnv
) -> tuple[dict[TileRef, OsmOutcome], dict[TileRef, tuple[int, str]]]:
    """What the OSM data of each tile of a batch will be, before anything runs.

    Returns the tiles whose data is settled -- a snapshot the store holds, or ``--no-osm-fetch``
    -- and those to download, with the road level and refresh label of their node. The first
    spec of a tile decides, as the vector stage reads one snapshot a tile.
    """
    todo: dict[TileRef, tuple[int, str]] = {}
    outcomes: dict[TileRef, OsmOutcome] = {}
    for spec in specs:
        tile = spec.tile
        if tile in outcomes or tile in todo:
            continue
        if not spec.osm_fetch:
            outcomes[tile] = OsmOutcome(tile, skipped="--no-osm-fetch")
            continue
        cfg = spec.tile_config()
        road_level = int(cfg.get("road_level", 1) or 0)
        # A snapshot this store already holds is used first: it carries the content label (A4)
        # and the coastline the mesh reads. ``--osm-refresh`` changes its key, so it downloads.
        stored = _stored_osm(env, tile, road_level, spec.osm_refresh)
        if stored is not None:
            outcomes[tile] = stored
            continue
        todo[tile] = (road_level, spec.osm_refresh)
    return outcomes, todo


def _reused_osm_rows(outcomes: Mapping[TileRef, OsmOutcome]) -> tuple[tuple[str, str | None], ...]:
    """The ``osm`` rows that will not run because the store holds their snapshot, with its key."""
    return tuple(
        (f"{tile.name}/osm", o.ref.key)
        for tile, o in outcomes.items()
        if o.ref is not None and o.skipped == "stored snapshot reused"
    )


def _osm_outcome(tile: TileRef, node: Node, collector: _Collector) -> OsmOutcome:
    """What the OSM node a build declared for ``tile`` did, as the report's ``osm`` tells it."""
    done = collector.done.get(node.id)
    if done is not None:
        return OsmOutcome(
            tile,
            label=snapshot_label_of(done.ref.path),
            artefact=done.ref.path,
            ref=done.ref,
            wall_s=done.wall_s,
            hit=done.hit,
        )
    failed = collector.failed.get(node.id)
    return OsmOutcome(tile, error=failed.error if failed is not None else None)


def stored_osm_refs(specs: Sequence[BuildSpec], env: BuildEnv) -> dict[TileRef, ArtifactRef]:
    """The OSM snapshots the store holds for the tiles of ``specs``, found as :func:`osm_plan`
    finds them (the key is a pure function of the params) but read only: an estimate does not
    touch the store or set a kept snapshot aside, as a build may. The first spec of a tile decides;
    a tile built with ``--no-osm-fetch`` has none here, as in a build."""
    refs: dict[TileRef, ArtifactRef] = {}
    seen: set[TileRef] = set()
    for spec in specs:
        if spec.tile in seen:
            continue
        seen.add(spec.tile)
        if not spec.osm_fetch:
            continue
        road_level = int(spec.tile_config().get("road_level", 1) or 0)
        params = OsmParams(tile=spec.tile.name, road_level=road_level, refresh=spec.osm_refresh)
        key, _recipe = key_for(OSM_RULE, params, {})
        info = env.store.info(key) if env.store.has(key) else None
        if info is not None:
            refs[spec.tile] = ArtifactRef(
                info.key, info.digest, info.path, info.rule, info.kind, info.size
            )
    return refs


def _stored_osm(env: BuildEnv, tile: TileRef, road_level: int, refresh: str) -> OsmOutcome | None:
    """The ``orthostudio.osm`` artefact this store already holds for the tile, if any.

    The rule is a graph root, so its key is a pure function of its params: it can be computed
    without declaring anything and looked up directly.
    """
    params = OsmParams(tile=tile.name, road_level=road_level, refresh=refresh)
    key, _recipe = key_for(OSM_RULE, params, {})
    if not env.store.has(key):
        return None
    info = env.store.info(key)
    if info is None:
        return None
    built_on = _vectors_built_on(env.store, key)
    why = None if built_on else _kept_coastline_trouble(tile, info.path, info.digest)
    if why:
        # Taken again rather than used again: the key would stay the same and so would the
        # failure, whatever the library or OpenStreetMap mended since. No tile was ever built on
        # such a coastline (the vector stage refuses it), so nothing built depends on it.
        log.info("%s: the map data kept for this tile is set aside, %s; it is asked again",
                 tile.name, why)  # fmt: skip
        with contextlib.suppress(Exception):
            env.store.delete(key, force=True)
        if not env.store.has(key):
            return None
    env.store.touch(key, [])
    ref = ArtifactRef(info.key, info.digest, info.path, info.rule, info.kind, info.size)
    return OsmOutcome(
        tile,
        label=snapshot_label_of(info.path),
        artefact=info.path,
        ref=ref,
        hit=True,
        skipped="stored snapshot reused",
    )


def _vectors_built_on(store: Store, key: str) -> bool:
    """Whether the vector stage already ran on the snapshot of ``key``. It refuses a coastline that
    does not close, so a snapshot it was built on needs no check: a colour or a decal changed on a
    tile already built costs nothing more. A store that cannot tell says no, and the check runs.
    """
    try:
        for child, name in store.dependents(key):
            info = store.info(child) if name == "osm" else None
            if info is not None and info.rule == OSXP_VECTORS.name:
                return True
    except Exception:
        return False
    return False


_KEPT_COASTLINES: dict[str, str | None] = {}
"""The verdict on the coastline of each snapshot the store kept, by the snapshot's digest: a tile
built again in the same session, a colour or a decal changed, is not checked twice."""


def _kept_coastline_trouble(tile: TileRef, path: Path, digest: str) -> str | None:
    """Why the vector stage would refuse the coastline of a snapshot the store kept, or ``None``.

    A library of 0.1.17 or 0.1.18 could leave a coastline the build refuses (issue 3,
    2026-09-27), and so can OpenStreetMap itself on a bad night: kept, it failed the tile at every
    build after the mend. A check that cannot run never sets the snapshot aside.
    """
    if digest in _KEPT_COASTLINES:
        return _KEPT_COASTLINES[digest]
    try:
        snap = SnapshotStore(path).load(tile, "coastline")
        why = unusable_coastline(tile, {"coastline": snap}) if snap is not None else None
    except Exception as exc:
        log.info("%s: the kept coastline could not be checked (%s); used as it is",
                 tile.name, type(exc).__name__)  # fmt: skip
        return None
    _KEPT_COASTLINES[digest] = why
    return why


def osm_artefact_refs(outcomes: Mapping[TileRef, OsmOutcome]) -> dict[TileRef, ArtifactRef]:
    """The ``ArtifactRef`` of every tile phase 0 produced a snapshot for."""
    return {tile: o.ref for tile, o in outcomes.items() if o.ref is not None}


class _Collector:
    """Records every node's outcome from the events (and forwards them), and lays again the folder
    of a tile built in the workshop whose pack, found in the cache, lost files, before anything
    reads it (:meth:`watch`)."""

    def __init__(self, on_event: Callable[[Event], None] | None) -> None:
        self.on_event = on_event
        self.done: dict[str, Done] = {}
        self.failed: dict[str, Failed] = {}
        self.bytes: dict[str, list[int]] = {}
        """Per node, ``[written, downloaded]`` summed over its events: a second pass or a retry
        adds what it did to what the first did."""
        self.laid: set[str] = set()
        """The pack nodes whose folder was laid again so."""
        self._packs: dict[str, TileNodes] = {}
        self._env: BuildEnv | None = None

    def watch(self, graphs: Iterable[TileNodes], env: BuildEnv, homes: Mapping[str, Path]) -> None:
        """Watch the packs of the tiles of ``graphs`` built in the workshop, but those filed
        elsewhere (``homes``, put back from it, :func:`_put_back_tile`): a pack found in the cache
        whose folder lost files is laid again when the pack is done, before anything reads it, its
        install and its clouds (``_clouds_before_done``). A tile filed elsewhere, put in the
        Trash, then built again comes back to the workshop: its pack, found in the cache, wrote
        nothing there, and its install, which had never run for that build (a tile filed
        elsewhere is put back, not installed), read the folder before the end of the build laid
        it again, and failed with an internal error (found on the owner's Shadow, 2026-10-06);
        a tile not installed showed its clouds no more, laid before the end of the build laid its
        folder again. The scheduler hands a node's ``Done`` here before it starts what follows."""
        self._packs.update({g.pack.id: g for g in graphs if g.spec.tile.name not in homes})
        self._env = env

    def __call__(self, event: Event) -> None:
        if isinstance(event, Done | Failed):
            counted = self.bytes.setdefault(event.node_id, [0, 0])
            counted[0] += event.written
            counted[1] += event.downloaded
        if isinstance(event, Done):
            self.done[event.node_id] = event
            nodes = self._packs.get(event.node_id)
            if nodes is not None and event.hit:
                self._lay(nodes, event)
        elif isinstance(event, Failed):
            self.failed[event.node_id] = event
        if self.on_event is not None:
            self.on_event(event)

    def _lay(self, nodes: TileNodes, done: Done) -> None:
        assert self._env is not None
        spec = nodes.spec
        try:
            manifest = PackManifest.from_toml(done.ref.path.read_text(encoding="utf-8"))
            pack_dir = Path(spec.out_dir).expanduser().resolve() / pack_dir_name(spec.tile)
            if not pack_is_intact(pack_dir, manifest):
                _assemble_again(nodes, self._env, self, manifest)
                self.laid.add(done.node_id)
        except Exception:  # the end of the build lays it again, and says what stops it
            log.warning("%s could not be laid again when its pack was done", spec.tile.name,
                        exc_info=True)  # fmt: skip

    def outcome(self, role: str, node: Node) -> NodeOutcome:
        rule_name = f"{node.rule.name}@{node.rule.version}"
        written, downloaded = self.bytes.get(node.id, (0, 0))
        if node.id in self.done:
            d = self.done[node.id]
            return NodeOutcome(
                node.id,
                role,
                rule_name,
                d.key,
                "hit" if d.hit else "built",
                d.wall_s,
                written=written,
                downloaded=downloaded,
            )
        if node.id in self.failed:
            f = self.failed[node.id]
            status = "skipped" if f.cause is not None else "failed"
            return NodeOutcome(
                node.id,
                role,
                rule_name,
                None,
                status,
                0.0,
                f.error.to_dict(),
                f.cause,
                written=written,
                downloaded=downloaded,
            )
        return NodeOutcome(node.id, role, rule_name, None, "pending")


def _resolved(name: str, ref: ArtifactRef | None) -> ResolvedInput:
    if ref is None:
        return ResolvedInput(name, None, None)
    return ResolvedInput(name, ref.digest, ref.path, ref.key)


def _verify_effects(
    nodes: TileNodes, env: BuildEnv, collector: _Collector
) -> tuple[list[str], bool]:
    """Redo the pack / install effects after a hit whose destination was tampered with, and put
    the tile's row in the library with the build its folder holds. A folder laid again before its
    install (:meth:`_Collector.watch`) is said repaired too."""
    repaired: list[str] = []
    spec = nodes.spec
    pack_done = collector.done.get(nodes.pack.id)
    if pack_done is None:
        return repaired, False
    out_root = Path(spec.out_dir).expanduser().resolve()
    pack_dir = out_root / pack_dir_name(spec.tile)
    manifest = PackManifest.from_toml(pack_done.ref.path.read_text(encoding="utf-8"))
    laid = nodes.pack.id in collector.laid
    if not pack_is_intact(pack_dir, manifest):
        _assemble_again(nodes, env, collector, manifest)
        laid = True
    if laid:
        repaired.append("pack")
    installed = False
    if nodes.install is not None and nodes.install.id in collector.done:
        receipt = json.loads(collector.done[nodes.install.id].ref.path.read_text(encoding="utf-8"))
        if not install_is_intact(receipt):
            assert spec.custom_scenery is not None
            install_receipt(
                pack_dir,
                Path(spec.custom_scenery).expanduser(),
                tile=spec.tile,
                link=spec.link,
                library_path=env.library_path,
            )
            repaired.append("install")
        installed = True
    _remember_the_tile(spec, pack_dir, manifest, env)
    return repaired, installed


def _assemble_again(
    nodes: TileNodes, env: BuildEnv, collector: _Collector, manifest: PackManifest
) -> None:
    """The pack written again in the workshop from the artefacts of the build, after a hit whose
    folder was tampered with or taken away (filed elsewhere), with the build's own manifest, as its
    pack step wrote it.

    Assembling walks the store's provenance for the artefacts upstream of the DSF, which may lead
    by now to another artefact of the same content: a neighbour built since changes the masks'
    recipe (their ``nb_*`` inputs), not their bytes. The folder then named other keys than the
    build's receipt and the Library's row: the tile could never be filed, being taken for another
    build, and each build of it assembled it again (found on the owner's tiles, 2026-10-06)."""
    spec = nodes.spec
    refs = {r: collector.done[n.id].ref for r, n in nodes.by_role.items() if n.id in collector.done}
    params = cast(PackParams, nodes.pack.params)
    assemble_pack(
        env.store,
        Path(spec.out_dir).expanduser().resolve(),
        spec.tile,
        provider=spec.provider,
        zl=spec.zl,
        dsf=_resolved("dsf", refs["dsf"]),
        textures=_resolved("textures", refs.get("textures")),
        overlay=_resolved("overlay", refs.get("overlay")),
        night=_resolved("night", refs.get("night")),
        night_lum=params.night_lum,
        link=spec.link,
        tile_cfg=params.tile_cfg,
        photo={
            "brightness": params.photo_brightness,
            "contrast": params.photo_contrast,
            "saturation": params.photo_saturation,
        },
        # the facts of the pack it replaces: a repair puts back what was, it decides nothing
        built=manifest.built or None,
        decal=params.decal,
        decal_on_sea=params.decal_on_sea,
        roughness=params.roughness,
    )
    pack_dir = Path(spec.out_dir).expanduser().resolve() / pack_dir_name(spec.tile)
    write_manifest(pack_dir, spec.tile, manifest)


# -- a tile filed elsewhere, built again (the atelier, step 4) -----------------------------------

PUT_BACK_ROLE = "put_back"
"""The role of the step that puts a tile filed elsewhere back in its folder; the page shows it in
the Installation cell, where its words and how far it is go."""


def _homes(
    specs: Sequence[BuildSpec], env: BuildEnv
) -> tuple[dict[str, Path], dict[str, list[Path]], dict[str, OsxpError]]:
    """For each tile, where it is filed outside the workshop (:func:`filing.tile_home`); the
    folders of it gone from a disk that is here, for its rows to follow it to the workshop; and
    the tiles whose folder is on a disk away, which are not built (``SYS_TILE_DISK_ABSENT``). A
    Library that cannot be read leaves the tile to the workshop, as before."""
    homes: dict[str, Path] = {}
    gone: dict[str, list[Path]] = {}
    away: dict[str, OsxpError] = {}
    for spec in specs:
        name = spec.tile.name
        try:
            home, gone[name] = tile_home(
                spec.tile,
                atelier=Path(spec.out_dir).expanduser().resolve(),
                custom_scenery=spec.custom_scenery,
                library_path=env.library_path,
            )
        except Exception:  # the build is not lost over the Library
            log.warning("cannot read where %s is filed: built in the workshop", name, exc_info=True)
            continue
        if home is None:
            continue
        if disk_absent(home):
            away[name] = OsxpError(
                "SYS_TILE_DISK_ABSENT", context={"tile": name, "folder": str(home)}
            )
        else:
            homes[name] = home
    return homes, gone, away


PUT_BACK_BYTES_PER_S = 100e6
"""How fast a tile is copied, then read back, on another disk, for the job's time left: a common
disk's pace. The step's own bar moves by the bytes."""


def _put_back_id(spec: BuildSpec) -> str:
    """The node id of the step that puts a tile filed elsewhere back in its folder."""
    return f"{spec.tile.name}/{spec.level}/{PUT_BACK_ROLE}"


def _put_back_rows(
    specs: Sequence[BuildSpec], homes: Mapping[str, Path]
) -> tuple[tuple[tuple[str, NodeKind, str], ...], tuple[tuple[str, float], ...]]:
    """The put back steps of the tiles filed elsewhere, declared to the page with the build's
    nodes, and the seconds each should take: its folder's bytes copied then read back on another
    disk, a moment on the workshop's. Declared, a tile is in the build until it is back in its
    folder, and the job's bar and time left count its copy, which weighed a second (a review,
    2026-10-05)."""
    rows: list[tuple[str, NodeKind, str]] = []
    seconds: list[tuple[str, float]] = []
    for spec in specs:
        home = homes.get(spec.tile.name)
        if home is None:
            continue
        node_id = _put_back_id(spec)
        rows.append((node_id, "io", PUT_BACK_ROLE))
        took = 1.0
        if not same_disk(Path(spec.out_dir).expanduser().resolve(), home.parent):
            with contextlib.suppress(OSError):
                took = max(took, 2 * pack_bytes(home) / PUT_BACK_BYTES_PER_S)
        seconds.append((node_id, round(took, 1)))
    return tuple(rows), tuple(seconds)


def _put_back_tile(
    nodes: TileNodes,
    env: BuildEnv,
    collector: _Collector,
    home: Path,
    *,
    install: bool,
    on_event: Callable[[BuildEvent], None] | None,
    stopped: list[bool],
) -> tuple[list[str], bool, NodeOutcome | None]:
    """The new version of a tile filed elsewhere put in its folder (the atelier, step 4): nothing
    to copy when that folder holds this very build already, its roads with it (when only its roads
    are gone, they come back from the store); else the pack, written again in the workshop if a hit
    found it gone, put back (:func:`filing.put_back`), then settled (:func:`_settle_put_back`).
    How far it is goes to the page as the progress of the step :data:`PUT_BACK_ROLE`; a Stop of the
    job (its callback raises ``CancelRequested``) stops it before its next file, and the tiles
    after it are not put back either. Whatever fails, the old version is where it was and the new
    one waits in the workshop, its roads parked in it, not drawn twice. Returns what was repaired,
    whether the tile is in X-Plane, and the step's failure."""
    spec = nodes.spec
    node_id = _put_back_id(spec)
    pack_done = collector.done[nodes.pack.id]
    manifest = PackManifest.from_toml(pack_done.ref.path.read_text(encoding="utf-8"))
    here = Path(spec.out_dir).expanduser().resolve() / pack_dir_name(spec.tile)
    t0 = time.perf_counter()
    repaired: list[str] = []

    def emit(event: BuildEvent) -> None:
        if on_event is None:
            return
        try:
            on_event(event)
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException:  # the job's Stop: CancelRequested, raised once the event is told
            stopped[0] = True

    def heard(phase: str, done: int, total: int) -> None:
        share = done / total if total else 1.0
        emit(
            Progress(
                node_id,
                0.5 * share + (0.5 if phase == "check" else 0.0),
                f"putting back: {phase} {done} of {total} bytes",
            )
        )

    def failed(err: OsxpError) -> tuple[list[str], bool, NodeOutcome]:
        with contextlib.suppress(OSError):
            park_roads(here, spec.tile)  # not drawn from the workshop while the old ones are
        emit(Failed(node_id, err))
        rule = f"{PUT_BACK_ROLE}@1"
        outcome = NodeOutcome(node_id, PUT_BACK_ROLE, rule, None, "failed", 0.0, err.to_dict())
        return repaired, False, outcome

    def cancelled() -> tuple[list[str], bool, NodeOutcome]:
        return failed(OsxpError("SYS_CANCELLED", context={"tile": spec.tile.name}))

    if stopped[0]:
        return cancelled()
    emit(Started(node_id, "io", pack_done.key))
    if stopped[0]:
        return cancelled()
    same = False
    left: str | None = None
    try:
        same = pack_is_intact(home, manifest, with_overlay=False)
        if not same and lays_the_same(home, manifest):
            # the very files, only their manifest apart (a neighbour built or freed since gives
            # the masks another key for the same bytes): it is written there, nothing is copied.
            # The whole tile was copied again, and refused while X-Plane ran (2026-10-06)
            write_manifest(home, spec.tile, manifest)
            same = True
        if same and not _roads_with(home, spec.tile, manifest):
            # its roads gone, found again without them: "build it again" brings them back
            _roads_back(nodes, collector, home, spec.tile)
            repaired.append("roads")
        elif not same:
            if not pack_is_intact(here, manifest, with_overlay=False):
                _assemble_again(nodes, env, collector, manifest)
                repaired.append("pack")
            left = put_back(
                here,
                home,
                tile=spec.tile,
                overlay=bool(manifest.files.get("overlay")),
                progress=heard,
                stop=lambda: stopped[0],
            )["left"]
        installed = _settle_put_back(spec, env, home, here, manifest, install=install)
    except FilingStoppedError:
        return cancelled()
    except Exception as exc:  # every failure reaches the page, the old version where it was
        return failed(wrap(exc))
    if left is not None and os.path.lexists(left):
        # a file another program holds kept the old version, GBs that nothing lists: said where
        message = f"putting back: the old version stays in {left}, a file there held by another"
        emit(Progress(node_id, 1.0, message + " program: delete that folder"))
    hit = same and not repaired
    emit(Done(node_id, pack_done.key, hit, time.perf_counter() - t0, pack_done.ref))
    return repaired, installed, None


def _roads_with(home: Path, tile: TileRef, manifest: PackManifest) -> bool:
    """Whether the roads and forests of the build in ``home`` are with it, when it has any."""
    return not manifest.files.get("overlay") or _own_overlay(home, tile) is not None


def _roads_back(nodes: TileNodes, collector: _Collector, home: Path, tile: TileRef) -> None:
    """The overlay DSF of the build, from the store, parked in ``home``: its install puts it
    where X-Plane draws it."""
    done = None if nodes.overlay is None else collector.done.get(nodes.overlay.id)
    if done is None:
        return
    part = home / (PARKED_OVERLAY + ".part")
    shutil.copyfile(done.ref.path, part)
    os.replace(part, home / PARKED_OVERLAY)


def _settle_put_back(
    spec: BuildSpec,
    env: BuildEnv,
    home: Path,
    here: Path,
    manifest: PackManifest,
    *,
    install: bool,
) -> bool:
    """A tile filed elsewhere, its folder holding the new build: the workshop keeps nothing of it
    (a copy there, the one built or an older one it listed, goes, and roads of it left beside it;
    the cache keeps its images), what a put back cut short left beside its folder goes, and the
    Library lists it once, in its folder, as this build. The X-Plane of Settings that shows it is
    given its install again, its line kept, which puts its roads beside it; while that X-Plane
    runs, its link leads there already and nothing of it changes. One that does not show it gets
    it only when the build was asked to install. Returns whether that X-Plane shows it."""
    tile = spec.tile
    if os.path.lexists(here) and os.path.realpath(here) != os.path.realpath(home):
        with contextlib.suppress(OSError):
            _delete_pack_dir(here)
    overlay_dsf_path(here.parent, tile).unlink(missing_ok=True)  # X-Plane would draw it twice
    for leftover in (
        home.with_name(home.name + OLD_SUFFIX),
        home.with_name(home.name + PART_SUFFIX),
    ):
        if leftover.is_dir():
            with contextlib.suppress(OSError):
                shutil.rmtree(leftover)  # its folder is whole: a copy cut short, an old version
    with contextlib.suppress(Exception), Library(env.library_path) as lib:
        lib.forget(tile, kind="ortho", path=here)
        lib.forget(tile, kind="overlay", path=here.parent / OVERLAY_PACK)
    cs = None if spec.custom_scenery is None else Path(spec.custom_scenery).expanduser()
    shown = cs is not None and links_to(cs / pack_dir_name(tile), home)
    if shown and install_packs.xplane_running():
        # roads brought back go beside it, where its overlays pack is linked already: a file
        # moved, no link or line of X-Plane changed while it runs
        with contextlib.suppress(OSError):
            _unpark_overlay(home, tile)
        _remember_the_tile(spec, home, manifest, env)
        return True
    if cs is not None and (shown or install):
        install_receipt(
            home, cs, tile=tile, link=spec.link, library_path=env.library_path, reenable=not shown
        )
        return True
    _remember_the_tile(spec, home, manifest, env)
    return False


def _clouds_again(
    spec: BuildSpec, pack_dir: Path, progress: Callable[[int, int], None] | None = None
) -> None:
    """The clouds replaced in the tile laid again in the textures its build placed, where those
    are the ones they were chosen on, ``progress`` told how many textures of
    how many are. The clouds are no part of the build: nothing of them fails it."""
    try:
        from orthostudio.clouds.laying import lay_again

        lay_again(spec.tile, pack_dir, custom_scenery=spec.custom_scenery, progress=progress)
    except Exception:
        log.warning("%s: its replaced clouds were not laid again", spec.tile.name, exc_info=True)


def clouds_again_message(done: int, total: int) -> str:
    """The line of the step that finishes a tile while its clouds are laid again, as Works reads
    it (``app.js`` ``nodeWords``)."""
    return f"laying its clouds again: {done} of {total} textures"


def _clouds_before_done(
    on_event: Callable[[BuildEvent], None] | None,
    graphs: Iterable[TileNodes],
    homes: Mapping[str, Path],
) -> Callable[[BuildEvent], None]:
    """``on_event`` told every event, each tile's clouds laid again in its folder
    (:func:`_clouds_again`) just before the event that says the build finished it: its target's,
    or its put back's for a tile filed elsewhere. A tile the build has finished is one whose
    folder X-Plane may show, and others may read: it shows its clouds from then. Meanwhile that
    step says so, as any step says what it does (its tooltip in Works): its bar full, it stayed
    seconds without a word (a user, 2026-11-07)."""
    finishing: dict[str, tuple[BuildSpec, Path]] = {}
    for g in graphs:
        name = g.spec.tile.name
        if name in homes:
            finishing[_put_back_id(g.spec)] = (g.spec, homes[name])
        else:
            out_root = Path(g.spec.out_dir).expanduser().resolve()
            finishing[g.target.id] = (g.spec, out_root / pack_dir_name(g.spec.tile))

    def told(event: BuildEvent) -> None:
        if isinstance(event, Done) and event.node_id in finishing:
            node = event.node_id

            def said(done: int, total: int) -> None:
                if total and on_event is not None:
                    on_event(Progress(node, 1.0, clouds_again_message(done, total)))

            _clouds_again(*finishing[node], said)
        if on_event is not None:
            on_event(event)

    return told


def _let_go(
    tile: TileRef, folders: Sequence[Path], env: BuildEnv, custom_scenery: Path | None
) -> None:
    """The rows of the tile's folders gone from a disk that is here: built again in the workshop,
    the tile is there now, and its row with it (the atelier, step 4). The roads such a folder
    left beside it go too (:func:`let_go_of_roads`). While X-Plane runs, it may be reading them,
    and nothing of it changes, as a tile is not deleted then: its rows stay, for the next build
    after X-Plane is closed to let go of all of it."""
    if not folders:
        return
    if install_packs.xplane_running():
        log.info("X-Plane is running: what %s left beside %s goes at its next build", tile.name,
                 ", ".join(str(f) for f in folders))  # fmt: skip
        return
    cs = None if custom_scenery is None else Path(custom_scenery).expanduser()
    out: list[Path] = []
    for folder in folders:
        try:
            let_go_of_roads(folder, tile, cs)
        except OSError:  # its rows stay too, for the next build to try again
            log.warning("the roads %s left beside %s stay", tile.name, folder, exc_info=True)
        else:
            out.append(folder)
    with contextlib.suppress(Exception), Library(env.library_path) as lib:
        for folder in out:
            lib.forget(tile, kind="ortho", path=folder)
            if not overlay_dsf_path(folder.parent, tile).is_file():
                lib.forget(tile, kind="overlay", path=folder.parent / OVERLAY_PACK)


def _what_the_source_answered(missing: Sequence[Any]) -> list[str]:
    """What came back for the chunks of the textures that could not be built, commonest first.

    The tile's failure named ``IMG_TILE_MISSING`` and the textures, and nothing said what the
    server had answered: a user whose source served two textures and then refused four thousand
    chunks in eight seconds read that, a traceback, and had to find the textures report on his
    disk to learn the rest (2026-09-24). The reason and the status are what tells a caller being
    blocked from an address that is wrong.
    """
    seen: Counter[str] = Counter()
    for outcome in missing:
        context = (outcome.error or {}).get("context") or {}
        for failure in context.get("failures") or []:
            reason = str(failure.get("code") or "?")
            status = failure.get("status")
            seen[f"{reason} {status}" if status else reason] += 1
    return [f"{name} x{n}" if n > 1 else name for name, n in seen.most_common(4)]


def _remember_the_tile(
    spec: BuildSpec, pack_dir: Path, manifest: PackManifest, env: BuildEnv
) -> None:
    """Put a tile into the library with the build its folder holds, installed or not.

    Only ``install_receipt`` ever wrote a row, so a user who built without installing saw "No
    tile. Build one, or import your Ortho4XP tiles" on the same screen as "Data used by your 3
    tile(s) -- 4.09 GB", with nothing offering to install them and nothing saying where they
    were (found in review, 2026-09-23).

    Here rather than in the pack rule, because the rule is cached: a tile whose pack was already
    in the store would never have been recorded. The install rule is cached too: a tile built
    with its airports sharp, then without, then sharp again found its third build whole in the
    cache, the install step did not run, and its row kept the second build's keys; the Library
    then took the tile's own folder for another build, File elsewhere asked to build it again,
    and building it again changed nothing (the owner's +44+009, 2026-10-06; the row was so since
    0.1.0, read by nothing before the atelier). ``keep_built_by`` so that a tile imported from
    Ortho4XP and rebuilt here does not lose what it is.
    """
    # a build is not lost over its library row
    with contextlib.suppress(Exception), Library(env.library_path) as lib:
        lib.register(
            spec.tile,
            manifest.provider,
            manifest.zl,
            pack_dir,
            "osxp",
            manifest.keys,
            keep_built_by=True,
        )


def _learn_texture_cost(scheduler: Scheduler, graphs: Sequence[TileNodes], col: _Collector) -> None:
    for g in graphs:
        d = col.done.get(g.textures.id)
        if d is None or d.hit or d.wall_s <= 0:
            continue
        try:
            manifest = json.loads((d.ref.path / "manifest.json").read_text(encoding="utf-8"))
            n = len(manifest.get("textures", []))
        except (OSError, ValueError):
            continue
        if n <= 0:
            continue
        per = d.wall_s / n
        entry = scheduler.costs.entry(PER_TEXTURE_COST)
        if entry is None:
            scheduler.costs.set(PER_TEXTURE_COST, per)
        else:
            scheduler.costs.set(PER_TEXTURE_COST, 0.3 * per + 0.7 * entry.ewma, entry.n + 1)
    scheduler.costs.flush()


def _prefer_own_root_cause(outcomes: list[NodeOutcome], tile: TileRef) -> None:
    """A skipped node blamed on another tile's failure while its own tile also failed a stage
    upstream: report the tile's own root (the scheduler keeps the first upstream that fell,
    whatever its tile), so the user is not sent to the wrong tile."""
    prefix = tile.name + "/"
    own_roots = [o.id for o in outcomes if o.status == "failed" and o.cause is None]
    if not own_roots:
        return
    for o in outcomes:
        if o.cause is not None and not o.cause.startswith(prefix):
            o.cause = own_roots[0]
            if o.error is not None:
                context = {**o.error.get("context", {}), "root": own_roots[0]}
                o.error = {**o.error, "context": context}


def _foreign_cause(cause: str | None, tile: TileRef, failed_tiles: set[TileRef]) -> bool:
    """True when ``cause`` (a node id) belongs to another tile of ``failed_tiles``."""
    if cause is None:
        return False
    owner = cause.split("/", 1)[0]
    return owner != tile.name and any(t.name == owner for t in failed_tiles)


def build_tiles(
    specs: Sequence[BuildSpec],
    *,
    on_event: Callable[[BuildEvent], None] | None = None,
    cpu_workers: int | None = None,
    cpu_in_threads: bool = False,
    env: BuildEnv | None = None,
    handle_sigint: bool = True,
) -> BuildReport:
    """Build (and optionally install) every spec with one scheduler."""
    t0 = time.perf_counter()
    env = env if env is not None else BuildEnv.create(specs)
    store = env.store
    # What a build interrupted by a power cut left torn is dropped before anything reuses it
    # (graph/store.py DEFERRED_RULES): after a build that ended normally, next to nothing to check.
    recovered = store.recover(on_progress=_check_progress(on_event))
    if recovered.dropped:
        log.warning(
            "%d artefacts of an interrupted build were not whole on disk and are built again",
            len(recovered.dropped),
        )
    # A tile filed elsewhere is built in the workshop, beside the cache, then put back in its
    # folder (the atelier, step 4): never installed from the workshop, whose copy would take
    # X-Plane's link and line away from it. One whose folder is on a disk away is not built.
    homes, gone, away = _homes(specs, env)
    asked_install = {s.tile.name: s.install for s in specs}
    every_spec = [
        dataclasses.replace(s, install=False) if s.tile.name in homes else s for s in specs
    ]
    specs = [s for s in every_spec if s.tile.name not in away]
    if on_event is not None:
        for s in every_spec:
            if s.tile.name in away:
                on_event(Failed(_put_back_id(s), away[s.tile.name]))
    # Validate the stage options *before* anything is downloaded or written (finding V1).
    choices = stage_choices(specs)
    # The OSM downloads are nodes of the graph, on a lane of their own: each tile goes
    # on as soon as its own layers are in, where every tile of a batch used to wait for the
    # downloads of all of them (a phase 0 of its own, 4 min for ten tiles on 2026-09-14).
    osm, _todo = osm_plan(specs, env)
    osm_refs = osm_artefact_refs(osm)
    # A tile whose OSM layers cannot be had is reported as failed, not raised: the others of the
    # batch still build (review 2, robustness). One whose graph downloads them fails there.
    no_osm: dict[int, OsxpError] = {}
    for spec in specs:
        if spec.osm_fetch and spec.tile not in osm_refs:
            continue
        try:
            _vectors_osm_input(spec, spec.tile_config(), osm_refs.get(spec.tile))
        except OsxpError as exc:
            no_osm[id(spec)] = exc
    runnable = [s for s in specs if id(s) not in no_osm]
    choices = [c for s, c in zip(specs, choices, strict=True) if id(s) not in no_osm]
    _emit_phase(on_event, Phase("build"))
    scheduler = make_scheduler(store, env, cpu_workers=cpu_workers, cpu_in_threads=cpu_in_threads)
    graphs = declare(
        runnable, scheduler, env, osm_artefacts=osm_refs, choices=choices, fetch_osm=True
    )
    put_rows, put_seconds = _put_back_rows(specs, homes)
    _emit_phase(
        on_event,
        Phase(
            "build",
            nodes=_declared(scheduler) + put_rows,
            reused=_reused_osm_rows(osm),
            learned=_learned(scheduler) + put_seconds,
        ),
    )
    targets = [g.target.id for g in graphs]
    told = _clouds_before_done(on_event, graphs, homes)
    collector = _Collector(told)
    collector.watch(graphs, env, homes)

    async def main() -> dict[str, ArtifactRef]:
        loop = asyncio.get_running_loop()
        task = asyncio.current_task()
        installed = False

        def on_sigint() -> None:
            if not scheduler.cancelled:
                scheduler.cancel()
            elif task is not None:
                task.cancel()

        previous: Any = None
        if handle_sigint:
            with contextlib.suppress(NotImplementedError, RuntimeError, ValueError, AttributeError):
                loop.add_signal_handler(signal.SIGINT, on_sigint)
                installed = True
            if not installed:
                # No loop signal handler (Windows): a plain handler that asks the scheduler
                # to stop (thread-safe) instead of a KeyboardInterrupt that would leave the
                # running subprocess stages alive until _stop_pools waits for them.
                with contextlib.suppress(ValueError, OSError, AttributeError):
                    previous = signal.signal(signal.SIGINT, lambda *_: on_sigint())
        try:
            return await scheduler.run(targets, on_event=collector)
        finally:
            if installed:
                loop.remove_signal_handler(signal.SIGINT)
            if previous is not None:
                with contextlib.suppress(ValueError, OSError):
                    signal.signal(signal.SIGINT, previous)

    cancelled = False
    try:
        if graphs:
            asyncio.run(main())
    except asyncio.CancelledError:
        cancelled = True
    cancelled = cancelled or scheduler.cancelled
    _learn_texture_cost(scheduler, graphs, collector)
    for g in graphs:
        if g.osm is not None and g.spec.tile not in osm:
            osm[g.spec.tile] = _osm_outcome(g.spec.tile, g.osm, collector)
    osm_refs = osm_artefact_refs(osm)

    # Second pass: a tile whose masks were skipped only because a *neighbour* of the batch
    # failed its own stage is built again with that neighbour treated as absent.
    if not cancelled:
        failed_tiles = {
            g.spec.tile
            for g in graphs
            if any(
                n is not None and n.id in collector.failed and collector.failed[n.id].cause is None
                for n in (g.osm, g.vectors, g.mesh)
            )
        }
        retry = [
            g
            for g in graphs
            if g.spec.tile not in failed_tiles
            and g.masks.id in collector.failed
            and _foreign_cause(collector.failed[g.masks.id].cause, g.spec.tile, failed_tiles)
        ]
        if retry:
            log.info("second pass without the failed neighbours %s", sorted(failed_tiles))
            for g in retry:
                for node in g.all():
                    collector.failed.pop(node.id, None)
            scheduler2 = make_scheduler(
                store, env, cpu_workers=cpu_workers, cpu_in_threads=cpu_in_threads
            )
            by_id = {id(g.spec): c for g, c in zip(graphs, choices, strict=False)}
            redone = declare(
                [g.spec for g in retry],
                scheduler2,
                env,
                unavailable=failed_tiles,
                osm_artefacts=osm_refs,
                choices=[by_id[id(g.spec)] for g in retry],
            )
            by_spec = {id(g.spec): new for g, new in zip(retry, redone, strict=True)}
            graphs = [by_spec.get(id(g.spec), g) for g in graphs]
            collector.watch(redone, env, homes)
            _emit_phase(
                on_event,
                Phase(
                    "build",
                    nodes=_declared(scheduler2) + put_rows,
                    learned=_learned(scheduler2) + put_seconds,
                ),
            )
            try:
                asyncio.run(scheduler2.run([g.target.id for g in redone], on_event=collector))
            except asyncio.CancelledError:
                cancelled = True
            cancelled = cancelled or scheduler2.cancelled
            _learn_texture_cost(scheduler2, redone, collector)

    # whatever the passes committed after the last pack, cancelled or failed, reaches the disk
    store.make_durable()
    by_spec_graph = {id(g.spec): g for g in graphs}
    tiles: list[TileOutcome] = []
    built = hits = failed = 0
    stopped = [cancelled]  # a Stop asked while tiles are put back stops the ones after too
    put_failed = 0
    for spec in every_spec:
        name = spec.tile.name
        if name in away:
            node = _put_back_id(spec)
            tiles.append(_unbuilt_tile(spec, away[name], None, node=node, role=PUT_BACK_ROLE))
            continue
        if id(spec) in no_osm:
            tiles.append(_unbuilt_tile(spec, no_osm[id(spec)], osm.get(spec.tile)))
            continue
        g = by_spec_graph[id(spec)]
        outcomes = [collector.outcome(role, node) for role, node in g.by_role.items()]
        _prefer_own_root_cause(outcomes, g.spec.tile)
        repaired: list[str] = []
        installed = False
        home = homes.get(name)
        if g.pack.id in collector.done and home is not None:
            repaired, installed, put = _put_back_tile(
                g,
                env,
                collector,
                home,
                install=asked_install[name],
                on_event=told,
                stopped=stopped,
            )
            if put is not None:
                outcomes.append(put)
                if (put.error or {}).get("code") != "SYS_CANCELLED":
                    put_failed += 1
        elif g.pack.id in collector.done:
            try:
                repaired, installed = _verify_effects(g, env, collector)
            except OsxpError as exc:
                outcomes.append(
                    NodeOutcome(
                        g.pack.id + "/repair", "repair", "-", None, "failed", 0.0, exc.to_dict()
                    )
                )
            else:
                _let_go(spec.tile, gone.get(name, []), env, spec.custom_scenery)
        ok = g.target.id in collector.done and not any(o.status == "failed" for o in outcomes)
        out_root = Path(g.spec.out_dir).expanduser().resolve()
        pack_dir = out_root / pack_dir_name(g.spec.tile) if home is None or not ok else home
        overlay_path = out_root / OVERLAY_PACK / g.spec.tile.dsf_relpath
        tiles.append(
            TileOutcome(
                tile=g.spec.tile.name,
                provider=g.spec.provider,
                zl=g.spec.zl,
                ok=ok,
                pack_dir=str(pack_dir) if g.pack.id in collector.done else None,
                overlay_dsf=str(overlay_path) if overlay_path.is_file() and g.overlay else None,
                installed=installed,
                nodes=outcomes,
                repaired=repaired,
                stages=g.stages.to_dict(),
                osm=_osm_report(osm.get(g.spec.tile)),
                patches=patch_names(g.spec.patches_dir, g.spec.tile),
            )
        )
    for d in collector.done.values():
        if d.hit:
            hits += 1
        else:
            built += 1
    failed = len(collector.failed) + len(no_osm) + len(away) + put_failed
    return BuildReport(
        tiles=tiles,
        elapsed_s=time.perf_counter() - t0,
        built=built,
        hits=hits,
        failed=failed,
        cancelled=cancelled or stopped[0],
        store_root=str(env.store_root),
        out_dir=str(Path(every_spec[0].out_dir).expanduser().resolve()),
    )


def _unbuilt_tile(
    spec: BuildSpec,
    error: OsxpError,
    osm: OsmOutcome | None,
    *,
    node: str | None = None,
    role: str = "osm",
) -> TileOutcome:
    """The outcome of a tile left out of the graph: its OSM layers could not be had, or the folder
    it is filed in is on a disk away (``node`` and ``role`` the put back's)."""
    rule = OSM_RULE.name if role == "osm" else f"{role}@1"
    outcome = NodeOutcome(
        node or f"{spec.tile.name}/osm", role, rule, None, "failed", 0.0, error.to_dict()
    )
    return TileOutcome(
        tile=spec.tile.name,
        provider=spec.provider,
        zl=spec.zl,
        ok=False,
        pack_dir=None,
        overlay_dsf=None,
        installed=False,
        nodes=[outcome],
        repaired=[],
        stages=StageChoice(dem=cast(Any, spec.dem)).to_dict(),
        osm=_osm_report(osm),
    )


def _osm_report(outcome: OsmOutcome | None) -> dict[str, Any]:
    if outcome is None:
        return {}
    if outcome.artefact is not None:
        status = "hit" if outcome.hit else "built"
    elif outcome.error is not None:
        status = "failed"  # review 4: a failure used to be reported as a skip
    else:
        status = "skipped"
    out: dict[str, Any] = {
        "label": outcome.label,
        "wall_s": round(outcome.wall_s, 3),
        "status": status,
    }
    if outcome.skipped:
        out["skipped"] = outcome.skipped
    if outcome.error is not None:
        out["error"] = outcome.error.to_dict()
    return out


def build_tile(spec: BuildSpec, **kw: Any) -> BuildReport:
    """``build_tiles([spec])``."""
    return build_tiles([spec], **kw)
