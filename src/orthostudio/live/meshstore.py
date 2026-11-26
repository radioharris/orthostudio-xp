# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Live's mesh by square: what the host offers, what the disk holds, and the one way a square's
files come.

The host (``tools/live/host/squares.py`` in the bake repo) offers one file a square and kind:
``mesh`` (its DSF, the names of the terrain files its DSF names, the masks of its water and sea
terrains, ``water_transition.png``, its night grid), ``rivers`` (its river masks, soft banks only)
and ``overlay`` (its roads, forests and buildings). Its one entry, :data:`ENTRY`, named so for good,
gives the world, the oldest Live that reads it and each region's list; each list gives every
square's files with their path, size, SHA-256 and ``since``, the world since which the file is the
very same bytes.

On the disk a region is ``regions/z_osxp_<id>``, laid out as before, its terrain lists one a square
(``terrain-lists/<square>.txt``), and its marker (:data:`MARKER`) records the world each square's
files came from: ``{"world": ..., "squares": {"+48+003": {"mesh": "2026-11-18", ...}}}``. A file
on the disk is current when the list's ``since`` is not later than that world (:func:`due`): one
comparison for a flight, « Tout télécharger » and « Mettre à jour ».

Files are added any time and replaced only with X-Plane not running (:func:`fetch`,
:func:`settle`): a square not on the disk has its files unpacked at once, never over a file there
(a mask has one content in its region, the host checks it), its DSF last; a square on the disk whose
file the list changed since has the new file kept as it came, in :data:`NEXT`, and put in place at
Live's next start with X-Plane not running, the region's masks no square names any more then
taken away. A region a released Live installed from zips of 28 squares is turned into one of
these once, at such a start (:func:`convert`).
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import threading
import zipfile
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from orthostudio import __version__
from orthostudio.fsutil import atomic_write_text

from .aoregions import MARKER, regions_dir
from .evict import tiles_of
from .geo import dsf_rel_path, dsf_tile_of, parse_texture_name

ENTRY = "live.json"
"""Live's one entry on the host, named so for good: a new world or format changes its content,
never its name, so that no app has a list's name written in it again."""
FORMAT = 3  # after manifest.json (1) and manifest-2.json (2), which released Lives read
KINDS = ("mesh", "rivers", "overlay")
LISTS = ".lists"  # in Live's regions folder: the entry and the regions' lists read, kept
NEXT = ".next"  # in Live's regions folder: a square's new file, put in place at the next start
OLDEST = ""  # the world of a region laid without a dated zip: older than any, every square due
OVERLAYS = "y_osxp_overlays"  # Live's overlay store in its regions folder (osxpregions)
SPARE_BYTES = 2 * 10**9  # left free on the disk after a square's files
TERRAIN_LISTS = "terrain-lists"
SQUARE = re.compile(r"^[+-]\d{2}[+-]\d{3}$")
RELEASE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
USER_AGENT = f"OrthoStudio-XP-Live/{__version__}"
"""Every request of Live's carries its version, so that the host's logs tell versions apart."""

Log = Callable[[str], None]


class HostError(Exception):
    """Why the mesh could not come, in the pilot's words."""


@dataclass(frozen=True)
class File:
    """A file of the host: its path, size, SHA-256, the bytes it takes unpacked, and the world
    since which it is the very same bytes."""

    path: str
    size: int
    sha256: str
    unpacked: int
    since: str = ""


@dataclass(frozen=True)
class Host:
    """The host's entry: its world, the oldest Live that reads it, each region's list."""

    world: str
    min_live: str
    lists: dict[str, File]

    def too_old(self, version: str = __version__) -> bool:
        """Whether this Live is older than the host's format asks: it then downloads no mesh."""
        return _version(version) < _version(self.min_live)


def _version(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r"\d+", v)[:3])


