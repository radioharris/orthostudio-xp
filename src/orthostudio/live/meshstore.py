# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Live's mesh by square: what the host offers, what the disk holds, and the one way a square's
files come.

The host offers one file a square and kind: ``mesh`` (its DSF, the names of the terrain files
its DSF names, the masks of its water and sea terrains, ``water_transition.png``, its night grid),
``rivers`` (its river masks, soft banks only) and ``overlay`` (its roads, forests and buildings).
Its one entry, :data:`ENTRY`, named so for good, gives the world, the oldest Live that reads it and
each region's list; each list gives every square's files with their path, size, SHA-256 and
``since``, the world since which the file is the very same bytes.

On the disk a region is ``regions/z_osxp_<id>``, its terrain lists one a square
(``terrain-lists/<square>.txt``), and its marker (:data:`MARKER`) records the world each square's
files came from: ``{"world": ..., "squares": {"+48+003": {"mesh": "YYYY-MM-DD", ...}}}``. A file
on the disk is current when the list's ``since`` is not later than that world (:func:`due`): one
comparison for a region's Install and Update.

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
import queue
import re
import shutil
import threading
import time
import zipfile
import zlib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from orthostudio import __version__
from orthostudio.fsutil import atomic_write_text

from .aoregions import MARKER, regions_dir
from .evict import tiles_of
from .filesystem import replace
from .geo import dsf_rel_path, dsf_tile_of, parse_texture_name, tile_name
from .startwork import CONVERT, INSTALL, NEWER, UNSEEN, UPDATE, StartWork

ENTRY = "live.json"
"""Live's one entry on the host, named so for good: a new world or format changes its content,
never its name."""
FORMAT = 3  # after manifest.json (1) and manifest-2.json (2), which released Lives read
KINDS = ("mesh", "rivers", "overlay")
LISTS = ".lists"  # in Live's regions folder: the entry and the regions' lists read, kept
NEXT = ".next"  # in Live's regions folder: a square's new file, put in place at the next start
OLDEST = ""  # the world of a region laid without a dated zip: older than any, every square due
OVERLAYS = "y_osxp_overlays"  # Live's overlay store in its regions folder
SPARE_BYTES = 2 * 10**9  # left free on the disk after a square's files
TERRAIN_LISTS = "terrain-lists"
"""Where a region of Live's own mesh names its ``.ter`` files instead of holding them, a text file a
square: each is made from its name as a square is made (``names.made_ter``)."""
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
    (:func:`failure`)."""


class ListError(HostError):
    """A region's list that does not read: missing on the host, damaged, or not a list: its own
    fault, as a square's file's (:func:`failure`)."""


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
    return httpx.Client(
        timeout=httpx.Timeout(30.0, connect=15.0),
        headers=headers,
        limits=httpx.Limits(max_keepalive_connections=RAMP_MOST),  # a region's squares at once
    )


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


FILE, HOST = "file", "host"
"""The classes of a failed file of the host (:func:`failure`)."""


def failure(e: BaseException) -> str | None:
    """The one classification of a failed file of the host, which a region's download reads
    (:class:`Download`). :data:`FILE`, that file's own:
    missing on the host (404, or another answer of the 400s but 401 and 403), come whole but not
    as listed (:class:`DamagedError`, a zip that does not read), or a region's list that does not
    read (:class:`ListError`). :data:`HOST`, the host failing a moment for every file: no
    connection, a time out, a transfer cut, 429, 5xx; waited out. None, what waiting does not mend:
    our disk full (:class:`DiskFullError`) or refusing (any system error), Live's key refused (401,
    403), Live's own words."""
    import httpx

    if isinstance(e, httpx.HTTPStatusError):
        code = e.response.status_code
        if code in (401, 403):
            return None
        return HOST if code == 429 or code >= 500 else FILE
    if isinstance(e, httpx.TransportError):
        return HOST
    if isinstance(e, (DamagedError, ListError, zipfile.BadZipFile, zlib.error, EOFError)):
        return FILE
    return None


def _get(c, url: str, expected: File | None = None) -> bytes:
    """A file of the host, whole: its size and SHA-256 checked when the list gives them."""
    with c.stream("GET", url) as r:
        r.raise_for_status()
        data = b"".join(r.iter_bytes())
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
    None where none is kept. Read once a file (:data:`_READ`): the start, the window and a
    region's download read the same lists."""
    path = _kept_list_file(root, host, region)
    try:
        st = os.stat(path)
        stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
        read = _READ.get(str(path))
        if read is None or read[0] != stamp:
            read = _READ[str(path)] = (stamp, _squares(path.read_bytes()))
        return read[1]
    except (OSError, ValueError, KeyError, TypeError):
        return None


