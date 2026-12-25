# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Command-line entry point: ``build``, ``plan``, ``install``, ``uninstall``, ``library``,
``import-ortho4xp``, ``clean``, ``why``, ``serve``, ``doctor`` and ``version``.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Annotated, Any

import typer

from orthostudio import __version__
from orthostudio.errors import OsxpError

app = typer.Typer(
    no_args_is_help=True, add_completion=False, help="OrthoStudio XP: ortho scenery for X-Plane 12"
)

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_MISSING = 2
EXIT_INTERRUPTED = 130


@app.callback()
def _root() -> None:
    """OrthoStudio XP command group."""
    from orthostudio.fsutil import raise_open_files_limit

    # every command: the app's engine (`serve`) as much as `osxp build` in a terminal
    raise_open_files_limit()


@app.command()
def version() -> None:
    """Print the OrthoStudio XP version."""
    typer.echo(f"OrthoStudio XP {__version__}")


def parse_tile(tile: str) -> tuple[int, int]:
    """``+43+005`` -> ``(43, 5)``."""
    from orthostudio.install.library import tile_from_name

    found = tile_from_name(tile.strip())
    if found is None:
        raise OsxpError(
            "CFG_LATLON_INVALID",
            context={"value": tile},
            message=f"Tile {tile!r} is not of the form +43+005.",
            remedy="Give the south-west corner as sLLsLLL, e.g. +43+005 or -34-059.",
        )
    return found.lat, found.lon


def _err(exc: OsxpError) -> None:
    typer.echo(f"error {exc.code}: {exc.message}", err=True)
    if exc.remedy:
        typer.echo(f"  remedy: {exc.remedy}", err=True)


@app.command()
def doctor(
    json_output: Annotated[bool, typer.Option("--json", help="machine-readable output")] = False,
    online: Annotated[
        bool,
        typer.Option(
            "--online/--offline",
            help="probe one Bing tile (off by default: a local diagnostic sends nothing)",
        ),
    ] = False,
    xplane: Annotated[Path | None, typer.Option("--xplane", help="X-Plane directory")] = None,
    store: Annotated[Path | None, typer.Option("--store", help="artefact store root")] = None,
    chunks: Annotated[Path | None, typer.Option("--chunks", help="raw tile store root")] = None,
) -> None:
    """Check the machine: Python, encoder, HTTP/2 client, disk, X-Plane, Triangle4XP, Bing."""
    from orthostudio.doctor import render_text, run_doctor

    report = run_doctor(
        offline=not online,
        xplane=xplane,
        store_root=store,
        chunks_root=chunks,
    )
    if json_output:
        typer.echo(json.dumps(report.to_dict(), indent=1, sort_keys=True))
    else:
        typer.echo(render_text(report))
    if not report.ok:
        raise typer.Exit(EXIT_ERROR)


# -- P2a: build, plan, install, import-ortho4xp, library, why ------------------------------


def _parse_sets(values: list[str]) -> dict[str, Any]:
    """``name=value`` overrides typed like an Ortho4XP tile cfg line (no eval).

    The 44 tile variables, plus the overlay settings (``ovl_exclude_pol=[0, '.for']``,
    ``ovl_exclude_net=[22001]``, ``keep_objects=False``: Ortho4XP application variables).
    """
    from orthostudio.pipeline.build import OVERLAY_SETTINGS, parse_overlay_setting
    from orthostudio.tilefiles import OSXP_PARAMETERS, TILE_PARAMETERS, parse_tile_cfg

    out: dict[str, Any] = {}
    for item in values:
        name, sep, value = item.partition("=")
        name = name.strip()
        if sep and name in OVERLAY_SETTINGS:
            out[name] = parse_overlay_setting(name, value)
            continue
        if not sep or (name not in TILE_PARAMETERS and name not in OSXP_PARAMETERS):
            raise OsxpError(
                "CFG_VALUE_INVALID",
                context={"name": name or item, "value": value, "type": "-", "range": "-"},
                message=f"--set {item!r}: expected <tile parameter>=<value>.",
                remedy="Tile parameters: "
                + ", ".join([*TILE_PARAMETERS, *OSXP_PARAMETERS])
                + "; overlay settings: "
                + ", ".join(OVERLAY_SETTINGS),
            )
        out.update(parse_tile_cfg(f"{name}={value}\n", strict=True))
    return out


def _resolve_xplane(xplane: Path | None) -> Path | None:
    from orthostudio.install import detect_xplane, is_xplane_dir

    if xplane is not None:
        p = Path(xplane).expanduser()
        if not is_xplane_dir(p) and not (p / "Custom Scenery").is_dir():
            raise OsxpError("XP_DIR_NOT_FOUND", context={"path": str(p)})
        return p
    return detect_xplane()


