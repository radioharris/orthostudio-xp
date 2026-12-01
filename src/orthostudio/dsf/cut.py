# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""A triangle mesh cut flat along lines of constant longitude or latitude.

What Live does to X-Plane's own ground to lay its photos on it (``orthostudio.live.xpmesh``):
each triangle a texture's border crosses is cut along that border, so that every piece lies on one
texture. The cut is flat: a new point lies on the edge it cuts and takes every value it carries,
its height first, linearly along that edge, so the surface does not move. It leaves no
T-junction: a triangle sharing an edge where a new point lies is split at that point too,
whether the line cuts it or not (a water triangle beside the land, the end of a border).

A line cuts only where it is a border (:class:`Line`'s pieces): the border of an airport's
sharper textures stops at the airport's square of them. A triangle a line crosses beyond its
pieces stays whole, unless a neighbour's point lies on its edge. Points within ``eps`` of a line
count as on it, so that no piece thinner than that is made.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import NamedTuple

import numpy as np

__all__ = ["CutMesh", "Line", "cut"]

_EDGES = ((0, 1), (1, 2), (2, 0))


@dataclass(frozen=True)
class CutMesh:
    """A mesh to cut, or cut: its points (longitude, latitude), the values each carries, which a
    new point takes linearly along its edge (NaN where a point has none), its triangles, those
    the lines may cut (the others are only split at a neighbour's new point), and the triangle of
    the first mesh each one comes from."""

    xy: np.ndarray
    """``(N, 2)`` float64."""
    values: np.ndarray
    """``(N, k)`` float64."""
    tris: np.ndarray
    """``(M, 3)`` int64."""
    cuttable: np.ndarray
    """``(M,)`` bool."""
    origin: np.ndarray
    """``(M,)`` int64."""


class Line(NamedTuple):
    """A border to cut along: ``axis`` 0 a line of longitude ``at`` (north-south), 1 a line of
    latitude ``at``; where along it it cuts, the pieces from ``starts`` to ``ends`` on the other
    axis (sorted, apart)."""

    axis: int
    at: float
    starts: np.ndarray
    ends: np.ndarray


def cut(mesh: CutMesh, lines: Sequence[Line], eps: float) -> CutMesh:
    """``mesh`` cut along ``lines``: the north-south ones, then the east-west ones."""
    for axis in (0, 1):
        mesh = _cut_axis(mesh, sorted((ln for ln in lines if ln.axis == axis), key=_at), eps)
    return mesh


def _at(line: Line) -> float:
    return line.at


class _Points:
    """The points and their values, the cut's new ones added at the end in place (room made a
    quarter more, doubled when full), so that a line's few points do not copy all the others."""

    def __init__(self, xy: np.ndarray, values: np.ndarray) -> None:
        self.n = len(xy)
        self.xy = np.empty((self.n + self.n // 4 + 1024, 2))
        self.values = np.empty((len(self.xy), values.shape[1]))
        self.xy[: self.n], self.values[: self.n] = xy, values

    def add(self, xy: np.ndarray, values: np.ndarray) -> None:
        end = self.n + len(xy)
        if end > len(self.xy):
            room = 2 * end
            self.xy = np.concatenate([self.xy[: self.n], np.empty((room - self.n, 2))])
            self.values = np.concatenate(
                [self.values[: self.n], np.empty((room - self.n, self.values.shape[1]))]
            )
        self.xy[self.n : end], self.values[self.n : end] = xy, values
        self.n = end


def _crossed(
    at: np.ndarray, xy: np.ndarray, tris: np.ndarray, axis: int, eps: float
) -> tuple[np.ndarray, np.ndarray]:
    """For each triangle, the lines (of the sorted ``at``) it crosses by more than ``eps`` on
    both sides, ``first`` to ``last`` excluded."""
    coord = xy[tris, axis]
    first = np.searchsorted(at, coord.min(axis=1) + eps, side="right")
    last = np.searchsorted(at, coord.max(axis=1) - eps, side="left")
    return first, np.maximum(last, first)


def _cut_axis(mesh: CutMesh, lines: list[Line], eps: float) -> CutMesh:
    """The lines of one axis, in order, each over the triangles it crosses only: a texture's
    border crosses a few in a hundred, and the others never change. The pieces a line makes are
    added after the triangles, and those still crossing a later line wait for it: the triangles
    and points come out as each line taken over every triangle in turn would leave them."""
    if not lines:
        return mesh
    axis = lines[0].axis
    at = np.array([ln.at for ln in lines])
    first, last = _crossed(at, mesh.xy, mesh.tris, axis, eps)
    near = first < last
    points = _Points(mesh.xy, mesh.values)
    tris, cuttable, origin = mesh.tris[near], mesh.cuttable[near], mesh.origin[near]
    alive = np.ones(len(tris), dtype=bool)
    waiting: list[list[np.ndarray]] = [[] for _ in lines]  # each line's triangles, in order
    _wait(waiting, np.arange(len(tris)), first[near], last[near])
    for k, line in enumerate(lines):
        if not waiting[k]:
            continue
        rows = np.concatenate(waiting[k])
        waiting[k] = []
        rows = rows[alive[rows]]
        done = _cut_line(points, tris[rows], cuttable[rows], line, eps)
        if done is None:
            continue
        changed, pieces, of = done
        alive[rows[changed]] = False
        start = len(tris)
        tris = np.concatenate([tris, pieces])
        cuttable = np.concatenate([cuttable, cuttable[rows[of]]])
        origin = np.concatenate([origin, origin[rows[of]]])
        alive = np.concatenate([alive, np.ones(len(pieces), dtype=bool)])
        p_first, p_last = _crossed(at, points.xy, pieces, axis, eps)
        _wait(waiting, start + np.arange(len(pieces)), np.maximum(p_first, k + 1), p_last)
    return replace(
        mesh,
        xy=points.xy[: points.n],
        values=points.values[: points.n],
        tris=np.concatenate([mesh.tris[~near], tris[alive]]),
        cuttable=np.concatenate([mesh.cuttable[~near], cuttable[alive]]),
        origin=np.concatenate([mesh.origin[~near], origin[alive]]),
    )


def _wait(waiting: list[list[np.ndarray]], ids: np.ndarray, first: np.ndarray, last: np.ndarray):
    """Triangles ``ids`` (increasing) put on the lists of the lines ``first`` to ``last`` they
    cross, in their order."""
    count = np.maximum(last - first, 0)
    if not count.any():
        return
    each = np.repeat(ids, count)
    line = np.repeat(first - np.cumsum(count) + count, count) + np.arange(len(each))
    order = np.argsort(line, kind="stable")
    each, line = each[order], line[order]
    bounds = np.flatnonzero(np.diff(line)) + 1
    for lo, hi in zip(np.r_[0, bounds], np.r_[bounds, len(line)], strict=True):
        waiting[int(line[lo])].append(each[lo:hi])


def _cut_line(
    points: _Points, tris: np.ndarray, cuttable: np.ndarray, line: Line, eps: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """One line over the triangles that cross it: a new point where it crosses each edge of a
    triangle it cuts (added to ``points``), then every triangle with a new point on its edges
    split there (two points: three triangles, the corner alone on its side one of them; one
    point: two triangles, joined to the opposite corner). The triangles split, the pieces, and
    the triangle each piece comes from; None where it cuts none."""
    xy, values, n = points.xy, points.values, points.n
    axis, other = line.axis, 1 - line.axis
    d = xy[tris, axis] - line.at
    side = np.where(d > eps, 1, np.where(d < -eps, -1, 0)).astype(np.int8)
    crossing = (side > 0).any(axis=1) & (side < 0).any(axis=1)
    span = xy[tris, other]
    j = np.searchsorted(line.ends, span.min(axis=1) + eps, side="right")
    jj = np.minimum(j, len(line.ends) - 1)
    within = (j < len(line.ends)) & (line.starts[jj] < span.max(axis=1) - eps)
    cut_now = crossing & within & cuttable
    if not cut_now.any():
        return None

    pairs = np.concatenate([tris[cut_now][:, e] for e in _EDGES])
    signs = np.concatenate([side[cut_now][:, e] for e in _EDGES])
    pairs = pairs[signs[:, 0] * signs[:, 1] == -1]
    keys = np.unique(pairs.min(axis=1) * n + pairs.max(axis=1))
    a, b = keys // n, keys % n
    f = (line.at - xy[a, axis]) / (xy[b, axis] - xy[a, axis])
    new_xy = xy[a] + f[:, None] * (xy[b] - xy[a])
    new_xy[:, axis] = line.at
    new_values = values[a] + f[:, None] * (values[b] - values[a])

    def point(i: np.ndarray, k: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Whether edge (i, k) has a new point, and its index."""
        key = np.minimum(i, k) * n + np.maximum(i, k)
        pos = np.minimum(np.searchsorted(keys, key), len(keys) - 1)
        return keys[pos] == key, n + pos

    c0, c1, c2 = tris[:, 0], tris[:, 1], tris[:, 2]
    (h01, p01), (h12, p12), (h20, p20) = point(c0, c1), point(c1, c2), point(c2, c0)
    count = h01.astype(np.int8) + h12 + h20
    if (count == 3).any():
        raise ValueError(f"a triangle with three edges cut by the line at {line.at}")
    points.add(new_xy, new_values)
    out: list[np.ndarray] = []
    of: list[np.ndarray] = []
    rows = np.arange(len(tris))

    def add(sel: np.ndarray, *pieces: tuple[np.ndarray, np.ndarray, np.ndarray]) -> None:
        for piece in pieces:
            out.append(np.stack(piece, axis=1))
            of.append(rows[sel])

    # two points: x the corner alone, p on (x, y), q on (z, x)
    for one, two, x, y, z, p, q in (
        (h01, h20, c0, c1, c2, p01, p20),
        (h12, h01, c1, c2, c0, p12, p01),
        (h20, h12, c2, c0, c1, p20, p12),
    ):
        sel = (count == 2) & one & two
        if sel.any():
            xs, ys, zs, ps, qs = x[sel], y[sel], z[sel], p[sel], q[sel]
            add(sel, (xs, ps, qs), (ps, ys, zs), (ps, zs, qs))
    # one point p on (y, z), opposite x
    for has, x, y, z, p in ((h12, c0, c1, c2, p12), (h20, c1, c2, c0, p20), (h01, c2, c0, c1, p01)):
        sel = (count == 1) & has
        if sel.any():
            xs, ys, zs, ps = x[sel], y[sel], z[sel], p[sel]
            add(sel, (xs, ys, ps), (xs, ps, zs))
    return count > 0, np.concatenate(out), np.concatenate(of)
