# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Catalog, downloader, and local cache for ``redzikowski.com/msfs-map`` LiDAR terrain packs.

The site publishes free MSFS 2024 LiDAR terrain packages (derived from open national LiDAR surveys
such as IGN LiDAR HD, Valle d'Aosta, Piemonte, GUGiK, ČÚZK, etc.):

* ``GET /msfs-map/data-lite.geojson``: package metadata, footprints, resolutions, and tiers.
* ``GET /msfs-map/api/state``: available downloadable ``.zip`` files, versions, and sizes.
* ``GET /msfs-map/dl/<package_id>/<file_index>``: HTTP 302 redirect to a presigned R2 URL.

Each downloaded or locally imported package is decoded from its ``0x0065`` heightmap ``.bgl``
files (:mod:`orthostudio.dem.msfs_bgl`) into per-tile deflated MSL GeoTIFFs stored under
``<lidar_root>/packages/<package_id>/``, and tracked in ``<lidar_root>/installed.json``. When
multiple installed packages touch the same 1-degree square (for example Mont Blanc and Vanoise
both touching ``+45+006``), their per-package GeoTIFFs are merged into one combined tile file
so OrthoStudio XP's DEM pipeline sees every installed pack for that square without overlap loss.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import numpy as np
from shapely.geometry import box as shapely_box
from shapely.geometry import shape as shapely_shape

from orthostudio.dem.cog import write_geotiff
from orthostudio.dem.msfs_bgl import (
    DEFAULT_POSTS_PER_DEGREE,
    HeightmapPatch,
    parse_package_dir,
    parse_package_zip,
    recommended_posts_per_degree,
    write_package_geotiffs,
)
from orthostudio.dem.raster import NODATA, read_elevation_from_file
from orthostudio.dem.sources import (
    BytesFn,
    Download,
    DownloadFn,
    hem_latlon,
    http_download,
)
from orthostudio.errors import OsxpError
from orthostudio.fsutil import atomic_write_text
from orthostudio.model import TileRef

__all__ = [
    "BASE_URL",
    "CATALOG_TTL_S",
    "CATALOG_URL",
    "STATE_URL",
    "Catalog",
    "InstalledPackage",
    "LidarPackage",
    "PackageFile",
    "StreamDownloadFn",
    "Tier",
    "default_lidar_root",
    "import_local_package",
    "install_package",
    "list_installed",
    "load_catalog",
    "merged_tile_path",
    "parse_catalog",
    "remove_package",
    "stream_download_to_file",
]

BASE_URL = "https://redzikowski.com/msfs-map"
CATALOG_URL = f"{BASE_URL}/data-lite.geojson"
STATE_URL = f"{BASE_URL}/api/state"
CATALOG_TTL_S = 24 * 3600.0
CATALOG_FORMAT = "osxp-redzikowski-catalog-1"
INSTALLED_FORMAT = "osxp-redzikowski-installed-1"

Tier = Literal["lo", "hi"]
StreamDownloadFn = Callable[[str, Path], None]
"""Downloads ``url`` directly to ``dest`` on disk (injected in tests so no network is used)."""


def default_lidar_root() -> Path:
    """``$OSXP_LIDAR_DIR`` or ``<data folder>/dem/redzikowski``."""
    env = os.environ.get("OSXP_LIDAR_DIR")
    if env:
        return Path(env).expanduser()
    from orthostudio.home import data_root

    return data_root() / "dem" / "redzikowski"


def _catalog_cache_path(root: Path) -> Path:
    return root / "catalog.json"


def _installed_manifest_path(root: Path) -> Path:
    return root / "installed.json"


def _package_dir(root: Path, package_id: str) -> Path:
    return root / "packages" / package_id


def merged_tile_path(root: Path, tile: TileRef) -> Path:
    """Combined per-tile MSL GeoTIFF merging every installed package that covers ``tile``."""
    return root / "tiles" / f"{hem_latlon(tile.lat, tile.lon)}.tif"


# -- data models -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PackageFile:
    """One downloadable ``.zip`` archive belonging to a :class:`LidarPackage`."""

    index: int
    label: str
    size_bytes: int
    host: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "index": self.index,
            "label": self.label,
            "size_bytes": self.size_bytes,
            "host": self.host,
        }

    @classmethod
    def from_dict(cls, doc: Mapping[str, Any]) -> PackageFile:
        return cls(
            index=int(doc["index"]),
            label=str(doc.get("label", "")),
            size_bytes=int(doc.get("size_bytes", 0)),
            host=str(doc.get("host", "")),
        )


