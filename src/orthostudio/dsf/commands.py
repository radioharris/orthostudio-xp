# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The commands of a DSF's command stream (``CMDS``): their numbers, as the DSF specification gives
them, and where each one ends."""

from __future__ import annotations

from orthostudio.dsf.container import DsfFormatError

__all__ = [
    "CHAIN",
    "CHAIN32",
    "CHAINS",
    "CHAIN_RANGE",
    "CROSS",
    "DEFINITION",
    "DEFINITION8",
    "DEFINITION16",
    "DEFINITION32",
    "FAN",
    "JUNCTION_OFFSET",
    "LISTED",
    "OBJECTS",
    "PATCHES",
    "PATCH_FLAGS",
    "PATCH_FLAGS_LOD",
    "POLYGONS",
    "POOL_SELECT",
    "RANGE",
    "ROAD_SUBTYPE",
    "STRIP",
    "TRI",
    "TRIANGLES",
    "command_end",
]

POOL_SELECT = 1
JUNCTION_OFFSET = 2
DEFINITION8, DEFINITION16, DEFINITION32 = 3, 4, 5
DEFINITION = {DEFINITION8: 1, DEFINITION16: 2, DEFINITION32: 4}
"""The definition selections, each with its index's width in bytes."""
ROAD_SUBTYPE = 6
OBJECTS = frozenset({7, 8})
CHAIN, CHAIN_RANGE, CHAIN32 = 9, 10, 11
"""The road chains, their points in the 32-bit pools: listed, a range of the pool, listed in 32
bits."""
CHAINS = frozenset({CHAIN, CHAIN_RANGE, CHAIN32})
POLYGONS = frozenset({12, 13, 14, 15})
PATCH_FLAGS = 17
PATCH_FLAGS_LOD = 18
"""A patch begun with its flags, and with its flags and its LOD range."""
PATCHES = frozenset({16, PATCH_FLAGS, PATCH_FLAGS_LOD})
TRI, STRIP, FAN = 23, 26, 29
"""The triangle commands of each kind (triangles, a strip, a fan), each the first of three: the
kind's number plus how its points are given (:data:`LISTED`, :data:`CROSS`, :data:`RANGE`)."""
LISTED, CROSS, RANGE = 0, 1, 2
"""How a triangle command gives its points: listed in the pool selected, listed with their pool
each (cross-pool), or a range of the pool selected."""
TRIANGLES = {
    kind + form: (kind, form) for kind in (TRI, STRIP, FAN) for form in (LISTED, CROSS, RANGE)
}
"""Each triangle command's number: its kind and how it gives its points."""

# The bytes after a command's number where they are fixed
_FIXED = {POOL_SELECT: 2, JUNCTION_OFFSET: 4, **DEFINITION, ROAD_SUBTYPE: 1, 7: 2, 8: 4}
_FIXED.update({CHAIN_RANGE: 4, 13: 6, 16: 0, PATCH_FLAGS: 1, PATCH_FLAGS_LOD: 9})
_FIXED.update({n: 4 for n, (_, form) in TRIANGLES.items() if form == RANGE})
# A count, then that many points of 2 or 4 bytes: a chain, the triangles, strips and fans
_COUNTED = {CHAIN: 2, CHAIN32: 4}
_COUNTED.update(
    {n: 4 if form == CROSS else 2 for n, (_, form) in TRIANGLES.items() if form != RANGE}
)


def command_end(cmds: bytes, pos: int) -> int:
    """Where the command at ``pos`` ends: its number, its arguments and its points. Raises
    ``DsfFormatError`` on a number the DSF format does not have."""
    cmd = cmds[pos]
    if cmd in _FIXED:
        return pos + 1 + _FIXED[cmd]
    if cmd in _COUNTED:
        return pos + 2 + _COUNTED[cmd] * cmds[pos + 1]
    if cmd == 12:  # a polygon: its parameter, its count, its points
        return pos + 4 + 2 * cmds[pos + 3]
    if cmd == 14:  # nested polygons: its parameter, their count, each its count and points
        windings = cmds[pos + 3]
        pos += 4
        for _ in range(windings):
            pos += 1 + 2 * cmds[pos]
        return pos
    if cmd == 15:  # nested polygons by range: its parameter, their count, count + 1 points
        return pos + 4 + 2 * (cmds[pos + 3] + 1)
    if cmd in (32, 33, 34):  # a comment: its length in 1, 2 or 4 bytes, its text
        size = 1 << (cmd - 32)
        return pos + 1 + size + int.from_bytes(cmds[pos + 1 : pos + 1 + size], "little")
    raise DsfFormatError(f"DSF command {cmd} at byte {pos} does not exist")
