# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Live's own mesh downloaded square by square as X-Plane comes.

A square of Live's mesh (its region from Live's map, ``meshmap``; its files in that region's list
on the host, ``meshstore``) is downloaded when X-Plane is about to need it: every square within the
reach of its textures (``streamer.PLACEHOLDER_KM``), X-Plane's window first, nearest first, then
the SimBrief route while Live follows one (``Streamer._want``); unless the pack gives its ground
otherwise (``wants``, the streamer's word: the pilot's own tile, another tool's mesh, a square put
in front of Live, a region already on the disk), or its files are there and current with every kind
Live takes (``meshstore.due``). One GET a file, checked against the list (``meshstore.fetch``). A
failure is met by one rule, written at :meth:`MeshFetcher._fell`; its reason is kept for the notice
(:meth:`MeshFetcher.why`). Once files of a square are in place the streamer is told (``arrived``):
the region's list grows and the square is made again, which only adds what the pack lacks, its DSF
last (``names.Names.make``). A region a released Live installed is read by square at Live's next
start with X-Plane not running (``meshstore.settle``) before anything comes into it.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

from . import meshstore
from .aoregions import MARKER
from .geo import tile_name
from .meshmap import region_of
from .names import FAIL_RETRY_MAX_S, FAIL_RETRY_S

Square = tuple[int, int]
Log = Callable[[str], None]

IDLE_S = 30.0  # nothing to download: looked at again after this, or as soon as the target moves
PAUSE_MAX_S = 60.0  # every download's longest wait (MeshFetcher._fell)


class Backoff(NamedTuple):
    """A square waiting alone (:meth:`MeshFetcher._fell`): until when, after how many tries, why."""

    until: float
    tries: int
    why: str


class Outage(NamedTuple):
    """Every download waiting (:meth:`MeshFetcher._fell`): until when, for how long this time,
    why, whether the host is asked before any square when it ends (not for our disk), and whether
    the wait still holds (else over, its doubling kept until a file comes)."""

    until: float
    pause: float
    why: str
    ask: bool
    holds: bool


