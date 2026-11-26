# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The night textures of a tile: its towns' lights, which X-Plane adds to the photo at night.

Drawn as Live draws them (:mod:`orthostudio.live.night`), at full strength, a night texture for
each photo of the land holding a light. The terrain files name them at Live's strength, their
``LUMINANCE`` line (:data:`orthostudio.live.night.LUMINANCE`): a change of it rewrites those
lines alone (:func:`set_strength`), never the textures.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import sqlite3
import tempfile
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent.futures import ProcessPoolExecutor
from contextvars import ContextVar
from multiprocessing import get_context
from pathlib import Path
from typing import Any

from orthostudio.dem.rule import xp12_dsfs_of
from orthostudio.dem.xplane import XP12_INPUTS, xp12_squares
from orthostudio.errors import OsxpError
from orthostudio.fsutil import atomic_write_bytes
from orthostudio.graph import Rule, RuleParams, RunContext, rule
from orthostudio.home import data_root
from orthostudio.model import TileRef
from orthostudio.parentwatch import leave_with_parent
from orthostudio.pipeline.pack import (
    MANIFEST_NAME,
    PackManifest,
    night_listed,
    read_manifest,
    sweep_night,
    write_manifest,
)
from orthostudio.textures.ter import (
    NIGHT_FOLDER,
    TerKind,
    night_name,
    photo_of,
    ter_kind,
    with_night_of,
)

log = logging.getLogger(__name__)

MAX_WORKERS = 8
BASE_MB = 300
WORKER_MB = 300
"""A drawing process: a 1024 px texture's float copies; the roads are read apart."""
BUDGET_SHARE = 2
"""The night of a tile takes at most half of the RAM budget, as the masks do."""
TILES_AT_ONCE = 2
"""Tiles whose night the Library draws at once, each with its processes: four tiles of 306 to 108
night textures took 20.8 s and 21.7 s one after the other, 14.6 s and 15.0 s two at a time, 13.5 s
four at a time (M4 Pro, 14 cores, at rest, 2026-11-26). Two takes nearly all of it with half the
processes; their two halves of the RAM budget fill it."""

_WORKERS: ContextVar[int] = ContextVar("night_workers", default=1)
_FETCHING = threading.Lock()
_WRITING = threading.Lock()
"""A tile's night lines, files and manifest written by one at a time: Live's strength
(:func:`set_strength`, as Live's settings are saved) beside the Library's night (:func:`add_night`,
:func:`remove_night`)."""


@contextlib.contextmanager
def night_job(workers: int) -> Iterator[None]:
    """The processes :func:`_tile_night` may start, for the node that runs it."""
    token = _WORKERS.set(max(1, workers))
    try:
        yield
    finally:
        _WORKERS.reset(token)


class NightParams(RuleParams):
    tile: str


def land_textures(dsf_dir: Path) -> list[str]:
    """The photo of each land terrain file of a DSF artefact, by file name, sorted."""
    names = {
        photo_of(ter.read_text(encoding="ascii", errors="replace"))
        for ter in (Path(dsf_dir) / "terrain").glob("*.ter")
        if ter_kind(ter.name) is TerKind.LAND
    }
    return sorted(n for n in names if n)


# -- the grid ----------------------------------------------------------------------------------


def grids_folder() -> Path:
    """Where the grids Live has not got are downloaded, in the data folder."""
    return data_root() / "night"


def find_grid(tile: TileRef) -> Path | None:
    """The square's grid among Live's (its regions', its own) and those downloaded here."""
    from orthostudio.live import osxpregions
    from orthostudio.live.nightwork import grid_dirs
    from orthostudio.live.pack import live_root

    root = live_root()
    regions = [osxpregions.mesh_dir(root, r) for r in sorted(osxpregions.installed(root))]
    file = f"{tile.name}.png"
    dirs = [*grid_dirs(regions), grids_folder()]
    return next((d / file for d in dirs if (d / file).is_file()), None)


def grid_of(tile: TileRef) -> Path | None:
    """The square's grid; where none is here, its region's downloaded once into the data folder;
    None for a square without one (the open sea)."""
    from orthostudio.live import osxpregions
    from orthostudio.live.aoregions import InstallError
    from orthostudio.live.meshmap import region_of

    with _FETCHING:  # the squares of a batch: their region's grids downloaded once
        found = find_grid(tile)
        region = region_of(tile.lat + 0.5, tile.lon + 0.5)
        folder = grids_folder()
        done = folder / f".{region}.done"  # its region's grids are all there
        if found is None and region is not None and not done.exists():
            try:
                osxpregions.night_grids(region, folder)
                done.touch()
            except (InstallError, osxpregions.CatalogError, OSError) as exc:
                raise OsxpError(
                    "TEX_NIGHT_GRIDS_FAILED", context={"region": region, "reason": str(exc)}
                ) from exc
            found = find_grid(tile)
    return found


