# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The files of the squares round the aircraft, made as X-Plane comes and taken away behind it.

Live's pack keeps the ``.ter`` files, water masks and textures only for the squares of X-Plane's
window round the aircraft (``orthostudio.live.evict``'s ``xplane_tiles``) and a ring round it
(:data:`RING`): made when the window comes near, for a start before the plugin lets X-Plane go, in
flight a square of flight ahead; taken away once the window is two squares away (:data:`KEEP`),
the textures built kept (the disk budget's, ``orthostudio.live.evict``).

A square's files come from the regions whose DSFs the pack holds there and next to it
(:meth:`RegionTextures.owner`): its ``.ter`` files and water masks copied, or made from their
names (Live's own mesh); each texture not built, a name of the neutral texture of its size (a hard
link, :class:`NeutralPool`). A thread decides, a process of its own does the file operations
(:func:`run_ops`), and a square whose files fail is tried again later, never stopping the others.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from orthostudio.imagery.grid import TextureId
from orthostudio.textures.ter import (
    WATER_TRANSITION_PNG,
    TerParams,
    night_name,
    ter_center,
    ter_kind,
    ter_text,
)
from orthostudio.textures.ter import with_night as ter_with_night

from .evict import HYSTERESIS_DEG, tiles_of, xplane_tiles
from .filesystem import BINARY, in_linked_folder, place_file, replace, too_many_links
from .geo import _TEXTURE_RE, dsf_rel_path, haversine_m, parse_texture_name
from .region import Held, owners
from .route import KM_PER_DEG

Square = tuple[int, int]

RING = 1  # squares made round X-Plane's window: the next column's are there before X-Plane loads it
KEEP = 2  # squares farther than this from X-Plane's window lose their files
LAND, WATER, SEA = 1, 2, 4  # a texture's land, its rivers' and lakes' overlay, its sea's overlay
TER_KINDS = (("", LAND), ("_water_overlay", WATER), ("_sea_overlay", SEA))  # its .ter files
SEA_OVERLAY_TER = "_sea_overlay.ter"
"""The end of a terrain file's name laying the photo on water with a mask, which takes the decal."""
OTHER = 8  # a .ter of another kind: its name kept apart (:attr:`RegionTextures.others`)
KINDS = (LAND, WATER, SEA, OTHER)  # each kind a texture's files may come from a region of its own
MASK_RE = re.compile(r"^(\d+)_(\d+)_ZL(\d{2})\.png$")  # a water mask: a sea overlay's border
RIVER_MASKS = Path("rivers") / "textures"  # where a region of Live's mesh has its rivers' masks
RELEASE_BATCH = 4  # squares taken away at once, between the squares X-Plane will need
FAIL_RETRY_S = 10.0  # a square whose files could not all be made is tried again after this...
FAIL_RETRY_MAX_S = 300.0  # ... doubled each time, up to this
WAIT_RETRY_S = 1.0  # a square waiting for a texture being built at its old size: tried again
BEING_BUILT = "a texture being built"  # the reason of a square waiting for one, never a failure
GIVE_UP_S = 60.0  # a square failing this long holds X-Plane no more at a start: the log says it
LINKED = "its folder in Live's pack is another mesh's, on another disk: from Live's next start"
"""Why a square's DSF is not put into the pack (:func:`run_ops`): never written into another mesh's
folder; the next start makes that folder of the pack a real one (``region._fill_in``)."""
LIST_VERSION = 2  # of a region's list kept (one_region): another one is listed again


class Entry(NamedTuple):
    """A texture of the regions, where its centre is, and the files it takes
    (:meth:`RegionTextures.entries_of`), regions as indexes into the sources."""

    name: str
    lat: float
    lon: float
    zoom: int
    masks: int
    """The region its masks and its water photo come from."""
    files: dict[int, tuple[int, ...]]
    """Each kind of ``.ter`` it takes (:data:`TER_KINDS`, :data:`OTHER`), with the regions that
    have it, in their order: a kind's file from the first; each ``.ter`` of another kind from the
    first that names it. Empty for a texture known by its name alone (``streamer.TextureIndex``)."""

    @property
    def kinds(self) -> int:
        """The kinds of ``.ter`` it takes, as bits."""
        return sum(self.files)


def mask_name(name: str) -> str:
    """The water mask of a texture (``100000_148176_BI18.dds``: ``100000_148176_ZL18.png``)."""
    tex = parse_texture_name(name)
    return f"{tex.y}_{tex.x}_ZL{tex.zoom}.png" if tex is not None else ""


def wrap(lon: int) -> int:
    return (lon + 180) % 360 - 180


def distance(square: Square, center: tuple[float, float]) -> float:
    """How far ``square``'s middle is from ``center``, in degrees of latitude: what is made or
    downloaded first, the nearest."""
    lat, lon = center
    dlon = (square[1] + 0.5 - lon + 180) % 360 - 180
    return math.hypot(square[0] + 0.5 - lat, dlon * math.cos(math.radians(lat)))


def squares_within(points: Iterable[tuple[float, float]], km: float) -> set[Square]:
    """The squares some part of which lies within ``km`` of one of ``points``: their nearest point
    to it, along the ground."""
    out: set[Square] = set()
    for lat, lon in points:
        rows = math.ceil(km / KM_PER_DEG) + 1
        across = KM_PER_DEG * max(math.cos(math.radians(min(abs(lat) + rows, 89.0))), 0.01)
        columns = min(math.ceil(km / across) + 1, 180)
        for row in range(math.floor(lat) - rows, math.floor(lat) + rows + 1):
            if not -90 <= row < 90:
                continue
            for dc in range(-columns, columns + 1):
                column = wrap(math.floor(lon) + dc)
                west = (column - lon + 180) % 360 - 180  # its west edge from ``lon``, either way
                east = west + 1
                along = 0.0 if west <= 0 <= east else west if west > 0 else east
                near = (min(max(lat, row), row + 1), lon + along)
                if haversine_m(lat, lon, *near) <= km * 1000.0:
                    out.add((row, column))
    return out


def squares_round(
    points: Iterable[tuple[float, float]], ring: int, lag: float = HYSTERESIS_DEG
) -> set[Square]:
    """X-Plane's window round each point (``xplane_tiles``, ``lag`` 0 for a start's own), and
    ``ring`` squares round it."""
    out: set[Square] = set()
    for lat, lon in points:
        for row, column in xplane_tiles(lat, lon, lag):
            for dr in range(-ring, ring + 1):
                for dc in range(-ring, ring + 1):
                    out.add((row + dr, wrap(column + dc)))
    return out


TERRAIN_LISTS = "terrain-lists"
"""Where a region of Live's own mesh names its ``.ter`` files instead of holding them, a text file a
zip: each is made from its name as a square is made
(:func:`made_ter`). 698,351 files of a few hundred bytes took 2.9 GB of Europe's disk, a block
each, and as many to unpack at an install (2026-10-19)."""

LIVE_TER = TerParams(imprint_masks_to_dds=False, mask_zl=14, use_decal_on_terrain=True)
"""The terrain files of Live's mesh as they were first written: every one
of Europe's 698,351 made again from its name by :func:`made_ter` the same, byte for byte."""


def terrain_folder(source: Path) -> Path:
    """The folder that says a region's terrain: its ``terrain`` folder (AutoOrtho's regions, Live's
    of before), else its :data:`TERRAIN_LISTS`."""
    folder = source / "terrain"
    return folder if folder.is_dir() else source / TERRAIN_LISTS


def own_mesh(source: Path) -> bool:
    """Whether a region is of Live's own mesh, naming its terrain files in its lists, each made
    from its name (:func:`made_ter`); else they are copied from its ``terrain`` folder
    (AutoOrtho's regions, Live's of before, another tool's mesh)."""
    return terrain_folder(source).name == TERRAIN_LISTS


def _water_rank(kinds: int) -> int:
    """How much of a texture's water its files of a region mask: its sea (its border is the
    texture's mask, a file of the region), else its rivers and lakes, else none. A texture
    several owners name takes its masks from the highest (:meth:`RegionTextures.entries_of`)."""
    return 2 if kinds & SEA else 1 if kinds & WATER else 0


def made_ter(name: str) -> bytes:
    """A terrain file of Live's mesh made from its name alone, as its bake wrote it."""
    m = _TEXTURE_RE.match(name)
    if m is None or m[6] != "ter":
        raise ValueError(f"not a terrain file's name: {name}")
    t = TextureId(til_x=int(m[2]), til_y=int(m[1]), zl=int(m[4]), provider=m[3])
    lat, lon = ter_center(t)
    return ter_text(t, ter_kind(name), lat_med=lat, lon_med=lon, params=LIVE_TER).encode("ascii")


def folder_now(source: Path) -> list[int] | None:
    """The folder that says a region's terrain (:func:`terrain_folder`) as it is now, None where it
    has none: a file added or taken away there changes its time, a folder put in its place its
    identity too."""
    try:
        st = os.stat(terrain_folder(source))
    except OSError:
        return None
    return [st.st_mtime_ns, st.st_ino, st.st_size]


def region_list_file(lists: Path, source: Path) -> Path:
    """Where ``lists`` keeps a region's textures: named after its folder and its whole path, so
    that two regions of one name (AutoOrtho's and Live's) each have their own."""
    whole = os.path.normcase(os.path.abspath(source))
    return lists / f"{source.name}-{hashlib.sha1(whole.encode('utf-8')).hexdigest()[:12]}.json"


@dataclass
class OneRegion:
    """A region's textures by the square of their centre, {"lat,lon": {name: the kinds of ``.ter``
    it has (:data:`TER_KINDS`, :data:`OTHER`)}}, their zooms, the names of those of another kind,
    and whether its folder was listed for them (not its list kept), with why that list could not
    be kept."""

    squares: dict[str, dict[str, int]]
    zooms: list[int]
    others: dict[str, list[str]]
    listed: bool
    keep_error: str | None = None

    @property
    def count(self) -> int:
        return sum(len(names) for names in self.squares.values())


def _by_square(kinds: dict[str, int], others: dict[str, list[str]], listed: bool) -> OneRegion:
    """A region's textures as :func:`_listed` gives them, put by the square of their centre, once,
    as its list is made: a start reads them so and works out where a square's are only when it
    makes that square (:class:`SquareTextures`). The world's 3,712,375 worked out at every start
    took 5.4 s of it (the user's Mac, 2026-10-31)."""
    squares: dict[str, dict[str, int]] = {}
    zooms: set[int] = set()
    for name, kind in kinds.items():
        tex = parse_texture_name(name)
        if tex is None:
            continue
        lat, lon = tex.center
        squares.setdefault(f"{math.floor(lat)},{math.floor(lon)}", {})[name] = kind
        zooms.add(tex.zoom)
    return OneRegion(squares, sorted(zooms), others, listed=listed)


_LOCKS_GUARD = threading.Lock()
_LOCKS: dict[str, threading.Lock] = {}  # a region's list: one thread at a time reads or makes it


def _list_lock(path: Path) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(str(path), threading.Lock())


def one_region(source: Path, lists: Path | None) -> OneRegion:
    """A region's textures: from its list kept in ``lists`` while its ``terrain`` folder has not
    changed since, else listed from that folder, and the list kept for the next time.

    Europe's 684,455 ``.ter`` are listed in 2.4 s on the Mac; on a Windows computer in the cloud,
    whose disk is slow for so many files, the start's step that lists them took 57 s, and 19 s the
    next time (2026-10-03). So a region is listed before any start: by Live's install as it ends
    (``orthostudio.live.aoregions``), by the Windows setup and as Live's window opens
    (``session.keep_region_lists``). A start that comes while the window's thread lists a region
    waits for that list, never listing it again alongside."""
    if lists is None:
        return _by_square(*_listed(source), listed=True)
    path = region_list_file(lists, source)
    with _list_lock(path):
        now = folder_now(source)
        if now is None:  # no terrain folder: no textures, and no list kept
            return OneRegion({}, [], {}, listed=True)
        with contextlib.suppress(OSError, ValueError):
            data = json.loads(path.read_bytes())
            if (
                isinstance(data, dict)
                and data.get("version") == LIST_VERSION
                and data.get("folder") == now
                and isinstance(data.get("squares"), dict)
                and isinstance(data.get("zooms"), list)
                and isinstance(data.get("others"), dict)
            ):
                return OneRegion(data["squares"], data["zooms"], data["others"], listed=False)
        one = _by_square(*_listed(source), listed=True)  # now taken before: a change shows later
        data = {
            "version": LIST_VERSION,
            "folder": now,
            "squares": one.squares,
            "zooms": one.zooms,
            "others": one.others,
        }
        tmp = path.with_name(f".live-tmp-{os.getpid()}-{path.name}")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
            replace(tmp, path)
        except OSError as e:
            one.keep_error = str(e)
            with contextlib.suppress(OSError):
                tmp.unlink()
        return one


def _listed(source: Path) -> tuple[dict[str, int], dict[str, list[str]]]:
    """A region's textures from its ``terrain`` folder: {name: kinds}, {name: other .ter names}.
    An error on the way stops the start, never a list kept half made."""
    folder = terrain_folder(source)
    try:
        if folder.name == TERRAIN_LISTS:
            files = [
                line
                for lst in sorted(folder.glob("*.txt"))
                for line in lst.read_text(encoding="ascii").split()
            ]
        else:
            with os.scandir(folder) as entries:
                files = [entry.name for entry in entries]
    except OSError:
        return {}, {}
    return _kinds_of(files)


def square_list(source: Path, square: Square) -> Path:
    """The terrain list of a square of Live's own mesh: the ``.ter`` files its DSF names."""
    return source / TERRAIN_LISTS / f"{square[0]:+03d}{square[1]:+04d}.txt"


def named_by(source: Path, square: Square) -> frozenset[str]:
    """The textures the DSF of ``square`` of Live's own mesh names (:func:`square_list`), none
    where it has not come. Not every texture on a square: one on its edge may be named by the
    square beside it alone (27 such round LFPG, 2026-11-26)."""
    try:
        files = square_list(source, square).read_text(encoding="ascii").split()
    except OSError:
        return frozenset()
    return frozenset(_kinds_of(files)[0])


def _kinds_of(files: Iterable[str]) -> tuple[dict[str, int], dict[str, list[str]]]:
    """The textures terrain files are of, {name: kinds}, and their files of another kind."""
    kinds: dict[str, int] = {}
    others: dict[str, list[str]] = {}
    bits = dict(TER_KINDS)
    for file in files:
        m = _TEXTURE_RE.match(file)
        if m is None or m[6] != "ter":
            continue
        name = f"{m[1]}_{m[2]}_{m[3]}{m[4]}.dds"
        bit = bits.get(m[5] or "", OTHER)
        if bit == OTHER:
            others.setdefault(name, []).append(file)
        kinds[name] = kinds.get(name, 0) | bit
    return kinds, others


class RegionTextures:
    """Every texture of the regions a pack is made from, Live's own, AutoOrtho's and another
    tool's, with the files each region has for it, each region's list kept in ``lists`` where
    given (:func:`one_region`). ``front``: the squares whose DSF the pack takes from a region
    whatever their order, those put in front of Live (``region.setup_region``).

    ``entries_of`` gives a square's :class:`Entry`, worked out then from the owners of the squares
    each texture lies on (:meth:`owner`); ``zooms`` the textures' zooms; ``others`` each region's
    rare ``.ter`` of another kind; ``listed`` the regions whose folder was listed this time, and
    ``keep_error`` why a list could not be kept."""

    def __init__(
        self,
        sources: Sequence[Path],
        lists: Path | None = None,
        front: Mapping[Square, Path] | None = None,
        *,
        held: Held,
    ):
        self.sources = list(sources)
        self._squares: list[dict[str, dict[str, int]]] = []  # each region's, in their order
        self.zooms: set[int] = set()
        self.others: list[dict[str, list[str]]] = []  # each region's, in their order
        self.listed: list[Path] = []
        self.keep_error: str | None = None
        # what Live's own regions held as the pack was set up (region.pack_held): each square's
        # owner once (region.owners), the run's whole, a square of Live's coming in flight on one
        # none held taken in as it comes (grow)
        self.held = held
        self._owners = owners(self.sources, self.held, front)
        # held while a square's textures are worked out and kept, and while a region grows
        # (SquareTextures): never a square's kept from before a growth it missed
        self.lock = threading.Lock()
        for source in self.sources:
            one = one_region(source, lists)
            if one.listed and one.squares:  # not one with nothing yet (Live's own, in flight)
                self.listed.append(source)
            self.keep_error = self.keep_error or one.keep_error
            self._squares.append(one.squares)
            self.zooms.update(one.zooms)
            self.others.append(one.others)
        self._count = self._counted()

    def _counted(self) -> int:
        """How many textures, a name in two regions once: only the squares of several to look in."""
        seen: dict[str, int] = {}
        for squares in self._squares:
            for key in squares:
                seen[key] = seen.get(key, 0) + 1
        count = sum(len(names) for squares in self._squares for names in squares.values())
        for key, regions in seen.items():
            if regions > 1:
                sets = [set(squares[key]) for squares in self._squares if key in squares]
                count -= sum(len(names) for names in sets) - len(set().union(*sets))
        return count

    def __len__(self) -> int:
        return self._count

    def owner(self, square: Square) -> int | None:
        """The region whose DSF the pack holds for ``square`` (``region.owners``, as the pack was
        set up); None where none has one, no DSF of the pack naming a texture there, until a
        square of Live's own mesh comes there in flight (:meth:`grow`)."""
        return self._owners.get(square)

    def dsf_of(self, square: Square) -> Path | None:
        """The DSF the pack takes for ``square`` (:meth:`owner`), None where its owner has none
        yet (a square of Live's own mesh still to come) or none holds it: what a square puts into
        the pack after its files (``Names.make``)."""
        i = self.owner(square)
        dsf = None if i is None else self.sources[i] / dsf_rel_path(*square)
        return dsf if dsf is not None and dsf.is_file() else None

    def grow(self, source: Path, square: Square) -> set[Square]:
        """``square`` of Live's own mesh come into ``source`` in flight (``meshstore.fetch``): the
        names of its terrain list added to that region's (added only: a list grows, nothing taken
        away), under :attr:`lock`. Returns the squares whose textures may have changed, the
        square's and those round it: a texture on its edge has its centre next to it."""
        try:
            names = square_list(source, square).read_text(encoding="ascii")
        except OSError:
            names = ""
        kinds, others = _kinds_of(names.split())
        i = self.sources.index(source)
        self._owners.setdefault(square, i)  # its owner where none held it (region.owners)
        squares = self._squares[i]
        for name, kind in kinds.items():
            tex = parse_texture_name(name)
            lat, lon = tex.center
            key = f"{math.floor(lat)},{math.floor(lon)}"
            had = squares.get(key, {})  # a new dict, never one being read changed
            squares[key] = {**had, name: had.get(name, 0) | kind}
            self.zooms.add(tex.zoom)
        for name, files in others.items():
            self.others[i][name] = sorted({*self.others[i].get(name, ()), *files})
        lat, lon = square
        return {(lat + dl, wrap(lon + dn)) for dl in (-1, 0, 1) for dn in (-1, 0, 1)}

    def entries_of(self, square: Square) -> list[Entry]:
        """The textures whose centre is in ``square``, where that centre is worked out now, with
        the files the DSFs of the pack name for them, one rule for every region: a texture takes
        the kinds of ``.ter`` of each owner (:meth:`owner`) of the squares it lies on that names
        it, each kind's file from the first of them that has it, each ``.ter`` of another kind
        (:data:`OTHER`) from the first of them that names it, its masks from the one whose files
        mask most of its water (:func:`_water_rank`), the first of those. A texture on the line
        between two owners so has every file either DSF names. A texture no owner names, no DSF of
        the pack names: left out."""
        key = f"{square[0]},{square[1]}"
        named: dict[str, list[tuple[int, int]]] = {}  # name: (region, its kinds), in their order
        for i, squares in enumerate(self._squares):
            for name, kinds in squares.get(key, {}).items():
                named.setdefault(name, []).append((i, kinds))
        out: list[Entry] = []
        for name, regions in named.items():
            tex = parse_texture_name(name)
            owners = {self.owner(on) for on in tiles_of(tex)}
            theirs = [(i, kinds) for i, kinds in regions if i in owners]
            if not theirs:
                continue
            files: dict[int, tuple[int, ...]] = {}
            for i, kinds in theirs:
                for kind in KINDS:
                    if kinds & kind:
                        files[kind] = (*files.get(kind, ()), i)
            masks = max(theirs, key=lambda got: _water_rank(got[1]))[0]  # the first of the highest
            lat, lon = tex.center
            out.append(Entry(name, lat, lon, tex.zoom, masks, files))
        return out

    def entries(self) -> Iterator[Entry]:
        """Every texture, square by square: what a start no longer does (the tests)."""
        keys = dict.fromkeys(key for squares in self._squares for key in squares)
        for key in keys:
            lat, lon = (int(v) for v in key.split(","))
            yield from self.entries_of((lat, lon))


class SquareTextures:
    """The regions' textures by the square of their centre, as the streamer's index gives them
    (``streamer.TextureIndex.by_tile``): a square's worked out the first time it is asked for, as
    its files are made round the aircraft, and kept (:meth:`RegionTextures.entries_of`)."""

    def __init__(self, region: RegionTextures):
        self._region = region
        self._made: dict[Square, list[Entry]] = {}

    def get(self, square: Square, default: Sequence[Entry] = ()) -> Sequence[Entry]:
        made = self._made.get(square)
        if made is None:
            with self._region.lock:
                made = self._made.get(square)
                if made is None:
                    made = self._made[square] = self._region.entries_of(square)
        return made or default

    def grow(self, source: Path, square: Square) -> None:
        """A square of Live's own mesh come into ``source`` in flight: its region's list grown
        (:meth:`RegionTextures.grow`), the textures of the squares round it worked out again when
        next asked for, under the lock that keeps them: none kept from before."""
        with self._region.lock:
            for one in self._region.grow(source, square):
                self._made.pop(one, None)


class NeutralPool:
    """The neutral textures the names of textures not built lead to: one of each size, and a copy
    of it each time one has as many names as its disk allows (32,767 on a Mac, 1,023 on NTFS)."""

    def __init__(self, pack_dir: Path):
        self.pack_dir = pack_dir
        self.lock = threading.Lock()
        self.current: dict[int, int] = {}  # a size's copy names are linked to now

    def path(self, top: int, copy: int = 0) -> Path:
        from .region import neutral_file

        base = self.pack_dir / neutral_file(top)
        return base if copy == 0 else base.with_name(f"{base.stem}-{copy + 1}{base.suffix}")

    def _ensure(self, top: int, copy: int) -> Path:
        from .region import ensure_neutral

        path = self.path(top, copy)
        if not path.exists():
            base = ensure_neutral(self.pack_dir, top)
            if copy:
                tmp = path.with_name(f".live-tmp-{os.getpid()}-{path.name}")
                shutil.copyfile(base, tmp)
                replace(tmp, path)
        return path

    def link(self, top: int, dst: Path) -> bool:
        """``dst`` made a name of the neutral texture of size ``top``; False when it exists."""
        with self.lock:
            copy = self.current.get(top, 0)
            while True:
                src = self._ensure(top, copy)
                try:
                    os.link(src, dst)
                except FileExistsError:
                    return False
                except OSError as e:
                    if not too_many_links(e):
                        raise
                    copy += 1
                    continue
                self.current[top] = copy
                return True

    def replace(self, top: int, path: Path) -> None:
        """``path`` made a name of the neutral texture of size ``top`` again, atomically."""
        tmp = path.with_name(f".live-tmp-{os.getpid()}-{path.name}")
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        self.link(top, tmp)
        replace(tmp, path)


class SquareError(Exception):
    """Files of a square that could not be made or taken away: [(path, error)]."""

    def __init__(self, errors: list[tuple[str, str]]):
        super().__init__(
            f"{errors[0][1]} ({errors[0][0]})"
            + (f", and {len(errors) - 1} more" if len(errors) > 1 else "")
        )
        self.errors = errors


class SquareWaitError(Exception):
    """A square whose files wait: a texture on it, being built, still has its old zoom's size
    (orthostudio.live.region.set_zooms); made a moment later, once it is built at the new one."""


def with_decal(ter: bytes, decal: str, *, on_water: bool = False) -> bytes:
    """A ``.ter`` file with the decal Live's settings choose: its ``DECAL_LIB`` line naming
    ``lib/g10/decals/<decal>``, or gone when ``decal`` is empty. ``on_water``: a file laying the
    photo on the water through a mask (:func:`photo_on_water`), which takes it too, its line put
    before ``WET`` as Build's pack puts it, so that the grain goes on where the photo does rather
    than stopping at the shore (2026-11-16, as Ortho4XP does). Any other file with no such line is
    left as it is."""
    from orthostudio.decals import decal_lib

    lines = ter.split(b"\n")
    if not any(line.startswith(b"DECAL_LIB ") for line in lines):
        if not (on_water and decal):
            return ter
        from orthostudio.textures.ter import with_decal as with_decal_line

        return with_decal_line(ter.decode("latin-1"), decal).encode("latin-1")
    out = []
    for line in lines:
        if line.startswith(b"DECAL_LIB "):
            if decal:
                out.append(b"DECAL_LIB " + decal_lib(decal).encode("ascii"))
        else:
            out.append(line)
    return b"\n".join(out)


def with_night(ter: bytes, lit: str | None) -> bytes:
    """A land ``.ter`` file naming its night texture ``lit`` (``LIT_TEX_NOWRAP``) right after its
    photo, or naming none when ``lit`` is None. X-Plane adds it to the photo at night."""
    return ter_with_night(ter.decode("ascii"), lit).encode("ascii")


class NightPool(NeutralPool):
    """The black night texture the names of night textures not built lead to, and its copies."""

    def path(self, top: int = 0, copy: int = 0) -> Path:
        from .region import NIGHT_NEUTRAL

        base = self.pack_dir / NIGHT_NEUTRAL
        return base if copy == 0 else base.with_name(f"{base.stem}-{copy + 1}{base.suffix}")

    def _ensure(self, top: int, copy: int) -> Path:
        from .region import ensure_night_neutral

        path = self.path(top, copy)
        if not path.exists():
            base = ensure_night_neutral(self.pack_dir)
            if copy:
                tmp = path.with_name(f".live-tmp-{os.getpid()}-{path.name}")
                shutil.copyfile(base, tmp)
                replace(tmp, path)
        return path


class WaterPool(NeutralPool):
    """The placeholders the names of water photos not made lead to (orthostudio.live.waterphoto):
    one of each size, its header and a hole, X-Plane's water alone, and its copies."""

    def path(self, top: int, copy: int = 0) -> Path:
        from .dds import size_of

        base = self.pack_dir / "_live" / f"water-{size_of(top)}.dds"
        return base if copy == 0 else base.with_name(f"{base.stem}-{copy + 1}{base.suffix}")

    def _ensure(self, top: int, copy: int) -> Path:
        from .waterphoto import write_placeholder

        path = self.path(top, copy)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            write_placeholder(path, top)
        return path


WATER_PLACEHOLDERS = "water-*.dds"  # the water photos' placeholders and their copies
NIGHT_BLACK = "night*.dds"  # the black night texture and its copies
NEUTRAL = "neutral*.dds"  # the neutral texture and its copies: what a texture's name leads to
# until the texture is built


def _inodes(pack: Path, pattern: str) -> set[tuple[int, int]]:
    """(device, inode) of the files of the pack's ``_live`` folder ``pattern`` names: one file and
    its copies, which a name made from it leads to until something is written there."""
    out = set()
    for path in (pack / "_live").glob(pattern):
        with contextlib.suppress(OSError):
            st = os.stat(path)
            out.add((st.st_dev, st.st_ino))
    return out


def photo_on_water(path: str, water: tuple | None) -> bool:
    """Whether the terrain file ``path`` lays the photo on the water through a mask, so takes the
    decal as the land does (:func:`with_decal`): one naming Live's water photo (``water``, from
    ``waterphoto.ter_text``: the sea's, and rivers' and lakes' with soft banks); else, a file as
    its region or its name makes it, the sea's (``_sea_overlay``, its mask its border). Never the
    even grey border of rivers and lakes, which lays the photo over all their water, nor X-Plane's
    water alone: no grain on open water."""
    if water is not None:
        return water[0] == "photo"
    return path.endswith(SEA_OVERLAY_TER)


def _ter_text(
    text: bytes, decal: str | None, lit: str | None, night: bool, *, on_water: bool = False
) -> bytes:
    """A ``.ter`` file as the pack has it: the decal Live's settings choose (on the photo laid on
    the water too, ``on_water``: :func:`with_decal`), and its night texture when the night lights
    are on (``lit``: the land's; None for the water's files)."""
    if decal is not None:
        text = with_decal(text, decal, on_water=on_water)
    return with_night(text, lit) if night else text


def _copy_small(src: str, dst: str) -> None:
    """A small file (a ``.ter``, a water mask) copied, never over another one. A copy is the
    fastest there is on APFS and writes the least: 0.11 ms and 4.8 KB for a ``.ter``, against 0.17
    ms and 7 KB for a clone and 0.26 ms and 11.7 KB for a hard link (2026-09-30); and the same on
    every disk, across disks too."""
    with open(src, "rb") as f:
        data = f.read()
    _write_new(dst, data)


def _write_new(dst: str, data: bytes) -> None:
    """``data`` as a new file at ``dst``, never over another one (O_EXCL)."""
    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | BINARY, 0o644)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view) :]
    except BaseException:
        os.close(fd)
        with contextlib.suppress(OSError):
            os.unlink(dst)
        raise
    os.close(fd)


