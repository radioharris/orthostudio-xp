# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""A DSF's properties and the terrain files it names, read from its start only: whether a pack's
DSF is ground or overlays (``sim/overlay 1``), for X-Plane's list of sceneries
(:meth:`SceneryPacks.is_mesh <orthostudio.install.scenery_packs.SceneryPacks.is_mesh>`) and Live's
squares (:mod:`orthostudio.live.covered`); its terrain files, for a mesh that names them in its
DSFs alone (``orthostudio.live.names.named_in_dsfs``)."""

from __future__ import annotations

from pathlib import Path

DSF_MAGIC = b"XPLNEDSF"
SEVEN_ZIP = b"7z\xbc\xaf\x27\x1c"
ATOM = 8  # an atom's id and length


def _atoms(data: bytes, start: int, end: int):
    """(id, payload start, payload end) of the atoms in ``data[start:end]``; ids read as written
    in the specification (``HEAD``), though a DSF stores them reversed."""
    pos = start
    while pos + ATOM <= end:
        length = int.from_bytes(data[pos + 4 : pos + 8], "little")
        if length < ATOM:
            return
        yield data[pos : pos + 4][::-1], pos + ATOM, min(pos + length, end)
        pos += length


START_BYTES = 1 << 23
"""The most of a DSF's start read: its HEAD (its properties) and DEFN (the terrain files, objects
and roads it names) come first, and reading stops as soon as the atom asked for is in."""


class _EnoughError(Exception):
    """The start of a zipped DSF is in: nothing more to unpack."""


def _through(data: bytes | bytearray, last: bytes) -> int | None:
    """Where the atom ``last`` (``HEAD``, ``DEFN``) of the DSF begun in ``data`` ends, once ``data``
    holds it and every atom before it; None until then."""
    pos = 12
    while pos + ATOM <= len(data):
        length = int.from_bytes(data[pos + 4 : pos + 8], "little")
        if length < ATOM:
            return pos  # not a DSF's atom: nothing further to read
        if data[pos : pos + 4][::-1] == last:
            return pos + length if pos + length <= len(data) else None
        pos += length
    return None


def _start(path: Path, last: bytes) -> bytes:
    """The start of a DSF, as far as its atom ``last`` goes and no more than :data:`START_BYTES`;
    from a 7z archive, the form X-Plane's own scenery takes, only that start is unpacked."""
    with open(path, "rb") as f:
        start = f.read(12 + ATOM)
        if start.startswith(SEVEN_ZIP):
            return _unpacked(path, last)
        if not start.startswith(DSF_MAGIC) or len(start) < 12 + ATOM:
            return b""
        data = bytearray(start)
        while (end := _through(data, last)) is None and len(data) < START_BYTES:
            more = f.read(min(1 << 16, START_BYTES - len(data)))
            if not more:
                break
            data += more
        return bytes(data[:end] if end is not None else data)


def _unpacked(path: Path, last: bytes) -> bytes:
    """The start of the DSF a 7z archive holds: unpacking stops once its atom ``last`` is in, or
    :data:`START_BYTES`."""
    import py7zr
    from py7zr.io import Py7zIO, WriterFactory

    class Start(Py7zIO):
        def __init__(self) -> None:
            self.data = bytearray()

        def write(self, s: bytes | bytearray) -> int:
            self.data += s
            if len(self.data) >= START_BYTES or _through(self.data, last) is not None:
                raise _EnoughError
            return len(s)

        def read(self, size: int | None = None) -> bytes:
            return bytes(self.data)

        def seek(self, offset: int, whence: int = 0) -> int:
            return 0

        def flush(self) -> None:
            pass

        def size(self) -> int:
            return len(self.data)

    class Factory(WriterFactory):
        def __init__(self) -> None:
            self.product = Start()

        def create(self, filename: str) -> Py7zIO:
            return self.product

    factory = Factory()
    try:
        with py7zr.SevenZipFile(path, "r") as archive:
            archive.extract(factory=factory)
    except _EnoughError:
        pass
    except OSError:  # the disk's: the file cannot be read now
        raise
    except Exception:  # py7zr's own: not a readable DSF
        return b""
    return bytes(factory.product.data)


def dsf_properties(path: Path) -> dict[str, str]:
    """The properties of a DSF (the PROP atom of its HEAD), empty when it cannot be read (a
    broken link, no right to read it: a start stopped there once, the review of 2026-11-13)."""
    try:
        data = _start(path, b"HEAD")
    except OSError:
        return {}
    if not data.startswith(DSF_MAGIC):
        return {}
    for atom, start, end in _atoms(data, 12, len(data)):
        if atom != b"HEAD":
            continue
        for inner, istart, iend in _atoms(data, start, end):
            if inner == b"PROP":
                words = data[istart:iend].split(b"\0")
                return {
                    words[i].decode("utf-8", "replace"): words[i + 1].decode("utf-8", "replace")
                    for i in range(0, len(words) - 1, 2)
                }
    return {}


def dsf_terrains(path: Path) -> list[str]:
    """The terrain files a DSF names (the TERT atom of its DEFN), as written (``terrain/...ter``,
    or one of X-Plane's library's, ``terrain_Water``); none for a file that is not a DSF. OSError
    when the file cannot be read, never taken for a DSF naming none: a list made of DSFs would be
    kept without that square's (``orthostudio.live.names._named_in``)."""
    data = _start(path, b"DEFN")
    if not data.startswith(DSF_MAGIC):
        return []
    for atom, start, end in _atoms(data, 12, len(data)):
        if atom != b"DEFN":
            continue
        for inner, istart, iend in _atoms(data, start, end):
            if inner == b"TERT":
                return [w.decode("utf-8", "replace") for w in data[istart:iend].split(b"\0") if w]
    return []