_READ: dict[str, tuple] = {}  # each kept list read: its stamp, its squares' files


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


def recorded(marker: Mapping) -> dict[str, dict[str, str]]:
    """The squares a region's marker records and the world each of their files came from, none
    where it records none."""
    squares = marker.get("squares")
    return dict(squares) if isinstance(squares, dict) else {}


def squares_of(folder: Path) -> dict[str, dict[str, str]]:
    """A region's squares and the world each of their files came from (:func:`recorded`)."""
    return recorded(read_marker(folder))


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


def fetch(
    root: Path,
    host: Host,
    region: str,
    square: str,
    listed: Mapping[str, File],
    kinds: Iterable[str],
    c,
    url: str,
) -> None:
    """A square's due files downloaded (:func:`due`), each whole and checked (:func:`_get`). A
    file the square has not yet is unpacked at once into its region (the overlay into Live's
    overlay store), adding only; a file it has from a world before is kept in :data:`NEXT` for the
    next start with X-Plane not running (:func:`settle`), the marker's ``waiting`` saying its
    world. The region's marker is written before the first file of a new region, and records each
    file once it is in place. Each file comes outside the region's lock and is written under it,
    the marker read again then: other squares of the region download meanwhile
    (:class:`Download`)."""
    folder = mesh_dir(root, region)
    with _lock(folder):
        marker = read_marker(folder)
        if not marker:
            folder.mkdir(parents=True, exist_ok=True)
            marker = {"world": host.world, "squares": {}}
            write_marker(folder, marker)
        elif unread(marker):  # never a square beside its pieces
            raise HostError(UNREAD)
        kinds_due = due(known(marker, square), listed, kinds)
    for kind in kinds_due:
        f = listed[kind]
        _room(folder, f.unpacked)
        data = _get(c, f"{url}/{f.path}", f)
        with _lock(folder):
            marker = read_marker(folder)
            if kind in marker["squares"].get(square, {}):
                _write_whole(next_file(root, region, square, kind), data)
                marker.setdefault("waiting", {}).setdefault(square, {})[kind] = f.since
            else:
                dest = regions_dir(root) / OVERLAYS if kind == "overlay" else folder
                unpack(data, dest, over=False)
                marker["squares"].setdefault(square, {})[kind] = f.since
            write_marker(folder, marker)


def download_into(folder: Path, files: Mapping[str, File], c, url: str) -> None:
    """A square's ``files`` (kind: the host's entry), each whole and checked (:func:`_get`),
    unpacked into ``folder``, a folder of its own no reader sees until it is put in place."""
    for f in files.values():
        _room(folder, f.unpacked)
        unpack(_get(c, f"{url}/{f.path}", f), folder, over=True)


def waiting(root: Path, region: str) -> int:
    """How many files of a region wait for the next start with X-Plane not running."""
    with contextlib.suppress(OSError):
        return sum(1 for _ in (regions_dir(root) / NEXT / region).glob("*.zip"))
    return 0


def forget_waiting(root: Path, region: str) -> None:
    """A region's files kept for the next start deleted: the region deleted."""
    shutil.rmtree(regions_dir(root) / NEXT / region, ignore_errors=True)


def todo(
    marker: Mapping, listed: Mapping[str, Mapping[str, File]], kinds: Iterable[str]
) -> dict[str, list[str]]:
    """The squares a region's Install or Update downloads and the kinds of each (:func:`due`):
    those its list has that the disk lacks or has from a world before."""
    out = {}
    for square, files in listed.items():
        kinds_due = due(known(marker, square), files, kinds)
        if kinds_due:
            out[square] = kinds_due
    return out


ATTEMPTS = 5  # a file's tries in a region's download where the host fails a moment (HOST)
RETRY_S = 10.0  # the first wait between two of them, doubled each time
RAMP_START = 2  # a region's squares downloaded at once as it starts (:class:`Ramp`)
RAMP_WINDOW_S = 8.0  # the pace read over this long before the squares at once double
RAMP_GAIN = 1.1  # doubled again only where doubling made the pace grow by a tenth at least
RAMP_MOST = 64  # a guard for the memory and the host, never what the line takes


