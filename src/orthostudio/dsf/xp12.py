# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Elevation and bathymetry rasters copied from an X-Plane 12 Global Scenery DSF.

Port of ``extract_elevation_and_bathymetry_data`` (``O4_DSF_Utils.py:360-453``) with ``py7zr``
in memory instead of the ``7z`` binary. Also the one reader of a DSF's rasters
(:func:`read_rasters`, from a file by pieces :func:`read_dsf_rasters`, :meth:`Raster.values`,
:func:`raster_height`), used by Build's relief and by Live's X-Plane mesh and ground.
"""

from __future__ import annotations

import io
import lzma
import struct
from collections.abc import Generator, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from zlib import crc32

import numpy as np
import py7zr
from py7zr.io import Py7zIO, WriterFactory
from py7zr.properties import COMPRESSION_METHOD

from orthostudio.dsf.container import DsfFormatError, parse_atoms, parse_dsf, read_atoms, strings
from orthostudio.errors import OsxpError
from orthostudio.model import TileRef

__all__ = [
    "DEMO_AREAS",
    "SEVENZIP_MAGIC",
    "Raster",
    "Xp12Rasters",
    "clamp_bathymetry",
    "extract_xp12_rasters",
    "global_scenery_dsf",
    "raster_height",
    "rasters_from_dsf",
    "read_dsf_rasters",
    "read_global_scenery_dsf",
    "read_rasters",
]

SEVENZIP_MAGIC = b"7z\xbc\xaf\x27\x1c"
LARGE_SUBATOM = 100
"""A DEMS sub-atom longer than this is raster data, not a ``DEMI`` info (``:428``)."""
EXPECTED_NAMES = ("elevation", "sea_level")
DEMO_AREAS = "X-Plane 12 Demo Areas"
"""The folder X-Plane 12's installer puts beside ``X-Plane 12 Global Scenery`` for the areas of its
demo, and the only one with some of their tiles even when every part of the world is installed:
Maui to Kauai, the coast of Oregon and Washington, south-east Alaska (``+20-160`` of the Global
Scenery is an empty folder). X-Plane draws both as its own scenery; a user who had installed them
all read that Hawaii's was not (2026-09-22)."""


@dataclass(frozen=True)
class Xp12Rasters:
    """Payloads of the ``DEFN/DEMN`` and ``DEMS`` atoms to copy into the ortho DSF."""

    demn: bytes
    dems: bytes


class _MemoryFile(Py7zIO):
    def __init__(self) -> None:
        self.buffer = io.BytesIO()

    def write(self, s: bytes | bytearray) -> int:
        return self.buffer.write(s)

    def read(self, size: int | None = None) -> bytes:
        return self.buffer.read(size)

    def seek(self, offset: int, whence: int = 0) -> int:
        return self.buffer.seek(offset, whence)

    def flush(self) -> None:
        self.buffer.flush()

    def size(self) -> int:
        return len(self.buffer.getbuffer())


class _MemoryFactory(WriterFactory):
    def __init__(self) -> None:
        self.files: dict[str, _MemoryFile] = {}

    def create(self, filename: str) -> Py7zIO:
        f = _MemoryFile()
        self.files[filename] = f
        return f


def global_scenery_dsf(global_scenery_dir: Path, tile: TileRef) -> Path:
    """``<dir>/Earth nav data/<10x10>/<tile>.dsf`` (``:363-367``), else the same file in the
    ``DEMO_AREAS`` folder beside ``<dir>`` when only that one has it; the first when neither
    does, the file the messages name."""
    path = Path(global_scenery_dir) / tile.dsf_relpath
    if not path.is_file():
        demo = Path(global_scenery_dir).parent / DEMO_AREAS / tile.dsf_relpath
        if demo.is_file():
            return demo
    return path