@dataclass(frozen=True, slots=True)
class LidarPackage:
    """One regional LiDAR terrain package listed on ``redzikowski.com/msfs-map``."""

    id: str
    title: str
    version: str
    tier: str | None
    pair: tuple[str, ...]
    area_km2: float
    best_res_m: float
    resolutions_m: tuple[float, ...]
    countries: tuple[str, ...]
    updated: str
    bbox: tuple[float, float, float, float]
    """``(west, south, east, north)`` in WGS84 degrees."""
    tiles: frozenset[TileRef]
    """1-degree squares whose footprint intersects this package's polygon."""
    files: tuple[PackageFile, ...]

    @property
    def downloadable(self) -> bool:
        return bool(self.files)

    @property
    def total_bytes(self) -> int:
        return sum(f.size_bytes for f in self.files)

    def download_url(self, file_index: int = 0) -> str:
        """Redirect URL on ``redzikowski.com`` for archive ``file_index``."""
        return f"{BASE_URL}/dl/{self.id}/{file_index}"

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "title": self.title,
            "version": self.version,
            "tier": self.tier,
            "pair": list(self.pair),
            "area_km2": self.area_km2,
            "best_res_m": self.best_res_m,
            "resolutions_m": list(self.resolutions_m),
            "countries": list(self.countries),
            "updated": self.updated,
            "bbox": list(self.bbox),
            "tiles": sorted(t.name for t in self.tiles),
            "files": [f.to_dict() for f in self.files],
        }

    @classmethod
    def from_dict(cls, doc: Mapping[str, Any]) -> LidarPackage:
        raw_bbox = doc["bbox"]
        bbox = (float(raw_bbox[0]), float(raw_bbox[1]), float(raw_bbox[2]), float(raw_bbox[3]))
        return cls(
            id=str(doc["id"]),
            title=str(doc["title"]),
            version=str(doc.get("version", "")),
            tier=str(doc["tier"]) if doc.get("tier") is not None else None,
            pair=tuple(str(p) for p in doc.get("pair", ())),
            area_km2=float(doc.get("area_km2", 0.0)),
            best_res_m=float(doc.get("best_res_m", 0.0)),
            resolutions_m=tuple(float(r) for r in doc.get("resolutions_m", ())),
            countries=tuple(str(c) for c in doc.get("countries", ())),
            updated=str(doc.get("updated", "")),
            bbox=bbox,
            tiles=frozenset(TileRef.parse(t) for t in doc.get("tiles", ())),
            files=tuple(PackageFile.from_dict(f) for f in doc.get("files", ())),
        )


@dataclass(frozen=True, slots=True)
class InstalledPackage:
    """Record of one package unpacked and converted into local GeoTIFFs."""

    id: str
    title: str
    version: str
    tiles: tuple[str, ...]
    """Sorted 1-degree tile names (e.g. ``("+45+006", "+45+007")``)."""
    posts_per_degree: int
    installed_at: float
    source: str = "redzikowski"

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "title": self.title,
            "version": self.version,
            "tiles": list(self.tiles),
            "posts_per_degree": self.posts_per_degree,
            "installed_at": self.installed_at,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, doc: Mapping[str, Any]) -> InstalledPackage:
        return cls(
            id=str(doc["id"]),
            title=str(doc.get("title", doc["id"])),
            version=str(doc.get("version", "")),
            tiles=tuple(str(t) for t in doc.get("tiles", ())),
            posts_per_degree=int(doc.get("posts_per_degree", DEFAULT_POSTS_PER_DEGREE)),
            installed_at=float(doc.get("installed_at", 0.0)),
            source=str(doc.get("source", "redzikowski")),
        )