def _build_specs(
    *,
    tiles: list[str],
    provider: str,
    zl: int,
    out: Path | None,
    install: bool,
    xplane: Path | None,
    global_scenery: Path | None,
    store: Path | None,
    chunks: Path | None,
    workers: int | None,
    sets: list[str],
    overlay: bool,
    xp12_rasters: bool,
    creation_agent: str,
    link: bool,
    encoder: str,
    patches: Path | None = None,
    dem: str = "vectors",
    osm_fetch: bool = True,
    osm_refresh: str = "",
    relief: str | None = None,
    zones: Path | None = None,
    memory: str = "medium",
) -> list:
    from orthostudio.imagery.providers import load_registry
    from orthostudio.install import custom_scenery_dir
    from orthostudio.model import TileRef
    from orthostudio.pipeline.build import MEMORY_SHARES, BuildSpec, resolve_global_scenery
    from orthostudio.pipeline.home import (
        default_chunks_root,
        default_patches_dir,
        default_store_root,
        default_tiles_root,
        require_data_root,
    )

    if not tiles:
        raise OsxpError(
            "CFG_LATLON_INVALID",
            context={"value": ""},
            message="No tile given.",
            remedy="Give at least one --tile +43+005.",
        )
    if memory not in MEMORY_SHARES:
        raise typer.BadParameter(f"one of {', '.join(MEMORY_SHARES)}", param_hint="--memory")
    # The names first: a typo is reported as such, not as an X-Plane that was not found.
    tile_refs = [TileRef(*parse_tile(tile)) for tile in tiles]
    # the relief, the map data and the work folder go there whatever --out, --store and --chunks say
    require_data_root()
    config = _parse_sets(sets)
    # at most the source's finest, as its zones and the page's builds (Provider.built_level)
    if (known := load_registry().get(provider)) is not None:
        zl = known.built_level(zl)
    zone_lists = _zone_lists(zones, tiles, provider, config) if zones is not None else {}
    drawn = _zones_of(zones) if zones is not None else []
    xp = _resolve_xplane(xplane) if (install or xplane is not None) else None
    if install and xp is None:
        raise OsxpError(
            "XP_DIR_NOT_FOUND",
            context={"path": "<not detected>"},
            message="--install needs X-Plane 12, which was not detected.",
            remedy="Give --xplane <X-Plane 12 folder> (osxp doctor shows what was tried).",
        )
    gs: Path | None
    if global_scenery is not None:
        from orthostudio.overlays.source import resolve_global_scenery_dir

        gs = resolve_global_scenery_dir(Path(global_scenery).expanduser())
        if not (gs / "Earth nav data").is_dir():
            raise OsxpError("XP_GLOBAL_SCENERY_NOT_FOUND", context={"path": str(global_scenery)})
    else:
        gs = resolve_global_scenery(xplane=xp)
    if gs is None and (overlay or xp12_rasters):
        remedy = (
            "Give --xplane <X-Plane 12 folder> or --global-scenery <X-Plane 12 Global Scenery>; "
            "--no-overlay --no-xp12-rasters --relief view builds without it."
        )
        if xp is None:
            raise OsxpError(
                "XP_DIR_NOT_FOUND",
                context={"path": "<not detected>"},
                message="X-Plane 12 was not found on this computer: the overlays, the sea-level "
                "and depth rasters and the relief come from its Global Scenery.",
                remedy=remedy,
            )
        raise OsxpError("XP_GLOBAL_SCENERY_NOT_FOUND", context={"path": str(xp)}, remedy=remedy)
    out_dir = Path(out).expanduser() if out is not None else default_tiles_root()
    # The page offers four reliefs and the command line only had two: --relief copernicus was
    # refused while the page built with it (2026-09-17), and usgs came with it (2026-09-18).
    # Both are DEM sources, so they go where Ortho4XP puts one
    # (``config.overrides._custom_dem``); --set custom_dem wins.
    choice = relief.strip().lower() if relief is not None else None
    source = {
        "copernicus": "COP30",
        "cop30": "COP30",
        "usgs": "NED1/3",
        "ned1/3": "NED1/3",
        "canada": "COP30;HRDEM",
        "hrdem": "COP30;HRDEM",
    }
    if choice in source:
        if not str(config.get("custom_dem", "") or "").strip():
            config = {**config, "custom_dem": source[choice]}
        choice = None
    specs = []
    for tile, ref in zip(tiles, tile_refs, strict=True):
        spec = BuildSpec(
            tile=ref,
            provider=provider,
            zl=zl,
            out_dir=out_dir,
            global_scenery_dir=gs,
            config=_with_zones(config, zone_lists.get(tile), ref, drawn),
            install=install,
            custom_scenery=custom_scenery_dir(xp) if xp is not None else None,
            overlay=overlay,
            xp12_rasters=xp12_rasters,
            creation_agent=creation_agent,
            patches_dir=patches if patches is not None else default_patches_dir(),
            store_root=store or default_store_root(),
            chunks_root=chunks or default_chunks_root(),
            workers=workers,
            encoder=encoder,
            link=link,
            dem=dem,
            osm_fetch=osm_fetch,
            osm_refresh=osm_refresh,
            build_memory=memory,
        )
        if choice is not None:
            spec.relief = choice
        specs.append(spec)
    return specs


def _zone_lists(
    path: Path, tiles: list[str], provider: str, config: dict[str, Any]
) -> dict[str, list]:
    """``--zones FILE``: the ``zone_list`` of every tile."""
    from orthostudio.model import TileRef
    from orthostudio.tilefiles import TILE_PARAMETERS
    from orthostudio.zones import read_zones_file, zones_for_tile

    loaded = read_zones_file(path)
    if loaded.holes_dropped:
        typer.echo(
            f"note: {loaded.holes_dropped} hole(s) of the GeoJSON polygons of {path} dropped: "
            "a zone fills its exterior ring (as Ortho4XP does)",
            err=True,
        )
    mesh_zl = config.get("mesh_zl", TILE_PARAMETERS["mesh_zl"].default)
    out: dict[str, list] = {}
    for tile in tiles:
        lat, lon = parse_tile(tile)
        out[tile] = zones_for_tile(
            loaded.document.zones,
            TileRef(lat, lon),
            provider,
            mesh_zl=mesh_zl if isinstance(mesh_zl, int) else None,
        )
    touched = sum(1 for entries in out.values() if entries)
    typer.echo(
        f"zones: {len(loaded.document.zones)} zone(s) from {path}, "
        f"{touched} of {len(tiles)} tile(s) touched",
        err=True,
    )
    return out


def _zones_of(path: Path) -> list:
    """The zones of a ``--zones FILE``, for the settings they carry of their own (colours)."""
    from orthostudio.zones import read_zones_file

    return list(read_zones_file(path).document.zones)


def _with_zones(
    config: dict[str, Any], entries: list | None, tile: Any, zones: list | None = None
) -> dict[str, Any]:
    from orthostudio.zones import with_photo_zones, with_zone_list

    out = with_zone_list(config, entries, tile) if entries else dict(config)
    return with_photo_zones(out, zones, tile) if zones else out


class _BuildReporter:
    """Stderr rendering of the scheduler events: one line per node, live stats on a TTY."""

    def __init__(self, quiet: bool = False, stream: Any = None) -> None:
        self.quiet = quiet
        self.stream = stream if stream is not None else sys.stderr
        self.tty = bool(getattr(self.stream, "isatty", lambda: False)())
        self.t0 = time.perf_counter()
        self.last_progress: dict[str, float] = {}
        self.last_stats = 0.0
        self.width = 0

    def _line(self, text: str) -> None:
        if self.quiet:
            return
        pad = " " * max(0, self.width - len(text)) if self.tty else ""
        self.stream.write(("\r" if self.tty and self.width else "") + text + pad + "\n")
        self.width = 0
        self.stream.flush()

    def __call__(self, event: Any) -> None:
        from orthostudio.sched import Done, Failed, Progress, Stats

        t = time.perf_counter() - self.t0
        if isinstance(event, Done):
            how = "hit" if event.hit else f"built {event.wall_s:.1f} s"
            self._line(f"[{t:6.1f} s] {event.node_id:<34} {how}")
        elif isinstance(event, Failed):
            if event.cause is not None:
                self._line(f"[{t:6.1f} s] {event.node_id:<34} skipped ({event.cause} failed)")
            else:
                self._line(
                    f"[{t:6.1f} s] {event.node_id:<34} FAILED {event.error.code}: "
                    f"{event.error.message}"
                )
                if event.error.remedy:
                    self._line(f"           remedy: {event.error.remedy}")
        elif isinstance(event, Progress):
            last = self.last_progress.get(event.node_id, -10.0)
            period = 1.0 if self.tty else 10.0
            if t - last >= period:
                self.last_progress[event.node_id] = t
                text = (
                    f"[{t:6.1f} s] {event.node_id:<34} {event.fraction * 100:5.1f}% {event.message}"
                )
                if self.tty and not self.quiet:
                    pad = " " * max(0, self.width - len(text))
                    self.stream.write("\r" + text + pad)
                    self.width = len(text)
                    self.stream.flush()
                else:
                    self._line(text)
        elif (
            isinstance(event, Stats) and self.tty and not self.quiet and t - self.last_stats >= 1.0
        ):
            self.last_stats = t
            text = (
                f"[{t:6.1f} s] running {event.running}, pending {event.pending}, done "
                f"{event.done} ({event.hits} hits), failed {event.failed}, ETA {event.eta_s:.0f} s"
            )
            pad = " " * max(0, self.width - len(text))
            self.stream.write("\r" + text + pad)
            self.width = len(text)
            self.stream.flush()

    def finish(self) -> None:
        if self.tty and self.width and not self.quiet:
            self.stream.write("\n")
            self.width = 0
            self.stream.flush()


