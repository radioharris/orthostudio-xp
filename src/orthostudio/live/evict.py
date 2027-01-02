# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Which built textures to make coarser when the pack goes over its disk budget.

Only when it goes over (the user's choice, 2026-09-29: textures kept serve the next flights there, a
way back and a hold, at no work and no disk writes), those behind the aircraft first, then the least
recently needed at their sharpness, and only where nothing can show it. A texture counts as needed
while X-Plane will read it as sharp as it is built (``Streamer.plan``); until 2026-09-30 every
texture within 300 km counted, so the oldest built went first, which on a flight's way back were
those ahead of the aircraft (the Norway flight of 2026-09-29, found by the review of 2026-09-30).
The pack may also take the room the imagery cache leaves (``Streamer.texture_budget``). Sharp
textures built in another season go first, whole, beyond 300 km: X-Plane needs none of them now.

X-Plane 12 holds a window of DSF tiles round the aircraft: 4 columns of longitude by 3 rows of
latitude, its columns centred on the tile boundary nearest the aircraft, its rows on the aircraft's
own row. It moves its columns 0.15 degree past a column's middle in the direction of travel, its
rows 0.1 degree past a row's edge, and lets go of the tiles left behind at once. The measurement
flight (2026-09-29) went from LFBO to LFMT and back at FL300: X-Plane moved at 1.65 and 3.65 east,
then at 3.35 and 2.35 back west, loading again the columns it had let go of. The starts at LEMD,
LEBL and LFBO showed the same window. So behind the aircraft X-Plane holds 1.65 to 2.65 columns,
133 to 213 km at 43.6 N; the 300 km kept until then held about twice that. The replayable test
flights over Norway (the same day) found the same window at 60.5 N,
in degrees, not kilometres: its columns moved at 10.65, 11.65 and 12.65 east and at 12.35, 11.35 and
10.35 back west, each new one 1.35 degree ahead (74 km there, 108 at 43.6 N), and its rows at 61.1
north and 60.9 back south.

- A sharp texture goes back to 256 px (its small levels are in the file: nothing to download) when
  no tile it lies on is in the window X-Plane may hold round the aircraft or the camera
  (:func:`xplane_tiles`, with HYSTERESIS_DEG either way for where X-Plane moves it). The planner
  checks too that X-Plane reads only its 256 px level from there, beyond its 512 px ring and the
  camera's reach, so that a window other than measured (another latitude, another X-Plane) still
  shows nothing. X-Plane reads 256 px of a tile when it loads it again, and the planner builds the
  texture sharp again before X-Plane wants it so, as any texture ahead.
- A 256 px texture goes back to the neutral clone only beyond 300 km (EVICT_SAFE_KM): within that
  distance the planner keeps every texture at its 256 px level (X-Plane loads tiles up to 230 km
  out).

