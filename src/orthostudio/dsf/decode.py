# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Decoder of a DSF's terrain: the patches of Ortho4XP's, OrthoStudio XP's and X-Plane's own.

Pools and scales are read back, the command stream is walked (definition / pool selection /
patch flags / triangle commands 23-31), and every patch comes back as ``(pool, index)``
corners or as decoded plane values. Objects, polygons and roads among the patches are skipped
(``orthostudio.live.xpmesh`` reads X-Plane's ground so).
"""

from __future__ import annotations

import struct
from array import array
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

from orthostudio.dsf.commands import DEFINITION, POOL_SELECT, command_end
from orthostudio.dsf.container import DsfFile, parse_dsf, properties
from orthostudio.dsf.strips import FAN, STRIP, TRI, read_pool, triangles

__all__ = ["DecodedDsf", "Patch", "decode_dsf", "plane_values"]

_LISTED, _CROSS, _RANGE = 0, 1, 2


def plane_values(raw: np.ndarray, scale: np.ndarray) -> np.ndarray:
    """Raw 16-bit plane values decoded as X-Plane decodes them, ``offset + raw * scale / 65535``
    (float64); ``scale``: their planes' ``(scale, offset)``, along the last axis."""
    scale = np.asarray(scale, dtype=np.float64)
    return scale[..., 1] + np.asarray(raw, dtype=np.float64) * scale[..., 0] / 65535


@dataclass
class Patch:
    """One terrain patch: a run of triangles after a definition / pool / flags selection."""

    terrain: int
    pool: int
    flag: int
    near_lod: float
    far_lod: float
    corners: np.ndarray
    """``(k, 3, 2)`` int64: ``(pool, index)`` of the three corners of every triangle."""


@dataclass
class DecodedDsf:
    """Pools, scales, terrain names and patches of a DSF."""

    properties: list[tuple[str, str]]
    terrains: list[str]
    pools: Sequence[np.ndarray]
    """Raw ``uint16`` tables ``(n, planes)``, in file order, each read when first asked for."""
    scales: list[np.ndarray]
    """``(planes, 2)`` float32 ``(scale, offset)`` per pool."""
    patches: list[Patch] = field(default_factory=list)
    raster_names: list[str] = field(default_factory=list)
    md5_ok: bool = False

    def vertex(self, pool: int, index: int) -> np.ndarray:
        """Decoded planes of one vertex (:func:`plane_values`)."""
        return plane_values(self.pools[pool][index], self.scales[pool])

    def triangles(self, patch: Patch) -> np.ndarray:
        """``(k, 3, planes)`` decoded corners of a patch (all its corners share a plane count)."""
        c = patch.corners
        planes = self.pools[int(c[0, 0, 0])].shape[1]
        out = np.empty((len(c), 3, planes), dtype=np.float64)
        for i in range(len(c)):
            for j in range(3):
                out[i, j] = self.vertex(int(c[i, j, 0]), int(c[i, j, 1]))
        return out

    def triangle_count(self, terrain: int | None = None) -> int:
        return sum(len(p.corners) for p in self.patches if terrain is None or p.terrain == terrain)


def _strings(payload: bytes) -> list[str]:
    parts = payload.split(b"\0")
    if parts and parts[-1] == b"":
        parts.pop()
    return [p.decode("ascii", "replace") for p in parts]


class _Pools(Sequence[np.ndarray]):
    """A DSF's pools, each read the first time it is asked for: a reader of the terrain reads
    only those of its patches."""

    def __init__(self, payloads: list[memoryview]) -> None:
        self._payloads = payloads
        self._read: dict[int, np.ndarray] = {}

    def __len__(self) -> int:
        return len(self._payloads)

    def __getitem__(self, i):  # type: ignore[override]
        if isinstance(i, slice):
            return [self[k] for k in range(*i.indices(len(self)))]
        i = range(len(self))[i]
        if i not in self._read:
            self._read[i] = read_pool(self._payloads[i])[0]
        return self._read[i]


# The triangle commands (the DSF specification's numbers): their kind (each point listed, a strip,
# a fan) and how their points are given: listed in the pool selected, listed with their pool each
# (cross-pool), or a range of the pool selected
_TRIANGLES = {
    23: (TRI, _LISTED),
    24: (TRI, _CROSS),
    25: (TRI, _RANGE),
    26: (STRIP, _LISTED),
    27: (STRIP, _CROSS),
    28: (STRIP, _RANGE),
    29: (FAN, _LISTED),
    30: (FAN, _CROSS),
    31: (FAN, _RANGE),
}


def _walk_commands(cmds: bytes, decoded: DecodedDsf) -> None:
    """The patches of the command stream, in one pass that only notes where each triangle
    command's points are, then read all at once (:func:`_patches`). Objects, polygons and roads
    are skipped."""
    pos, end = 0, len(cmds)
    pool = terrain = flag = 0
    near = far = 0.0
    state: tuple = ()
    changed, was_cross = True, False  # a selection since the last triangle command
    runs: list[tuple] = []  # (terrain, pool, flag, near, far, cross) of each run of commands
    noted = array("q")  # kind, form, a, b, pool, run of each triangle command, one after the other
    while pos < end:
        cmd = cmds[pos]
        pos += 1
        shape = _TRIANGLES.get(cmd)
        if shape is not None:
            kind, form = shape
            if form == _RANGE:
                a, b = struct.unpack_from("<HH", cmds, pos)
                pos += 4
            else:
                a, b = pos + 1, cmds[pos]  # where its points start, how many
                pos += 1 + b * (4 if form == _CROSS else 2)
            cross = form == _CROSS
            if changed or cross != was_cross:
                now = (terrain, pool, flag, near, far, cross)
                if now != state:
                    state = now
                    runs.append(now)
                changed, was_cross = False, cross
            noted.extend((kind, form, a, b, pool, len(runs) - 1))
        elif cmd == POOL_SELECT:
            (pool,) = struct.unpack_from("<H", cmds, pos)
            pos += 2
            changed = True
        elif cmd in DEFINITION:
            size = DEFINITION[cmd]
            terrain = int.from_bytes(cmds[pos : pos + size], "little")
            pos += size
            changed = True
        elif cmd == 17:
            flag = cmds[pos]
            pos += 1
            changed = True
        elif cmd == 18:
            flag, near, far = struct.unpack_from("<Bff", cmds, pos)
            pos += 9
            changed = True
        else:  # objects, polygons, roads, a patch of the same flags, comments: stepped over
            pos = command_end(cmds, pos - 1)
    if pos != end:
        raise ValueError(f"the DSF's commands end {pos - end} bytes past their atom")
    decoded.patches.extend(_patches(cmds, noted, runs))


def _u16(buf: np.ndarray, at: np.ndarray) -> np.ndarray:
    """The little-endian 16-bit values at byte offsets ``at`` (any alignment)."""
    return buf[at].astype(np.int64) | (buf[at + 1].astype(np.int64) << 8)


def _patches(cmds: bytes, noted: array, runs: list[tuple]) -> list[Patch]:
    """The patches of the triangle commands noted by :func:`_walk_commands`: every command's
    points read at once as ``pool * 65536 + index``, their triangles made kind by kind
    (``strips.triangles``) and put back in the commands' order, one patch for each run of
    commands under the same definition, pool and flags."""
    if not noted:
        return []
    note = np.frombuffer(noted, dtype=np.int64).reshape(-1, 6)
    kind, form, a, b, pool, run = note.T
    lengths = np.where(form == _RANGE, np.maximum(b - a, 0), b)
    first = np.cumsum(lengths) - lengths  # each command's first point in ``flat``
    flat = np.zeros(int(lengths.sum()), dtype=np.int64)
    buf = np.frombuffer(cmds, dtype=np.uint8)
    for f in (_LISTED, _CROSS, _RANGE):
        sel = np.flatnonzero(form == f)
        n = lengths[sel]
        if not n.sum():
            continue
        local = np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)
        dest = np.repeat(first[sel], n) + local
        if f == _LISTED:
            flat[dest] = np.repeat(pool[sel], n) * 65536 + _u16(
                buf, np.repeat(a[sel], n) + 2 * local
            )
        elif f == _CROSS:
            at = np.repeat(a[sel], n) + 4 * local
            flat[dest] = _u16(buf, at) * 65536 + _u16(buf, at + 2)
        else:
            flat[dest] = np.repeat(pool[sel] * 65536 + a[sel], n) + local
    of_point = np.repeat(np.arange(len(note)), lengths)
    counts = np.where(kind == TRI, lengths // 3, np.maximum(lengths - 2, 0))
    first_tri = np.cumsum(counts) - counts  # each command's first triangle, in their order
    keys = np.empty((int(counts.sum()), 3), dtype=np.int64)
    for k in (TRI, STRIP, FAN):
        sel = np.flatnonzero(kind == k)
        if not len(sel):
            continue
        n = counts[sel]
        dest = np.repeat(first_tri[sel] - np.cumsum(n) + n, n) + np.arange(n.sum())
        keys[dest] = triangles(k, flat[kind[of_point] == k], lengths[sel])
    tri_run = np.repeat(run, counts)
    if not len(keys):
        return []
    corners = np.stack([keys >> 16, keys & 0xFFFF], axis=2)
    starts = np.r_[0, np.flatnonzero(np.diff(tri_run)) + 1]
    ends = np.r_[starts[1:], len(keys)]
    return [
        Patch(*runs[r][:5], corners[lo:hi])
        for r, lo, hi in zip(tri_run[starts].tolist(), starts.tolist(), ends.tolist(), strict=True)
    ]


def decode_dsf(data: bytes, dsf: DsfFile | None = None) -> DecodedDsf:
    """Decode the pools, scales, terrain names and patches of a DSF (``dsf``: its atoms, parsed
    already); a pool is read when first asked for (:attr:`DecodedDsf.pools`)."""
    dsf = parse_dsf(data) if dsf is None else dsf
    tert = dsf.find("DEFN/TERT")
    demn = dsf.find("DEFN/DEMN")
    geod = dsf.find("GEOD")
    cmds = dsf.find("CMDS")
    if tert is None or geod is None or cmds is None:
        raise ValueError("not a mesh DSF (missing TERT, GEOD or CMDS)")
    view = memoryview(data)
    atoms = geod.children or []
    pools = [view[a.payload_offset : a.offset + a.size] for a in atoms if a.name == "POOL"]
    scales = [
        np.frombuffer(a.payload(data), dtype="<f4").reshape(-1, 2)
        for a in atoms
        if a.name == "SCAL"
    ]
    if len(pools) != len(scales):
        raise ValueError(f"{len(pools)} POOL atoms but {len(scales)} SCAL atoms")
    decoded = DecodedDsf(
        properties=properties(data, dsf),
        terrains=_strings(tert.payload(data)),
        pools=_Pools(pools),
        scales=scales,
        raster_names=_strings(demn.payload(data)) if demn else [],
        md5_ok=dsf.md5_ok,
    )
    _walk_commands(cmds.payload(data), decoded)
    return decoded