class MeshFetcher:
    """The squares X-Plane is about to need downloaded, nearest first (the module's docstring), on
    a thread of its own. ``regions``: the regions of Live's own mesh the pack streams onto, by id
    ({"eur": its folder}); ``kinds``: what Live takes (``meshstore.wanted_kinds``). :meth:`want`
    says which squares, in their order; :meth:`offers` whether Live's mesh of a square is for the
    pack (a start waits for it, ``Streamer.squares_left``), :meth:`rivers_coming` whether its river
    masks are still to come, :meth:`why` why it did not come."""

    def __init__(
        self,
        root: Path,
        host: meshstore.Host,
        regions: Mapping[str, Path],
        client,
        url: str,
        kinds: Sequence[str],
        *,
        wants: Callable[[Square], bool] = lambda square: True,
        arrived: Callable[[Path, Square, list[str]], None] = lambda folder, square, came: None,
        held: Mapping[str, Collection[Square]],
        log: Log = print,
    ):
        self.root = root
        self.host = host
        self.regions = {
            region: folder for region, folder in regions.items() if region in host.lists
        }
        self.client = client
        self.url = url
        self.kinds = tuple(kinds)
        self.wants = wants
        self.arrived = arrived
        # what each region held as the pack was set up (region.pack_held), by its folder
        self.held = held
        self.log = log
        self._lists: dict[str, dict] = {}  # each region's list, once read
        self._lists_waiting: dict[str, Backoff] = {}  # a region whose list does not read
        self._markers: dict[str, tuple[int, dict]] = {}  # each region's marker, by its time
        self.target: list[Square] = []
        self.failing: dict[Square, Backoff] = {}  # the squares waiting alone (_fell)
        self._bytes_at: dict[Square, float] = {}  # when bytes of a square last came (came_at)
        self.bytes = 0  # every byte of the mesh come since the start (_bytes_came)
        self.outage: Outage | None = None  # every download waiting (_fell)
        self.now = time.monotonic  # the clock of every wait (a test's own)
        self._cond = threading.Condition()
        self._stop = False
        self._thread: threading.Thread | None = None

    # --- what a square is -------------------------------------------------------------------

    def region_of(self, square: Square) -> str | None:
        """The region of Live's own mesh ``square`` comes from: the one that held it as the pack
        was set up (:attr:`held`), else the one of Live's map (``meshmap``), whose list says
        whether it has it; None where none the pack streams onto has it (the open sea, a region
        switched off), or where its region is not read by square yet (a released Live's,
        at the next start with X-Plane not running: ``meshstore.unread``), whose squares the pack
        has as they are."""
        region = next(
            (r for r, f in self.regions.items() if square in self.held.get(str(f), ())), None
        )
        if region is None:
            mapped = region_of(square[0] + 0.5, square[1] + 0.5)
            region = mapped if mapped in self.regions else None
        if region is None or meshstore.unread(self._marker(region)):
            return None
        return region

    def _listed(self, square: Square, read: bool) -> dict | None:
        """The files of ``square`` in its region's list ({} where it has none): the copy kept
        (``meshstore.kept_list``), else the host's, which only this thread asks (``read``), never
        the streamer's threads; None while it is not read yet."""
        region = self.region_of(square)
        if region is None:
            return {}
        listed = self._lists.get(region)
        if listed is None:
            listed = meshstore.kept_list(self.root, self.host, region)
            if listed is None and not read:
                return None
            if listed is None:
                listed = self._region_list(region)
            self._lists[region] = listed
        return listed.get(tile_name(*square), {})

    def _region_list(self, region: str) -> dict:
        """The region's list read from the host, the one place lists are fetched in flight: one
        that does not read (``meshstore.ListError``) makes the whole region wait as one, 10 s
        doubled up to 300 s, no square of it asking the list again meanwhile."""
        waiting = self._lists_waiting.get(region)
        if waiting is not None and waiting.until > self.now():
            raise meshstore.ListError(waiting.why)
        try:
            listed = meshstore.region_list(self.root, self.host, region, self.client, self.url)
        except meshstore.ListError as e:
            tries = 0 if waiting is None else waiting.tries
            wait = min(FAIL_RETRY_MAX_S, FAIL_RETRY_S * 2**tries)
            self._lists_waiting[region] = Backoff(self.now() + wait, tries + 1, str(e))
            raise
        self._lists_waiting.pop(region, None)
        return listed

    def _marker(self, region: str) -> dict:
        """The region's marker, read again only when its file changed: its time, its size and its
        number on the disk (a new file at each write), a disk of coarse times (HFS+, FAT32) too."""
        folder = self.regions.get(region)
        if folder is None:
            return {}
        try:
            st = os.stat(folder / MARKER)
        except OSError:
            return {}
        stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
        kept = self._markers.get(region)
        if kept is None or kept[0] != stamp:
            kept = self._markers[region] = (stamp, meshstore.read_marker(folder))
        return kept[1]

    def offers(self, square: Square) -> bool:
        """Whether Live's mesh of ``square`` is for the pack: its region's list gives it (or is not
        read yet: it may), and the pack takes its ground from Live's mesh there (``wants``)."""
        listed = self._listed(square, read=False)
        return (listed is None or "mesh" in listed) and self.wants(square)

    def due(self, square: Square, read: bool = False) -> list[str]:
        """The kinds of ``square``'s files to download (``meshstore.due``), for the pack only."""
        listed = self._listed(square, read)
        if not listed or not self.wants(square):
            return []
        marker = self._marker(self.region_of(square) or "")
        return meshstore.due(meshstore.known(marker, tile_name(*square)), listed, self.kinds)

    def rivers_coming(self, square: Square) -> bool:
        """Whether ``square``'s river masks are still to come: Live takes them (soft banks), its
        list has some or is not read yet (it may), and its region has none on the disk. Its rivers'
        terrain files and its DSF wait for them (``names.Names.make``)."""
        listed = self._listed(square, read=False)
        if "rivers" not in self.kinds or (listed is not None and "rivers" not in listed):
            return False
        squares = self._marker(self.region_of(square) or "").get("squares") or {}
        return "rivers" not in squares.get(tile_name(*square), {})

    def _bytes_came(self, square: Square, n: int) -> None:
        """``n`` bytes of ``square``'s files came: when (:meth:`came_at`), and how many in all
        (:attr:`bytes`, which the download rate counts with the photos')."""
        self._bytes_at[square] = time.time()
        self.bytes += n

    def came_at(self, square: Square) -> float:
        """When bytes of ``square``'s files last came (``time.time``), 0 if none ever: a start
        waits for its squares' mesh while it comes (``Streamer.squares_left``)."""
        return self._bytes_at.get(square, 0.0)

    def why(self, square: Square) -> str | None:
        """Why ``square``'s files did not come, while they are still for the pack: its file's last
        failure, else the host's while every download waits, in the pilot's words
        (``meshstore.why``)."""
        with self._cond:
            outage = self.outage if self.outage is not None and self.outage.holds else None
            failing = self.failing.get(square) or outage
        return None if failing is None or not self.offers(square) else failing.why

    # --- the thread ---------------------------------------------------------------------------

    def want(self, squares: Iterable[Square]) -> None:
        """The squares to download, in their order (those X-Plane needs first)."""
        squares = list(dict.fromkeys(squares))
        with self._cond:
            if squares != self.target:
                self.target = squares
                self._cond.notify_all()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="live-mesh", daemon=True)
        self._thread.start()

    def close(self) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=10.0)

    def _run(self) -> None:
        while True:
            with self._cond:
                if self._stop:
                    return
                target = list(self.target)
            wait = self._step(target)
            if wait > 0:
                with self._cond:
                    if not self._stop and self.target == target:
                        self._cond.wait(timeout=wait)

    def _step(self, target: Sequence[Square]) -> float:
        """The nearest square of ``target`` with files due downloaded, those waiting alone left,
        none while every download waits (:meth:`_fell`): how long to wait before the next look
        (0: at once)."""
        with self._cond:
            outage = self.outage
        if outage is not None and outage.holds:
            if outage.until > self.now():
                return outage.until - self.now()
            if outage.ask and not meshstore.answers(self.client, self.url):
                self._paused(outage.why, ask=True)
                return 0.0
            self._answered()
        wait = IDLE_S
        for square in target:
            with self._cond:
                if self._stop:
                    return 0.0
                failing = self.failing.get(square)
            left = 0.0 if failing is None else failing.until - self.now()
            if left > 0:
                wait = min(wait, left)
            elif self._one(square):
                return 0.0
        return wait

    def _one(self, square: Square) -> bool:
        """``square``'s due files downloaded where it has some, a kind at a time, its mesh first
        (``meshstore.wanted_kinds``): whether something came, or failed (:meth:`_fell`). What
        came is taken in even where a kind after it fails (its river masks, say)."""
        came = meshstore.Came([], [])
        t0 = self.now()
        region = self.region_of(square)
        before = self._bytes_at.get(square)  # the bytes of a file that fails are no progress
        try:
            kinds = self.due(square, read=True)
            listed = self._listed(square, read=True) or {}
            for kind in kinds:
                got = meshstore.fetch(
                    self.root,
                    self.host,
                    region,  # type: ignore[arg-type]
                    tile_name(*square),
                    listed,
                    [kind],
                    self.client,
                    self.url,
                    on_bytes=lambda n: self._bytes_came(square, n),
                )
                came.placed.extend(got.placed)
                came.kept.extend(got.kept)
        except Exception as e:  # never the end of the downloads: said, tried again later
            if before is None:
                self._bytes_at.pop(square, None)
            else:
                self._bytes_at[square] = before
            self._fell(square, e)
            failed = True
        else:
            failed = False
            if came.placed or came.kept:
                self._came()
                mb, name = sum(listed[k].size for k in kinds) / 1e6, tile_name(*square)
                self.log(
                    f"  {' and '.join(kinds)} of square {name} downloaded ({region}): "
                    f"{mb:.1f} MB in {self.now() - t0:.1f} s"
                    + (", kept for Live's next start with X-Plane closed" if came.kept else "")
                )
            with self._cond:
                self.failing.pop(square, None)
        if came.placed:
            try:
                self.arrived(self.regions[region], square, came.placed)  # type: ignore[index]
            except Exception as e:  # its files made as they are: said, never the downloads' end
                self.log(f"  square {tile_name(*square)}'s files not taken in: {e!r}")
        return failed or bool(came.placed or came.kept)

    def _fell(self, square: Square, e: BaseException) -> None:
        """The one rule of a square that failed, its failure classed by ``meshstore.failure``.
        Its file's own fault (missing on the host, of another size or fingerprint, a zip that does
        not read, its region's list that does not read, the region then waiting as one,
        :meth:`_region_list`): the square waits alone (:meth:`_wait_alone`). Our disk full or
        refusing: every download waits (:meth:`_paused`), nothing asked of the host. Any other:
        the host's entry is read once (``meshstore.answers``); answering, the failure is the
        square's, which waits alone; not, the host is down: every download waits, 10 s doubled up
        to :data:`PAUSE_MAX_S`, said once, the entry asked again after each wait before any square
        (:meth:`_step`), its answer ending the wait (:meth:`_answered`), the squares going on
        nearest first. A wait of another cause is a new one. A square waiting alone waits 10 s
        doubled up to 300 s, said at its first failure, the others going on. Only a file that comes
        forgets the doubling and ends the outage, said (:meth:`_came`): a line that cuts every big
        file while its entry answers waits longer each time."""
        why, kind = meshstore.why(e), meshstore.failure(e)
        if kind == meshstore.DISK:
            self._paused(why, ask=False)
        elif kind == meshstore.FILE or meshstore.answers(self.client, self.url):
            self._wait_alone(square, why)
        else:
            self._paused(why, ask=True)

    def _paused(self, why: str, ask: bool) -> None:
        """Every download waits (:meth:`_fell`), the wait doubled while it lasts."""
        now = self.now()
        with self._cond:
            was = self.outage
            first = was is None or was.ask != ask
            pause = FAIL_RETRY_S if first else min(PAUSE_MAX_S, was.pause * 2)  # type: ignore[union-attr]
            self.outage = Outage(now + pause, pause, why, ask, True)
        if first:
            self.log(f"  {why}: the mesh downloads wait, tried again in {pause:.0f} s")

    def _wait_alone(self, square: Square, why: str) -> None:
        """``square`` waits alone (:meth:`_fell`)."""
        now = self.now()
        with self._cond:
            had = self.failing.get(square)
            tries = 0 if had is None else had.tries
            wait = min(FAIL_RETRY_MAX_S, FAIL_RETRY_S * 2**tries)
            self.failing[square] = Backoff(now + wait, tries + 1, why)
        if had is None:
            self.log(
                f"  the mesh of square {tile_name(*square)} could not be downloaded ({why}): tried "
                f"again in {wait:.0f} s"
            )

    def _answered(self) -> None:
        """The host answers again, or our disk's wait is over (:meth:`_fell`): the wait ends, its
        doubling kept until a file comes."""
        with self._cond:
            if self.outage is not None:
                self.outage = self.outage._replace(holds=False)

    def _came(self) -> None:
        """A file came (:meth:`_fell`): any outage over, said, its doubling forgotten."""
        with self._cond:
            was, self.outage = self.outage, None
        if was is not None:
            what = "the server answers again" if was.ask else "the disk takes files again"
            self.log(f"  {what}: the mesh downloads go on, the nearest first")