def read_global_scenery_dsf(path: Path, tile: TileRef) -> bytes:
    """The bytes of a Global Scenery DSF file, decompressed in memory when it is a 7z archive,
    which holds one file.

    Raises ``DSF_GLOBAL_SCENERY_MISSING``, ``DSF_GLOBAL_SCENERY_COPY_FAILED`` or
    ``DSF_SOURCE_DECOMPRESS_FAILED``; ``tile`` only names the error context.
    """
    path = Path(path)
    if not path.is_file():
        raise OsxpError(
            "DSF_GLOBAL_SCENERY_MISSING", context={"tile": tile.name, "path": str(path)}
        )
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise OsxpError(
            "DSF_GLOBAL_SCENERY_COPY_FAILED",
            context={"tile": tile.name, "path": str(path), "reason": str(exc)},
        ) from exc
    if not raw.startswith(SEVENZIP_MAGIC):
        return raw
    factory = _MemoryFactory()
    try:
        with py7zr.SevenZipFile(io.BytesIO(raw), "r") as archive:
            archive.extractall(factory=factory)
    except Exception as exc:  # py7zr raises many types (Bad7zFile, lzma errors, ...)
        raise OsxpError(
            "DSF_SOURCE_DECOMPRESS_FAILED",
            context={"tile": tile.name, "path": str(path), "reason": str(exc)},
        ) from exc
    members = [f for f in factory.files.values() if f.size() > 0]
    if len(members) != 1:  # the archive's one file is the DSF: any other count is refused
        why = f"{len(members)} files in the archive, expected 1" if members else "empty archive"
        raise OsxpError(
            "DSF_SOURCE_DECOMPRESS_FAILED",
            context={"tile": tile.name, "path": str(path), "reason": why},
        )
    return members[0].buffer.getvalue()


PIECE = 1 << 16
"""Bytes a DSF is read and unpacked by (:func:`read_dsf_rasters`): a whole DSF is never in memory
at once."""


def read_dsf_rasters(path: Path, tile: TileRef) -> dict[str, Raster]:
    """The rasters of the DSF file at ``path`` (:func:`read_rasters`), plain or 7z, read by pieces
    (:data:`PIECE`) keeping its ``DEFN`` and ``DEMS`` atoms alone.

    Raises ``DSF_GLOBAL_SCENERY_MISSING``, ``DSF_GLOBAL_SCENERY_COPY_FAILED`` or
    ``DSF_SOURCE_DECOMPRESS_FAILED``, ``DsfFormatError`` where it is not a DSF with them.
    """
    size, pieces = _dsf_pieces(Path(path), tile)
    try:
        atoms = read_atoms(pieces, size, ("DEFN", "DEMS"))
    finally:
        pieces.close()
    defn, dems = bytes(atoms.get("DEFN", b"")), atoms.get("DEMS")
    demn = next((a for a in parse_atoms(defn, 0, len(defn), 1) if a.name == "DEMN"), None)
    if demn is None or dems is None:
        raise DsfFormatError("no DEMN or DEMS atom")
    return read_rasters(demn.payload(defn), cast(bytes, dems))  # read as bytes, not copied


def _failed(code: str, context: dict[str, str], exc: BaseException) -> OsxpError:
    """The error ``code`` for ``context``, ``exc`` its reason."""
    return OsxpError(code, context={**context, "reason": str(exc)})


def _dsf_pieces(path: Path, tile: TileRef) -> tuple[int, Generator[bytes, None, None]]:
    """The size of the DSF file at ``path`` and its bytes by pieces: a plain file's as they are, a
    7z archive's of one file in one LZMA stream unpacked (:func:`_unpacked`), any other archive's
    at once (:func:`read_global_scenery_dsf`). Raises as :func:`read_dsf_rasters` does."""
    context = {"tile": tile.name, "path": str(path)}
    if not path.is_file():
        raise OsxpError("DSF_GLOBAL_SCENERY_MISSING", context=context)
    try:
        with path.open("rb") as f:
            plain = f.read(len(SEVENZIP_MAGIC)) != SEVENZIP_MAGIC
        size = path.stat().st_size
        if plain:
            return size, _read(path, size, context)
        with py7zr.SevenZipFile(path, "r") as archive:
            stream = _one_lzma_stream(archive)
        if stream is not None:
            return stream[3], _unpacked(path, *stream, context)
    except OSError as exc:
        raise _failed("DSF_GLOBAL_SCENERY_COPY_FAILED", context, exc) from exc
    except Exception as exc:  # py7zr raises many types (Bad7zFile, ...)
        raise _failed("DSF_SOURCE_DECOMPRESS_FAILED", context, exc) from exc
    data = read_global_scenery_dsf(path, tile)  # any other archive, never seen in a DSF: at once
    return len(data), (piece for piece in (data,))