def built_files(pack: Path) -> list[str]:
    """The textures whose file holds something built: their name no longer leads to the neutral
    texture or one of its copies. Read once, when Live's record of its textures was lost
    (orthostudio.live.pack.load_built): what it named stayed on the disk, uncounted, never made
    neutral again nor taken away with its square (the review of 2026-11-17)."""
    neutral = _inodes(pack, NEUTRAL)
    out = []
    with contextlib.suppress(FileNotFoundError), os.scandir(pack / "textures") as entries:
        for entry in entries:
            if not entry.name.endswith(".dds") or parse_texture_name(entry.name) is None:
                continue
            with contextlib.suppress(OSError):
                st = os.stat(entry.path)  # a DirEntry's has no inode on Windows
                if (st.st_dev, st.st_ino) not in neutral:
                    out.append(entry.name)
    return out


def _neutral_tops(pack: Path) -> dict[tuple[int, int], int]:
    """(device, inode) of the neutral texture and its copies, each with its sharpest level."""
    from . import dds

    out = {}
    for path in (pack / "_live").glob("neutral*.dds"):
        with contextlib.suppress(OSError, ValueError):
            st = os.stat(path)
            out[(st.st_dev, st.st_ino)] = dds.read_top(path)
    return out


_POOLS: dict[str, NeutralPool] = {}  # a worker's neutral textures, by pack
_NIGHT_POOLS: dict[str, NeutralPool] = {}  # its black night textures
_WATER_POOLS: dict[str, NeutralPool] = {}  # its water photos' placeholders


