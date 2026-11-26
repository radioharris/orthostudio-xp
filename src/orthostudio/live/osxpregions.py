# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""OrthoStudio XP's own regions on the disk: what Lives up to 2.5 left there, and a region's
deletion. Live's own mesh comes square by square now
(:mod:`orthostudio.live.meshstore`, :mod:`orthostudio.live.meshfetch`); the formats released Lives
read stay untouched on the host (``manifest.json`` for 2.0 to 2.3, ``manifest-2.json`` for 2.4 and
2.5, zips of 28 squares).

The address of Live's host and its token are written into ``host.json`` beside this module when
the app is built, never committed (as the OSM library's, ``orthostudio.sources.library``):
:func:`shipped_host`.

OrthoStudio XP's Build takes the night lights' grids of a region from its night zips listed in
``manifest-2.json`` (:func:`night_grids`, :func:`catalog`), as released Lives did.

A region is ``regions/z_osxp_<id>`` in Live's folder (a link to a folder on another disk too), its
overlays in the one overlay store, ``regions/y_osxp_overlays``. A released Live made an update
whole beside the region, in ``.z_osxp_<id>.new`` (its stage), and put it in place with one rename;
its river masks the same way, in ``.rivers.new``; and kept the mesh of before where the pilot said
so, in ``.z_osxp_<id>.kept``. What a stop or a power cut left of that is made right, and a stage
left waiting and a kept old mesh are deleted, freeing their room (Live's mesh is always the host's
latest now, its squares coming as they are flown), at Live's start with X-Plane not running
(:func:`settle`), before :func:`meshstore.settle` reads each region by square.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import os
import re
import shutil
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from orthostudio.errors import OsxpError
from orthostudio.fsutil import WINDOWS, atomic_write_text
from orthostudio.live.aoregions import (
    MARKER,
    CancelledError,
    InstallError,
    _pause,
    lists_dir,
    regions_dir,
)
from orthostudio.live.filesystem import (
    folder_link,
    is_folder_link,
    link_target,
    remove_folder_link,
)
from orthostudio.live.filesystem import replace as replace_file
from orthostudio.live.meshstore import (
    ATTEMPTS,
    HOST,
    OVERLAYS,
    client,
    failure,
    mesh_dir,
    read_json,
    unpack,
    why,
    write_json,
)

HOST_FILE = "host.json"
CHUNK = 1 << 20
MANIFEST = "manifest-2.json"
"""The host's list of Live's regions, the light mesh's (2026-11-18): ``manifest.json`` stays the
world of before, for the Lives up to 2.2."""
CATALOG = "osxp-catalog-2.json"
"""Where Live keeps the list it read, in its ``regions`` folder: never ``osxp-catalog.json``, which
a Live up to 2.2 on the same folder reads as its own list."""
CATALOG_MAX_AGE_S = 3600.0
OVERLAY_RECORD = ".live-overlays.json"  # in the overlay pack: {zip path: SHA-256}
STEP = ".live-install.json"  # a released Live's stage: zips unpacked so far, keep_old, held
RIVERS = "rivers"  # a region's river masks, rivers/textures (orthostudio.live.names.RIVER_MASKS)
RIVERS_STAGE = ".rivers.new"  # in the region's folder: river masks added alone, until all are there

_SWAP = threading.Lock()  # one rename of a region at a time: an install's and a start's
XPLANE_READS = "X-Plane is running and reads this region: quit X-Plane, then try again"
"""Why a region's folders are not deleted now: the one wording of every deletion's refusal."""

Log = Callable[[str], None]


def _download_name(path: str, sha256: str) -> str:
    return f"{sha256[:16]}-{path.rsplit('/', 1)[-1]}"


@functools.cache
def shipped_host() -> tuple[str, str]:
    """The address of Live's downloads and its token, as this build carries them; two empty
    strings when it carries none."""
    try:
        doc = json.loads((resources.files("orthostudio.live") / HOST_FILE).read_bytes())
    except (OSError, ModuleNotFoundError, ValueError):
        return "", ""
    if not isinstance(doc, dict):
        return "", ""
    return str(doc.get("url", "") or "").rstrip("/"), str(doc.get("token", "") or "")


# --- Build's night grids: the night zips of manifest-2.json ---------------------------------------


class CatalogError(RuntimeError):
    """The list of OrthoStudio XP's regions could not be read, and none was kept from before."""


@dataclass(frozen=True)
class Zip:
    path: str  # in the bucket: eur/2026-11-18/zips/z_osxp_eur_+30+016.zip
    size: int
    sha256: str
    unpacked: int

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]

    @property
    def local(self) -> str:
        """Its path in the bucket below its region, how the errors name it
        (``2026-11-18/zips/rivers/z_osxp_eur_+30+016.zip``): a river zip has its mesh zip's name,
        beside it."""
        return self.path.split("/", 1)[-1]

    @property
    def download(self) -> str:
        """Its file in the download folder: its SHA-256 in the name, so that a part of a zip made
        again since is never taken for the beginning of the new one, and a river zip never meets
        its mesh zip of the same name."""
        return _download_name(self.path, self.sha256)


