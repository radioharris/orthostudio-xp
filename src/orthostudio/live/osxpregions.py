# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""OrthoStudio XP's own regions on the disk: what Lives up to 2.5 left there, a region's kept old
mesh, and a region's deletion. Live's own mesh comes square by square now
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
its river masks the same way, in ``.rivers.new``. What a stop or a power cut left of that is made
right, and a stage left waiting whole is put in place, at Live's start with X-Plane not running
(:func:`settle`), before :func:`meshstore.settle` reads each region by square.

A region's kept old mesh (:func:`kept_dir`, ``.z_osxp_<id>.kept`` beside it, on its disk) never
changes: nothing compares it to a list, updates it nor downloads it again. Live streams onto it, in
its region's place, where the Settings' « Mesh » says old (``scenery.osxp_sources``). Each mesh has
its own Delete, the overlays staying, which both have: :func:`remove_kept` deletes the kept one
alone, and the region's own (:func:`remove`) deletes the new one, the kept one taking its place
(:func:`_kept_back`).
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
import zipfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from orthostudio.errors import OsxpError
from orthostudio.fsutil import WINDOWS, atomic_write_text, fsync_dir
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

HOST_FILE = "host.json"
OVERLAY_PACK = "y_osxp_overlays"
CHUNK = 1 << 20
MANIFEST = "manifest-2.json"
"""The host's list of Live's regions, the light mesh's (2026-11-18): ``manifest.json`` stays the
world of before, for the Lives up to 2.2."""
CATALOG = "osxp-catalog-2.json"
"""Where Live keeps the list it read, in its ``regions`` folder: never ``osxp-catalog.json``, which
a Live up to 2.2 on the same folder reads as its own list."""
CATALOG_MAX_AGE_S = 3600.0
ATTEMPTS = 5
PASSING = frozenset({429, 500, 502, 503, 504})
"""The host's answers that pass (busy, or a fault of its own): tried again as a cut line is. Until
2026-11-14 a single 500 stopped the whole install, the pilot left to click Install again."""
OVERLAY_RECORD = ".live-overlays.json"  # in the overlay pack: {zip path: SHA-256}
STEP = ".live-install.json"  # a stage: zips unpacked so far, overlays waiting, keep_old, held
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


