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
import dataclasses
import functools
import hashlib
import io
import json
import os
import re
import shutil
import threading
import time
import zipfile
import zlib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from orthostudio import __version__
from orthostudio.fsutil import atomic_write_text

from .aoregions import MARKER, regions_dir
from .evict import tiles_of
from .filesystem import replace
from .geo import dsf_rel_path, dsf_tile_of, parse_texture_name

ENTRY = "live.json"
"""Live's one entry on the host, named so for good: a new world or format changes its content,
never its name, so that no app has a list's name written in it again."""
FORMAT = 3  # after manifest.json (1) and manifest-2.json (2), which released Lives read
KINDS = ("mesh", "rivers", "overlay")
LISTS = ".lists"  # in Live's regions folder: the entry and the regions' lists read, kept
NEXT = ".next"  # in Live's regions folder: a square's new file, put in place at the next start
OLDEST = ""  # the world of a region laid without a dated zip: older than any, every square due
OVERLAYS = "y_osxp_overlays"  # Live's overlay store in its regions folder
SPARE_BYTES = 2 * 10**9  # left free on the disk after a square's files
TERRAIN_LISTS = "terrain-lists"
SQUARE = re.compile(r"^[+-]\d{2}[+-]\d{3}$")
RELEASE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
USER_AGENT = f"OrthoStudio-XP-Live/{__version__}"
"""Every request of Live's carries its version, so that the host's logs tell versions apart."""

Log = Callable[[str], None]


class HostError(Exception):
    """Why the mesh could not come, in the pilot's words."""


class DamagedError(HostError):
    """A file that came whole but not as listed: of another size or fingerprint, or naming a file
    outside its folder (:func:`failure`: that file's own)."""


class DiskFullError(HostError):
    """The disk keeping less than :data:`SPARE_BYTES` free after a square's files
    (:func:`failure`: every download's, no question to the host)."""


class ListError(HostError):
    """A region's list that does not read: missing on the host, damaged, or not a list: its own
    fault, as a square's file's (:func:`failure`), its whole region waiting as one
    (``meshfetch.MeshFetcher``)."""


TOO_OLD = (
    "this version of Live no longer reads the server's mesh: update OrthoStudio XP to download it"
)
"""What a Live older than the host's ``min_live`` says (:meth:`Host.too_old`): it downloads no
mesh, and what is on its disk flies."""
UNREAD = "its region is read by square at Live's next start with X-Plane not running"
"""Why nothing comes into a region a released Live installed before :func:`convert` turned it into
squares: a square's list beside its pieces' would be deleted with them."""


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


def why(e: BaseException) -> str:
    """Why a file of the host did not come, in the pilot's words, the host's address never in it
    (the notice, the window and the logs say it): the server's answer, the server out of reach,
    the disk refusing, Live's own words, or else an answer that does not read."""
    import httpx

    if isinstance(e, httpx.HTTPStatusError):
        return f"the server answered HTTP {e.response.status_code}"
    if isinstance(e, httpx.HTTPError):
        return "the server could not be reached"
    if isinstance(e, OSError):
        return f"the disk refused it ({e.strerror or e})"
    if isinstance(e, HostError):
        return str(e)
    return "the server's answer did not read: try again later"


FILE, HOST, DISK, STOP = "file", "host", "disk", "stop"
"""The classes of a failed file of the host (:func:`failure`)."""


def failure(e: BaseException) -> str:
    """The one classification of a failed file of the host, which the flight's downloads
    (``meshfetch``) and a region's (:class:`Download`) both read. :data:`FILE`, that file's own:
    missing on the host (404, or another answer of the 400s but those below), come whole but not
    as listed (:class:`DamagedError`, a zip that does not read), or a region's list that does not
    read (:class:`ListError`). :data:`HOST`, the host failing a moment for every file: no
    connection, a time out, a transfer cut, 429, 5xx; waited out. :data:`DISK`, our side: the disk
    full (:class:`DiskFullError`) or refusing (any system error, read-only, no rights, failing).
    :data:`STOP`, what waiting does not mend: Live's key refused (401, 403), Live's own words."""
    import httpx

    if isinstance(e, (DiskFullError, OSError)):
        return DISK
    if isinstance(e, httpx.HTTPStatusError):
        code = e.response.status_code
        if code in (401, 403):
            return STOP
        return HOST if code == 429 or code >= 500 else FILE
    if isinstance(e, httpx.TransportError):
        return HOST
    if isinstance(e, (DamagedError, ListError, zipfile.BadZipFile, zlib.error, EOFError)):
        return FILE
    return STOP


