# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The commands of a DSF's command stream (``CMDS``): their numbers, as the DSF specification gives
them, and where each one ends."""

from __future__ import annotations

from orthostudio.dsf.container import DsfFormatError

__all__ = [
    "CHAINS",
    "DEFINITION",
    "JUNCTION_OFFSET",
    "OBJECTS",
    "PATCHES",
    "PATCH_FLAGS",
    "PATCH_FLAGS_LOD",
    "POLYGONS",
    "POOL_SELECT",
    "ROAD_SUBTYPE",
    "command_end",
]

POOL_SELECT = 1
JUNCTION_OFFSET = 2
DEFINITION = {3: 1, 4: 2, 5: 4}
"""The definition selections, each with its index's width in bytes."""
ROAD_SUBTYPE = 6
OBJECTS = frozenset({7, 8})
CHAINS = frozenset({9, 10, 11})
"""The road chains, their points in the 32-bit pools."""
POLYGONS = frozenset({12, 13, 14, 15})
PATCH_FLAGS = 17
PATCH_FLAGS_LOD = 18
"""A patch begun with its flags, and with its flags and its LOD range."""
PATCHES = frozenset({16, PATCH_FLAGS, PATCH_FLAGS_LOD})

# The bytes after a command's number where they are fixed
_FIXED = {1: 2, 2: 4, 3: 1, 4: 2, 5: 4, 6: 1, 7: 2, 8: 4, 10: 4, 13: 6, 16: 0, 17: 1, 18: 9}
_FIXED.update({25: 4, 28: 4, 31: 4})  # the triangles, strip and fan of a range
# A count, then that many points of 2 or 4 bytes: a chain, the triangles, strips and fans
_COUNTED = {9: 2, 11: 4, 23: 2, 24: 4, 26: 2, 27: 4, 29: 2, 30: 4}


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
