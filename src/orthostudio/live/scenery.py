# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""X-Plane's side for OrthoStudio XP Live: the mesh it streams onto, and its pack in Custom Scenery.

The mesh is the one the pilot chose first (``LiveSettings.mesh``): another tool's from its folder
(:func:`chosen_mesh`), or X-Plane's own made on this computer (:mod:`orthostudio.live.xpsquares`);
then Live's regions downloaded before flying (:func:`own_sources`); then AutoOrtho's
(``z_ao_eur``: DSFs, ``.ter`` files, water masks), read only: the regions AutoOrtho installed, and
those Live installed itself the same way (:mod:`orthostudio.live.aoregions`); then other tools'
from folders chosen in the Settings, in their order, on the squares the others lack, and on those
the pilot put in front of Live (:func:`default_meshes`).
The pack, a link in Custom Scenery, is listed in ``scenery_packs.ini`` where the pilot puts it;
where it is missing, right above the first mesh, below OrthoStudio XP's tiles, which draw over it
(above them with "Live everywhere"): :func:`place_line`. Its overlays' line goes right above it.
"""

from __future__ import annotations

import contextlib
import ctypes
import math
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Collection, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from orthostudio import launch
from orthostudio.config.store import load_settings, save_settings
from orthostudio.errors import OsxpError
from orthostudio.install import chosen_xplane, is_xplane_dir
from orthostudio.install.library import tile_from_name
from orthostudio.install.scenery_packs import (
    OTHER_OVERLAYS,
    PackKind,
    SceneryPackEntry,
    SceneryPacks,
)
from orthostudio.install.xplane import XPLANE_EXECUTABLES, custom_scenery_dir, linux_name
from orthostudio.install.xplane import xplane_running as _xplane_running
from orthostudio.launch import NO_CONSOLE_WINDOW
from orthostudio.live.filesystem import folder_link, is_folder_link, remove_folder_link
from orthostudio.live.geo import tile_name
from orthostudio.live.pack import LINK_NAME, LINK_NAMES

if TYPE_CHECKING:
    from orthostudio.live.settings import LiveSettings

Square = tuple[int, int]


def named_xplane() -> str | None:
    """The X-Plane folder named in OrthoStudio XP's Settings, one setting for Build and Live;
    ``None``: the one detected."""
    return load_settings().essential.xplane_dir


def save_named_xplane(folder: str | None) -> None:
    settings = load_settings()
    essential = settings.essential.model_copy(update={"xplane_dir": folder})
    save_settings(settings.model_copy(update={"essential": essential}))


def check_updates() -> bool:
    """Whether the app looks for new versions by itself, one setting for Build and Live."""
    return load_settings().expert.check_updates


def save_check_updates(on: bool) -> None:
    settings = load_settings()
    expert = settings.expert.model_copy(update={"check_updates": on})
    save_settings(settings.model_copy(update={"expert": expert}))


def find_xplane(explicit: Path | None = None) -> Path:
    """The X-Plane 12 folder: ``explicit``, else the one Build uses (``chosen_xplane``)."""
    if explicit is not None:
        path = Path(explicit).expanduser()
        if not is_xplane_dir(path) and not (path / "Custom Scenery").is_dir():
            raise OsxpError("XP_DIR_NOT_FOUND", context={"path": str(path)})
        return path
    named = named_xplane()
    found = chosen_xplane(named)
    if found is None:
        raise OsxpError("XP_DIR_NOT_FOUND", context={"path": named or "(detected)"})
    return found


def chosen_custom_scenery() -> Path | None:
    """Return the Custom Scenery folder of :func:`find_xplane`, or None when there is no X-Plane
    or the settings cannot be read."""
    try:
        return custom_scenery_dir(find_xplane())
    except (OSError, OsxpError):
        return None


def autoortho_scenery(xplane: Path) -> Path:
    """Where AutoOrtho installs its regions, a ``z_ao_<region>`` folder each."""
    return xplane / "Custom Scenery" / "z_autoortho" / "scenery"


def autoortho_regions(xplane: Path) -> list[Path]:
    """AutoOrtho's regions installed by AutoOrtho (``z_ao_eur``, ``z_ao_na``...): those with a
    ``terrain`` folder."""
    try:
        folders = list(autoortho_scenery(xplane).iterdir())
    except OSError:
        return []
    return sorted(p for p in folders if p.name.startswith("z_ao_") and (p / "terrain").is_dir())


def osxp_regions(root: Path) -> list[Path]:
    """Live's own mesh, region by region (``regions/z_osxp_eur``), installed in Live's folder: those
    with a ``terrain`` folder (or the lists naming its files, ``meshstore.TERRAIN_LISTS``) and the
    marker written once whole."""
    from orthostudio.live import aoregions
    from orthostudio.live.meshstore import TERRAIN_LISTS

    try:
        folders = list(aoregions.regions_dir(root).iterdir())
    except OSError:
        return []
    return sorted(
        p
        for p in folders
        if p.name.startswith("z_osxp_")
        and ((p / "terrain").is_dir() or (p / TERRAIN_LISTS).is_dir())
        and (p / aoregions.MARKER).is_file()
    )


def osxp_sources(root: Path) -> list[Path]:
    """Live's own mesh as a start streams onto it: each region on the disk (:func:`osxp_regions`),
    downloaded before flying, which holds the squares it has there and no other (``region.owners``):
    a region the host offers and the disk does not hold leaves its squares to AutoOrtho's regions,
    to the folders of other meshes, or to X-Plane's own ground. The one rule of which regions of
    Live's own mesh a start takes."""
    from orthostudio.live import meshstore

    ids = {p.name.removeprefix("z_osxp_") for p in osxp_regions(root)}
    return [meshstore.mesh_dir(root, region) for region in sorted(ids)]


def own_sources(root: Path) -> list[Path]:
    """Live's own meshes as a start streams onto them: where the setting ``LiveSettings.mesh``
    is "xplane" (where a start reads it for Live's own meshes, :func:`chosen_mesh` for another
    tool's; the window shows it, ``LiveControl.mesh``),
    X-Plane's own made on this computer first, which holds every square X-Plane has a DSF of
    (:mod:`orthostudio.live.xpsquares`), there or not yet; then Live's regions on the disk
    (:func:`osxp_sources`), which give the squares X-Plane has none of. The one rule of which of
    Live's own meshes a start takes, and in which order."""
    from orthostudio.live import xpsquares
    from orthostudio.live.settings import load_settings

    xplane = [xpsquares.mesh_dir(root)] if load_settings().mesh == "xplane" else []
    return xplane + osxp_sources(root)