@dataclass(frozen=True)
class OsxpRegion:
    id: str
    release: str  # when the manifest was made
    mesh: tuple[Zip, ...]
    overlays: tuple[Zip, ...] = ()
    # the night lights' density grids of its squares (orthostudio.live.nightwork), unpacked into
    # the region's folder as its mesh zips are: ``night/<square>.png``
    night: tuple[Zip, ...] = ()
    # its river masks, one zip beside each mesh zip that has any: ``rivers/textures/<mask>``; which
    # of them a region wants: :func:`wanted`
    rivers: tuple[Zip, ...] = ()


def parse_manifest(doc: dict) -> dict[str, OsxpRegion]:
    """The regions of the host's list, each kind of zip read by its name: a kind this Live does not
    know is left aside, as every Live since 2.0 does. A zip entry has its four fields and no other:
    ``Zip(**z)`` refuses one more, and a Live refusing the list keeps the one it had for good. A
    kind added never adds a field to the zips of another."""
    made = str(doc.get("made", ""))
    out = {}
    for region_id, kinds in (doc.get("regions") or {}).items():
        out[region_id] = OsxpRegion(
            region_id,
            made,
            tuple(Zip(**z) for z in kinds.get("mesh", ())),
            tuple(Zip(**z) for z in kinds.get("overlays", ())),
            tuple(Zip(**z) for z in kinds.get("night", ())),
            tuple(Zip(**z) for z in kinds.get("rivers", ())),
        )
    return out


UNREADABLE = (ValueError, TypeError, KeyError, AttributeError)
"""What reading a list that is not one raises (cut short, not JSON, not the list's shape)."""


def catalog(
    root: Path, *, refresh: bool = False, host: tuple[str, str] | None = None
) -> dict[str, OsxpRegion]:
    """OrthoStudio XP's regions: from the host's :data:`MANIFEST` at most every hour, else the list
    kept in Live's folder (:data:`CATALOG`), which also stands in when the host does not answer."""
    import httpx

    url, token = host or shipped_host()
    path = regions_dir(root) / CATALOG
    try:
        fresh = not refresh and time.time() - path.stat().st_mtime < CATALOG_MAX_AGE_S
    except OSError:
        fresh = False
    if not fresh and url:
        try:
            with client(token) as c:
                r = c.get(f"{url}/{MANIFEST}")
                r.raise_for_status()
                doc = r.json()
            regions = parse_manifest(doc)
            if regions:
                atomic_write_text(path, json.dumps(doc))
                return regions
        except (OSError, httpx.HTTPError, *UNREADABLE) as e:
            if not path.exists():
                raise CatalogError(why(e)) from e  # the window says what did not come
    if not path.exists():
        raise CatalogError("this build of Live carries no address for its regions")
    try:
        return parse_manifest(json.loads(path.read_text()))
    except (OSError, *UNREADABLE) as e:
        raise CatalogError("the copy kept on this computer is unreadable") from e


