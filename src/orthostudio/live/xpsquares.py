# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""X-Plane's own mesh under Live's photos (``LiveSettings.mesh`` "xplane"): its squares made on
this computer by the engine (:mod:`orthostudio.live.xpmesh`) as X-Plane comes, kept in Live's
folder for the next flights, nothing downloaded for them.

Its folder, ``regions/z_xplane_mesh`` (:func:`mesh_dir`), is laid out as a region of Live's own mesh
(``names.own_mesh``: each square's DSF, its terrain list, ``textures/water_transition.png``). Its
marker (``aoregions.MARKER``) names the Global Scenery it is made from and, for each square made,
what it was made from (:func:`made_from`): ``{"global_scenery": ..., "squares": {"+47+011":
{"mesh": ...}}}``, which a start's fingerprints read as a region's squares
(``region._fingerprints``): a square made adds, never sets the pack up again. Each square's roads,
forests and buildings, X-Plane's own cut out by Build's overlay cut, go to
``regions/y_xplane_overlays`` (:func:`overlays_of`).

- *Which squares.* The folder holds every square X-Plane has a DSF of, made or not (:func:`held`):
  first among Live's meshes (``scenery.own_sources``), it gives those squares their ground. Live's
  own regions on the disk give the squares X-Plane has none of, the squares put in front of Live
  another tool's mesh (``region.owners``).
- *When.* A square is made when Live puts its files into the pack, as every square's
  (``names.Names.make``, :meth:`Maker.come`): X-Plane's window and a ring round it, nearest the
  aircraft first, those of a start before the plugin lets X-Plane load them. The square waits
  while :data:`MAKERS` processes make it in the background, tried again a second later; made, its
  terrain list joins the regions' textures (``names.SquareTextures.add``), and its files go in a
  second later, its textures planned by then (:meth:`Maker.come`). Made once, kept.
- *Made again.* At a start with X-Plane not running, a square whose X-Plane DSF changed since it
  was made (an update of X-Plane's scenery), or made by another version of the engine
  (:data:`ENGINE`), is taken away (:func:`settle`): the pack set up again then, as for a region
  updated, it is made again as X-Plane comes.
- *DSFTool's text* of a square, about 170 MB, goes into ``regions/.xplane-work`` while its overlay
  is cut, deleted once it is (``overlays.cut_overlay``); what a stopped Live left there, at the
  next start.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import time
from collections.abc import Callable
from concurrent.futures import Executor, Future
from pathlib import Path

from .aoregions import regions_dir
from .geo import dsf_rel_path, tile_name
from .meshstore import TERRAIN_LISTS, read_marker, write_marker
from .names import SquareError, SquareWaitError

Square = tuple[int, int]
Log = Callable[[str], None]

MESH = "z_xplane_mesh"  # in Live's regions folder, beside its own regions (z_osxp_<id>)
OVERLAYS = "y_xplane_overlays"  # their roads, forests and buildings, as y_osxp_overlays
WORK = ".xplane-work"  # DSFTool's text of the squares being cut
ENGINE = 1
"""The engine's version a square is made with: another makes every square again at the next start
with X-Plane not running (:func:`settle`)."""
MAKERS = 2
"""Squares made at once, each in a process of its own, below X-Plane's priority: one took 0.78 GB at
most beside DSFTool's 0.26 GB, and 3.3 to 4.0 s (+45+006, +46+006, +47+011, the three in 7.1 s
with two, the Mac, 2026-12-01). In flight they run beside X-Plane, at a start beside the encoders,
which build nothing of a square before its textures are known. Two should make the 12 squares of
a start's window in about 21 s (estimated: six rounds of 3.5 s), within ``names.GIVE_UP_S``, and a
flight's next column of squares in seconds, minutes before X-Plane loads it, for 2 GB at most."""


def mesh_dir(root: Path) -> Path:
    """X-Plane's own mesh in Live's folder ``root``."""
    return regions_dir(root) / MESH


def is_mesh(source: Path) -> bool:
    """Whether a mesh Live streams onto is X-Plane's own, made here."""
    return source.name == MESH


def overlays_of(mesh: Path) -> Path:
    """The roads, forests and buildings of X-Plane's mesh ``mesh``, beside it."""
    return mesh.with_name(OVERLAYS)


def global_scenery_of(mesh: Path) -> Path | None:
    """X-Plane's Global Scenery the folder is made from, as its marker names it (:func:`settle`)."""
    named = read_marker(mesh).get("global_scenery")
    return Path(named) if isinstance(named, str) and named else None


def held(source: Path) -> frozenset[Square] | None:
    """The squares X-Plane's mesh ``source`` holds for a start (``region.held_now``): every square
    X-Plane has a DSF of in the Global Scenery its marker names, or in its demo areas, made or to be
    made as X-Plane comes; none before a start named one. None for a mesh not X-Plane's."""
    if not is_mesh(source):
        return None
    scenery = global_scenery_of(source)
    if scenery is None:
        return frozenset()
    from orthostudio.dsf.xp12 import DEMO_AREAS

    from .overlays import squares_of

    return frozenset(squares_of(scenery)) | frozenset(squares_of(scenery.parent / DEMO_AREAS))


def made_from(source: Path) -> str:
    """What a square is made from, as its marker keeps it: the engine's version, X-Plane's DSF's
    size and time; empty where X-Plane has none. The one fingerprint :func:`settle` compares."""
    try:
        st = os.stat(source)
    except OSError:
        return ""
    return f"{ENGINE} {st.st_size} {st.st_mtime_ns}"


def source_of(scenery: Path, square: Square) -> Path:
    """X-Plane's DSF of ``square``: in its Global Scenery ``scenery``, else its demo areas."""
    from orthostudio.dsf.xp12 import global_scenery_dsf
    from orthostudio.model import TileRef

    return global_scenery_dsf(scenery, TileRef(*square))


def settle(root: Path, xplane: Path, log: Log, running: bool) -> None:
    """X-Plane's mesh ready for a start on ``xplane`` (``session.prepare``): its folder there,
    naming X-Plane's Global Scenery, what a stopped Live left in its work folder deleted; with
    X-Plane not running (``running`` False), each square whose DSF in X-Plane changed since it was
    made (:func:`made_from`) taken away, its record first: made again as X-Plane comes, the pack
    set up again from it (``region.changed_regions``)."""
    from orthostudio.install.library import tile_from_name
    from orthostudio.install.xplane import global_scenery_dir

    mesh = mesh_dir(root)
    (mesh / TERRAIN_LISTS).mkdir(parents=True, exist_ok=True)
    shutil.rmtree(mesh.with_name(WORK), ignore_errors=True)
    scenery = global_scenery_dir(xplane)
    marker = read_marker(mesh)
    squares = dict(marker["squares"]) if isinstance(marker.get("squares"), dict) else {}
    stale = (
        []
        if running
        else [
            name
            for name, kinds in squares.items()
            if (square := tile_from_name(name)) is None
            or not isinstance(kinds, dict)
            or kinds.get("mesh") != made_from(source_of(scenery, square))
        ]
    )
    for name in stale:
        del squares[name]
    doc = {**marker, "global_scenery": str(scenery), "squares": squares}
    if doc != marker:
        write_marker(mesh, doc)
    for name in stale:  # its DSF first, never a DSF without its list
        square = tile_from_name(name)
        files = [] if square is None else [mesh / dsf_rel_path(*square)]
        files.append(mesh / TERRAIN_LISTS / f"{name}.txt")
        if square is not None:
            files.append(overlays_of(mesh) / dsf_rel_path(*square))
        for path in files:
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
    if stale:
        log(
            f"X-Plane's mesh: {len(stale)} square{'' if len(stale) == 1 else 's'} made again as "
            f"X-Plane comes, X-Plane's scenery or the engine changed since "
            f"({', '.join(stale[:3])}" + (f" and {len(stale) - 3} more)" if len(stale) > 3 else ")")
        )


def _make(
    square: Square,
    source: Path,
    mesh: Path,
    overlays: Path,
    dsftool: Path | None,
    work: Path,
    airports: Path | None,
) -> dict:
    """A square of X-Plane's mesh made, in a process of the maker's pool: its ground into
    ``mesh`` (``xpmesh.make_square``), the airports' textures from X-Plane's list where the app
    keeps it (``airports``), then its roads, forests and buildings into ``overlays`` where DSFTool
    is there, DSFTool's text in ``work``; an overlay that fails leaves the ground as made, said.
    What it was made from (:func:`made_from`, read first), and how long it took."""
    import sqlite3

    from orthostudio.airports import AirportIndex
    from orthostudio.dsf.zones import listed_airport_covers
    from orthostudio.errors import OsxpError
    from orthostudio.model import TileRef

    from .xpmesh import make_square, write_overlay

    t0 = time.perf_counter()
    tile = TileRef(*square)
    made = made_from(source)
    covers = []
    if airports is not None:
        with contextlib.suppress(OSError, sqlite3.Error):
            covers = listed_airport_covers(AirportIndex(airports), tile)
    ground = make_square(tile, source, mesh, airports=covers)
    overlay_error = None
    if dsftool is not None:
        try:
            write_overlay(tile, source, overlays, dsftool=dsftool, workdir=work)
        except (OsxpError, OSError, ValueError) as e:
            overlay_error = f"{type(e).__name__}: {e}"
    return {
        "from": made,
        "seconds": time.perf_counter() - t0,
        "textures": ground.stats["textures"],
        "overlay_error": overlay_error,
    }


class Maker:
    """The squares of X-Plane's mesh ``mesh`` (the ``index``-th of the pack's meshes) made as
    Live puts their files into the pack (:meth:`come`), :data:`MAKERS` at once in processes of
    their own (``pool``: another executor, the tests'), in the background: Live's thread of the
    squares' files goes on with the others meanwhile. ``owner``: each square's mesh
    (``names.RegionTextures.owner``); ``added(square)``: its terrain list made, into the regions'
    textures (``names.SquareTextures.add``). Used from that one thread."""

    def __init__(
        self,
        mesh: Path,
        index: int,
        owner: Callable[[Square], int | None],
        added: Callable[[Square], None],
        log: Log,
        *,
        dsftool: Path | None = None,
        airports: Path | None = None,
        pool: Executor | None = None,
    ):
        self.mesh = mesh
        self.index = index
        self.owner = owner
        self.added = added
        self.log = log
        self.scenery = global_scenery_of(mesh)
        self.dsftool = dsftool
        self.airports = airports
        self._pool = pool
        squares = read_marker(mesh).get("squares")
        self.made: set[Square] = set()
        if isinstance(squares, dict):
            from orthostudio.install.library import tile_from_name

            self.made = {sq for name in squares if (sq := tile_from_name(name)) is not None}
        self.making: dict[Square, Future] = {}
        self.failed: dict[Square, str] = {}
        self.just_made: set[Square] = set()  # their textures known, not planned yet
        self._said: set[str] = set()

    @classmethod
    def among(
        cls,
        sources: list[Path],
        owner: Callable[[Square], int | None],
        added_to: Callable[[Square, int], None],
        log: Log,
    ) -> Maker | None:
        """The maker of X-Plane's mesh where it is one of the pack's ``sources``, None otherwise;
        ``added_to(square, index)``: a square's terrain list into the regions' textures. DSFTool
        and X-Plane's airport list where they are, their absence said once."""
        index = next((i for i, source in enumerate(sources) if is_mesh(source)), None)
        if index is None:
            return None
        from orthostudio.airports import default_index_path
        from orthostudio.overlays import find_dsftool

        dsftool = find_dsftool()
        airports = default_index_path()
        if dsftool is None:
            log("X-Plane's mesh: no DSFTool here, no roads, forests or buildings on its squares")
        if not airports.is_file():
            log(
                f"X-Plane's mesh: no airport list ({airports}), its squares have no texture at the "
                "airports' zoom"
            )
        return cls(
            sources[index],
            index,
            owner,
            lambda square: added_to(square, index),
            log,
            dsftool=dsftool,
            airports=airports if airports.is_file() else None,
        )

    def come(self, square: Square) -> None:
        """Before a square's files go into the pack (``names.Names.make``): nothing where its
        ground is not X-Plane's mesh's, or is made; else made in the background, the square
        waiting (``names.SquareWaitError``, tried again a second later) until it is; raises
        ``names.SquareError`` where its making failed, tried again later as a square's files.
        Made just now, it waits once more: the stream plans its textures, known now, before its
        files count as made, which may end a start's wait (``streamer.start_count``, planned again
        five times a second while it waits)."""
        if self.owner(square) != self.index or self.scenery is None:
            return
        self._collect()
        if square in self.made and (self.mesh / dsf_rel_path(*square)).is_file():
            if square in self.just_made:
                self.just_made.discard(square)
                raise SquareWaitError(why="its textures being planned")
            return
        why = self.failed.pop(square, None)
        if why is not None:
            raise SquareError([(str(self.mesh / dsf_rel_path(*square)), why)])
        if square not in self.making:
            self.making[square] = self._submit(square)
        raise SquareWaitError(why="its ground being made from X-Plane's")

    def _submit(self, square: Square) -> Future:
        if self._pool is None:
            from concurrent.futures import ProcessPoolExecutor

            from . import pools
            from .texture import worker_ignores_ctrl_c

            self._pool = pools.RenewingPool(  # type: ignore[assignment]
                lambda: ProcessPoolExecutor(
                    max_workers=MAKERS,
                    mp_context=pools.context(),
                    initializer=worker_ignores_ctrl_c,  # below X-Plane's threads
                ),
                self.log,
            )
            self.log(
                f"X-Plane's mesh: its squares made on this computer as X-Plane comes, {MAKERS} at "
                "once"
            )
        assert self.scenery is not None
        return self._pool.submit(  # type: ignore[union-attr]
            _make,
            square,
            source_of(self.scenery, square),
            self.mesh,
            overlays_of(self.mesh),
            self.dsftool,
            self.mesh.with_name(WORK),
            self.airports,
        )

    def _collect(self) -> None:
        """The squares made since, recorded (:meth:`_record`); those that failed kept with why."""
        for square, future in list(self.making.items()):
            if not future.done():
                continue
            del self.making[square]
            try:
                result = future.result()
            except Exception as e:  # its process's error, or the process lost
                self.failed[square] = f"{type(e).__name__}: {e}"
                continue
            self._record(square, result)

    def _record(self, square: Square, result: dict) -> None:
        """A square made: in the folder's marker, what it was made from, then its terrain list into
        the regions' textures (``added``)."""
        name = tile_name(*square)
        marker = read_marker(self.mesh)
        squares = marker.get("squares")
        squares = squares if isinstance(squares, dict) else {}
        write_marker(self.mesh, {**marker, "squares": {**squares, name: {"mesh": result["from"]}}})
        self.made.add(square)
        self.just_made.add(square)
        self.added(square)
        self.log(
            f"  X-Plane's mesh: square {name} made in {result['seconds']:.1f} s, "
            f"{result['textures']} textures"
        )
        why = result.get("overlay_error")
        if why and why not in self._said:
            self._said.add(why)
            self.log(f"  X-Plane's mesh: no roads, forests or buildings on {name} ({why})")

    def close(self) -> None:
        """The squares being made finished, those waiting left, what was made recorded."""
        if self._pool is not None:
            self._pool.shutdown(wait=True, cancel_futures=True)
        self._collect()