def _client(token: str):
    import httpx

    headers = {"User-Agent": "OrthoStudio-XP-Live"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.Client(timeout=httpx.Timeout(30.0, connect=15.0), headers=headers)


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


def _answered(status: int) -> str:
    """The server's answer, said one way wherever it comes from."""
    return f"the server answered HTTP {status}"


UNREADABLE = (ValueError, TypeError, KeyError, AttributeError)
"""What reading a list that is not one raises (cut short, not JSON, not the list's shape)."""


def _why(e: BaseException) -> str:
    """What went wrong, in the pilot's words, the host's address never in it (the window and the
    logs show it): the server's answer, the server out of reach, the disk refusing, or else an
    answer that does not read (:data:`UNREADABLE`)."""
    import httpx

    if isinstance(e, httpx.HTTPStatusError):
        return _answered(e.response.status_code)
    if isinstance(e, httpx.HTTPError):
        return "the server could not be reached: check the internet connection"
    if isinstance(e, OSError):
        return f"the disk refused it ({e.strerror or e})"
    return "the server's answer did not read: try again later"


def catalog(
    root: Path, *, refresh: bool = False, client=None, host: tuple[str, str] | None = None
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
            own = client is None
            c = client or _client(token)
            try:
                r = c.get(f"{url}/{MANIFEST}")
                r.raise_for_status()
                doc = r.json()
                regions = parse_manifest(doc)
            finally:
                if own:
                    c.close()
            if regions:
                atomic_write_text(path, json.dumps(doc))
                return regions
        except (OSError, httpx.HTTPError, *UNREADABLE) as e:
            if not path.exists():
                raise CatalogError(_why(e)) from e  # the window says what did not come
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
                elif r.status_code in PASSING:
                    r.raise_for_status()  # an httpx.HTTPError: tried again below
                elif r.status_code not in (200, 206):
                    raise InstallError(f"{z.local}: {_answered(r.status_code)}")
                with open(path, "ab" if have else "wb") as f:
                    for chunk in r.iter_bytes():  # as it comes: a cut loses nothing
                        if stop is not None and stop.is_set():
                            raise CancelledError
                        f.write(chunk)
                        add(len(chunk))
        except (httpx.HTTPError, OSError) as e:
            # the line, or on Windows a file held a moment (fsutil's rule): tried again; the
            # disk otherwise would refuse again
            again = isinstance(e, httpx.HTTPError) or (WINDOWS and isinstance(e, PermissionError))
            if not again or attempt == ATTEMPTS - 1:
                raise InstallError(f"{z.local}: {_why(e)}") from e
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
    with tempfile.TemporaryDirectory(dir=dest, prefix=".fetch-") as tmp, _client(token) as client:
        for z in found.night:
            unpacked = Path(tmp) / z.download
            unpack(fetch_zip(client, url, z, Path(tmp) / z.name), unpacked)
            for png in unpacked.rglob("*.png"):
                replace_file(png, dest / png.name)


# --- the regions on the disk ----------------------------------------------------------------------


def mesh_dir(root: Path, region: str) -> Path:
    return regions_dir(root) / f"z_osxp_{region}"


def overlay_pack(root: Path) -> Path:
    return regions_dir(root) / OVERLAY_PACK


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


def _read(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _write(path: Path, doc: dict) -> None:
    """A record written whole, flushed to the disk before it takes its name: a power cut leaves
    the one of before or this one."""
    atomic_write_text(path, json.dumps(doc), fsync=True)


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
    return real.with_name(f".{real.name}.kept")


def kept_dir(root: Path, region: str) -> Path:
    """Where the region's kept old mesh is: beside the region, on its disk (renamed there, never
    copied), hidden and of a name nothing else takes: no ``z_osxp_`` one (no start nor
    :func:`installed` takes it for a region), no stage nor region of before (``.new``, ``.old``),
    nothing set aside (:data:`ASIDE`)."""
    return _kept_of(_real(root, region))


def kept_mesh(root: Path, region: str) -> Path | None:
    """The region's kept old mesh, its marker there (its region's marker of before: its release,
    its size); None where it has none."""
    kept = kept_dir(root, region)
    return kept if (kept / MARKER).is_file() else None


def _keeping(real: Path) -> bool:
    """Whether the region of before waits beside ``real`` to be renamed as its kept old mesh: it
    is there, and the record the swap carried into the region says to keep it (``keep_old``)."""
    return _old_dir(real).exists() and bool(_read(real / STEP).get("keep_old"))


def keeps_old(root: Path, region: str) -> bool:
    """Whether the region keeps an old mesh: kept (:func:`kept_mesh`), or the region of before
    still waiting to be renamed as kept, its rename refused a moment (:func:`_keeping`)."""
    return kept_mesh(root, region) is not None or _keeping(_real(root, region))


def keeps_any_old(root: Path) -> bool:
    """Whether some region keeps an old mesh (:func:`keeps_old`), or may: one linked to a disk not
    connected, whose kept mesh cannot be seen."""
    for region in _region_ids(root):
        link = mesh_dir(root, region)
        if (is_folder_link(link) and not link.exists()) or keeps_old(root, region):
            return True
    return False


def kept_region(root: Path, folder: Path) -> str | None:
    """The region whose kept old mesh ``folder`` is (:func:`kept_dir`); None for any other: the
    one place that knows its name."""
    return next((r for r in installed(root) if kept_dir(root, r) == folder), None)


def present(root: Path, region: str) -> bool:
    """Whether anything of a region is on the disk: the region, or only its stage, the region of
    before that a stop left beside it, or its kept old mesh."""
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


def _rivers_waiting(root: Path, region: str) -> bool:
    """Whether the region's river masks wait whole in their stage, its marker written."""
    return (mesh_dir(root, region) / RIVERS_STAGE / MARKER).is_file()


def _waiting_stage(root: Path, region: str) -> Path | None:
    """The stage of the region's update waiting whole (:func:`staged_whole`): its own, else its
    river masks'."""
    for stage in (stage_dir(root, region), mesh_dir(root, region) / RIVERS_STAGE):
        if (stage / MARKER).is_file():
            return stage
    return None


def _hold(root: Path, region: str, why: str | None) -> None:
    """The refusal :func:`held` says, kept in the waiting stage's record, or forgotten (None) as
    the pilot installs the region again."""
    stage = _waiting_stage(root, region)
    record = _read(stage / STEP) if stage is not None else {}
    if stage is None or record.get("held") == why:
        return
    record.pop("held", None)
    _write(stage / STEP, {**record, "held": why} if why else record)


# --- what a region wants and has --------------------------------------------------------------


def unpack(path: Path, dest: Path, stop: threading.Event | None = None) -> int:
    """A zip's files into ``dest``, its top folder taken off; each written beside its place and
    renamed onto it whole, so that a stop leaves the file of before or the new one, never half of
    one. Each member's CRC is checked as it is read. Returns the files unpacked."""
    count = 0
    with zipfile.ZipFile(path) as zf:
        tops = {n.split("/")[0] for n in zf.namelist() if "/" in n}
        if len(tops) != 1:
            raise InstallError(f"{path.name}: {len(tops)} top folders, not 1")
        prefix = f"{next(iter(tops))}/"
        root = dest.resolve()
        for info in zf.infolist():
            if stop is not None and stop.is_set():
                raise CancelledError
            relative = info.filename[len(prefix) :]
            if info.is_dir() or not relative:
                continue
            target = (root / relative).resolve()
            if root not in target.parents:
                raise InstallError(f"{path.name}: {info.filename} would go outside the region")
            target.parent.mkdir(parents=True, exist_ok=True)
            part = target.with_name(f".{target.name}.part")
            with zf.open(info) as src, open(part, "wb") as out:
                shutil.copyfileobj(src, out, CHUNK)
            replace_file(part, target)
            count += 1
    if count == 0:
        raise InstallError(f"nothing in {path.name}")
    return count


# --- a region put in place, and what a stop left -----------------------------------------------


UPDATE_AGAIN = "try again, which downloads nothing more"
DELETE_AGAIN = "delete it again"
"""What the pilot does once the program holding a folder is closed (:func:`_in_use`): an update
tried again downloads nothing it has, a deletion is asked again."""


def _in_use(what: str, again: str, e: OSError) -> InstallError:
    """A folder a program holds open (Windows), said: close it, then ``again``. Never X-Plane:
    a region changes only with X-Plane not running."""
    which = " (File Explorer, an antivirus…)" if WINDOWS else ""
    return InstallError(
        f"another program holds {what} open{which}: close it, then {again} "
        f"(the disk refused it: {e.strerror or e})"
    )


def _rename(src: Path, dst: Path, what: str, again: str) -> None:
    """One folder renamed (tried again a moment on Windows, where a folder a program holds open
    cannot be), or :class:`InstallError` saying what holds it (:func:`_in_use`)."""
    try:
        replace_file(src, dst)
    except OSError as e:
        raise _in_use(what, again, e) from e


def _swap_in(
    new: Path,
    real: Path,
    what: str,
    touch: Sequence[str] = (),
    beside: Path | None = None,
    again: str = UPDATE_AGAIN,
) -> bool:
    """``new`` put in ``real``'s place with one rename, the one of before renamed aside first
    (:func:`_old_dir`), put back where the rename is refused, then kept or deleted
    (:func:`_settle_old`): a start finds the one or the other, whole. ``real`` and its ``touch``
    folders then dated now, what the next start's set-up compares (``region._fingerprints``); the
    one of before keeps its dates. The one swap of a region's stage, of its river masks' and of
    its kept old mesh put back (:func:`_kept_back`) alike; :class:`InstallError` when a program
    holds a folder open, saying what to do once it is closed (``again``, an update's by default).
    ``beside``: where the one of before is set aside, out of the region's own folder for its river
    masks (:func:`_set_aside`). Whether the one of before was kept. The lock held."""
    old = _old_dir(real)
    _settle_old(real, beside)  # one an earlier swap left: kept or deleted as its record says
    if real.exists():
        _rename(real, old, what, again)
    try:
        _rename(new, real, what, again)
    except InstallError:
        if old.exists() and not real.exists():
            replace_file(old, real)  # the one of before back, as it was
        raise
    fsync_dir(real.parent)
    now = time.time()
    for path in (real, *(real / sub for sub in touch)):
        with contextlib.suppress(OSError):
            os.utime(path, (now, now))
    return _settle_old(real, beside)


def _settle_old(real: Path, beside: Path | None = None) -> bool:
    """The one of before, once its successor is in ``real``'s place: kept as the region's old mesh
    (:func:`kept_dir`) where the pilot said so, the answer its stage's record carried into the
    region with the swap (``keep_old``), else deleted (:func:`_discard`); that record dropped
    last, so that a stop between leaves the answer to the next :func:`_repair`. One kept mesh per
    region: the one kept before is set aside first and deleted only once the new one has its
    place; a rename refused a moment (Windows) puts it back and leaves the one of before and the
    record for the next settle, the region keeping a kept mesh all along. The one way of a swap
    and of a repair after a stop between their renames; whether it was kept. The lock held."""
    old = _old_dir(real)
    kept = False
    if _keeping(real):
        place = _kept_of(real)
        try:
            before = _set_aside(place) if place.exists() else None
        except OSError:  # held a moment: kept at the next settle
            return False
        try:
            replace_file(old, place)
        except OSError:  # held a moment: the one kept before back, this one kept at the next settle
            if before is not None:
                replace_file(before, place)
            return False
        fsync_dir(real.parent)
        if before is not None:
            _delete_aside(before)
        kept = True
    else:
        _discard(old, beside)
    with contextlib.suppress(OSError):  # a disk that answers otherwise: tried at the next settle
        (real / STEP).unlink(missing_ok=True)
    return kept


DATED = ("Earth nav data", "terrain", "terrain-lists")
"""A region's folders a swap dates now with the region (:func:`_swap_in`): what the next start's
set-up compares (``region._fingerprints``)."""


def put_in_place(root: Path, region: str, log: Log = print) -> bool:
    """A whole stage (its marker written) put in the region's place (:func:`_swap_in`), the region
    of before kept or deleted as its record says (:func:`_settle_old`), then the overlays that
    waited with it unpacked (:func:`_unpack_waiting`). False, nothing done, where no whole stage
    waits. The caller says whether it may: Live stopped and X-Plane not running, or a region not
    installed yet."""
    with _SWAP:
        stage = stage_dir(root, region)
        if not (stage / MARKER).is_file():
            return False
        real = _real(root, region)
        if _swap_in(stage, real, real.name, touch=DATED):
            log(f"  the mesh of before of {region} kept beside it, {_kept_of(real).name}")
    _unpack_waiting(root, region, log)
    return True


def put_rivers_in_place(root: Path, region: str) -> bool:
    """A region's river masks waiting whole in their stage (its marker written) put in place as
    ``rivers`` (:func:`_swap_in`), then recorded in the region's marker, last; the stage deleted.
    False, nothing done, where none wait. The caller says whether it may, as for a region: Live
    stopped and X-Plane not running, since the next start's set-up makes the region's terrain
    files again for them, and a start with X-Plane running on a region changed is refused."""
    with _SWAP:
        folder = mesh_dir(root, region)
        beside = _real(root, region).parent  # what is set aside goes there, out of the region
        stage = folder / RIVERS_STAGE
        done = _read(stage / MARKER)
        if not done:
            return False
        if (stage / RIVERS).is_dir():
            what = f"the river masks of {region}"
            _swap_in(stage / RIVERS, folder / RIVERS, what, beside=beside)
        elif not (folder / RIVERS).is_dir():  # neither here nor there: downloaded again
            _discard(stage, beside)
            return False
        # else a stop between their rename and their record: in place already
        marker = _read(folder / MARKER)
        have = marker.get("zips") or {}
        if any(have.get(p) != s for p, s in done["zips"].items()):  # else recorded before a stop
            size = int(marker.get("size") or 0) + done["adds"]  # :meth:`Installer._rivers_done`
            _write(folder / MARKER, {**marker, "zips": {**have, **done["zips"]}, "size": size})
        _discard(stage, beside)
    return True


def _unpack_waiting(root: Path, region: str, log: Log) -> None:
    """The overlays an update downloaded, unpacked once its region is in place, in the list's order:
    new roads, forests and buildings never stand on the mesh of before. One whose zip is gone is
    left to the next install, which downloads it again."""
    folder = mesh_dir(root, region)
    marker = _read(folder / MARKER)
    waiting = dict(marker.get("overlays_waiting") or {})
    if not waiting:
        return
    download = download_dir(root, region)
    pack = overlay_pack(root)
    pack.mkdir(parents=True, exist_ok=True)
    done = 0
    for path, sha in waiting.items():
        zipped = download / _download_name(path, sha)
        if not zipped.is_file():
            continue
        try:
            unpack(zipped, pack)
        except OSError:
            raise
        except Exception as e:  # a zip that cannot be unpacked: downloaded again
            name = path.rsplit("/", 1)[-1]
            log(f"  {name} could not be unpacked ({e}): it is downloaded again the next time")
            zipped.unlink(missing_ok=True)
            continue
        record = _read(pack / OVERLAY_RECORD)
        record[path] = sha
        _write(pack / OVERLAY_RECORD, record)
        zipped.unlink(missing_ok=True)
        done += 1
    marker.pop("overlays_waiting", None)
    _write(folder / MARKER, marker)
    shutil.rmtree(download, ignore_errors=True)
    log(f"  {done} overlay zips of {region} unpacked with it")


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


def _discard(path: Path, beside: Path | None = None, *, wait: bool = False) -> None:
    """A stage, or a region or river masks of before, deleted, the one way: set aside
    (:func:`_aside`), then deleted, in the background (hundreds of thousands of files take a
    minute or more, which a start waits for nowhere), or before returning with ``wait``, where
    the room they leave is counted next (:func:`_drop_stale`)."""
    aside = _aside(path, beside)
    if aside is not None:
        (_delete if wait else _delete_aside)(aside)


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
    stage or the region of before (those of a region on another disk are beside it there)."""
    ids = set()
    with contextlib.suppress(OSError):
        for entry in os.scandir(regions_dir(root)):
            m = re.fullmatch(r"\.?z_osxp_([a-z0-9_]+)(\.(?:new|old)(?:\.\d+)?)?", entry.name)
            if m and (entry.name.startswith("z_") or m.group(2)):
                ids.add(m.group(1))
    return ids


def _repair(real: Path, log: Log, what: str) -> bool:
    """What a stop or a power cut left beside ``real`` made right: the one of before renamed aside
    whose successor never took its place put back; one left beside its successor kept or deleted
    as the stage's record says (:func:`_settle_old`, a stop between the two renames and the one
    that keeps it), that record then dropped: a region in place never holds one (the stage keeps
    it until then, a refused swap downloading nothing). False where it could not be put back. The
    lock held."""
    old = _old_dir(real)
    if not real.exists() and old.exists():
        try:
            replace_file(old, real)
        except OSError as e:
            log(f"{what} could not be put back: {e}")
            return False
        log(f"{what}: put back as it was before its update")
    elif real.exists() and _settle_old(real):
        log(f"{what}: the mesh of before kept beside it")
    return True


def settle(root: Path, log: Log = print, *, swap: bool, only: Iterable[str] | None = None) -> None:
    """What a stop or a power cut left, made right (:func:`_repair`), for each region and for its
    river masks; with ``swap`` (Live stopped and X-Plane not running), each whole stage put in its
    region's place and the overlays that waited with it unpacked, then the river masks waiting
    whole put in place. At an install's start, as Live's window opens (``swap`` False) and at
    Live's start, before anything reads the regions."""
    for region in sorted(only if only is not None else _region_ids(root)):
        real = _real(root, region)
        with _SWAP:
            if not _repair(real, log, f"OrthoStudio XP's region {region}"):
                continue
            _repair(real / RIVERS, log, f"the river masks of {region}")
        if not swap:
            continue
        try:
            if put_in_place(root, region, log):
                log(f"OrthoStudio XP's region {region}: its update put in place")
            else:
                _unpack_waiting(root, region, log)  # a stop after it took its place
            if put_rivers_in_place(root, region):
                log(f"OrthoStudio XP's region {region}: its river masks put in place")
        except (InstallError, OSError) as e:
            log(f"OrthoStudio XP's region {region}: its update waits ({e})")
            with contextlib.suppress(OSError):
                _hold(root, region, str(e))  # the window says why


def _set_aside_whole(path: Path) -> Path:
    """``path`` set aside to be deleted in one rename (:func:`_set_aside`), or
    :class:`InstallError` saying what holds it open: nothing deleted then."""
    try:
        return _set_aside(path)
    except OSError as e:
        raise _in_use(path.name, DELETE_AGAIN, e) from e


def remove(root: Path, region: str, squares: Sequence[tuple[int, int]], log: Log = print) -> None:
    """The region's Delete: its installed mesh deleted. Where it keeps an old mesh
    (:func:`keeps_old`), that one takes its place (:func:`_kept_back`), the overlays staying. Else
    the region deleted from the disk (the folder a link leads to too, a link or a junction), its
    overlays out of the overlay pack, and what an install of it left behind: its stage, the region
    of before, its downloads. Set aside first, in one rename (:func:`_set_aside_whole`, refused
    while a program holds it open: nothing deleted then), then deleted in the background: never
    half a region left that a start would take, and no request waiting a minute for it. A region
    of which only a stage or the region of before is left is deleted too. A region on another disk
    keeps a link within reach of Live's ``regions`` folder, set aside there too, until what was set
    aside beside it is deleted (:func:`take_up_deletions`)."""
    if keeps_old(root, region):
        _kept_back(root, region, log)
        return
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
    # longer names, which an install of the region downloads again over them, never a record naming
    # files that are gone (that region's roads and forests then missing for good)
    record = _read(pack / OVERLAY_RECORD)
    if record:
        others = {k: v for k, v in record.items() if not k.startswith(f"{region}/")}
        _write(pack / OVERLAY_RECORD, others)
    gone = 0
    for lat, lon in squares:
        tens = f"{lat // 10 * 10:+03d}{lon // 10 * 10:+04d}"
        dsf = pack / "Earth nav data" / tens / f"{lat:+03d}{lon:+04d}.dsf"
        with contextlib.suppress(FileNotFoundError):
            dsf.unlink()
            gone += 1
    _forget_list(root, folder, kept)
    log(f"OrthoStudio XP's region {region} deleted, and {gone} of its overlays")


def _kept_back(root: Path, region: str, log: Log) -> None:
    """The region's Delete where it keeps an old mesh (:func:`remove`): the reverse of the update
    that kept it, by the same swap (:func:`_swap_in`). The kept mesh renamed into the region's
    place, its marker with it (its release: the window offers its Update again), dated now for the
    next start's set-up; the installed mesh renamed aside first, then deleted in the background,
    no record keeping it (:func:`_settle_old`). A stop or a power cut between the renames leaves
    what the next opening makes right (:func:`_repair`): the installed mesh back and the old one
    still kept, or the old one in place and the other deleted. Its stage and its downloads go too,
    the stage made not whole first: never put in place over the old mesh at a later start, with
    an answer that would delete it. The overlays stay, which both meshes have. :class:`InstallError`
    where a program holds a folder open: nothing deleted then, an update waiting whole again."""
    folder = mesh_dir(root, region)
    real = _real(root, region)
    with _SWAP:
        stage = stage_dir(root, region)
        waiting = _read(stage / MARKER)
        (stage / MARKER).unlink(missing_ok=True)
        try:
            _swap_in(_kept_of(real), real, real.name, touch=DATED, again=DELETE_AGAIN)
        except InstallError:
            if waiting:  # refused, nothing deleted: the update waiting is whole again
                _write(stage / MARKER, waiting)
            raise
        _discard(stage)
    shutil.rmtree(download_dir(root, region), ignore_errors=True)
    _forget_list(root, folder, _kept_of(real))
    log(f"the new mesh of OrthoStudio XP's region {region} deleted, its old mesh back in its place")


def _forget_list(root: Path, *folders: Path) -> None:
    """The lists of textures Live kept for these folders (``names.region_list_file``) deleted:
    a folder deleted leaves none behind."""
    from orthostudio.live.names import region_list_file

    for folder in folders:
        region_list_file(lists_dir(root), folder).unlink(missing_ok=True)


def remove_kept(root: Path, region: str, *, wait: bool = False, log: Log = print) -> None:
    """A region's kept old mesh deleted from the disk (:func:`kept_dir`), alone: the region, its
    stage, its downloads and the overlays of the overlay pack stay, which its new mesh has too.
    Set aside first, in one rename (:func:`_set_aside_whole`, refused while a program holds it
    open: nothing deleted then; never taken for a kept mesh), then deleted in the background, or
    before returning with ``wait``: the room an update makes is counted once it is free
    (:meth:`Installer._make_room`). The caller says whether it may (``LiveControl._deleting``,
    ``Installer.may_swap``). The window's Delete on the kept mesh's line, and its « Delete the kept
    old one and install the new one »."""
    folder = kept_dir(root, region)
    with _SWAP:
        if not folder.exists():
            return
        aside = _set_aside_whole(folder)
    _forget_list(root, folder)
    if wait:
        _delete(aside)
    else:
        _delete_aside(aside)
    log(f"the old mesh of OrthoStudio XP's region {region} deleted")
