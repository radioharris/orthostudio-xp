# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Live's own mesh downloaded square by square as X-Plane comes.

A square of Live's mesh (its region from Live's map, ``meshmap``; its files in that region's list
on the host, ``meshstore``) is downloaded when X-Plane is about to need it: X-Plane's window and
:data:`AHEAD` squares round it, nearest first, then the SimBrief route while Live follows one
(``Streamer._want``); unless the pack gives its ground otherwise (``wants``, the streamer's word:
the pilot's own tile, another tool's mesh, a square put in front of Live, a region already on the
disk), or its files are there and current with every kind Live takes (``meshstore.due``). One GET
a file, checked against the list (``meshstore.fetch``); a square that fails is tried again 10 s
later, doubled up to 300 s (``names.FAIL_RETRY_S``), the reason kept for the notice (:meth:`why`).
Once files of a square are in place the streamer is told (``arrived``): the region's list grows
and the square is made again, which only adds what the pack lacks, its DSF last
(``names.Names.make``). A region a released Live installed is read by square at Live's next start
with X-Plane not running (``meshstore.settle``) before anything comes into it.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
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
        self.log = log
        self._lists: dict[str, dict] = {}  # each region's list, once read
        self._markers: dict[str, tuple[int, dict]] = {}  # each region's marker, by its time
        self.target: list[Square] = []
        self.failing: dict[Square, list] = {}  # square: [next try, tries, why]
        self.fetched = 0  # squares whose files came, for the log and the tests
        self._cond = threading.Condition()
        self._stop = False
        self._thread: threading.Thread | None = None

    # --- what a square is -------------------------------------------------------------------

    def region_of(self, square: Square) -> str | None:
        """The region of Live's own mesh ``square`` comes from, None where none the pack streams
        onto has it (Live's map: the open sea; a region kept old in its place), or where its
        region is not read by square yet (a released Live's, at the next start with X-Plane not
        running: ``meshstore.UNREAD``), whose squares the pack has as they are."""
        region = region_of(square[0] + 0.5, square[1] + 0.5)
        if region not in self.regions:
            return None
        marker = self._marker(region)
        return region if not marker or isinstance(marker.get("squares"), dict) else None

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
        """The region's marker, read again only when its file changed."""
        folder = self.regions.get(region)
        if folder is None:
            return {}
        try:
            stamp = os.stat(folder / MARKER).st_mtime_ns
        except OSError:
            return {}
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
        list has some, and its region has none on the disk. Its rivers' terrain files and its DSF
        wait for them (``names.Names.make``)."""
        listed = self._listed(square, read=False)
        if "rivers" not in self.kinds or not listed or "rivers" not in listed:
            return False
        squares = self._marker(self.region_of(square) or "").get("squares") or {}
        return "rivers" not in squares.get(tile_name(*square), {})

    def why(self, square: Square) -> str | None:
        """Why ``square``'s files did not come, while they are still for the pack: the last
        failure's reason, in the pilot's words (``meshstore.why``)."""
        with self._cond:
            failing = self.failing.get(square)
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
            wait = IDLE_S
            for square in target:
                with self._cond:
                    if self._stop:
                        return
                    failing = self.failing.get(square)
                left = 0.0 if failing is None else failing[0] - time.monotonic()
                if left > 0:
                    wait = min(wait, left)
                    continue
                if self._one(square):
                    wait = 0.0
                    break
            if wait > 0:
                with self._cond:
                    if not self._stop and self.target == target:
                        self._cond.wait(timeout=wait)

    def _one(self, square: Square) -> bool:
        """``square``'s due files downloaded where it has some, a kind at a time, its mesh first
        (``meshstore.wanted_kinds``): whether it had. What came is taken in even where a kind
        after it fails (its river masks, say), that one tried again later."""
        placed: list[str] = []
        why = None
        t0 = time.monotonic()
        try:
            kinds = self.due(square, read=True)
            if not kinds:
                with self._cond:
                    self.failing.pop(square, None)
                return False
            region = self.region_of(square)
            assert region is not None
            listed = self._listed(square, read=True) or {}
            for kind in kinds:
                placed += meshstore.fetch(
                    self.root,
                    self.host,
                    region,
                    tile_name(*square),
                    listed,
                    [kind],
                    self.client,
                    self.url,
                )
        except Exception as e:  # never the end of the downloads: said, tried again later
            why = meshstore.why(e)
            self._failed(square, why)
        else:
            with self._cond:
                self.failing.pop(square, None)
                self.fetched += 1
            mb = sum(listed[k].size for k in kinds) / 1e6
            self.log(
                f"  {' and '.join(kinds)} of square {tile_name(*square)} downloaded ({region}): "
                f"{mb:.1f} MB in {time.monotonic() - t0:.1f} s"
                + ("" if placed == kinds else ", kept for Live's next start with X-Plane closed")
            )
        if placed:
            try:
                self.arrived(self.regions[region], square, placed)
            except Exception as e:  # its files made as they are: said, never the downloads' end
                self.log(f"  square {tile_name(*square)}'s files not taken in: {e!r}")
        return True

    def _failed(self, square: Square, why: str) -> None:
        now = time.monotonic()
        with self._cond:
            _, tries, _ = self.failing.get(square, [now, 0, ""])
            wait = min(FAIL_RETRY_MAX_S, FAIL_RETRY_S * 2**tries)
            self.failing[square] = [now + wait, tries + 1, why]
        if tries == 0:
            self.log(
                f"  the mesh of square {tile_name(*square)} could not be downloaded ({why}): tried "
                f"again in {wait:.0f} s"
            )