_TILE_OPT = typer.Option("--tile", help="tile(s), e.g. +43+005 (repeatable)")
_PROVIDER_OPT = typer.Option("--provider", help="imagery provider code")
_ZL_OPT = typer.Option("--zl", help="zoom level of the textures")
_OUT_OPT = typer.Option(
    "--out", help="output directory of the packs (default: the tiles folder of the data folder)"
)
_XPLANE_OPT = typer.Option("--xplane", help="X-Plane 12 folder (detected by default)")
_GS_OPT = typer.Option("--global-scenery", help="X-Plane 12 Global Scenery (DEMS, overlays)")
_STORE_OPT = typer.Option("--store", help="artefact store root")
_CHUNKS_OPT = typer.Option("--chunks", help="raw tile store root")
_WORKERS_OPT = typer.Option("--workers", help="CPU workers (default cores - 2)")
_SET_OPT = typer.Option("--set", help="tile parameter override, name=value (repeatable)")
_OVERLAY_OPT = typer.Option("--overlay/--no-overlay", help="build yOrthoStudio_Overlays")
_XP12_OPT = typer.Option(
    "--xp12-rasters/--no-xp12-rasters", help="copy DEMS/DEMN from the Global Scenery"
)
_AGENT_OPT = typer.Option("--creation-agent", help="sim/creation_agent of the DSF")
_LINK_OPT = typer.Option("--link/--copy", help="hard links (or copies) in the pack")
_PATCHES_OPT = typer.Option(
    "--patches",
    help=(
        "folder of hand-made mesh patches (<tile>/*.patch.osm); "
        "default: the patches folder of $OSXP_HOME"
    ),
)
_ENCODER_OPT = typer.Option("--encoder", help="DDS encoder (auto, ispc, nvcompress)")
_JSON_FLAG = typer.Option("--json", help="machine-readable output on stdout")
_ZONES_OPT = typer.Option(
    "--zones",
    help="zones file: an osxp-zones-1 document (the page's zones.json) or a GeoJSON "
    "FeatureCollection of Polygon/MultiPolygon features whose properties give zl (provider, "
    "name, id optional); each zone is clipped into the zone_list of the tiles it covers, the "
    "first zone winning where they overlap",
)
_DEM_OPT = typer.Option(
    "--dem",
    help="elevation the mesh reads: vectors (the vector stage's own raster, smoothed over the "
    "airports) or native (the raw raster of orthostudio.dem)",
)
_OSM_OPT = typer.Option(
    "--osm-fetch/--no-osm-fetch",
    help="download the OSM layers the tile does not have yet",
)
_OSM_REFRESH_OPT = typer.Option(
    "--osm-refresh", help="label forcing a fresh OSM download (any string; it enters the key)"
)
_MEMORY_OPT = typer.Option(
    "--memory",
    help="share of this computer's memory the build may take: high (80 %), medium (70 %) or low "
    "(60 %), never more than what is free",
)
_RELIEF_OPT = typer.Option(
    "--relief",
    help="relief of the elevation stage: xplane (X-Plane 12's own, read from its Global "
    "Scenery; the default), copernicus (downloaded and kept), usgs (USGS 3DEP 1/3 arc-second, "
    "United States only), canada (Canada's HRDEM lidar over Copernicus) or view "
    "(viewfinderpanoramas, for comparisons)",
)


@app.command()
def build(
    tiles: Annotated[list[str], _TILE_OPT],
    provider: Annotated[str, _PROVIDER_OPT] = "BI",
    zl: Annotated[int, _ZL_OPT] = 16,
    out: Annotated[Path | None, _OUT_OPT] = None,
    install: Annotated[bool, typer.Option("--install", help="link into Custom Scenery")] = False,
    xplane: Annotated[Path | None, _XPLANE_OPT] = None,
    global_scenery: Annotated[Path | None, _GS_OPT] = None,
    store: Annotated[Path | None, _STORE_OPT] = None,
    chunks: Annotated[Path | None, _CHUNKS_OPT] = None,
    workers: Annotated[int | None, _WORKERS_OPT] = None,
    sets: Annotated[list[str] | None, _SET_OPT] = None,
    overlay: Annotated[bool, _OVERLAY_OPT] = True,
    xp12_rasters: Annotated[bool, _XP12_OPT] = True,
    creation_agent: Annotated[str, _AGENT_OPT] = "osxp",
    patches: Annotated[Path | None, _PATCHES_OPT] = None,
    link: Annotated[bool, _LINK_OPT] = True,
    encoder: Annotated[str, _ENCODER_OPT] = "auto",
    dem: Annotated[str, _DEM_OPT] = "vectors",
    osm_fetch: Annotated[bool, _OSM_OPT] = True,
    osm_refresh: Annotated[str, _OSM_REFRESH_OPT] = "",
    relief: Annotated[str | None, _RELIEF_OPT] = None,
    zones: Annotated[Path | None, _ZONES_OPT] = None,
    memory: Annotated[str, _MEMORY_OPT] = "medium",
    json_output: Annotated[bool, _JSON_FLAG] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="estimate only (= osxp plan)")] = False,
    online: Annotated[
        bool, typer.Option("--online/--offline", help="--dry-run: probe the provider (20 requests)")
    ] = False,
    quiet: Annotated[bool, typer.Option("--quiet", help="no progress on stderr")] = False,
) -> None:
    """Build one or more tiles end to end (data, mesh, masks, DSF, textures, overlay, pack,
    install)."""
    from orthostudio.pipeline.build import build_tiles

    try:
        specs = _build_specs(
            tiles=tiles, provider=provider, zl=zl, out=out, install=install, xplane=xplane,
            global_scenery=global_scenery, store=store, chunks=chunks,
            workers=workers, sets=sets or [], overlay=overlay,
            xp12_rasters=xp12_rasters, creation_agent=creation_agent, link=link,
            encoder=encoder, patches=patches, dem=dem, osm_fetch=osm_fetch,
            osm_refresh=osm_refresh, relief=relief, zones=zones, memory=memory,
        )  # fmt: skip
        if dry_run:
            _plan(specs, online=online, json_output=json_output, xplane=xplane)
            return
        reporter = _BuildReporter(quiet=quiet)
        report = build_tiles(specs, on_event=reporter)
        reporter.finish()
    except OsxpError as exc:
        _err(exc)
        raise typer.Exit(EXIT_ERROR) from None
    if json_output:
        typer.echo(json.dumps(report.to_dict(), indent=1))
    else:
        for t in report.tiles:
            status = "ok" if t.ok else "FAILED"
            where = t.pack_dir or "-"
            extra = " (installed)" if t.installed else ""
            recipe = f"dem {t.stages.get('dem', 'vectors')}"
            typer.echo(f"{t.tile} {t.provider}{t.zl} [{recipe}]: {status} {where}{extra}")
            err = t.error
            if err is not None and err.error is not None:
                typer.echo(f"  {err.error['code']}: {err.error['message']}", err=True)
                if err.error.get("remedy"):
                    typer.echo(f"  remedy: {err.error['remedy']}", err=True)
        typer.echo(
            f"{report.built} built, {report.hits} from the store, {report.failed} failed in "
            f"{report.elapsed_s:.1f} s; store {report.store_root}"
        )
    if report.cancelled:
        raise typer.Exit(EXIT_INTERRUPTED)
    if not report.ok:
        codes = {
            n.error["code"]
            for t in report.tiles
            for n in t.nodes
            if n.error is not None and n.cause is None
        }
        raise typer.Exit(EXIT_MISSING if codes <= {"TEX_MISSING"} else EXIT_ERROR)