def _water_pool(pack_dir: str) -> NeutralPool:
    return _WATER_POOLS.get(pack_dir) or _WATER_POOLS.setdefault(
        pack_dir, WaterPool(Path(pack_dir))
    )


def _ignore_ctrl_c() -> None:
    """The file operations' process: Ctrl-C is for Live's, which closes it. It printed a
    KeyboardInterrupt at every stop of Live since it came (2026-09-30)."""
    import signal

    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if hasattr(signal, "SIGBREAK"):  # Windows: Live's Ctrl-Break reaches its whole group
        signal.signal(signal.SIGBREAK, signal.SIG_IGN)


def _night_named(pack_dir: str, lit: str, unlit: list[tuple[str, str]]) -> str | None:
    """A land ``.ter``'s night texture ``lit``, its black name made first if it is not there
    (:class:`NightPool`): ``lit`` if it is there then, else None, the error said in ``unlit``: the
    land then names none and has no lights at night. Made apart, a name that failed left its
    ``.ter`` naming a file not there, which X-Plane could not load (discussion 37)."""
    from .region import NIGHT_FOLDER

    path = Path(pack_dir) / NIGHT_FOLDER / lit
    try:
        if not os.path.lexists(path):  # made, or there already (NeutralPool.link)
            pool = _NIGHT_POOLS.get(pack_dir) or _NIGHT_POOLS.setdefault(
                pack_dir, NightPool(Path(pack_dir))
            )
            pool.link(0, path)
    except OSError as e:
        unlit.append((str(path), f"{type(e).__name__}: {e}"))
        return None
    return lit