@dataclass(frozen=True)
class OtherMesh:
    """What a folder of another tool's mesh holds, and what Live takes there (:func:`_taken`)."""

    meshes: list[Path]
    """Its regions Live streams onto: ground whose terrain files name photos to make."""
    overlays: list[Path]
    """Their roads, forests and buildings: the one overlay pack that goes with them."""
    refused: list[tuple[str, str]]
    """Its packs of ground Live leaves aside, and why."""
    ground: dict[Square, Path]
    """Every square of its ground naming photos, copies left aside included, with the first of its
    packs that has it: what the folder has, each square's mesh whose DSF wins there when it is in
    front of Live. What it gives, those no folder above it has, is :attr:`OtherMeshes.ground`,
    which Live's map draws (:func:`_given_by`)."""


NO_OTHER_MESH = OtherMesh([], [], [], {})

PACK_DEPTH = 3  # AutoOrtho's own, moved: <folder>/z_autoortho/scenery/z_ao_<region>

GROUND = "ground"  # a pack of ground whose terrain files name photos Live makes
ROADS = "roads"  # an overlay pack that goes with a mesh (_roads_pack)


class FolderPack(NamedTuple):
    """A pack of a folder of another tool's mesh as read on the disk (:func:`read_packs`)."""

    path: Path
    squares: frozenset[Square]
    """The squares of its DSFs."""
    kind: str
    """:data:`GROUND`, :data:`ROADS`, or why Live leaves it aside whatever comes before it
    (:func:`_why_not_streamed`)."""


def read_packs(folder: Path) -> list[FolderPack]:
    """What the packs of a folder the pilot chose (``LiveSettings.other_meshes``) hold, read on
    the disk, the one slow part (:func:`other_mesh_found` keeps it): its packs (``Earth nav
    data``, in it or down to :data:`PACK_DEPTH` folders below), whatever their names, each ground
    or overlays as X-Plane tells them (``sim/overlay 1``, its first DSF's head); of the overlays,
    X-Plane's own (:data:`XPLANE_OVERLAYS`) and those named as another tool's
    (``scenery_packs.OTHER_OVERLAYS``: XPME's are made from OpenStreetMap): an airport, a Landmark,
    simHeaven or Global Forests lying there are not taken, but one whose name ends in « Overlays »
    (or « Overlay »). Nothing for a folder that cannot be read (its disk away)."""
    from orthostudio.install.dsf_head import dsf_properties
    from orthostudio.live.overlays import squares_of

    try:
        packs = _packs_in(folder, PACK_DEPTH)
    except OSError:
        return []
    out: list[FolderPack] = []
    for pack in packs:
        dsfs = squares_of(pack)
        if not dsfs:  # no DSF: no scenery (X-Plane's ATC data, an emptied pack)
            continue
        head = dsf_properties(dsfs[min(dsfs)])
        if head.get("sim/overlay") != "1":
            kind = _why_not_streamed(pack) or GROUND
        elif _roads_pack(pack, head):
            kind = ROADS
        else:
            continue
        out.append(FolderPack(pack, frozenset(dsfs), kind))
    return out


def _roads_pack(pack: Path, head: dict[str, str]) -> bool:
    """Whether an overlay pack is roads, forests and buildings that go with a mesh: X-Plane's own
    (:data:`XPLANE_OVERLAYS`), or another tool's by its name (``scenery_packs.OTHER_OVERLAYS``,
    XPME's made otherwise)."""
    agent = head.get("sim/creation_agent", "")
    return agent.startswith(XPLANE_OVERLAYS) or OTHER_OVERLAYS.search(pack.name) is not None


def _regions_squares(
    given: Sequence[Path], read: Sequence[list[FolderPack] | None], held: dict
) -> frozenset:
    """The squares the regions ``given`` hold (``region.owners``, Live's own mesh's as the start
    reads them, ``held``: on the disk as the pack was set up), listed only when one of the folders
    ``read`` has ground Live may take: a region's listing is long."""
    from orthostudio.live.region import owners

    if not any(pack.kind == GROUND for packs in read if packs for pack in packs):
        return frozenset()
    return frozenset(owners(given, held))


def _taken(
    packs: Sequence[FolderPack], have: Collection[Square], front: Collection[Square]
) -> OtherMesh:
    """What Live takes of a folder's packs (:func:`read_packs`), nothing read on the disk, nothing
    it is given changed:
    - a pack of ground is a mesh when it gives a square none of ``have`` (the squares of the
      regions and of the meshes of the folders above it) has, nor a mesh of the folder kept before
      it (``already``: a copy of one), or it is the first to have one of ``front``, the squares put
      in front of Live no folder above it has, whose DSF it then gives;
    - of the overlay packs that go with a mesh (:func:`_roads_pack`), the one with most squares
      of the folder's ground naming
      photos, copies included, is the roads, forests and buildings of its meshes
      (:func:`_roads_of`).
    X-Plane's folder or Live's chosen give nothing: their ground has no terrain files, names no
    photos, has its photos (a tile, Live's own pack) or is already there."""
    meshes: list[Path] = []
    refused: list[tuple[str, str]] = []
    overlays: list[tuple[Path, frozenset]] = []
    named: dict[Square, Path] = {}  # the squares of its ground naming photos, copies included
    mine = set(have)  # with the squares of the meshes kept before in this folder
    ahead = set(front)  # the squares put in front of Live no mesh kept has yet
    for pack in packs:
        if pack.kind == ROADS:
            overlays.append((pack.path, pack.squares))
            continue
        if pack.kind != GROUND:
            refused.append((pack.path.name, pack.kind))
            continue
        for square in pack.squares:
            named.setdefault(square, pack.path)
        if pack.squares <= mine and not pack.squares & ahead:  # a copy of a region before it
            refused.append((pack.path.name, "already"))
        else:
            meshes.append(pack.path)
            mine |= pack.squares
            ahead -= pack.squares
    roads = _roads_of(set(named), overlays) if meshes else []
    return OtherMesh(meshes, roads, refused, named)


def _packs_in(folder: Path, depth: int) -> list[Path]:
    """The packs (``Earth nav data``) in ``folder``, it or below it ``depth`` levels at most, by
    name; a pack is not looked into, a folder that cannot be read below the first is left out."""
    if (folder / "Earth nav data").is_dir():
        return [folder]
    if depth == 0:
        return []
    out: list[Path] = []
    for sub in sorted(folder.iterdir()):
        if sub.is_dir() and not sub.name.startswith("."):
            with contextlib.suppress(OSError):
                out += _packs_in(sub, depth - 1)
    return out