def _one_lzma_stream(archive: py7zr.SevenZipFile) -> tuple[int, int, bytes, int, int | None] | None:
    """Where the one file of a 7z ``archive`` held in one LZMA stream lies: the stream's start and
    size, its coder's properties, the file's size and CRC-32; None for any other archive, or one
    whose header py7zr does not give as expected."""
    try:
        files = [f for f in archive.list() if not f.is_directory and f.uncompressed]
        streams = archive.header.main_streams
        folders = streams.unpackinfo.folders if streams is not None else []
        coders = folders[0].coders if len(files) == len(folders) == 1 else []
        if len(coders) != 1 or coders[0]["method"] != COMPRESSION_METHOD.LZMA:
            return None
        properties = coders[0]["properties"]
        if not isinstance(properties, bytes) or len(properties) != 5:
            return None
        start = archive.afterheader + streams.packinfo.packpos
        return (
            start,
            streams.packinfo.packsizes[0],
            properties,
            files[0].uncompressed,
            files[0].crc32,
        )
    except (AttributeError, IndexError, KeyError, TypeError):
        return None


def _read(path: Path, size: int, context: dict[str, str]) -> Generator[bytes, None, None]:
    """The ``size`` bytes of the plain file at ``path``, :data:`PIECE` at a time."""
    try:
        with path.open("rb") as f:
            while size:
                piece = f.read(min(PIECE, size))
                if not piece:
                    raise OSError(f"cut short, {size} bytes missing")
                size -= len(piece)
                yield piece
    except OSError as exc:
        raise _failed("DSF_GLOBAL_SCENERY_COPY_FAILED", context, exc) from exc


def _unpacked(
    path: Path,
    start: int,
    packed: int,
    properties: bytes,
    size: int,
    crc: int | None,
    context: dict[str, str],
) -> Generator[bytes, None, None]:
    """What the raw LZMA stream of ``packed`` bytes at ``start`` in the 7z archive at ``path``
    unpacks to, its one file of ``size`` bytes, :data:`PIECE` at a time, its input taken only as
    the decoder asks for it; the file's CRC-32 ``crc`` checked as its last piece comes out.
    ``properties``: the coder's, lc, lp and pb in their first byte, then the dictionary's size."""
    try:
        first = properties[0]
        lzma1 = {"id": lzma.FILTER_LZMA1, "dict_size": int.from_bytes(properties[1:5], "little")}
        lzma1 |= {"lc": first % 9, "lp": first // 9 % 5, "pb": first // 45}
        decoder = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[lzma1])
        digest = 0
        with path.open("rb") as f:
            f.seek(start)
            while size:
                data = b""
                if decoder.needs_input:
                    data = f.read(min(PIECE, packed))
                    if not data:
                        raise EOFError(f"cut short, {size} bytes missing")
                    packed -= len(data)
                piece = decoder.decompress(data, max_length=min(PIECE, size))
                size -= len(piece)
                digest = crc32(piece, digest)
                if not size and crc is not None and digest != crc:
                    raise EOFError(f"checksum {digest:#010x}, not {crc:#010x}")
                yield piece
    except OSError as exc:
        raise _failed("DSF_GLOBAL_SCENERY_COPY_FAILED", context, exc) from exc
    except (EOFError, IndexError, ValueError, lzma.LZMAError) as exc:
        raise _failed("DSF_SOURCE_DECOMPRESS_FAILED", context, exc) from exc