def client(token: str = ""):
    """An HTTP client to the host: Live's version in every request, its token where it has one."""
    import httpx

    headers = {"User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.Client(timeout=httpx.Timeout(30.0, connect=15.0), headers=headers)


def _why(e: BaseException) -> str:
    import httpx

    if isinstance(e, httpx.HTTPStatusError):
        return f"the server answered HTTP {e.response.status_code}"
    if isinstance(e, httpx.HTTPError):
        return "the server could not be reached"
    if isinstance(e, OSError):
        return f"the disk refused it ({e.strerror or e})"
    return str(e) or type(e).__name__


def _get(c, url: str, expected: File | None = None) -> bytes:
    """A file of the host, whole: its size and SHA-256 checked when the list gives them."""
    r = c.get(url)
    r.raise_for_status()
    data = r.content
    if expected is not None and (
        len(data) != expected.size or hashlib.sha256(data).hexdigest() != expected.sha256
    ):
        raise HostError("a file came damaged (not the size or the fingerprint listed)")
    return data


def _kept(root: Path) -> Path:
    return regions_dir(root) / LISTS


def read_host(root: Path, c, url: str) -> Host:
    """The host's entry, read and kept; the copy kept when the host does not answer."""
    kept = _kept(root) / ENTRY
    try:
        data = _get(c, f"{url}/{ENTRY}")
        doc = json.loads(data)
        host = _host(doc)
        kept.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(kept, data.decode("utf-8"))
        return host
    except Exception as e:  # the host's answer, or none: the copy kept stands in
        try:
            return _host(json.loads(kept.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError):
            raise HostError(_why(e)) from e


def _host(doc: dict) -> Host:
    return Host(
        str(doc["world"]),
        str(doc["min_live"]),
        {region: File(**f) for region, f in doc["regions"].items()},
    )


def region_list(root: Path, host: Host, region: str, c, url: str) -> dict[str, dict[str, File]]:
    """A region's squares and their files, {square: {kind: File}}: read from the host once, kept
    under its SHA-256, so that a list of before is read again only when the entry names another."""
    listed = host.lists[region]
    kept = _kept(root) / f"{region}-{listed.sha256[:16]}.json"
    try:
        data = kept.read_bytes()
    except OSError:
        data = _get(c, f"{url}/{listed.path}", listed)
        kept.parent.mkdir(parents=True, exist_ok=True)
        tmp = kept.with_name(f".{kept.name}.{os.getpid()}.part")
        tmp.write_bytes(data)
        os.replace(tmp, kept)
        for old in kept.parent.glob(f"{region}-*.json"):
            if old != kept:
                old.unlink(missing_ok=True)
    doc = json.loads(data)
    return {
        square: {kind: File(**f) for kind, f in files.items()}
        for square, files in doc["squares"].items()
    }


# --- the disk -------------------------------------------------------------------------------------


def mesh_dir(root: Path, region: str) -> Path:
    return regions_dir(root) / f"z_osxp_{region}"


def read_marker(folder: Path) -> dict:
    try:
        doc = json.loads((folder / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def write_marker(folder: Path, doc: dict) -> None:
    atomic_write_text(folder / MARKER, json.dumps(doc), fsync=True)


def squares_of(folder: Path) -> dict[str, dict[str, str]]:
    """A region's squares and the world each of their files came from."""
    squares = read_marker(folder).get("squares")
    return squares if isinstance(squares, dict) else {}


def due(on_disk: Mapping[str, str], listed: Mapping[str, File], kinds: Iterable[str]) -> list[str]:
    """The kinds of a square to download: those wanted that the list has and the disk has not, or
    has from a world before the list's ``since``."""
    return [k for k in kinds if k in listed and on_disk.get(k, OLDEST) < listed[k].since]


_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock(folder: Path) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(str(folder), threading.Lock())


def _members(data: bytes) -> list[tuple[str, bytes]]:
    """A square's file's members, its DSF last (never a DSF without what it names)."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        out = [(i.filename, zf.read(i)) for i in zf.infolist() if not i.is_dir()]
    return sorted(out, key=lambda m: (m[0].endswith(".dsf"), m[0]))


def _place(dest: Path, members: list[tuple[str, bytes]], over: bool) -> None:
    """Members written into ``dest``, each beside its place and renamed onto it; one already there
    left (``over`` False: a file is added, never replaced, while X-Plane may read it). A name that
    would leave ``dest`` is refused."""
    root = dest.resolve()
    for name, data in members:
        path = (dest / name).resolve()
        if not path.is_relative_to(root):
            raise HostError(f"a file's name leaves its folder: {name}")
        if not over and path.exists():
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.part")
        try:
            tmp.write_bytes(data)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def _room(folder: Path, need: int) -> None:
    probe = folder
    while not probe.exists():
        probe = probe.parent
    if shutil.disk_usage(probe).free < need + SPARE_BYTES:
        raise HostError("the disk is full")


def next_file(root: Path, region: str, square: str, kind: str) -> Path:
    return regions_dir(root) / NEXT / region / f"{square}-{kind}.zip"


def fetch(
    root: Path,
    host: Host,
    region: str,
    square: str,
    listed: Mapping[str, File],
    kinds: Iterable[str],
    c,
    url: str,
) -> list[str]:
    """A square's due files downloaded (:func:`due`), each whole and checked: the kinds that came.
    A file the square has not yet is unpacked at once into its region (the overlay into Live's
    overlay store), adding only; a file it has from a world before is kept in :data:`NEXT` for
    the next start with X-Plane not running (:func:`settle`). The region's marker is written
    before the first file of a new region, and records each file once it is in place."""
    folder = mesh_dir(root, region)
    came = []
    with _lock(folder):
        marker = read_marker(folder)
        if not marker:
            folder.mkdir(parents=True, exist_ok=True)
            marker = {"world": host.world, "squares": {}}
            write_marker(folder, marker)
        on_disk = marker["squares"].get(square, {})
        for kind in due(on_disk, listed, kinds):
            f = listed[kind]
            _room(folder, f.unpacked)
            data = _get(c, f"{url}/{f.path}", f)
            if kind in on_disk:
                pending = next_file(root, region, square, kind)
                pending.parent.mkdir(parents=True, exist_ok=True)
                tmp = pending.with_name(f".{pending.name}.{os.getpid()}.part")
                tmp.write_bytes(data)
                os.replace(tmp, pending)
            else:
                dest = regions_dir(root) / OVERLAYS if kind == "overlay" else folder
                _place(dest, _members(data), over=False)
                marker["squares"].setdefault(square, {})[kind] = f.since
                write_marker(folder, marker)
            came.append(kind)
    return came


# --- at a start with X-Plane not running ----------------------------------------------------------


def settle(root: Path, log: Log = print) -> None:
    """Every region in today's form (:func:`convert`), and the new files kept in :data:`NEXT` put
    in place, the region's masks no square names then taken away (:func:`prune`). Only with
    X-Plane not running: files are replaced here."""
    regions = regions_dir(root)
    with contextlib.suppress(OSError):
        for folder in sorted(regions.glob("z_osxp_*")):
            if folder.is_dir():
                convert(folder, log)
    pending = regions / NEXT
    for region_dir in sorted(p for p in pending.glob("*") if p.is_dir()):
        folder = mesh_dir(root, region_dir.name)
        files = sorted(region_dir.glob("*.zip"))
        if not files:
            continue
        with _lock(folder):
            marker = read_marker(folder) or {"world": OLDEST, "squares": {}}
            for path in files:
                square, kind = path.stem.rsplit("-", 1)
                dest = regions / OVERLAYS if kind == "overlay" else folder
                _place(dest, _members(path.read_bytes()), over=True)
                since = _since_of(root, region_dir.name, square, kind)
                marker["squares"].setdefault(square, {})[kind] = since
                write_marker(folder, marker)
                path.unlink()
            prune(folder)
        log(f"  {region_dir.name}: {len(files)} squares' files of a newer world put in place")


def _since_of(root: Path, region: str, square: str, kind: str) -> str:
    """The ``since`` the kept list gives a square's file (OLDEST when no list says it)."""
    for kept in (_kept(root)).glob(f"{region}-*.json"):
        with contextlib.suppress(OSError, ValueError, KeyError):
            return json.loads(kept.read_text())["squares"][square][kind]["since"]
    return OLDEST


def _square_list(folder: Path, square: str) -> Path:
    return folder / TERRAIN_LISTS / f"{square}.txt"


def convert(folder: Path, log: Log = print) -> bool:
    """A region a released Live installed from zips of 28 squares turned, once, into one of
    squares: its pieces' terrain lists split by square (each name into the list of every square its
    texture lies on), its marker written (each square there at its zips' world, read from their
    dated folder, else :data:`OLDEST`), then the piece lists deleted. Cut anywhere, the next call
    finishes it: the square lists are written beside the piece lists first, the marker last but
    one. True when it did something."""
    marker = read_marker(folder)
    lists = folder / TERRAIN_LISTS
    pieces = [p for p in lists.glob("*.txt") if not SQUARE.match(p.stem)] if lists.is_dir() else []
    if "squares" in marker and not pieces:
        return False
    present = sorted(
        f"{lat:+03d}{lon:+04d}"
        for dsf in (folder / "Earth nav data").glob("*/*.dsf")
        if (tile := dsf_tile_of(dsf.name)) is not None
        for lat, lon in [tile]
    )
    if "squares" not in marker:
        by_square: dict[str, set[str]] = {}
        held = set(present)
        for piece in pieces:
            for name in piece.read_text(encoding="ascii").split():
                tex = parse_texture_name(name)
                if tex is None:
                    continue
                for lat, lon in tiles_of(tex):
                    key = f"{lat:+03d}{lon:+04d}"
                    if key in held:
                        by_square.setdefault(key, set()).add(name)
        for square, names in by_square.items():
            path = _square_list(folder, square)
            have = set(path.read_text(encoding="ascii").split()) if path.exists() else set()
            atomic_write_text(path, "\n".join(sorted(names | have)) + "\n")
        world = _zips_world(marker)
        rivers = (folder / "rivers" / "textures").is_dir()
        overlays = folder.parent / OVERLAYS
        squares = {}
        for square in present:
            files = {"mesh": world}
            if rivers:
                files["rivers"] = world
            lat, lon = int(square[:3]), int(square[3:])
            if (overlays / dsf_rel_path(lat, lon)).exists():
                files["overlay"] = world
            squares[square] = files
        write_marker(folder, {"world": world, "squares": squares, "converted": True})
        log(f"  {folder.name}: {len(present)} squares, now listed by square")
    for piece in pieces:
        piece.unlink(missing_ok=True)
    return True


def _zips_world(marker: Mapping) -> str:
    """The world of a region installed from zips: the dated folder of its zips' paths
    (``eur/2026-11-18/zips/...``); :data:`OLDEST` when they have none."""
    zips = marker.get("zips") or {}
    for path in zips:
        parts = str(path).split("/")
        if len(parts) > 2 and RELEASE.match(parts[1]):
            return parts[1]
    return OLDEST


def masks_of(ter: str) -> tuple[str, ...]:
    """Where the masks a terrain file names are: ``textures/`` for a water or sea terrain, and
    ``rivers/textures/`` too for a water one (``names._water_mask``); none for land."""
    m = re.match(r"^(\d+)_(\d+)_((?!ZL)[A-Za-z0-9]*?)(\d{2})(_[A-Za-z_]+)?\.ter$", ter)
    if m is None or not m[5]:
        return ()
    mask = f"{m[1]}_{m[2]}_ZL{m[4]}.png"
    if "_water" in m[5]:
        return (f"textures/{mask}", f"rivers/textures/{mask}")
    return (f"textures/{mask}",)


def prune(folder: Path) -> int:
    """The region's masks no square's terrain list names, taken away: what a square put in place
    again no longer needs. How many."""
    named: set[str] = set()
    with contextlib.suppress(OSError):
        for lst in (folder / TERRAIN_LISTS).glob("*.txt"):
            for name in lst.read_text(encoding="ascii").split():
                named.update(masks_of(name))
    gone = 0
    for sub in ("textures", "rivers/textures"):
        with contextlib.suppress(OSError):
            for path in (folder / sub).glob("*_ZL*.png"):
                if f"{sub}/{path.name}" not in named:
                    path.unlink(missing_ok=True)
                    gone += 1
    return gone
