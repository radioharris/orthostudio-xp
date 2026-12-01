# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The overlay DSF of a scenery DSF, cut out of its atoms: its roads, forests, objects, facades
and autogen, without its ground, as Build and Live write it.

What Ortho4XP's step 4 keeps of DSFTool's text of the DSF, with the exclusions of
:mod:`orthostudio.overlays.exclusions`, read and written as the DSF's own atoms:

- the definitions of objects, polygons and networks as they are, none of terrains or rasters;
- the pools the commands kept read, copied whole, renumbered in the order those commands first
  use them;
- the commands of objects, polygons and road chains, byte for byte, each after the selections it
  is read with (pool and definition, and for a chain its road subtype and junction offset); the
  terrain patches and comments left out, and the rasters;
- the properties as they are, ``sim/overlay 1`` first.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

from orthostudio.dsf.commands import (
    CHAINS,
    DEFINITION,
    JUNCTION_OFFSET,
    OBJECTS,
    PATCHES,
    POLYGONS,
    POOL_SELECT,
    ROAD_SUBTYPE,
    command_end,
)
from orthostudio.dsf.container import Atom, DsfFile, DsfFormatError, parse_dsf, properties
from orthostudio.dsf.encode import atom, dsf_file
from orthostudio.overlays.exclusions import (
    OverlayExclusions,
    networks_all_excluded,
    resolve_network_exclusions,
    resolve_polygon_exclusions,
)

__all__ = ["OVERLAY_PROPERTY", "OverlayDsf", "overlay_dsf"]

OVERLAY_PROPERTY = ("sim/overlay", "1")


@dataclass
class OverlayDsf:
    """An overlay DSF's bytes, and how many commands of each kind it kept and left out."""

    data: bytes
    stats: dict[str, int] = field(default_factory=dict)


def _names(payload: bytes) -> list[str]:
    parts = payload.split(b"\0")
    if parts and parts[-1] == b"":
        parts.pop()
    return [p.decode("utf-8", "replace") for p in parts]


def _definition(index: int) -> bytes:
    """The selection of definition ``index``, in the fewest bytes."""
    for cmd, width in DEFINITION.items():
        if index < 1 << (8 * width):
            return bytes((cmd,)) + index.to_bytes(width, "little")
    raise DsfFormatError(f"definition {index} is beyond the DSF format")


@dataclass
class _Cut:
    """The commands kept, and the pools they read in the order they first do: ``pools[old]`` is
    the overlay's number of the source's 16-bit pool ``old``, ``pools32`` of its 32-bit ones."""

    cmds: bytearray = field(default_factory=bytearray)
    pools: dict[int, int] = field(default_factory=dict)
    pools32: dict[int, int] = field(default_factory=dict)
    stats: dict[str, int] = field(default_factory=dict)


def _cut(
    cmds: bytes,
    pools: int,
    pools32: int,
    polygons_out: frozenset[int],
    roads_out: frozenset[int] | None,
    objects: bool,
) -> _Cut:
    """The commands of objects (where ``objects``), polygons (but of the definitions
    ``polygons_out``) and road chains (but of the subtypes ``roads_out``, every one where None)
    of ``cmds``, each after the selections it is read with; ``pools`` and ``pools32`` the source's
    counts of 16-bit and 32-bit pools."""
    cut = _Cut()
    out, view = cut.cmds, memoryview(cmds)
    kept = dict.fromkeys(("objects", "polygons", "chains"), 0)
    dropped = dict.fromkeys(("objects", "polygons", "chains", "patches"), 0)
    pool = definition = subtype = junction = None  # the source's selections
    at_pool = at_definition = at_subtype = at_junction = None  # the overlay's
    pos, end = 0, len(cmds)
    while pos < end:
        cmd = cmds[pos]
        nxt = command_end(cmds, pos)
        if cmd == POOL_SELECT:
            (pool,) = struct.unpack_from("<H", cmds, pos + 1)
        elif cmd in DEFINITION:
            definition = int.from_bytes(view[pos + 1 : nxt], "little")
        elif cmd == ROAD_SUBTYPE:
            subtype = cmds[pos + 1]
        elif cmd == JUNCTION_OFFSET:
            (junction,) = struct.unpack_from("<I", cmds, pos + 1)
        elif cmd in CHAINS or cmd in POLYGONS or cmd in OBJECTS:
            if cmd in CHAINS:
                kind, renumbered, count = "chains", cut.pools32, pools32
                keep = roads_out is not None and subtype not in roads_out
            elif cmd in POLYGONS:
                kind, renumbered, count = "polygons", cut.pools, pools
                keep = definition not in polygons_out
            else:
                kind, renumbered, count = "objects", cut.pools, pools
                keep = objects
            if not keep:
                dropped[kind] += 1
                pos = nxt
                continue
            if pool is None or pool >= count or definition is None:
                raise DsfFormatError(
                    f"DSF command {cmd} at byte {pos} reads pool {pool} of {count}, "
                    f"definition {definition}"
                )
            new = renumbered.setdefault(pool, len(renumbered))
            if new != at_pool:
                out += struct.pack("<BH", POOL_SELECT, new)
                at_pool = new
            if definition != at_definition:
                out += _definition(definition)
                at_definition = definition
            if kind == "chains":
                if subtype != at_subtype:
                    out += struct.pack("<BB", ROAD_SUBTYPE, subtype)
                    at_subtype = subtype
                if junction != at_junction:
                    out += struct.pack("<BI", JUNCTION_OFFSET, junction)
                    at_junction = junction
            out += view[pos:nxt]
            kept[kind] += 1
        elif cmd in PATCHES:
            dropped["patches"] += 1
        pos = nxt
    if pos != end:
        raise DsfFormatError(f"the DSF's commands end {pos - end} bytes past their atom")
    cut.stats = {**kept, **{f"{k}_dropped": v for k, v in dropped.items()}}
    return cut


