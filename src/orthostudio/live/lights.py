# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The lights of Live's squares at night: the floodlights of their car parks and pitches, X-Plane
objects each square's night file brings as an overlay DSF (:data:`LIGHTS_FILE`).

They go with the night textures: a square made while its land names its night textures
(``names.Names.named``) has its lights placed in Live's lights pack, ``y_osxp_live_lights``,
listed right under the airports; made by day, it has none. A square gets none where the pilot's
own tile gives the ground, nor where OrthoStudio XP's own lights pack lights it
(``yOrthoStudio_Lights``, the lights of the tiles built by OrthoStudio XP).
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable, Collection
from pathlib import Path

from .filesystem import replace
from .geo import dsf_rel_path, tile_name

LIGHTS_FILE = "lights.dsf"
"""A square's lights in its night file (orthostudio.live.nightwork.NightFiles)."""

OBJECTS = Path(__file__).with_name("lightobjects")
"""The light objects the lights DSFs name, copied into the pack's ``objects``."""

Square = tuple[int, int]
Log = Callable[[str], None]


def source(files: Path, square: Square) -> Path | None:
    """``square``'s lights in its night file, None where it has none (yet)."""
    path = files / tile_name(*square) / LIGHTS_FILE  # night.square_folder
    return path if path.is_file() else None


def tiles_lit(xplane: Path) -> set[Square]:
    """Return the squares lit by OrthoStudio XP's own lights pack (``model.LIGHTS_PACK``, the
    tiles'), when it is checked above Live's line, where it draws over Live's squares."""
    from orthostudio.install.scenery_packs import SceneryPacks
    from orthostudio.model import LIGHTS_PACK

    from .overlays import squares_of
    from .pack import LINK_NAME
    from .scenery import _ini

    out: set[Square] = set()
    with contextlib.suppress(OSError, ValueError):
        for entry in SceneryPacks.load(_ini(xplane)).entries:
            if entry.name == LINK_NAME:
                break
            if entry.enabled and entry.name == LIGHTS_PACK:
                folder = Path(entry.path.replace("\\", "/"))
                out |= set(squares_of(folder if folder.is_absolute() else xplane / folder))
    return out


def ops(
    lit: tuple[Path | None, Path] | None, named: bool, same: Callable[[Path, Path], bool]
) -> list:
    """Return the ops (``names.run_ops``) that leave a square's lights as its night says. ``lit``
    is their source (None until the night file comes) and their place in the pack, or None where
    Live gives none. They are placed while ``named`` and taken away otherwise, and a file from an
    older night file is replaced."""
    if lit is None:
        return []
    src, dst = lit
    here = os.path.lexists(dst)
    if named and src is not None:
        if here and same(src, dst):
            return []
        return ([("drop", str(dst))] if here else []) + [("place", str(src), str(dst))]
    return [("drop", str(dst))] if here else []


def wanted_of(
    squares: Collection[Square], lit: Callable[[Square], tuple[Path | None, Path] | None]
) -> dict[Path, Path]:
    """{place in the pack: source} of those of ``squares`` given lights (``lit``) whose night file
    holds them."""
    out = {}
    for square in squares:
        given = lit(square)
        if given is not None and given[0] is not None:
            out[given[1]] = given[0]
    return out


def lay(lights_dir: Path, wanted: dict[Path, Path], place: bool = True) -> tuple[int, int]:
    """Make a lights pack hold what ``wanted`` says ({place: source}): take away every other file
    and any from an older night file, and place the others unless ``place`` is false (at Live's
    start, each square places its own as it is made near night, ``names.Names.make``). A file
    that cannot be cloned or linked is copied, never linked to another disk. Return how many
    were placed and taken away."""
    from . import overlays

    kept, gone = overlays.prune(lights_dir / "Earth nav data", wanted)
    placed = 0
    if place:
        for dst, src in wanted.items():
            if dst not in kept:
                overlays.place(src, dst, symlink=False)
                placed += 1
    return placed, gone


def objects_in(lights_dir: Path) -> None:
    """Copy the light objects into the pack's ``objects``, leaving those already up to date."""
    folder = lights_dir / "objects"
    folder.mkdir(parents=True, exist_ok=True)
    for obj in OBJECTS.glob("*.obj"):
        dst = folder / obj.name
        data = obj.read_bytes()
        with contextlib.suppress(OSError):
            if dst.read_bytes() == data:
                continue
        tmp = dst.with_name(f".{dst.name}.tmp")
        tmp.write_bytes(data)
        replace(tmp, dst)


def place_of(lights_dir: Path, square: Square) -> Path:
    """Where ``square``'s lights go in the pack."""
    return lights_dir / dsf_rel_path(*square)
