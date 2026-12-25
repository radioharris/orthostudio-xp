# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Live's LiDAR terrain mesh region (``regions/z_lidar_mesh``): triangulated X-Plane 12 DSFs
built from installed ``LiDAR`` packs (``dem/redzikowski.py``) with Live's texture zoning.

Laid out identically to ``z_xplane_mesh`` (:mod:`orthostudio.live.xpsquares`) and Live's own
regions (``names.own_mesh``: each square's DSF under ``Earth nav data/``, its terrain list under
``terrain-lists/<square>.txt``, ``textures/water_transition.png``, and ``.osxp_marker.json``).
When ``z_lidar_mesh`` holds built squares, :func:`orthostudio.live.scenery.own_sources` places it
ahead of ``z_xplane_mesh`` and ``z_osxp_*``, so Live streams orthophotos onto the high-resolution
LiDAR mesh for those squares and falls back to the normal Live mesh everywhere else.
"""

from __future__ import annotations

import contextlib
import hashlib
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import numpy as np

from orthostudio.dem.dem import Dem
from orthostudio.dem.redzikowski import (
    Catalog,
    Tier,
    default_lidar_root,
    import_local_package,
    install_package,
    list_installed,
    load_catalog,
    merged_tile_path,
    remove_package,
)
from orthostudio.dem.sources import DownloadFn, EnsureOptions, default_elevation_dir, http_download
from orthostudio.dsf.encode import DsfBuild, build_dsf
from orthostudio.dsf.xp12 import Xp12Rasters, extract_xp12_rasters
from orthostudio.dsf.zones import AirportCover, listed_airport_covers
from orthostudio.errors import OsxpError
from orthostudio.mesh.build import DemSpec, MeshBuildOptions, build_mesh_native
from orthostudio.mesh.mesh_file import read_mesh_npz
from orthostudio.mesh.rule import triangle_binary
from orthostudio.model import TileRef
from orthostudio.vectors.assemble import AssemblyParams, VectorLayers, assemble_vectors

from .aoregions import regions_dir
from .meshstore import TERRAIN_LISTS, read_marker, recorded, write_marker
from .rings import MESH_ZOOM
from .xpmesh import live_params, write_square

__all__ = [
    "DETAIL_PRESETS",
    "MESH",
    "DetailPreset",
    "LidarJobSnapshot",
    "LidarManager",
    "LidarSquareBuilt",
    "build_lidar_square",
    "built_squares",
    "has_squares",
    "is_mesh",
    "mesh_dir",
    "prune_unbacked_squares",
    "remove_lidar_square",
    "resolve_detail",
    "write_lidar_square",
]

MESH = "z_lidar_mesh"
"""Folder name inside Live's ``regions/`` directory, beside ``z_xplane_mesh`` and ``z_osxp_*``."""

DetailPreset = Literal["balanced", "high", "ultra"]
DETAIL_PRESETS: dict[DetailPreset, tuple[float, float]] = {
    "balanced": (1.0, 4.0),
    "high": (0.5, 8.0),
    "ultra": (0.3, 12.0),
}
"""``(curvature_tol_m, limit_tris_millions)`` presets for LiDAR triangulation."""


def resolve_detail(
    preset: DetailPreset | None = None,
    curvature_tol: float | None = None,
    limit_tris: float | None = None,
) -> tuple[float, float]:
    """Resolve ``(curvature_tol, limit_tris)`` from an optional preset and explicit overrides."""
    base_tol, base_tris = (
        DETAIL_PRESETS.get(preset, (1.0, 4.0)) if preset is not None else (1.0, 4.0)
    )
    return (
        base_tol if curvature_tol is None else float(curvature_tol),
        base_tris if limit_tris is None else float(limit_tris),
    )


@dataclass(frozen=True, slots=True)
class LidarSquareBuilt:
    """Result of building and installing one Live-compatible LiDAR mesh square."""

    tile: TileRef
    dsf: Path
    terrain_list: Path
    triangles: int
    nodes: int
    elapsed_s: float


def mesh_dir(root: Path) -> Path:
    """Live's LiDAR mesh region folder under Live's root ``root``."""
    return regions_dir(root) / MESH


def is_mesh(source: Path) -> bool:
    """Whether ``source`` is Live's LiDAR mesh region."""
    return source.name == MESH


