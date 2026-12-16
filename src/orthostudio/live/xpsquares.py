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
  (``names.Names.make``, :meth:`Maker.come`): X-Plane's window and a ring round it, the window
  first, each nearest the aircraft first, those of a start before the plugin lets X-Plane load
  them. The square waits while processes make it in the background (:func:`start_makers` at a
  start or a jump, :data:`MAKERS` in flight), tried again a second later; made, its
  terrain list joins the regions' textures (``names.SquareTextures.add``), and its files go in
  once a plan of the stream begun after that is done, its textures queued by it
  (:meth:`Maker.come`). Made once, kept.
- *Made again.* At a start with X-Plane not running, a square whose X-Plane DSF changed since it
  was made (an update of X-Plane's scenery), made by another version of the engine
  (:data:`ENGINE`, :data:`MASKED_ENGINE`), with soft banks the other way, or whose masks came, or
  newer ones, since it was made (:func:`settle`), is taken away: made again as X-Plane comes. Never
  because its masks are missing: a host that does not answer changes nothing.
- *Soft banks.* Its water fades into the photo by the shores of each texture it has a mask of
  (``xpmesh.masks_in``), the mask linked beside it (``xpmesh.write_masks``), or made there from
  those of the other zoom where X-Plane's airports are not Live's own mesh's. Its masks are the
  host's files of the square, downloaded ahead, apart from its making (:class:`Masks`, its folder
  :func:`masks_of`); the square takes them where its folder is whole, else none. While the plugin
  holds X-Plane, at a start or a jump, it waits for them, up to :data:`MASKS_WAIT_S`. A square made
  early can wait longer, because nobody needs it yet. Without soft banks, all its water stays
  X-Plane's.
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
from collections.abc import Callable, Iterable, Sequence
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
"""The engine's version a square is made with: raised, it makes every square again at the next
start with X-Plane not running (:func:`settle`)."""
MASKED_ENGINE = ENGINE + 1
"""The same for the squares that take masks (:func:`made_from`): raised alone, it makes those
again, the others kept."""
MAKERS = 2
"""How many squares are made at once in flight, each in its own process with a lower priority than
X-Plane. :func:`start_makers` gives the number while the plugin holds X-Plane."""