_DEM_INFO = struct.Struct("<BBHIIff")
"""A ``DEMI`` atom: version, bytes per post, flags, width, height, scale, offset."""

_DTYPES: dict[tuple[int, int], str] = {
    (0, 4): "<f4",
    (1, 1): "i1",
    (1, 2): "<i2",
    (1, 4): "<i4",
    (2, 1): "u1",
    (2, 2): "<u2",
    (2, 4): "<u4",
}
"""``(DEMI flags & 3, bytes per post)`` -> numpy dtype (0 float, 1 signed, 2 unsigned)."""


@dataclass(frozen=True)
class Raster:
    """One raster of a DSF's ``DEMS`` (:func:`read_rasters`): what its ``DEMI`` says, bytes per
    post, flags, size, scale and offset, and its ``DEMD``'s bytes, row 0 along the square's south
    edge, read by :meth:`values`."""

    bpp: int
    flags: int
    width: int
    height: int
    scale: float = 1.0
    offset: float = 0.0
    data: bytes = b""

    @property
    def post(self) -> bool:
        """Whether its values lie on the posts, the square's edges included (post-centric, flag
        4), else at the centres of cells (area-centric)."""
        return bool(self.flags & 4)

    @property
    def int16(self) -> bool:
        return self.bpp == 2 and self.flags & 3 == 1

    def values(self) -> np.ndarray:
        """Its values, ``offset + scale * raw`` (float64, ``height`` x ``width``), NaN at a hole:
        an integer raster's most negative value. Raises ``DsfFormatError`` for a type or a size
        its bytes do not have."""
        dtype = _DTYPES.get((self.flags & 3, self.bpp))
        if dtype is None:
            raise DsfFormatError(f"a raster of flags {self.flags:#x}, {self.bpp} bytes a post")
        if len(self.data) != self.width * self.height * self.bpp:
            raise DsfFormatError(
                f"a raster of {len(self.data)} bytes for {self.width}x{self.height}"
            )
        raw = np.frombuffer(self.data, dtype=dtype).reshape(self.height, self.width)
        out = raw.astype(np.float64)
        out *= self.scale  # in place: one array, not three
        out += self.offset
        if raw.dtype.kind == "i":
            out[raw == np.iinfo(raw.dtype).min] = np.nan
        return out


def clamp_bathymetry(dems: bytes) -> bytes:
    """Copy of a ``DEMS`` payload with the second large raster clamped to ``elevation - 2``.

    ``O4_DSF_Utils.py:418-441``: sub-atoms longer than 100 bytes are counted; the first is
    the elevation, the second the bathymetry, ``int16`` little-endian. Ortho4XP takes them post by
    post, which holds when both have the same size, as every Global Scenery DSF of X-Plane 12.4.4
    has (1201 x 1201, the 18,197 of the owner's). A user's +32+012 had its bathymetry at 256 x 256
    by cell, without X-Plane 12's season and sound rasters: every square of his stopped there,
    and Ortho4XP would have too (issue 17, 2026-10-23). Each bathymetry value is then clamped by
    the elevation at its own place (:func:`_clamped`), and the raster keeps its size.
    """
    out = bytearray()
    large, elev = 0, b""
    info: Raster | None = None
    elev_info: Raster | None = None
    for header, body in _sub_atoms(dems):
        if header[:4][::-1] == b"DEMI" and len(body) >= _DEM_INFO.size:
            info = _demi(body)
        if len(header) + len(body) > LARGE_SUBATOM:
            large += 1
            if large == 1:
                elev, elev_info = body, info
            elif large == 2:
                body = _clamped(np.frombuffer(body, dtype="<i2"), elev, elev_info, info)
        out += header + body
    return bytes(out)


