# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The roads, forests and buildings of Live's squares: X-Plane's own, as overlays.

X-Plane draws one base mesh per one-degree square. Where Live's pack gives the ground, X-Plane's own
scenery for that square is not read at all, and its roads, forests, buildings and beaches go with
it. Live's own overlays bring them back (``regions/y_osxp_overlays``: cut out of X-Plane 12's
scenery for every square of OrthoStudio XP's mesh), and AutoOrtho's
where a pilot has them and Live's lack a square (``yAutoOrtho_Overlays``, taken from X-Plane's own
scenery by Ortho4XP). Live puts the overlay
of each of its squares in a pack of its own, clones or hard links (a link, or a copy on Windows,
from another disk), brought up to date at each start: only the squares whose overlay changed are
placed or taken away, nothing on a start like the one before (all 16,621 made again took 2.2 s of
every start, the user's Mac, 2026-10-31). The pack is Live's folder's ``overlays``, linked
as ``y_osxp_live_overlays`` and listed right above Live's own pack, below every other overlay pack,
at each start: X-Plane reads no overlay listed under the pack that gives a square its ground.

A square gets no overlay from Live where something else already draws its roads and buildings:

- the pilot's own tiles give the ground: they have their own overlays;
- another overlay pack enabled has that square: AutoOrtho's own ``yAutoOrtho_Overlays``, Ortho4XP's,
  OrthoStudio XP's, or one Live takes from a mesh's folder left checked above it (XPME's
  overlays). They carry no exclusion zone, and the same roads would be drawn twice.

A pack that replaces some of them over the whole square needs nothing of the kind: listed above
Live's overlays, its own exclusion zones hide what it replaces and keep the rest, as over X-Plane's
own scenery. simHeaven X-World's roads pack carries ``sim/exclude_net`` and its scenery pack
``sim/exclude_obj`` and ``sim/exclude_fac``; X-World Pro's forests pack and Global Forests carry
``sim/exclude_for``. A pack of theirs switched off hides nothing, and X-Plane's stay there.

The setting ``overlays`` set to "off" leaves them out altogether.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import stat
from collections.abc import Callable, Collection, Sequence
from pathlib import Path

from orthostudio.install.scenery_packs import SceneryPacks
from orthostudio.install.xplane import custom_scenery_dir

from . import aoregions
from .filesystem import folder_identity, place_file
from .geo import dsf_rel_path, dsf_tile_of
from .meshstore import OVERLAYS
from .pack import LINK_NAME, OVERLAY_LINK_NAME
from .scenery import _ini

OSXP_OVERLAYS = OVERLAYS  # Live's own, in its regions folder (meshstore)
AUTOORTHO_OVERLAYS = "yAutoOrtho_Overlays"  # where AutoOrtho's installer puts every region's
OVERLAY_PACK = re.compile(r"^y.*overlays", re.IGNORECASE)  # Ortho4XP's, AutoOrtho's, OSXP's...
Square = tuple[int, int]
Log = Callable[[str], None]


def squares_of(folder: Path) -> dict[Square, Path]:
    """The DSFs of a pack's ``Earth nav data``, by square."""
    out: dict[Square, Path] = {}
    with contextlib.suppress(OSError):
        for tens in os.scandir(folder / "Earth nav data"):
            if not tens.is_dir():
                continue
            for dsf in os.scandir(tens.path):
                square = dsf_tile_of(dsf.path) if dsf.name.endswith(".dsf") else None
                if square is not None:
                    out[square] = Path(dsf.path)
    return out


def overlay_folders(
    xplane: Path,
    sources: Sequence[Path],
    root: Path,
    others: Sequence[Path] = (),
    first: Sequence[Path] = (),
) -> list[Path]:
    """Where the overlays of Live's squares are, the first that has a square giving it: those of
    another tool's mesh chosen as the ground first (``first``,
    :attr:`orthostudio.live.scenery.OtherMeshes.chosen_overlays`), as its mesh is; then X-Plane's
    own mesh's where Live streams onto it (``regions/y_xplane_overlays``, each square's cut
    as its ground is made, :mod:`orthostudio.live.xpsquares`); then Live's own
    (``regions/y_osxp_overlays``, X-Plane's roads, forests and buildings of every square of
    OrthoStudio XP's mesh), then AutoOrtho's where a pilot has
    them: Live's install of a region keeps them beside its mesh (``regions/y_ao_<id>``), in
    whichever Live folder (its marker); AutoOrtho's installer puts every region's in one pack,
    ``yAutoOrtho_Overlays``, used here whether it is enabled or not; last, those of the folders of
    other tools' meshes chosen in the Settings, in their order, as Live's start found them
    (``others``, :attr:`orthostudio.live.scenery.OtherMeshes.overlays`), as their meshes."""
    out = []
    for source in sources:
        region = source.name.removeprefix("z_ao_")
        if source == aoregions.mesh_dir(root, region) or (source / aoregions.MARKER).is_file():
            out.append(source.with_name(f"y_ao_{region}"))
    out.append(custom_scenery_dir(xplane) / AUTOORTHO_OVERLAYS)
    out += others  # those of other tools' meshes, last
    # Live's own first, there or not yet: a square made, or a region's download, brings its
    # squares' overlays
    from .xpsquares import is_mesh, overlays_of

    mine = [overlays_of(source) for source in sources if is_mesh(source)]
    there = [f for f in (*first, *out) if (f / "Earth nav data").is_dir()]
    chosen, theirs = there[: len(first)], there[len(first) :]
    return [*chosen, *mine, aoregions.regions_dir(root) / OSXP_OVERLAYS, *theirs]


def overlay_source(square: Square, folders: Sequence[Path]) -> Path | None:
    """The overlay ``square`` takes: its DSF in the first of ``folders`` that has one
    (:func:`overlay_folders`), the one rule of a start (:func:`build`) and of a square made in
    flight (``session._overlay_of``, ``names.Names.make``), so one overlay a square, X-Plane's own
    mesh's before Live's downloaded one; None where none has it."""
    for folder in folders:
        dsf = folder / dsf_rel_path(*square)
        if dsf.is_file():
            return dsf
    return None


def other_overlays(xplane: Path, taken: Collection[Path] = ()) -> dict[Square, str]:
    """The squares whose roads and buildings another enabled overlay pack draws, {square: its
    name}, listed above Live's line: ``yAutoOrtho_Overlays``, ``yOrtho4XP_Overlays``,
    ``yOrthoStudio_Overlays``... by their name (:data:`OVERLAY_PACK`), and one of those Live takes
    from a mesh's folder (``taken``: the mesh chosen's and the other meshes', the same folder on
    the disk, ``filesystem.folder_identity``; XPME's « Road/Building Overlays » left checked),
    never placed a second time. Any other name ending so (an airport's « ..._Overlay ») draws its
    own things only."""
    mine = {folder_identity(pack) for pack in taken} - {None}
    out: dict[Square, str] = {}
    with contextlib.suppress(OSError, ValueError):
        for entry in SceneryPacks.load(_ini(xplane)).entries:
            if entry.name == LINK_NAME:
                break
            if not entry.enabled or entry.name == OVERLAY_LINK_NAME:
                continue
            folder = Path(entry.path.replace("\\", "/"))
            folder = folder if folder.is_absolute() else xplane / folder
            if not OVERLAY_PACK.match(entry.name) and folder_identity(folder) not in mine:
                continue
            for square in squares_of(folder):
                out.setdefault(square, entry.name)
    return out


def place(src: Path, dst: Path, symlink: bool = True) -> None:
    """A clone or a hard link on the same disk, free; from another disk, a link where ``symlink``
    (AutoOrtho's overlays, read from there), else a copy, always a copy on Windows, where a file's
    link needs Developer Mode: the copy dated as its source, as a clone is, for
    :func:`same_place`."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if place_file(src, dst, symlink=symlink) == "copied":
        s = os.stat(src)
        os.utime(dst, ns=(s.st_atime_ns, s.st_mtime_ns))


def same_place(src: Path, dst: Path) -> bool:
    """Whether ``dst`` is already what :func:`place` makes of ``src``: a link to it, or a clone,
    hard link or copy of its size and date (a region's overlays made again come newer)."""
    try:
        d = os.lstat(dst)
        if stat.S_ISLNK(d.st_mode):
            return os.readlink(dst) == str(src)
        s = os.stat(src)
    except OSError:
        return False
    return (d.st_size, d.st_mtime_ns) == (s.st_size, s.st_mtime_ns)


def prune(enav: Path, wanted: dict[Path, Path]) -> tuple[set[Path], int]:
    """Every file of the pack's ``enav`` that is not already the overlay ``wanted`` there
    ({place: its source}) taken away, a folder left empty too. Returns the places kept, and how
    many went."""
    kept: set[Path] = set()
    gone = 0
    with contextlib.suppress(FileNotFoundError):
        for tens in os.scandir(enav):
            if not tens.is_dir(follow_symlinks=False):
                os.unlink(tens.path)
                gone += 1
                continue
            left = False
            for entry in os.scandir(tens.path):
                place = Path(entry.path)
                src = wanted.get(place)
                if src is not None and same_place(src, place):
                    kept.add(place)
                    left = True
                elif entry.is_dir(follow_symlinks=False):
                    shutil.rmtree(entry.path)
                    gone += 1
                else:
                    os.unlink(entry.path)
                    gone += 1
            if not left:
                os.rmdir(tens.path)
    return kept, gone


def gives(square: Square, covered: Collection[Square], drawn: Collection[Square]) -> bool:
    """Whether Live gives ``square`` its overlay or its night lights: not where the pilot's own
    tile gives the ground, nor where another pack draws them (``drawn``: :func:`other_overlays`,
    ``lights.tiles_lit``). The one rule of a start (:func:`build`) and of a square made in flight
    (``session._overlay_of``, ``session._lights_rule``, ``names.Names.make``)."""
    return square not in covered and square not in drawn


def build(
    xplane: Path,
    pack_dir: Path,
    overlay_dir: Path,
    sources: Sequence[Path],
    root: Path,
    covered: Collection[Square],
    setting: str = "auto",
    log: Log = print,
    others: Sequence[Path] = (),
    first: Sequence[Path] = (),
) -> int:
    """Live's overlay pack brought up to date at a start, an overlay going in with its square's
    ground (``names.Names.make``, ``session._overlay_of``): those of the squares whose DSF is in
    ``pack_dir`` kept or placed, the others taken away, only the squares that changed. Returns
    how many squares have their roads, forests and buildings from it now."""
    enav = overlay_dir / "Earth nav data"
    overlay_dir.mkdir(parents=True, exist_ok=True)
    if setting == "off":
        prune(enav, {})
        log("roads, forests and buildings: none from Live (switched off in its settings)")
        return 0
    drawn = other_overlays(xplane, [*first, *others])
    folders = overlay_folders(xplane, sources, root, others, first)
    wanted: dict[Path, Path] = {}  # place in the pack: its overlay
    for square in sorted(squares_of(pack_dir)):
        found = overlay_source(square, folders) if gives(square, covered, drawn) else None
        if found is not None:
            wanted[overlay_dir / dsf_rel_path(*square)] = found
    kept, gone = prune(enav, wanted)
    for dst, src in wanted.items():
        if dst not in kept:
            place(src, dst)
    whose = ["X-Plane's" if f.name == OSXP_OVERLAYS else f.name for f in folders]
    log(
        "roads, forests and buildings: with each square's ground as it is made, from "
        + ", ".join(whose)
        + (
            f"; none where {', '.join(sorted(set(drawn.values())))} draws them "
            f"({len(drawn)} squares)"
            if drawn
            else ""
        )
        + f" ({len(wanted) - len(kept)} placed and {gone} taken away since the last start)"
    )
    return len(wanted)