def _unlit(ter: str) -> None:
    """A land ``.ter`` there naming its night texture, written again naming none: its night could
    not be named (:func:`_night_named`), and X-Plane could not load a file naming it. Its file
    being written is swept at the next start (``region.remove_temps``)."""
    try:
        with open(ter, "rb") as f:
            text = f.read()
    except FileNotFoundError:  # not there: made naming none
        return
    if b"LIT_TEX" not in text:
        return
    path = Path(ter)
    tmp = path.with_name(f".live-tmp-{os.getpid()}-{path.name}")
    with contextlib.suppress(FileNotFoundError):
        os.unlink(tmp)
    _write_new(str(tmp), with_night(text, None))
    replace(tmp, path)


def run_ops(pack_dir: str, ops: Sequence[tuple]) -> dict:
    """The file operations of a square (:class:`Names`), in a process of its own: made from Live's
    process they waited for Python's lock after each system call, 5.8 s alone becoming 14.3 s at a
    real start, several minutes behind a busy thread (the review of 2026-09-30).

    ``ops``: ("file", source, destination), a ``.ter`` or a water mask copied if not there;
    ("ter", source, destination, decal), a ``.ter`` copied with its decal (:func:`with_decal`);
    ("make", source, destination, decal), the same made from its name (a region naming its
    terrain files); ("name", top, destination), a name of the neutral texture made if not there;
    ("fit", top, destination, level built or None), the same, and a texture there already set to
    the size ``top`` gives if it has another (a new zoom: orthostudio.live.region.set_zooms), its
    levels kept, nothing downloaded; ("check", top, destination), a texture being built: a name
    of the neutral texture made if it has no file yet, said ``stale`` if it still has another
    size; ("drop", path), a file removed; ("drop_name", path), a texture's name removed only
    while it leads to the neutral texture (one built since stays); ("drop_night", path), a night
    texture's name removed while still black and once its land ``.ter`` is gone. The ``.ter``
    operations may carry two more: the land's night texture and whether the night lights are on
    (:func:`with_night`), its black name then made first, its ``.ter`` there or not (one left
    naming a night not there gets it back), and named only if it is there (:func:`_night_named`):
    a night that could not be named is said in ``unlit``, its land naming none, a ``.ter`` there
    written again without it (:func:`_unlit`); a ``make`` one a third, what its water names
    (:func:`orthostudio.live.waterphoto.ter_text`). ("water", top, destination, land, level built
    or None), a water photo: made from its land where the land is built and it holds no photo yet
    (``watered``, with those that hold one; why one could not be made in ``water_errors``, never
    an error of the square), else a name of the placeholder of its size if not there;
    ("drop_water", path, mask), a water photo and its mask removed while it holds no photo, kept
    with its texture else, as a night texture built is; ("place", source, destination), a file of a
    region put into one of Live's packs where it lacks it, as a start places one (a square's DSF,
    its overlay: :meth:`Names.make`), never after a file that could not be made nor through a
    folder of the pack that is a link to another mesh's (:data:`LINKED`). Every error is reported,
    none stops the others."""
    pack = Path(pack_dir)
    pool = _POOLS.get(pack_dir) or _POOLS.setdefault(pack_dir, NeutralPool(pack))
    placed = dropped = 0
    named: list[str] = []
    missing: list[str] = []
    errors: list[tuple[str, str]] = []
    unlit: list[tuple[str, str]] = []
    neutral: set[tuple[int, int]] | None = None
    night_black: set[tuple[int, int]] | None = None
    tops: dict[tuple[int, int], int] | None = None
    fitted: dict[str, int] = {}
    stale: list[str] = []
    watered: dict[str, int] = {}  # water photos holding a photo: the level of the land they follow
    filled: list[str] = []  # those made just now from their land
    water_errors: list[tuple[str, str]] = []
    placeholders: set[tuple[int, int]] | None = None
    for op in ops:
        kind = op[0]
        try:
            if kind == "file":
                if not os.path.lexists(op[2]):
                    _copy_small(op[1], op[2])
                    placed += 1
            elif kind in ("ter", "make"):
                lit, night = (op[4], op[5]) if len(op) > 5 else (None, False)
                # its night's name made, the .ter there too: one naming a night gone gets it back
                if night and lit is not None:
                    lit = _night_named(pack_dir, lit, unlit)
                    if lit is None:
                        _unlit(op[2])
                if not os.path.lexists(op[2]):
                    water = None
                    if kind == "ter":
                        with open(op[1], "rb") as f:
                            text = f.read()
                    else:  # a region naming its terrain files: made from the name
                        text = made_ter(os.path.basename(op[2]))
                        water = op[6] if len(op) > 6 else None  # what its water names
                        if water is not None:
                            from .waterphoto import ter_text

                            text = ter_text(text, water)
                    on_water = photo_on_water(op[2], water)
                    _write_new(op[2], _ter_text(text, op[3], lit, night, on_water=on_water))
                    placed += 1
            elif kind == "water":  # a water photo, before the terrain files naming it
                from . import waterphoto

                top, water, land = op[1], Path(op[2]), Path(op[3])
                level = fitted.get(land.name, op[4])  # set to the zoom's size just now
                if placeholders is None:
                    placeholders = _inodes(pack, WATER_PLACEHOLDERS)
                if os.path.lexists(water):
                    st = os.stat(water)
                    empty = (st.st_dev, st.st_ino) in placeholders
                else:
                    _water_pool(pack_dir).link(top, water)
                    st = os.stat(water)  # the placeholder, perhaps made by this first name
                    placeholders.add((st.st_dev, st.st_ino))
                    empty = True
                if level is not None and empty:
                    try:
                        made = waterphoto.make(land, level)
                    except Exception as e:  # its placeholder stays: X-Plane's water alone
                        water_errors.append((land.name, f"{type(e).__name__}: {e}"))
                        made = None
                    if made is not None:
                        watered[land.name] = made
                        filled.append(land.name)
                elif level is not None:  # it holds its land's photo: made with it
                    watered[land.name] = level
            elif kind == "drop_water":
                if placeholders is None:
                    placeholders = _inodes(pack, WATER_PLACEHOLDERS)
                try:
                    st = os.stat(op[1])
                except FileNotFoundError:
                    st = None
                if st is None or (st.st_dev, st.st_ino) in placeholders:
                    for path in (op[1], op[2]):
                        with contextlib.suppress(FileNotFoundError):
                            os.unlink(path)
                            dropped += 1
            elif kind == "drop_night":  # never while its land .ter, which names it, is there
                if night_black is None:
                    night_black = _inodes(pack, NIGHT_BLACK)
                land = os.path.basename(op[1])[: -len("_LIT.dds")] + ".ter"
                st = os.stat(op[1])
                if (st.st_dev, st.st_ino) in night_black and not os.path.lexists(
                    pack / "terrain" / land
                ):
                    os.unlink(op[1])
                    dropped += 1
            elif kind == "name":
                if not os.path.lexists(op[2]) and pool.link(op[1], Path(op[2])):
                    named.append(os.path.basename(op[2]))
            elif kind in ("fit", "check"):
                top, dst = op[1], Path(op[2])
                if not os.path.lexists(dst):
                    # a texture being built gets the neutral name too, until the builder writes
                    # its file over it: its .ter files come next, and X-Plane loading the square
                    # before it was written found them naming no file and stopped (issue 28)
                    if pool.link(top, dst) and kind == "fit":
                        named.append(dst.name)
                    continue
                if tops is None:
                    tops = _neutral_tops(pack)
                st = os.stat(dst)
                was = tops.get((st.st_dev, st.st_ino))
                if was is None:
                    from . import dds

                    try:
                        was = dds.read_top(dst)
                    except ValueError:  # no texture of Live's (the user's own file): left as it is
                        continue
                    neutral_name = False
                else:
                    neutral_name = True
                if was == top:
                    continue
                if kind == "check":
                    stale.append(dst.name)
                elif neutral_name or op[3] is None:  # nothing built in it: the neutral of its size
                    pool.replace(top, dst)
                    from .waterphoto import follow

                    follow(dst, None)  # its water photo, if any, the placeholder of its size
                else:  # its neutral texture made first: another process may not have yet
                    from .region import ensure_neutral
                    from .texture import resize

                    fitted[dst.name] = resize(dst, op[3], was, top, ensure_neutral(pack, top))
            elif kind == "place":  # after the files it names: X-Plane reads it with them
                if errors or missing:
                    continue
                dst = Path(op[2])
                if not os.path.lexists(dst):
                    if in_linked_folder(dst):
                        raise OSError(LINKED)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    if place_file(Path(op[1]), dst, symlink=True) == "copied":
                        st = os.stat(op[1])  # dated as its source, as a start's copy (overlays)
                        os.utime(dst, ns=(st.st_atime_ns, st.st_mtime_ns))
                    placed += 1
            elif kind == "drop":
                os.unlink(op[1])
                dropped += 1
            elif kind == "drop_name":
                if neutral is None:
                    neutral = _inodes(pack, NEUTRAL)
                st = os.stat(op[1])
                if (st.st_dev, st.st_ino) in neutral:
                    os.unlink(op[1])
                    dropped += 1
        except FileExistsError:
            pass
        except FileNotFoundError as e:
            if kind in ("file", "ter"):
                missing.append(op[1])
            elif kind in ("fit", "check", "place"):  # never a square readable without them
                errors.append((str(op[2]), f"{type(e).__name__}: {e}"))
        except OSError as e:  # said with its file: the one made, else the one removed
            errors.append(
                (str(op[1] if kind.startswith("drop") else op[2]), f"{type(e).__name__}: {e}")
            )
    return {
        "placed": placed,
        "named": named,
        "dropped": dropped,
        "missing": missing,
        "errors": errors,
        "unlit": unlit,
        "fitted": fitted,
        "stale": stale,
        "watered": watered,
        "filled": filled,
        "water_errors": water_errors,
    }