def _sub_atoms(dems: bytes) -> Iterator[tuple[bytes, bytes]]:
    """The sub-atoms of a ``DEMS`` payload: (header, body) each, a ``DEMI`` then its ``DEMD``."""
    pos = 0
    while pos < len(dems):
        if pos + 8 > len(dems):
            raise DsfFormatError(f"dangling {len(dems) - pos} bytes in DEMS")
        header = dems[pos : pos + 8]
        (size,) = struct.unpack_from("<I", header, 4)
        if size < 8 or pos + size > len(dems):
            raise DsfFormatError(f"DEMS sub-atom at {pos} has size {size}")
        yield header, dems[pos + 8 : pos + size]
        pos += size


def _demi(body: bytes, data: bytes = b"") -> Raster:
    """The raster a ``DEMI`` atom's ``body`` says, its ``DEMD``'s ``data`` with it."""
    _version, bpp, flags, width, height, scale, offset = _DEM_INFO.unpack_from(body)
    return Raster(bpp, flags, width, height, scale, offset, data)


def read_rasters(demn: bytes, dems: bytes) -> dict[str, Raster]:
    """The rasters of a DSF by the names its ``DEMN`` gives them, from its ``DEMN`` and ``DEMS``
    payloads: each ``DEMI`` with its ``DEMD``, in their order, which is the names'. A name past the
    last raster has none. Raises ``DsfFormatError`` where the atoms do not pair up with the
    names."""
    names = strings(demn)
    infos: list[bytes] = []
    datas: list[bytes] = []
    for header, body in _sub_atoms(dems):
        kind = header[:4][::-1]
        if kind == b"DEMI":
            if len(body) < _DEM_INFO.size:
                raise DsfFormatError(f"a DEMI of {len(body)} bytes, not {_DEM_INFO.size}")
            infos.append(body)
        elif kind == b"DEMD":
            datas.append(body)
    if len(infos) != len(datas) or len(names) < len(infos):
        raise DsfFormatError(
            f"{len(names)} raster names, {len(infos)} DEMI and {len(datas)} DEMD atoms"
        )
    return {name: _demi(i, d) for name, i, d in zip(names, infos, datas, strict=False)}