def fetch_zip(
    client,
    url: str,
    z: Zip,
    path: Path,
    add: Callable[[int], None] = lambda n: None,
    stop: threading.Event | None = None,
) -> Path:
    """``z`` whole at ``path``, resumed where an earlier try stopped, checked; ``add`` told each
    byte that comes (or goes, a part thrown away). ``stop`` stops it at the next megabyte, and
    between two tries."""
    import httpx

    for attempt in range(ATTEMPTS):
        if stop is not None and stop.is_set():
            raise CancelledError
        have = path.stat().st_size if path.exists() else 0
        if have > z.size:
            path.unlink()
            add(-have)
            have = 0
        if have == z.size:
            break
        try:
            headers = {"Range": f"bytes={have}-"} if have else {}
            with client.stream("GET", f"{url}/{z.path}", headers=headers) as r:
                if r.status_code == 200 and have:  # the range was not honoured
                    add(-have)
                    have = 0
                elif r.status_code == 401:
                    raise InstallError("the host refused Live's key: a newer Live has another")
                elif r.status_code not in (200, 206):
                    r.raise_for_status()  # tried again below where it passes (meshstore.failure)
                with open(path, "ab" if have else "wb") as f:
                    for chunk in r.iter_bytes():  # as it comes: a cut loses nothing
                        if stop is not None and stop.is_set():
                            raise CancelledError
                        f.write(chunk)
                        add(len(chunk))
        except (httpx.HTTPError, OSError) as e:
            # the host failing for every file a moment, or on Windows a file held a moment
            # (fsutil's rule): tried again; the disk otherwise would refuse again
            again = failure(e) == HOST or (WINDOWS and isinstance(e, PermissionError))
            if not again or attempt == ATTEMPTS - 1:
                raise InstallError(f"{z.local}: {why(e)}") from e
            _pause(attempt, stop)
    size = path.stat().st_size
    if size != z.size:
        raise InstallError(f"{z.local} arrived incomplete ({size} of {z.size} bytes)")
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(CHUNK):
            h.update(block)
    if h.hexdigest() != z.sha256:
        path.unlink()
        add(-size)
        raise InstallError(f"{z.local} arrived damaged: it is downloaded again the next time")
    return path


def night_grids(region: str, dest: Path) -> None:
    """The night lights' grids of ``region`` downloaded into ``dest`` (``<square>.png`` each), the
    list of the regions kept there too."""
    import tempfile

    url, token = shipped_host()
    if not url:
        raise InstallError("this build carries no address for Live's downloads")
    found = catalog(dest).get(region)
    if found is None:
        return
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest, prefix=".fetch-") as tmp, client(token) as c:
        for z in found.night:
            unpacked = Path(tmp) / z.download
            unpack(fetch_zip(c, url, z, Path(tmp) / z.name).read_bytes(), unpacked, over=True)
            for png in unpacked.rglob("*.png"):
                replace_file(png, dest / png.name)


# --- the regions on the disk ----------------------------------------------------------------------


def overlay_pack(root: Path) -> Path:
    return regions_dir(root) / OVERLAYS


def download_dir(root: Path, region: str) -> Path:
    """Where a region's zips are downloaded, kept until unpacked (an update's overlays until the
    region is in place)."""
    return regions_dir(root) / ".download" / f"osxp_{region}"


def installed(root: Path) -> dict[str, dict]:
    """The regions installed whole: {id: their marker}."""
    out: dict[str, dict] = {}
    with contextlib.suppress(OSError):
        for entry in os.scandir(regions_dir(root)):
            if entry.name.startswith("z_osxp_"):
                with contextlib.suppress(OSError, ValueError):
                    out[entry.name.removeprefix("z_osxp_")] = json.loads(
                        (Path(entry.path) / MARKER).read_text(encoding="utf-8")
                    )
    return out


# --- where a region is ----------------------------------------------------------------------------


def _real(root: Path, region: str) -> Path:
    """The region's folder where it really is: the folder a link leads to (a symbolic link, or a
    junction on Windows), for one on another disk."""
    folder = mesh_dir(root, region)
    return link_target(folder) if is_folder_link(folder) else folder


def stage_dir(root: Path, region: str) -> Path:
    """Where the region is made whole before it takes its place: beside it, on its disk, hidden
    (no ``z_osxp_`` name: no start takes it for a region)."""
    real = _real(root, region)
    return real.with_name(f".{real.name}.new")