# -- the night textures ---------------------------------------------------------------------------


def _draw(job: tuple[str, str, list[str], str | None]) -> tuple[str, bool]:
    """In a drawing process: the night texture of one texture, at full strength, the roads read in
    a process of their own."""
    from orthostudio.live.nightwork import make_night

    pack, name, dsfs, grid = job
    return name, make_night(Path(pack), name, 0, dsfs, grid, 1.0, apart=True)


def draw_night(
    tile: TileRef,
    textures: Iterable[str],
    roads: Mapping[tuple[int, int], Path],
    work: Path,
    workers: int,
) -> list[str]:
    """The night texture of each of ``textures`` (photos of the land) holding a light, drawn in
    ``work``'s ``textures_night``, from X-Plane's roads of the squares it covers (``roads``, by
    square) and the square's grid; returns their names. The one drawing of a build's night and of
    the Library's (:func:`add_night`)."""
    from orthostudio.live.evict import tiles_of
    from orthostudio.live.geo import parse_texture_name

    grid = grid_of(tile)
    jobs = []
    for name in textures:
        tex = parse_texture_name(name)
        if tex is not None:
            dsfs = [str(roads[sq]) for sq in sorted(tiles_of(tex)) if sq in roads]
            jobs.append((str(work), name, dsfs, str(grid) if grid else None))
    workers = min(max(1, workers), max(1, len(jobs)))
    if workers == 1:
        results = [_draw(job) for job in jobs]
    else:
        context = get_context("spawn")
        with ProcessPoolExecutor(
            workers, mp_context=context, initializer=leave_with_parent
        ) as pool:
            results = list(pool.map(_draw, jobs, chunksize=4))
    return [night_name(name) for name, lit in results if lit]


def _tile_night(ctx: RunContext) -> None:
    """``textures_night/<texture>_LIT.dds`` of each texture of the land with a light."""
    params = ctx.params
    assert isinstance(params, NightParams)
    tile = TileRef.parse(params.tile)
    work = ctx.scratch / "night"
    textures = land_textures(ctx.input_path("dsf"))
    made = draw_night(tile, textures, xp12_dsfs_of(ctx, tile), work, _WORKERS.get())
    folder = ctx.out / NIGHT_FOLDER
    folder.mkdir()
    for name in made:
        os.replace(work / NIGHT_FOLDER / name, folder / name)


TILE_NIGHT: Rule = rule(
    name="tile.night",
    version=1,
    params=NightParams,
    inputs=("dsf", *XP12_INPUTS),
    ram_mb=BASE_MB,
    kind="dir",
)(_tile_night)


# -- the strength --------------------------------------------------------------------------------


def luminance(settings: Any = None) -> int:
    """The ``LUMINANCE`` Live's night lights ask for (its settings, read when not given); 0 when
    they are off."""
    from orthostudio.live.night import LUMINANCE
    from orthostudio.live.settings import load_settings

    settings = load_settings() if settings is None else settings
    return LUMINANCE[settings.night_light] if settings.night else 0


def _name_night(pack_dir: Path, lum: int) -> bool:
    """The land terrain files of ``pack_dir`` naming the night textures it holds at ``lum``, none
    at 0 (:func:`with_night_of`); True when one changed."""
    lit = {p.name for p in (Path(pack_dir) / NIGHT_FOLDER).glob("*_LIT.dds")}
    changed = False
    for ter in sorted((Path(pack_dir) / "terrain").glob("*.ter")):
        text = ter.read_bytes().decode("ascii")
        new = with_night_of(text, ter_kind(ter.name), lit, lum)
        if new != text:
            atomic_write_bytes(ter, new.encode("ascii"))
            changed = True
    return changed


def _noted(pack_dir: Path, change: Callable[[PackManifest], None]) -> None:
    """``change`` made to the manifest of ``pack_dir``, written when it changed something, its date
    kept: the Library's « built on », which neither the strength nor the night moves."""
    path = Path(pack_dir) / MANIFEST_NAME
    manifest = read_manifest(pack_dir)
    before = manifest.to_toml()
    change(manifest)
    if manifest.to_toml() != before:
        when = path.stat()
        write_manifest(pack_dir, TileRef.parse(manifest.tile), manifest)
        os.utime(path, ns=(when.st_atime_ns, when.st_mtime_ns))


def _night_lines(pack_dir: Path, lum: int) -> bool:
    """The land terrain files of ``pack_dir`` naming their night texture at ``lum``, and its
    manifest saying so; True when one changed."""

    def strength(manifest: PackManifest) -> None:
        if manifest.files.get("night"):
            manifest.files["night_lum"] = lum

    changed = _name_night(pack_dir, lum)
    with contextlib.suppress(OSError, ValueError, KeyError):
        _noted(pack_dir, strength)
    return changed