XPLANE_OVERLAYS = "X-Plane Scenery Creator"
"""The tool X-Plane's own scenery is made with (``sim/creation_agent``): the overlays of its
Global Scenery, AutoOrtho's (« X-Plane Scenery Creator 0.9a ») and Live's alike, the roads,
forests and buildings a mesh replacing X-Plane's goes without. An airport or a Landmark
(WorldEditor), simHeaven (Scenery Designer Pro) and Global Forests (none) are made otherwise, and
cover as many of its squares."""


def _roads_of(ground: set, overlays: Sequence[tuple[Path, frozenset]]) -> list[Path]:
    """Of the overlay packs that go with a mesh, the one with most squares of ``ground`` (the
    folder's ground
    naming photos, copies left aside included: the one pack of every region is theirs too); none
    with no square of it."""
    best: list[Path] = []
    most = 0
    for pack, squares in overlays:
        common = len(squares & ground)
        if common > most:
            best, most = [pack], common
    return best


def _why_not_streamed(pack: Path) -> str | None:
    """Why Live cannot stream onto a pack of ground, or None, by its first terrain file (every one
    of AutoOrtho's names a photo: 276,198 for Australia): ``photos``, the photo it names is in the
    pack's ``textures`` (a tile of the pilot's, Live's own pack); ``no_photos``, it names no photo
    in Ortho4XP's names, which Live makes (HD Mesh's land classes); ``no_terrain``, no terrain
    file at all (X-Plane's own scenery, Live's regions, a virtual disk's empty mount point);
    ``unreadable``. A pack naming its terrain files in its DSFs alone (``names.named_in_dsfs``,
    XPME's): by its DSFs (:func:`_why_not_named`)."""
    from orthostudio.live.geo import _TEXTURE_RE
    from orthostudio.live.names import named_in_dsfs

    if named_in_dsfs(pack):
        return _why_not_named(pack)
    try:
        with os.scandir(pack / "terrain") as entries:
            first = next((e.path for e in entries if e.name.endswith(".ter")), None)
        if first is None:
            return "no_terrain"
        with open(first, "rb") as f:
            head = f.read(8192)
    except FileNotFoundError:
        return "no_terrain"
    except OSError:
        return "unreadable"
    for line in head.splitlines():
        if line.startswith((b"BASE_TEX ", b"BASE_TEX_NOWRAP ")):
            name = line.split()[-1].decode("utf-8", "replace").replace("\\", "/").rsplit("/", 1)[-1]
            if name.endswith(".dds") and _TEXTURE_RE.match(name):
                return "photos" if (pack / "textures" / name).is_file() else None
    return "no_photos"


def _why_not_named(pack: Path) -> str | None:
    """:func:`_why_not_streamed` for a pack naming its terrain files in its DSFs alone, by the first
    of its DSFs that names one at all (those of the open sea name X-Plane's water alone): None
    where it names one in Ortho4XP's names, which Live makes; ``no_terrain`` for a pack without a
    DSF, ``no_photos`` for one naming none, ``unreadable``."""
    from orthostudio.live.geo import _TEXTURE_RE
    from orthostudio.live.names import terrain_files
    from orthostudio.live.overlays import squares_of

    dsfs = squares_of(pack)
    if not dsfs:
        return "no_terrain"
    for square in sorted(dsfs):
        try:
            names = terrain_files(dsfs[square])
        except OSError:
            return "unreadable"
        if names:
            return None if any(_TEXTURE_RE.match(name) for name in names) else "no_photos"
    return "no_photos"


def chosen_mesh(settings: LiveSettings | None = None) -> Path | None:
    """The folder of another tool's mesh chosen as the ground under Live's photos
    (``LiveSettings.mesh`` "folder", ``settings`` else those saved), None on Live's or X-Plane's."""
    from orthostudio.live.settings import folder_path, load_settings

    settings = settings or load_settings()
    return folder_path(settings.mesh_folder) if settings.mesh == "folder" else None


def other_mesh_folders(settings: LiveSettings | None = None) -> list[Path]:
    """The folders of other tools' meshes the pilot chose in Live's Settings (``settings``, else
    those saved), top first."""
    from orthostudio.live.settings import folder_path, load_settings

    return [folder_path(folder) for folder in (settings or load_settings()).other_meshes]


def other_mesh_front(settings: LiveSettings) -> frozenset[Square]:
    """The squares of the folders of other tools' meshes the pilot put in front of Live."""
    names = settings.other_mesh_front
    return frozenset(square for name in names if (square := tile_from_name(name)) is not None)


class OtherFolder(NamedTuple):
    """A folder of the list of other tools' meshes, and what Live takes there."""

    folder: Path
    there: bool
    """:func:`other_mesh_there`: a folder not there (its disk unplugged) gives nothing."""
    found: OtherMesh
    """What Live takes there after the regions and the folders above it (:func:`_taken`)."""


@dataclass(frozen=True)
class OtherMeshes:
    """The folders of other tools' meshes in their order, and what they give together
    (:func:`_given_by`)."""

    folders: list[OtherFolder]
    ground: dict[Square, Path]
    """Every square of their ground naming photos, with the folder that gives it, the first in the
    list that has it: what Live's map draws, and names in its bubble."""
    front: dict[Square, Path]
    """The squares put in front of Live, each with the mesh whose DSF wins there, of the first
    folder that has it."""
    chosen: OtherFolder | None = None
    """Another tool's mesh chosen as the ground (``LiveSettings.mesh`` "folder",
    :func:`chosen_mesh`) and what Live takes there, before every region and folder; None on Live's
    or X-Plane's."""

    def named(self, folder: str) -> OtherFolder | None:
        """The folder of the list the page names (``settings.folder_key``), None for one not in
        it."""
        from orthostudio.live.settings import folder_key

        key = folder_key(folder)
        return next((one for one in self.folders if folder_key(str(one.folder)) == key), None)

    def gives(self, folder: Path) -> list[Square]:
        """The squares ``folder`` gives, those of its ground no folder above it in the list has
        (:attr:`ground`), which Live's map draws from it."""
        return sorted(square for square, by in self.ground.items() if by == folder)

    @property
    def meshes(self) -> list[Path]:
        """Their meshes, folder after folder."""
        return [mesh for one in self.folders for mesh in one.found.meshes]

    @property
    def overlays(self) -> list[Path]:
        """Their roads, forests and buildings, folder after folder."""
        return [pack for one in self.folders for pack in one.found.overlays]

    @property
    def chosen_meshes(self) -> list[Path]:
        """The meshes of the mesh chosen as the ground (:attr:`chosen`), none on Live's or
        X-Plane's."""
        return list(self.chosen.found.meshes) if self.chosen is not None else []

    @property
    def chosen_overlays(self) -> list[Path]:
        """The roads, forests and buildings of the mesh chosen as the ground: before Live's own,
        as its mesh is (``overlays.overlay_folders``)."""
        return list(self.chosen.found.overlays) if self.chosen is not None else []


