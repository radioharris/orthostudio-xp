# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Imagery pieces downloaded one by one, the most urgent first, each delivered as soon as it
arrives.

One HTTP/2 session (curl_cffi) lives in a thread with its event loop, for the whole run: connections
stay warm. Up to ``max_in_flight`` requests run at once, taken from a priority queue, so a piece
asked for urgently overtakes a backlog. A piece that is slow or retried delays only the texture that
needs it: nothing waits for a whole batch.

A 429 or 503 pauses every request to the provider for its Retry-After (5 s when it names none);
transport errors and other 5xx are retried after 0.5, 1, 2 s; "no imagery here" (the provider's
placeholder answer, a see-through piece, 204 or 404: :func:`.providers.no_imagery`) is reported as
such, and so is a piece that failed every attempt.
A source whose server answers nothing but 403 refuses this computer (:meth:`Downloader.refusing`),
which the Live window and the log say; so is a chosen source that answers nothing at all
(:meth:`Downloader.unanswered`). The window says too when downloads fail now
(:meth:`Downloader.failing`).

A piece not there after HEDGE_S is asked of another of the provider's servers as well, and the first
good answer wins.

Connections that went dead are dropped: requests on their way and no answer at all for DEAD_S,
the session's connections are closed and new ones opened, the requests asked again.

A source that covers one country is completed by Bing Maps (:func:`.providers.fallback_for`): a
piece outside its bounds is asked of Bing only, and a piece it has no imagery for is asked of Bing
next. A source whose server has a ceiling of its own (``server_req_per_s``, a country's service
that many people share) is never asked more often than that.

Every source but Bing has Bing as its backup (:func:`.providers.backup_for`): a piece the source
failed every try is asked of Bing, and while the source is down (it refuses this computer, or
answers nothing at all) every piece is; the source is asked again for the last of its pieces every
PROBE_S, whether anything is asked meanwhile or not, until it answers. A piece Bing gives so comes
as BACKUP: its texture uses it, Live never keeps it, and builds the texture again later, from the
source once it answers. Where a source of the whole world has no imagery, its coarser photos stand
in: no colours of another source for that.

Live runs it in a process of its own (:class:`DownloadProcess`), away from the other threads of
Live's process that run Python.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import math
import os
import statistics
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any

from . import profiler
from .cache import IMAGE, NO_IMAGERY, Key
from .providers import (
    Provider,
    backup_for,
    covers,
    fallback_for,
    fill_white,
    no_imagery,
    no_photo,
    tile_url,
    white_mask,
)
from .providers import provider as provider_named

FAILED = 3
BACKUP = 4  # a photo of the backup source (Bing) where the chosen one failed: used, never kept
HEDGE_S = 2.0
# a source's server answering 403 this many times in a row refuses this computer (Esri's edge
# answered « Access Denied » to a user's address, 2026-10-07); a 403 now and then among its images
# is a piece it lacks. As many requests in a row answered nothing, and no answer for DEAD_S: the
# chosen source answers nothing at all (Downloader._silent)
REFUSED_IN_A_ROW = 32
DEAD_S = 20.0  # requests on their way and no answer for this long: the connections are dead
WATCH_S = 2.0  # how often that is looked at
FAILING_S = 60.0  # a piece failed within this and none came: downloads fail (Downloader.failing)
PROBE_S = 30.0  # the chosen source down: asked again this often (Downloader._probe_if_down)
# test flights only (OSXP_LIVE_PROFILE, orthostudio.live.profiler): every MEASURE_S the loop's own
# lateness at a nap of TICK_S, the requests on their way, and how long those answered took, in the
# log: a stall with answers late is the servers', one with the loop late is Live's
MEASURE = bool(os.environ.get(profiler.ENV))
MEASURE_S = 10.0
TICK_S = 0.1


def _name(p: Provider) -> str:
    """A source's name, as the window and the log say it."""
    return p.name or p.code


