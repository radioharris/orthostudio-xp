# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The squares X-Plane takes from another pack than Live's: ortho tiles installed there.

For each 1-degree square, X-Plane draws the ground of the first pack of its list
(``scenery_packs.ini``, top first) holding a DSF of that square that is not an overlay (a DSF with
the property ``sim/overlay 1`` only adds roads, forests, buildings or an airport over the ground).
Live lists its line under the tiles OrthoStudio XP built or imported from Ortho4XP, unless the
pilot chose "Live everywhere" or moved it (:func:`orthostudio.live.scenery.place_line`). Where a
pack listed above it gives the ground, X-Plane never reads Live's textures: Live downloads nothing
there, and a start there waits for none of them. The same reading of the list
(:func:`lines_above`) finds the packs of other tools' meshes X-Plane draws itself above Live
(:func:`listed_above_live`).
"""

from __future__ import annotations

from collections.abc import Collection, Iterator, Sequence
from pathlib import Path

from orthostudio.install.dsf_head import dsf_properties
from orthostudio.install.scenery_packs import SceneryPackEntry, SceneryPacks

from .filesystem import folder_identity
from .geo import dsf_tile_of
from .scenery import _ini, _why_not_streamed, place_line


def is_overlay(path: Path) -> bool:
    return dsf_properties(path).get("sim/overlay") == "1"


def is_ground(path: Path) -> bool:
    """A DSF read, and not an overlay: the ground of its square. One that cannot be read is not
    taken for ground: Live then builds there, where the other way X-Plane could show green."""
    properties = dsf_properties(path)
    return bool(properties) and properties.get("sim/overlay") != "1"


def _folder(xplane: Path, written: str) -> Path:
    path = Path(written.replace("\\", "/"))
    return path if path.is_absolute() else xplane / path


def lines_above(
    xplane: Path, below: str, own_tiles: str | None = None
) -> Iterator[tuple[SceneryPackEntry, Path]]:
    """The lines of X-Plane's list (``scenery_packs.ini``) checked above ``below`` (Live's link),
    the top first, each with its folder: Live's line where it is listed, or with ``own_tiles``
    where Live's next start lists it (:func:`orthostudio.live.scenery.place_line`, in memory only:
    the list on the disk stays as it is). The one reading of the list for what X-Plane draws above
    Live."""
    listed = SceneryPacks.load(_ini(xplane))
    if own_tiles is not None:
        place_line(listed, own_tiles)
    for entry in listed.entries:
        if entry.name == below:
            return
        if entry.enabled:
            yield entry, _folder(xplane, entry.path)


def covered_squares(
    xplane: Path,
    below: str,
    region: Collection[tuple[int, int]] | None = None,
    own_tiles: str | None = None,
) -> dict[tuple[int, int], str]:
    """``{(lat, lon): pack}``: the squares of ``region`` (Live's pack's; all when None) whose
    ground X-Plane takes from a pack checked above ``below`` (Live's link, :func:`lines_above`).

    A pack is ground or overlays as one of its DSFs there says, read up to its properties.
    OrthoStudio XP's tiles and those imported from Ortho4XP are ground without reading."""
    wanted = None if region is None else set(region)
    out: dict[tuple[int, int], str] = {}
    for entry, folder in lines_above(xplane, below, own_tiles):
        if entry.is_global_airports:
            continue
        nav = folder / "Earth nav data"
        if not nav.is_dir():
            continue
        squares: dict[tuple[int, int], Path] = {}
        for dsf in nav.glob("*/*.dsf"):
            square = dsf_tile_of(str(dsf))
            if square is not None and (wanted is None or square in wanted):
                squares.setdefault(square, dsf)
        if not squares:
            continue
        if not entry.is_ortho and not is_ground(squares[min(squares)]):
            continue  # roads, forests, buildings, an airport: over the ground only
        for square in squares:
            out.setdefault(square, entry.name)
    return out


def without_photos(
    xplane: Path, below: str, packs: Collection[str], own_tiles: str | None = None
) -> frozenset[str]:
    """Of ``packs`` (those :func:`covered_squares` found), the ones whose ground names photos they
    do not hold (``scenery._why_not_streamed``): a mesh in AutoOrtho's format, whose photos
    AutoOrtho makes while it runs. X-Plane stops when it reads one; Live lays its photos on it from
    a folder under « Other meshes » in its Settings, out of X-Plane's list."""
    if not packs:
        return frozenset()
    return frozenset(
        entry.name
        for entry, folder in lines_above(xplane, below, own_tiles)
        if entry.name in packs and _why_not_streamed(folder) is None
    )


def own_squares(xplane: Path, below: str, own_tiles: str = "first") -> dict[tuple[int, int], str]:
    """The squares X-Plane takes from other scenery, as :func:`covered_squares` finds
    them, with Live's line where it is listed, else where Live's next start lists it. The Live
    window shows them while Live is stopped too: what its next flight shows."""
    return covered_squares(xplane, below, own_tiles=own_tiles)


def listed_above_live(
    xplane: Path, folders: Sequence[Collection[Path]], below: str, own_tiles: str = "first"
) -> list[list[str]]:
    """For each of ``folders`` (its packs), the lines of X-Plane's list checked above Live's
    (``below``, as :func:`own_squares` places it) whose folder is one of its packs on the disk
    (``filesystem.folder_identity``), whatever the line's name (a link, a copy's name, another
    case): the meshes of another tool's folder that X-Plane draws there itself,
    without photos. The list read once for all."""
    lines = [
        (entry.name, folder_identity(folder))
        for entry, folder in lines_above(xplane, below, own_tiles)
    ]
    out = []
    for packs in folders:
        wanted = {one for p in packs if (one := folder_identity(p)) is not None}
        out.append([name for name, folder in lines if folder in wanted])
    return out
