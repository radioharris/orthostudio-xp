# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Test an imagery source before a flight: whether it answers this computer, and how fast.

The test downloads real photos from that source only. In flight Bing Maps replaces a source that
gives none, but never here.
"""

from __future__ import annotations

import asyncio
import random
import statistics
import time
from typing import Any

from orthostudio.imagery.grid import wgs84_to_tile

from .providers import Provider, no_imagery, tile_url

__all__ = ["try_source"]

ZOOM = 16  # of the photos, or the source's finest zoom when it stops below
AROUND = 32  # the photos are taken at random up to this many away from the place, each way
TIMEOUT_S = 8.0  # a photo that takes longer is no answer, as in flight
PINGS = 3
RATE_S = 3.0  # how long the photos are downloaded, from the first bytes that come
RAMP_S = 1.0  # left out of the rate, because a download starts slowly
FAST_MB_S = 2.0

ANSWERS = ("photo", "no_photo", "refused", "silent")
"""What a source can answer to one request, the best first."""
ANYWHERE = (48.86, 2.35)
"""Where to test a source of the whole world that has no photo at the place asked."""
IN_COUNTRY = {
    "Japan": (35.68, 139.70),
    "Luxembourg": (49.61, 6.13),
    "Netherlands": (52.09, 5.12),
    "Spain": (40.42, -3.70),
    "United States": (39.10, -94.58),
}
"""Where to test a source of one country: its bounds also hold places where it has no photo."""


def _places(p: Provider, at: tuple[float, float] | None, zl: int) -> list[tuple[int, int]]:
    """The photos to try first: in the country of ``p`` when it has only one, else the one at
    ``at``, then one a source of the whole world has."""
    known = None if p.custom else IN_COUNTRY.get(p.extent)
    places = [known] if known else [at, ANYWHERE]
    photos = (
        wgs84_to_tile(max(-85.0, min(85.0, lat)), max(-180.0, min(179.99, lon)), zl)
        for lat, lon in filter(None, places)
    )
    return [(int(x), int(y)) for x, y in photos]


async def _ask(session: Any, p: Provider, x: int, y: int, zl: int) -> str:
    """Ask for one photo. Return one of ``ANSWERS``."""
    try:
        r = await session.get(tile_url(p, x, y, zl), headers=dict(p.headers))
    except Exception:  # no connection, or no answer in time
        return "silent"
    if r.status_code == 200 and r.content:
        # some servers send an error as a page, with the status of a photo
        if r.headers.get("content-type", "").startswith(("text/", "application/json")):
            return "silent"
        return "no_photo" if no_imagery(p, dict(r.headers.items()), r.content) else "photo"
    if r.status_code in (204, 404):
        return "no_photo"
    # some sources answer 403 when they are only asked too fast
    refused = r.status_code in (401, 403) and r.status_code not in p.pushback_status
    return "refused" if refused else "silent"


async def _rate(session: Any, p: Provider, x: int, y: int, zl: int) -> float:
    """Return the MB a second ``p`` gives around a photo, 0 when nothing comes. It is asked as
    Live asks: as many photos at once, and no faster than the source allows. The bytes count as
    they come, because a slow connection may not finish a single photo in time."""
    came: list[tuple[float, int]] = []
    turn = time.monotonic()
    last = 2**zl - 1

    def count(part: bytes) -> int:
        came.append((time.monotonic(), len(part)))
        return len(part)

    async def ask_on() -> None:
        nonlocal turn
        while True:
            if p.server_req_per_s:
                turn = max(turn, time.monotonic()) + 1 / p.server_req_per_s
                await asyncio.sleep(turn - time.monotonic())
            u = (x + random.randint(-AROUND, AROUND)) & last
            v = max(0, min(last, y + random.randint(-AROUND, AROUND)))
            url = tile_url(p, u, v, zl)
            try:
                r = await session.get(url, headers=dict(p.headers), content_callback=count)
            except Exception:
                return
            if r.status_code not in (200, 204, 404):
                return  # do not insist with a source that asks to slow down

    asking = [asyncio.create_task(ask_on()) for _ in range(p.max_in_flight)]
    asked = time.monotonic()
    try:
        while not came and time.monotonic() - asked < TIMEOUT_S:
            await asyncio.sleep(0.05)
        began = time.monotonic()
        if came:
            await asyncio.sleep(RATE_S)
    finally:
        ended = time.monotonic()
        for task in asking:
            task.cancel()
        await asyncio.gather(*asking, return_exceptions=True)
    counted_from = began + RAMP_S
    total = sum(size for at, size in came if at > counted_from)
    if total:
        return total / 1e6 / (ended - counted_from)
    # nothing came in the time counted: a source that gave photos before it is slow, not silent
    return sum(size for _at, size in came) / 1e6 / (ended - asked)


async def _test(session: Any, p: Provider, at: tuple[float, float] | None) -> dict[str, Any]:
    zl = min(ZOOM, p.max_zl)
    # each place is asked twice, because one lost request is not a source down
    places = 2 * _places(p, at, zl)
    answers = await asyncio.gather(*(_ask(session, p, x, y, zl) for x, y in places))
    answer = min(answers, key=ANSWERS.index)
    if answer != "photo":
        return {"answer": answer}
    x, y = places[answers.index("photo")]
    pings = []
    for i in range(1, PINGS + 1):
        began = time.monotonic()
        # the same x + y, so the server that answered is asked again, without a new connection
        answer = await _ask(session, p, (x + i) % 2**zl, max(0, y - i), zl)
        pings.append(time.monotonic() - began)
        if answer == "silent":
            break  # the rate tells whether the source still answers
    rate = await _rate(session, p, x, y, zl)
    if not rate:
        return {"answer": "silent"}
    mb_s = round(rate, 1)  # as the page shows it
    return {
        "answer": "fast" if mb_s >= FAST_MB_S else "slow",
        "ms": round(statistics.median(pings) * 1000),
        "mb_s": mb_s,
    }


def try_source(p: Provider, at: tuple[float, float] | None = None) -> dict[str, Any]:
    """Test ``p`` around ``at`` (lat, lon). Return its ``answer``: ``fast`` or ``slow`` with its
    ``ms`` and ``mb_s``, ``refused``, ``silent``, or ``no_photo``."""
    from curl_cffi.requests import AsyncSession

    from orthostudio.net.certs import ca_bundle

    async def run() -> dict[str, Any]:
        async with AsyncSession(
            max_clients=p.max_in_flight,
            http_version="v2tls",
            allow_redirects=True,
            timeout=TIMEOUT_S,
            verify=ca_bundle(),
        ) as session:
            return await _test(session, p, at)

    return asyncio.run(run())