NO_OTHER_MESHES = OtherMeshes([], {}, {})


class FoldersRead(NamedTuple):
    """The folders of other tools' meshes as read on the disk (:func:`read_folders`): what
    :func:`other_mesh_found` keeps, whatever the squares put in front of Live, which a click
    changes."""

    packs: list[list[FolderPack] | None]
    """Each folder's packs (:func:`read_packs`), None for a folder not there."""
    regions: frozenset[Square]
    """The squares of the regions before them (:func:`_regions_squares`)."""
    chosen: list[FolderPack] | None = None
    """The packs of another tool's mesh chosen as the ground (:func:`chosen_mesh`), None for none
    or a folder not there."""


NOTHING_READ = FoldersRead([], frozenset())


def read_folders(
    folders: Sequence[Path], given: Sequence[Path], held: dict, chosen: Path | None = None
) -> FoldersRead:
    """The folders of other tools' meshes, another tool's mesh chosen as the ground (``chosen``)
    and the regions before them (``given``) read on the disk: a folder not there (its disk
    unplugged, :func:`other_mesh_there`) is not looked into. ``held``: what Live's own regions hold
    for the start (:func:`live_held`)."""

    def read(folder: Path | None) -> list[FolderPack] | None:
        return read_packs(folder) if folder is not None and other_mesh_there(folder) else None

    packs = [read(folder) for folder in folders]
    first = read(chosen)
    return FoldersRead(packs, _regions_squares(given, packs, held), first)  # the folders' alone


def live_held(root: Path, pack_dir: Path) -> dict:
    """What Live's own meshes (:func:`own_sources`) hold for a start on ``pack_dir``, with X-Plane
    as it is now (``region.start_held``): decided once by a start and by the command line's
    set-up, asked by the window's checks and the folders' comparison (:func:`other_mesh_found`)."""
    from orthostudio.live.region import start_held

    return start_held(own_sources(root), pack_dir, xplane_running())


def _given_by(
    folders: Sequence[Path],
    read: FoldersRead,
    front: Collection[Square],
    chosen: Path | None = None,
) -> OtherMeshes:
    """The folders of other tools' meshes, top first, as read (:func:`read_folders`): the one rule
    of their order, which decides between them alone, nothing read on the disk. Each folder's
    meshes come after the regions and the folders above it, a copy of theirs left aside
    (:func:`_taken`), so that a square Live and AutoOrtho lack takes the DSF of the first folder
    that has it; a square put in front of Live (``front``) takes the DSF of the first folder that
    has it too. A folder not there (its disk unplugged) gives nothing: its squares come from the
    next folder that has them, else from Live's mesh. Another tool's mesh chosen as the ground
    (``chosen``, read first) comes before them all: the folders' squares it has are behind it."""
    have = set(read.regions)  # the squares of the regions and of the folders' meshes so far
    ahead = set(front)  # the squares put in front of Live no folder so far has
    out: list[OtherFolder] = []
    ground: dict[Square, Path] = {}
    wins: dict[Square, Path] = {}
    first = None
    if chosen is not None:
        packs = read.chosen
        found = NO_OTHER_MESH if packs is None else _taken(packs, frozenset(), frozenset())
        first = OtherFolder(chosen, packs is not None, found)
        taken = set(found.meshes)
        have.update(*(pack.squares for pack in packs or () if pack.path in taken))
    for folder, packs in zip(folders, read.packs, strict=True):
        found = NO_OTHER_MESH if packs is None else _taken(packs, have, ahead)
        out.append(OtherFolder(folder, packs is not None, found))
        taken = set(found.meshes)
        have.update(*(pack.squares for pack in packs or () if pack.path in taken))
        mine = {square: found.ground[square] for square in ahead if square in found.ground}
        ahead -= mine.keys()
        wins.update(mine)
        for square in found.ground:
            ground.setdefault(square, folder)
    return OtherMeshes(out, ground, wins, first)


def chosen_unused(chosen: OtherFolder) -> str | None:
    """Why another tool's mesh chosen as the ground gives nothing, the one fact a start refuses
    on (``session._chosen_or_refuse``) and the Settings say (``control._chosen_said``): "unnamed",
    no folder named (a settings file written by hand); "gone", the folder is not there; "no_mesh",
    no mesh Live can use in it; None when it gives one."""
    if chosen.folder == Path("."):  # an empty setting read as a path
        return "unnamed"
    if not chosen.there:
        return "gone"
    return None if chosen.found.meshes else "no_mesh"


def other_mesh_said(one: OtherFolder, every: OtherMeshes) -> dict:
    """A folder of another tool's mesh (``one`` of ``every``) as Live says it, in its window and in
    its log, all of it decided here, the page guessing nothing: its name, its meshes and roads by
    name, those left aside with why; how many squares it gives (:meth:`OtherMeshes.gives`), those
    of them in front of Live by name; and why Live takes none of its meshes (``unused``, the one
    fact of each case), None when it takes one: "gone", the folder is not there; "no_mesh", no
    ground of it names photos; "above", it gives no square, folders higher in the list have them
    all; "behind", the squares it gives are all behind Live's mesh, none in front (one in front
    takes the mesh that has it)."""
    folder, found = one.folder, one.found
    gives = every.gives(folder)
    if not one.there:
        unused = "gone"
    elif found.meshes:
        unused = None
    elif not found.ground:
        unused = "no_mesh"
    else:
        unused = "behind" if gives else "above"
    return {
        "folder": str(folder),
        "name": folder.name or str(folder),
        "meshes": [p.name for p in found.meshes],
        "overlays": [p.name for p in found.overlays],
        "refused": [{"name": name, "why": why} for name, why in found.refused],
        "squares": len(gives),
        "front": [tile_name(*sq) for sq in gives if sq in every.front],
        "unused": unused,
    }