def set_strength(pack_dirs: Iterable[Path], lum: int) -> int:
    """Live's strength given to every tile of ``pack_dirs`` holding night textures; returns the
    tiles changed. One that cannot be written keeps what it had and the others go on."""
    tiles = 0
    for pack_dir in pack_dirs:
        if not (Path(pack_dir) / NIGHT_FOLDER).is_dir():
            continue
        try:
            with _WRITING:
                tiles += _night_lines(pack_dir, lum)
        except (OSError, UnicodeDecodeError) as exc:
            log.warning("the night lights of %s keep their strength: %s", pack_dir, exc)
    return tiles


def library_strength(lum: int) -> int:
    """``lum`` given to the tiles of the Library; returns the tiles changed."""
    from orthostudio.install import Library

    try:
        with Library() as lib:
            dirs = [e.path for e in lib.list(kind="ortho")]
    except sqlite3.Error as exc:
        log.warning("the Library could not be read: %s", exc)
        return 0
    return set_strength(dirs, lum)


# -- the Library's night -------------------------------------------------------------------------


def global_roads(global_scenery: Path | None, tile: TileRef) -> dict[tuple[int, int], Path]:
    """X-Plane's Global Scenery DSF of each square of the tile's block that X-Plane has, by square,
    read in X-Plane's folder: a build's night inputs (``xp12_squares``)."""
    from orthostudio.dsf.xp12 import global_scenery_dsf

    out: dict[tuple[int, int], Path] = {}
    if global_scenery is None:
        return out
    for square in xp12_squares(tile).values():
        path = global_scenery_dsf(global_scenery, square)
        if path.is_file():
            out[(square.lat, square.lon)] = path
    return out


def add_night(pack_dir: Path, *, global_scenery: Path | None, workers: int) -> int:
    """Night textures given to a tile already built, in its own folder (the Library's *Night*,
    2026-11-26): drawn as a build draws them (:func:`draw_night`), from the photos its terrain
    files name, named at Live's strength, its manifest saying so (``built.night_textures``: built
    again from the Library, it keeps them). Nothing else of the tile changes: no photo, no mesh.
    Refused before anything is written when X-Plane's own scenery of the square is not there: its
    roads are the lights (``DSF_GLOBAL_SCENERY_MISSING``). Drawn aside in the folder first, so a
    tile stopped meanwhile stays as it was. Returns how many night textures it holds."""
    pack_dir = Path(pack_dir)
    tile = TileRef.parse(read_manifest(pack_dir).tile)
    roads = global_roads(global_scenery, tile)
    if (tile.lat, tile.lon) not in roads:
        raise OsxpError("DSF_GLOBAL_SCENERY_MISSING", context={"tile": tile.name})
    for left in pack_dir.glob(".night-*"):  # a drawing cut short (Quit) left it
        shutil.rmtree(left, ignore_errors=True)
    lum = luminance()
    folder = pack_dir / NIGHT_FOLDER
    with tempfile.TemporaryDirectory(
        prefix=".night-", dir=pack_dir, ignore_cleanup_errors=True
    ) as aside:
        work = Path(aside)
        made = draw_night(tile, land_textures(pack_dir), roads, work, workers)
        with _WRITING:
            if made:
                folder.mkdir(exist_ok=True)
            for name in made:
                os.replace(work / NIGHT_FOLDER / name, folder / name)
            sweep_night(folder, made)  # every one in place: only now what is no longer lit goes

            def note(manifest: PackManifest) -> None:
                manifest.files.pop("night", None)
                manifest.files.pop("night_lum", None)
                manifest.files.update(night_listed(len(made), lum))
                manifest.built["night_textures"] = True

            _noted(pack_dir, note)
            _name_night(pack_dir, lum)
    return len(made)


def remove_night(pack_dir: Path) -> None:
    """A tile's night textures taken out of its folder: its terrain files name none first, then
    its ``textures_night`` goes, and its manifest says what is left: nothing, its ``files`` and
    ``built`` as without night (built again from the Library, it has none), or the files a
    program held open (Windows), counted, and taken out at the next try. What the build assembled
    it from stays named (its ``artefacts``, which the Library's row keeps)."""
    pack_dir = Path(pack_dir)
    folder = pack_dir / NIGHT_FOLDER
    with _WRITING:
        _name_night(pack_dir, 0)
        try:
            sweep_night(folder, ())
        finally:
            left = sum(1 for _ in folder.glob("*.dds")) if folder.is_dir() else 0

            def note(manifest: PackManifest) -> None:
                lum = int(manifest.files.pop("night_lum", 0))
                manifest.files.pop("night", None)
                manifest.files.update(night_listed(left, lum))
                if not left:
                    manifest.built.pop("night_textures", None)

            _noted(pack_dir, note)