class Catalog:
    """In-memory index of all packages published on ``redzikowski.com/msfs-map``."""

    __slots__ = ("_by_tile", "fetched_at", "packages")

    def __init__(self, packages: Mapping[str, LidarPackage], *, fetched_at: float) -> None:
        self.packages: dict[str, LidarPackage] = dict(packages)
        self.fetched_at = float(fetched_at)
        by_tile: dict[TileRef, list[LidarPackage]] = {}
        for pkg in self.packages.values():
            for tile in pkg.tiles:
                by_tile.setdefault(tile, []).append(pkg)
        self._by_tile = by_tile

    def is_fresh(self, *, ttl_s: float = CATALOG_TTL_S, now: float | None = None) -> bool:
        return (time.time() if now is None else now) - self.fetched_at < ttl_s

    def _keep_for_tier(self, pkg: LidarPackage, prefer_tier: Tier) -> bool:
        """True if ``pkg`` should be selected under ``prefer_tier`` (``'lo'`` or ``'hi'``).

        Single-edition packs (``tier is None``) are always kept. When a pack has a companion in
        ``pair`` matching ``prefer_tier`` that is also downloadable, the companion wins; otherwise
        the pack is kept so areas with only one downloadable tier are never dropped.
        """
        if pkg.tier is None or pkg.tier == prefer_tier:
            return True
        for other_id in pkg.pair:
            other = self.packages.get(other_id)
            if other is not None and other.tier == prefer_tier and other.downloadable:
                return False
        return True

    def for_tier(
        self, prefer_tier: Tier = "lo", *, downloadable_only: bool = True
    ) -> list[LidarPackage]:
        """All packages selected for ``prefer_tier``, sorted by ID."""
        return sorted(
            (
                p
                for p in self.packages.values()
                if (not downloadable_only or p.downloadable) and self._keep_for_tier(p, prefer_tier)
            ),
            key=lambda p: p.id,
        )

    def packages_for_tile(
        self,
        tile: TileRef,
        *,
        prefer_tier: Tier = "lo",
        downloadable_only: bool = True,
    ) -> list[LidarPackage]:
        """Every package intersecting ``tile`` under ``prefer_tier``, sorted by ID."""
        candidates = self._by_tile.get(tile, ())
        return sorted(
            (
                p
                for p in candidates
                if (not downloadable_only or p.downloadable) and self._keep_for_tier(p, prefer_tier)
            ),
            key=lambda p: p.id,
        )

    def save(self, path: Path) -> None:
        doc = {
            "format": CATALOG_FORMAT,
            "fetched_at": self.fetched_at,
            "packages": [p.to_dict() for p in sorted(self.packages.values(), key=lambda x: x.id)],
        }
        atomic_write_text(path, json.dumps(doc, indent=1, sort_keys=True), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> Catalog | None:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(doc, dict) or doc.get("format") != CATALOG_FORMAT:
            return None
        raw_pkgs = doc.get("packages")
        if not isinstance(raw_pkgs, list):
            return None
        pkgs: dict[str, LidarPackage] = {}
        for item in raw_pkgs:
            try:
                pkg = LidarPackage.from_dict(item)
            except (KeyError, TypeError, ValueError):
                continue
            pkgs[pkg.id] = pkg
        return cls(pkgs, fetched_at=float(doc.get("fetched_at", 0.0)))


# -- catalog parsing & fetching --------------------------------------------------------------


def _tiles_for_geometry(
    geometry: Mapping[str, Any],
) -> tuple[tuple[float, float, float, float], frozenset[TileRef]]:
    """Compute ``(bbox, intersecting_tiles)`` for a GeoJSON Polygon / MultiPolygon."""
    geom = shapely_shape(geometry)
    if geom.is_empty:
        return (0.0, 0.0, 0.0, 0.0), frozenset()
    west, south, east, north = (float(v) for v in geom.bounds)
    lat_lo = math.floor(south)
    lat_hi = math.floor(math.nextafter(north, south)) if north > south else lat_lo
    lon_lo = math.floor(west)
    lon_hi = math.floor(math.nextafter(east, west)) if east > west else lon_lo
    tiles: set[TileRef] = set()
    for lat in range(lat_lo, lat_hi + 1):
        for lon in range(lon_lo, lon_hi + 1):
            if geom.intersects(shapely_box(lon, lat, lon + 1, lat + 1)):
                tiles.add(TileRef(lat=lat, lon=lon))
    return (west, south, east, north), frozenset(tiles)


def parse_catalog(
    geojson_doc: Mapping[str, Any],
    state_doc: Mapping[str, Any] | None = None,
    *,
    fetched_at: float | None = None,
) -> Catalog:
    """Build a :class:`Catalog` from ``data-lite.geojson`` and ``api/state`` JSON documents."""
    downloads: Mapping[str, Any] = {}
    if isinstance(state_doc, Mapping):
        raw_dl = state_doc.get("downloads")
        if isinstance(raw_dl, Mapping):
            downloads = raw_dl

    packages: dict[str, LidarPackage] = {}
    for feature in geojson_doc.get("features", ()):
        if not isinstance(feature, Mapping):
            continue
        props = feature.get("properties")
        geom = feature.get("geometry")
        if (
            not isinstance(props, Mapping)
            or props.get("kind") != "package"
            or not isinstance(geom, Mapping)
        ):
            continue
        pkg_id = str(props.get("id", "")).strip()
        if not pkg_id:
            continue

        bbox, tiles = _tiles_for_geometry(geom)
        dl_entry = downloads.get(pkg_id) if isinstance(downloads.get(pkg_id), Mapping) else None
        raw_files = dl_entry.get("files", ()) if isinstance(dl_entry, Mapping) else ()
        files = tuple(
            PackageFile(
                index=int(f.get("n", idx)),
                label=str(f.get("label", "")),
                size_bytes=int(f.get("bytes", 0)),
                host=str(f.get("host", "")),
            )
            for idx, f in enumerate(raw_files)
            if isinstance(f, Mapping)
        )
        version = str(
            (dl_entry.get("version") if isinstance(dl_entry, Mapping) else None)
            or props.get("version")
            or ""
        )
        raw_countries = props.get("countries") or ()
        countries = tuple(
            str(c["name"]) if isinstance(c, Mapping) and "name" in c else str(c)
            for c in raw_countries
        )
        raw_pair = props.get("pair") or ()
        pair = tuple(str(p) for p in raw_pair) if isinstance(raw_pair, list) else ()
        tier_val = props.get("tier")
        tier = str(tier_val) if tier_val in ("lo", "hi") else None

        packages[pkg_id] = LidarPackage(
            id=pkg_id,
            title=str(props.get("title", pkg_id)),
            version=version,
            tier=tier,
            pair=pair,
            area_km2=float(props.get("area_km2", 0.0)),
            best_res_m=float(props.get("best", 0.0)),
            resolutions_m=tuple(float(r) for r in (props.get("resolutions") or ())),
            countries=countries,
            updated=str(props.get("updated", "")),
            bbox=bbox,
            tiles=tiles,
            files=files,
        )

    return Catalog(packages, fetched_at=time.time() if fetched_at is None else fetched_at)


def load_catalog(
    root: Path | None = None,
    *,
    download: DownloadFn | None = None,
    ttl_s: float = CATALOG_TTL_S,
    force_refresh: bool = False,
    cancel: threading.Event | None = None,
) -> Catalog:
    """Return the cached :class:`Catalog`, refreshing from ``redzikowski.com`` when stale.

    Falls back to a stale local cache if the network is unreachable. Raises :class:`OsxpError`
    (``NET_CONNECTION_FAILED``) if neither the network nor a local cache is available.
    """
    lidar_root = default_lidar_root() if root is None else root
    cache_path = _catalog_cache_path(lidar_root)
    cached = Catalog.load(cache_path)
    if cached is not None and not force_refresh and cached.is_fresh(ttl_s=ttl_s):
        return cached

    fetch = download if download is not None else lambda url: http_download(url, cancel=cancel)
    geo_res: Download = fetch(CATALOG_URL)
    state_res: Download = fetch(STATE_URL)
    if not geo_res.ok or not state_res.ok:
        if cached is not None:
            return cached
        reason = geo_res.error or state_res.error or f"HTTP {geo_res.status}/{state_res.status}"
        raise OsxpError(
            "NET_CONNECTION_FAILED",
            context={"url": CATALOG_URL, "reason": reason},
        )
    try:
        geo_doc = json.loads(geo_res.body.decode("utf-8"))
        state_doc = json.loads(state_res.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        if cached is not None:
            return cached
        raise OsxpError(
            "NET_CONNECTION_FAILED",
            context={"url": CATALOG_URL, "reason": f"invalid catalog JSON: {exc}"},
        ) from exc

    catalog = parse_catalog(geo_doc, state_doc)
    catalog.save(cache_path)
    return catalog


# -- streaming download ----------------------------------------------------------------------


def stream_download_to_file(
    url: str,
    dest: Path,
    *,
    timeout_s: float = 60.0,
    cancel: threading.Event | None = None,
    on_bytes: BytesFn | None = None,
) -> None:
    """Stream ``url`` (following 302 redirects) directly to ``dest`` without buffering in RAM."""
    import httpx

    from orthostudio.net.fetch import USER_AGENT

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.part")
    try:
        with (
            httpx.Client(
                follow_redirects=True,
                timeout=httpx.Timeout(timeout_s, connect=15.0),
                headers={"User-Agent": USER_AGENT},
            ) as client,
            client.stream("GET", url) as resp,
        ):
            resp.raise_for_status()
            expected: int | None = None
            raw_len = resp.headers.get("content-length")
            if raw_len is not None and raw_len.isdigit():
                expected = int(raw_len)
            received = 0
            last_report = time.monotonic()
            if on_bytes is not None:
                on_bytes(0, expected)
            with tmp.open("wb") as fh:
                for chunk in resp.iter_bytes(chunk_size=1 << 20):
                    if cancel is not None and cancel.is_set():
                        raise OsxpError("SYS_CANCELLED", context={"stage": "dem"})
                    fh.write(chunk)
                    received += len(chunk)
                    if on_bytes is not None and time.monotonic() - last_report >= 0.5:
                        last_report = time.monotonic()
                        on_bytes(received, expected)
            if on_bytes is not None:
                on_bytes(received, expected)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


# -- installed manifest & tile merging -------------------------------------------------------


def _load_installed_raw(root: Path) -> dict[str, InstalledPackage]:
    path = _installed_manifest_path(root)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(doc, dict) or doc.get("format") != INSTALLED_FORMAT:
        return {}
    raw = doc.get("packages")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, InstalledPackage] = {}
    for pkg_id, entry in raw.items():
        if isinstance(entry, Mapping):
            try:
                out[str(pkg_id)] = InstalledPackage.from_dict(entry)
            except (KeyError, TypeError, ValueError):
                continue
    return out


def _save_installed_raw(root: Path, installed: Mapping[str, InstalledPackage]) -> None:
    doc = {
        "format": INSTALLED_FORMAT,
        "packages": {k: v.to_dict() for k, v in sorted(installed.items())},
    }
    atomic_write_text(
        _installed_manifest_path(root),
        json.dumps(doc, indent=1, sort_keys=True),
        encoding="utf-8",
    )


def list_installed(root: Path | None = None) -> dict[str, InstalledPackage]:
    """All LiDAR packages currently converted and installed under ``root``."""
    return _load_installed_raw(default_lidar_root() if root is None else root)


def _rebuild_merged_tile(
    root: Path, tile: TileRef, installed: Mapping[str, InstalledPackage]
) -> Path | None:
    """Rebuild ``tiles/<N45E006>.tif`` from every installed package that covers ``tile``."""
    tile_file = f"{hem_latlon(tile.lat, tile.lon)}.tif"
    sources: list[Path] = []
    for pkg_id in sorted(installed):
        if tile.name in installed[pkg_id].tiles:
            candidate = _package_dir(root, pkg_id) / tile_file
            if candidate.is_file():
                sources.append(candidate)

    dest = merged_tile_path(root, tile)
    if not sources:
        dest.unlink(missing_ok=True)
        return None
    if len(sources) == 1:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.{os.getpid()}.part")
        try:
            shutil.copy2(sources[0], tmp)
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)
        return dest

    # Multiple packages cover the same 1-degree square: composite onto the finest step
    reads = [read_elevation_from_file(p, tile.lat, tile.lon) for p in sources]
    valid_reads = [r for r in reads if r.alt_dem is not None and r.nxdem > 1 and r.nydem > 1]
    if not valid_reads:
        dest.unlink(missing_ok=True)
        return None

    step_x = min((r.x1 - r.x0) / (r.nxdem - 1) for r in valid_reads)
    step_y = min((r.y1 - r.y0) / (r.nydem - 1) for r in valid_reads)
    min_x = min(r.x0 for r in valid_reads)
    max_x = max(r.x1 for r in valid_reads)
    min_y = min(r.y0 for r in valid_reads)
    max_y = max(r.y1 for r in valid_reads)

    cols = max(2, round((max_x - min_x) / step_x) + 1)
    rows = max(2, round((max_y - min_y) / step_y) + 1)
    west = float(tile.lon) + min_x - 0.5 * step_x
    north = float(tile.lat) + max_y + 0.5 * step_y

    merged = np.full((rows, cols), np.float32(NODATA), dtype=np.float32)
    xs = np.linspace(min_x, max_x, cols)
    ys = np.linspace(max_y, min_y, rows)

    for r in valid_reads:
        assert r.alt_dem is not None
        r_rows = np.nonzero((ys >= r.y0 - 0.5 * step_y) & (ys <= r.y1 + 0.5 * step_y))[0]
        r_cols = np.nonzero((xs >= r.x0 - 0.5 * step_x) & (xs <= r.x1 + 0.5 * step_x))[0]
        if r_rows.size == 0 or r_cols.size == 0:
            continue
        src_r = np.clip(
            np.rint((r.y1 - ys[r_rows]) / (r.y1 - r.y0) * (r.nydem - 1)).astype(np.int64),
            0,
            r.nydem - 1,
        )
        src_c = np.clip(
            np.rint((xs[r_cols] - r.x0) / (r.x1 - r.x0) * (r.nxdem - 1)).astype(np.int64),
            0,
            r.nxdem - 1,
        )
        patch = r.alt_dem[np.ix_(src_r, src_c)]
        has = patch != np.float32(r.nodata)
        region = merged[np.ix_(r_rows, r_cols)]
        region[has] = patch[has]
        merged[np.ix_(r_rows, r_cols)] = region

    write_geotiff(
        dest,
        merged,
        north=north,
        west=west,
        step_x=step_x,
        step_y=step_y,
        nodata=NODATA,
        epsg=4326,
    )
    return dest


