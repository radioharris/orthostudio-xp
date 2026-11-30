# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Decoder of a DSF's terrain: the patches of Ortho4XP's, OrthoStudio XP's and X-Plane's own.

Pools and scales are read back, the command stream is walked (definition / pool selection /
patch flags / triangle commands 23-31), and every patch comes back as ``(pool, index)``
corners or as decoded plane values. Objects, polygons and roads, which X-Plane's own files hold
among their patches, are skipped (``orthostudio.live.xpmesh`` reads X-Plane's ground so).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

import numpy as np

from orthostudio.dsf.container import DsfFile, parse_dsf, properties
from orthostudio.dsf.strips import FAN, STRIP, TRI, read_pool, triangles

__all__ = ["DecodedDsf", "Patch", "decode_dsf"]

_LISTED, _CROSS, _RANGE = 0, 1, 2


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
    pools: list[np.ndarray]
    """Raw ``uint16`` tables ``(n, planes)``, in file order."""
    scales: list[np.ndarray]
    """``(planes, 2)`` float32 ``(scale, offset)`` per pool."""
    patches: list[Patch] = field(default_factory=list)
    raster_names: list[str] = field(default_factory=list)
    md5_ok: bool = False

    def vertex(self, pool: int, index: int) -> np.ndarray:
        """Decoded planes of one vertex: ``offset + raw * scale / 65535`` (float64)."""
        raw = self.pools[pool][index].astype(np.float64)
        sc = self.scales[pool].astype(np.float64)
        return sc[:, 1] + raw * sc[:, 0] / 65535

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


def _read_pool(payload: bytes) -> np.ndarray:
    """A pool's table, its planes raw, differenced, run-length encoded or both
    (:func:`orthostudio.dsf.strips.read_pool`)."""
    return read_pool(payload)[0]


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
# The commands that place objects, polygons and roads, skipped: the bytes after each, fixed
_SKIPPED = {2: 4, 6: 1, 7: 2, 8: 4, 10: 4, 13: 6}


def _walk_commands(cmds: bytes, decoded: DecodedDsf) -> None:
    """The patches of the command stream, in one pass that only notes where each triangle
    command's points are, then read all at once (:func:`_patches`). Objects, polygons and roads
    are skipped: X-Plane's own files hold them among their patches (+47+011: 260,000 commands,
    read in 0.2 s, where a triangle at a time took 5 s on a file of Live's own mesh)."""
    pos, end = 0, len(cmds)
    pool = terrain = flag = 0
    near = far = 0.0
    state: tuple = ()
    runs: list[tuple] = []  # (terrain, pool, flag, near, far, cross) of each run of commands
    noted: list[tuple[int, int, int, int, int, int]] = []  # kind, form, a, b, pool, run
    while pos < end:
        cmd = cmds[pos]
        pos += 1
        if cmd in _TRIANGLES:
            kind, form = _TRIANGLES[cmd]
            if form == _RANGE:
                a, b = struct.unpack_from("<HH", cmds, pos)
                pos += 4
            else:
                a, b = pos + 1, cmds[pos]  # where its points start, how many
                pos += 1 + b * (4 if form == _CROSS else 2)
            now = (terrain, pool, flag, near, far, form == _CROSS)
            if now != state:
                state = now
                runs.append(now)
            noted.append((kind, form, a, b, pool, len(runs) - 1))
        elif cmd == 1:
            (pool,) = struct.unpack_from("<H", cmds, pos)
            pos += 2
        elif cmd in (3, 4, 5):
            fmt, size = {3: ("<B", 1), 4: ("<H", 2), 5: ("<I", 4)}[cmd]
            (terrain,) = struct.unpack_from(fmt, cmds, pos)
            pos += size
        elif cmd == 16:
            pass
        elif cmd == 17:
            flag = cmds[pos]
            pos += 1
        elif cmd == 18:
            flag, near, far = struct.unpack_from("<Bff", cmds, pos)
            pos += 9
        elif cmd in _SKIPPED:
            pos += _SKIPPED[cmd]
        elif cmd in (9, 11):  # a road's chain: its count, its points of 2 or 4 bytes
            pos += 1 + cmds[pos] * (2 if cmd == 9 else 4)
        elif cmd == 12:  # a polygon: its parameter, its count, its points
            pos += 3 + 2 * cmds[pos + 2]
        elif cmd == 14:  # nested polygons: its parameter, their count, each its count and points
            count = cmds[pos + 2]
            pos += 3
            for _ in range(count):
                pos += 1 + 2 * cmds[pos]
        elif cmd == 15:  # nested polygons by range: its parameter, their count, count + 1 points
            pos += 3 + 2 * (cmds[pos + 2] + 1)
        elif cmd in (32, 33, 34):
            fmt, size = {32: ("<B", 1), 33: ("<H", 2), 34: ("<I", 4)}[cmd]
            (n,) = struct.unpack_from(fmt, cmds, pos)
            pos += size + n
        else:
            raise NotImplementedError(f"DSF command {cmd} is not decoded")
    if pos != end:
        raise ValueError(f"the DSF's commands end {pos - end} bytes past their atom")
    decoded.patches.extend(_patches(cmds, noted, runs))


def _u16(buf: np.ndarray, at: np.ndarray) -> np.ndarray:
    """The little-endian 16-bit values at byte offsets ``at`` (any alignment)."""
    return buf[at].astype(np.int64) | (buf[at + 1].astype(np.int64) << 8)


def _patches(cmds: bytes, noted: list[tuple], runs: list[tuple]) -> list[Patch]:
    """The patches of the triangle commands noted by :func:`_walk_commands`: every command's
    points read at once as ``pool * 65536 + index``, their triangles made kind by kind
    (``strips.triangles``) and put back in the commands' order, one patch for each run of
    commands under the same definition, pool and flags."""
    if not noted:
        return []
    note = np.asarray(noted, dtype=np.int64)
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
    tris, tri_cmd = [], []
    for k in (TRI, STRIP, FAN):
        sel = np.flatnonzero(kind == k)
        if not len(sel):
            continue
        tris.append(triangles(k, flat[kind[of_point] == k], lengths[sel]))
        counts = lengths[sel] // 3 if k == TRI else np.maximum(lengths[sel] - 2, 0)
        tri_cmd.append(np.repeat(sel, counts))
    order = np.argsort(np.concatenate(tri_cmd), kind="stable")
    keys = np.concatenate(tris)[order]
    tri_run = run[np.concatenate(tri_cmd)[order]]
    cuts = np.flatnonzero(np.diff(tri_run)) + 1
    out = []
    for lo, hi in zip(np.r_[0, cuts], np.r_[cuts, len(keys)], strict=True):
        if hi <= lo:
            continue
        terrain, pool_now, flag, near, far, _cross = runs[int(tri_run[lo])]
        corners = np.stack([keys[lo:hi] >> 16, keys[lo:hi] & 0xFFFF], axis=2)
        out.append(Patch(terrain, pool_now, flag, near, far, corners))
    return out


def decode_dsf(data: bytes) -> DecodedDsf:
    """Decode the pools, scales, terrain names and patches of a DSF."""
    dsf: DsfFile = parse_dsf(data)
    tert = dsf.find("DEFN/TERT")
    demn = dsf.find("DEFN/DEMN")
    geod = dsf.find("GEOD")
    cmds = dsf.find("CMDS")
    if tert is None or geod is None or cmds is None:
        raise ValueError("not a mesh DSF (missing TERT, GEOD or CMDS)")
    pools = [_read_pool(a.payload(data)) for a in (geod.children or []) if a.name == "POOL"]
    scales = [
        np.frombuffer(a.payload(data), dtype="<f4").reshape(-1, 2)
        for a in (geod.children or [])
        if a.name == "SCAL"
    ]
    if len(pools) != len(scales):
        raise ValueError(f"{len(pools)} POOL atoms but {len(scales)} SCAL atoms")
    decoded = DecodedDsf(
        properties=properties(data, dsf),
        terrains=_strings(tert.payload(data)),
        pools=pools,
        scales=scales,
        raster_names=_strings(demn.payload(data)) if demn else [],
        md5_ok=dsf.md5_ok,
    )
    _walk_commands(cmds.payload(data), decoded)
    return decoded