def start_makers() -> int:
    """Return how many squares to make at once while the plugin holds X-Plane, from the computer's
    cores and memory."""
    from . import machine

    cores, ram_gb = machine.machine()
    return max(MAKERS, min(6, cores - 2, int(ram_gb // 3)))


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
    """What a square is made from, as its marker keeps it: the engine's version (:data:`ENGINE`, or
    :data:`MASKED_ENGINE`), X-Plane's DSF's size and time, and ``soft`` with the ``stamp`` of its
    masks where it takes some (:func:`masks_state`); empty where X-Plane has none. The one
    fingerprint :func:`settle` compares."""
    try:
        st = os.stat(source)
    except OSError:
        return ""
    engine, soft = (ENGINE, "") if stamp is None else (MASKED_ENGINE, f" soft {stamp}")
    return f"{engine} {st.st_size} {st.st_mtime_ns}{soft}"


MASKS = "masks"
"""In X-Plane's mesh folder, each square's masks downloaded from the host (:class:`Masks`), in a
folder of its own laid out as a region's (``textures``, ``rivers/textures``) with its
:data:`STAMP`: on the disk whole or not at all (written aside, then renamed)."""
STAMP = "stamp"
MASK_FILES = ("sea", "rivers")
"""The host's files of a square that hold its masks for X-Plane's mesh: its sea's, its rivers'."""
MASKS_WAIT_S = 20.0
"""How long the squares of a start or a jump wait for their masks, counted from its beginning."""


def masks_of(mesh: Path, square: Square) -> Path:
    """The folder of ``square``'s masks in X-Plane's mesh folder ``mesh`` (:data:`MASKS`)."""
    return mesh / MASKS / tile_name(*square)


def masks_state(folder: Path) -> tuple[bool, str | None]:
    """Whether a square's masks ``folder`` is on the disk whole, and its stamp: the worlds of its
    files (``sea=...,rivers=...``), None where the host offered the square none."""
    try:
        text = (folder / STAMP).read_text(encoding="utf-8").strip()
    except OSError:
        return False, None
    return True, text or None


def masks_on_disk(mesh: Path, square: Square) -> tuple[tuple[Path, ...] | None, str | None]:
    """The masks ``square`` takes: its folder and its stamp where it is whole and holds some,
    else None and None, made as without soft banks. The maker's rule and ``xplane-mesh``'s."""
    folder = masks_of(mesh, square)
    whole, stamp = masks_state(folder)
    return ((folder,), stamp) if whole and stamp else (None, None)


def _masks_bytes(mesh: Path, square: Square) -> int:
    """The bytes of ``square``'s masks downloaded (:func:`masks_of`)."""
    size = 0
    for path in masks_of(mesh, square).rglob("*"):
        with contextlib.suppress(OSError):
            size += path.stat().st_size if path.is_file() else 0
    return size


def record_stamp(kinds: object) -> str | None:
    """The stamp of the masks a square's record says it was made with (:func:`made_from`)."""
    mesh = str(kinds.get("mesh", "")) if isinstance(kinds, dict) else ""
    return mesh.partition(" soft ")[2] or None


def source_of(scenery: Path, square: Square) -> Path:
    """X-Plane's DSF of ``square``: in its Global Scenery ``scenery``, else its demo areas."""
    from orthostudio.dsf.xp12 import global_scenery_dsf

    return global_scenery_dsf(scenery, TileRef(*square))


def settle(
    root: Path, xplane: Path, log: Log, running: bool, soft_banks: bool, *, pack: Path
) -> None:
    """X-Plane's mesh ready for a start on ``xplane`` (``scenery.start_meshes``) where it is
    chosen (``scenery.own_sources``): its folder there, naming X-Plane's Global Scenery; with
    X-Plane not running (``running`` False), each square made from another DSF or engine than now,
    with ``soft_banks`` the other way, or whose masks came, or newer ones, since (its masks folder
    whole with another stamp than its record's: never because they are missing), taken away, its
    copy in the ``pack`` first (one whose copy cannot go kept, said, found again at the next start),
    then its record: made again as X-Plane comes and placed again. One made with masks is noted
    among the pack's fingerprints before it goes (``region.note_squares``): the pack set up again,
    no copy of a mask or water photo of before left there. The masks folders of squares with no
    record, a download cut short, and all of them without soft banks, taken away; the masks no
    square names any more too (``meshstore.prune``). A folder that cannot be written is said, the
    start going on with it as it is."""
    from .scenery import own_sources

    mesh = mesh_dir(root)
    if mesh not in own_sources(root):
        return
    try:
        _settle(mesh, xplane, log, running, soft_banks, pack)
    except OSError as e:
        log(f"X-Plane's mesh could not be checked: {e}")


def _settle(
    mesh: Path, xplane: Path, log: Log, running: bool, soft_banks: bool, pack: Path
) -> None:
    import shutil

    from orthostudio.install.library import tile_from_name
    from orthostudio.install.xplane import global_scenery_dir

    from .region import note_squares

    (mesh / TERRAIN_LISTS).mkdir(parents=True, exist_ok=True)
    scenery = global_scenery_dir(xplane)
    marker = read_marker(mesh)
    squares = recorded(marker)
    on_record = set(squares)  # a square made again keeps its masks folder for it

    def now_from(square: Square, kinds: object) -> str:
        """What the square would be made from now (:func:`made_from`): its masks folder's stamp
        where it is whole, else the stamp its record says, never made again for masks missing."""
        stamp = None
        if soft_banks:
            whole, stamp = masks_state(masks_of(mesh, square))
            if not whole:
                stamp = record_stamp(kinds)
        return made_from(source_of(scenery, square), stamp)

    stale = (
        []
        if running
        else [
            name
            for name, kinds in squares.items()
            if (tile := tile_from_name(name)) is None
            or not isinstance(kinds, dict)
            or kinds.get("mesh") != now_from((tile.lat, tile.lon), kinds)
        ]
    )
    # the pack's copy first: one placed since the pack was set up stays there otherwise
    # (``names.run_ops`` places none over a file), a link to it would name the new one; a square
    # whose copy cannot go keeps its record, found again at the next start
    held = [name for name in stale if not _out_of(pack, tile_from_name(name))]
    if held:
        log(f"X-Plane's mesh: {', '.join(held[:3])} kept as it is, its copy in Live's pack in use")
    stale = [name for name in stale if name not in held]
    note_squares(pack, mesh, {n: squares[n] for n in stale if record_stamp(squares[n])})
    for name in stale:
        del squares[name]
    doc = {**marker, "global_scenery": str(scenery), "squares": squares}
    if doc != marker:
        write_marker(mesh, doc)
    for name in stale:
        square = tile_from_name(name)
        if square is not None:
            drop_files(mesh, square, masks=False)  # made again with them, or swept just below
        else:
            with contextlib.suppress(FileNotFoundError):
                (mesh / TERRAIN_LISTS / f"{name}.txt").unlink()
    if not running:  # no square is being made nor its masks downloaded
        with contextlib.suppress(OSError), os.scandir(mesh / MASKS) as entries:
            for entry in entries:
                if not soft_banks or entry.name.startswith(".") or entry.name not in on_record:
                    shutil.rmtree(entry.path, ignore_errors=True)
        meshstore.prune(mesh)
    if stale:
        log(
            f"X-Plane's mesh: {len(stale)} square{'' if len(stale) == 1 else 's'} made again as "
            "X-Plane comes, X-Plane's scenery, the engine, soft banks or its masks changed since "
            f"({', '.join(stale[:3])}" + (f" and {len(stale) - 3} more)" if len(stale) > 3 else ")")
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
    """The bytes of a made square's files (:func:`_files`) and of its masks downloaded
    (:func:`masks_of`); not those beside the textures, links to them or small ones made from
    them."""
    size = 0
    for path in _files(mesh, square):
        with contextlib.suppress(OSError):
            size += path.stat().st_size
    return size + _masks_bytes(mesh, square)


def on_disk(mesh: Path) -> dict[Square, tuple[int, float]]:
    """The squares of X-Plane's mesh ``mesh`` on the disk, by their terrain lists: the bytes of
    their files and their masks (:func:`_size`) and when each was last used, its terrain list's
    time (:meth:`Maker.come`)."""
    from orthostudio.install.library import tile_from_name

    out: dict[Square, tuple[int, float]] = {}
    with contextlib.suppress(OSError), os.scandir(mesh / TERRAIN_LISTS) as entries:
        for entry in entries:
            name = entry.name
            square = tile_from_name(name.removesuffix(".txt")) if name.endswith(".txt") else None
            if square is None:
                continue
            try:
                st = entry.stat()
            except OSError:
                continue
            key = (str(mesh), square.lat, square.lon)
            known = _SIZES.get(key)
            if known is None or known[0] != st.st_mtime_ns:  # made, made again or used since
                known = _SIZES[key] = (st.st_mtime_ns, _size(mesh, square))
            out[(square.lat, square.lon)] = (known[1], st.st_mtime)
    return out


# each square's bytes as last counted, with its terrain list's time then: a square's files and
# masks read once, not at each count, which a start asks every few seconds while it makes them
_SIZES: dict[tuple[str, int, int], tuple[int, int]] = {}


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


def drop_files(mesh: Path, square: Square, masks: bool = True) -> int:
    """A made square's files deleted, its DSF first: an :class:`OSError` there (X-Plane holding it
    open, on Windows) is raised, the square left whole; then, with ``masks``, its masks downloaded
    (those beside the textures go once no square names them, ``meshstore.prune``): not where
    it is made again for them (:func:`settle`). Its record is kept: the square is made again as
    X-Plane comes, the pack not set up again for it. The bytes freed."""
    import shutil

    freed = _masks_bytes(mesh, square) if masks else 0
    folder = masks_of(mesh, square) if masks else None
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
    if folder is not None:
        shutil.rmtree(folder, ignore_errors=True)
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
    the masks of ``regions``, its masks folder (:func:`masks_of`). What :class:`Maker` and the
    command line's ``xplane-mesh`` make."""
    import sqlite3

    from orthostudio.airports import AirportIndex
    from orthostudio.dsf.zones import listed_airport_covers

    from .xpmesh import make_square, masks_in

    covers = []
    if airports is not None:
        with contextlib.suppress(OSError, sqlite3.Error):
            covers = listed_airport_covers(AirportIndex(airports), tile)
    masks = None if regions is None else masks_in(regions, tile, mesh)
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
    (:func:`made_from`, read first; ``stamp``: its masks folder's, :func:`masks_state`, None where
    it takes none, ``regions`` then None too)."""
    fingerprint = made_from(source, stamp)
    return fingerprint, make(TileRef(*square), source, mesh, overlays, airports, regions=regions)


class Maker:
    """The squares of X-Plane's mesh ``mesh`` made on this computer, kept in Live's disk space
    whatever the mesh Live streams onto (:meth:`kept`, :meth:`drop`). Where it is the ``index``-th
    of the pack's meshes (None where it is not), they are made as Live puts their files into the
    pack (:meth:`come`), as many at once as ``at_once`` says, in processes of their own, started
    for them and ended once none is left to make (``pool``: another executor, the tests', kept),
    in the background: Live's thread of the squares' files goes on with the others meanwhile.
    ``owner``: each square's mesh (``names.RegionTextures.owner``); ``added(square)``: its terrain
    list made, into the regions' textures (``names.SquareTextures.add``); ``plans()``: how many of
    the stream's plans have begun, and the number of the last one done (``Streamer.plans``);
    ``masks``: with soft banks, the squares' masks downloaded ahead (:class:`Masks`), None without;
    ``wait_until()``: when the squares stop waiting for their masks (:data:`MASKS_WAIT_S`);
    ``early(square)``: whether a square is made ahead of time, so it can wait longer for its masks;
    ``at_once(square)``: how many squares may be in progress for this one to be started too
    (``Streamer.squares_at_once``). Used from that one thread, and by the disk budget, under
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
        masks: Masks | None = None,
        wait_until: Callable[[], float] = lambda: 0.0,
        early: Callable[[Square], bool] = lambda square: False,
        at_once: Callable[[Square], float] = lambda square: MAKERS,
    ):
        self.mesh = mesh
        self.masks = masks
        self.wait_until = wait_until
        self.early = early
        self.at_once = at_once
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
        wait_until: Callable[[], float] = lambda: 0.0,
        early: Callable[[Square], bool] = lambda square: False,
        at_once: Callable[[Square], float] = lambda square: MAKERS,
    ) -> Maker:
        """The maker of X-Plane's mesh in Live's folder ``root``, making its squares where it is
        one of the pack's ``sources``; ``added_to(square, index)``: a square's terrain list into
        the regions' textures; with ``soft_banks``, their water faded through their masks
        downloaded ahead (:class:`Masks`), waited for until ``wait_until()``. ``at_once`` is
        :class:`Maker`'s. X-Plane's airport list where it is, its absence said once."""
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
            masks=Masks(sources[index], root, log) if soft_banks else None,
            wait_until=wait_until,
            early=early,
            at_once=at_once,
        )

    def grounds_left(self, squares: Iterable[Square]) -> int:
        """How many of ``squares`` are X-Plane's mesh made on this computer whose textures are not
        known yet (:meth:`_known`): a start counts them before its textures, which come with them.
        Read without the lock, which a square's making holds while it writes: one membership test
        each, which another thread's change of a set never breaks."""
        if self.index is None or self.scenery is None:
            return 0
        done = self.plans()[1]
        return sum(
            1
            for square in squares
            if self.owner(square) == self.index and not self._known(square, done)
        )

    def _known(self, square: Square, done: int) -> bool:
        """Whether a square's textures are known: made, its terrain list read (:meth:`_join`) and
        a plan begun after that done (``done``, the last plan's number)."""
        return (
            square in self.made
            and square not in self.unjoined
            and self.just_made.get(square, -1) < done
        )

    def come(self, square: Square) -> None:
        """Before a square's files go into the pack (``names.Names.make``): nothing where its
        ground is not X-Plane's mesh's, or is made (its DSF and its terrain list on the disk); else
        made in the background, the square waiting (``names.SquareWaitError``, tried again a
        second later) until it is; raises ``names.SquareError`` where its making failed, tried
        again later as a square's files.
        Made just now, it waits until its terrain list is read (:meth:`_join`), then until a plan
        begun after that is done: the stream plans its textures, known now, before its files
        count as made, which may end a start's wait (``streamer.start_count``). With soft banks, its
        masks and its neighbours' are asked first (:class:`Masks`), and it waits for its own until
        ``wait_until()``, or longer if it is made early."""
        if self.index is None or self.owner(square) != self.index or self.scenery is None:
            return
        if self.masks is not None:
            self.masks.ask(square)
        with self.lock:
            self._collect()
            files = self.mesh / dsf_rel_path(*square), square_list(self.mesh, square)
            if square in self.made and all(f.is_file() for f in files):
                if square in self.unjoined and not self._join(square):
                    raise SquareWaitError(why="its terrain list being read")
                if not self._known(square, self.plans()[1]):
                    raise SquareWaitError(why="its textures being planned")
                self.just_made.pop(square, None)
                self._used(square)
                return
            why = self.failed.pop(square, None)
            if why is not None:
                raise SquareError([(str(self.mesh / dsf_rel_path(*square)), why)])
            if square not in self.making:
                if len(self.making) >= self.at_once(square):
                    raise SquareWaitError(why="its ground waiting for its turn")
                masks, early = self.masks, self.early(square)
                waits = early or time.time() < self.wait_until()
                if masks and waits and masks.coming(square, patient=early):
                    raise SquareWaitError(why="its masks being downloaded")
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
            if self.masks is not None:  # its masks gone with it: asked again as it comes back
                self.masks.forget(square)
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

                at_once = start_makers()  # the pool's size, self.at_once may use less of it
                self._own = pools.RenewingPool(
                    lambda: ProcessPoolExecutor(
                        max_workers=at_once,
                        mp_context=pools.context(),
                        initializer=worker_ignores_ctrl_c,  # below X-Plane's threads
                    ),
                    self.log,
                )
                self._say(
                    f"X-Plane's mesh: its squares made on this computer as X-Plane comes, "
                    f"{at_once} at once at a start or a jump, {MAKERS} in flight"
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
        return (None, None) if self.masks is None else masks_on_disk(self.mesh, square)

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
        if self.masks is not None and record_stamp({"mesh": fingerprint}) is None:
            whole, _ = masks_state(masks_of(self.mesh, square))
            if not whole:
                self._say(
                    "  X-Plane's mesh: squares made without their masks, not downloaded yet: made "
                    "again with them at a later start with X-Plane closed"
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
        if self.masks is not None:
            self.masks.close()
        for pool in (self._pool, self._own):
            if pool is not None:
                pool.shutdown(wait=True, cancel_futures=True)
        with self.lock:
            self._collect()


class Masks:
    """The masks of X-Plane's squares downloaded ahead, apart from their making, in Live's process:
    a square asked (:meth:`ask`), then its eight neighbours, the squares asked themselves before any
    neighbour, :attr:`WORKERS` at once. Each square's host files (:data:`MASK_FILES`, the region
    lists Live keeps, read once a session: ``meshstore.read_host``, ``region_list``) compared once
    a session with its folder (``meshstore.due``); where any is due, all downloaded whole into a
    folder aside, its stamp written, then put in place of its folder (:func:`masks_of`): whole or
    absent. A square the host offers none gets a folder with an empty stamp. A file missing or
    damaged: that square not asked again this session; the host failing: none asked for
    :attr:`RETRY_S`; the disk full or refusing, Live's key refused, Live too old: none this
    session; a region's list that does not read: the squares no list names left as they are;
    each said once. Nothing of a failure kept on the disk: the next session tries again."""

    WORKERS = 4
    RETRY_S = 300.0

    def __init__(self, mesh: Path, root: Path, log: Log):
        self.mesh, self.root, self.log = mesh, root, log
        self._cond = threading.Condition()
        self._first: dict[Square, None] = {}  # asked themselves, nearest first as names asks
        self._later: dict[Square, None] = {}  # their neighbours
        self._busy: set[Square] = set()
        self._done: set[Square] = set()  # compared this session, or refused
        self._quiet_until = 0.0
        self._off = False
        self._closed = False
        self._threads: list[threading.Thread] = []
        self._listed: dict[str, dict[str, meshstore.File]] | None = None
        self._partial = False  # a region's list did not read: a square unlisted left as it is
        self._reading = threading.Lock()  # the lists read by one worker, once
        self._said: set[str] = set()

    def ask(self, square: Square) -> None:
        """``square``'s masks asked, then its neighbours': nothing for one compared already."""
        from .names import wrap

        lat, lon = square
        around = [(lat + a, wrap(lon + b)) for a in (-1, 0, 1) for b in (-1, 0, 1) if a or b]
        with self._cond:
            if self._off or self._closed:
                return
            if square not in self._done and square not in self._busy:
                self._later.pop(square, None)
                self._first[square] = None
            for near in around:
                if near not in self._done and near not in self._busy and near not in self._first:
                    self._later[near] = None
            if not self._threads:
                for i in range(self.WORKERS):
                    thread = threading.Thread(target=self._run, name=f"live-masks-{i}", daemon=True)
                    thread.start()
                    self._threads.append(thread)
            self._cond.notify_all()

    def coming(self, square: Square, patient: bool = False) -> bool:
        """Return whether ``square``'s masks are being downloaded or wait their turn
        (:meth:`Maker.come`). If the host does not answer, return False so that the caller goes on
        without them, unless it is ``patient``."""
        with self._cond:
            if self._off or (time.monotonic() < self._quiet_until and not patient):
                return False
            return square in self._busy or square in self._first or square in self._later

    def forget(self, square: Square) -> None:
        """``square``'s masks taken off the disk with it (:meth:`Maker.drop`): asked again."""
        with self._cond:
            self._done.discard(square)

    def close(self) -> None:
        """No square asked any more; one being downloaded is not put in place (a next session's
        start may sweep its folder meanwhile)."""
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    def _next(self) -> Square | None:
        with self._cond:
            while not self._closed and not self._off:
                wait = self._quiet_until - time.monotonic()
                if wait <= 0:
                    for queue in (self._first, self._later):
                        if queue:
                            square = next(iter(queue))
                            del queue[square]
                            self._busy.add(square)
                            return square
                    self._cond.wait()
                else:
                    self._cond.wait(wait)
            return None

    def _run(self) -> None:
        from .osxpregions import shipped_host

        url, token = shipped_host()
        with meshstore.client(token) as c:
            while (square := self._next()) is not None:
                try:
                    self._take(square, c, url)
                    refused = None
                except Exception as e:  # any: the square is made without them
                    refused = e
                with self._cond:
                    self._busy.discard(square)
                    if refused is None or self._closed:  # a session over says nothing more
                        self._done.add(square)
                        continue
                    kind = meshstore.failure(refused)
                    # the host's entry not read and none kept: the host failing a moment, waited out
                    cause = refused.__cause__ if isinstance(refused, meshstore.HostError) else None
                    if cause is not None and meshstore.failure(cause) == meshstore.HOST:
                        kind = meshstore.HOST
                    why = meshstore.why(refused)
                    if kind == meshstore.FILE:  # its own file: not again this session
                        self._done.add(square)
                        self._say(f"a square's masks did not come ({why})", "file")
                    elif kind == meshstore.HOST:  # asked again once the host may answer
                        self._first[square] = None
                        self._quiet_until = time.monotonic() + self.RETRY_S
                        self._say(f"the masks could not be downloaded ({why})", "host", retry=True)
                    else:
                        self._off = True
                        self._say(f"the masks are not downloaded any more ({why})", "off")

    def _say(self, text: str, key: str, retry: bool = False) -> None:
        """Said once a cause, under :attr:`_cond`."""
        if key not in self._said:
            self._said.add(key)
            later = f", tried again in {self.RETRY_S / 60:.0f} minutes" if retry else ""
            self.log(
                f"  X-Plane's mesh: {text}: squares without masks keep X-Plane's shores{later}"
            )

    def _files(self, c, url: str) -> dict[str, dict[str, meshstore.File]]:
        """Every square's host files that hold its masks, by its name, from the lists read once."""
        with self._reading:
            if self._listed is None:
                self._listed = self._read(c, url)
            return self._listed

    def _read(self, c, url: str) -> dict[str, dict[str, meshstore.File]]:
        self._partial = False  # this reading's
        if not url:
            raise meshstore.HostError("no host to download them from")
        host = meshstore.read_host(self.root, c, url)
        if host.too_old():
            raise meshstore.HostError("this Live is too old for the host's files")
        listed: dict[str, dict[str, meshstore.File]] = {}
        for region in host.lists:
            try:
                squares = meshstore.region_list(self.root, host, region, c, url)
            except meshstore.ListError as e:  # that region's alone, the others' read
                self._partial = True
                with self._cond:
                    self._say(str(e), f"list {region}")
                continue
            for name, files in squares.items():
                kept = {k: f for k, f in files.items() if k in MASK_FILES}
                if kept:
                    listed.setdefault(name, {}).update(kept)
        return listed

    def _take(self, square: Square, c, url: str) -> None:
        """``square``'s masks, where any is due, downloaded aside and put in place whole."""
        import shutil
        import tempfile

        from .filesystem import replace

        files = self._files(c, url).get(tile_name(*square), {})
        if not files and self._partial:  # perhaps in the region unread: left as it is
            return
        folder = masks_of(self.mesh, square)
        whole, stamp = masks_state(folder)
        have = dict(part.split("=", 1) for part in (stamp or "").split(",") if "=" in part)
        if whole and not meshstore.due(have, files, MASK_FILES) and set(have) <= set(files):
            return
        folder.parent.mkdir(parents=True, exist_ok=True)
        # a name of its own: a session stopped may still be downloading the same square
        aside = Path(tempfile.mkdtemp(prefix=f".{folder.name}.", suffix=".part", dir=folder.parent))
        try:
            meshstore.download_into(aside, files, c, url)
            stamp = ",".join(f"{k}={files[k].since}" for k in MASK_FILES if k in files)
            (aside / STAMP).write_text(stamp, encoding="utf-8")
            with self._cond:
                closed = self._closed
            if closed:  # its session over: never put in place behind a next one's start
                shutil.rmtree(aside, ignore_errors=True)
                return
            old = aside.with_suffix(".old")
            if folder.exists():
                replace(folder, old)  # a folder: onto no name, tried again on Windows
            try:
                replace(aside, folder)
            except OSError:
                with contextlib.suppress(OSError):
                    replace(old, folder)  # the masks of before back in place
                raise
            shutil.rmtree(old, ignore_errors=True)
        except BaseException:
            shutil.rmtree(aside, ignore_errors=True)
            raise