def answers(c, url: str) -> bool:
    """Whether the host answers: its entry (:data:`ENTRY`), its smallest file, read whole with
    Live's client and key. What tells a file's failure from the host's (``meshfetch``)."""
    try:
        _get(c, f"{url}/{ENTRY}")
    except Exception:
        return False
    return True


def _get(c, url: str, expected: File | None = None) -> bytes:
    """A file of the host, whole: its size and SHA-256 checked when the list gives them."""
    r = c.get(url)
    r.raise_for_status()
    data = r.content
    if expected is not None and (
        len(data) != expected.size or hashlib.sha256(data).hexdigest() != expected.sha256
    ):
        raise DamagedError("a file came damaged (not the size or the fingerprint listed)")
    return data


def _kept(root: Path) -> Path:
    return regions_dir(root) / LISTS


def _write_whole(path: Path, data: bytes) -> None:
    """``data`` beside ``path``, then renamed onto it (:func:`filesystem.replace`, which Windows
    may refuse a moment while another program holds the file): the file there before, or this one
    whole, never a part."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.part")
    try:
        tmp.write_bytes(data)
        replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def wanted_kinds(overlays: bool, rivers: bool) -> tuple[str, ...]:
    """The kinds of a square's files Live takes: its mesh, its overlay with Live's overlays, its
    river masks with soft banks."""
    return ("mesh",) + (("overlay",) if overlays else ()) + (("rivers",) if rivers else ())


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
            raise HostError(why(e)) from e


def kept_host(root: Path) -> Host | None:
    """The host's entry as last read and kept (:func:`read_host`), never asking the host: what
    the window and a start's sources read. None where none was ever read."""
    try:
        return _host(json.loads((_kept(root) / ENTRY).read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _host(doc: dict) -> Host:
    """The entry as a Live reads it: ``min_live`` first, so that a Live too old for the rest of it
    still says so; fields it does not know left aside (:func:`_file`)."""
    min_live = str(doc["min_live"])
    if _version(__version__) < _version(min_live):
        return Host(str(doc.get("world", "")), min_live, {})
    lists = {region: _file(f) for region, f in doc["regions"].items()}
    return Host(str(doc["world"]), min_live, lists)


def _file(f: Mapping) -> File:
    """A file of the host from its entry, the fields this Live knows alone: one a newer host adds
    is left aside, never the whole list refused."""
    return File(**{k: f[k] for k in _FIELDS if k in f})


_FIELDS = tuple(field.name for field in dataclasses.fields(File))


def region_list(root: Path, host: Host, region: str, c, url: str) -> dict[str, dict[str, File]]:
    """A region's squares and their files, {square: {kind: File}}: read from the host once, kept
    under its SHA-256 (:func:`kept_list`), so that a list of before is read again only when the
    entry names another."""
    import httpx

    found = kept_list(root, host, region)
    if found is not None:
        return found
    listed = host.lists[region]
    try:
        data = _get(c, f"{url}/{listed.path}", listed)
        squares = _squares(data)
    except Exception as e:  # its own fault is its region's, never one square's
        if failure(e) == FILE or not isinstance(e, httpx.HTTPError):
            raise ListError(f"the list of region {region} did not read ({why(e)})") from e
        raise
    kept = _kept_list_file(root, host, region)
    _write_whole(kept, data)
    for old in kept.parent.glob(f"{region}-*.json"):
        if old != kept:
            old.unlink(missing_ok=True)
    return squares


def kept_list(root: Path, host: Host, region: str) -> dict[str, dict[str, File]] | None:
    """A region's list as the host's entry names it, from the copy kept, never asking the host:
    None where none is kept (:func:`_read_kept`)."""
    read = _read_kept(_kept_list_file(root, host, region))
    return None if read is None else read[0]


def offered(folder: Path) -> frozenset[tuple[int, int]]:
    """The squares a region of Live's own mesh (``regions/z_osxp_<id>``) gives the pack, on the
    disk or still to come: those its list offers, as last read and kept (:func:`kept_list`); none
    where no list was ever read, for a Live too old for the host, and for any other folder (a kept
    old mesh, AutoOrtho's, another tool's). Live's mesh owns them (``region.owners``)."""
    if not folder.name.startswith("z_osxp_"):
        return frozenset()
    root, region = folder.parent.parent, folder.name.removeprefix("z_osxp_")
    host = kept_host(root)
    if host is None or region not in host.lists:
        return frozenset()
    read = _read_kept(_kept_list_file(root, host, region))
    return frozenset() if read is None else read[1]


def _read_kept(path: Path) -> tuple[dict[str, dict[str, File]], frozenset] | None:
    """A kept list and the squares whose mesh it offers, read once a file (:data:`_READ`): the
    start, the fetcher, the window and the owner of each square read the same lists."""
    try:
        st = os.stat(path)
        stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
        read = _READ.get(str(path))
        if read is None or read[0] != stamp:
            listed = _squares(path.read_bytes())
            squares = frozenset(
                (int(sq[:3]), int(sq[3:])) for sq, f in listed.items() if "mesh" in f
            )
            read = _READ[str(path)] = (stamp, listed, squares)
        return read[1], read[2]
    except (OSError, ValueError, KeyError, TypeError):
        return None


_READ: dict[str, tuple] = {}  # each kept list read: its stamp, its squares' files, its squares


def _kept_list_file(root: Path, host: Host, region: str) -> Path:
    return _kept(root) / f"{region}-{host.lists[region].sha256[:16]}.json"


def _squares(data: bytes) -> dict[str, dict[str, File]]:
    doc = json.loads(data)
    return {
        square: {kind: _file(f) for kind, f in files.items()}
        for square, files in doc["squares"].items()
    }


# --- the disk -------------------------------------------------------------------------------------


def mesh_dir(root: Path, region: str) -> Path:
    return regions_dir(root) / f"z_osxp_{region}"


def read_json(path: Path) -> dict:
    """A record of Live's (a region's marker, a stage's record), {} where it is none."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def write_json(path: Path, doc: dict) -> None:
    """A record written whole, flushed to the disk before it takes its name: a power cut leaves
    the one of before or this one."""
    atomic_write_text(path, json.dumps(doc), fsync=True)


def read_marker(folder: Path) -> dict:
    return read_json(folder / MARKER)


def write_marker(folder: Path, doc: dict) -> None:
    write_json(folder / MARKER, doc)


def unread(marker: Mapping) -> bool:
    """Whether a region's marker is a released Live's, not read by square yet (:func:`convert`, at
    Live's next start with X-Plane not running): nothing comes into it until then (:data:`UNREAD`).
    No marker: a region not on the disk yet, which squares come into."""
    return bool(marker) and not isinstance(marker.get("squares"), dict)


def squares_of(folder: Path) -> dict[str, dict[str, str]]:
    """A region's squares and the world each of their files came from."""
    squares = read_marker(folder).get("squares")
    return squares if isinstance(squares, dict) else {}


def known(marker: Mapping, square: str) -> dict[str, str]:
    """The world of each file of ``square`` the disk has, or keeps for the next start
    (``waiting``): what :func:`due` compares, so that a file kept is not downloaded again."""
    squares, waiting = marker.get("squares") or {}, marker.get("waiting") or {}
    return {**squares.get(square, {}), **waiting.get(square, {})}


def due(on_disk: Mapping[str, str], listed: Mapping[str, File], kinds: Iterable[str]) -> list[str]:
    """The kinds of a square to download: those wanted that the list has and the disk has not, or
    has from a world before the list's ``since``."""
    return [k for k in kinds if k in listed and on_disk.get(k, OLDEST) < listed[k].since]


def size_of(folder: Path, listed: Mapping[str, Mapping[str, File]]) -> int:
    """The bytes a region's squares take unpacked, as its list gives them, for those on the disk:
    no folder of thousands of files counted at each look."""
    return sum(
        listed[square][kind].unpacked
        for square, kinds in squares_of(folder).items()
        if square in listed
        for kind in kinds
        if kind in listed[square]
    )


_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock(folder: Path) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(str(folder), threading.Lock())


def unpack(data: bytes, dest: Path, over: bool) -> int:
    """A zip's files written into ``dest``, each whole (:func:`_write_whole`), the DSF last (never
    a DSF without what it names), each member's CRC checked as it is read; one already there left
    unless ``over`` (a file is added, never replaced, while X-Plane may read it). A name that would
    leave ``dest`` is refused. How many were written."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        members = [(i.filename, zf.read(i)) for i in zf.infolist() if not i.is_dir()]
    root, done = dest.resolve(), 0
    for name, body in sorted(members, key=lambda m: (m[0].endswith(".dsf"), m[0])):
        path = (dest / name).resolve()
        if not path.is_relative_to(root):
            raise DamagedError(f"a file's name leaves its folder: {name}")
        if not over and path.exists():
            continue
        _write_whole(path, body)
        done += 1
    return done


def _room(folder: Path, need: int) -> None:
    probe = folder
    while not probe.exists():
        probe = probe.parent
    if shutil.disk_usage(probe).free < need + SPARE_BYTES:
        raise DiskFullError("the disk is full")


def next_file(root: Path, region: str, square: str, kind: str) -> Path:
    return regions_dir(root) / NEXT / region / f"{square}-{kind}.zip"


class Came(NamedTuple):
    """What a square's download brought (:func:`fetch`): the kinds put in place now, which X-Plane
    may read, and those kept for the next start."""

    placed: list[str]
    kept: list[str]


def fetch(
    root: Path,
    host: Host,
    region: str,
    square: str,
    listed: Mapping[str, File],
    kinds: Iterable[str],
    c,
    url: str,
) -> Came:
    """A square's due files downloaded (:func:`due`), each whole and checked. A file the square has
    not yet is unpacked at once into its region (the overlay into Live's overlay store), adding
    only; a file it has from a world before is kept in :data:`NEXT` for the next start with X-Plane
    not running (:func:`settle`), the marker's ``waiting`` saying its world. The region's marker is
    written before the first file of a new region, and records each file once it is in place."""
    folder = mesh_dir(root, region)
    came = Came([], [])
    with _lock(folder):
        marker = read_marker(folder)
        if not marker:
            folder.mkdir(parents=True, exist_ok=True)
            marker = {"world": host.world, "squares": {}}
            write_marker(folder, marker)
        elif unread(marker):  # never a square beside its pieces
            raise HostError(UNREAD)
        on_disk = marker["squares"].get(square, {})
        for kind in due(known(marker, square), listed, kinds):
            f = listed[kind]
            _room(folder, f.unpacked)
            data = _get(c, f"{url}/{f.path}", f)
            if kind in on_disk:
                _write_whole(next_file(root, region, square, kind), data)
                marker.setdefault("waiting", {}).setdefault(square, {})[kind] = f.since
                came.kept.append(kind)
            else:
                dest = regions_dir(root) / OVERLAYS if kind == "overlay" else folder
                unpack(data, dest, over=False)
                marker["squares"].setdefault(square, {})[kind] = f.since
                came.placed.append(kind)
            write_marker(folder, marker)
    return came


def waiting(root: Path, region: str) -> int:
    """How many files of a region wait for the next start with X-Plane not running."""
    with contextlib.suppress(OSError):
        return sum(1 for _ in (regions_dir(root) / NEXT / region).glob("*.zip"))
    return 0


def keep_old(root: Path, region: str, keep: bool) -> None:
    """The pilot's answer to « keep the old mesh? » for an update of a region: kept in its marker,
    the region then set aside as its old mesh before its first file is replaced (:func:`settle`)."""
    folder = mesh_dir(root, region)
    with _lock(folder):
        marker = read_marker(folder)
        if marker and bool(marker.get("keep_old")) != keep:
            marker["keep_old"] = keep
            write_marker(folder, marker)


def forget_waiting(root: Path, region: str) -> None:
    """A region's files kept for the next start deleted: the region deleted."""
    shutil.rmtree(regions_dir(root) / NEXT / region, ignore_errors=True)


def todo(
    marker: Mapping, listed: Mapping[str, Mapping[str, File]], kinds: Iterable[str], every: bool
) -> dict[str, list[str]]:
    """The squares of a region to download and the kinds of each (:func:`due`): ``every``, all its
    list has (« Tout télécharger »); else those on the disk alone (« Mettre à jour »)."""
    on_disk = marker.get("squares") or {}
    out = {}
    for square, files in listed.items():
        if every or square in on_disk:
            kinds_due = due(known(marker, square), files, kinds)
            if kinds_due:
                out[square] = kinds_due
    return out


ATTEMPTS = 5  # a file's tries in a region's download where the host fails a moment (HOST)
RETRY_S = 10.0  # the first wait between two of them, doubled each time


@dataclass
class Progress:
    """A region's download as the window shows it (:meth:`Download.snapshot`)."""

    region: str
    phase: str = "starting"  # downloading, done, waiting, failed, cancelled
    done_bytes: int = 0
    total_bytes: int = 0
    squares: int = 0  # to download
    squares_done: int = 0
    error: str = ""
    started: float = dataclasses.field(default_factory=time.time)
    mbs: float = 0.0  # megabytes a second since it started


class Download:
    """A region's squares downloaded, one after the other, by the one way a square's files come
    (:func:`fetch`): « Mettre à jour », the squares on the disk whose files the list changed since,
    where it has some; else « Tout télécharger », every square it lacks (:func:`todo`). :meth:`run`
    blocks; :meth:`cancel` stops it after the square under way, a later one going on from there;
    :meth:`snapshot` its progress (:class:`Progress`). Each square told to ``on_square`` once its
    files are in place (a running stream takes them in). New files of a square on the disk wait for
    the next start with X-Plane not running, or are put in place at the end where ``may_settle``
    says Live is stopped and X-Plane not running; the phase is then ``done``, else ``waiting``.
    ``keep``: the pilot's answer to « keep the old mesh? » (:func:`keep_old`), None where not
    asked. ``every``: the click's choice, « Tout télécharger » (every square the region's list
    has) or « Mettre à jour » (those on the disk alone), as it was clicked (:func:`todo`)."""

    def __init__(
        self,
        root: Path,
        region: str,
        kinds: Iterable[str],
        *,
        every: bool,
        url: str,
        token: str = "",
        log: Log = print,
        may_settle: Callable[[], bool] = lambda: False,
        on_square: Callable[[Path, tuple[int, int], list[str]], None] = lambda f, s, k: None,
        keep: bool | None = None,
        client=None,
    ):
        self.root, self.region_id, self.kinds, self.every = root, region, tuple(kinds), every
        self.url, self.token, self.log = url, token, log
        self.may_settle, self.on_square, self.keep = may_settle, on_square, keep
        self.client = client
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.progress = Progress(region)

    def cancel(self) -> None:
        self.stop.set()

    def snapshot(self) -> dict:
        with self.lock:
            return dataclasses.asdict(self.progress)

    def _set(self, **changes) -> None:
        with self.lock:
            for k, v in changes.items():
                setattr(self.progress, k, v)

    def run(self) -> Progress:
        what = f"download of {self.region_id}"
        c = self.client or client(self.token)
        t0 = time.monotonic()
        try:
            if not self.url:
                raise HostError("this build of Live carries no address for its mesh")
            host = read_host(self.root, c, self.url)
            if host.too_old():
                raise HostError(TOO_OLD)
            if self.region_id not in host.lists:
                raise HostError(f"the host lists no region {self.region_id}")
            listed = self._tried(lambda: region_list(self.root, host, self.region_id, c, self.url))
            folder = mesh_dir(self.root, self.region_id)
            marker = read_marker(folder)
            squares = todo(marker, listed, self.kinds, self.every)
            if self.keep is not None:
                keep_old(self.root, self.region_id, self.keep)
            total = sum(listed[sq][k].size for sq, kinds in squares.items() for k in kinds)
            self._set(phase="downloading", total_bytes=total, squares=len(squares))
            for square, kinds in squares.items():
                if self.stop.is_set():
                    raise HostError("stopped")
                args = (self.root, host, self.region_id, square, listed[square], kinds, c, self.url)
                came = self._tried(functools.partial(fetch, *args))
                with self.lock:
                    self.progress.done_bytes += sum(listed[square][k].size for k in kinds)
                    self.progress.squares_done += 1
                    elapsed = time.monotonic() - t0
                    self.progress.mbs = self.progress.done_bytes / 1e6 / elapsed if elapsed else 0.0
                if came.placed:
                    self.on_square(folder, (int(square[:3]), int(square[3:])), came.placed)
            if waiting(self.root, self.region_id) and self.may_settle():
                settle(self.root, self.log)
            left = waiting(self.root, self.region_id)
            self._set(phase="waiting" if left else "done")
            self.log(
                f"{what}: {len(squares)} squares in {time.monotonic() - t0:.0f} s"
                + (f", {left} files for Live's next start with X-Plane closed" if left else "")
            )
        except Exception as e:
            if self.stop.is_set():
                self._set(phase="cancelled")
                self.log(f"{what} stopped: it goes on from there the next time")
            else:
                self._set(phase="failed", error=why(e))
                self.log(f"{what} failed: {why(e)}")
        finally:
            if self.client is None:
                c.close()
        return self.progress

    def _tried[T](self, call: Callable[[], T]) -> T:
        """The region's list or a square's files (``call``), tried again 10 s later, doubled,
        where the host fails for every file a moment (:func:`failure`: :data:`HOST`),
        :data:`ATTEMPTS` times at most; stopped at once else (a file damaged, a key refused, a full
        disk)."""
        for attempt in range(ATTEMPTS):
            try:
                return call()
            except Exception as e:
                wait = RETRY_S * 2**attempt
                if failure(e) != HOST or attempt == ATTEMPTS - 1 or self.stop.wait(wait):
                    raise
        raise AssertionError("unreachable")


# --- at a start with X-Plane not running ----------------------------------------------------------


def settle(root: Path, log: Log = print) -> None:
    """Every region in today's form (:func:`convert`), and the new files kept in :data:`NEXT` put
    in place, the region's masks no square names then taken away (:func:`prune`). Only with
    X-Plane not running: files are replaced here. A region whose pilot asked to keep its old mesh
    is set aside first (:func:`_keep_aside`). A file Windows refuses to replace (another program
    holding it) stops that region where it is: that square's file kept and its marker unchanged,
    the rest at the next start."""
    regions = regions_dir(root)
    with contextlib.suppress(OSError):
        for folder in sorted(regions.glob("z_osxp_*")):
            if folder.is_dir():
                convert(folder, log)
    with contextlib.suppress(OSError):
        for region_dir in sorted(p for p in (regions / NEXT).glob("*") if p.is_dir()):
            try:
                _settle_region(root, region_dir, log)
            except OSError as e:
                log(f"  {region_dir.name}: its new files wait for the next start ({why(e)})")


def _settle_region(root: Path, region_dir: Path, log: Log) -> None:
    region = region_dir.name
    folder = mesh_dir(root, region)
    files = sorted(region_dir.glob("*.zip"))
    if not files:
        return
    with _lock(folder):
        marker = read_marker(folder) or {"world": OLDEST, "squares": {}}
        if marker.get("keep_old"):
            _keep_aside(root, region, folder, log)
            marker.pop("keep_old")
            write_marker(folder, marker)
        placed = 0
        for path in files:
            square, kind = path.stem.rsplit("-", 1)
            kept = (marker.get("waiting") or {}).get(square, {})
            # one its marker waits for no more is one put in place already, whose delete Windows
            # refused, or one whose marker was never written: never put in place over a newer one
            if kind in kept:
                dest = regions_dir(root) / OVERLAYS if kind == "overlay" else folder
                unpack(path.read_bytes(), dest, over=True)
                since = kept.pop(kind)
                if not kept:
                    del marker["waiting"][square]
                marker.setdefault("squares", {}).setdefault(square, {})[kind] = since
                write_marker(folder, marker)
                placed += 1
            path.unlink()
        prune(folder)
    if placed:
        log(f"  {region}: {placed} squares' files of a newer world put in place")


def _keep_aside(root: Path, region: str, folder: Path, log: Log) -> None:
    """The region as it is, kept as its old mesh (``osxpregions.kept_dir``, one a region, a newer
    one replacing it), before a file of it is replaced: each file a clone, else a hard link, as
    the region's files are only ever replaced by a rename, never written into; nothing compares
    it to a list again. Its marker last: a kept mesh is one once its marker is there."""
    from .filesystem import place_file
    from .osxpregions import kept_dir

    kept = kept_dir(root, region)
    if kept.exists():
        shutil.rmtree(kept)
    real = folder.resolve()
    for top, _, names in os.walk(real):
        here = kept / Path(top).relative_to(real)
        here.mkdir(parents=True, exist_ok=True)
        for name in names:
            if name != MARKER:
                place_file(Path(top) / name, here / name)
    marker = read_marker(folder)
    marker.pop("keep_old", None)
    marker.pop("waiting", None)  # what came for the region, not for its mesh of before
    write_marker(kept, marker)
    log(f"  {region}: its mesh of before kept as its old mesh")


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
        write_marker(folder, {"world": world, "squares": squares})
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