def _plan(specs: list, *, online: bool, json_output: bool, xplane: Path | None = None) -> None:
    from orthostudio.airports import default_index
    from orthostudio.estimate import estimate, render_text

    airports = None
    if any(s.config.get("cover_airports_with_highres") in ("True", "ICAO") for s in specs):
        try:  # X-Plane's list places the airports of a tile whose map data is not read yet
            airports = default_index(xplane)
        except (OsxpError, OSError, sqlite3.Error):
            airports = None
    est = estimate(specs, online=online, airports=airports)
    if json_output:
        typer.echo(json.dumps(est.to_dict(), indent=1))
    else:
        typer.echo(render_text(est))


@app.command()
def plan(
    tiles: Annotated[list[str], _TILE_OPT],
    provider: Annotated[str, _PROVIDER_OPT] = "BI",
    zl: Annotated[int, _ZL_OPT] = 16,
    out: Annotated[Path | None, _OUT_OPT] = None,
    xplane: Annotated[Path | None, _XPLANE_OPT] = None,
    global_scenery: Annotated[Path | None, _GS_OPT] = None,
    store: Annotated[Path | None, _STORE_OPT] = None,
    chunks: Annotated[Path | None, _CHUNKS_OPT] = None,
    workers: Annotated[int | None, _WORKERS_OPT] = None,
    sets: Annotated[list[str] | None, _SET_OPT] = None,
    overlay: Annotated[bool, _OVERLAY_OPT] = True,
    xp12_rasters: Annotated[bool, _XP12_OPT] = True,
    creation_agent: Annotated[str, _AGENT_OPT] = "osxp",
    encoder: Annotated[str, _ENCODER_OPT] = "auto",
    online: Annotated[
        bool, typer.Option("--online/--offline", help="probe the provider with 20 requests")
    ] = False,
    zones: Annotated[Path | None, _ZONES_OPT] = None,
    json_output: Annotated[bool, _JSON_FLAG] = False,
) -> None:
    """Estimate a build: textures, requests, MB, GB of DDS, network and compute time, disk."""
    try:
        specs = _build_specs(
            tiles=tiles, provider=provider, zl=zl, out=out, install=False, xplane=xplane,
            global_scenery=global_scenery, store=store, chunks=chunks,
            workers=workers, sets=sets or [], overlay=overlay,
            xp12_rasters=xp12_rasters, creation_agent=creation_agent, link=True,
            encoder=encoder, zones=zones,
        )  # fmt: skip
        _plan(specs, online=online, json_output=json_output, xplane=xplane)
    except OsxpError as exc:
        _err(exc)
        raise typer.Exit(EXIT_ERROR) from None


@app.command()
def install(
    pack: Annotated[
        Path,
        typer.Argument(
            help="a tile pack: zOrthoStudio_<tile>, or zOrtho4XP_<tile> built by Ortho4XP"
        ),
    ],
    xplane: Annotated[Path | None, _XPLANE_OPT] = None,
    link: Annotated[bool, typer.Option("--link/--copy", help="symlink (or copy) the pack")] = True,
    library: Annotated[Path | None, typer.Option("--library", help="library sqlite file")] = None,
    json_output: Annotated[bool, _JSON_FLAG] = False,
) -> None:
    """Link a pack into Custom Scenery, order scenery_packs.ini, record it in the library."""
    from orthostudio.install import Library, custom_scenery_dir, install_pack, pack_tile
    from orthostudio.pipeline.pack import MANIFEST_NAME, install_receipt

    try:
        xp = _resolve_xplane(xplane)
        if xp is None:
            raise OsxpError(
                "XP_DIR_NOT_FOUND",
                context={"path": "<not detected>"},
                remedy="Give --xplane <X-Plane 12 folder>.",
            )
        pack_dir = Path(pack).expanduser().resolve()
        cs = custom_scenery_dir(xp)
        tile = pack_tile(pack_dir.name)
        receipt: dict[str, Any]
        if (pack_dir / MANIFEST_NAME).is_file() and tile is not None:
            receipt = install_receipt(pack_dir, cs, tile=tile, link=link, library_path=library)
        else:
            target = install_pack(pack_dir, cs, link=link)
            receipt = {"pack": str(pack_dir), "target": str(target), "custom_scenery": str(cs)}
            if tile is not None:
                with Library(library) as lib:
                    # A pack without its manifest tells us nothing but its path. A row already
                    # there knows more, so it is left alone: this wrote "- / ortho4xp" over
                    # "BI 15 / osxp" and its artefact keys, after which Delete refused the tile
                    # for good with a reason that was not true (found in review, 2026-09-23).
                    here = [r for r in lib.list(tile=tile, kind="ortho") if r.path == pack_dir]
                    if not here:
                        lib.register(tile, "", 0, pack_dir, "ortho4xp", None)
    except OsxpError as exc:
        _err(exc)
        raise typer.Exit(EXIT_ERROR) from None
    if json_output:
        typer.echo(json.dumps(receipt, indent=1, sort_keys=True))
    else:
        typer.echo(f"installed {receipt['pack']} -> {receipt['target']}")
        if receipt.get("overlay_target"):
            typer.echo(f"overlays -> {receipt['overlay_target']}")


@app.command()
def uninstall(
    tile: Annotated[str, typer.Argument(help="tile (+46+006) or pack name (zOrthoStudio_+46+006)")],
    xplane: Annotated[Path | None, _XPLANE_OPT] = None,
    delete: Annotated[
        bool,
        typer.Option(
            "--delete",
            help="delete the tile for good, installed or not: out of X-Plane, its folder, its "
            "entry in the library and the cache space no other tile needs (a tile OrthoStudio XP "
            "did not build is never deleted)",
        ),
    ] = False,
    json_output: Annotated[bool, _JSON_FLAG] = False,
) -> None:
    """Take a tile out of X-Plane: its link, its overlay, their scenery_packs.ini lines.

    With --delete, the tile is deleted for good, as the page's Delete does.
    """
    from orthostudio.install import custom_scenery_dir, pack_tile
    from orthostudio.model import pack_dir_name
    from orthostudio.pipeline.pack import uninstall_receipt

    try:
        found = pack_tile(tile)
        if found is None:
            raise OsxpError(
                "CFG_LATLON_INVALID",
                context={"value": tile},
                message=f"{tile!r} is not a tile.",
                remedy="Give a tile such as +46+006.",
            )
        xp = _resolve_xplane(xplane)
        if delete:
            pack_dir, receipt = _delete_tile(tile, xp)
        else:
            if xp is None:
                raise OsxpError(
                    "XP_DIR_NOT_FOUND",
                    context={"path": "<not detected>"},
                    remedy="Give --xplane <X-Plane 12 folder>.",
                )
            name = pack_dir_name(found) if tile == found.name else tile
            receipt = uninstall_receipt(name, custom_scenery_dir(xp))
    except OsxpError as exc:
        _err(exc)
        raise typer.Exit(EXIT_ERROR) from None
    if json_output:
        typer.echo(json.dumps(receipt, indent=1, sort_keys=True))
        return
    if delete:
        _echo_deleted(pack_dir, receipt)
        return
    if not receipt["removed"]:
        typer.echo(f"{name} is not installed in {receipt['custom_scenery']}")
        return
    typer.echo(f"uninstalled {name}")
    if receipt["overlay_parked"]:
        typer.echo("  its overlay is parked in the pack: osxp install puts it back")
    if receipt["overlay_pack_removed"]:
        typer.echo("  yOrthoStudio_Overlays removed too: no OrthoStudio XP tile is left")


