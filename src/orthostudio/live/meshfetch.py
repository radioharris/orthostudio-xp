# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Live's own mesh downloaded square by square as X-Plane comes.

A square of Live's mesh (its region from Live's map, ``meshmap``; its files in that region's list
on the host, ``meshstore``) is downloaded when X-Plane is about to need it: X-Plane's window and
:data:`AHEAD` squares round it, nearest first, then the SimBrief route while Live follows one
(``Streamer._want``); unless the pack gives its ground otherwise (``wants``, the streamer's word:
the pilot's own tile, another tool's mesh, a square put in front of Live, a region already on the
disk), or its files are there and current with every kind Live takes (``meshstore.due``). One GET
a file, checked against the list (``meshstore.fetch``). A failure is classed once
(``meshstore.failure``) and met by one rule (:meth:`MeshFetcher._fell`): a file of the square's own
missing or damaged, or any failure of a square that failed already since a file of it came (the
pause before was its, or it backs off), backs that square alone off, 10 s doubled up to 300 s
(``names.FAIL_RETRY_S``); any other pauses every download, 10 s doubled up to 60 s
(:data:`PAUSE_S`), said once, a square backing off for such a failure let go (another failing so
too, it was the host), the nearest square tried first when the pause ends; the first file that
comes, or a whole pass with no failure, ends it. Either reason is kept for the notice
(:meth:`why`).
Once files of a square are in place the streamer is told (``arrived``): the region's list grows
and the square is made again, which only adds what the pack lacks, its DSF last
(``names.Names.make``). A region a released Live installed is read by square at Live's next start
with X-Plane not running (``meshstore.settle``) before anything comes into it.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from pathlib import Path

from . import meshstore
from .aoregions import MARKER
from .geo import tile_name
from .meshmap import region_of
from .names import FAIL_RETRY_MAX_S, FAIL_RETRY_S

Square = tuple[int, int]
Log = Callable[[str], None]