class Ramp:
    """How many of a region's squares download at once: as many as the line takes. From
    :data:`RAMP_START`, the number doubles after each :data:`RAMP_WINDOW_S` while the pace grew by
    :data:`RAMP_GAIN`; the first time doubling did not pay, the number goes back to the last that
    paid, for good. Never all at once: each square under way ends before a Stop, and holds its
    file in memory."""

    def __init__(self, now: float) -> None:
        self.width, self.full = RAMP_START, False
        self.pace, self.at, self.done = 0.0, now, 0

    def update(self, done_bytes: int, now: float) -> None:
        """Sets ``width`` from the pace since the last window, ``done_bytes`` come by ``now``."""
        if self.full or now - self.at < RAMP_WINDOW_S:
            return
        pace = (done_bytes - self.done) / (now - self.at)
        if pace < self.pace * RAMP_GAIN:  # the line full: the doubling before was too many
            self.width, self.full = self.width // 2, True
        elif self.width < RAMP_MOST:
            self.width *= 2
        else:
            self.full = True
        self.pace, self.at, self.done = pace, now, done_bytes


@dataclass
class Progress:
    """A region's download as the window shows it (:meth:`Download.snapshot`)."""

    region: str
    phase: str = "starting"  # downloading, installing, done, waiting, failed, cancelled
    done_bytes: int = 0
    total_bytes: int = 0
    squares: int = 0  # to download
    squares_done: int = 0
    error: str = ""
    started: float = dataclasses.field(default_factory=time.time)
    mbs: float = 0.0  # megabytes a second since it started


class Download:
    """A region's Install or Update: its squares the disk lacks or has from a world before
    (:func:`todo`) downloaded as many at once as the line takes (:class:`Ramp`), by the one way a
    square's files come (:func:`fetch`). :meth:`run` blocks; :meth:`cancel` stops it after the
    squares under way, a later one going on from there (the marker says which came); a square
    failing stops it the same way; :meth:`snapshot` its progress (:class:`Progress`). Its squares
    are used from Live's next start, which sets the pack up from the regions on the disk. New files
    of a square on the disk wait for the next start with X-Plane not running, or are put in place
    at the end where ``may_settle`` says Live is stopped and X-Plane not running, its region's
    alone (:func:`install_newer`), the phase ``installing`` meanwhile, counted square by square;
    the phase is then ``done``, else ``waiting``."""

    def __init__(
        self,
        root: Path,
        region: str,
        kinds: Iterable[str],
        *,
        url: str,
        token: str = "",
        log: Log = print,
        may_settle: Callable[[], bool] = lambda: False,
        client=None,
    ):
        self.root, self.region_id, self.kinds = root, region, tuple(kinds)
        self.url, self.token, self.log = url, token, log
        self.may_settle = may_settle
        self.client = client
        self.stop = threading.Event()  # no square starts any more, no retry waits on
        self.cancelled = False  # the window's Stop, which a square failing is not
        self.lock = threading.Lock()
        self.progress = Progress(region)
        self.work = StartWork()  # its newer files put in place as it ends, counted

    def cancel(self) -> None:
        self.cancelled = True
        self.stop.set()

    def snapshot(self) -> dict:
        """Its progress; while it installs, the squares put in place (``installed``) of those
        to put (``to_install``)."""
        work = self.work.snapshot()
        with self.lock:
            snap = dataclasses.asdict(self.progress)
        if work is not None and work["step"] == INSTALL:
            snap["installed"], snap["to_install"] = work["done"], work["total"]
        return snap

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
            squares = todo(marker, listed, self.kinds)
            total = sum(listed[sq][k].size for sq, kinds in squares.items() for k in kinds)
            self._set(phase="downloading", total_bytes=total, squares=len(squares))

            ended: queue.SimpleQueue[BaseException | None] = queue.SimpleQueue()

            def get_square(square: str, kinds: list[str]) -> None:
                try:
                    args = (self.root, host, self.region_id, square, listed[square], kinds)
                    self._tried(functools.partial(fetch, *args, c, self.url))
                except BaseException as e:  # the first one ends the download, said before the
                    ended.put(e)  # others it stops in their retries
                    self.stop.set()
                    return
                with self.lock:
                    self.progress.done_bytes += sum(listed[square][k].size for k in kinds)
                    self.progress.squares_done += 1
                    elapsed = time.monotonic() - t0
                    self.progress.mbs = self.progress.done_bytes / 1e6 / elapsed if elapsed else 0.0
                ended.put(None)

            # as many at once as the ramp says, each square in a thread of its own that a quit
            # does not wait for (control.DOWNLOAD_STOP_S); a square failing, or the Stop: those
            # not started never start, those under way end theirs
            ramp, not_started = Ramp(time.monotonic()), iter(squares.items())
            running, error = 0, None
            while True:
                while (
                    error is None
                    and not self.stop.is_set()
                    and running < ramp.width
                    and (sq := next(not_started, None))
                ):
                    name = f"live-{self.region_id}-{sq[0]}"
                    threading.Thread(target=get_square, args=sq, name=name, daemon=True).start()
                    running += 1
                if not running:
                    break
                came = ended.get()
                running -= 1
                error = error or came
                ramp.update(self.progress.done_bytes, time.monotonic())
            if error is not None:
                raise error
            if self.progress.squares_done < len(squares):
                raise HostError("stopped")
            if waiting(self.root, self.region_id) and self.may_settle():
                self._set(phase="installing")
                self.work.said(NEWER, [mesh_dir(self.root, self.region_id).name])
                install_newer(self.root, self.region_id, self.log, self.work)
            left = waiting(self.root, self.region_id)
            self._set(phase="waiting" if left else "done")
            self.log(
                f"{what}: {len(squares)} squares in {time.monotonic() - t0:.0f} s"
                + (f", {left} files for Live's next start with X-Plane closed" if left else "")
            )
        except Exception as e:
            if self.cancelled:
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