def built_squares(root: Path) -> dict[str, str]:
    """``{tile_name: stamp}`` of squares currently built in ``z_lidar_mesh``."""
    folder = mesh_dir(root)
    squares = recorded(read_marker(folder))
    return {sq: str(kinds.get("mesh", "")) for sq, kinds in squares.items() if "mesh" in kinds}


def has_squares(root: Path) -> bool:
    """True when ``z_lidar_mesh`` exists and holds at least one built square."""
    folder = mesh_dir(root)
    if not (folder / TERRAIN_LISTS).is_dir():
        return False
    return bool(built_squares(root))


def write_lidar_square(
    tile: TileRef,
    build: DsfBuild,
    root: Path,
    *,
    stamp: str = "",
) -> tuple[Path, Path]:
    """Write ``build`` into ``regions/z_lidar_mesh`` and record ``tile`` in its marker."""
    folder = mesh_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    dsf, terrain_list = write_square(tile, build, folder)
    marker = read_marker(folder)
    squares = marker.setdefault("squares", {})
    if not isinstance(squares, dict):
        squares = marker["squares"] = {}
    squares[tile.name] = {"mesh": stamp or str(int(time.time()))}
    write_marker(folder, marker)
    return dsf, terrain_list


def remove_lidar_square(tile: TileRef, root: Path) -> bool:
    """Remove ``tile``'s DSF, terrain list, and marker entry from ``regions/z_lidar_mesh``."""
    folder = mesh_dir(root)
    removed = False
    dsf = folder / tile.dsf_relpath
    if dsf.exists():
        dsf.unlink()
        removed = True
    tlist = folder / TERRAIN_LISTS / f"{tile.name}.txt"
    if tlist.exists():
        tlist.unlink()
        removed = True
    marker = read_marker(folder)
    squares = marker.get("squares")
    if isinstance(squares, dict) and tile.name in squares:
        del squares[tile.name]
        write_marker(folder, marker)
        removed = True
    return removed


def prune_unbacked_squares(root: Path, lidar_root: Path | None = None) -> list[str]:
    """Remove any built ``z_lidar_mesh`` squares whose merged LiDAR GeoTIFF is gone."""
    lroot = default_lidar_root() if lidar_root is None else lidar_root
    removed: list[str] = []
    for sq_name in list(built_squares(root)):
        tile = TileRef.parse(sq_name)
        if not merged_tile_path(lroot, tile).is_file():
            remove_lidar_square(tile, root)
            removed.append(sq_name)
    return removed