def _old_dir(real: Path) -> Path:
    """Where the region of before goes for the moment its successor takes its place."""
    return real.with_name(f".{real.name}.old")


def _kept_of(real: Path) -> Path:
    """Where a released Live kept the region's mesh of before (``.z_osxp_<id>.kept``), which
    :func:`settle` deletes: nothing streams onto it any more."""
    return real.with_name(f".{real.name}.kept")


def present(root: Path, region: str) -> bool:
    """Whether anything of a region is on the disk: the region, or only its stage, the region of
    before that a stop left beside it, or the mesh of before a released Live kept."""
    real = _real(root, region)
    return any(
        os.path.lexists(p)
        for p in (
            mesh_dir(root, region),
            real,
            stage_dir(root, region),
            _old_dir(real),
            _kept_of(real),
        )
    )


# --- what a stop left, and a region deleted ---------------------------------------------------


def _in_use(what: str, e: OSError) -> InstallError:
    """A folder a program holds open (Windows), said: close it, then try again. Never X-Plane: a
    region is deleted only with X-Plane not running."""
    which = " (File Explorer, an antivirus…)" if WINDOWS else ""
    return InstallError(
        f"another program holds {what} open{which}: close it, then try again "
        f"(the disk refused it: {e.strerror or e})"
    )


def _settle_old(real: Path, beside: Path | None = None) -> None:
    """The region of before a released Live's update left beside ``real`` once its successor took
    its place, deleted (:func:`_discard`), kept or not as the pilot said then: Live streams onto
    the host's latest mesh alone; the update's record then dropped. The lock held."""
    _discard(_old_dir(real), beside)
    with contextlib.suppress(OSError):  # a disk that answers otherwise: tried at the next settle
        (real / STEP).unlink(missing_ok=True)


ASIDE = re.compile(r"\..+\.(?:new|old|kept)\.\d+")
"""A folder set aside to be deleted (:func:`_set_aside`): ``.z_osxp_eur.old.<n>``,
``.z_osxp_eur.new.<n>``, ``.z_osxp_eur.kept.<n>``, ``.rivers.new.<n>``..."""


def _set_aside(path: Path, beside: Path | None = None) -> Path:
    """``path`` renamed to a hidden name of its own, ``<its hidden name>.<n>`` of each kind
    (``.z_osxp_<id>.old.<n>`` for a region, ``.z_osxp_<id>.new.<n>`` for its stage...), which
    nothing takes for a region, a stage or an update stopped halfway; :func:`take_up_deletions`
    deletes what a quit left of it. ``beside``: a folder out of the one ``path`` is in, for what a
    region's folder or stage holds (``.z_osxp_<id>.rivers.new.<n>``): never left inside a folder
    renamed next, which Windows refuses while a deletion holds a folder of it. OSError where a
    program holds it open."""
    base = path.name if path.name.startswith(".") else _old_dir(path).name
    if beside is not None:
        base = f".{path.parent.name.lstrip('.')}{base}"
    gone = (beside or path.parent) / f"{base}.{time.time_ns()}"
    replace_file(path, gone)
    return gone


def _aside(path: Path, beside: Path | None = None) -> Path | None:
    """A stage, or a region or river masks of before, made ready to be deleted: its marker and its
    record taken away first, so that a stop never leaves one half deleted that a start or an
    install would trust, then set aside (:func:`_set_aside`). None where there is none, or where
    it could not be set aside (held open a moment): deleted where it is then."""
    if not path.exists():
        return None
    (path / MARKER).unlink(missing_ok=True)
    (path / STEP).unlink(missing_ok=True)
    try:
        return _set_aside(path, beside)
    except OSError:
        shutil.rmtree(path, ignore_errors=True)
        return None


def _discard(path: Path, beside: Path | None = None) -> None:
    """A stage, or a region or river masks of before, deleted, the one way: set aside
    (:func:`_aside`), then deleted in the background (hundreds of thousands of files take a
    minute or more, which a start waits for nowhere)."""
    aside = _aside(path, beside)
    if aside is not None:
        _delete_aside(aside)