def _commit_patches(
    root: Path,
    *,
    package_id: str,
    title: str,
    version: str,
    patches: Iterable[HeightmapPatch],
    posts_per_degree: int,
    source: str,
) -> InstalledPackage:
    """Rasterize ``patches`` into ``packages/<package_id>/`` and update merged tiles & manifest."""
    pkg_dir = _package_dir(root, package_id)
    installed = _load_installed_raw(root)
    old_tiles = (
        {TileRef.parse(t) for t in installed[package_id].tiles}
        if package_id in installed
        else set()
    )

    # Write into a fresh sibling directory then swap so an interrupted build leaves old files intact
    pkg_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{package_id}.", dir=pkg_dir.parent))
    try:
        written_map = write_package_geotiffs(
            patches, staging, posts_per_degree=posts_per_degree, to_msl=True
        )
        if not written_map:
            raise OsxpError(
                "DEM_FILE_UNREADABLE",
                context={"path": package_id, "reason": "no heightmap patches found in package"},
            )
        if pkg_dir.exists():
            shutil.rmtree(pkg_dir)
        os.replace(staging, pkg_dir)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    record = InstalledPackage(
        id=package_id,
        title=title,
        version=version,
        tiles=tuple(sorted(t.name for t in written_map)),
        posts_per_degree=posts_per_degree,
        installed_at=time.time(),
        source=source,
    )
    installed[package_id] = record
    _save_installed_raw(root, installed)

    for tile in sorted(old_tiles | set(written_map), key=lambda t: (t.lat, t.lon)):
        _rebuild_merged_tile(root, tile, installed)
    return record