def raster_height(raster: Raster, tile: TileRef, lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    """The ground's height at (``lat``, ``lon``) in ``tile`` from its elevation raster, where a
    DSF's point says « height from the raster » (-32768): bilinear between the four values round
    it, each placed by the raster's centring; NaN where one of them is a hole
    (:meth:`Raster.values`). The one place that reads a height under a point."""
    v = raster.values()
    h, w = v.shape
    cols = _index(np.asarray(lon, dtype=np.float64) - tile.lon, w, raster.post)
    rows = _index(np.asarray(lat, dtype=np.float64) - tile.lat, h, raster.post)
    c0 = np.minimum(np.floor(cols).astype(np.int64), max(w - 2, 0))
    r0 = np.minimum(np.floor(rows).astype(np.int64), max(h - 2, 0))
    c1, r1 = np.minimum(c0 + 1, w - 1), np.minimum(r0 + 1, h - 1)
    fc, fr = cols - c0, rows - r0
    south = v[r0, c0] * (1 - fc) + v[r0, c1] * fc
    north = v[r1, c0] * (1 - fc) + v[r1, c1] * fc
    return south * (1 - fr) + north * fr


def _index(where: np.ndarray, n: int, post: bool) -> np.ndarray:
    """Where a place ``where`` across the square (0 to 1) falls among ``n`` values along one side,
    as a fractional index, clipped to them: a post-centric raster lies on the square's edges, an
    area-centric one at the centres of its cells."""
    index = where * (n - 1) if post else where * n - 0.5
    return np.clip(index, 0.0, n - 1.0)


def _clamped(bathy: np.ndarray, elev: bytes, e: Raster | None, b: Raster | None) -> bytes:
    """``bathy`` clamped to the elevation minus 2 m at the place of each of its values.

    Rasters of one size are taken post by post, as Ortho4XP takes them: the same bytes as it
    gives. Of two sizes, the elevation is read at each bathymetry value's place, between its four
    nearest posts, each raster placed by its own centring. A raster that cannot be placed (no
    ``DEMI``, not 16-bit integers, a size its data does not have) is left as X-Plane wrote it,
    which X-Plane draws on its own scenery."""
    heights = np.frombuffer(elev, dtype="<i2")
    if len(heights) == len(bathy):
        return np.minimum(bathy, heights - np.int16(2)).astype("<i2").tobytes()
    if (
        e is None
        or b is None
        or not (e.int16 and b.int16)
        or e.width * e.height != len(heights)
        or b.width * b.height != len(bathy)
        or min(e.width, e.height) < 2
    ):
        return bathy.astype("<i2").tobytes()
    grid = heights.reshape(e.height, e.width).astype(np.float64)
    cols = _place(b.width, b.post, e.width, e.post)
    rows = _place(b.height, b.post, e.height, e.post)
    c0 = np.minimum(np.floor(cols).astype(np.int64), e.width - 2)
    r0 = np.minimum(np.floor(rows).astype(np.int64), e.height - 2)
    fc = (cols - c0)[None, :]
    fr = (rows - r0)[:, None]
    g00 = grid[np.ix_(r0, c0)]
    g01 = grid[np.ix_(r0, c0 + 1)]
    g10 = grid[np.ix_(r0 + 1, c0)]
    g11 = grid[np.ix_(r0 + 1, c0 + 1)]
    ground = (g00 * (1 - fc) + g01 * fc) * (1 - fr) + (g10 * (1 - fc) + g11 * fc) * fr
    safe = np.floor(ground) - 2
    clamped = np.minimum(bathy.reshape(b.height, b.width).astype(np.float64), safe)
    return clamped.astype("<i2").tobytes()


def _place(n: int, post: bool, m: int, m_post: bool) -> np.ndarray:
    """Where each of ``n`` values along one side of the tile falls among ``m`` others, as a
    fractional index, clipped to them: a post-centric raster lies on the tile's edges, an
    area-centric one at the centres of its cells."""
    k = np.arange(n, dtype=np.float64)
    where = k / (n - 1) if post and n > 1 else (k + 0.5) / n
    return _index(where, m, m_post)


def rasters_from_dsf(data: bytes, *, tile: TileRef | None = None) -> Xp12Rasters:
    """The ``DEMN`` and clamped ``DEMS`` payloads of an in-memory Global Scenery DSF."""
    context = {"tile": tile.name if tile else "?"}
    try:
        dsf = parse_dsf(data)
    except DsfFormatError as exc:
        raise OsxpError("DSF_SOURCE_CORRUPTED", context={**context, "reason": str(exc)}) from exc
    demn = dsf.find("DEFN/DEMN")
    dems = dsf.find("DEMS")
    if demn is None or dems is None:
        raise OsxpError(
            "DSF_SOURCE_CORRUPTED", context={**context, "reason": "no DEMN or DEMS atom"}
        )
    names = demn.payload(data).split(b"\0")
    if tuple(n.decode("ascii", "replace") for n in names[:2]) != EXPECTED_NAMES:
        raise OsxpError(
            "DSF_SOURCE_CORRUPTED",
            context={**context, "reason": f"rasters are {names[:2]!r}, not elevation/sea_level"},
        )
    try:
        clamped = clamp_bathymetry(dems.payload(data))
    except DsfFormatError as exc:
        raise OsxpError("DSF_SOURCE_CORRUPTED", context={**context, "reason": str(exc)}) from exc
    return Xp12Rasters(demn=demn.payload(data), dems=clamped)


def extract_xp12_rasters(global_scenery_dir: Path, tile: TileRef) -> Xp12Rasters:
    """``extract_elevation_and_bathymetry_data`` (``:360-453``) for ``tile``.

    Raises ``DSF_GLOBAL_SCENERY_MISSING``, ``DSF_GLOBAL_SCENERY_COPY_FAILED``,
    ``DSF_SOURCE_DECOMPRESS_FAILED`` or ``DSF_SOURCE_CORRUPTED``.
    """
    path = global_scenery_dsf(global_scenery_dir, tile)
    return rasters_from_dsf(read_global_scenery_dsf(path, tile), tile=tile)