def _tile_stamp(tile_tif: Path, base_dem: str, curvature_tol: float, limit_tris: float) -> str:
    st = tile_tif.stat()
    raw = f"{st.st_size}:{st.st_mtime_ns}:{base_dem}:{curvature_tol}:{limit_tris}".encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def build_lidar_square(
    tile: TileRef,
    root: Path,
    *,
    lidar_root: Path | None = None,
    base_dem: str = "COP30",
    curvature_tol: float = 1.0,
    limit_tris: float = 4.0,
    global_scenery_dir: Path | None = None,
    xplane_dir: Path | None = None,
    elevation_dir: Path | None = None,
    cancel: threading.Event | None = None,
) -> LidarSquareBuilt:
    """Build one Live-compatible triangulated LiDAR DSF square into ``regions/z_lidar_mesh``.

    Composites the installed ``LiDAR`` GeoTIFF for ``tile`` onto ``base_dem`` (``COP30``,
    ``View``, or ``XP12``), triangulates with ``Triangle4XP``, encodes the DSF with Live's
    ``BI`` ZL16/ZL18 texture zoning (:func:`orthostudio.live.xpmesh.live_params`), and writes
    the square into ``regions/z_lidar_mesh``. No orthophotos are downloaded.
    """
    t0 = time.perf_counter()
    lroot = default_lidar_root() if lidar_root is None else lidar_root
    tile_tif = merged_tile_path(lroot, tile)
    if not tile_tif.is_file():
        raise OsxpError(
            "DEM_TILE_UNAVAILABLE",
            context={
                "cell": tile.name,
                "source": "LiDAR",
                "reason": f"no installed LiDAR GeoTIFF at {tile_tif}",
            },
        )

    opts = EnsureOptions(
        elevation_dir=elevation_dir if elevation_dir is not None else default_elevation_dir(),
        download=lambda url: http_download(url, cancel=cancel),
        cancel=cancel,
        global_scenery_dir=global_scenery_dir,
        lidar_root=lroot,
        lidar_auto_download=False,
    )
    dem = Dem.build(tile, opts, custom_dem=f"{base_dem};LiDAR")

    with tempfile.TemporaryDirectory(prefix=f"osxp-lidar-{tile.name}-") as tmp:
        tmp_path = Path(tmp)
        dem_dir = tmp_path / "dem"
        vec_dir = tmp_path / "vectors"
        mesh_out = tmp_path / "mesh"
        scratch = tmp_path / "scratch"
        dem.save(dem_dir, alt=True)

        assemble_vectors(
            VectorLayers(),
            tile,
            dem,
            AssemblyParams(mesh_zl=MESH_ZOOM, cancel=cancel),
            out_dir=vec_dir,
        )
        dem_spec = DemSpec.from_dir(dem_dir, tile)
        build_mesh_native(
            tile,
            vec_dir,
            dem_spec,
            MeshBuildOptions(curvature_tol=curvature_tol, limit_tris=limit_tris),
            triangle_binary(),
            scratch,
            out_dir=mesh_out,
            cancel=cancel,
            text=False,
        )
        mesh = read_mesh_npz(mesh_out / "mesh.npz")
        # Pure terrain PSLG (no OSM water layers): mark every triangle as land so the default
        # fallback seed does not turn inland mountains into ocean.
        mesh.tri_attr[:] = np.zeros_like(mesh.tri_attr)

        rasters: Xp12Rasters | None = None
        if global_scenery_dir is not None:
            with contextlib.suppress(OsxpError):
                rasters = extract_xp12_rasters(global_scenery_dir, tile)

        airports: tuple[AirportCover, ...] = ()
        if xplane_dir is not None:
            import sqlite3

            from orthostudio.airports import AirportIndex

            with contextlib.suppress(OSError, sqlite3.Error, ValueError):
                airports = tuple(listed_airport_covers(AirportIndex(xplane_dir), tile))

        build = build_dsf(
            tile,
            mesh,
            masks=None,
            params=live_params(),
            rasters=rasters,
            airports=airports,
        )

    stamp = _tile_stamp(tile_tif, base_dem, curvature_tol, limit_tris)
    dsf, terrain_list = write_lidar_square(tile, build, root, stamp=stamp)
    return LidarSquareBuilt(
        tile=tile,
        dsf=dsf,
        terrain_list=terrain_list,
        triangles=len(mesh.tris),
        nodes=len(mesh.vertices),
        elapsed_s=time.perf_counter() - t0,
    )


@dataclass(slots=True)
class LidarJobSnapshot:
    """State of the background LiDAR download/import/build task shown in the Live UI."""

    running: bool = False
    phase: str = "idle"
    package_id: str = ""
    done_bytes: int = 0
    total_bytes: int = 0
    detail: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "phase": self.phase,
            "package_id": self.package_id,
            "done_bytes": self.done_bytes,
            "total_bytes": self.total_bytes,
            "detail": self.detail,
            "error": self.error,
        }


