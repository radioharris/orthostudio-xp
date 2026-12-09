# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Structural reader for X-Plane DSF files (atom tree, properties, MD5 footer).

The atom tree is walked so that a difference can be named ("GEOD/POOL[12] at offset ..."), the
HEAD/PROP key/value pairs are decoded so that ``sim/creation_agent`` can be ignored, and the
trailing MD5 is verified; :func:`read_atoms` reads chosen atoms of a DSF arriving by pieces.
Nothing is decoded below the atom level. Layout
as written by Ortho4XP (``O4_DSF_Utils.py``): magic ``XPLNEDSF``, version 1, atoms
``HEAD DEFN GEOD CMDS [DEMS]``, 16-byte MD5 footer.
"""

from __future__ import annotations

import hashlib
import struct
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from pathlib import Path

DSF_MAGIC = b"XPLNEDSF"
DSF_VERSION = 1
MD5_SIZE = 16
ATOM_HEADER = 8

# Container atoms and the sub-atoms they may hold. CMDS is a flat command stream.
CONTAINERS: dict[str, frozenset[str]] = {
    "HEAD": frozenset({"PROP"}),
    "DEFN": frozenset({"TERT", "OBJT", "POLY", "NETW", "DEMN"}),
    "GEOD": frozenset({"POOL", "SCAL", "PO32", "SC32"}),
    "DEMS": frozenset({"DEMI", "DEMD"}),
}
CREATION_AGENT = "sim/creation_agent"


class DsfFormatError(ValueError):
    """The file is not a DSF file this module understands."""


@dataclass
class Atom:
    """One atom: ``name`` in human order (``HEAD``, not ``DAEH``), offsets from file start."""

    name: str
    offset: int
    size: int
    children: list[Atom] | None = None

    @property
    def payload_offset(self) -> int:
        """Offset of the first payload byte."""
        return self.offset + ATOM_HEADER

    @property
    def payload_size(self) -> int:
        """Number of payload bytes."""
        return self.size - ATOM_HEADER

    def payload(self, data: bytes) -> bytes:
        """The payload bytes of this atom in ``data``."""
        return data[self.payload_offset : self.offset + self.size]


@dataclass
class DsfFile:
    """Parsed structure of a DSF file (no geometry decoding)."""

    atoms: list[Atom] = field(default_factory=list)
    md5_ok: bool = False
    size: int = 0

    def find(self, path: str) -> Atom | None:
        """Find an atom by path such as ``HEAD/PROP`` or ``GEOD/POOL[3]``."""
        level = self.atoms
        found: Atom | None = None
        for part in path.split("/"):
            name, _, idx = part.partition("[")
            wanted = int(idx.rstrip("]")) if idx else 0
            same = [a for a in level if a.name == name]
            if wanted >= len(same):
                return None
            found = same[wanted]
            level = found.children or []
        return found


def _atom_name(raw: bytes) -> str:
    return raw[::-1].decode("ascii", errors="replace")


def _check_head(head: bytes | bytearray, size: int) -> None:
    """A DSF of ``size`` bytes whose first ones are ``head``: its magic and version. Raises
    ``DsfFormatError``."""
    if size < len(DSF_MAGIC) + 4 + MD5_SIZE:
        raise DsfFormatError(f"file too short ({size} bytes)")
    if head[:8] != DSF_MAGIC:
        raise DsfFormatError(f"bad magic {bytes(head[:8])!r}")
    (version,) = struct.unpack_from("<I", head, 8)
    if version != DSF_VERSION:
        raise DsfFormatError(f"unsupported DSF version {version}")


def _atom_at(header: bytes | bytearray, pos: int, end: int) -> tuple[str, int]:
    """The name and size of the atom whose 8-byte ``header`` is at ``pos``, within ``end``.
    Raises ``DsfFormatError``."""
    if pos + ATOM_HEADER > end:
        raise DsfFormatError(f"dangling {end - pos} bytes at offset {pos}")
    name = _atom_name(bytes(header[:4]))
    (size,) = struct.unpack_from("<I", header, 4)
    if size < ATOM_HEADER or pos + size > end:
        raise DsfFormatError(f"atom {name} at offset {pos} has size {size}, exceeds {end}")
    return name, size


def parse_atoms(data: bytes, start: int, end: int, depth: int = 0) -> list[Atom]:
    """Parse consecutive atoms in ``data[start:end]``, descending into known containers."""
    atoms: list[Atom] = []
    pos = start
    while pos < end:
        name, size = _atom_at(data[pos : pos + ATOM_HEADER], pos, end)
        atom = Atom(name=name, offset=pos, size=size)
        if depth == 0 and name in CONTAINERS:
            atom.children = parse_atoms(data, pos + ATOM_HEADER, pos + size, depth + 1)
        atoms.append(atom)
        pos += size
    return atoms


def parse_dsf(data: bytes) -> DsfFile:
    """Parse the atom tree of an in-memory DSF file and verify its MD5 footer."""
    _check_head(data, len(data))
    body_end = len(data) - MD5_SIZE
    atoms = parse_atoms(data, 12, body_end)
    md5_ok = hashlib.md5(data[:body_end]).digest() == data[body_end:]
    return DsfFile(atoms=atoms, md5_ok=md5_ok, size=len(data))


class _Pieces:
    """The bytes of a DSF arriving by pieces, taken in order: copied out or let go."""

    def __init__(self, pieces: Iterable[bytes]) -> None:
        self._pieces = iter(pieces)
        self._piece = memoryview(b"")

    def take(self, n: int, keep: bool = True) -> bytearray:
        """The next ``n`` bytes, into one buffer of their size, or none kept where not ``keep``.
        Raises ``DsfFormatError`` where the pieces end first."""
        out = bytearray(n if keep else 0)
        done = 0
        while done < n:
            if not self._piece:
                piece = next(self._pieces, None)
                if piece is None:
                    raise DsfFormatError(f"cut short, {n - done} bytes missing")
                self._piece = memoryview(piece)
                continue
            step = min(len(self._piece), n - done)
            if keep:
                out[done : done + step] = self._piece[:step]
            self._piece = self._piece[step:]
            done += step
        return out


def read_atoms(pieces: Iterable[bytes], size: int, names: Collection[str]) -> dict[str, bytearray]:
    """The payloads of the top-level atoms named ``names`` of a DSF of ``size`` bytes arriving by
    ``pieces``, the others let go as they pass, so that a whole DSF is never in memory at once
    (``dsf.xp12.read_dsf_rasters``); its MD5 taken too, not checked, as the readers of rasters
    never did: the checks of :func:`parse_dsf` otherwise. Raises ``DsfFormatError``."""
    stream = _Pieces(pieces)
    head = stream.take(min(len(DSF_MAGIC) + 4, size))
    _check_head(head, size)
    kept: dict[str, bytearray] = {}
    pos, end = len(head), size - MD5_SIZE
    while pos < end:
        name, atom_size = _atom_at(stream.take(min(ATOM_HEADER, end - pos)), pos, end)
        wanted = name in names and name not in kept  # the first, as DsfFile.find
        payload = stream.take(atom_size - ATOM_HEADER, keep=wanted)
        if wanted:
            kept[name] = payload
        pos += atom_size
    stream.take(MD5_SIZE, keep=False)
    return kept


def read_dsf(path: str | Path) -> tuple[bytes, DsfFile]:
    """Read a DSF file and parse its structure."""
    data = Path(path).read_bytes()
    return data, parse_dsf(data)


def strings(payload: bytes) -> list[str]:
    """The NUL-terminated strings of an atom's payload, in file order: the names of a DEFN atom,
    the keys and values of HEAD/PROP."""
    parts = payload.split(b"\0")
    if parts and parts[-1] == b"":
        parts.pop()
    return [p.decode("utf-8", "replace") for p in parts]


def parse_properties(payload: bytes) -> list[tuple[str, str]]:
    """Decode a PROP payload: NUL-terminated key/value string pairs, in file order."""
    parts = strings(payload)
    if len(parts) % 2:
        raise DsfFormatError("PROP atom holds an odd number of strings")
    return list(zip(parts[::2], parts[1::2], strict=True))


def properties(data: bytes, dsf: DsfFile) -> list[tuple[str, str]]:
    """The HEAD/PROP pairs of a parsed DSF, or an empty list if absent."""
    prop = dsf.find("HEAD/PROP")
    return parse_properties(prop.payload(data)) if prop else []


def atom_paths(dsf: DsfFile) -> list[str]:
    """Flat list of atom paths, e.g. ``['HEAD', 'HEAD/PROP', 'DEFN', 'DEFN/TERT', ...]``."""
    out: list[str] = []

    def walk(atoms: list[Atom], prefix: str) -> None:
        seen: dict[str, int] = {}
        for a in atoms:
            k = seen.get(a.name, 0)
            seen[a.name] = k + 1
            label = f"{a.name}[{k}]" if k or sum(x.name == a.name for x in atoms) > 1 else a.name
            path = f"{prefix}{label}"
            out.append(path)
            if a.children is not None:
                walk(a.children, path + "/")

    walk(dsf.atoms, "")
    return out