def _delete_tile(name: str, xp: Path | None) -> tuple[Path, dict[str, Any]]:
    """``osxp uninstall --delete``: the page's Delete (``delete_receipt``) on the pack of ``name``,
    a tile or a pack name.

    The library's pack first (an OrthoStudio XP build before an Ortho4XP import of the same tile).
    A tile the library does not know, built without --install, is looked for where its X-Plane link
    leads and in the OrthoStudio XP output folder.
    """
    from orthostudio.install import custom_scenery_dir, is_link, pack_tile
    from orthostudio.model import pack_dir_name
    from orthostudio.pipeline.home import default_tiles_root
    from orthostudio.pipeline.pack import MANIFEST_NAME, delete_receipt, pack_to_delete

    cs = custom_scenery_dir(xp) if xp is not None else None
    try:
        entry = pack_to_delete(name)
        pack_dir, tile = entry.path, entry.tile
    except OsxpError as exc:
        found = pack_tile(name)
        if exc.code != "SYS_WORKING_DIR_INVALID" or found is None:
            raise
        folder = pack_dir_name(found) if name == found.name else name
        tiles = default_tiles_root()
        places = [tiles / folder]
        if cs is not None and is_link(cs / folder):
            places.insert(0, Path(os.path.realpath(cs / folder)))
        pack = next((p for p in places if (p / MANIFEST_NAME).is_file()), None)
        if pack is None:
            raise OsxpError(
                "SYS_WORKING_DIR_INVALID",
                context={"path": folder},
                message=f"OrthoStudio XP knows no tile {found.name}: it is neither in the library "
                f"nor in {tiles}.",
                remedy="See the tiles OrthoStudio XP knows with osxp library.",
            ) from None
        pack_dir, tile = pack, found
    return pack_dir, delete_receipt(pack_dir, tile=tile, custom_scenery=cs)


def _echo_deleted(pack_dir: Path, receipt: dict[str, Any]) -> None:
    if receipt["removed_from_xplane"]:
        typer.echo(f"took {receipt['name']} out of X-Plane")
    elif receipt["custom_scenery"] is None:
        typer.echo(
            "X-Plane was not found, so nothing was taken out of it: if the tile was installed, "
            f"take it out with osxp uninstall {receipt['tile']} --xplane <X-Plane 12 folder>"
        )
    else:
        typer.echo(f"{receipt['name']} was not installed in X-Plane")
    if receipt["pack_deleted"]:
        typer.echo(f"deleted the tile's folder {pack_dir}")
    else:
        typer.echo(f"the tile's folder {pack_dir} was already gone")
    typer.echo(f"{receipt['tile']} is no longer in the library")
    typer.echo(f"freed {_size(receipt['freed_bytes'])} of disk space")
    if receipt["warning"]:
        typer.echo(f"warning: {receipt['warning']}", err=True)


def _size(n: int) -> str:
    for unit, scale in (("GB", 1e9), ("MB", 1e6), ("kB", 1e3)):
        if n >= scale:
            return f"{n / scale:.1f} {unit}"
    return f"{n} B"