class Names:
    """The pack's files of the squares round the aircraft (the module's docstring): a thread
    decides which squares, a process of its own does their file operations (:func:`run_ops`).
    :meth:`want` says which squares, :meth:`ready` whether they are there.

    ``busy(name)``, called under ``lock`` (the streamer's): whether the streamer has that texture
    built, queued or building, never taken away. ``forget(name)``, under ``lock`` too: a texture
    whose file was missing and got a neutral name, built again if it was recorded as built.
    ``release``: whether squares lose their files at all (not in a pack of before, which has
    every square's: orthostudio.live.region). A square whose files could not all be made is tried
    again later (:data:`FAIL_RETRY_S`), and holds a start no longer than :data:`GIVE_UP_S`. One
    whose files could not all be taken away is ``present``, never ``done``: wanted again, it is
    made at once, its files gone made again; else its take-away is tried again later.

    A new zoom sets each texture to its size as its square is made (:meth:`make`): ``building``,
    ``level_of`` and ``refit``, under ``lock`` too, say which the builder has taken (being
    written soon: the square waits for it), the level built, and the level a texture set to its
    size keeps, said before the builder may take it. One only queued is set at once: waiting for
    every queued texture of a square held the square of a start up to :data:`GIVE_UP_S`, and
    X-Plane went on without it (three starts, 2026-10-10). ``fitting``: the textures being set,
    which the builder does not write meanwhile. One process sets them, at a start too: shared
    between the builder's processes, they took the start's encoders from the photos X-Plane waits
    for, 7 s more on an 8-core Shadow PC at a cold start, 14 s at a new zoom (2026-10-11).

    ``water``: what the water terrain files of Live's own mesh name, as the pack's record says
    (``region.water_record``, never the settings, as ``night``): None, the masks, as before the
    water photos; else a water photo for the sea's (``waterphoto``), and for rivers and lakes the
    even grey border, or with ``rivers_fade`` their water photo where their region has their mask
    (:meth:`_water_mask`). A texture's water photo and its mask are made with its other files,
    before the terrain files naming them, the water photo from its land where the land is built
    already (a texture built before its square was made, before the water photos, or set to a new
    zoom): never one holding no photo beside a land that holds one, which X-Plane would show as
    its water alone until the land was built again. ``watered``, under ``lock``: a water photo
    holding its land's photo, and the level it follows (evict.usage). Taken away with its square
    only while it holds none: one made stays with its texture, as a night texture does, or each
    flight back over the same water would have it made again."""

    def __init__(
        self,
        pack_dir: Path,
        textures: dict[Square, list[Entry]],
        sources: Sequence[Path],
        top_of: Callable[[str], int],
        lock: threading.Lock,
        busy: Callable[[str], bool],
        forget: Callable[[str], None] = lambda name: None,
        log: Callable[[str], None] = print,
        release: bool = True,
        others: Sequence[dict[str, list[str]]] = (),
        building: Callable[[str], bool] = lambda name: False,
        level_of: Callable[[str], int | None] = lambda name: None,
        refit: Callable[[str, int], None] = lambda name, level: None,
        decal: str | None = None,
        night: bool = False,
        water=None,
        watered: Callable[[str, int], None] = lambda name, level: None,
        ground: Callable[[Square], Path | None] = lambda square: None,
        overlay: Callable[[Square], tuple[Path, Path] | None] = lambda square: None,
        rivers_coming: Callable[[Square], bool] = lambda square: False,
    ):
        self.pack_dir = pack_dir
        # a square's DSF (RegionTextures.dsf_of), its overlay (src, destination), and whether its
        # river masks are still to come (orthostudio.live.meshfetch): Live's own mesh in flight
        self.ground = ground
        self.overlay = overlay
        self.rivers_coming = rivers_coming
        self.water = water  # region.WaterRecord, or None: the water terrain files name the masks
        self.watered = watered
        self.decal = decal  # the land's decal of its .ter files (:func:`with_decal`); None: theirs
        self.night = night  # the land's .ter files name a night texture (:func:`with_night`)
        self.by_tile = textures  # the streamer's index: textures by the square of their centre
        self.sources = list(sources)
        self.others = list(others)  # each region's .ter of another kind (RegionTextures.others)
        self.top_of = top_of
        self.lock = lock
        self.busy = busy
        self.forget = forget
        self.log = log
        self.release_ok = release
        self.building = building
        self.level_of = level_of
        self.refit = refit
        self.fitting: set[str] = set()  # under ``lock``: textures being set to the zoom's size
        self.pool = NeutralPool(pack_dir)  # Live's own process's: the disk budget's neutral names
        self.yielding: Callable[[], bool] = lambda: False  # X-Plane loading scenery: no release
        self.done: set[Square] = set()  # squares made since the streamer started
        self.again: set[Square] = set()  # files came for them while they were being made
        self.present: set[Square] = self._present() if release else set()  # made before it
        self.target: set[Square] = set()
        self.keep: set[Square] = set()
        self.center: tuple[float, float] | None = None
        self.failing: dict[Square, list] = {}  # square: [first failure, next try, tries, error]
        self.failing_away: dict[Square, list] = {}  # the same, of the squares' take-away
        self.nights_gone: set[str] = set()  # textures whose day file went (:meth:`day_gone`)
        self._given_up: set[Square] = set()
        self._said: set[str] = set()
        self.made = self.released = 0  # squares, for the log and the tests
        self._cond = threading.Condition()
        self._stop = False
        self._thread: threading.Thread | None = None
        self._workers = None  # the process of the file operations, once started
        self.crashed: BaseException | None = None

    # --- what a square holds -----------------------------------------------------------------

    def textures_on(self, square: Square) -> list[Entry]:
        """The textures on ``square``: those whose centre is there or next to it and whose ground
        reaches into it (a texture on a square's edge is on both, their DSFs name it both)."""
        lat, lon = square
        out = []
        for dl in (-1, 0, 1):
            for dn in (-1, 0, 1):
                for entry in self.by_tile.get((lat + dl, wrap(lon + dn)), ()):
                    tex = parse_texture_name(entry.name)
                    if tex is not None and square in tiles_of(tex):
                        out.append(entry)
        return out

    def _files(self, entry: Entry, own: list[bool]) -> Iterator[tuple[int, str, str]]:
        """(region, folder, name) of the ``.ter`` files and the water mask of a texture, each from
        the region it takes it from (:class:`Entry`); not the mask of a texture whose masks come
        from Live's own mesh (``own``, each region's) in a pack whose water terrain files name
        water photos: its own operations make it and take it away with its water photo."""
        name, masks, files = entry.name, entry.masks, entry.files
        stem = name[: -len(".dds")]
        for suffix, bit in TER_KINDS:
            if bit in files:
                yield files[bit][0], "terrain", f"{stem}{suffix}.ter"
        seen: set[str] = set()
        for i in files.get(OTHER, ()):
            for other in self.others[i].get(name, ()):
                if other not in seen:
                    seen.add(other)
                    yield i, "terrain", other
        if SEA in files and not (own[masks] and self.water is not None):  # the sea's border
            yield masks, "textures", mask_name(name)

    def _own(self) -> list[bool]:
        """Whether each region is of Live's own mesh, naming its terrain files
        (:data:`TERRAIN_LISTS`): the terrain files Live makes, and the water photos, are theirs
        alone; AutoOrtho's regions and another tool's mesh keep their copied files as they are."""
        return [own_mesh(source) for source in self.sources]

    def _water_mask(self, entry: Entry, own: list[bool]) -> Path | None:
        """Where the region has the water mask of a texture that gets a water photo, None for one
        that gets none: a texture of Live's own mesh whose sea fades (its mask in the region's
        ``textures``), or whose rivers and lakes do with ``rivers_fade`` and their region has their
        mask (in ``textures`` where the texture has sea too, else in :data:`RIVER_MASKS`). A
        region's river masks never change while Live streams: they take their place with Live
        stopped and X-Plane not running (orthostudio.live.osxpregions), and the next start's set-up
        makes the region's terrain files again for them (region._fingerprints)."""
        name, kinds, i = entry.name, entry.kinds, entry.masks
        if self.water is None or not self.sources or not own[i]:
            return None
        source, mask = self.sources[i], mask_name(name)
        if kinds & SEA:
            return source / "textures" / mask
        if kinds & WATER and self.water.rivers_fade:
            for folder in (Path("textures"), RIVER_MASKS):
                if (source / folder / mask).is_file():
                    return source / folder / mask
        return None

    def _water_ter(self, file: str, name: str, photo: bool) -> tuple | None:
        """What the water terrain file ``file`` of a texture of Live's own mesh names
        (:func:`orthostudio.live.waterphoto.ter_text`): its water photo, ``photo`` where it has
        one; for rivers and lakes that do not fade, the even border; for those that fade without
        a mask, the border that leaves X-Plane's water alone. None: the file as its name makes it,
        the land, and every file of a pack whose terrain files name the masks."""
        from . import waterphoto
        from .dds import size_of

        if self.water is None:
            return None
        if file.endswith("_sea_overlay.ter") or (
            file.endswith("_water_overlay.ter") and self.water.rivers_fade
        ):
            if photo:
                side = size_of(waterphoto.water_top(self.top_of(name)))
                return ("photo", waterphoto.water_name(name), side)
            return ("border", waterphoto.NO_BORDER)
        if file.endswith("_water_overlay.ter"):
            return ("border", waterphoto.EVEN_BORDER)
        return None

    def _present(self) -> set[Square]:
        """The squares whose ``.ter`` files are in the pack already: made before the streamer
        started, taken away once out of reach like the others."""
        out: set[Square] = set()
        with contextlib.suppress(OSError), os.scandir(self.pack_dir / "terrain") as entries:
            for entry in entries:
                tex = parse_texture_name(entry.name)
                if tex is not None:
                    out |= tiles_of(tex)
        return out

    def _run_ops(self, ops: list[tuple]) -> dict:
        if self._workers is None:  # not started (the tests), or no process to be had
            return run_ops(str(self.pack_dir), ops)
        return self._workers.submit(run_ops, str(self.pack_dir), ops).result()

    def _say_once(self, text: str) -> None:
        if text not in self._said:
            self._said.add(text)
            self.log(text)

    def make(self, square: Square) -> tuple[int, int]:
        """Every file ``square`` needs, those there already left: (files placed, texture names
        made). Its textures first, each set to the zoom's size if a new zoom left it another
        (region.set_zooms), with their water masks and water photos (the class's docstring), then
        its terrain files, which make X-Plane read them: never one of another size, nor one naming
        a file not there, a night texture's included (:func:`_night_named`: a land whose night
        could not be named has no lights, said in the log). Raises :class:`SquareError` when some
        could not be made, :class:`SquareWaitError` while a texture being built has still its old
        size."""
        from .waterphoto import water_name, water_top

        entries = self.textures_on(square)
        names = [entry.name for entry in entries]
        own = self._own()
        masks = {e.name: mask for e in entries if (mask := self._water_mask(e, own)) is not None}
        with self.lock:
            building = {name for name in names if self.building(name)}
            claimed = [name for name in names if name not in building]
            levels = {name: self.level_of(name) for name in claimed}
            self.fitting.update(claimed)
        textures = self.pack_dir / "textures"
        from .region import ensure_neutral

        for top in {self.top_of(name) for name in claimed}:  # here, before processes share them
            ensure_neutral(self.pack_dir, top)
        result: dict = {"fitted": {}, "named": [], "watered": {}}
        try:  # the masks first: a water photo is made from its land and its mask
            result = self._run_ops(
                [("file", str(mask), str(textures / mask.name)) for mask in masks.values()]
                + [("fit", self.top_of(n), str(textures / n), levels[n]) for n in claimed]
                + [("check", self.top_of(n), str(textures / n)) for n in building]
                + [
                    (
                        "water",
                        water_top(self.top_of(n)),
                        str(textures / water_name(n)),
                        str(textures / n),
                        levels.get(n),  # None: being built, its water photo made with it
                    )
                    for n in masks
                ]
            )
        finally:
            with self.lock:  # the levels said before the builder may take one: it reads them
                for name, level in result["fitted"].items():
                    self.refit(name, level)
                for name in result["named"]:
                    self.forget(name)  # recorded as built, its file was gone: built again
                for name, level in result["watered"].items():
                    self.watered(name, level)
                self.fitting.difference_update(claimed)
        self._said_missing(result["missing"])
        if result["water_errors"]:
            name, why = result["water_errors"][0]
            self._say_once(
                f"  water photos not made from their land, {name}'s first ({why}): their water "
                "shows X-Plane's alone until built again (said once)"
            )
        if result["filled"]:
            from . import writes
            from .evict import water_bytes

            written = sum(
                water_bytes(result["watered"][n], self.top_of(n)) for n in result["filled"]
            )
            writes.add("water photos made from their land", written, len(result["filled"]))
        if result["errors"]:
            raise SquareError(result["errors"])
        if result["stale"]:
            raise SquareWaitError(result["stale"])
        ops: list[tuple] = []
        if self.night:  # each night texture's name made with its land .ter (run_ops)
            from .region import NIGHT_FOLDER

            (self.pack_dir / NIGHT_FOLDER).mkdir(exist_ok=True)
        # soft banks: its rivers' terrain files, which name their masks, and its DSF, which names
        # them, only once its river masks are on the disk (made then: nothing is made again)
        rivers_coming = self.water is not None and self.rivers_coming(square)
        shared: set[int] = set()  # the regions of Live's own mesh whose terrain files it makes
        for entry in entries:
            land = entry.name[: -len(".dds")] + ".ter"
            for i, folder, file in self._files(entry, own):
                if rivers_coming and own[i] and file.endswith("_water_overlay.ter"):
                    continue
                src = str(self.sources[i] / folder / file)
                dst = str(self.pack_dir / folder / file)
                lit = night_name(entry.name) if file == land else None
                if own[i] and file.endswith(".ter"):
                    water = self._water_ter(file, entry.name, entry.name in masks)
                    ops.append(("make", src, dst, self.decal, lit, self.night, water))
                    shared.add(i)
                elif (self.decal is not None or self.night) and file.endswith(".ter"):
                    ops.append(("ter", src, dst, self.decal, lit, self.night))
                else:
                    ops.append(("file", src, dst))
        for i in sorted(shared):  # what every terrain file of Live's own mesh may name
            ops.append(
                (
                    "file",
                    *(
                        str(d / "textures" / WATER_TRANSITION_PNG)
                        for d in (self.sources[i], self.pack_dir)
                    ),
                )
            )
        overlay = self.overlay(square)
        if overlay is not None:  # its roads, forests and buildings, with its ground
            ops.append(("place", str(overlay[0]), str(overlay[1])))
        dsf = self.ground(square)
        if dsf is not None and not rivers_coming:  # last: the sign every file it names is there
            ops.append(("place", str(dsf), str(self.pack_dir / dsf_rel_path(*square))))
        placed = self._run_ops(ops)
        self._said_missing(placed["missing"])
        if placed["unlit"]:  # made all the same: a square held for its lights held the start
            self._say_once(
                f"  square {square[0]:+03d}{square[1]:+04d} has no lights at night where its night "
                f"textures could not be named ({SquareError(placed['unlit'])}), until it is taken "
                "away and made again"
            )
        if placed["errors"]:
            raise SquareError(placed["errors"])
        return placed["placed"] + result["placed"], len(result["named"])

    def _said_missing(self, missing: list[str]) -> None:
        """The files gone from their region since it was listed, said once each."""
        for src in missing:
            path = Path(src)
            region = path.parents[2] if path.parent.parent.name == "rivers" else path.parents[1]
            self._say_once(f"  {path.name} is gone from {region.name}: the region changed")

    def take_away(self, square: Square) -> int:
        """``square``'s files removed, those of a texture on a square still made kept, and every
        texture the streamer holds. Returns how many. Raises :class:`SquareError`.

        Never a DSF in the pack without every file it names, which X-Plane would read: a square of
        Live's own mesh has its DSF taken out first, alone, and keeps its files where that fails
        (Windows refusing a file held open); a square whose DSF stays in the pack, another region's
        put in at the set-up or seen through a link to a region's folder, keeps its files. Its DSF
        left behind its files, a jump in flight back there had X-Plane read it without them
        (found 2026-11-26)."""
        placed = self.pack_dir / dsf_rel_path(*square)
        source = self._source_of(square)
        dropped = 0
        if source is not None and os.path.lexists(placed):
            if not own_mesh(source) or in_linked_folder(placed):
                return 0
            first = self._run_ops([("drop", str(placed))])
            if first["errors"]:
                raise SquareError(first["errors"])
            dropped = first["dropped"]
        with self._cond:
            held = (self.done | self.present | self.target) - {square}
        from .waterphoto import water_name

        ops: list[tuple] = []
        names = []
        own = self._own()
        textures = self.pack_dir / "textures"
        for entry in self.textures_on(square):
            name = entry.name
            if tiles_of(parse_texture_name(name)) & held:
                continue
            files = self._files(entry, own)
            ops += [("drop", str(self.pack_dir / f / file)) for _, f, file in files]
            if self.water is not None and entry.kinds & (WATER | SEA) and own[entry.masks]:
                # with its mask, while it holds no photo: one made stays with its texture
                ops.append(
                    (
                        "drop_water",
                        str(textures / water_name(name)),
                        str(textures / mask_name(name)),
                    )
                )
            names.append(name)
        with self.lock:  # decided under the streamer's lock: nothing it builds or holds goes
            ops += [
                ("drop_name", str(self.pack_dir / "textures" / n))
                for n in names
                if not self.busy(n)
            ]
        if self.night:  # those still black, after their .ter; one built stays, as a texture does
            from .region import NIGHT_FOLDER

            night = self.pack_dir / NIGHT_FOLDER
            ops += [("drop_night", str(night / night_name(n))) for n in names]
        result = self._run_ops(ops)
        if result["errors"]:
            raise SquareError(result["errors"])
        return dropped + result["dropped"]

    def _source_of(self, square: Square) -> Path | None:
        """The region whose DSF the pack takes for ``square`` (:attr:`ground`), None where none."""
        dsf = self.ground(square)
        if dsf is None:
            return None
        return next((s for s in self.sources if dsf.is_relative_to(s)), None)

    def why(self, square: Square) -> str | None:
        """Why ``square``'s files could not be made, for the notice; None where they were, or
        while they wait for a texture being built."""
        with self._cond:
            failing = self.failing.get(square)
        return None if failing is None or failing[3] == BEING_BUILT else failing[3]

    def arrived(self, square: Square) -> None:
        """Files of ``square`` came (orthostudio.live.meshfetch: its mesh, its river masks, its
        overlay, a download that succeeded after a start gave up on it): it is among those to make
        again, which only adds what the pack lacks, its DSF last (:meth:`make`); one being made as
        they came is made once more (:attr:`again`)."""
        with self._cond:
            self.done.discard(square)
            self.again.add(square)
            self.failing.pop(square, None)
            self._cond.notify_all()

    def day_gone(self, name: str) -> None:
        """``name``'s day file gone, its night made black (orthostudio.live.nightwork): its name
        dropped by the file operations' process where its land ``.ter`` is gone (:func:`run_ops`),
        else with that ``.ter`` when its square is taken away."""
        with self._cond:
            self.nights_gone.add(name)
            self._cond.notify_all()

    def _drop_nights(self) -> None:
        with self._cond:
            names, self.nights_gone = self.nights_gone, set()
        if not names:
            return
        from .region import NIGHT_FOLDER

        night = self.pack_dir / NIGHT_FOLDER
        result = self._run_ops([("drop_night", str(night / night_name(n))) for n in names])
        if result["errors"]:  # black, they take no disk: dropped with their square, if made again
            self.log(f"  night textures left black: {SquareError(result['errors'])}")

    def holds(self, name: str) -> bool:
        """Whether a texture is on a square whose files are made: X-Plane may read it there."""
        tex = parse_texture_name(name)
        if tex is None:
            return False
        with self._cond:
            return bool(tiles_of(tex) & (self.done | self.present | self.target))

    def leads_to_neutral(self, name: str) -> bool:
        """Whether a texture's name leads to the neutral texture or one of its copies: nothing
        built written there since the name was made."""
        try:
            st = os.stat(self.pack_dir / "textures" / name)
        except OSError:
            return False
        return (st.st_dev, st.st_ino) in _inodes(self.pack_dir, NEUTRAL)

    # --- the thread ---------------------------------------------------------------------------

    def want(
        self,
        target: set[Square],
        keep: set[Square],
        center: tuple[float, float] | None = None,
    ) -> None:
        """The squares to make (nearest ``center`` first), and those to keep: the rest lose their
        files."""
        with self._cond:
            if target == self.target and keep == self.keep:
                return
            self.target, self.keep, self.center = set(target), set(keep) | set(target), center
            self._cond.notify_all()

    def left(self, squares: Iterable[Square]) -> int:
        """How many of ``squares`` have files not made yet (:meth:`waiting`)."""
        return len(self.waiting(squares))

    def waiting(self, squares: Iterable[Square]) -> set[Square]:
        """Those of ``squares`` whose files are not made yet: what a start waits for, which the
        plugin's loading window counts down. A square failing for :data:`GIVE_UP_S` counts as
        made, so that X-Plane is not held for ever (the log says so, once)."""
        now = time.monotonic()
        left: set[Square] = set()
        with self._cond:
            for square in squares:
                if square in self.done:
                    continue
                failing = self.failing.get(square)
                if failing is None or now - failing[0] < GIVE_UP_S:
                    left.add(square)
                    continue
                if square not in self._given_up:
                    self._given_up.add(square)
                    self.log(
                        f"  X-Plane goes on without the files of square {square[0]:+03d}"
                        f"{square[1]:+04d}: they could not all be made ({failing[3]})"
                    )
        return left

    def wait_ready(self, squares: Iterable[Square], timeout: float) -> bool:
        wanted = set(squares)
        with self._cond:
            return (
                self._cond.wait_for(
                    lambda: wanted <= self.done or self._stop or self.crashed, timeout
                )
                and wanted <= self.done
            )

    def _todo(self) -> tuple[list[Square], list[Square]]:
        """(squares to make, nearest first; squares to take away, farthest first), those failing
        not before their next try; a take-away failing holds back no making."""
        now = time.monotonic()
        later = {s for s, f in self.failing.items() if f[1] > now}
        make = sorted(self.target - self.done - later, key=self._distance)
        gone = []
        if self.release_ok and self.keep and not self.yielding():
            later |= {s for s, f in self.failing_away.items() if f[1] > now}
            gone = sorted(
                (self.done | self.present) - self.keep - later, key=self._distance, reverse=True
            )
        return make, gone[:RELEASE_BATCH]

    def _failed(self, square: Square, error: SquareError, record: dict[Square, list]) -> None:
        """A square's files failed to be made or taken away (``record``: :attr:`failing` or
        :attr:`failing_away`): tried again later, a little later each time."""
        now = time.monotonic()
        with self._cond:
            first, _, tries, _ = record.get(square, [now, now, 0, ""])
            wait = min(FAIL_RETRY_MAX_S, FAIL_RETRY_S * 2**tries)
            record[square] = [first, now + wait, tries + 1, str(error)]
        if tries == 0:
            self.log(
                f"  the files of square {square[0]:+03d}{square[1]:+04d} could not all be made or "
                f"taken away ({error}): tried again in {wait:.0f} s"
            )

    def _distance(self, square: Square) -> float:
        return 0.0 if self.center is None else distance(square, self.center)

    def run(self) -> None:
        try:
            self._run()
        except BaseException as e:  # the streamer stops on it, as on a builder's crash
            import traceback

            self.crashed = e
            self.log("the squares' files stopped:\n" + "".join(traceback.format_exception(e)))
            with self._cond:
                self._cond.notify_all()

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._stop:
                    make, gone = self._todo()
                    if make or gone or self.nights_gone:
                        break
                    self._cond.wait(timeout=1.0)
                if self._stop:
                    return
            self._drop_nights()
            if make:
                self._make_batch(make)
            else:
                for square in gone:
                    try:
                        self.take_away(square)
                    except SquareError as e:
                        with self._cond:  # some of its files gone: made again if wanted again
                            self.done.discard(square)
                            self.present.add(square)
                        self._failed(square, e, self.failing_away)
                        continue
                    with self._cond:
                        self.done.discard(square)
                        self.present.discard(square)
                        self.failing.pop(square, None)
                        self.failing_away.pop(square, None)
                        self.released += 1

    def _make_batch(self, squares: list[Square]) -> None:
        t0 = time.monotonic()
        placed = named = count = 0
        for square in squares:
            with self._cond:
                if self._stop or square not in self.target:
                    break  # the target moved on meanwhile: the next pass takes the new one
                self.again.discard(square)
            try:
                files, names = self.make(square)
            except SquareError as e:
                self._failed(square, e, self.failing)
                continue
            except SquareWaitError:  # a texture on it being built at its old size: in a moment
                now = time.monotonic()
                with self._cond:
                    first = self.failing.get(square, [now])[0]
                    self.failing[square] = [first, now + WAIT_RETRY_S, 0, BEING_BUILT]
                continue
            placed, named, count = placed + files, named + names, count + 1
            with self._cond:
                if square not in self.again:  # files came meanwhile: made again at once
                    self.done.add(square)
                self.present.discard(square)
                self.failing.pop(square, None)
                self.failing_away.pop(square, None)
                self.made += 1
                self._cond.notify_all()
        if placed or named:
            from . import writes

            writes.add("terrain files and masks (a 4 KB block each)", placed * 4096, placed)
            self.log(
                f"  files of {count} squares round the aircraft made: {named} textures, "
                f"{placed} terrain files and masks, in {time.monotonic() - t0:.1f} s"
            )

    def start(self, own_process: bool = True) -> None:
        """The thread, and the process of its file operations (Live's fork server's); without
        one (``own_process`` False: the tests), the operations are done in Live's own process."""
        from concurrent.futures import ProcessPoolExecutor

        from . import pools

        try:
            if own_process:
                self._workers = pools.RenewingPool(
                    lambda: ProcessPoolExecutor(
                        max_workers=1, mp_context=pools.context(), initializer=_ignore_ctrl_c
                    ),
                    self.log,
                )
        except (OSError, ValueError) as e:
            self.log(f"  the squares' files are made in Live's own process: {e}")
            self._workers = None
        self._thread = threading.Thread(target=self.run, name="live-names", daemon=True)
        self._thread.start()

    def close(self) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()
        if self._thread is not None:
            self._thread.join()
        if self._workers is not None:
            self._workers.shutdown()