# -- install / import / remove ---------------------------------------------------------------


def install_package(
    package: LidarPackage,
    root: Path | None = None,
    *,
    stream_download: StreamDownloadFn | None = None,
    posts_per_degree: int | None = None,
    cancel: threading.Event | None = None,
    on_bytes: BytesFn | None = None,
) -> InstalledPackage:
    """Download ``package`` from ``redzikowski.com/msfs-map``, decode its BGLs, and install it.

    Raw ``.zip`` files are written into a temporary folder and deleted immediately after decoding.
    When ``posts_per_degree`` is ``None``, it is chosen from the package's tier/resolution
    (:func:`orthostudio.dem.msfs_bgl.recommended_posts_per_degree`).
    """
    if not package.files:
        raise OsxpError(
            "DEM_TILE_UNAVAILABLE",
            context={"cell": package.id, "source": "LiDAR", "reason": "no downloadable files"},
        )
    posts = (
        posts_per_degree
        if posts_per_degree is not None
        else recommended_posts_per_degree(package.tier, best_res_m=package.best_res_m)
    )
    lidar_root = default_lidar_root() if root is None else root
    lidar_root.mkdir(parents=True, exist_ok=True)
    fetcher = (
        stream_download
        if stream_download is not None
        else lambda url, dest: stream_download_to_file(url, dest, cancel=cancel, on_bytes=on_bytes)
    )
    all_patches: list[HeightmapPatch] = []
    with tempfile.TemporaryDirectory(prefix=f".dl-{package.id}-", dir=lidar_root) as tmp_dir:
        for f in package.files:
            if cancel is not None and cancel.is_set():
                raise OsxpError("SYS_CANCELLED", context={"stage": "dem"})
            zip_path = Path(tmp_dir) / (f.label or f"{package.id}-{f.index}.zip")
            fetcher(package.download_url(f.index), zip_path)
            all_patches.extend(parse_package_zip(zip_path))

    return _commit_patches(
        lidar_root,
        package_id=package.id,
        title=package.title,
        version=package.version,
        patches=all_patches,
        posts_per_degree=posts,
        source="redzikowski",
    )