@app.command()
def clean(
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="say what would be freed, delete nothing")
    ] = False,
    images: Annotated[
        bool,
        typer.Option(
            "--images",
            help="also empty the imagery cache (downloaded again if needed), but for the pieces "
            "of the tiles filed outside the workshop, which --filed deletes",
        ),
    ] = False,
    relief: Annotated[
        bool,
        typer.Option(
            "--relief", help="also empty the elevation cells (downloaded again if needed)"
        ),
    ] = False,
    filed: Annotated[
        bool,
        typer.Option(
            "--filed",
            help="also delete the cache of the tiles filed outside the workshop but their meshes, "
            "which their neighbours read (the tiles stay whole; building them again downloads "
            "their images again)",
        ),
    ] = False,
    apart: Annotated[
        bool,
        typer.Option(
            "--apart",
            help="also delete the cache's copy of the images of the tiles on another disk or "
            "partition, which hold their own (the tiles stay whole; building one again prepares "
            "its images again from the downloaded pieces, or downloads them again if --images "
            "deleted them, now or later)",
        ),
    ] = False,
    compact: Annotated[
        bool,
        typer.Option(
            "--compact",
            help="keep the relief and the mesh in one form, OrthoStudio XP's, now and for the "
            "tiles built later: a version before this one can no longer use the cache, and going "
            "back to one is emptying the cache folder (not part of --all); refused while a build "
            "runs",
        ),
    ] = False,
    everything: Annotated[
        bool,
        typer.Option(
            "--all",
            help="free all the space OrthoStudio XP can give back: every built result no tile on "
            "disk needs, even from a build that just ended, plus the downloaded image pieces, the "
            "map cache, the elevation cells, the cache of the tiles filed outside the workshop "
            "but their meshes, which their neighbours read (a tile built again downloads them "
            "again), and the cache's copy of the images of the tiles on another disk; refused "
            "while a build runs",
        ),
    ] = False,
    store: Annotated[Path | None, _STORE_OPT] = None,
    chunks: Annotated[Path | None, _CHUNKS_OPT] = None,
    json_output: Annotated[bool, _JSON_FLAG] = False,
) -> None:
    """Free the disk space the cache holds for no pack (superseded or abandoned builds)."""
    from orthostudio.clean import GRACE_S
    from orthostudio.clean import clean as run_clean
    from orthostudio.dem.sources import default_elevation_dir
    from orthostudio.graph import Store
    from orthostudio.install.library import default_library_path
    from orthostudio.pipeline.home import (
        default_chunks_root,
        default_mapcache_root,
        default_store_root,
        default_tiles_root,
    )

    store_root = store or default_store_root()
    if (everything or filed or apart or compact) and store_root.is_dir():
        # Without the hour of grace, a build running now could lose what it is about to use; and
        # the image pieces of a tile filed outside have none: a build of it may be fetching them.
        # The images of a tile on another disk are what its build may be laying now. A build
        # running may be reading the second form a compaction trims (Triangle4XP the relief's .alt).
        with Store(store_root) as st:
            busy = sorted(st.building_pids())
        if busy:
            asked = {"--all": everything, "--filed": filed, "--apart": apart, "--compact": compact}
            again = " ".join(flag for flag, on in asked.items() if on)  # none of them lost
            typer.echo(
                f"a build is running (process {', '.join(map(str, busy))}): nothing was deleted. "
                f"Wait for it to finish (or stop it), then run osxp clean {again} again.",
                err=True,
            )
            raise typer.Exit(EXIT_ERROR)
    report = run_clean(
        store_root,
        chunks or default_chunks_root(),
        library_path=default_library_path(),
        tiles_root=default_tiles_root(),
        images=images or everything,
        dry_run=dry_run,
        grace_s=0.0 if everything else GRACE_S,
        mapcache_root=default_mapcache_root(),
        elevation_root=default_elevation_dir(),
        relief=relief or everything,
        filed=filed or everything,
        apart=apart or everything,
        compact=compact,
    )
    if json_output:
        typer.echo(json.dumps(report.to_dict(), indent=1))
        return
    verb = "would free" if dry_run else "freed"
    typer.echo(f"kept what {len(report.packs)} pack(s) need: {report.kept} artefact(s)")
    typer.echo(
        f"{'would remove' if dry_run else 'removed'} {report.removed} artefact(s) no pack needs: "
        f"{verb} {_size(report.freed_bytes)}"
    )
    if report.doubles_files:
        typer.echo(
            f"textures and DSF of the workshop's tiles held as copies of the cache's own: "
            f"{report.doubles_files}, {verb} {_size(report.doubles_bytes)} (made one file with "
            "the cache's, the same bytes)"
        )
    if report.images_removed:
        but = (
            ", but for the pieces of the tiles filed outside the workshop (--filed)"
            if report.filed_images_bytes and not report.filed_removed
            else ""
        )
        typer.echo(f"imagery cache emptied{but}: freed {_size(report.images_bytes)}")
    elif images or everything:
        typer.echo(f"imagery cache: {verb} {_size(report.images_bytes)}")
    else:
        typer.echo(
            f"imagery cache: {_size(report.images_bytes)}, kept (--images empties it; a texture "
            "rebuilt later downloads its images again)"
        )
    if report.relief_removed:
        typer.echo(f"elevation cells emptied: freed {_size(report.relief_bytes)}")
    elif relief or everything:
        typer.echo(f"elevation cells: {verb} {_size(report.relief_bytes)}")
    else:
        typer.echo(
            f"elevation cells: {_size(report.relief_bytes)}, kept (--relief empties them; a tile "
            "built later downloads them again, which is far quicker than its images)"
        )
    if report.apart_removed:
        typer.echo(
            f"cache's copy of the images of the {report.apart_tiles} tile(s) on another disk: "
            f"freed {_size(report.apart_bytes)}"
        )
    elif apart or everything:
        typer.echo(
            f"cache's copy of the images of the {report.apart_tiles} tile(s) on another disk: "
            f"{verb} {_size(report.apart_bytes)}"
        )
    elif report.apart_bytes:
        typer.echo(
            f"cache's copy of the images of the {report.apart_tiles} tile(s) on another disk: "
            f"{_size(report.apart_bytes)}, kept (--apart deletes it; the tiles stay whole, and "
            "building one again prepares its images again from the downloaded pieces, or "
            "downloads them again if those were deleted)"
        )
    trimming = report.compacted or compact
    would = dry_run and not report.compacted and store_root.is_dir()
    if compact and (report.compacted_now or would):
        typer.echo(
            f"{'would compact' if dry_run else 'compacted'} the cache: the relief and the mesh "
            "are kept in one form; a version before this one can no longer use it"
        )
    elif compact and report.compacted:
        typer.echo("the cache is compacted already: the relief and the mesh are kept in one form")
    elif compact:  # no cache yet: nothing compacted, the first build makes one in both forms
        typer.echo(f"no cache in {store_root}: nothing to compact")
    if report.twice_files and trimming:
        typer.echo(
            f"relief and mesh files kept in a second form: {report.twice_files}, {verb} "
            f"{_size(report.twice_bytes)} (the form OrthoStudio XP reads stays)"
        )
    elif report.twice_files:
        typer.echo(
            f"relief and mesh files kept in a second form, which older versions read: "
            f"{report.twice_files}, {_size(report.twice_bytes)}, kept (--compact keeps one form: "
            "a version before this one can no longer use the cache, and going back to one is "
            "emptying the cache folder)"
        )
    # a tile filed on another disk has its images in both lines: counted once
    filed_share = report.filed_apart_bytes if apart or everything else report.filed_bytes
    filed_cache = filed_share + report.filed_images_bytes
    if report.filed_removed:
        typer.echo(
            f"cache of the {report.filed_tiles} tile(s) filed outside the workshop: freed "
            f"{_size(filed_cache)}"
        )
    elif filed or everything:
        typer.echo(
            f"cache of the {report.filed_tiles} tile(s) filed outside the workshop: {verb} "
            f"{_size(filed_cache)}"
        )
    elif report.filed_tiles and filed_cache:  # tiles of a data folder chosen before have none here
        typer.echo(
            f"cache of the {report.filed_tiles} tile(s) filed outside the workshop: "
            f"{_size(filed_cache)}, kept (--filed deletes it; the tiles stay whole, and building "
            "them again downloads their images again)"
        )
    if everything:
        total = (
            report.freed_bytes
            + report.doubles_bytes
            + report.apart_bytes
            + (report.twice_bytes if trimming else 0)
            + report.images_bytes
            + report.relief_bytes
            + filed_cache
        )
        typer.echo(f"in total: {verb} {_size(total)}")


@app.command("import-ortho4xp")
def import_ortho4xp(
    folder: Annotated[
        Path,
        typer.Argument(
            help="the Ortho4XP folder (the one holding Ortho4XP.py), or any folder of photo tiles"
        ),
    ],
    library: Annotated[Path | None, typer.Option("--library", help="library sqlite file")] = None,
    json_output: Annotated[bool, _JSON_FLAG] = False,
) -> None:
    """List the tiles an Ortho4XP folder built (Tiles/, custom build dir) in the library, as
    Ortho4XP's: OrthoStudio XP shows them and never deletes them."""
    from orthostudio.install import Library

    folder = Path(folder).expanduser()
    try:
        with Library(library) as lib:
            rows = lib.import_ortho4xp(folder)
    except OsxpError as exc:
        _err(exc)
        raise typer.Exit(EXIT_ERROR) from None
    if json_output:
        typer.echo(json.dumps([_library_row(r) for r in rows], indent=1))
    else:
        typer.echo(f"{len(rows)} pack(s) registered from {folder}")
        for r in rows:
            typer.echo(f"  {r.tile.name} {r.kind} {r.provider}{r.zl or ''} {r.path}")


def _library_row(r: Any) -> dict[str, Any]:
    return {
        "tile": r.tile.name,
        "kind": r.kind,
        "provider": r.provider,
        "zl": r.zl,
        "path": str(r.path),
        "built_by": r.built_by,
        "keys": r.keys,
        "registered_at": r.registered_at,
        "updated_at": r.updated_at,
    }


@app.command()
def library(
    library: Annotated[Path | None, typer.Option("--library", help="library sqlite file")] = None,
    json_output: Annotated[bool, _JSON_FLAG] = False,
) -> None:
    """List the packs known to OrthoStudio XP (built by OrthoStudio XP or imported
    from Ortho4XP)."""
    from orthostudio.install import Library

    with Library(library) as lib:
        rows = lib.list()
    if json_output:
        typer.echo(json.dumps([_library_row(r) for r in rows], indent=1))
        return
    if not rows:
        typer.echo("library is empty (osxp build --install, osxp install, osxp import-ortho4xp)")
        return
    for r in rows:
        level = f"{r.provider}{r.zl}" if r.provider else "-"
        typer.echo(f"{r.tile.name}  {r.kind:<8} {level:<8} {r.built_by:<8} {r.path}")


_HEX = re.compile(r"^[0-9a-f]{8,64}$")