def settle(root: Path, log: Log = print, work: StartWork = UNSEEN) -> None:
    """Every region in today's form (:func:`convert`), and the new files kept in :data:`NEXT` put
    in place region by region (:func:`install_newer`). Only with X-Plane not running. Whatever
    fails is said and leaves that region as it is for the next start, the others going on: never a
    start stopped. ``work``: the regions
    a released Live installed said first (:data:`~orthostudio.live.startwork.UPDATE`), then each
    one's conversion counted; then the regions with newer files
    (:data:`~orthostudio.live.startwork.NEWER`), each one's squares counted as they are put in
    place, for the window."""
    regions = regions_dir(root)
    with contextlib.suppress(OSError):
        folders = sorted(p for p in regions.glob("z_osxp_*") if p.is_dir())
        # those convert converts, said as they are
        released = [f.name for f in folders if "squares" not in read_marker(f)]
        if released:
            work.said(UPDATE, released)
        for folder in folders:
            try:
                convert(folder, log, work)
            except Exception as e:
                log(f"  {folder.name}: read by square at the next start ({type(e).__name__}: {e})")
    with contextlib.suppress(OSError):
        newer = sorted(p.name for p in (regions / NEXT).glob("*") if waiting(root, p.name))
        if newer:
            work.said(NEWER, [mesh_dir(root, region).name for region in newer])
        for region in newer:
            install_newer(root, region, log, work)


def install_newer(root: Path, region: str, log: Log, work: StartWork) -> None:
    """A region's newer files kept in :data:`NEXT` put in place square by square, the region's
    masks no square names then taken away (:func:`prune`), counted for the window (step
    :data:`~orthostudio.live.startwork.INSTALL`; its why,
    :data:`~orthostudio.live.startwork.NEWER`, said by the caller): by a start (:func:`settle`), or
    by the region's own download as it ends (:class:`Download`). Only with X-Plane not running:
    files are replaced here. A file Windows refuses to replace (another program holding it) stops
    the region where it is: that square's file kept and its marker unchanged, the rest at the next
    start. A file kept that does not unpack (cut short, damaged) is deleted, downloaded again by
    its region's Update. Whatever else fails is said and leaves the rest for the next start."""
    try:
        _install_newer(root, region, log, work)
    except Exception as e:
        log(f"  {region}: its new files wait for the next start ({type(e).__name__}: {e})")