Nothing is lost that X-Plane could miss: the probe flight saw it open a texture again 1,276 times
for a sharper level and never for a coarser one.
"""

from __future__ import annotations

import math
import sys
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from functools import cache

from . import dds
from .geo import Texture
from .region import NEUTRAL_LEVEL

EVICT_SAFE_KM = 300.0  # beyond: a 256 px texture may go back to the neutral clone
# X-Plane's window of DSF tiles (the module's docstring), and how far past where it moves it may be
# left: 0.15 degree measured on columns (43.6 and 60.5 N), 0.1 on rows (60.5 N)
XPLANE_COLUMNS = 4
XPLANE_ROWS = 3
HYSTERESIS_DEG = 0.25
COLUMN_MOVE_DEG = 0.15  # X-Plane moves its columns this far past a column's middle...
ROW_MOVE_DEG = 0.1  # ... and its rows this far past a row's edge, in the direction of travel
TARGET = 0.9  # evict down to 90 % of the budget, not just under it: no eviction at every step


def xplane_tiles(lat: float, lon: float, lag: float = HYSTERESIS_DEG) -> set[tuple[int, int]]:
    """The DSF tiles, (latitude, longitude) of their south-west corners, that X-Plane may hold
    with the aircraft at (``lat``, ``lon``): its window wherever its lag may have left it, ``lag``
    degrees either way (0 at a start, the window centred on the aircraft)."""
    columns: set[int] = set()
    for at in (lon - lag, lon + lag):
        middle = math.floor(at + 0.5)  # the tile boundary nearest
        columns.update(range(middle - XPLANE_COLUMNS // 2, middle + XPLANE_COLUMNS // 2))
    rows: set[int] = set()
    for at in (lat - lag, lat + lag):
        middle = math.floor(at)  # the row itself
        rows.update(range(middle - XPLANE_ROWS // 2, middle + XPLANE_ROWS // 2 + 1))
    return {(row, (column + 180) % 360 - 180) for row in rows for column in columns}


class XPlaneWindow:
    """Where X-Plane's window is, followed as it moves it (the module's docstring): the tile
    boundary its columns are centred on, the row its rows are centred on. Taken again from the
    aircraft's position at a start or a jump."""

    def __init__(self) -> None:
        self.column: int | None = None  # the tile boundary nearest the aircraft when last moved
        self.row: int | None = None

    def follow(self, lat: float, lon: float) -> bool:
        """The aircraft there: whether X-Plane has moved its window since (not at a start or a
        jump, where it is taken again)."""
        if (
            self.column is None
            or self.row is None
            or abs(lon - self.column) > 2
            or abs(lat - self.row - 0.5) > 2
        ):
            self.column, self.row = math.floor(lon + 0.5), math.floor(lat)
            return False
        before = (self.column, self.row)
        while lon > self.column + 0.5 + COLUMN_MOVE_DEG:
            self.column += 1
        while lon < self.column - 0.5 - COLUMN_MOVE_DEG:
            self.column -= 1
        while lat > self.row + 1 + ROW_MOVE_DEG:
            self.row += 1
        while lat < self.row - ROW_MOVE_DEG:
            self.row -= 1
        return (self.column, self.row) != before


def tiles_of(texture: Texture) -> set[tuple[int, int]]:
    """The DSF tiles a texture lies on: two or four where it crosses a tile's edge."""
    south, west, north, east = texture.bounds
    return {
        (row, column)
        for row in range(math.floor(south), math.floor(north - 1e-9) + 1)
        for column in range(math.floor(west), math.floor(east - 1e-9) + 1)
    }


ALLOC_BLOCK = 65536 if sys.platform == "win32" else 4096
"""What a texture file takes is counted in the disk's own steps: NTFS gives a sparse file's data
64 KB at a time (a far night texture 128 KB on the user's Shadow, counted 7 KB: Live went past its
space at nightfall, the review of 2026-11-11); APFS and ext4 4 KB."""

COMPRESSED_BLOCK = 4096
"""The step of a file NTFS compresses: its clusters. Counted so, a night texture is counted as if
its data did not compress: never less than its file takes (orthostudio.live.region.night_block).
"""


def file_bytes(top: int, first: int, block: int = ALLOC_BLOCK) -> int:
    """Disk a texture file whose sharpest level is ``top`` takes with its levels from ``first``
    down written, and its header: each in the disk's steps of ``block`` bytes. The rest is a hole,
    or shares the neutral template's blocks."""
    return span_bytes(dds.level_layout(top), max(0, first - top), block)


