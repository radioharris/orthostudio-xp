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
forests and buildings, X-Plane's own cut out of its DSF with Build's exclusions, go to
``regions/y_xplane_overlays`` (:func:`overlays_of`).

- *Which squares.* The folder holds every square X-Plane has a DSF of, made or not (:func:`held`):
  first among Live's meshes (``scenery.own_sources``), it gives those squares their ground. Live's
  own regions on the disk give the squares X-Plane has none of, the squares put in front of Live
  another tool's mesh (``region.owners``).
- *When.* A square is made when Live puts its files into the pack, as every square's
  (``names.Names.make``, :meth:`Maker.come`): X-Plane's window and a ring round it, nearest the
  aircraft first, those of a start before the plugin lets X-Plane load them. The square waits
  while :data:`MAKERS` processes make it in the background, tried again a second later; made, its
  terrain list joins the regions' textures (``names.SquareTextures.add``), and its files go in
  once a plan of the stream begun after that is done, its textures queued by it
  (:meth:`Maker.come`). Made once, kept.
- *Made again.* At a start with X-Plane not running, a square whose X-Plane DSF changed since it
  was made (an update of X-Plane's scenery), made by another version of the engine
  (:data:`ENGINE`), with soft banks the other way or with masks of Live's regions that changed
  since (:func:`mask_stamps`), is taken away (:func:`settle`): the pack set up again then, as for
  a region updated, it is made again as X-Plane comes.
- *Soft banks.* Its water fades into the photo by the shores of each texture a region of Live's on
  the disk has a mask of (``xpmesh.masks_in``), the mask linked beside it (``xpmesh.write_masks``):
  nothing made in flight. Without soft banks, all its water stays X-Plane's.
- *Room.* The squares made are a cache counted in Live's disk space with its textures, whatever
  the mesh Live streams onto (``evict.pick``, :meth:`Maker.drop`): the least recently used go
  first when room is needed, never one X-Plane may hold or the pack holds, their records kept, so
  that one taken off the disk is made again as X-Plane comes and the pack is not set up again for
  it. Their last use is their terrain list's time (:meth:`Maker.come`).
"""

from __future__ import annotations

import contextlib
import os
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Executor, Future
from pathlib import Path
from typing import TYPE_CHECKING

from orthostudio.model import TileRef

from . import meshstore
from .aoregions import regions_dir
from .geo import dsf_rel_path, tile_name
from .meshstore import TERRAIN_LISTS, read_marker, recorded, write_marker
from .names import SquareError, SquareWaitError, square_list

if TYPE_CHECKING:
    from .pools import RenewingPool
    from .xpmesh import SquareMade

Square = tuple[int, int]
Log = Callable[[str], None]

MESH = "z_xplane_mesh"  # in Live's regions folder, beside its own regions (z_osxp_<id>)
OVERLAYS = "y_xplane_overlays"  # their roads, forests and buildings, as y_osxp_overlays
ENGINE = 1
"""The engine's version a square is made with: another makes every square again at the next start
with X-Plane not running (:func:`settle`)."""
MAKERS = 2
"""Squares made at once, each in a process of its own, below X-Plane's priority: in flight beside
X-Plane, at a start beside the encoders, which build nothing of a square before its textures are
known. The processes end once no square is being made (:meth:`Maker._collect`)."""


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


def scenery_squares(scenery: Path) -> frozenset[Square]:
    """The squares X-Plane has a DSF of: in its Global Scenery ``scenery`` and in its demo areas
    beside it."""
    from orthostudio.dsf.xp12 import DEMO_AREAS

    from . import overlays

    return frozenset(overlays.squares_of(scenery)) | frozenset(
        overlays.squares_of(scenery.parent / DEMO_AREAS)
    )


def held(source: Path) -> frozenset[Square] | None:
    """The squares X-Plane's mesh ``source`` holds for a start (``region.held_now``): every square
    X-Plane has a DSF of in the Global Scenery its marker names (:func:`scenery_squares`), made or
    to be made as X-Plane comes; none before a start named one. None for a mesh not X-Plane's."""
    if not is_mesh(source):
        return None
    scenery = global_scenery_of(source)
    return frozenset() if scenery is None else scenery_squares(scenery)


CONTINENT_SHARE = 0.5
"""A continent counts as installed in X-Plane when its Global Scenery has more than this share of
the squares Live's mesh has there (:func:`scenery_cover`)."""
COVER_S = 30.0  # the window's checks read X-Plane's scenery again this often at most
_cover: tuple[float, str, str] = (0.0, "", "")


def land_lacking(xplane: Path) -> tuple[frozenset[Square], dict[str, tuple[int, list[Square]]]]:
    """X-Plane's scenery on this computer against Live's regions, the continents
    (:mod:`orthostudio.live.meshmap`): the squares a start takes from X-Plane
    (:func:`scenery_squares` of its Global Scenery) and, for each region in their order, how many
    land squares Live's mesh has there and those of them X-Plane has no DSF of. What the window's
    line on X-Plane's scenery (:func:`scenery_cover`) and the map's squares with no mesh
    (``mapdata.xplane_mesh_squares``) read."""
    from orthostudio.install.xplane import global_scenery_dir

    from . import meshmap

    have = scenery_squares(global_scenery_dir(xplane))
    land = meshmap.squares_of(set(meshmap.REGION_NAMES))
    lacking = {
        region: (len(squares), [(lat, lon) for lat, lon in squares if (lat, lon) not in have])
        for region, squares in land.items()
    }
    return have, lacking


def scenery_cover(xplane: Path) -> str:
    """How much of Live's land X-Plane's scenery covers on this computer (:func:`land_lacking`):
    "all" where every continent, Live's regions, is installed (:data:`CONTINENT_SHARE`), "part"
    where X-Plane has some squares, "none" where it has none. Read again after :data:`COVER_S`."""
    global _cover
    at, was, got = _cover
    if was == str(xplane) and time.monotonic() - at < COVER_S:
        return got
    have, lacking = land_lacking(xplane)
    every = all(
        1 - len(lacks) / max(1, count) > CONTINENT_SHARE for count, lacks in lacking.values()
    )
    got = "all" if every else "part" if have else "none"
    _cover = (time.monotonic(), str(xplane), got)
    return got


def made_from(source: Path, stamp: str | None = None) -> str:
    """What a square is made from, as its marker keeps it: the engine's version, X-Plane's DSF's
    size and time, and « soft » with the ``stamp`` of its masks where it takes some
    (:func:`mask_stamps`); empty where X-Plane has none. The one fingerprint :func:`settle`
    compares."""
    try:
        st = os.stat(source)
    except OSError:
        return ""
    return f"{ENGINE} {st.st_size} {st.st_mtime_ns}" + ("" if stamp is None else f" soft {stamp}")


def mask_regions(root: Path, soft_banks: bool) -> tuple[Path, ...] | None:
    """The regions of Live's whose masks the squares take with ``soft_banks``: those on the disk in
    Live's folder ``root`` (``scenery.osxp_sources``); None without soft banks or without one, the
    squares then made as without."""
    from .scenery import osxp_sources

    return (tuple(osxp_sources(root)) if soft_banks else ()) or None


MASK_KINDS = ("mesh", "rivers")
"""The files of a region's square that hold masks: its mesh's (its sea's), its rivers'."""


def mask_stamps(regions: Sequence[Path] | None) -> dict[str, str] | None:
    """What the masks of each square that takes some come from (:func:`made_from`), by its name, a
    short digest: the squares of ``regions`` that hold it or lie beside it, a texture across an
    edge taking its mask from either, each with the world of its files that hold masks
    (:data:`MASK_KINDS`; the regions' markers, ``meshstore.squares_of``). None without soft banks
    (``regions`` None); a square none of them holds or lies beside takes none, made as without."""
    import hashlib

    from orthostudio.install.library import tile_from_name

    from .names import wrap

    if regions is None:
        return None

    held: dict[Square, str] = {}
    for region in regions:
        for name, kinds in meshstore.squares_of(region).items():
            tile = tile_from_name(name)
            if tile is None or not isinstance(kinds, dict):
                continue
            worlds = ",".join(f"{kind}={kinds[kind]}" for kind in MASK_KINDS if kind in kinds)
            if worlds:
                square = (tile.lat, tile.lon)
                held[square] = held.get(square, "") + f" {region.name}:{name}:{worlds}"
    entries: dict[str, str] = {}
    for (lat, lon), entry in sorted(held.items()):
        for dlat in (-1, 0, 1):
            for dlon in (-1, 0, 1):
                name = tile_name(lat + dlat, wrap(lon + dlon))
                entries[name] = entries.get(name, "") + entry
    return {name: hashlib.sha1(text.encode()).hexdigest()[:12] for name, text in entries.items()}


def square_masks(
    regions: Sequence[Path] | None, stamps: dict[str, str] | None, square: Square
) -> tuple[Sequence[Path] | None, str | None]:
    """The regions whose masks ``square`` takes and their stamp (``stamps``, :func:`mask_stamps` of
    ``regions``): None and None where it takes none, made as without soft banks. The maker's rule
    and the command line's ``xplane-mesh``."""
    stamp = (stamps or {}).get(tile_name(*square))
    return (regions, stamp) if stamp is not None else (None, None)


def source_of(scenery: Path, square: Square) -> Path:
    """X-Plane's DSF of ``square``: in its Global Scenery ``scenery``, else its demo areas."""
    from orthostudio.dsf.xp12 import global_scenery_dsf

    return global_scenery_dsf(scenery, TileRef(*square))


def settle(
    root: Path, xplane: Path, log: Log, running: bool, soft_banks: bool, *, pack: Path
) -> None:
    """X-Plane's mesh ready for a start on ``xplane`` (``scenery.start_meshes``) where it is
    chosen (``scenery.own_sources``): its folder there, naming X-Plane's Global Scenery; with
    X-Plane not running (``running`` False), each square whose DSF in X-Plane changed since it was
    made (:func:`made_from`), or made with ``soft_banks`` the other way or masks of Live's regions
    changed since (:func:`mask_stamps`), taken away, its copy in the ``pack`` first (one whose copy
    cannot go kept, said, found again at the next start), then its record: made again as X-Plane
    comes and placed again, the masks no square names any more taken away (``meshstore.prune``). A
    folder that cannot be written is said, the start going on with it as it is."""
    from .scenery import own_sources

    mesh = mesh_dir(root)
    if mesh not in own_sources(root):
        return
    try:
        _settle(mesh, xplane, log, running, mask_regions(root, soft_banks), pack)
    except OSError as e:
        log(f"X-Plane's mesh could not be checked: {e}")


def _settle(
    mesh: Path, xplane: Path, log: Log, running: bool, regions: Sequence[Path] | None, pack: Path
) -> None:
    from orthostudio.install.library import tile_from_name
    from orthostudio.install.xplane import global_scenery_dir

    (mesh / TERRAIN_LISTS).mkdir(parents=True, exist_ok=True)
    scenery = global_scenery_dir(xplane)
    marker = read_marker(mesh)
    squares = recorded(marker)
    stamps = None if running else mask_stamps(regions)
    stale = (
        []
        if running
        else [
            name
            for name, kinds in squares.items()
            if (square := tile_from_name(name)) is None
            or not isinstance(kinds, dict)
            or kinds.get("mesh") != made_from(source_of(scenery, square), (stamps or {}).get(name))
        ]
    )
    # the pack's copy first: one placed since the pack was set up stays there otherwise
    # (``names.run_ops`` places none over a file), a link to it would name the new one; a square
    # whose copy cannot go keeps its record, found again at the next start
    held = [name for name in stale if not _out_of(pack, tile_from_name(name))]
    if held:
        log(f"X-Plane's mesh: {', '.join(held[:3])} kept as it is, its copy in Live's pack in use")
    stale = [name for name in stale if name not in held]
    for name in stale:
        del squares[name]
    doc = {**marker, "global_scenery": str(scenery), "squares": squares}
    if doc != marker:
        write_marker(mesh, doc)
    for name in stale:
        square = tile_from_name(name)
        if square is not None:
            drop_files(mesh, square)
        else:
            with contextlib.suppress(FileNotFoundError):
                (mesh / TERRAIN_LISTS / f"{name}.txt").unlink()
    if not running:  # no square is being made: the masks of the squares taken away
        meshstore.prune(mesh)
    if stale:
        log(
            f"X-Plane's mesh: {len(stale)} square{'' if len(stale) == 1 else 's'} made again as "
            "X-Plane comes, X-Plane's scenery, the engine, soft banks or Live's regions changed "
            f"since ({', '.join(stale[:3])}"
            + (f" and {len(stale) - 3} more)" if len(stale) > 3 else ")")
        )


def _out_of(pack: Path, tile: TileRef | None) -> bool:
    """Whether the pack holds no copy of the square ``tile`` any more, its DSF taken out."""
    if tile is None:
        return True
    try:
        (pack / dsf_rel_path(tile.lat, tile.lon)).unlink(missing_ok=True)
    except OSError:
        return False
    return True


def _files(mesh: Path, square: Square) -> list[Path]:
    """A made square's files, its DSF first: its terrain list, its overlay."""
    return [
        mesh / dsf_rel_path(*square),
        square_list(mesh, square),
        overlays_of(mesh) / dsf_rel_path(*square),
    ]


def _size(mesh: Path, square: Square) -> int:
    """The bytes of a made square's files (:func:`_files`): not its masks, shared with its
    neighbours, links to the files of Live's regions (copies where the disk makes no link)."""
    size = 0
    for path in _files(mesh, square):
        with contextlib.suppress(OSError):
            size += path.stat().st_size
    return size


def on_disk(mesh: Path) -> dict[Square, tuple[int, float]]:
    """The squares of X-Plane's mesh ``mesh`` on the disk, by their terrain lists: the bytes of
    their files (:func:`_files`) and when each was last used, its terrain list's time
    (:meth:`Maker.come`)."""
    from orthostudio.install.library import tile_from_name

    out: dict[Square, tuple[int, float]] = {}
    with contextlib.suppress(OSError), os.scandir(mesh / TERRAIN_LISTS) as entries:
        for entry in entries:
            name = entry.name
            square = tile_from_name(name.removesuffix(".txt")) if name.endswith(".txt") else None
            if square is None:
                continue
            try:
                used = entry.stat().st_mtime
            except OSError:
                continue
            out[(square.lat, square.lon)] = (_size(mesh, square), used)
    return out


_sized: tuple[tuple[str, int], int] = (("", 0), 0)


def disk_bytes(root: Path) -> int:
    """What the squares of X-Plane's mesh made in Live's folder ``root`` take on the disk
    (:func:`on_disk`), read again once a square is made or goes (its terrain lists' folder
    changed)."""
    global _sized
    mesh = mesh_dir(root)
    try:
        key = (str(mesh), os.stat(mesh / TERRAIN_LISTS).st_mtime_ns)
    except OSError:
        return 0
    was, size = _sized
    if was != key:
        size = sum(bytes_ for bytes_, _ in on_disk(mesh).values())
        _sized = (key, size)
    return size


def drop_files(mesh: Path, square: Square) -> int:
    """A made square's files deleted, its DSF first: an :class:`OSError` there (X-Plane holding it
    open, on Windows) is raised, the square left whole. Its record is kept: the square is made
    again as X-Plane comes, the pack not set up again for it. The bytes freed."""
    freed = 0
    for i, path in enumerate(_files(mesh, square)):
        try:
            size = path.stat().st_size
            path.unlink()
        except FileNotFoundError:
            continue
        except OSError:
            if i == 0:
                raise
            continue
        freed += size
    return freed


def forget(root: Path, holds: Callable[[Square], bool]) -> int:
    """Every square of X-Plane's mesh made in Live's folder ``root`` taken off the disk
    (:func:`drop_files`) but those the pack ``holds``: what deleting Live's built textures does to
    them, X-Plane not running. The bytes freed."""
    mesh = mesh_dir(root)
    freed = 0
    for square in on_disk(mesh):
        if not holds(square):
            with contextlib.suppress(OSError):
                freed += drop_files(mesh, square)
    return freed


def airport_list(log: Log) -> Path | None:
    """X-Plane's airport list where the app keeps it (``airports.default_index_path``), which the
    airports' textures of a square need (:func:`make`); its absence said."""
    from orthostudio.airports import default_index_path

    airports = default_index_path()
    if airports.is_file():
        return airports
    log(
        f"X-Plane's mesh: no airport list ({airports}), its squares have no texture at the "
        "airports' zoom"
    )
    return None


def make(
    tile: TileRef,
    source: Path,
    mesh: Path,
    overlays: Path | None,
    airports: Path | None,
    *,
    regions: Sequence[Path] | None = None,
) -> SquareMade:
    """A square of X-Plane's mesh made from X-Plane's DSF ``source``: its ground into ``mesh`` and
    its roads, forests and buildings into ``overlays`` (none without; ``xpmesh.make_square``: an
    overlay that fails leaves the ground as made, said), the airports' textures from X-Plane's
    list ``airports`` (:func:`airport_list`) where given; with soft banks, its water faded through
    the masks of Live's ``regions`` (:func:`mask_regions`). What :class:`Maker` and the command
    line's ``xplane-mesh`` make."""
    import sqlite3

    from orthostudio.airports import AirportIndex
    from orthostudio.dsf.zones import listed_airport_covers

    from .xpmesh import make_square, masks_in

    covers = []
    if airports is not None:
        with contextlib.suppress(OSError, sqlite3.Error):
            covers = listed_airport_covers(AirportIndex(airports), tile)
    masks = None if regions is None else masks_in(regions)
    return make_square(tile, source, mesh, overlays, airports=covers, masks=masks)


def _make(
    square: Square,
    source: Path,
    mesh: Path,
    overlays: Path,
    airports: Path | None,
    regions: Sequence[Path] | None,
    stamp: str | None,
) -> tuple[str, SquareMade]:
    """A square made in a process of the maker's pool (:func:`make`), with what it was made from
    (:func:`made_from`, read first; ``stamp``: its masks', :func:`mask_stamps`, None where it takes
    none, ``regions`` then None too)."""
    fingerprint = made_from(source, stamp)
    return fingerprint, make(TileRef(*square), source, mesh, overlays, airports, regions=regions)


class Maker:
    """The squares of X-Plane's mesh ``mesh`` made on this computer, kept in Live's disk space
    whatever the mesh Live streams onto (:meth:`kept`, :meth:`drop`). Where it is the ``index``-th
    of the pack's meshes (None where it is not), they are made as Live puts their files into the
    pack (:meth:`come`), :data:`MAKERS` at once in processes of their own, started for them and
    ended once none is left to make (``pool``: another executor, the tests', kept), in the
    background: Live's thread of the squares' files goes on with the others meanwhile.
    ``owner``: each square's mesh (``names.RegionTextures.owner``); ``added(square)``: its terrain
    list made, into the regions' textures (``names.SquareTextures.add``); ``plans()``: how many of
    the stream's plans have begun, and the number of the last one done (``Streamer.plans``);
    ``regions``: with soft banks, Live's regions whose masks the squares' water fades through
    (:func:`mask_regions`), None without. Used from that one thread, and by the disk budget, under
    :attr:`lock`."""

    def __init__(
        self,
        mesh: Path,
        index: int | None,
        owner: Callable[[Square], int | None],
        added: Callable[[Square], None],
        log: Log,
        *,
        plans: Callable[[], tuple[int, int]],
        airports: Path | None = None,
        pool: Executor | None = None,
        regions: Sequence[Path] | None = None,
    ):
        self.mesh = mesh
        self.regions = None if regions is None else tuple(regions)
        # what each square's masks come from, read once: a region installed meanwhile makes the
        # squares made after it again at the next start (settle)
        self.stamps = mask_stamps(regions)
        self.index = index
        self.owner = owner
        self.added = added
        self.log = log
        self.plans = plans
        self.scenery = global_scenery_of(mesh)
        self.airports = airports
        self._pool = pool
        self._own: RenewingPool | None = None  # the processes started for the squares being made
        from orthostudio.install.library import tile_from_name

        self.made: set[Square] = {
            sq for name in meshstore.squares_of(mesh) if (sq := tile_from_name(name)) is not None
        }
        self.making: dict[Square, Future] = {}
        self.failed: dict[Square, str] = {}
        # made, their textures known: each with the plans begun by then, waiting for a later one
        self.just_made: dict[Square, int] = {}
        # made, their terrain list not read yet (:meth:`_join`): their files wait for it
        self.unjoined: set[Square] = set()
        self._said: set[str] = set()
        self.lock = threading.Lock()
        self._kept = on_disk(mesh)  # the squares on the disk: their bytes, their last use

    @classmethod
    def among(
        cls,
        sources: list[Path],
        root: Path,
        owner: Callable[[Square], int | None],
        added_to: Callable[[Square, int], None],
        log: Log,
        plans: Callable[[], tuple[int, int]],
        soft_banks: bool = False,
    ) -> Maker:
        """The maker of X-Plane's mesh in Live's folder ``root``, making its squares where it is
        one of the pack's ``sources``; ``added_to(square, index)``: a square's terrain list into
        the regions' textures; with ``soft_banks``, their water faded through the masks of Live's
        regions (:func:`mask_regions`). X-Plane's airport list where it is, its absence said
        once."""
        index = next((i for i, source in enumerate(sources) if is_mesh(source)), None)
        if index is None:
            return cls(mesh_dir(root), None, owner, lambda square: None, log, plans=plans)
        return cls(
            sources[index],
            index,
            owner,
            lambda square: added_to(square, index),
            log,
            plans=plans,
            airports=airport_list(log),
            regions=mask_regions(root, soft_banks),
        )

    def come(self, square: Square) -> None:
        """Before a square's files go into the pack (``names.Names.make``): nothing where its
        ground is not X-Plane's mesh's, or is made (its DSF and its terrain list on the disk); else
        made in the background, the square waiting (``names.SquareWaitError``, tried again a
        second later) until it is; raises ``names.SquareError`` where its making failed, tried
        again later as a square's files.
        Made just now, it waits until its terrain list is read (:meth:`_join`), then until a plan
        begun after that is done: the stream plans its textures, known now, before its files
        count as made, which may end a start's wait (``streamer.start_count``)."""
        if self.index is None or self.owner(square) != self.index or self.scenery is None:
            return
        with self.lock:
            self._collect()
            files = self.mesh / dsf_rel_path(*square), square_list(self.mesh, square)
            if square in self.made and all(f.is_file() for f in files):
                if square in self.unjoined and not self._join(square):
                    raise SquareWaitError(why="its terrain list being read")
                begun = self.just_made.get(square)
                if begun is not None:
                    if self.plans()[1] <= begun:
                        raise SquareWaitError(why="its textures being planned")
                    del self.just_made[square]
                self._used(square)
                return
            why = self.failed.pop(square, None)
            if why is not None:
                raise SquareError([(str(self.mesh / dsf_rel_path(*square)), why)])
            if square not in self.making:
                self.making[square] = self._submit(square)
            raise SquareWaitError(why="its ground being made from X-Plane's")

    def _used(self, square: Square) -> None:
        """A square made put into the pack now: its last use, its terrain list's time."""
        now = time.time()
        with contextlib.suppress(OSError):
            os.utime(square_list(self.mesh, square), (now, now))
        size = self._kept.get(square)
        if size is not None:
            self._kept[square] = (size[0], now)

    def kept(self) -> dict[Square, tuple[int, float]]:
        """The squares on the disk, their bytes and their last use, a copy: what the disk budget
        counts with the textures (``evict.usage``) and takes the least recently used of first."""
        with self.lock:
            return dict(self._kept)

    def drop(self, square: Square, may_go: Callable[[Square], bool]) -> int:
        """A square made taken off the disk to make room (``Streamer.evict``), where ``may_go``
        still allows it, asked under :attr:`lock`, which :meth:`come` takes before its files go
        into the pack: never one being made, nor one X-Plane holds open (:func:`drop_files`). Its
        record kept, it is made again as X-Plane comes. The bytes freed, 0 when it stays."""
        with self.lock:
            if square in self.making or square not in self._kept or not may_go(square):
                return 0
            try:
                freed = drop_files(self.mesh, square)
            except OSError:
                return 0
            del self._kept[square]
            self.made.discard(square)
            self.just_made.pop(square, None)
            self.unjoined.discard(square)
            return freed

    def _submit(self, square: Square) -> Future:
        pool = self._pool
        if pool is None:
            if self._own is None:
                from concurrent.futures import ProcessPoolExecutor

                from . import pools
                from .texture import worker_ignores_ctrl_c

                self._own = pools.RenewingPool(
                    lambda: ProcessPoolExecutor(
                        max_workers=MAKERS,
                        mp_context=pools.context(),
                        initializer=worker_ignores_ctrl_c,  # below X-Plane's threads
                    ),
                    self.log,
                )
                self._say(
                    f"X-Plane's mesh: its squares made on this computer as X-Plane comes, {MAKERS} "
                    "at once"
                )
            pool = self._own
        assert self.scenery is not None
        return pool.submit(
            _make,
            square,
            source_of(self.scenery, square),
            self.mesh,
            overlays_of(self.mesh),
            self.airports,
            *self._masks(square),
        )

    def _masks(self, square: Square) -> tuple[Sequence[Path] | None, str | None]:
        return square_masks(self.regions, self.stamps, square)

    def _collect(self) -> None:
        """The squares made since, recorded (:meth:`_record`); those that failed kept with why.
        None left to make, the processes started for them end."""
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
        if not self.making and self._own is not None:
            self._own.shutdown(wait=False)
            self._own = None

    def _record(self, square: Square, result: tuple[str, SquareMade]) -> None:
        """A square made: in the folder's marker, what it was made from, then its terrain list into
        the regions' textures (:meth:`_join`)."""
        fingerprint, made = result
        name = tile_name(*square)
        marker = read_marker(self.mesh)
        squares = {**recorded(marker), name: {"mesh": fingerprint}}
        write_marker(self.mesh, {**marker, "squares": squares})
        self.made.add(square)
        self._kept[square] = (_size(self.mesh, square), time.time())
        self.log(
            f"  X-Plane's mesh: square {name} made in {made.stats['total_s']:.1f} s, "
            f"{made.stats['textures']} textures"
        )
        why = made.overlay_error
        if why:
            said = f"  X-Plane's mesh: no roads, forests or buildings on {name} ({why})"
            self._say(said, key=why)
        self._join(square)

    def _join(self, square: Square) -> bool:
        """A square made: its terrain list into the regions' textures (``added``), then the plans
        begun by then noted, a later one seeing its textures (:meth:`come`). Its list that cannot
        be read now (e.g. a program holding the new file a moment) leaves it ``unjoined``,
        said once: its files wait, the list read again a second later (:meth:`come`), never
        placed while its textures are unknown. Whether it joined."""
        try:
            self.added(square)
        except OSError as e:
            self.unjoined.add(square)
            why = e.strerror or str(e)
            self._say(
                f"  X-Plane's mesh: the terrain list of {tile_name(*square)} could not be read "
                f"({why}): its files wait, the list read again (said once)",
                key=f"unjoined: {type(e).__name__}",
            )
            return False
        self.unjoined.discard(square)
        self.just_made[square] = self.plans()[0]
        return True

    def _say(self, text: str, key: str | None = None) -> None:
        """``text`` in the log, once for its ``key`` (the text itself where none is given)."""
        key = text if key is None else key
        if key not in self._said:
            self._said.add(key)
            self.log(text)

    def close(self) -> None:
        """The squares being made finished, those waiting left, what was made recorded."""
        for pool in (self._pool, self._own):
            if pool is not None:
                pool.shutdown(wait=True, cancel_futures=True)
        with self.lock:
            self._collect()