def _install_newer(root: Path, region: str, log: Log, work: StartWork) -> None:
    folder = mesh_dir(root, region)
    with _lock(folder):  # the files listed and counted once another install of them is over
        squares: dict[str, list[tuple[str, Path]]] = {}
        for path in sorted((regions_dir(root) / NEXT / region).glob("*.zip")):
            square, _, kind = path.stem.rpartition("-")
            squares.setdefault(square, []).append((kind, path))
        if not squares:
            return
        work.begin(INSTALL, folder.name, len(squares))
        marker = read_marker(folder) or {"world": OLDEST, "squares": {}}
        placed = 0
        for square, files in squares.items():
            for kind, path in files:
                kept = (marker.get("waiting") or {}).get(square, {})
                # one its marker waits for no more is one put in place already, whose delete
                # Windows refused, or one whose marker was never written: never put in place over
                # a newer one
                if kind in kept:
                    dest = regions_dir(root) / OVERLAYS if kind == "overlay" else folder
                    try:
                        unpack(path.read_bytes(), dest, over=True)
                    except Exception as e:
                        if failure(e) != FILE:  # the disk, a file held: the region stops, kept
                            raise
                        # not a zip, or not whole (failure's word): its square keeps its file,
                        # Update downloads it again
                        log(f"  {region}: {path.name} does not unpack ({type(e).__name__}: {e})")
                        since = None
                    else:
                        since = kept[kind]
                    del kept[kind]
                    if not kept:
                        del marker["waiting"][square]
                    if since is not None:
                        marker.setdefault("squares", {}).setdefault(square, {})[kind] = since
                        placed += 1
                    write_marker(folder, marker)
                path.unlink()
            work.advance()
        prune(folder)
    if placed:
        log(f"  {region}: {placed} squares' files of a newer world put in place")


def _square_list(folder: Path, square: str) -> Path:
    return folder / TERRAIN_LISTS / f"{square}.txt"


def convert(folder: Path, log: Log = print, work: StartWork = UNSEEN) -> bool:
    """A region a released Live installed from zips of 28 squares turned, once, into one of
    squares: its pieces' terrain lists split by square (each name into the list of every square its
    texture lies on), its marker written (each square there at its zips' world, read from their
    dated folder, else :data:`OLDEST`), then the piece lists deleted. Cut anywhere, the next call
    finishes it: the square lists are written beside the piece lists first, the marker last but
    one. True when it did something; ``work`` counts its squares."""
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
        work.begin(CONVERT, folder.name, len(present))
        by_square: dict[str, set[str]] = {}
        held = set(present)
        for piece in pieces:
            for name in piece.read_text(encoding="ascii").split():
                tex = parse_texture_name(name)
                if tex is None:
                    continue
                for lat, lon in tiles_of(tex):
                    key = tile_name(lat, lon)
                    if key in held:
                        by_square.setdefault(key, set()).add(name)
        for square in present:  # each counted, a square of the sea that names none too
            names = by_square.get(square)
            if names:
                path = _square_list(folder, square)
                have = set(path.read_text(encoding="ascii").split()) if path.exists() else set()
                atomic_write_text(path, "\n".join(sorted(names | have)) + "\n")
            work.advance()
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
    (``eur/YYYY-MM-DD/zips/...``); :data:`OLDEST` when they have none."""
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
    again no longer needs. How many. No list is read where the region holds no mask, and nothing
    is taken where one cannot be read."""
    masks: list[tuple[str, Path]] = []
    for sub in ("textures", "rivers/textures"):
        with contextlib.suppress(OSError):
            masks += [(sub, path) for path in (folder / sub).glob("*_ZL*.png")]
    if not masks:
        return 0
    try:
        with os.scandir(folder / TERRAIN_LISTS) as entries:
            lists = [Path(e.path) for e in entries if e.name.endswith(".txt")]
    except FileNotFoundError:
        lists = []  # none: no mask named
    except OSError:
        return 0
    named: set[str] = set()
    try:
        for lst in lists:
            for name in lst.read_text(encoding="ascii").split():
                named.update(masks_of(name))
    except OSError:
        return 0
    gone = 0
    for sub, path in masks:
        if f"{sub}/{path.name}" not in named:
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
                gone += 1
    return gone


# --- a square's files downloaded ahead ---------------------------------------------------------

Square = tuple[int, int]
STAMP = "stamp"
"""The file that marks a square's folder as whole (:class:`SquareFiles`): the world of each of its
files (``night=...``), empty when the host offers the square none."""


def folder_state(folder: Path) -> tuple[bool, str | None]:
    """Return whether a square's folder is whole, and its :data:`STAMP` (None when the host
    offers the square no file)."""
    try:
        text = (folder / STAMP).read_text(encoding="utf-8").strip()
    except OSError:
        return False, None
    return True, text or None