class Downloader:
    def __init__(
        self,
        provider,
        on_piece: Callable[[Key, int, bytes | None], None],
        max_in_flight: int | None = None,
        timeout_s: float = 8.0,
        attempts: int = 4,
        fallback: Provider | bool | None = True,
        backup: Provider | bool | None = True,
        log: Callable[[str], None] | None = None,
    ):
        """``provider``: a code of ``orthostudio.live.providers``, or a Provider. ``on_piece(key,
        status, body)``
        is called from the downloader's thread for every piece asked for. ``fallback``: the
        source beyond a country's (True: Bing Maps, :func:`.providers.fallback_for`). ``backup``:
        the source where the chosen one fails (True: Bing Maps but for Bing,
        :func:`.providers.backup_for`). ``log``: told once of each kind of unexpected error."""
        self.log = log
        self._said: set[str] = set()
        self.p: Provider = provider_named(provider) if isinstance(provider, str) else provider
        self.fallback: Provider | None = (
            fallback_for(self.p) if fallback is True else (fallback or None)
        )
        self.backup: Provider | None = backup_for(self.p) if backup is True else (backup or None)
        # the chosen source down: when it was last probed, the probe on its way, and the last of
        # its pieces asked for, what a probe asks for (_probe_if_down)
        self._probed_at = -float("inf")
        self._probe_task: asyncio.Future | None = None
        self._last_key: Key | None = None
        self._backup_answers = False  # the backup's last answer since the source fell not a failure
        self._next_request: dict[str, float] = {}  # per source, when its ceiling allows the next
        self.on_piece = on_piece
        # the most requests the source's servers took at once, as OrthoStudio XP measured them
        # (Bing Maps: 128, beyond which it gave no more)
        self.max_in_flight = max_in_flight or self.p.max_in_flight
        self.timeout_s = timeout_s
        self.attempts = attempts
        self.downloaded = self.bytes = self.no_imagery = self.failed = self.retries = (
            self.hedged
        ) = 0
        self.backups = 0  # pieces the backup gave where the chosen source failed
        self.in_flight = 0
        # how the last request failed, in curl's words or the source's « HTTP 503 », until a photo
        # not the backup's comes: the reason when nothing downloads any more (Streamer, STALL_S)
        self.last_error = ""
        # by source, the 403s in a row since its server last answered otherwise (refusing)
        self._refusals: dict[str, int] = {}
        self._paused_until: dict[str, float] = {}  # by source, its 429 or 503's Retry-After
        # the last answer of the source's servers, and since when requests are on their way: no
        # answer for DEAD_S while some are, the connections are renewed (_watch)
        self._last_answer = self._busy_since = time.monotonic()
        self.renewed = 0
        self._renewed_said = 0.0
        # the chosen source: its requests in a row answered nothing, its last answer (or the first
        # ask after a quiet time), its last ask, and whether it answers nothing at all (_silent, as
        # _watch last found it)
        self._unanswered = 0
        self._heard = 0.0
        self._asked = -float("inf")
        self._silent_now = False
        self._came_at = self._failed_at = -float("inf")  # a piece downloaded, one failed (failing)
        # a piece less urgent than this waits (Streamer.hold_above): a held one comes after every
        # piece let through, the queue being by priority
        self.hold_above: Callable[[], float] = lambda: math.inf
        self._seq = itertools.count()
        self._took: list[float] = []  # how long each request took since the last measure (MEASURE)
        self._late = 0.0  # the loop's most lateness since then (_measure)
        # each piece's most urgent priority queued, and those being fetched: one request a piece
        # (submit), the loop's own state
        self._best: dict[Key, float] = {}
        self._fetching: set[Key] = set()
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, name="live-downloader", daemon=True)
        self._thread.start()
        self._ready.wait()
        if self._error is not None:
            raise self._error

    # --- the caller's side --------------------------------------------------------------------

    def submit(self, key: Key, priority: float) -> None:
        """Ask for a piece; lower ``priority`` first. Asked again more urgent, it takes its new
        place, once."""
        self.submit_many([(key, priority)])

    def submit_many(self, asks: Iterable[tuple[Key, float]]) -> None:
        """Ask for pieces, each as :meth:`submit`, the loop woken once."""
        self._loop.call_soon_threadsafe(self._put_many, list(asks))

    def _put_many(self, asks: list[tuple[Key, float]]) -> None:
        for key, priority in asks:
            if key in self._fetching or self._best.get(key, float("inf")) <= priority:
                continue
            self._best[key] = priority
            self._queue.put_nowait((priority, next(self._seq), key))

    def refusing(self) -> list[str]:
        """The sources whose server refuses this computer, by name: REFUSED_IN_A_ROW answers 403
        and no other answer since, among those the photos need now (:meth:`_in_use`). The Live
        window says so until the server answers otherwise."""
        return [
            name
            for name, n in tuple(self._refusals.items())
            if n >= REFUSED_IN_A_ROW and self._in_use(name)
        ]

    def _in_use(self, name: str) -> bool:
        """Whether the photos need the source ``name`` now: the chosen one, Bing completing a
        country's, or the backup while the chosen one is down; else the backup is asked only for
        the few pieces a source that answers fails, nothing to act on."""
        used = {_name(self.p)}
        if self.fallback is not None:
            used.add(_name(self.fallback))
        return name in used or self.down()

    def unanswered(self) -> str | None:
        """The chosen source's name while it answers nothing at all (:meth:`_silent`, as
        :meth:`_watch` last found it): the Live window says so."""
        return _name(self.p) if self._silent_now else None

    def backing(self) -> str | None:
        """The backup's name while the chosen source is down (:meth:`down`) and the backup's last
        answer since was not a failure: the photos come from it, the Live window says so, however
        long nothing is asked. Not while it refuses this computer too, or nothing answers at all:
        the words without a backup then."""
        if self.backup is None or not self.down() or not self._backup_answers:
            return None
        return _name(self.backup)

    def down(self) -> bool:
        """Whether the chosen source refuses this computer, or answers nothing at all (as
        :meth:`_watch` last found it): its pieces are the backup's, if any, the textures to build
        again wait (``Streamer.plan``), and it is probed every PROBE_S (:meth:`_probe_if_down`)."""
        refused = self._refusals.get(_name(self.p), 0) >= REFUSED_IN_A_ROW
        return refused or self._silent_now

    def _meanwhile(self, p: Provider, otherwise: str) -> str:
        """What happens while ``p`` is down, for the log: for the chosen source, its photos asked
        of the backup; for a backup the photos do not need now (:meth:`_in_use`), nothing to do;
        else ``otherwise``, what to do."""
        if self.backup is None:
            return otherwise
        if p is self.p:
            return (
                f"its photos are asked of {_name(self.backup)} meanwhile, and "
                f"of it again as soon as it answers (asked every {PROBE_S:.0f} s)"
            )
        if not self._in_use(_name(p)):
            return (
                f"it is asked only for the pieces {_name(self.p)} fails, made from "
                "the zoom below meanwhile"
            )
        return otherwise

    def failing(self) -> bool:
        """Whether downloads fail now: the chosen source answers nothing at all, or a piece failed
        every try within FAILING_S, and none came in that time."""
        now = time.monotonic()
        failed = self._silent_now or now - self._failed_at < FAILING_S
        return failed and now - self._came_at >= FAILING_S

    def close(self) -> None:
        if self._thread.is_alive():
            self._loop.call_soon_threadsafe(self._stop.set)
            self._thread.join(timeout=10)

    # --- the downloader's thread --------------------------------------------------------------

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._main())
        except BaseException as e:  # reported to the caller if it happens while starting
            self._error = e
            self._ready.set()

    async def _main(self) -> None:
        self._queue: asyncio.PriorityQueue = asyncio.PriorityQueue()
        self._stop = asyncio.Event()
        self._session = self._new_session()
        workers = [asyncio.create_task(self._worker()) for _ in range(self.max_in_flight)]
        watch = asyncio.create_task(self._watch())
        tasks = [*workers, watch] + ([asyncio.create_task(self._measure())] if MEASURE else [])
        self._ready.set()
        await self._stop.wait()
        if self._probe_task is not None:
            tasks.append(self._probe_task)
        for w in tasks:
            w.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self._session.close()

    def _new_session(self):
        from curl_cffi.requests import AsyncSession

        # the bundle OrthoStudio XP ships, by a name curl opens whatever Python's encoding
        from orthostudio.net.certs import ca_bundle

        return AsyncSession(
            max_clients=max(256, 2 * self.max_in_flight + 16),
            http_version="v2tls",
            allow_redirects=True,
            timeout=self.timeout_s,
            verify=ca_bundle(),
        )

    async def _watch(self) -> None:
        """Every WATCH_S: the chosen source's silence followed (:meth:`_follow`), the source down
        probed (:meth:`_probe_if_down`); and requests on their way with no answer for DEAD_S: the
        session's connections are dead (open, asked on, never answering), and a new session opens
        new ones. The requests on the old one fail as it closes and are asked again on the new
        one."""
        while True:
            await asyncio.sleep(WATCH_S)
            now = time.monotonic()
            self._follow(now)
            self._probe_if_down(now)
            if self.in_flight == 0 or now - max(self._last_answer, self._busy_since) < DEAD_S:
                continue
            old, self._session = self._session, self._new_session()
            self._last_answer = now
            self.renewed += 1
            if self.log is not None and now - self._renewed_said > 60.0:
                self._renewed_said = now
                self.log(
                    f"  no answer from the photos' servers for {DEAD_S:.0f} s while "
                    f"{self.in_flight} requests waited ({self.last_error or 'no error'}): their "
                    f"connections dropped, new ones opened ({self.renewed} times since the start)"
                )
            with contextlib.suppress(Exception):
                await old.close()

    async def _measure(self) -> None:
        """Test flights' (MEASURE): the loop's lateness, the requests on their way and their
        times, in the log every MEASURE_S."""
        said = time.monotonic()
        while True:
            before = time.monotonic()
            await asyncio.sleep(TICK_S)
            self._late = max(self._late, time.monotonic() - before - TICK_S)
            if self.log is None or time.monotonic() - said < MEASURE_S:
                continue
            said = time.monotonic()
            took, self._took = self._took, []
            times = (
                f"{len(took)} answered, {statistics.median(took) * 1000:.0f} ms median, slowest "
                f"{max(took) * 1000:.0f} ms"
                if took
                else "none answered"
            )
            self.log(
                f"  downloads: loop late up to {self._late * 1000:.0f} ms, {self.in_flight} "
                f"requests on their way, {self._queue.qsize()} queued; {times}"
            )
            self._late = 0.0

    def _silent(self, now: float) -> bool:
        """Whether the chosen source answers nothing at all: REFUSED_IN_A_ROW requests in a row
        timed out, refused, or answered a server error or « too many requests », and no other
        answer from it for DEAD_S, counted from the first ask after a quiet time (:meth:`_get`); a
        403 is :meth:`refusing`'s."""
        return self._unanswered >= REFUSED_IN_A_ROW and now - self._heard >= DEAD_S

    def _follow(self, now: float) -> None:
        """The chosen source answering nothing, or answering again, said in the log once each; the
        source falling so from working, the backup's earlier answer forgotten (backing)."""
        silent, name = self._silent(now), _name(self.p)
        if silent == self._silent_now:
            return
        fell = silent and not self.down()
        self._silent_now = silent
        if fell:
            self._backup_answers = False  # unknown until the backup answers in this time
        if self.log is None:
            return
        if not silent:
            self.log(f"  {name} answers again")
        else:
            advice = "if the internet works, stop Live and choose another source"
            self.log(
                f"  {name} does not answer ({self.last_error or 'no answer'}): "
                + self._meanwhile(self.p, advice)
            )

    async def _worker(self) -> None:
        while True:
            priority, seq, key = await self._queue.get()
            if self._best.get(key) != priority:  # asked again more urgent: that one stands
                continue
            if priority > self.hold_above():  # back in its place: one let through may come
                self._queue.put_nowait((priority, seq, key))
                await asyncio.sleep(0.25)
                continue
            del self._best[key]
            self._fetching.add(key)
            try:
                status, body = await self._fetch(key)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # not the network's (handled below): the piece fails, the
                # worker goes on; it died with it until 2026-09-30, one request fewer each time
                status, body = self._failed_piece()
                said = f"{type(e).__name__}: {e}"
                if self.log is not None and said not in self._said:
                    self._said.add(said)
                    self.log(f"  a piece could not be asked for ({said}): it counts as failed")
            self._fetching.discard(key)
            with contextlib.suppress(Exception):  # the caller's problem, not the downloader's
                self.on_piece(key, status, body)

    async def _paced(self, p: Provider) -> None:
        """Wait for the source's next turn when its server has a ceiling of requests a second."""
        rate = p.server_req_per_s
        if not rate:
            return
        now = time.monotonic()
        turn = max(now, self._next_request.get(p.code, now))
        self._next_request[p.code] = turn + 1.0 / rate
        if turn > now:
            await asyncio.sleep(turn - now)

    async def _get(self, p: Provider, url: str, session=None):
        """``url`` asked of ``p``'s server on ``session`` (the downloader's own, else a probe's)."""
        await self._paced(p)
        if self.in_flight == 0:
            self._busy_since = time.monotonic()
        self.in_flight += 1
        chosen = p is self.p
        if chosen:
            now = time.monotonic()
            # asked again after a quiet time: counted from now; once silent, only an answer ends it
            if now - self._asked > DEAD_S and not self._silent_now:
                self._heard = now
            self._asked = now
        began = time.monotonic()
        try:
            r = await (session or self._session).get(url, headers=dict(p.headers))
        except asyncio.CancelledError:
            raise
        except Exception as e:  # timeout, refused connection, reset...
            if chosen:
                self._unanswered += 1
            self._failed_request(e)
            return None
        finally:
            self.in_flight -= 1
            if MEASURE:
                self._took.append(time.monotonic() - began)
        self._last_answer = time.monotonic()
        if chosen and (r.status_code == 429 or r.status_code >= 500):
            self._unanswered += 1  # a server error or « too many requests »: no answer, as down
            self.last_error = f"HTTP {r.status_code}"  # the reason, for the log
        elif chosen and r.status_code != 403:  # a 403 is the refusal's (_answered)
            self._heard, self._unanswered = self._last_answer, 0
        return r

    def _failed_request(self, e: Exception) -> None:
        """A request that failed, in the log the first time a request fails that way: on the
        user's Windows (2026-10-04) every request failed at once, curl unable to open its
        certificates' file (error 77, a letter outside ASCII in the folder's name), and the log
        said only « failed »."""
        self.last_error = f"{type(e).__name__}: {e}"
        kind = f"{type(e).__name__} {getattr(e, 'code', '')}"
        if self.log is not None and kind not in self._said:
            self._said.add(kind)
            self.log(
                f"  a request for a piece failed ({self.last_error}): a piece is asked "
                f"{self.attempts} times before it counts as failed"
            )

    def _answered(self, p: Provider, status: int) -> None:
        """The source's server answered: a 403 counts towards a refusal, said once in the log when
        it is one, the backup's earlier answer forgotten as the chosen source falls so from working
        (backing); an image or a "no imagery here" ends it, said once the source is back (silent
        still: :meth:`_follow` says it as the silence ends)."""
        name = _name(p)
        if status != 403:
            ended = self._refusals.pop(name, 0) >= REFUSED_IN_A_ROW
            if ended and self.log is not None and not (p is self.p and self.down()):
                self.log(f"  {name} answers again")
            return
        fell = p is self.p and not self.down()
        n = self._refusals.get(name, 0) + 1
        self._refusals[name] = n
        if n != REFUSED_IN_A_ROW:
            return
        if fell:
            self._backup_answers = False  # unknown until the backup answers in this time
        if self.log is not None:
            self.log(
                f"  {name} refuses this computer (HTTP 403, access denied): nothing comes from it "
                f"until it answers again; "
                + self._meanwhile(p, "stop Live and choose another source meanwhile")
            )

    async def _hedged(self, p: Provider, x: int, y: int, z: int, attempt: int, session=None):
        """One request, and the same of another server if the first is slow: the first good answer
        (or the last bad one)."""
        first = asyncio.ensure_future(self._get(p, tile_url(p, x, y, z, 2 * attempt), session))
        done, _ = await asyncio.wait({first}, timeout=HEDGE_S)
        if done:
            return first.result()
        self.hedged += 1
        pending = {
            first,
            asyncio.ensure_future(self._get(p, tile_url(p, x, y, z, 2 * attempt + 1), session)),
        }
        answer = None
        try:
            while pending:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    r = task.result()
                    if r is not None and r.status_code == 200 and r.content:
                        return r
                    answer = answer or r
            return answer
        finally:
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

    async def _fetch(self, key: Key):
        """The piece from the source; from Bing beyond a country's source, where its map says it
        has no photo (:func:`.providers.no_photo`) or where it has no imagery; its white filled
        from Bing along its border (:meth:`_fill_white`); from the backup where the source failed
        it, or while the source is down, which is probed apart (:meth:`_probe_if_down`; the
        module's docstring)."""
        z, x, y = key
        inside = covers(self.p, x, y, z) and not no_photo(self.p, key)
        mine = inside and z <= self.p.max_zl  # a piece the source may have
        if mine:
            self._last_key = key
        if self.fallback is not None and not inside:
            status, body = await self._fetch_from(self.fallback, key)
        elif mine and self.backup is not None and self.down():
            status, body = await self._from_backup(key)
        else:
            status, body = await self._fetch_from(self.p, key)
            if status == NO_IMAGERY and self.fallback is not None:
                status, body = await self._fetch_from(self.fallback, key)
            elif status == FAILED and self.backup is not None:
                status, body = await self._from_backup(key)
            elif status == IMAGE and self.fallback is not None:
                status, body = await self._fill_white(key, body)
        if status == IMAGE:
            self.last_error = ""  # the source's own photo: its reason, if any, is past
        elif status == FAILED:
            self._failed_piece()
        return status, body

    async def _fill_white(self, key: Key, body: bytes):
        """The source's piece with the white its map says it has no photo under
        (:func:`.providers.white_mask`) filled from Bing's piece of the same place: as it is where
        there is none or Bing has none either, and as BACKUP, never kept, where Bing's fails."""
        mask = white_mask(self.p, key, body)
        if mask is None:
            return IMAGE, body
        status, theirs = await self._fetch_from(self.fallback, key)
        filled = fill_white(body, theirs, mask) if status == IMAGE else None
        if filled is not None:
            return IMAGE, filled
        return (IMAGE if status == NO_IMAGERY else BACKUP), body

    def _probe_if_down(self, now: float) -> None:
        """The chosen source down: the last of its pieces asked for asked of it again every
        PROBE_S, one try, whether anything is asked meanwhile or not, on connections of its own
        (those of the source may be dead, and the backup's answers keep :meth:`_watch` from
        renewing them); its answer ends the refusal or the silence (:meth:`_answered`,
        :meth:`_get`)."""
        probing = self._probe_task is not None and not self._probe_task.done()
        if probing or self._last_key is None or now - self._probed_at < PROBE_S:
            return
        if not self.down():
            return
        self._probed_at = now
        self._probe_task = asyncio.ensure_future(self._probe(self._last_key))

    async def _probe(self, key: Key) -> None:
        session = self._new_session()
        try:
            await self._ask(self.p, key, 1, session)
        except Exception:  # the piece is no one's: its answer alone counts
            pass
        finally:
            with contextlib.suppress(Exception):
                await session.close()

    async def _from_backup(self, key: Key):
        """The piece from the backup, as BACKUP; anything else than a photo is the chosen source's
        failure, never its « no imagery here »."""
        status, body = await self._fetch_from(self.backup, key)
        if status != IMAGE:
            return FAILED, None
        self.backups += 1
        return BACKUP, body

    async def _fetch_from(self, p: Provider, key: Key):
        """The piece from ``p`` (:meth:`_ask`); the backup's answer kept (backing), whether as the
        backup or completing a country's source: the same server."""
        status, body = await self._ask(p, key)
        if p is self.backup:
            self._backup_answers = status != FAILED
        return status, body

    async def _ask(self, p: Provider, key: Key, attempts: int | None = None, session=None):
        """The piece from ``p``: IMAGE, NO_IMAGERY or FAILED (counted by the caller), asked up to
        ``attempts`` times (the downloader's own if None, once for a probe), on ``session`` (a
        probe's) or the downloader's own."""
        z, x, y = key
        if z > p.max_zl:
            return NO_IMAGERY, None
        for attempt in range(attempts or self.attempts):
            wait = self._paused_until.get(p.code, 0.0) - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            r = await self._hedged(p, x, y, z, attempt, session)
            if r is not None and r.status_code in (200, 204, 403, 404):
                self._answered(p, r.status_code)
            if r is not None:
                if r.status_code == 200 and r.content:
                    if no_imagery(p, dict(r.headers.items()), r.content):
                        self.no_imagery += 1
                        return NO_IMAGERY, None
                    self.downloaded += 1
                    self.bytes += len(r.content)
                    self._came_at = time.monotonic()
                    return IMAGE, r.content
                if r.status_code in (204, 404):
                    self.no_imagery += 1
                    return NO_IMAGERY, None
                if r.status_code in (429, 503):
                    after = r.headers.get("retry-after", "")
                    delay = float(after) if after.strip().isdigit() else 5.0
                    self._paused_until[p.code] = max(
                        self._paused_until.get(p.code, 0.0), time.monotonic() + min(delay, 60.0)
                    )
            self.retries += 1
            await asyncio.sleep(0.5 * 2**attempt)
        return FAILED, None

    def _failed_piece(self) -> tuple[int, None]:
        """A piece that failed every try, counted."""
        self.failed += 1
        self._failed_at = time.monotonic()
        return FAILED, None


