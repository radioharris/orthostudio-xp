# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""A DSF's pools and its triangle commands as the decoder reads them: planes raw, differenced or
run-length encoded, triangles listed one by one, or as strips and fans, as X-Plane's own files
write them."""

from __future__ import annotations

import struct

import numpy as np

from orthostudio.dsf.commands import STRIP, TRI
from orthostudio.dsf.container import DsfFormatError


def read_pool(payload: bytes) -> tuple[np.ndarray, bool]:
    """A ``POOL`` atom's table (n x planes, uint16), and whether its planes were all raw. Plane
    encodings: bit 0 differenced, bit 1 run-length (``0`` raw ... ``3`` both)."""
    n, planes = struct.unpack_from("<IB", payload, 0)
    columns, encodings, _end = read_planes(payload, 5, n, planes, np.dtype("<u2"))
    for j, encoding in enumerate(encodings):
        if encoding & 1:
            columns[j] = np.cumsum(columns[j], dtype=np.uint16)
    return np.ascontiguousarray(columns.T), not any(encodings)


_STEP = {w: [1 + w if b & 0x80 else 1 + w * b for b in range(256)] for w in (2, 4)}
_COUNT = [b & 0x7F for b in range(256)]


def read_planes(
    payload: bytes, pos: int, n: int, planes: int, dtype: np.dtype
) -> tuple[np.ndarray, list[int], int]:
    """The ``planes`` planes of a pool from ``pos``, each its encoding (bit 0 differenced, bit 1
    run-length) then its ``n`` values of ``dtype``, raw or in runs (a byte, its top bit a run of
    one value, its other bits how many): ``(planes, n)`` values as written (differenced still
    where they are), the encodings, and where the pool's planes end. The runs are found one by
    one, their values read all at once."""
    width = dtype.itemsize
    step, count = _STEP[width], _COUNT
    out = np.empty((planes, n), dtype)
    encodings: list[int] = []
    heads: list[int] = []
    in_runs: list[int] = []
    for j in range(planes):
        encoding = payload[pos]
        encodings.append(encoding)
        pos += 1
        if not encoding & 2:
            out[j] = np.frombuffer(payload, dtype, n, pos)
            pos += width * n
            continue
        in_runs.append(j)
        got = 0
        while got < n:
            run = payload[pos]
            heads.append(pos)
            got += count[run]
            pos += step[run]
        if got != n:
            raise DsfFormatError(f"a pool's plane holds {got} values, not {n}")
    if in_runs:
        data = np.frombuffer(payload, np.uint8)
        head = np.array(heads, dtype=np.int64)
        run = data[head].astype(np.int64)
        many, listed = run & 0x7F, run < 0x80
        # a value's first byte: its run's first after the head, plus its place in a listed run
        at = np.repeat(head + 1 - np.where(listed, width * (np.cumsum(many) - many), 0), many)
        at += np.where(np.repeat(listed, many), width * np.arange(len(at)), 0)
        values = data[at[:, None] + np.arange(width)].view(dtype)
        out[in_runs] = values.reshape(len(in_runs), n)
    return out, encodings, pos


def triangles(kind: int, flat: np.ndarray, lengths: np.ndarray) -> np.ndarray:
    """(n, 3) points of the triangles commands of one kind make, each in its winding (a strip's
    or fan's triangles counted from its own command's start): ``flat`` every command's points one
    after the other, ``lengths`` how many each has."""
    if kind == TRI:
        return flat.reshape(-1, 3)
    counts = np.maximum(lengths - 2, 0)
    starts = np.repeat(np.cumsum(lengths) - lengths, counts)  # each triangle's command start
    k = np.arange(counts.sum()) - np.repeat(np.cumsum(counts) - counts, counts)  # its place in it
    at = starts + k
    if kind == STRIP:
        even = k % 2 == 0
        a = np.where(even, flat[at], flat[at + 1])
        b = np.where(even, flat[at + 1], flat[at])
        return np.stack([a, b, flat[at + 2]], axis=1)
    return np.stack([flat[starts], flat[at + 1], flat[at + 2]], axis=1)  # fan