def _delete(*folders: Path, links: Sequence[Path] = ()) -> None:
    """``folders`` deleted, then ``links``, the folder links that kept them within reach of Live's
    ``regions`` folder (:func:`remove`), last."""
    for folder in folders:
        shutil.rmtree(folder, ignore_errors=True)
    for link in links:
        with contextlib.suppress(OSError):
            remove_folder_link(link)


def _delete_aside(*folders: Path, links: Sequence[Path] = ()) -> None:
    """:func:`_delete` in the background."""
    threading.Thread(target=_delete, args=folders, kwargs={"links": links}, daemon=True).start()


def _set_asides_in(place: Path) -> list[Path]:
    """The folders of ``place`` set aside to be deleted (:data:`ASIDE`), never a link."""
    found = []
    with contextlib.suppress(OSError), os.scandir(place) as entries:
        for entry in entries:
            path = Path(entry.path)
            if (
                ASIDE.fullmatch(entry.name)
                and entry.is_dir(follow_symlinks=False)
                and not is_folder_link(path)
            ):
                found.append(path)
    return found


def take_up_deletions(root: Path) -> int:
    """The folders set aside to be deleted that a quit left (:data:`ASIDE`), beside Live's regions,
    deleted in the background; for each link set aside in Live's ``regions`` folder
    (:func:`remove`), what was set aside beside the folder it leads to, that folder, then the link,
    in one deletion, the link last: everything set aside stays within reach of that folder until
    it is deleted. A link whose disk is away is kept for a later time. Once, as Live's window
    opens, before anything else: never beside a deletion still under way. Returns how many
    folders and links."""

    def key(path: Path) -> str:
        return os.path.normcase(os.path.abspath(path))

    regions = regions_dir(root)
    places = {key(regions): regions}
    for region in _region_ids(root):
        place = _real(root, region).parent
        places[key(place)] = place
    found = 0
    links: list[Path] = []
    with contextlib.suppress(OSError), os.scandir(regions) as entries:
        links = [Path(e.path) for e in entries if ASIDE.fullmatch(e.name)]
    for link in links:
        if not is_folder_link(link):
            continue
        target = link_target(link)
        if not target.parent.is_dir():  # its disk away: taken up when it is back
            continue
        places.pop(key(target.parent), None)
        folders = [f for f in _set_asides_in(target.parent) if key(f) != key(target)]
        folders += [target] if target.exists() else []
        _delete_aside(*folders, links=[link])
        found += len(folders) + 1
    for place in places.values():
        folders = _set_asides_in(place)
        if folders:
            _delete_aside(*folders)
            found += len(folders)
    return found


def _region_ids(root: Path) -> set[str]:
    """Every region something of which is in Live's ``regions`` folder: its folder or link, its
    stage, the region of before or its kept old mesh (those of a region on another disk are beside
    it there)."""
    ids = set()
    with contextlib.suppress(OSError):
        for entry in os.scandir(regions_dir(root)):
            m = re.fullmatch(r"\.?z_osxp_([a-z0-9_]+)(\.(?:new|old|kept)(?:\.\d+)?)?", entry.name)
            if m and (entry.name.startswith("z_") or m.group(2)):
                ids.add(m.group(1))
    return ids


def _repair(real: Path, log: Log, what: str) -> bool:
    """What a stop or a power cut left beside ``real`` in a released Live's update made right: the
    one of before renamed aside whose successor never took its place put back; one left beside its
    successor deleted (:func:`_settle_old`). False where it could not be put back. The lock
    held."""
    old = _old_dir(real)
    if not real.exists() and old.exists():
        try:
            replace_file(old, real)
        except OSError as e:
            log(f"{what} could not be put back: {e}")
            return False
        log(f"{what}: put back as it was before its update")
    elif real.exists():
        _settle_old(real)
    return True