# --- in a process of its own ------------------------------------------------------------------

SEND_S = 0.02  # how often each side sends what it has: the asks one way, the pieces the other
STATE_S = 0.5  # the counters sent this often at least
# what Live reads of the downloader (Streamer.snapshot, why_nothing_comes), sent with the pieces
COUNTERS = ("downloaded", "bytes", "failed", "backups", "last_error")


class DownloadProcess:
    """A :class:`Downloader` in a process of its own (the fork server's, as the encoders':
    :func:`.pools.context`), with its face: ``submit``, ``submit_many``, ``hold_above``, its
    counters, ``refusing``, ``unanswered``, ``down``, ``backing``, ``failing``, ``close``. The
    asks go to it, and the threshold of :attr:`hold_above` when it changes, every SEND_S at most;
    the pieces come back as often, in one message with the log's lines and the counters, and
    ``on_piece`` is called for each from a thread of this process."""

    def __init__(self, provider, on_piece: Callable[[Key, int, bytes | None], None], **options):
        from .pools import context

        self.on_piece = on_piece
        self.log: Callable[[str], None] | None = options.pop("log", None)
        self.hold_above: Callable[[], float] = lambda: math.inf
        self.downloaded = self.bytes = self.failed = self.backups = 0
        self.last_error = ""
        self._said: dict[str, Any] = {
            "refusing": [],
            "unanswered": None,
            "down": False,
            "backing": None,
            "failing": False,
        }
        self._asks: list[tuple[Key, float]] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._gone = False  # the process ended before close: nothing comes any more
        ctx = context()
        asks_in, self._asks_out = ctx.Pipe(duplex=False)
        self._back, back_out = ctx.Pipe(duplex=False)
        self._process = ctx.Process(
            target=serve, args=(provider, options, asks_in, back_out), name="live-downloads"
        )
        self._process.start()
        asks_in.close()
        back_out.close()
        kind, error = self._back.recv()
        if kind == "error":
            self._process.join(timeout=10)
            raise error
        self._sender = threading.Thread(target=self._send, name="live-asks", daemon=True)
        self._receiver = threading.Thread(target=self._receive, name="live-pieces", daemon=True)
        self._sender.start()
        self._receiver.start()

    def submit(self, key: Key, priority: float) -> None:
        with self._lock:
            self._asks.append((key, priority))

    def submit_many(self, asks: Iterable[tuple[Key, float]]) -> None:
        with self._lock:
            self._asks.extend(asks)

    def refusing(self) -> list[str]:
        return list(self._said["refusing"])

    def unanswered(self) -> str | None:
        return self._said["unanswered"]

    def down(self) -> bool:
        return not self._gone and bool(self._said["down"])

    def backing(self) -> str | None:
        return None if self._gone else self._said["backing"]

    def failing(self) -> bool:
        return self._gone or bool(self._said["failing"])

    def _send(self) -> None:
        held = None
        while not self._stop.wait(SEND_S):
            with self._lock:
                asks, self._asks = self._asks, []
            try:
                above = self.hold_above()
                if above != held:
                    self._asks_out.send(("hold", above))
                    held = above
                if asks:
                    self._asks_out.send(("asks", asks))
            except (OSError, ValueError):  # the process ended
                return

    def _receive(self) -> None:
        while True:
            try:
                pieces, lines, counters = self._back.recv()
            except (EOFError, OSError):
                break
            for name in COUNTERS:
                setattr(self, name, counters[name])
            self._said = counters
            for line in lines:
                if self.log is not None:
                    self.log(line)
            for key, status, body in pieces:
                with contextlib.suppress(Exception):  # the caller's problem, not the downloader's
                    self.on_piece(key, status, body)
        if not self._stop.is_set():
            self._gone = True
            if self.log is not None:
                self.log(
                    f"  the downloads' process ended (code {self._process.exitcode}): nothing is "
                    "downloaded any more; stop Live and start it again"
                )

    def close(self) -> None:
        self._stop.set()
        self._sender.join(timeout=2)
        with contextlib.suppress(OSError, ValueError):
            self._asks_out.send(("stop", None))
        self._receiver.join(timeout=15)
        self._process.join(timeout=5)
        if self._process.is_alive():
            self._process.terminate()
            self._process.join(timeout=5)
        self._asks_out.close()
        self._back.close()