def other_mesh_there(folder: Path) -> bool:
    """Whether a folder chosen is there: a full path to a folder (a relative one would depend on
    where Live was started)."""
    return folder.is_absolute() and folder.is_dir()


OTHER_MESH_S = 30.0
"""The folders of other tools' meshes looked at again this often by the window's checks, which
come every 3 s and ask twice; at once when the list changes or a folder comes or goes, and at
Live's start."""

_found: tuple[float, tuple, FoldersRead] = (0.0, (), NOTHING_READ)


def other_mesh_found(
    xplane: Path | None, root: Path, *, pack: Path, held: dict | None = None
) -> OtherMeshes:
    """The folders chosen in the Settings and what Live takes there after the regions before them
    (:func:`base_sources`), with the squares put in front of Live as saved now (:func:`_given_by`).
    ``held`` given, the value a start or the command line decided (:func:`start_meshes`): the
    folders read now with it. None, the window's: the folders as last read for Live's pack
    ``pack``, else read again, what Live's own regions hold asked of that pack (:func:`live_held`)
    where a folder is there. A click on the map reads no folder again."""
    from orthostudio.live.settings import load_settings

    global _found
    settings = load_settings()
    folders = other_mesh_folders(settings)
    chosen = chosen_mesh(settings)
    # a disk plugged in again, a folder added or moved, Live's own meshes changed: read at once
    there = tuple(other_mesh_there(folder) for folder in [*folders, *filter(None, [chosen])])
    key = (tuple(folders), chosen, there, xplane, root, pack, tuple(own_sources(root)))
    at, was, read = _found
    if held is not None or was != key or time.monotonic() - at >= OTHER_MESH_S:
        # the regions before them listed only for a folder to look into
        listed = any(there[: len(folders)])  # the folders behind the regions, not the mesh chosen
        given = base_sources(xplane, root) if listed and xplane is not None else []
        if held is None:
            held = live_held(root, pack) if given else {}
        read = read_folders(folders, given, held, chosen)
        _found = (time.monotonic(), key, read)
    return _given_by(folders, read, other_mesh_front(settings), chosen)


def base_sources(xplane: Path, root: Path) -> list[Path]:
    """Live's own meshes first (:func:`own_sources`), so that a square one holds is its, then
    AutoOrtho's own, then those Live installed (in ``root``, Live's folder) that AutoOrtho has
    not: a square one holds is its (``region.owners``)."""
    from orthostudio.live import aoregions

    theirs = autoortho_regions(xplane)
    have = {p.name for p in theirs}
    mine = [
        aoregions.mesh_dir(root, region)
        for region in sorted(aoregions.installed(root))
        if f"z_ao_{region}" not in have
    ]
    return own_sources(root) + theirs + mine  # the one line of whose mesh comes first


class Meshes(NamedTuple):
    """The meshes a start sets Live's pack up from (``region.setup_region``), as its record keeps
    them (:func:`default_meshes`)."""

    sources: list[Path]
    """The regions in their order: a square's DSF is the first's that has one."""
    front: dict[Square, Path]
    """The squares put in front of Live: each one's DSF from the mesh named, another tool's,
    whatever the order."""


def default_meshes(
    xplane: Path, root: Path | None = None, other: OtherMeshes | None = None
) -> Meshes:
    """The meshes Live streams onto: another tool's mesh chosen as the ground first where it is
    (``OtherMeshes.chosen_meshes``), then :func:`base_sources`, then those of the folders of other
    tools' meshes chosen in the Settings, in their order (``other``, as found at a start; else as
    last looked at, :func:`other_mesh_found`), whose DSF wins on the squares put in front of Live
    alone, the first folder's that has it (:func:`_given_by`). A folder's mesh that is one of the
    regions before it on the disk (AutoOrtho's own folder chosen, to put its regions in front of
    Live) is that region, once, at its place: the squares put in front name it. The one rule of
    what a start sets the pack up from, which the window's checks, its map and the command line's
    setup read too."""
    from orthostudio.live.filesystem import folder_identity
    from orthostudio.live.pack import default_pack_dir, live_root

    root = live_root() if root is None else root
    if other is None:
        other = other_mesh_found(xplane, root, pack=default_pack_dir())
    base = base_sources(xplane, root)
    known = {folder_identity(p): p for p in base}
    known.pop(None, None)

    def one(mesh: Path) -> Path:
        return known.get(folder_identity(mesh), mesh)

    meshes = [*other.chosen_meshes, *base, *other.meshes]
    sources = list(dict.fromkeys(one(mesh) for mesh in meshes))
    return Meshes(sources, {square: one(mesh) for square, mesh in other.front.items()})


class StartMeshes(NamedTuple):
    """What a start sets Live's pack up from, decided once (:func:`start_meshes`)."""

    held: dict
    """What Live's own regions hold for it (:func:`live_held`)."""
    other: OtherMeshes
    """The folders of other tools' meshes, read now with ``held``."""
    meshes: Meshes
    """The meshes in their order (:func:`default_meshes`)."""


def start_meshes(
    xplane: Path,
    pack: Path,
    source: Path | None,
    log: Callable[[str], None],
    soft_banks: bool,
) -> StartMeshes:
    """What a start on Live's pack ``pack`` sets it up from, decided once, by a start
    (``session.prepare``) and the command line's set-up alike: X-Plane's own mesh readied where it
    is chosen (``xpsquares.settle``), what Live's own meshes hold for it (:func:`live_held`), the
    folders of other tools' meshes read now with that (:func:`other_mesh_found`), and the meshes
    in their order (:func:`default_meshes`); a test flight's own region (``source``) alone, no
    folder read. ``soft_banks``: X-Plane's squares made with their water faded."""
    from orthostudio.live import xpsquares
    from orthostudio.live.pack import live_root

    root = live_root()
    if source is not None:
        return StartMeshes(live_held(root, pack), NO_OTHER_MESHES, Meshes([source], {}))
    xpsquares.settle(root, xplane, log, xplane_running(), soft_banks, pack=pack)
    held = live_held(root, pack)
    other = other_mesh_found(xplane, root, pack=pack, held=held)
    return StartMeshes(held, other, default_meshes(xplane, other=other))


def _prefs(xplane: Path, file: str) -> str:
    """The text of one of X-Plane's preferences files, empty when it cannot be read (its rights,
    or Windows' lock while X-Plane writes it)."""
    try:
        return (xplane / "Output" / "preferences" / file).read_text(errors="replace")
    except OSError:
        return ""