AHEAD = 2
"""The squares downloaded round X-Plane's window: one farther than those whose files are made
(``names.RING``), so that a square's mesh is there before its files are wanted."""
IDLE_S = 30.0  # nothing to download: looked at again after this, or as soon as the target moves
PAUSE_S, PAUSE_MAX_S = 10.0, 60.0  # every download paused while the host fails for every file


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
        held: Mapping[str, Collection[Square]] | None = None,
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
        self.held = held or {}
        self.log = log
        self._lists: dict[str, dict] = {}  # each region's list, once read
        self._markers: dict[str, tuple[int, dict]] = {}  # each region's marker, by its time
        self.target: list[Square] = []
        # square: [next try, tries, why, its file's own], a square backing off alone (_fell)
        self.failing: dict[Square, list] = {}
        self.outage: list | None = None  # [next try, pause, why, the square that failed] (_paused)
        self.fetched = 0  # squares whose files came, for the log and the tests
        self._cond = threading.Condition()
        self._stop = False
        self._thread: threading.Thread | None = None

    # --- what a square is -------------------------------------------------------------------

    def region_of(self, square: Square) -> str | None:
        """The region of Live's own mesh ``square`` comes from: the one that held it as the pack
        was set up (:attr:`held`), else the one of Live's map (``meshmap``), whose list says
        whether it has it; None where none the pack streams onto has it (the open sea, a region
        kept old in its place), or where its region is not read by square yet (a released Live's,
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
                listed = meshstore.region_list(self.root, self.host, region, self.client, self.url)
            self._lists[region] = listed
        return listed.get(tile_name(*square), {})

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

    def why(self, square: Square) -> str | None:
        """Why ``square``'s files did not come, while they are still for the pack: its file's last
        failure, else the host's while every download waits, in the pilot's words
        (``meshstore.why``)."""
        with self._cond:
            failing = self.failing.get(square) or self.outage
        return None if failing is None or not self.offers(square) else failing[2]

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
        """The nearest square of ``target`` with files due downloaded, those backing off left: how
        long to wait before the next look (0: at once)."""
        now = time.monotonic()
        with self._cond:
            outage = self.outage
        if outage is not None and outage[0] > now:  # the host fails for every file: all wait
            return outage[0] - now
        wait = IDLE_S
        for square in target:
            with self._cond:
                if self._stop:
                    return 0.0
                failing = self.failing.get(square)
            left = 0.0 if failing is None else failing[0] - time.monotonic()
            if left > 0:
                wait = min(wait, left)
            elif self._one(square):
                return 0.0
        self._over()  # a whole pass with no failure: the host is not known to fail any more
        return wait

    def _one(self, square: Square) -> bool:
        """``square``'s due files downloaded where it has some, a kind at a time, its mesh first
        (``meshstore.wanted_kinds``): whether something came, or failed (:meth:`_fell`). What
        came is taken in even where a kind after it fails (its river masks, say)."""
        came = meshstore.Came([], [])
        t0 = time.monotonic()
        region = self.region_of(square)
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
                )
                came.placed.extend(got.placed)
                came.kept.extend(got.kept)
        except Exception as e:  # never the end of the downloads: said, tried again later
            self._fell(square, e)
            failed = True
        else:
            failed = False
            if came.placed or came.kept:
                self._came()
                mb, name = sum(listed[k].size for k in kinds) / 1e6, tile_name(*square)
                self.log(
                    f"  {' and '.join(kinds)} of square {name} downloaded ({region}): "
                    f"{mb:.1f} MB in {time.monotonic() - t0:.1f} s"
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
        """The one rule of a square that failed, its failure classed once
        (``meshstore.failure``): a file of its own missing or come damaged, or any failure of a
        square that failed already since a file of it came (the pause before was its, or it backs
        off: a 5xx or a refused key on that file alone, a path the disk refuses), backs that square
        alone off (:meth:`_failed`), the others going on; any other pauses every download
        (:meth:`_paused`)."""
        why, kind = meshstore.why(e), meshstore.failure(e)
        with self._cond:
            again = square in self.failing or (self.outage is not None and self.outage[3] == square)
        if kind == meshstore.FILE or again:
            self._failed(square, why, own=kind == meshstore.FILE)
        else:
            self._paused(square, why)

    def _paused(self, square: Square, why: str) -> None:
        """A failure of every file, ``square``'s (the host out of reach, busy or refusing Live's
        key, a full disk, a list that does not read): every download waits, :data:`PAUSE_S`
        doubled up to :data:`PAUSE_MAX_S`, said once an outage. A square backing off alone for
        such a failure is let go: another failing so too, it was the host's."""
        now = time.monotonic()
        with self._cond:
            first = self.outage is None
            pause = PAUSE_S if first else min(PAUSE_MAX_S, self.outage[1] * 2)  # type: ignore[index]
            self.outage = [now + pause, pause, why, square]
            for other in [sq for sq, f in self.failing.items() if not f[3]]:
                del self.failing[other]
        if first:
            self.log(f"  {why}: the mesh downloads wait, tried again in {pause:.0f} s")

    def _came(self) -> None:
        """A file came: the host answers again (:meth:`_over`), the downloads going on from the
        nearest square."""
        with self._cond:
            self.fetched += 1
        if self._over():
            self.log("  the server answers again: the mesh downloads go on, the nearest first")

    def _over(self) -> bool:
        """The outage over, its reason no longer said: whether there was one. A square backing
        off alone stays so: its file is still damaged, missing or refused."""
        with self._cond:
            back, self.outage = self.outage is not None, None
        return back

    def _failed(self, square: Square, why: str, own: bool) -> None:
        """``square`` backing off alone, 10 s doubled up to 300 s; ``own``: for a file of its own
        missing or damaged, which no pause of the host lets go (:meth:`_paused`)."""
        now = time.monotonic()
        with self._cond:
            _, tries, *_ = self.failing.get(square, [now, 0, "", own])
            wait = min(FAIL_RETRY_MAX_S, FAIL_RETRY_S * 2**tries)
            self.failing[square] = [now + wait, tries + 1, why, own]
        if tries == 0:
            self.log(
                f"  the mesh of square {tile_name(*square)} could not be downloaded ({why}): tried "
                f"again in {wait:.0f} s"
            )
