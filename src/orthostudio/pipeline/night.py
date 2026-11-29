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
from orthostudio.graph.store import _pid_alive
from orthostudio.home import data_root
from orthostudio.model import TileRef
from orthostudio.parentwatch import leave_with_parent
from orthostudio.pipeline.pack import (
    MANIFEST_NAME,
    PackManifest,
    night_count,
    night_listed,
    pack_locked,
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
            tiles += _night_lines(pack_dir, lum)
        except (OSError, UnicodeDecodeError) as exc:
            log.warning("the night lights of %s keep their strength: %s", pack_dir, exc)
    return tiles


def _library_dirs() -> list[Path]:
    """The folders of the Library's tiles; none when it cannot be read."""
    from orthostudio.install import Library

    try:
        with Library() as lib:
            return [e.path for e in lib.list(kind="ortho")]
    except sqlite3.Error as exc:
        log.warning("the Library could not be read: %s", exc)
        return []


def library_strength(lum: int) -> int:
    """``lum`` given to the tiles of the Library; returns the tiles changed."""
    return set_strength(_library_dirs(), lum)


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


ASIDE = ".night-"
"""The hidden folders a night draws in, in the tile's folder, named with the program drawing
(``.night-<pid>-<random>``)."""


def _aside_pid(name: str) -> int | None:
    """The program that draws in the folder aside ``name``; ``None`` when its name says none."""
    parts = name[len(ASIDE) :].split("-")
    return int(parts[0]) if len(parts) == 2 and parts[0].isdigit() else None


def _sweep_aside(pack_dir: Path, *, ours: bool = True) -> None:
    """The drawings aside nights cut short left in the tile's folder taken away: those of a program
    that is gone (the app killed, a power cut while it drew) or whose name says none, and with
    ``ours`` this program's (a Quit: none of its nights draws in this tile now); those of another
    program under way stay."""
    for left in Path(pack_dir).glob(f"{ASIDE}*"):
        pid = _aside_pid(left.name)
        mine = pid == os.getpid()
        if pid is None or (ours if mine else not _pid_alive(pid)):
            shutil.rmtree(left, ignore_errors=True)


def sweep_cut_short(pack_dirs: Iterable[Path] | None = None) -> None:
    """What nights cut short left in the tiles' folders (``pack_dirs``, the Library's by default)
    taken away, as the engine starts (:func:`_sweep_aside`), this program's left to the night
    that may begin meanwhile: until the tile's next night they were counted in its size (a
    campaign, 2026-11-29)."""
    for pack_dir in _library_dirs() if pack_dirs is None else pack_dirs:
        _sweep_aside(Path(pack_dir), ours=False)


def _note_night(count: int, lum: int, chosen: bool) -> Callable[[PackManifest], None]:
    """What a manifest says of its pack's night (:func:`_noted`): ``count`` night textures named at
    ``lum`` (``pack.night_listed``), and whether the night is the tile's choice
    (``built.night_textures``: built again from the Library, it keeps it)."""

    def note(manifest: PackManifest) -> None:
        manifest.files.pop("night", None)
        manifest.files.pop("night_lum", None)
        manifest.files.update(night_listed(count, lum))
        if chosen:
            manifest.built["night_textures"] = True
        else:
            manifest.built.pop("night_textures", None)

    return note


def _held(pack_dir: Path, exc: PermissionError) -> OsxpError:
    """A file of the tile the OS keeps from being written (Windows: X-Plane holds it), said with
    what to do, as the pack says it."""
    return pack_locked(Path(exc.filename) if exc.filename else pack_dir, exc, then="try again")


def add_night(pack_dir: Path, *, global_scenery: Path | None, workers: int) -> int:
    """Night textures given to a tile already built, in its own folder (the Library's *Night*,
    2026-11-26): drawn as a build draws them (:func:`draw_night`), from the photos its terrain
    files name, named at Live's strength, its manifest saying so (``built.night_textures``: built
    again from the Library, it keeps them). Nothing else of the tile changes: no photo, no mesh.
    Refused before anything is written when X-Plane's own scenery of the square is not there: its
    roads are the lights (``DSF_GLOBAL_SCENERY_MISSING``). Drawn aside in the folder first, so a
    tile stopped meanwhile stays as it was. Live's strength, which Live's own process may save at
    any time, is read once they are in place, and again once named: named again when it changed.
    Returns how many night textures it holds."""
    pack_dir = Path(pack_dir)
    tile = TileRef.parse(read_manifest(pack_dir).tile)
    roads = global_roads(global_scenery, tile)
    if (tile.lat, tile.lon) not in roads:
        raise OsxpError("DSF_GLOBAL_SCENERY_MISSING", context={"tile": tile.name})
    folder = pack_dir / NIGHT_FOLDER
    try:
        _sweep_aside(pack_dir)
        with tempfile.TemporaryDirectory(
            prefix=f"{ASIDE}{os.getpid()}-", dir=pack_dir, ignore_cleanup_errors=True
        ) as aside:
            work = Path(aside)
            made = draw_night(tile, land_textures(pack_dir), roads, work, workers)
            if made:
                folder.mkdir(exist_ok=True)
            for name in made:
                os.replace(work / NIGHT_FOLDER / name, folder / name)
            sweep_night(folder, made)  # every one in place: only now what is no longer lit goes
        lum, named = luminance(), None
        while lum != named:
            _noted(pack_dir, _note_night(len(made), lum, True))
            _name_night(pack_dir, lum)
            lum, named = luminance(), lum
    except PermissionError as exc:
        raise _held(pack_dir, exc) from exc
    return len(made)


def remove_night(pack_dir: Path) -> None:
    """A tile's night textures taken out of its folder: its terrain files name none first, then
    its ``textures_night`` goes, and its manifest says what is left: nothing, its ``files`` and
    ``built`` as without night (built again from the Library, it has none), or, from the first
    file a program holds open (Windows), the files left, counted at no strength (named by none),
    its night still its choice, taken out at the next try. The terrain files are named again by
    none at the end: Live's strength, saved meanwhile in Live's own process, would name the files
    left. What the build assembled it from stays named (its ``artefacts``, which the Library's row
    keeps)."""
    pack_dir = Path(pack_dir)
    try:
        _sweep_aside(pack_dir)
        _name_night(pack_dir, 0)
        try:
            sweep_night(pack_dir / NIGHT_FOLDER, ())
        finally:
            left = night_count(pack_dir)
            _noted(pack_dir, _note_night(left, 0, bool(left)))
            _name_night(pack_dir, 0)
    except PermissionError as exc:
        raise _held(pack_dir, exc) from exc