def xplane_pref(xplane: Path, key: str) -> str | None:
    """A value of X-Plane's own preferences (``Output/preferences/X-Plane.prf``), or None: also when
    the file cannot be read, so that the window's checks, which ask it, go on."""
    for line in _prefs(xplane, "X-Plane.prf").splitlines():
        name, _, value = line.partition(" ")
        if name == key:
            return value.strip()
    return None


def xplane_port(xplane: Path) -> int:
    """Return the UDP port X-Plane's network settings give ("Port we receive on (legacy)"), or
    :data:`~orthostudio.live.xpudp.XPLANE_PORT` when they give no valid one."""
    from orthostudio.live.xpudp import XPLANE_PORT

    value = xplane_pref(xplane, "_rcv_port") or ""
    return int(value) if value.isdigit() and 0 < int(value) < 65536 else XPLANE_PORT


def xplane_screen(xplane: Path) -> tuple[float, float] | None:
    """Return the width in pixels and the horizontal field of view of X-Plane's image, as its
    settings give them for its first monitor (``X-Plane Window Positions.prf``), or None when
    they give none."""
    text = _prefs(xplane, "X-Plane Window Positions.prf")
    said = {name: value.strip() for name, _, value in (x.partition(" ") for x in text.splitlines())}
    try:
        if said["monitor/0/m_is_fullscreen"] == "wmgr_mode_fullscreen":
            width = float(said["monitor/0/m_x_res_full"])
        else:
            bounds = "monitor/0/m_window_bounds/"
            width = float(said[bounds + "2"]) - float(said[bounds + "0"])
        fov = float(said["monitor/0/proj/FOVx_renopt"])
    except (KeyError, ValueError):
        return None
    return (width, fov) if 0 < width < math.inf and 0 < fov < math.inf else None


def xplane_texture_quality(xplane: Path) -> int | None:
    """X-Plane's texture quality as it applies it, 0 to 4 (4: Maximum, 3: High), from its
    preferences: ``renopt_tex_res_04``, which X-Plane 12 reads ("Setting |Texture Resolution read
    from prefs"), else the older ``_tex_res`` (1 to 5); None when neither is there. For the window
    only: Live builds the zoom chosen whatever it is (the user, 2026-11-13)."""
    for key, shift in (("renopt_tex_res_04", 0), ("_tex_res", -1)):
        value = xplane_pref(xplane, key)
        if value and value.isdigit():
            return max(0, min(4, int(value) + shift))
    return None


def quality_said(quality: int | None) -> str:
    """X-Plane's texture quality as LogLive.txt says it, for a pilot who sends it: its name in
    X-Plane's menu where known, and its value 0 to 4."""
    if quality is None:
        return "not found in X-Plane's preferences"
    return f"{ {4: 'Maximum', 3: 'High'}.get(quality, 'below High') } ({quality} of 4)"


def _ini(xplane: Path) -> Path:
    return custom_scenery_dir(xplane) / "scenery_packs.ini"


_LIST_LOCK = threading.RLock()


@contextlib.contextmanager
def _one_at_a_time() -> Iterator[None]:
    """Let one thread at a time change X-Plane's list, since Live may start while the tiles'
    lights or roads are being listed, and the last to save would undo the other's line."""
    with _LIST_LOCK:
        yield


@_one_at_a_time()
def install_link(
    xplane: Path,
    pack_dir: Path,
    link_name: str,
    log=print,
    kind: PackKind = "ortho",
    above: str | None = None,
    again: bool = False,
    reenable: bool = True,
) -> None:
    """Link ``pack_dir`` into Custom Scenery as ``link_name`` and list it where OrthoStudio XP lists
    a pack of that ``kind`` (its rules and backups: ``scenery_packs.ini.bak`` and
    ``.osxp-previous``), or right above ``above``'s line (Live's overlays: right above Live's). A
    line already there stays where it is, unless ``again``: then it goes where it would go new;
    unchecked, it is checked again unless ``reenable`` is false."""
    link = _link(xplane, pack_dir, link_name)
    packs = SceneryPacks.load(_ini(xplane))
    before = packs.to_bytes()
    if again:
        packs.remove(link_name)
    packs.ensure(link_name, kind=kind, above=above, reenable=reenable)
    if packs.to_bytes() != before:
        packs.save(_ini(xplane))
    log(f"installed: {link} -> {pack_dir.resolve()}, listed in scenery_packs.ini")


def _link(xplane: Path, pack_dir: Path, link_name: str) -> Path:
    """``pack_dir`` linked into Custom Scenery as ``link_name``, made again."""
    link = custom_scenery_dir(xplane) / link_name
    if is_folder_link(link):
        remove_folder_link(link)
    elif link.exists():
        raise OsxpError(
            "XP_LINK_FAILED",
            context={
                "link": str(link),
                "reason": "a folder of that name is there, not OrthoStudio XP Live's link",
            },
        )
    folder_link(pack_dir.resolve(), link)  # a junction on Windows without Developer Mode
    return link


# Live's line in X-Plane's list. One rule (the user, 2026-11-13): Live lists its line itself only
# where it is missing, or once when the setting own_tiles changes; wherever it is listed, by the
# pilot or a sorting tool such as xOrganizer, it stays; Live checks it as it starts and unchecks it
# as it stops, so that the list itself keeps that place. Until 2026-11-13 Live took its line out at
# every stop and listed it again by its rule at every start: moved by hand, it came back.


def live_anchor(packs: SceneryPacks, own_tiles: str) -> SceneryPackEntry | None:
    """The line Live's goes right above when Live lists it itself: the first mesh, below the
    tiles, the other photo packs and everything that draws over the ground; with "Live
    everywhere", the first of the pilot's tiles (OrthoStudio XP's, Ortho4XP's) if it comes first
    (one listed under the mesh is hidden by it anyway, and Live with it); None: the end."""
    lines = [e for e in packs.entries if e.name not in LINK_NAMES]
    start = next((i + 1 for i, e in enumerate(lines) if e.is_global_airports), 0)
    enabled = [e for e in lines[start:] if e.enabled]
    return next(
        (e for e in enabled if (own_tiles == "under" and e.is_ortho) or packs.is_mesh(e)), None
    )