def import_local_package(
    source_path: Path,
    root: Path | None = None,
    *,
    package_id: str | None = None,
    title: str | None = None,
    version: str = "",
    posts_per_degree: int = DEFAULT_POSTS_PER_DEGREE,
) -> InstalledPackage:
    """Import an already-downloaded MSFS 2024 LiDAR folder or ``.zip`` archive."""
    src = Path(source_path).expanduser()
    if not src.exists():
        raise OsxpError(
            "DEM_FILE_UNREADABLE",
            context={"path": str(src), "reason": "path does not exist"},
        )

    # Read manifest.json if present for title/version/id defaults
    manifest_title = title
    manifest_version = version
    if src.is_dir():
        for mf in src.rglob("manifest.json"):
            try:
                doc = json.loads(mf.read_text(encoding="utf-8"))
                manifest_title = manifest_title or str(doc.get("title") or "")
                manifest_version = manifest_version or str(doc.get("package_version") or "")
            except (OSError, ValueError):
                pass
            break
        patches = parse_package_dir(src)
    else:
        patches = parse_package_zip(src)

    pid = package_id or (src.name if src.is_dir() else src.stem)
    return _commit_patches(
        default_lidar_root() if root is None else root,
        package_id=pid,
        title=manifest_title or pid,
        version=manifest_version,
        patches=patches,
        posts_per_degree=posts_per_degree,
        source=str(src),
    )


def remove_package(package_id: str, root: Path | None = None) -> bool:
    """Uninstall ``package_id`` and rebuild or delete any merged tile GeoTIFFs it contributed to."""
    lidar_root = default_lidar_root() if root is None else root
    installed = _load_installed_raw(lidar_root)
    record = installed.pop(package_id, None)
    pkg_dir = _package_dir(lidar_root, package_id)
    existed = record is not None or pkg_dir.exists()
    if pkg_dir.exists():
        shutil.rmtree(pkg_dir)
    if record is not None:
        _save_installed_raw(lidar_root, installed)
        for tile_name in record.tiles:
            _rebuild_merged_tile(lidar_root, TileRef.parse(tile_name), installed)
    return existed