def _find_key(store: Any, target: str) -> str | None:
    """A full key, a prefix, or a path (artefact, file inside one, pack directory)."""
    p = Path(target).expanduser()
    if p.exists():
        for cand in (p, *p.parents):
            if _HEX.match(cand.name) and len(cand.name) == 64 and store.info(cand.name):
                return cand.name
        return None
    if _HEX.match(target):
        if len(target) == 64:
            return target if store.info(target) else None
        matches = [i.key for i in store.iter_artifacts() if i.key.startswith(target)]
        return matches[0] if len(matches) == 1 else None
    return None


@app.command()
def why(
    target: Annotated[str, typer.Argument(help="artefact key (or prefix), store path or pack dir")],
    store: Annotated[Path | None, _STORE_OPT] = None,
    depth: Annotated[int, typer.Option("--depth", help="levels of inputs to expand")] = 1,
) -> None:
    """Explain where an artefact comes from: rule, params, inputs, dependents (Store.why)."""
    from orthostudio.graph import Store
    from orthostudio.pipeline import default_store_root
    from orthostudio.pipeline.pack import MANIFEST_NAME, PackManifest

    with Store(store or default_store_root()) as st:
        p = Path(target).expanduser()
        manifest = p / MANIFEST_NAME if p.is_dir() else (p if p.name == MANIFEST_NAME else None)
        if manifest is not None and manifest.is_file():
            m = PackManifest.from_toml(manifest.read_text(encoding="utf-8"))
            typer.echo(f"pack {m.tile} {m.provider}{m.zl} ({manifest})")
            for name in ("dsf", "textures", "overlay", "masks", "mesh", "vectors", "xp12"):
                e = m.artefacts.get(name)
                if e is None:
                    continue
                typer.echo(f"\n[{name}]")
                if st.info(e.key):
                    typer.echo(st.explain(e.key, depth=depth))
                else:
                    typer.echo(f"  {e.rule} key {e.key[:16]} is no longer in the store")
            return
        key = _find_key(st, target)
        if key is None:
            typer.echo(f"error: no artefact matches {target!r} in {st.root}", err=True)
            raise typer.Exit(EXIT_ERROR)
        typer.echo(st.explain(key, depth=depth))


@app.command()
def serve(
    port: Annotated[int, typer.Option("--port", help="loopback port")] = 8641,
    open_browser: Annotated[
        bool, typer.Option("--open/--no-open", help="open the page in a browser")
    ] = True,
    ui_dir: Annotated[
        Path | None, typer.Option("--ui-dir", help="page directory (default: the bundled one)")
    ] = None,
    check: Annotated[
        bool,
        typer.Option("--check", help="start, read /api/status, stop (what CI runs)"),
    ] = False,
    quit_when_closed: Annotated[
        bool,
        typer.Option(
            "--quit-when-closed",
            help="stop 5 min after the last page closed, unless a build runs (what the app runs)",
        ),
    ] = False,
    mock: Annotated[
        bool,
        typer.Option("--mock", help="open the page with made-up data (no build, no network)"),
    ] = False,
) -> None:
    """Serve the page and the local API on 127.0.0.1 (never another address)."""
    from orthostudio.api import serve as serve_mod

    if check:
        try:
            status = serve_mod.check(port=port, ui_dir=ui_dir)
        except OsxpError as exc:
            _err(exc)
            raise typer.Exit(EXIT_ERROR) from None
        typer.echo(json.dumps(status, indent=1, sort_keys=True))
        if status.get("page_status") != 200:
            typer.echo(f"error: the page answered {status.get('page_status')}", err=True)
            raise typer.Exit(EXIT_ERROR)
        return
    code = serve_mod.main(
        port=port,
        open_browser=open_browser,
        ui_dir=ui_dir,
        quit_when_closed=quit_when_closed,
        mock=mock,
    )
    if code:
        raise typer.Exit(code)


# -- LiDAR terrain meshes (redzikowski.com/msfs-map -> X-Plane 12) --------------------------

lidar_app = typer.Typer(
    no_args_is_help=True,
    help="LiDAR terrain meshes (from Adam Rędzikowski's redzikowski.com/msfs-map catalog).",
)
app.add_typer(lidar_app, name="lidar")


@lidar_app.command("list")
def lidar_list(
    tile: Annotated[
        str | None, typer.Option("--tile", help="Filter by 1-degree tile (+45+006)")
    ] = None,
    tier: Annotated[
        str, typer.Option("--tier", help="Preferred tier: lo (5-10 m) or hi (1-2 m)")
    ] = "lo",
    installed: Annotated[
        bool, typer.Option("--installed", help="Show installed packs only")
    ] = False,
    refresh: Annotated[
        bool, typer.Option("--refresh", help="Refresh catalog from redzikowski.com")
    ] = False,
    lidar_dir: Annotated[
        Path | None, typer.Option("--lidar-dir", help="LiDAR cache folder")
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Machine-readable JSON output")
    ] = False,
) -> None:
    """List available or installed LiDAR terrain packs (redzikowski.com/msfs-map)."""
    from orthostudio.dem.redzikowski import Tier, list_installed, load_catalog
    from orthostudio.model import TileRef

    if installed:
        pkgs = list_installed(lidar_dir)
        if json_output:
            typer.echo(json.dumps({k: v.to_dict() for k, v in pkgs.items()}, indent=1))
            return
        if not pkgs:
            typer.echo("No LiDAR packs installed.")
            return
        for rec in pkgs.values():
            typer.echo(
                f"{rec.id:24s} v{rec.version or '-':8s} tiles={','.join(rec.tiles)}  {rec.title}"
            )
        return

    chosen_tier: Tier = "hi" if tier == "hi" else "lo"
    try:
        catalog = load_catalog(lidar_dir, force_refresh=refresh)
    except OsxpError as exc:
        _err(exc)
        raise typer.Exit(EXIT_ERROR) from None

    if tile is not None:
        lat, lon = parse_tile(tile)
        items = catalog.packages_for_tile(TileRef(lat=lat, lon=lon), prefer_tier=chosen_tier)
    else:
        items = catalog.for_tier(chosen_tier)

    if json_output:
        typer.echo(json.dumps([p.to_dict() for p in items], indent=1))
        return
    for p in items:
        mb = p.total_bytes / 1e6
        typer.echo(
            f"{p.id:24s} v{p.version or '-':7s} {mb:6.0f} MB  best={p.best_res_m:g}m  {p.title}"
        )