def place_line(packs: SceneryPacks, own_tiles: str, move: bool = False) -> SceneryPackEntry:
    """Live's line in ``packs``: where it is listed, never moved; else, or with ``move`` (the
    setting own_tiles changed), right above :func:`live_anchor`. A new line is checked."""
    entry = packs.find(LINK_NAME)
    if entry is not None and not move:
        return entry
    if entry is None:
        entry = SceneryPackEntry(f"Custom Scenery/{LINK_NAME}/", enabled=True)
    else:
        packs.body = [x for x in packs.body if x is not entry]
    anchor = live_anchor(packs, own_tiles)
    packs.body.insert(
        next((i for i, x in enumerate(packs.body) if x is anchor), len(packs.body)), entry
    )
    return entry


@_one_at_a_time()
def list_live(xplane: Path, pack_dir: Path, own_tiles: str, log=print) -> None:
    """At a start: Live's pack linked into Custom Scenery, its line checked where it is listed, or
    listed by :func:`place_line`."""
    link = _link(xplane, pack_dir, LINK_NAME)
    packs = SceneryPacks.load(_ini(xplane))
    before = packs.to_bytes()
    place_line(packs, own_tiles).enabled = True
    if packs.to_bytes() != before:
        packs.save(_ini(xplane))
    log(f"installed: {link} -> {pack_dir.resolve()}, listed in scenery_packs.ini")


@_one_at_a_time()
def move_live(xplane: Path, own_tiles: str) -> bool:
    """The setting own_tiles changed: Live's line, when listed, moved once right above its new
    anchor (:func:`live_anchor`). True when it moved."""
    packs = SceneryPacks.load(_ini(xplane))
    before = packs.to_bytes()
    if packs.find(LINK_NAME) is not None:
        place_line(packs, own_tiles, move=True)
    if packs.to_bytes() == before:
        return False
    packs.save(_ini(xplane))
    return True


@_one_at_a_time()
def unlist_live(xplane: Path, log=print) -> None:
    """Live out of X-Plane (a stop): its lines unchecked where they are, their links kept, X-Plane
    dropping the line of a folder it cannot reach. The pack itself stays."""
    packs = SceneryPacks.load(_ini(xplane))
    if [name for name in LINK_NAMES if packs.disable(name)]:
        packs.save(_ini(xplane))
    log("uninstalled: Live's scenery is unchecked in X-Plane's list, where it is")


@_one_at_a_time()
def uninstall_link(xplane: Path, link_name: str, log=print) -> None:
    """Take ``link_name`` out of scenery_packs.ini and remove the link. The pack itself stays."""
    packs = SceneryPacks.load(_ini(xplane))
    if packs.remove(link_name):
        packs.save(_ini(xplane))
    link = custom_scenery_dir(xplane) / link_name
    if is_folder_link(link):
        remove_folder_link(link)
    log(f"uninstalled: {link_name} is out of X-Plane")


def is_installed(xplane: Path, link_name: str) -> bool:
    entry = SceneryPacks.load(_ini(xplane)).find(link_name)
    return (
        is_folder_link(custom_scenery_dir(xplane) / link_name)
        and entry is not None
        and entry.enabled
    )


def autoortho_mounted(xplane: Path) -> bool:
    scenery = custom_scenery_dir(xplane)
    return any(p.name.startswith("z_ao_") and os.path.ismount(p) for p in scenery.iterdir())


ANOTHER_STREAMER = "another streamer"
"""How a streamer Live does not name is said (its window says it in its own words)."""

ORTHO_STREAMERS = (
    ("XPME", "xplanemapenh"),
    ("AutoOrtho", "autoortho"),
    (ANOTHER_STREAMER, "orthostreamxp"),
)
"""The other programs that stream ortho to X-Plane, by how their processes' names start, in lower
case and without spaces: XPME's window is « XPlane Map Enhancement » and its server
« XplaneMapEnhancement » (its version 4.7.22 on a Mac, 2026-10-08), AutoOrtho's program
« autoortho »; a third, on Windows only, is found by its process and never named (the user,
2026-11-15). Linux keeps 15 characters of a name, Windows adds « .exe »."""


def ortho_streamers(xplane: Path) -> list[str]:
    """The other programs streaming ortho to X-Plane that run now, by name: from the system's list
    of processes (:func:`_processes`), and from the folders they mount, which say it where that
    list cannot be read. Only one may serve X-Plane its ortho: Live refuses to start beside one."""
    names = {_plain(name) for name, _ in (_processes() or {}).values()}
    running = {label for label, start in ORTHO_STREAMERS if any(n.startswith(start) for n in names)}
    if autoortho_mounted(xplane):
        running.add("AutoOrtho")
    if xpme_mounted(xplane):
        running.add("XPME")
    return [label for label, _ in ORTHO_STREAMERS if label in running]


def _plain(name: str) -> str:
    return name.lower().replace(" ", "").removesuffix(".exe")


def xpme_mounted(xplane: Path) -> bool:
    """Whether XPME serves its regions now: its packs in Custom Scenery (``XPME_Europe``...) are
    links into the folder it mounts while it runs (``~/XPME-fuse`` on a Mac), empty otherwise."""
    try:
        packs = [p for p in custom_scenery_dir(xplane).iterdir() if p.name.startswith("XPME_")]
    except OSError:
        return False
    for pack in packs:
        if pack.is_symlink() and os.path.ismount(os.path.dirname(os.path.realpath(pack))):
            return True
    return False


WAIT_FOR_XPLANE_S = 2.0  # how often to look whether X-Plane has quit


def xplane_running() -> bool:
    """Whether X-Plane runs, from the system's own list of processes (:func:`_processes`), never
    from a command (``ps``) run from Live's process: that command may die before it runs on a Mac
    (orthostudio.live.pools), and an X-Plane taken for gone had the pack taken out from under it
    (2026-09-28). OrthoStudio XP's answer where that list cannot be read."""
    procs = _processes()
    if procs is None:
        return _xplane_running()
    return any(_is_xplane(name) for name, _ in procs.values())


def _is_xplane(name: str) -> bool:
    """Whether a process's name is X-Plane's: ``X-Plane`` (a Mac), ``X-Plane.exe`` (Windows, in
    any case), ``X-Plane-x86_64`` (Linux)."""
    return name in XPLANE_EXECUTABLES or (
        sys.platform == "win32" and name.lower() in {n.lower() for n in XPLANE_EXECUTABLES}
    )


def xplane_pid() -> int | None:
    """X-Plane's process, from the system's own list (:func:`_processes`); None where X-Plane does
    not run or that list cannot be read. The newest of two, as :func:`xplane_started_at`."""
    found = [(at, pid) for pid, (name, at) in (_processes() or {}).items() if _is_xplane(name)]
    return max(found)[1] if found else None