def span_bytes(layout: Sequence[tuple[int, int]], index: int, block: int = ALLOC_BLOCK) -> int:
    """Disk a file of ``layout`` takes with its levels from entry ``index`` down written, and its
    header: each in the disk's steps of ``block`` bytes, the rest a hole."""
    start = layout[index][0]
    end = layout[-1][0] + layout[-1][1]
    low = start // block * block
    return -(-end // block) * block - low + (block if low else 0)  # the header's step apart


@cache
def texture_bytes(level: int, top: int = 0) -> int:
    """Disk a texture built from ``level`` takes in a file whose sharpest level is ``top``: its
    levels from that one down, and the copy of that level above it where there is one
    (orthostudio.live.texture.needs_copy)."""
    from .texture import needs_copy

    if level >= NEUTRAL_LEVEL:
        return 0
    return file_bytes(top, level - 1 if needs_copy(level, top) else level)


@cache
def night_bytes(level: int, block: int = ALLOC_BLOCK) -> int:
    """Disk a night texture made from ``level`` (counted from its file's top, as
    orthostudio.live.nightwork makes it: a 2048 px one for a file's sharpest level, its larger
    levels a hole) takes, in steps of ``block`` (orthostudio.live.region.night_block)."""
    from .region import NIGHT_TOP

    return file_bytes(NIGHT_TOP, NIGHT_TOP + max(0, level), block)


@cache
def water_bytes(level: int, top: int = 0) -> int:
    """Disk the water photo of a texture built from ``level``, in a file whose sharpest level is
    ``top``, takes (orthostudio.live.waterphoto.make): its levels from the land's own down,
    2048 px at most, BC3. A 2048 px one whole, about 5.6 MB."""
    from .waterphoto import first_level, layout, water_top

    if level >= NEUTRAL_LEVEL:
        return 0
    wt = water_top(top)
    lay = layout(wt)
    return span_bytes(lay, min(first_level(level, top) - wt, len(lay) - 1))


def usage(
    built: dict[str, int],
    top_of: Callable[[str], int] | None = None,
    lit: Mapping[str, int] | None = None,
    copied: Collection[str] = (),
    water: Mapping[str, int] | None = None,
    night_block: int = ALLOC_BLOCK,
    squares: Mapping[str, int] | None = None,
) -> int:
    """The disk of the textures built and of the night textures, as their files hold them;
    ``top_of``: each one's file size (its sharpest level), 4096 px for all when not given;
    ``lit``: the level of each night texture that may hold lights, built or not (a stale
    texture's night is on the disk until put back black: orthostudio.live.nightwork);
    ``copied``: the 8192 px files that may hold the copy of their 4096 px level
    (orthostudio.live.texture.copy_up); ``water``: the level each water photo holds a photo from,
    as ``lit``, a stale texture's too (orthostudio.live.waterphoto); ``night_block``: the disk's
    step for the night textures (orthostudio.live.region.night_block); ``squares``: the bytes of
    each square of X-Plane's mesh made on this computer (orthostudio.live.xpsquares), by name."""
    lit, copied = lit or {}, frozenset(copied)  # looked up by name: in a list, 2.5 s a count
    nights = sum(night_bytes(level, night_block) for level in lit.values())
    tops = top_of or (lambda _: 0)
    waters = sum(water_bytes(level, tops(n)) for n, level in (water or {}).items())
    made = sum((squares or {}).values())
    if top_of is None and not copied:
        return levels_usage(Counter(built.values())) + nights + waters + made
    return (
        sum(held_bytes(n, lv, tops(n), None, copied) for n, lv in built.items())
        + nights
        + waters
        + made
    )


def held_bytes(
    name: str,
    level: int,
    top: int,
    lit: Mapping[str, int] | None = None,
    copied: Collection[str] = (),
    water: Mapping[str, int] | None = None,
    night_block: int = ALLOC_BLOCK,
) -> int:
    """Disk the file of ``name`` takes, built from ``level``, and its night texture and its water
    photo, as :func:`usage` counts them: a copy only where the file is built from its 4096 px
    level, the one it copies (another since, by an older Live: none there)."""
    night = (lit or {}).get(name)
    wet = (water or {}).get(name)
    day = texture_bytes(-1 if level == 0 and name in copied else level, top)
    return (
        day
        + (0 if night is None else night_bytes(night, night_block))
        + (0 if wet is None else water_bytes(wet, top))
    )


def levels_usage(levels: Mapping[int, int]) -> int:
    """The disk of textures counted by level."""
    return sum(texture_bytes(level) * n for level, n in levels.items())


def pick(
    built: dict[str, int],
    seen: dict[str, float],
    coarsen: Callable[[str], bool],
    budget: int,
    top_of: Callable[[str], int] = lambda _: 0,
    neutral: Callable[[str], bool] | None = None,
    behind: Callable[[str], bool] = lambda _: False,
    lit: Mapping[str, int] | None = None,
    copied: Collection[str] = (),
    water: Mapping[str, int] | None = None,
    night_block: int = ALLOC_BLOCK,
    squares: Mapping[str, int] | None = None,
    drop: Callable[[str], bool] = lambda _: False,
    other_season: Collection[str] = (),
) -> list[tuple[str, int]]:
    """[(texture, new level)] bringing ``built`` to 90 % of ``budget``, or as close as it can.
    In this order:

    1. The sharp textures in another season's colours (``other_season``) that ``neutral`` allows
       to be removed, each replaced by the neutral clone.
    2. The sharp textures ``coarsen`` allows, back to 256 px, and the squares of X-Plane's mesh
       made on this computer that ``drop`` allows, taken off the disk whole (``squares``: their
       bytes, by name; one picked comes as (its name, NEUTRAL_LEVEL)).
    3. The 256 px textures ``neutral`` allows (``coarsen`` when not given), back to the neutral
       clone, and the night textures ``lit`` counts on their own (made black, NEUTRAL_LEVEL).
       Textures in another season's colours go first.

    In each, those ``behind`` the aircraft first, then the least recently seen (``seen``, the
    squares' last use with the textures').

    ``top_of``, ``lit``, ``copied``, ``water``, ``night_block``: what each file holds, as
    :func:`usage` takes them. A texture made coarser has its night black, its copy gone and its
    water photo made from its new level (orthostudio.live.waterphoto.follow)."""
    lit, copied, water, squares = lit or {}, frozenset(copied), water or {}, squares or {}
    total = usage(built, top_of, lit, copied, water, night_block, squares)
    if total <= budget:
        return []
    neutral = coarsen if neutral is None else neutral
    target = budget * TARGET
    out: list[tuple[str, int]] = []

    def first(name: str) -> tuple[bool, float]:
        return not behind(name), seen.get(name, 0.0)

    other = {n for n in other_season if n in built}
    gone = set()
    for name in sorted((n for n in other if built[n] < 4 and neutral(n)), key=first):
        total -= held_bytes(name, built[name], top_of(name), lit, copied, water, night_block)
        out.append((name, NEUTRAL_LEVEL))
        gone.add(name)
        if total <= target:
            return out
    sharp = [n for n, lv in built.items() if lv < 4 and n not in gone and coarsen(n)]
    for name in sorted(sharp + [n for n in squares if drop(n)], key=first):
        if name in squares:
            total -= squares[name]
            out.append((name, NEUTRAL_LEVEL))
            if total <= target:
                return out
            continue
        top = top_of(name)
        coarse = texture_bytes(4, top) + (water_bytes(4, top) if name in water else 0)
        total -= held_bytes(name, built[name], top, lit, copied, water, night_block) - coarse
        out.append((name, 4))
        if total <= target:
            return out
    small = [n for n, lv in built.items() if lv == 4]
    small += [n for n in lit if n not in built]
    for name in sorted((n for n in small if neutral(n)), key=lambda n: (n not in other, first(n))):
        if name in built:
            total -= held_bytes(name, 4, top_of(name), lit, copied, water, night_block)
        else:
            total -= night_bytes(lit[name], night_block)
        out.append((name, NEUTRAL_LEVEL))
        if total <= target:
            break
    return out
