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
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from orthostudio.dem.dem import Dem
from orthostudio.dem.redzikowski import default_lidar_root, merged_tile_path
from orthostudio.dem.sources import EnsureOptions, default_elevation_dir, http_download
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
    "MESH",
    "LidarSquareBuilt",
    "build_lidar_square",
    "built_squares",
    "has_squares",
    "is_mesh",
    "mesh_dir",
    "prune_unbacked_squares",
    "remove_lidar_square",
    "write_lidar_square",
]

MESH = "z_lidar_mesh"
"""Folder name inside Live's ``regions/`` directory, beside ``z_xplane_mesh`` and ``z_osxp_*``."""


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