class _BsdInfo(ctypes.Structure):
    """``struct proc_bsdinfo`` (``<sys/proc_info.h>``): a process's name and start."""

    _fields_ = [
        *((f, ctypes.c_uint32) for f in ("flags", "status", "xstatus", "pid", "ppid", "uid")),
        *((f, ctypes.c_uint32) for f in ("gid", "ruid", "rgid", "svuid", "svgid", "rfu_1")),
        ("comm", ctypes.c_char * 16),
        ("name", ctypes.c_char * 32),
        *((f, ctypes.c_uint32) for f in ("nfiles", "pgid", "pjobc", "e_tdev", "e_tpgid")),
        ("nice", ctypes.c_int32),
        ("start_tvsec", ctypes.c_uint64),
        ("start_tvusec", ctypes.c_uint64),
    ]


PROC_PIDTBSDINFO = 3


def _processes() -> dict[int, tuple[str, float]] | None:
    """Each process running: its name and when it started, Unix time, from the system's own list:
    macOS's libproc, Linux's ``/proc``, Windows' NtQuerySystemInformation. None where it cannot
    say. Nothing is started to know it."""
    if sys.platform == "darwin":
        return _darwin_processes()
    if sys.platform == "win32":
        from .machine import windows_process_starts

        try:
            return windows_process_starts()
        except (OSError, AttributeError, ValueError):
            return None
    if sys.platform.startswith("linux"):
        return _linux_processes()
    return None


def _darwin_processes() -> dict[int, tuple[str, float]] | None:
    try:
        libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
        count = libproc.proc_listallpids(None, 0)
        if count <= 0:
            return None
        pids = (ctypes.c_int * (count + 64))()  # room for those started meanwhile
        count = libproc.proc_listallpids(pids, ctypes.sizeof(pids))
        if count <= 0:
            return None
        info = _BsdInfo()
        size = ctypes.sizeof(info)
        out = {}
        for pid in pids[:count]:
            if (
                pid > 0
                and libproc.proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, ctypes.byref(info), size) == size
            ):
                name = (info.name or info.comm).decode(errors="replace")
                out[pid] = (name, info.start_tvsec + info.start_tvusec / 1e6)
    except (OSError, AttributeError):
        return None
    return out


def _linux_processes(proc: Path = Path("/proc")) -> dict[int, tuple[str, float]] | None:
    """From ``/proc``: each process's name (:func:`linux_name`, 15 characters at most) and its
    start, in clock ticks after the boot. A process that has quit but that its parent has not yet
    looked at (a zombie, ``Z``) is not running: X-Plane started by Live is looked at by a thread of
    Live's (:func:`_spawn`), one started by another program may wait. Nor is one X-Plane forked,
    named as X-Plane until it runs its own program."""
    try:
        boot = next(
            float(line.split()[1])
            for line in (proc / "stat").read_text().splitlines()
            if line.startswith("btime ")
        )
        tick = os.sysconf("SC_CLK_TCK")
        entries = [e for e in proc.iterdir() if e.name.isdigit()]
    except (OSError, StopIteration, ValueError, IndexError):
        return None
    out = {}
    parents = {}
    for entry in entries:
        try:
            stat = (entry / "stat").read_text()
            name = stat[stat.index("(") + 1 : stat.rindex(")")]
            fields = stat[stat.rindex(")") + 2 :].split()  # from its state, the 3rd field, on
            if fields[0] in ("Z", "X"):
                continue
            start = boot + int(fields[19]) / tick  # the 22nd field
            out[int(entry.name)] = (linux_name(entry, name), start)
            parents[int(entry.name)] = int(fields[1])  # the 4th field
        except (OSError, ValueError, IndexError):
            continue  # gone meanwhile
    xplanes = {pid for pid, (name, _) in out.items() if name in XPLANE_EXECUTABLES}
    return {pid: v for pid, v in out.items() if not (pid in xplanes and parents[pid] in xplanes)}


def _spawn(cmd: list[str], cwd: Path | None = None) -> subprocess.Popen:
    """Start ``cmd`` (a full path) apart from Live, which may stop while it runs:
    - on Linux, in a session of its own: Ctrl-C in Live's terminal never reaches it;
    - on Windows, in a process group of its own, out of Live's job where the job allows it.
    A thread of Live's waits for it to end: a process that has quit stays listed until its parent
    has looked (:func:`_linux_processes`)."""
    windows = sys.platform == "win32"
    flags = NO_CONSOLE_WINDOW
    if windows:
        flags |= subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_BREAKAWAY_FROM_JOB  # type: ignore[attr-defined]

    def start(creationflags: int) -> subprocess.Popen:
        return launch.popen(
            cmd,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=sys.platform.startswith("linux"),
            creationflags=creationflags,
        )

    try:
        child = start(flags)
    except PermissionError:
        if not windows:
            raise
        # a job that keeps its processes (some terminals, some launchers): X-Plane in it then
        child = start(flags & ~subprocess.CREATE_BREAKAWAY_FROM_JOB)  # type: ignore[attr-defined]
    threading.Thread(target=child.wait, name="live-started", daemon=True).start()
    return child


XPLANE_PROGRAMS = {"darwin": "X-Plane.app", "win32": "X-Plane.exe", "linux": "X-Plane-x86_64"}


def launch_xplane(xplane: Path) -> None:
    """Start X-Plane as a double click on it does (in the Finder, the Explorer, a file manager);
    returns at once."""
    platform = "linux" if sys.platform.startswith("linux") else sys.platform
    program = xplane / XPLANE_PROGRAMS.get(platform, "X-Plane-x86_64")
    if platform == "darwin":
        if not program.is_dir():
            raise FileNotFoundError(f"no {program.name} in {xplane}")
        _spawn(["/usr/bin/open", str(program)])
        return
    if not program.is_file():
        raise FileNotFoundError(f"no {program.name} in {xplane}")
    _spawn([str(program)], cwd=xplane)  # from its folder, as a double click starts it


def xplane_started_at() -> float | None:
    """When the running X-Plane started (Unix time), or None; from the system's list of
    processes, as :func:`xplane_running`. The newest of two: one quitting may still be listed as
    the next one starts (the review of 2026-11-11)."""
    procs = _processes() or {}
    started = [at for name, at in procs.values() if _is_xplane(name)]
    return max(started) if started else None