def settle(root: Path, log: Log = print, *, swap: bool) -> None:
    """What a stop or a power cut left, made right (:func:`_repair`), for each region and for its
    river masks; with ``swap`` (Live stopped and X-Plane not running), what a released Live left
    beside a region deleted, freeing its room: an update staged (the flights and « Tout
    télécharger » bring the squares that changed, ``meshstore``) and the mesh of before it kept
    (:func:`_kept_of`), the Settings' « Mesh » gone with it: Live streams onto the host's latest
    mesh alone. As Live's window opens (``swap`` False) and at Live's start, before anything reads
    the regions."""
    for region in sorted(_region_ids(root)):
        real = _real(root, region)
        with _SWAP:
            if not _repair(real, log, f"OrthoStudio XP's region {region}"):
                continue
            _repair(real / RIVERS, log, f"the river masks of {region}")
            if not swap:
                continue
            stages = [p for p in (stage_dir(root, region), real / RIVERS_STAGE) if p.exists()]
            for stage in stages:
                _discard(stage, real.parent)
            shutil.rmtree(download_dir(root, region), ignore_errors=True)
            kept = _kept_of(real)
            had_kept = kept.exists()
            if had_kept:
                _discard(kept)
                _forget_list(root, kept)
        if stages:
            log(f"OrthoStudio XP's region {region}: an update an older Live staged deleted")
        if had_kept:
            log(f"OrthoStudio XP's region {region}: the mesh of before an older Live kept deleted")


def _set_aside_whole(path: Path) -> Path:
    """``path`` set aside to be deleted in one rename (:func:`_set_aside`), or
    :class:`InstallError` saying what holds it open: nothing deleted then."""
    try:
        return _set_aside(path)
    except OSError as e:
        raise _in_use(path.name, e) from e


def remove(root: Path, region: str, squares: Sequence[tuple[int, int]], log: Log = print) -> None:
    """The region switched off (« Mesh de Live ici : non »): deleted from the disk (the folder a
    link leads to too, a link or a junction), its overlays out of the overlay pack, and what a
    released Live left of it: its stage, the region of before, its kept old mesh, its downloads.
    Set aside first, in one rename (:func:`_set_aside_whole`, refused while a program holds it
    open: nothing deleted then), then deleted in the background: never half a region left that a
    start would take, and no request waiting a minute for it. A region of which only a stage or
    the region of before is left is deleted too. A region on another disk keeps a link within
    reach of Live's ``regions`` folder, set aside there too, until what was set aside beside it is
    deleted (:func:`take_up_deletions`)."""
    folder = mesh_dir(root, region)
    real = _real(root, region)
    # beside the region: before its link goes
    stage, old, kept = stage_dir(root, region), _old_dir(real), _kept_of(real)
    linked = is_folder_link(folder)
    with _SWAP:
        whole = _set_aside_whole(real) if real.exists() else None
        left = [p for p in (_aside(stage), _aside(old), _aside(kept), whole) if p is not None]
        links = []
        if linked and left:  # the region's disk reached from regions/ until all is deleted
            link = regions_dir(root) / left[-1].name
            try:
                folder_link(left[-1], link)
                links.append(link)
            except (OSError, OsxpError):  # no link (a junction refused): deleted all the same
                pass
        if linked:
            remove_folder_link(folder)
        if left:
            _delete_aside(*left, links=links)
    shutil.rmtree(download_dir(root, region), ignore_errors=True)
    pack = overlay_pack(root)
    # its overlays out of the record before their files: a stop between leaves files the record no
    # longer names, which the region's squares download again over them, never a record naming
    # files that are gone (that region's roads and forests then missing for good)
    record = read_json(pack / OVERLAY_RECORD)
    if record:
        others = {k: v for k, v in record.items() if not k.startswith(f"{region}/")}
        write_json(pack / OVERLAY_RECORD, others)
    gone = 0
    for lat, lon in squares:
        tens = f"{lat // 10 * 10:+03d}{lon // 10 * 10:+04d}"
        dsf = pack / "Earth nav data" / tens / f"{lat:+03d}{lon:+04d}.dsf"
        with contextlib.suppress(FileNotFoundError):
            dsf.unlink()
            gone += 1
    _forget_list(root, folder, kept)
    log(f"OrthoStudio XP's region {region} deleted, and {gone} of its overlays")


def _forget_list(root: Path, *folders: Path) -> None:
    """The lists of textures Live kept for these folders (``names.region_list_file``) deleted:
    a folder deleted leaves none behind."""
    from orthostudio.live.names import region_list_file

    for folder in folders:
        region_list_file(lists_dir(root), folder).unlink(missing_ok=True)