def serve(provider, options: dict, asks, back) -> None:
    """The process's side of :class:`DownloadProcess`: a :class:`Downloader` asked what comes on
    ``asks``, its pieces, the log's lines and its counters sent on ``back`` every SEND_S while
    there are some, every STATE_S at least; until ``("stop", None)``, or Live's end of the pipe
    closed (Live gone). A Ctrl-C is Live's to take, which closes it, as for its encoders."""
    from .texture import worker_ignores_ctrl_c

    worker_ignores_ctrl_c(lower=False)
    lock = threading.Lock()
    pieces: list[tuple[Key, int, bytes | None]] = []
    lines: list[str] = []

    def on_piece(key: Key, status: int, body: bytes | None) -> None:
        with lock:
            pieces.append((key, status, body))

    def log(line: str) -> None:
        with lock:
            lines.append(line)

    try:
        d = Downloader(provider, on_piece, log=log, **options)
    except BaseException as e:  # Live's side raises it
        back.send(("error", e))
        return
    above = [math.inf]
    d.hold_above = lambda: above[0]
    back.send(("ready", None))
    done = threading.Event()

    def send_back() -> None:
        sent = 0.0
        while True:
            last = done.wait(SEND_S)
            with lock:
                got, said = pieces[:], lines[:]
                pieces.clear()
                lines.clear()
            now = time.monotonic()
            if got or said or last or now - sent >= STATE_S:
                counters = {name: getattr(d, name) for name in COUNTERS}
                counters.update(refusing=d.refusing(), unanswered=d.unanswered())
                counters.update(down=d.down(), backing=d.backing(), failing=d.failing())
                with contextlib.suppress(OSError):
                    back.send((got, said, counters))
                sent = now
            if last:
                return

    sender = threading.Thread(target=send_back, name="live-pieces", daemon=True)
    sender.start()
    try:
        while True:
            kind, value = asks.recv()
            if kind == "asks":
                d.submit_many(value)
            elif kind == "hold":
                above[0] = value
            else:
                break
    except (EOFError, OSError):
        pass
    d.close()
    done.set()
    sender.join(timeout=5)
    back.close()