class LidarManager:
    """Thread-safe controller for Live's LiDAR panel (catalog, install, import, build, remove)."""

    def __init__(
        self,
        live_root_fn: Callable[[], Path],
        *,
        lidar_root: Path | None = None,
        xplane_fn: Callable[[], Path | None] | None = None,
        download: DownloadFn | None = None,
        stream_download: Callable[[str, Path], None] | None = None,
        log: Callable[[str], None] = lambda _msg: None,
    ) -> None:
        self._live_root = live_root_fn
        self._lidar_root = lidar_root
        self._xplane = xplane_fn
        self._download = download
        self._stream_download = stream_download
        self._log = log
        self._lock = threading.Lock()
        self._job = LidarJobSnapshot()
        self._cancel: threading.Event | None = None

    def _lroot(self) -> Path:
        return self._lidar_root if self._lidar_root is not None else default_lidar_root()

    def _xp_dirs(self) -> tuple[Path | None, Path | None]:
        if self._xplane is None:
            return None, None
        xp = self._xplane()
        if xp is None:
            return None, None
        from orthostudio.install.xplane import global_scenery_dir

        return xp, global_scenery_dir(xp)

    def _update_job(self, **changes: Any) -> None:
        with self._lock:
            for k, v in changes.items():
                setattr(self._job, k, v)

    def job_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._job.to_dict()

    def _catalog(self, *, refresh: bool = False) -> Catalog:
        return load_catalog(self._lroot(), download=self._download, force_refresh=refresh)

    def status(
        self,
        *,
        include_catalog: bool = False,
        tier: Tier = "lo",
        query: str = "",
        refresh: bool = False,
    ) -> dict[str, Any]:
        """Installed packs, built Live squares, active job, and optionally filtered catalog."""
        lroot = self._lroot()
        live_dir = self._live_root()
        installed = list_installed(lroot)
        built = built_squares(live_dir)
        out: dict[str, Any] = {
            "installed": [
                {
                    **rec.to_dict(),
                    "built_tiles": [t for t in rec.tiles if t in built],
                }
                for rec in installed.values()
            ],
            "built_squares": built,
            "job": self.job_snapshot(),
        }
        if include_catalog:
            try:
                cat = self._catalog(refresh=refresh)
            except OsxpError as exc:
                out["catalog_error"] = exc.message or exc.code
                out["available"] = []
                return out
            q = query.strip().lower()
            items = cat.for_tier(tier)
            if q:
                items = [
                    p
                    for p in items
                    if q in p.id.lower()
                    or q in p.title.lower()
                    or any(q in c.lower() for c in p.countries)
                    or any(q in t.name.lower() for t in p.tiles)
                ]
            out["available"] = [
                {
                    "id": p.id,
                    "title": p.title,
                    "version": p.version,
                    "tier": p.tier,
                    "area_km2": p.area_km2,
                    "best_res_m": p.best_res_m,
                    "countries": list(p.countries),
                    "total_bytes": p.total_bytes,
                    "tiles": sorted(t.name for t in p.tiles),
                    "installed": p.id in installed,
                }
                for p in items[:100]
            ]
            out["available_total"] = len(items)
        return out

    def _start_worker(
        self, package_id: str, phase: str, target: Callable[[threading.Event], None]
    ) -> bool:
        with self._lock:
            if self._job.running:
                return False
            cancel = threading.Event()
            self._cancel = cancel
            self._job = LidarJobSnapshot(running=True, phase=phase, package_id=package_id)

        def run() -> None:
            try:
                target(cancel)
            except OsxpError as exc:
                if exc.code == "SYS_CANCELLED":
                    self._update_job(running=False, phase="cancelled", detail="Cancelled")
                else:
                    msg = exc.message or exc.code
                    self._update_job(running=False, phase="failed", error=msg)
                    self._log(f"LiDAR {package_id} failed: {msg}")
            except Exception as exc:
                self._update_job(running=False, phase="failed", error=str(exc))
                self._log(f"LiDAR {package_id} failed: {exc}")
            else:
                self._update_job(running=False, phase="done")

        threading.Thread(target=run, name=f"osxp-lidar-{package_id}", daemon=True).start()
        return True

    def cancel(self) -> None:
        with self._lock:
            if self._cancel is not None:
                self._cancel.set()

    def start_install(
        self,
        package_id: str,
        *,
        build_live: bool = True,
        base_dem: str = "COP30",
        preset: DetailPreset | None = None,
        curvature_tol: float | None = None,
        limit_tris: float | None = None,
    ) -> str | None:
        """Start downloading/converting ``package_id``. Returns error string or ``None``."""
        try:
            cat = self._catalog()
        except OsxpError as exc:
            return exc.message or exc.code
        pkg = cat.packages.get(package_id)
        if pkg is None:
            return f"unknown LiDAR package {package_id!r}"
        tol, tris = resolve_detail(preset, curvature_tol, limit_tris)

        def work(cancel: threading.Event) -> None:
            self._update_job(
                phase="downloading",
                total_bytes=pkg.total_bytes,
                detail=f"Downloading {pkg.title}…",
            )
            rec = install_package(
                pkg,
                self._lroot(),
                stream_download=self._stream_download,
                cancel=cancel,
                on_bytes=lambda done, exp: self._update_job(
                    done_bytes=done,
                    total_bytes=exp if exp else pkg.total_bytes,
                ),
            )
            self._log(f"LiDAR installed {rec.id} ({', '.join(rec.tiles)})")
            if build_live:
                self._build_tiles(rec.tiles, base_dem, tol, tris, cancel)

        if not self._start_worker(package_id, "downloading", work):
            return "busy"
        return None

    def start_import(
        self,
        path: Path,
        *,
        build_live: bool = True,
        base_dem: str = "COP30",
        preset: DetailPreset | None = None,
        curvature_tol: float | None = None,
        limit_tris: float | None = None,
    ) -> str | None:
        """Start importing a local MSFS 2024 LiDAR folder or ``.zip``. Returns error or None."""
        src = Path(path).expanduser()
        if not src.exists():
            return f"path not found: {src}"
        pid = src.name if src.is_dir() else src.stem
        tol, tris = resolve_detail(preset, curvature_tol, limit_tris)

        def work(cancel: threading.Event) -> None:
            self._update_job(phase="importing", detail=f"Converting {pid}…")
            rec = import_local_package(src, self._lroot())
            self._log(f"LiDAR imported {rec.id} ({', '.join(rec.tiles)})")
            if build_live:
                self._build_tiles(rec.tiles, base_dem, tol, tris, cancel)

        if not self._start_worker(pid, "importing", work):
            return "busy"
        return None

    def start_build(
        self,
        tile_name: str,
        *,
        base_dem: str = "COP30",
        preset: DetailPreset | None = None,
        curvature_tol: float | None = None,
        limit_tris: float | None = None,
    ) -> str | None:
        """Start building one Live LiDAR mesh square. Returns error string or ``None``."""
        try:
            tile = TileRef.parse(tile_name)
        except ValueError:
            return f"invalid tile {tile_name!r}"
        tol, tris = resolve_detail(preset, curvature_tol, limit_tris)

        def work(cancel: threading.Event) -> None:
            self._build_tiles((tile.name,), base_dem, tol, tris, cancel)

        if not self._start_worker(tile.name, "building", work):
            return "busy"
        return None

    def start_rebuild_package(
        self,
        package_id: str,
        *,
        base_dem: str = "COP30",
        preset: DetailPreset | None = None,
        curvature_tol: float | None = None,
        limit_tris: float | None = None,
    ) -> str | None:
        """Rebuild all Live mesh squares of an installed pack with the requested detail."""
        installed = list_installed(self._lroot())
        rec = installed.get(package_id)
        if rec is None:
            return f"LiDAR package {package_id!r} is not installed"
        tol, tris = resolve_detail(preset, curvature_tol, limit_tris)

        def work(cancel: threading.Event) -> None:
            self._build_tiles(rec.tiles, base_dem, tol, tris, cancel)

        if not self._start_worker(package_id, "building", work):
            return "busy"
        return None

    def _build_tiles(
        self,
        tile_names: tuple[str, ...],
        base_dem: str,
        curvature_tol: float,
        limit_tris: float,
        cancel: threading.Event,
    ) -> None:
        xp_dir, gs_dir = self._xp_dirs()
        live_dir = self._live_root()
        for idx, sq in enumerate(tile_names, start=1):
            if cancel.is_set():
                raise OsxpError("SYS_CANCELLED", context={"stage": "mesh"})
            self._update_job(
                phase="building",
                detail=f"Building Live mesh {sq} ({idx}/{len(tile_names)})…",
            )
            res = build_lidar_square(
                TileRef.parse(sq),
                live_dir,
                lidar_root=self._lroot(),
                base_dem=base_dem,
                curvature_tol=curvature_tol,
                limit_tris=limit_tris,
                global_scenery_dir=gs_dir,
                xplane_dir=xp_dir,
                cancel=cancel,
            )
            self._log(
                f"LiDAR built Live mesh {sq} ({res.triangles:,} tris in {res.elapsed_s:.1f}s)"
            )

    def remove(self, package_id: str) -> str | None:
        """Remove an installed pack and prune unbacked Live squares. Returns error or ``None``."""
        with self._lock:
            if self._job.running:
                return "busy"
        if not remove_package(package_id, self._lroot()):
            return f"LiDAR package {package_id!r} is not installed"
        pruned = prune_unbacked_squares(self._live_root(), self._lroot())
        self._log(
            f"LiDAR removed {package_id}" + (f" (pruned {', '.join(pruned)})" if pruned else "")
        )
        return None