class SquareFiles:
    """Download some of the host's files of each square (:attr:`KINDS`) ahead, in the background,
    each square's into its own folder (``folder_of``).

    A square asked comes before its eight neighbours, :attr:`WORKERS` at once. Its files are
    compared once a session with its folder (:func:`due`); when any is due, all are downloaded into
    a folder aside, its :data:`STAMP` written, then renamed, so a folder is whole or absent. A
    square the host offers none gets an empty stamp. Each failure is logged once and leaves
    nothing on the disk: a missing or damaged file is not asked again this session, a failing host
    is retried after :attr:`RETRY_S`, anything else stops the downloads until the next session."""

    KINDS: tuple[str, ...] = ()
    WHAT = "files"  # how the log names them
    WHERE = ""  # the subject of the log's lines
    WITHOUT = ""  # what happens to a square without them

    WORKERS = 4
    RETRY_S = 300.0

    def __init__(self, folder_of: Callable[[Square], Path], root: Path, log: Log):
        self.folder_of, self.root, self.log = folder_of, root, log
        self._cond = threading.Condition()
        self._first: dict[Square, None] = {}  # asked themselves, nearest first as names asks
        self._later: dict[Square, None] = {}  # their neighbours
        self._busy: set[Square] = set()
        self._done: set[Square] = set()  # compared this session, or refused
        self._quiet_until = 0.0
        self._off = False
        self._closed = False
        self._threads: list[threading.Thread] = []
        self._listed: dict[str, dict[str, File]] | None = None
        self._partial = False  # a list not read, or older than the files: a square unlisted left
        self._reading = threading.Lock()  # the lists read by one worker, once
        self._said: set[str] = set()
        self._came: set[Square] = set()  # put in place since :meth:`came` was last asked

    def ask(self, square: Square) -> None:
        """Ask for ``square``'s files, then its neighbours', unless checked this session."""
        from .names import wrap

        lat, lon = square
        around = [(lat + a, wrap(lon + b)) for a in (-1, 0, 1) for b in (-1, 0, 1) if a or b]
        with self._cond:
            if self._off or self._closed:
                return
            if square not in self._done and square not in self._busy:
                self._later.pop(square, None)
                self._first[square] = None
            for near in around:
                if near not in self._done and near not in self._busy and near not in self._first:
                    self._later[near] = None
            if not self._threads:
                for i in range(self.WORKERS):
                    thread = threading.Thread(
                        target=self._run, name=f"live-{self.WHAT}-{i}", daemon=True
                    )
                    thread.start()
                    self._threads.append(thread)
            self._cond.notify_all()

    def coming(self, square: Square, patient: bool = False) -> bool:
        """Return whether ``square``'s files are being downloaded or wait their turn. If the host
        does not answer, return False so that the caller goes on without them, unless it is
        ``patient``."""
        with self._cond:
            if self._off or (time.monotonic() < self._quiet_until and not patient):
                return False
            return square in self._busy or square in self._first or square in self._later

    def fetch(self, square: Square) -> None:
        """Download ``square``'s files now, in this thread, where any is due; raises what
        stopped it."""
        from .osxpregions import shipped_host

        url, token = shipped_host()
        with client(token) as c:
            self._take(square, c, url)

    def came(self) -> set[Square]:
        """Return the squares whose folder was put in place since the last call."""
        with self._cond:
            came, self._came = self._came, set()
        return came

    def forget(self, square: Square) -> None:
        """Ask again for ``square``'s files, taken off the disk."""
        with self._cond:
            self._done.discard(square)

    def close(self) -> None:
        """No square asked any more; one being downloaded is not put in place (a next session's
        start may sweep its folder meanwhile)."""
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    def _next(self) -> Square | None:
        with self._cond:
            while not self._closed and not self._off:
                wait = self._quiet_until - time.monotonic()
                if wait <= 0:
                    for queue in (self._first, self._later):
                        if queue:
                            square = next(iter(queue))
                            del queue[square]
                            self._busy.add(square)
                            return square
                    self._cond.wait()
                else:
                    self._cond.wait(wait)
            return None

    def _run(self) -> None:
        from .osxpregions import shipped_host

        url, token = shipped_host()
        with client(token) as c:
            while (square := self._next()) is not None:
                try:
                    self._take(square, c, url)
                    refused = None
                except Exception as e:  # any: the square goes on without them
                    refused = e
                with self._cond:
                    self._busy.discard(square)
                    if refused is None or self._closed:  # a session over says nothing more
                        self._done.add(square)
                        continue
                    kind = failure(refused)
                    # the host's entry not read and none kept: the host failing a moment, waited out
                    cause = refused.__cause__ if isinstance(refused, HostError) else None
                    if cause is not None and failure(cause) == HOST:
                        kind = HOST
                    reason = why(refused)
                    if kind == FILE:  # its own file: not again this session
                        self._done.add(square)
                        self._say(f"a square's {self.WHAT} did not come ({reason})", "file")
                    elif kind == HOST:  # asked again once the host may answer
                        self._first[square] = None
                        self._quiet_until = time.monotonic() + self.RETRY_S
                        self._say(
                            f"the {self.WHAT} could not be downloaded ({reason})",
                            "host",
                            retry=True,
                        )
                    else:
                        self._off = True
                        self._say(f"the {self.WHAT} are not downloaded any more ({reason})", "off")

    def _say(self, text: str, key: str, retry: bool = False) -> None:
        """Log once for each cause; called under :attr:`_cond`."""
        if key not in self._said:
            self._said.add(key)
            later = f", tried again in {self.RETRY_S / 60:.0f} minutes" if retry else ""
            self.log(f"  {self.WHERE}: {text}: {self.WITHOUT}{later}")

    def _files(self, c, url: str) -> dict[str, dict[str, File]]:
        """Every square's files of :attr:`KINDS`, by its name, from the lists read once."""
        with self._reading:
            if self._listed is None:
                self._listed = self._read(c, url)
            return self._listed

    def _read(self, c, url: str) -> dict[str, dict[str, File]]:
        self._partial = False  # this reading's
        if not url:
            raise HostError("no host to download them from")
        host = read_host(self.root, c, url)
        if host.too_old():
            raise HostError("this Live is too old for the host's files")
        listed: dict[str, dict[str, File]] = {}
        for region in host.lists:
            try:
                squares = region_list(self.root, host, region, c, url)
            except ListError as e:  # that region's alone, the others' read
                self._partial = True
                with self._cond:
                    self._say(str(e), f"list {region}")
                continue
            for name, files in squares.items():
                kept = {k: f for k, f in files.items() if k in self.KINDS}
                if kept:
                    listed.setdefault(name, {}).update(kept)
        if not listed:  # lists from before the host had such files
            self._partial = True
        return listed

    def _take(self, square: Square, c, url: str) -> None:
        """``square``'s files, where any is due, downloaded aside and put in place whole."""
        import shutil
        import tempfile

        files = self._files(c, url).get(tile_name(*square), {})
        if not files and self._partial:  # perhaps in a list not read: left as it is
            return
        folder = self.folder_of(square)
        whole, stamp = folder_state(folder)
        have = dict(part.split("=", 1) for part in (stamp or "").split(",") if "=" in part)
        if whole and not due(have, files, self.KINDS) and set(have) <= set(files):
            return
        folder.parent.mkdir(parents=True, exist_ok=True)
        # a name of its own: a session stopped may still be downloading the same square
        aside = Path(tempfile.mkdtemp(prefix=f".{folder.name}.", suffix=".part", dir=folder.parent))
        try:
            download_into(aside, files, c, url)
            stamp = ",".join(f"{k}={files[k].since}" for k in self.KINDS if k in files)
            (aside / STAMP).write_text(stamp, encoding="utf-8")
            with self._cond:
                closed = self._closed
            if closed:  # its session over: never put in place behind a next one's start
                shutil.rmtree(aside, ignore_errors=True)
                return
            old = aside.with_suffix(".old")
            if folder.exists():
                with contextlib.suppress(FileNotFoundError):  # another download may move it first
                    replace(folder, old)  # a folder: onto no name, tried again on Windows
                with contextlib.suppress(OSError):
                    os.utime(old)  # a rename keeps the date, which a sweep would take as old
            try:
                replace(aside, folder)
            except OSError:
                if not folder_state(folder)[0]:
                    with contextlib.suppress(OSError):
                        replace(old, folder)  # the files of before back in place
                    raise
                # another download put the same square in place meanwhile: that one stays
                shutil.rmtree(aside, ignore_errors=True)
            shutil.rmtree(old, ignore_errors=True)
            with self._cond:
                self._came.add(square)
        except BaseException:
            shutil.rmtree(aside, ignore_errors=True)
            raise