def overlay_dsf(
    data: bytes, exclusions: OverlayExclusions | None = None, dsf: DsfFile | None = None
) -> OverlayDsf:
    """The overlay DSF of the scenery DSF ``data`` (decompressed; ``dsf``: its atoms, parsed
    already), as the module's docstring says. Raises ``DsfFormatError`` on a DSF whose atoms or
    commands are not the format's."""
    exclusions = exclusions if exclusions is not None else OverlayExclusions()
    dsf = parse_dsf(data) if dsf is None else dsf
    geod, cmds = dsf.find("GEOD"), dsf.find("CMDS")
    if dsf.find("DEFN") is None or geod is None or cmds is None:
        raise DsfFormatError("not a scenery DSF (no DEFN, GEOD or CMDS atom)")

    def names(kind: str) -> bytes:
        found = dsf.find(f"DEFN/{kind}")
        return found.payload(data) if found is not None else b""

    def whole(a: Atom) -> bytes:
        return data[a.offset : a.offset + a.size]

    held = {name: [a for a in geod.children or [] if a.name == name] for name in ("POOL", "PO32")}
    scales = {name: [a for a in geod.children or [] if a.name == name] for name in ("SCAL", "SC32")}
    if len(held["POOL"]) != len(scales["SCAL"]) or len(held["PO32"]) != len(scales["SC32"]):
        raise DsfFormatError("a DSF's pools and their scales do not match")
    net = exclusions.ovl_exclude_net
    try:
        cut = _cut(
            cmds.payload(data),
            len(held["POOL"]),
            len(held["PO32"]),
            resolve_polygon_exclusions(_names(names("POLY")), exclusions.ovl_exclude_pol),
            None if networks_all_excluded(net) else resolve_network_exclusions(net),
            exclusions.keep_objects,
        )
    except (IndexError, struct.error) as exc:
        raise DsfFormatError(f"the DSF's commands are cut short ({exc})") from exc

    pools, pools32 = list(cut.pools), list(cut.pools32)
    geod_out = b"".join(whole(held["POOL"][p]) for p in pools)
    geod_out += b"".join(whole(scales["SCAL"][p]) for p in pools)
    geod_out += b"".join(whole(held["PO32"][p]) + whole(scales["SC32"][p]) for p in pools32)
    defn = atom("TERT", b"") + atom("OBJT", names("OBJT") if exclusions.keep_objects else b"")
    defn += atom("POLY", names("POLY")) + atom("NETW", names("NETW")) + atom("DEMN", b"")
    props = [OVERLAY_PROPERTY]
    props += [(k, v) for k, v in properties(data, dsf) if k != OVERLAY_PROPERTY[0]]
    prop = b"".join(f"{k}\0{v}\0".encode() for k, v in props)
    out = dsf_file(
        [
            atom("HEAD", atom("PROP", prop)),
            atom("DEFN", defn),
            atom("GEOD", geod_out),
            atom("CMDS", bytes(cut.cmds)),
        ]
    )
    return OverlayDsf(out, {**cut.stats, "pools": len(pools) + len(pools32), "size": len(out)})