@lidar_app.command("install")
def lidar_install(
    package_id: Annotated[str, typer.Argument(help="Package ID from `orthostudio lidar list`")],
    posts: Annotated[
        int | None,
        typer.Option("--posts", help="Output DEM posts per degree (default: auto by tier)"),
    ] = None,
    build_live: Annotated[
        bool,
        typer.Option("--build-live/--no-build-live", help="Build Live mesh squares after install"),
    ] = False,
    base_dem: Annotated[str, typer.Option("--base-dem", help="Base DEM for Live build")] = "COP30",
    curvature_tol: Annotated[
        float, typer.Option("--curvature-tol", help="Mesh curvature tolerance (m)")
    ] = 1.0,
    limit_tris: Annotated[
        float, typer.Option("--limit-tris", help="Triangle budget (millions)")
    ] = 4.0,
    lidar_dir: Annotated[
        Path | None, typer.Option("--lidar-dir", help="LiDAR cache folder")
    ] = None,
    xplane: Annotated[Path | None, typer.Option("--xplane", help="X-Plane 12 folder")] = None,
) -> None:
    """Download and convert a LiDAR pack from redzikowski.com/msfs-map."""
    from orthostudio.dem.redzikowski import install_package, load_catalog

    try:
        catalog = load_catalog(lidar_dir)
    except OsxpError as exc:
        _err(exc)
        raise typer.Exit(EXIT_ERROR) from None

    pkg = catalog.packages.get(package_id)
    if pkg is None:
        typer.echo(f"error: unknown LiDAR package {package_id!r}", err=True)
        raise typer.Exit(EXIT_MISSING)

    typer.echo(
        f"Downloading {pkg.title} ({pkg.id} v{pkg.version}, {pkg.total_bytes / 1e6:.0f} MB)..."
    )
    try:
        rec = install_package(pkg, lidar_dir, posts_per_degree=posts)
    except OsxpError as exc:
        _err(exc)
        raise typer.Exit(EXIT_ERROR) from None
    typer.echo(f"Installed {rec.id} ({len(rec.tiles)} tile(s): {', '.join(rec.tiles)})")

    if build_live:
        _build_live_tiles(
            rec.tiles,
            lidar_dir=lidar_dir,
            base_dem=base_dem,
            curvature_tol=curvature_tol,
            limit_tris=limit_tris,
            xplane=xplane,
        )


@lidar_app.command("import")
def lidar_import(
    source: Annotated[Path, typer.Argument(help="Local MSFS 2024 LiDAR folder or .zip archive")],
    package_id: Annotated[str | None, typer.Option("--id", help="Package ID override")] = None,
    posts: Annotated[int, typer.Option("--posts", help="Output DEM posts per degree")] = 21_600,
    build_live: Annotated[
        bool,
        typer.Option("--build-live/--no-build-live", help="Build Live mesh squares after import"),
    ] = False,
    base_dem: Annotated[str, typer.Option("--base-dem", help="Base DEM for Live build")] = "COP30",
    curvature_tol: Annotated[
        float, typer.Option("--curvature-tol", help="Mesh curvature tolerance (m)")
    ] = 1.0,
    limit_tris: Annotated[
        float, typer.Option("--limit-tris", help="Triangle budget (millions)")
    ] = 4.0,
    lidar_dir: Annotated[
        Path | None, typer.Option("--lidar-dir", help="LiDAR cache folder")
    ] = None,
    xplane: Annotated[Path | None, typer.Option("--xplane", help="X-Plane 12 folder")] = None,
) -> None:
    """Import an already-downloaded MSFS 2024 LiDAR folder or .zip archive."""
    from orthostudio.dem.redzikowski import import_local_package

    try:
        rec = import_local_package(source, lidar_dir, package_id=package_id, posts_per_degree=posts)
    except OsxpError as exc:
        _err(exc)
        raise typer.Exit(EXIT_ERROR) from None
    typer.echo(f"Imported {rec.id} ({len(rec.tiles)} tile(s): {', '.join(rec.tiles)})")

    if build_live:
        _build_live_tiles(
            rec.tiles,
            lidar_dir=lidar_dir,
            base_dem=base_dem,
            curvature_tol=curvature_tol,
            limit_tris=limit_tris,
            xplane=xplane,
        )


@lidar_app.command("build")
def lidar_build(
    tile: Annotated[str, typer.Argument(help="1-degree tile to build for Live (+45+006)")],
    base_dem: Annotated[
        str, typer.Option("--base-dem", help="Base DEM (COP30, View, XP12)")
    ] = "COP30",
    curvature_tol: Annotated[
        float, typer.Option("--curvature-tol", help="Mesh curvature tolerance (m)")
    ] = 1.0,
    limit_tris: Annotated[
        float, typer.Option("--limit-tris", help="Triangle budget (millions)")
    ] = 4.0,
    lidar_dir: Annotated[
        Path | None, typer.Option("--lidar-dir", help="LiDAR cache folder")
    ] = None,
    xplane: Annotated[Path | None, typer.Option("--xplane", help="X-Plane 12 folder")] = None,
) -> None:
    """Build a Live-compatible LiDAR mesh square into regions/z_lidar_mesh."""
    lat, lon = parse_tile(tile)
    from orthostudio.model import TileRef

    _build_live_tiles(
        (TileRef(lat=lat, lon=lon).name,),
        lidar_dir=lidar_dir,
        base_dem=base_dem,
        curvature_tol=curvature_tol,
        limit_tris=limit_tris,
        xplane=xplane,
    )


@lidar_app.command("remove")
def lidar_remove(
    package_id: Annotated[str, typer.Argument(help="Installed package ID to remove")],
    lidar_dir: Annotated[
        Path | None, typer.Option("--lidar-dir", help="LiDAR cache folder")
    ] = None,
    live_dir: Annotated[Path | None, typer.Option("--live-dir", help="Live root folder")] = None,
) -> None:
    """Uninstall a LiDAR pack and prune any unbacked Live mesh squares."""
    from orthostudio.dem.redzikowski import remove_package
    from orthostudio.live.lidarsquares import prune_unbacked_squares

    if not remove_package(package_id, lidar_dir):
        typer.echo(f"error: LiDAR package {package_id!r} is not installed", err=True)
        raise typer.Exit(EXIT_MISSING)
    if live_dir is not None:
        pruned = prune_unbacked_squares(live_dir, lidar_dir)
    else:
        from orthostudio.live.pack import live_root

        pruned = prune_unbacked_squares(live_root(), lidar_dir)
    typer.echo(
        f"Removed {package_id}" + (f" (pruned Live squares: {', '.join(pruned)})" if pruned else "")
    )


def _build_live_tiles(
    tile_names: tuple[str, ...],
    *,
    lidar_dir: Path | None,
    base_dem: str,
    curvature_tol: float,
    limit_tris: float,
    xplane: Path | None,
) -> None:
    from orthostudio.install.xplane import global_scenery_dir as xp_global_scenery
    from orthostudio.live.lidarsquares import build_lidar_square
    from orthostudio.live.pack import live_root
    from orthostudio.live.scenery import find_xplane
    from orthostudio.model import TileRef

    xp_dir: Path | None = None
    gs_dir: Path | None = None
    try:
        xp_dir = find_xplane(xplane)
        gs_dir = xp_global_scenery(xp_dir)
    except OsxpError:
        pass

    lroot = live_root()
    for name in tile_names:
        tref = TileRef.parse(name)
        typer.echo(f"Building Live LiDAR mesh square {tref.name} (base={base_dem})...")
        try:
            res = build_lidar_square(
                tref,
                lroot,
                lidar_root=lidar_dir,
                base_dem=base_dem,
                curvature_tol=curvature_tol,
                limit_tris=limit_tris,
                global_scenery_dir=gs_dir,
                xplane_dir=xp_dir,
            )
        except OsxpError as exc:
            _err(exc)
            raise typer.Exit(EXIT_ERROR) from None
        typer.echo(
            f"  wrote {res.dsf} ({res.triangles:,} tris, {res.nodes:,} nodes"
            f" in {res.elapsed_s:.1f}s)"
        )


def main() -> None:
    app()


if __name__ == "__main__":
    main()
