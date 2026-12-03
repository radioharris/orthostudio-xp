# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Unit tests for ``orthostudio.sources.osm``: queries, snapshots, store, mirrors, client.

No network: the client is driven either by a scripted in-process transport or by a real
local HTTP server serving recorded Overpass JSON answers.
"""

from __future__ import annotations

import asyncio
import json
import selectors
import threading
import time
from collections.abc import Coroutine, Mapping
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import orjson
import pytest

from orthostudio.errors import OsxpError
from orthostudio.model import TileRef
from orthostudio.sources import osm
from orthostudio.sources.osm import (
    LAYERS,
    MAX_ATTEMPTS,
    MIRRORS,
    SNAPSHOT_FORMAT,
    CurlTransport,
    HttpReply,
    Mirror,
    MirrorBoard,
    MirrorHealth,
    OsmSnapshot,
    OverpassClient,
    SnapshotStore,
    layers_for,
    osm_progress_message,
    overpass_query,
    parse_overpass_json,
    snapshot_from_overpass,
    snapshot_label,
)

TILE = TileRef(43, 5)


# -- recorded answers ------------------------------------------------------------------------


def overpass_answer(elements: list[dict[str, object]], **extra: object) -> bytes:
    """A recorded Overpass JSON document with the usual envelope."""
    doc: dict[str, object] = {
        "version": 0.6,
        "generator": "Overpass API 0.7.62.11 87bfad18",
        "osm3s": {
            "timestamp_osm_base": "2026-09-11T20:46:21Z",
            "copyright": "The data included in this document is from www.openstreetmap.org.",
        },
        "elements": elements,
    }
    doc.update(extra)
    return orjson.dumps(doc)


COASTLINE_ELEMENTS: list[dict[str, object]] = [
    {"type": "node", "id": 101, "lat": 43.1000000, "lon": 5.1000000},
    {"type": "node", "id": 102, "lat": 43.2000000, "lon": 5.2000000},
    {"type": "node", "id": 103, "lat": 43.3000000, "lon": 5.3000000, "tags": {"place": "islet"}},
    {"type": "way", "id": 201, "nodes": [101, 102, 103], "tags": {"natural": "coastline"}},
]
COASTLINE = overpass_answer(COASTLINE_ELEMENTS)

WATER_ELEMENTS: list[dict[str, object]] = [
    {"type": "node", "id": 1, "lat": 43.5, "lon": 5.5},
    {"type": "node", "id": 2, "lat": 43.6, "lon": 5.5},
    {"type": "node", "id": 3, "lat": 43.6, "lon": 5.6},
    {"type": "way", "id": 11, "nodes": [1, 2, 3, 1]},
    {
        "type": "relation",
        "id": 21,
        "members": [
            {"type": "way", "ref": 11, "role": "outer"},
            {"type": "node", "ref": 1, "role": "label"},
        ],
        "tags": {"natural": "water", "name": 'Lac "bleu" & vert'},
    },
]
WATER = overpass_answer(WATER_ELEMENTS)


# -- layers and queries ----------------------------------------------------------------------


def test_layer_registry_matches_the_ortho4xp_selectors() -> None:
    assert LAYERS["airports"].selectors == (
        'node["aeroway"]',
        'way["aeroway"]',
        'rel["aeroway"]',
    )
    assert LAYERS["coastline"].selectors == ('way["natural"="coastline"]',)
    assert LAYERS["water"].selectors[0] == 'rel["natural"="water"]'
    assert LAYERS["big_roads"].selectors[-1] == 'way["railway"="narrow_gauge"]'


@pytest.mark.parametrize(
    ("road_level", "names"),
    [
        (0, ("airports", "coastline", "water")),
        (1, ("airports", "big_roads", "coastline", "water")),
        (2, ("airports", "big_roads", "small_roads", "coastline", "water")),
    ],
)
def test_layers_for_follows_road_level(road_level: int, names: tuple[str, ...]) -> None:
    assert {s.name for s in layers_for(road_level)} == set(names)


@pytest.mark.parametrize(("road_level", "count"), [(2, 1), (3, 3), (4, 4), (5, 5), (6, 5)])
def test_small_roads_selectors_grow_with_road_level(road_level: int, count: int) -> None:
    (small,) = [s for s in layers_for(road_level) if s.name == "small_roads"]
    assert len(small.selectors) == count
    assert small.selectors[0] == 'way["highway"="tertiary"]'


def test_overpass_query_is_json_with_the_ortho4xp_union() -> None:
    q = overpass_query(LAYERS["coastline"].selectors, TILE, 120)
    assert q == (
        '[out:json][timeout:120];(way["natural"="coastline"](43,5,44,6););(._;>>;);out body qt;'
    )


# -- mirrors ---------------------------------------------------------------------------------


def test_mirror_registry_follows_adr_0005() -> None:
    codes = [m.code for m in MIRRORS]
    assert codes == ["de", "z", "lz4", "fr", "mailru"]
    hosts = " ".join(m.interpreter for m in MIRRORS)
    assert "kumi" not in hosts and "osm.jp" not in hosts
    assert [m.last_resort for m in MIRRORS] == [False, False, False, True, True]
    # the three German names are one cluster: one per-IP quota, one breaker, two in flight
    assert [m.cluster for m in MIRRORS] == ["de", "de", "de", "fr", "mailru"]
    assert len(MIRRORS) == MAX_ATTEMPTS  # a layer may try each entry once


def test_the_registry_holds_only_whole_planet_mirrors() -> None:
    """2026-09-22. ``lz4`` answered nothing and ``overpass.openstreetmap.fr`` refused every
    query ("only available to white-listed usages"), so both had to go. ``overpass.osm.ch``,
    tried as a replacement, answers 200 with an empty ``elements`` list outside Switzerland:
    tiles without airports, water or coastline, and no error anywhere. An empty answer is a
    legitimate one, so only this rule catches it."""
    hosts = " ".join(m.interpreter for m in MIRRORS)
    assert "osm.ch" not in hosts  # Switzerland only: empty answers for the rest of the world
    # .fr refuses everyone ("white-listed usages"), so it is asked only when nothing else is
    # left: it costs 0.1 s there, and it serves again by itself the day it reopens
    fr = next(m for m in MIRRORS if m.code == "fr")
    assert fr.last_resort


# -- parsing, digest, snapshot ---------------------------------------------------------------


def test_parse_overpass_json_splits_by_type() -> None:
    nodes, ways, relations = parse_overpass_json(WATER)
    assert [n.id for n in nodes] == [1, 2, 3]
    assert ways[0].nodes == (1, 2, 3, 1)
    assert relations[0].members[1].type == "node"
    assert relations[0].tags["name"] == 'Lac "bleu" & vert'


def test_parse_overpass_json_rejects_a_foreign_document() -> None:
    with pytest.raises(ValueError, match="Overpass"):
        parse_overpass_json(b'{"hello": 1}')


def test_digest_ignores_mirror_date_and_order() -> None:
    a = snapshot_from_overpass(TILE, "coastline", COASTLINE, mirror="de")
    shuffled = overpass_answer(list(reversed(COASTLINE_ELEMENTS)))
    b = snapshot_from_overpass(TILE, "coastline", shuffled, mirror="mailru")
    assert a.digest == b.digest
    assert len(a.digest) == 64


def test_digest_changes_when_a_tag_changes() -> None:
    a = snapshot_from_overpass(TILE, "coastline", COASTLINE)
    changed = json.loads(COASTLINE)
    changed["elements"][3]["tags"]["natural"] = "cliff"
    b = snapshot_from_overpass(TILE, "coastline", orjson.dumps(changed))
    assert a.digest != b.digest


def test_snapshot_json_round_trip() -> None:
    a = snapshot_from_overpass(TILE, "water", WATER, mirror="z")
    b = OsmSnapshot.from_json(a.to_json())
    assert b == a
    assert orjson.loads(a.to_json())["format"] == SNAPSHOT_FORMAT
    assert a.counts == {"nodes": 3, "ways": 1, "relations": 1}


def test_snapshot_from_json_rejects_a_foreign_document() -> None:
    with pytest.raises(ValueError, match=SNAPSHOT_FORMAT):
        OsmSnapshot.from_json(b'{"format": "something-else"}')


def test_snapshot_label_is_stable_and_content_based() -> None:
    a = snapshot_from_overpass(TILE, "coastline", COASTLINE, mirror="de")
    again = snapshot_from_overpass(TILE, "coastline", COASTLINE, mirror="mailru")
    water = snapshot_from_overpass(TILE, "water", WATER)
    assert snapshot_label([a]) == snapshot_label([again])
    assert snapshot_label([a, water]) == snapshot_label([water, a])
    assert snapshot_label([a]) != snapshot_label([a, water])
    assert snapshot_label([a]).startswith("osm-")
    assert len(snapshot_label([a])) == 16
    assert snapshot_label([]) == "osm-empty"


# -- store -----------------------------------------------------------------------------------


def test_store_round_trip(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path)
    snap = snapshot_from_overpass(TILE, "coastline", COASTLINE, mirror="de")
    path = store.save(snap)
    assert path == tmp_path / "osm" / "+40+000" / "+43+005" / "+43+005_coastline.osm.json.zst"
    assert store.load(TILE, "coastline") == snap
    assert store.digest_for(TILE, "coastline") == snap.digest
    meta = orjson.loads(store.meta_path_for(TILE, "coastline").read_bytes())
    assert meta["counts"]["ways"] == 1 and "elements" not in meta


def test_store_misses_return_none(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path)
    assert store.load(TILE, "water") is None
    assert store.digest_for(TILE, "water") is None


def test_store_raises_on_a_corrupted_file(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path)
    snap = snapshot_from_overpass(TILE, "coastline", COASTLINE)
    path = store.save(snap)
    path.write_bytes(b"not zstd at all")
    with pytest.raises(OsxpError) as err:
        store.load(TILE, "coastline")
    assert err.value.code == "OSM_CACHE_UNREADABLE"


# -- a scripted transport --------------------------------------------------------------------


class ScriptedTransport:
    """Answers per mirror host from a scripted queue; records what was sent."""

    def __init__(self, script: Mapping[str, list[HttpReply]]) -> None:
        self.script = {k: list(v) for k, v in script.items()}
        self.sent: list[tuple[str, str]] = []
        self.in_flight = 0
        self.peak = 0
        self.by_host: dict[str, int] = {}
        self.peak_by_host: dict[str, int] = {}
        self.delay = 0.0
        self.host_delay: dict[str, float] = {}

    async def request(
        self,
        method: str,
        url: str,
        *,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        connect_timeout_s: float = 5.0,
        read_timeout_s: float = 150.0,
    ) -> HttpReply:
        host = url.split("/")[2]
        self.sent.append((host, (data or {}).get("data", method)))
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        self.by_host[host] = self.by_host.get(host, 0) + 1
        self.peak_by_host[host] = max(self.peak_by_host.get(host, 0), self.by_host[host])
        try:
            delay = self.host_delay.get(host, self.delay)
            if delay:
                await asyncio.sleep(delay)
            queue = self.script.get(host)
            if not queue:
                return HttpReply(0, b"", {}, 0.0, "ScriptExhausted")
            return queue.pop(0) if len(queue) > 1 else queue[0]
        finally:
            self.in_flight -= 1
            self.by_host[host] -= 1

    async def aclose(self) -> None:
        return None


def ok(body: bytes = COASTLINE) -> HttpReply:
    return HttpReply(200, body, {"content-type": "application/json"}, 0.01)


def client(transport: ScriptedTransport, **kw: object) -> OverpassClient:
    params: dict[str, object] = {
        "attempt_delay_s": 0.0,
        "min_interval_s": 0.0,
        "cooldown_s": 60.0,
    }
    params.update(kw)
    return OverpassClient(MIRRORS, transport, **params)  # type: ignore[arg-type]


def run(coro: object) -> object:
    return asyncio.run(coro)  # type: ignore[arg-type]


# -- a clock that moves only when the client waits -------------------------------------------


class VirtualClock:
    """Time that passes only while the client waits, and then exactly as long as it asked.

    The client is not given a clock: it reads ``time.monotonic()`` through its module and waits
    with ``asyncio.sleep`` on the loop it runs on. The ``clock`` fixture puts this clock in the
    first place and :meth:`run` in the second, where a loop with nothing to do moves the clock to
    its next timer instead of waiting for it. Only with a transport that does no I/O, such as
    :class:`ScriptedTransport`: the loop would jump over a real wait too.

    A test of the rounds on the machine's clock counts what a busy machine lets them do, and one
    failed a full parallel run that way (2026-09-25).
    """

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def run(self, coro: Coroutine[object, object, object]) -> None:
        """``asyncio.run`` on an event loop that keeps this clock."""
        asyncio.run(coro, loop_factory=lambda: _VirtualLoop(self))


class _VirtualSelector(selectors.DefaultSelector):
    """Looks for I/O without waiting, and when there is none moves the clock over the wait."""

    def __init__(self, clock: VirtualClock) -> None:
        super().__init__()
        self.clock = clock

    def select(self, timeout: float | None = None) -> list[tuple[selectors.SelectorKey, int]]:
        ready = super().select(0)
        if not ready and timeout:
            self.clock.now += timeout
        return ready


class _VirtualLoop(asyncio.SelectorEventLoop):
    """An event loop whose time is the clock's."""

    def __init__(self, clock: VirtualClock) -> None:
        self.clock = clock
        super().__init__(_VirtualSelector(clock))

    def time(self) -> float:
        return self.clock.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> VirtualClock:
    """The client's clock for this test: a :class:`VirtualClock`, to run the client with."""
    virtual = VirtualClock()
    monkeypatch.setattr(osm, "time", virtual)
    return virtual


# -- client behaviour ------------------------------------------------------------------------


def test_first_mirror_answers() -> None:
    t = ScriptedTransport({"overpass-api.de": [ok()]})
    c = client(t)
    snap = asyncio.run(c.fetch_layer(TILE, "coastline"))
    assert snap.mirror == "de"
    assert snap.counts == {"nodes": 3, "ways": 1, "relations": 0}
    assert [a.mirror for a in c.attempts] == ["de"]
    assert c.health_snapshot()["de"].state == "closed"


def test_429_fails_over_and_opens_the_whole_cluster() -> None:
    """A 429 is the cluster's quota, not one machine's: ``lz4``, the sibling of ``z``, is not
    asked either, and the layer goes straight to the mirror of another cluster."""
    t = ScriptedTransport(
        {
            "overpass-api.de": [HttpReply(429, b"", {"retry-after": "30"}, 0.01)],
            "z.overpass-api.de": [ok()],
            "lz4.overpass-api.de": [ok()],
            "overpass.openstreetmap.fr": [HttpReply(403, b"white-listed usages only", {}, 0.01)],
            "maps.mail.ru": [ok()],
        }
    )
    c = client(t)
    snap = asyncio.run(c.fetch_layer(TILE, "coastline"))
    assert snap.mirror == "mailru"
    assert [c.health_snapshot()[code].state for code in ("de", "z", "lz4")] == ["open"] * 3
    # the other two German names are not asked; the last resorts are, in the registry's order.
    # The 429 is followed by one GET of that machine's status page, which is where these servers
    # publish when a slot frees (2026-09-24).
    assert [h for h, _ in t.sent] == [
        "overpass-api.de",
        "overpass-api.de",
        "overpass.openstreetmap.fr",
        "maps.mail.ru",
    ]
    assert [what for _, what in t.sent].count("GET") == 1
    # a 429 is not a machine failing, it is the per-address quota: its own code, in plain words
    assert [a.error for a in c.attempts] == [
        "OSM_MIRROR_RATE_LIMITED",
        "OSM_MIRROR_REJECTED",
        None,
    ]


def test_504_fails_over() -> None:
    t = ScriptedTransport(
        {
            "overpass-api.de": [HttpReply(504, b"gateway timeout", {}, 0.01)],
            "z.overpass-api.de": [ok()],
        }
    )
    c = client(t)
    assert asyncio.run(c.fetch_layer(TILE, "coastline")).mirror == "z"
    assert c.health_snapshot()["de"].state == "open"


def test_transport_failure_fails_over() -> None:
    t = ScriptedTransport(
        {
            "overpass-api.de": [HttpReply(0, b"", {}, 5.0, "ConnectTimeout")],
            "z.overpass-api.de": [ok()],
        }
    )
    c = client(t)
    assert asyncio.run(c.fetch_layer(TILE, "coastline")).mirror == "z"
    assert c.attempts[0].error == "OSM_MIRROR_UNREACHABLE"


def test_a_remark_answer_is_retried_elsewhere() -> None:
    remark = overpass_answer([], remark="runtime error: Query timed out in 'query' at line 1")
    t = ScriptedTransport(
        {
            "overpass-api.de": [HttpReply(200, remark, {}, 0.01)],
            "z.overpass-api.de": [ok()],
        }
    )
    c = client(t)
    assert asyncio.run(c.fetch_layer(TILE, "coastline")).mirror == "z"
    assert c.attempts[0].error == "OSM_RESPONSE_ERROR"
    # a remark is not the mirror's fault: its breaker stays closed
    assert c.health_snapshot()["de"].state == "closed"


def test_a_truncated_body_is_retried_elsewhere() -> None:
    t = ScriptedTransport(
        {
            "overpass-api.de": [HttpReply(200, COASTLINE[:120], {}, 0.01)],
            "z.overpass-api.de": [ok()],
        }
    )
    c = client(t)
    assert asyncio.run(c.fetch_layer(TILE, "coastline")).mirror == "z"
    assert c.attempts[0].error == "OSM_RESPONSE_TRUNCATED"


def test_an_empty_answer_is_a_valid_answer() -> None:
    t = ScriptedTransport({"overpass-api.de": [ok(overpass_answer([]))]})
    snap = asyncio.run(client(t).fetch_layer(TILE, "coastline"))
    assert snap.counts == {"nodes": 0, "ways": 0, "relations": 0}


def test_the_last_resort_mirror_is_used_last() -> None:
    t = ScriptedTransport(
        {
            "overpass-api.de": [HttpReply(504, b"", {}, 0.01)],
            "z.overpass-api.de": [HttpReply(504, b"", {}, 0.01)],
            "lz4.overpass-api.de": [HttpReply(504, b"", {}, 0.01)],
            "overpass.openstreetmap.fr": [HttpReply(403, b"white-listed usages only", {}, 0.01)],
            "maps.mail.ru": [ok()],
        }
    )
    c = client(t)
    assert asyncio.run(c.fetch_layer(TILE, "coastline")).mirror == "mailru"
    assert [a.mirror for a in c.attempts] == ["de", "z", "lz4", "fr", "mailru"]


def test_the_last_resort_mirror_can_be_refused() -> None:
    t = ScriptedTransport(
        {
            "overpass-api.de": [HttpReply(504, b"", {}, 0.01)],
            "z.overpass-api.de": [HttpReply(504, b"", {}, 0.01)],
            "lz4.overpass-api.de": [HttpReply(504, b"", {}, 0.01)],
            "overpass.openstreetmap.fr": [HttpReply(403, b"white-listed usages only", {}, 0.01)],
            "maps.mail.ru": [ok()],
        }
    )
    c = client(t, allow_last_resort=False)
    with pytest.raises(OsxpError) as err:
        asyncio.run(c.fetch_layer(TILE, "coastline"))
    assert err.value.code == "OSM_LAYER_UNAVAILABLE"
    assert "maps.mail.ru" not in {h for h, _ in t.sent}


def test_a_bake_of_more_roads_answers_a_build_that_wants_fewer() -> None:
    """A library baked at road level 5 holds every road a level below it wants, and more.

    Handing it over whole would flatten the mesh under tracks and service roads the user's
    settings say nothing about, so the extra is dropped on reading instead, and one bake serves
    every level (a user asked why 2, 3 and 4 were refused, 2026-09-25).

    Proved against real bakes of +47+013 from the Austrian extract: the level 5 narrowed to
    level 3 came out with the same 393 698 nodes, the same 34 813 ways and the same digest as a
    level 3 baked from the same data. This test says the same thing in miniature.
    """
    import orjson

    from orthostudio.sources.osm import layers_for, narrowed, snapshot_from_overpass

    five = {s.name: s for s in layers_for(5)}["small_roads"]
    three = {s.name: s for s in layers_for(3)}["small_roads"]

    def body(kinds: dict[int, str]) -> bytes:
        elements: list[dict[str, object]] = []
        for i, (way_id, highway) in enumerate(sorted(kinds.items())):
            a, b = 100 + 2 * i, 101 + 2 * i
            elements += [
                {"type": "node", "id": a, "lat": 47.0 + i / 1000, "lon": 13.0},
                {"type": "node", "id": b, "lat": 47.0 + i / 1000, "lon": 13.001},
                {"type": "way", "id": way_id, "nodes": [a, b], "tags": {"highway": highway}},
            ]
        return orjson.dumps({"elements": elements})

    every = {1: "tertiary", 2: "residential", 3: "unclassified", 4: "service", 5: "track"}
    wanted = {k: v for k, v in every.items() if v in ("tertiary", "residential", "unclassified")}

    baked = snapshot_from_overpass(TILE, five, body(every))
    real = snapshot_from_overpass(TILE, three, body(wanted))
    cut = narrowed(baked, three)

    assert cut is not None
    assert cut.counts == real.counts == {"nodes": 6, "ways": 3, "relations": 0}
    assert cut.digest == real.digest, "narrowing must give what that level would have been given"
    assert {w.id for w in cut.ways} == {1, 2, 3}  # the service road and the track are gone
    assert {n.id for n in cut.nodes} == {100, 101, 102, 103, 104, 105}  # and their nodes with them
    assert cut.selectors == tuple(three.selectors)

    # the other way round is refused: a level 3 bake cannot answer a level 5 build
    assert narrowed(real, five) is None
    # and a bake holding a selector we cannot read is refused, never guessed at: the wanted set
    # is a subset of it, so only the unreadable one can stop us
    odd = replace(five, selectors=(*five.selectors, 'relation["natural"="water"]'))
    assert (
        narrowed(
            replace(baked, selectors=odd.selectors), replace(three, selectors=odd.selectors[-1:])
        )
        is None
    )


def test_the_status_page_says_when_a_slot_frees() -> None:
    """These servers count queries per address and their status page says exactly when the next
    slot frees. We guessed sixty seconds instead of reading it, and a user whose address had
    spent its quota watched five mirrors refuse and the build give up (2026-09-24)."""
    from orthostudio.sources.osm import slot_wait_s

    free = "Connected as: 2999320354\nRate limit: 4\n4 slots available now.\n"
    assert slot_wait_s(free) == 0.0
    one = "Rate limit: 2\nSlot available after: 2026-09-24T21:36:12Z, in 140 seconds.\n"
    assert slot_wait_s(one) == 140.0
    two = (
        "Slot available after: 2026-09-24T21:40:00Z, in 240 seconds.\n"
        "Slot available after: 2026-09-24T21:34:12Z, in 12 seconds.\n"
    )
    assert slot_wait_s(two) == 12.0  # the soonest, not the last read
    assert slot_wait_s("Slot available after: X, in -3 seconds.") == 0.0  # never negative
    assert slot_wait_s("Connected as: 1\nCurrent time: now\n") is None  # says neither
    assert slot_wait_s("") is None


def test_a_429_asks_the_status_page_when_a_slot_frees() -> None:
    """The number these servers publish beats the minute we guessed, and the board is shared by
    every tile in flight, so one small request buys the whole build that number.

    It was read only by Checks when this was written, which is nowhere a build passes: the value
    never reached the thing it was for (found attacking the change, 2026-09-24).
    """
    status = HttpReply(200, b"Rate limit: 2\nSlot available after: X, in 140 seconds.\n", {}, 0.01)
    quota = HttpReply(429, b"", {}, 0.01)
    t = ScriptedTransport(
        {
            "overpass-api.de": [quota, status],
            "z.overpass-api.de": [ok()],
            "lz4.overpass-api.de": [ok()],
            "overpass.openstreetmap.fr": [ok()],
            "maps.mail.ru": [ok()],
        }
    )
    c = client(t)
    asyncio.run(c.fetch_layer(TILE, "coastline"))
    assert [what for _, what in t.sent].count("GET") == 1, "the status page is asked once"
    # and the cluster is held for the 140 s it named, not for the minute we would have guessed.
    # Asserting only that the breaker is open passed with a version that read the page and set
    # nothing, since the 429 had already opened it (found in review, 2026-09-24).
    held = c._board.soonest(["de"]) - time.monotonic()
    assert 100.0 < held <= 140.0, f"held for {held:.0f} s, not the 140 the page named"


def test_the_rounds_wait_for_what_the_servers_said(clock: VirtualClock) -> None:
    """One clock decides when to ask again: the breakers, which carry what each server said.

    A schedule of our own woke the round before the servers were ready, found nobody left to ask
    and ended the layer after a minute, which is the very thing the patience had been raised to
    fix. The test that guarded it only did arithmetic on two constants and stayed green
    throughout (found in review, 2026-09-24), so this one drives the client and measures.
    """
    quota = HttpReply(429, b"", {"retry-after": "2"}, 0.0)
    hosts = {m.interpreter.split("/")[2] for m in MIRRORS} | {
        m.status_url.split("/")[2] for m in MIRRORS if m.status_url
    }
    t = ScriptedTransport({host: [quota] for host in hosts})
    c = client(t, rounds=3)

    # measured on the client's own clock, which moves only by the waits it asks for
    started = clock.monotonic()
    with pytest.raises(OsxpError):
        clock.run(c.fetch_layer(TILE, "coastline", deadline=started + 60.0))
    took = clock.monotonic() - started

    # a 429 sets the whole cluster aside, so a round asks one machine per cluster
    clusters = len({m.cluster for m in MIRRORS})
    asked = [host for host, what in t.sent if what != "GET"]
    assert len(asked) >= 3 * clusters, f"a round gave up without asking anyone: {asked}"
    assert took >= 2.0 * 2, f"it did not wait the two seconds each server named ({took:.1f} s)"


def test_a_quota_refusal_is_said_in_plain_words() -> None:
    """A user built almost a whole state, then read "instantly fails" with no idea why: the public
    servers count requests per internet address, and a region is hundreds of them (2026-09-23).
    The refusal has its own code, and when every server refuses for that reason the tile says so
    rather than "could not be obtained from any mirror"."""
    answer = HttpReply(429, b"", {"retry-after": "600"}, 0.01)
    hosts = (
        "overpass-api.de",
        "z.overpass-api.de",
        "lz4.overpass-api.de",
        "overpass.openstreetmap.fr",
        "maps.mail.ru",
    )
    t = ScriptedTransport({host: [answer] for host in hosts})
    c = client(t)
    with pytest.raises(OsxpError) as err:
        asyncio.run(c.fetch_layer(TILE, "coastline"))
    assert err.value.code == "OSM_LAYER_UNAVAILABLE"
    assert "not taking more requests from your address" in err.value.message
    assert "10 min" in err.value.context["attempts"]  # retry-after, in minutes
    assert "fewer tiles at a time" in err.value.remedy
    assert [a.error for a in c.attempts][:1] == ["OSM_MIRROR_RATE_LIMITED"]


def test_the_failure_says_what_each_mirror_answered() -> None:
    """2026-09-22: three users read "could not be obtained from any mirror" and no more, while
    the client knew that one machine timed out and another answered 403."""
    t = ScriptedTransport(
        {
            "overpass-api.de": [HttpReply(0, b"", {}, 5.0, "ConnectTimeout")],
            "z.overpass-api.de": [HttpReply(403, b"white-listed usages only", {}, 0.01)],
            "lz4.overpass-api.de": [HttpReply(504, b"", {}, 0.01)],
            "maps.mail.ru": [HttpReply(504, b"", {}, 0.01)],
        }
    )
    with pytest.raises(OsxpError) as err:
        asyncio.run(client(t).fetch_layer(TILE, "coastline"))
    said = err.value.context["attempts"]
    assert "de: OSM_MIRROR_UNREACHABLE (ConnectTimeout)" in said
    assert "z: OSM_MIRROR_REJECTED (HTTP 403)" in said
    assert said in err.value.message  # and the user reads it, not only the journal


def test_a_dead_machine_does_not_delay_its_sibling() -> None:
    """``attempt_delay_s`` is politeness towards a cluster that pushed back (a 429, a 5xx, a
    query it could not finish). A machine that does not answer at all says nothing about its
    cluster: on 2026-09-22 ``lz4`` was dead and ``z``, its sibling, was the mirror to ask."""
    t = ScriptedTransport(
        {
            "overpass-api.de": [HttpReply(0, b"", {}, 0.01, "ConnectTimeout")],
            "z.overpass-api.de": [ok()],
        }
    )
    c = client(t, attempt_delay_s=5.0)

    async def timed() -> float:
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        await c.fetch_layer(TILE, "coastline")
        return loop.time() - t0

    assert asyncio.run(timed()) < 1.0

    busy = ScriptedTransport(
        {
            "overpass-api.de": [HttpReply(503, b"", {}, 0.01)],
            "z.overpass-api.de": [ok()],
        }
    )
    slow = client(busy, attempt_delay_s=0.2)

    async def timed_busy() -> float:
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        await slow.fetch_layer(TILE, "coastline")
        return loop.time() - t0

    assert asyncio.run(timed_busy()) >= 0.2  # the cluster said it was loaded: it is waited for


def test_a_new_build_gives_every_mirror_another_chance() -> None:
    """The breaker is right within a build and wrong between two: on 2026-09-22 a mirror put
    aside for an hour made every later build fail in seconds, with quitting the app as the only
    way out. ``MirrorBoard.reset()`` is what the job runner calls when a build starts."""
    t = ScriptedTransport(
        {
            "overpass-api.de": [HttpReply(504, b"", {}, 0.01), ok()],
            "z.overpass-api.de": [ok()],
        }
    )
    board = MirrorBoard()
    c = client(t, board=board, cooldown_s=3600.0)
    asyncio.run(c.fetch_layer(TILE, "coastline"))
    assert c.health_snapshot()["de"].state == "open"

    board.reset()
    assert c.health_snapshot()["de"].state == "closed"
    assert asyncio.run(c.fetch_layer(TILE, "water")).mirror == "de"


def test_every_mirror_down_raises_osm_layer_unavailable(clock: VirtualClock) -> None:
    # the rounds wait for the breakers and spend the caller's deadline doing it, so a test that
    # wants to see them all needs a budget and cooldowns it can outlast; on the client's own
    # clock those waits take no real time
    t = ScriptedTransport({})
    c = client(t, cooldown_s=0.02)
    with pytest.raises(OsxpError) as err:
        clock.run(c.fetch_layer(TILE, "coastline", deadline=clock.monotonic() + 30.0))
    assert err.value.code == "OSM_LAYER_UNAVAILABLE"
    assert err.value.context["layer"] == "coastline"
    assert err.value.context["tile"] == "+43+005"
    # one attempt per mirror in a round, and the rounds go on while the budget lasts: what must
    # never happen is eight attempts on the same machine and none on the others
    assert len(t.sent) >= len(MIRRORS) * 3
    assert len(set(t.by_host)) == len(MIRRORS), "every mirror was tried"
    assert max(t.peak_by_host.values()) == 1, "never two at once on the same machine"


def test_a_busy_mirror_is_asked_again_in_the_next_round() -> None:
    """2026-09-22: every public Overpass machine was answering 504 on and off, and a single pass
    over the list failed the tile and the whole build with it. A 504 means busy, not broken."""
    t = ScriptedTransport(
        {
            "overpass-api.de": [HttpReply(504, b"", {}, 0.01), ok()],
            "z.overpass-api.de": [HttpReply(504, b"", {}, 0.01)],
            "lz4.overpass-api.de": [HttpReply(504, b"", {}, 0.01)],
            "overpass.openstreetmap.fr": [HttpReply(403, b"", {}, 0.01)],
            "maps.mail.ru": [HttpReply(504, b"", {}, 0.01)],
        }
    )
    c = client(t, cooldown_s=0.02, busy_cooldown_s=0.02)
    assert (
        asyncio.run(c.fetch_layer(TILE, "coastline", deadline=time.monotonic() + 30.0)).mirror
        == "de"
    )
    assert len(t.sent) == len(MIRRORS) + 1  # a whole round refused, then the first of the next


def test_a_refusal_of_principle_is_not_asked_twice() -> None:
    """Only what may pass is worth another round: ``.fr``'s 403 will be the same in a minute."""
    mirrors = (Mirror(code="fr", interpreter="https://fr.example/api/interpreter", cluster="fr"),)
    t = ScriptedTransport({"fr.example": [HttpReply(403, b"white-listed usages only", {}, 0.01)]})
    c = OverpassClient(mirrors, t, attempt_delay_s=0.0, min_interval_s=0.0)
    with pytest.raises(OsxpError):
        asyncio.run(c.fetch_layer(TILE, "coastline"))
    assert len(t.sent) == 1


def test_the_breaker_keeps_a_dead_mirror_out_of_the_next_layer() -> None:
    t = ScriptedTransport(
        {
            "overpass-api.de": [HttpReply(504, b"", {}, 0.01)],
            "z.overpass-api.de": [ok()],
        }
    )
    c = client(t)
    asyncio.run(c.fetch_layer(TILE, "coastline"))
    asyncio.run(c.fetch_layer(TILE, "water"))
    assert [h for h, _ in t.sent] == [
        "overpass-api.de",
        "z.overpass-api.de",
        "z.overpass-api.de",
    ]


def test_the_breaker_half_opens_after_the_cooldown() -> None:
    t = ScriptedTransport(
        {
            "overpass-api.de": [HttpReply(504, b"", {}, 0.01), ok()],
            "z.overpass-api.de": [ok()],
        }
    )
    c = client(t, cooldown_s=0.05, busy_cooldown_s=0.05)  # a 504 is busy, not down
    asyncio.run(c.fetch_layer(TILE, "coastline"))
    assert c.health_snapshot()["de"].state == "open"
    asyncio.run(asyncio.sleep(0.06))
    assert c.health_snapshot()["de"].state == "half-open"
    assert asyncio.run(c.fetch_layer(TILE, "water")).mirror == "de"
    assert c.health_snapshot()["de"].state == "closed"


def test_no_more_than_two_requests_in_flight_per_cluster() -> None:
    """Two a *cluster*, not two a machine: ``z`` and ``lz4`` are one German cluster and one
    per-IP quota, so five layers still run two at a time, and the last resort is left alone."""
    t = ScriptedTransport({"overpass-api.de": [ok()], "z.overpass-api.de": [ok()]})
    t.delay = 0.02
    c = client(t)
    got = asyncio.run(c.fetch_tile(TILE, road_level=2))
    assert set(got) == {"airports", "big_roads", "small_roads", "coastline", "water"}
    assert t.peak_by_host == {"overpass-api.de": 2}
    assert t.peak == 2 and "maps.mail.ru" not in {h for h, _ in t.sent}


def test_two_clusters_answer_four_layers_at_once() -> None:
    """The quota is per cluster, so a second cluster doubles what a tile downloads at once. Two
    of the three machines of the registry are one cluster today; the day a second public server
    outside it is usable again, this is what it buys."""
    mirrors = (
        Mirror(code="a", interpreter="https://a.example/api/interpreter", cluster="a"),
        Mirror(code="b", interpreter="https://b.example/api/interpreter", cluster="b"),
    )
    t = ScriptedTransport({"a.example": [ok()], "b.example": [ok()]})
    t.delay = 0.02
    c = OverpassClient(mirrors, t, attempt_delay_s=0.0, min_interval_s=0.0)
    asyncio.run(c.fetch_tile(TILE, road_level=2))
    assert t.peak_by_host == {"a.example": 2, "b.example": 2}
    assert t.peak == 4


def test_a_mirror_found_dead_is_not_waited_for_again() -> None:
    """2026-09-14: lz4 refused connections, and the four layers of every tile each waited for
    its 5 s connect timeout, then 5 s more before asking the next mirror. The layers waiting for
    lz4's slot now go elsewhere once it is found dead, at once, and so does the next tile."""
    t = ScriptedTransport(
        {
            "overpass-api.de": [HttpReply(0, b"", {}, 0.2, "ConnectTimeout")],
            "z.overpass-api.de": [ok()],
        }
    )
    t.host_delay = {"overpass-api.de": 0.2}
    board = MirrorBoard()
    c = client(t, attempt_delay_s=5.0, max_in_flight=1, board=board)

    async def timed(cl: OverpassClient) -> float:
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        await cl.fetch_tile(TILE, road_level=1)
        return loop.time() - t0

    assert asyncio.run(timed(c)) < 2.0  # no 5 s wait before another cluster's mirror
    hosts = [h for h, _ in t.sent]
    assert hosts.count("overpass-api.de") == 1  # the others did not queue behind it
    assert c.health_snapshot()["de"].state == "open"

    t.sent.clear()
    nxt = client(t, attempt_delay_s=5.0, board=board)  # the next tile of the build
    asyncio.run(timed(nxt))
    assert {h for h, _ in t.sent} == {"z.overpass-api.de"}
    assert client(t).health_snapshot()["de"].state == "closed"  # a board of its own


def test_the_tile_reports_each_layer_and_its_download_rate() -> None:
    t = ScriptedTransport({"overpass-api.de": [ok()], "z.overpass-api.de": [ok()]})
    t.delay = 0.01
    seen: list[tuple[float, str]] = []
    got = asyncio.run(
        client(t).fetch_tile(TILE, road_level=1, progress=lambda f, m: seen.append((f, m)))
    )
    assert len(got) == 4
    layer_reports = [f for f, _ in seen]
    assert [f for f in layer_reports if f in (0.25, 0.5, 0.75, 1.0)] == [0.25, 0.5, 0.75, 1.0]
    last = seen[-1][1]
    assert last.startswith("+43+005: 4 of 4 back: ")
    for word in ("airports", "roads", "water", "coastline"):
        assert word in last, last
    # the rate rides along only when the average says something: on a machine busy enough that
    # these four small answers spread over a minute it does not, and that is the point of it
    assert last.endswith(" MB/s)") or "MB/s" not in last

    # A map data server sends nothing until it has worked the whole answer out, so the line sat
    # at "0/4 OSM layers" with the rate falling to "0.0 MB/s" for minutes, which is also what a
    # build that has stopped looks like. A user watching it said it told him nothing (2026-09-23).
    four = ["airports", "big_roads", "water", "coastline"]
    waiting = osm_progress_message(TILE, four, [], 0, 3.0)
    assert waiting == "+43+005: waiting for the map data server (airports, roads, water, coastline)"
    assert "MB/s" not in osm_progress_message(TILE, four, [], 12_000, 140.0), (
        "an average over a long wait is not a rate"
    )
    assert (
        osm_progress_message(TILE, four, ["airports", "big_roads"], 4_200_000, 3.0)
        == "+43+005: 2 of 4 back: airports, roads (1.4 MB/s)"
    )


def test_the_minimum_interval_between_two_requests_is_respected() -> None:
    t = ScriptedTransport({"overpass-api.de": [ok()]})
    c = client(t, min_interval_s=0.05, max_in_flight=1)

    async def two() -> float:
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        await c.fetch_tile(TILE, layers=["coastline", "water"])
        return loop.time() - t0

    assert asyncio.run(two()) >= 0.05


# -- a local HTTP server ---------------------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    """Serves the recorded answers of ``server.plan`` (one entry per request path)."""

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:  # silence the test output
        return

    def _reply(self, status: int, body: bytes, headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # BaseHTTPRequestHandler naming
        status, body, headers = self.server.plan(self.path, b"")  # type: ignore[attr-defined]
        self._reply(status, body, headers)

    def do_POST(self) -> None:  # BaseHTTPRequestHandler naming
        length = int(self.headers.get("Content-Length", "0"))
        payload = self.rfile.read(length)
        status, body, headers = self.server.plan(self.path, payload)  # type: ignore[attr-defined]
        self._reply(status, body, headers)


@pytest.fixture
def local_overpass():  # type: ignore[no-untyped-def]
    """A local Overpass-like server; the test sets ``srv.answers`` per path."""
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.answers = {}  # type: ignore[attr-defined]
    srv.seen = []  # type: ignore[attr-defined]

    def plan(path: str, payload: bytes) -> tuple[int, bytes, dict[str, str]]:
        srv.seen.append((path, payload.decode()))  # type: ignore[attr-defined]
        return srv.answers.get(path, (404, b"{}", {}))  # type: ignore[attr-defined]

    srv.plan = plan  # type: ignore[attr-defined]
    # a short poll so that shutdown() returns at once
    thread = threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


def _local_mirrors(port: int) -> tuple[Mirror, ...]:
    base = f"http://127.0.0.1:{port}"
    return (
        Mirror("first", f"{base}/first/interpreter", "a", f"{base}/first/status"),
        Mirror("second", f"{base}/second/interpreter", "b", f"{base}/second/status"),
    )


def test_local_server_health_and_failover(local_overpass) -> None:  # type: ignore[no-untyped-def]
    port = local_overpass.server_address[1]
    local_overpass.answers = {
        "/first/status": (403, b"forbidden", {}),  # the .fr case: 403 does not disqualify
        "/second/status": (200, b"connected as: 1\n", {}),
        "/first/interpreter": (429, b"", {"Retry-After": "5"}),
        "/second/interpreter": (200, COASTLINE, {}),
    }
    c = OverpassClient(
        _local_mirrors(port),
        CurlTransport(),
        attempt_delay_s=0.0,
        min_interval_s=0.0,
        cooldown_s=30.0,
    )

    async def go() -> tuple[dict[str, MirrorHealth], OsmSnapshot]:
        async with c:
            health = await c.check_health()
            snap = await c.fetch_layer(TILE, "coastline")
            return health, snap

    health, snap = asyncio.run(go())
    assert health["first"].healthy is True and health["first"].status == 403
    assert health["second"].healthy is True
    assert snap.mirror == "second"
    assert snap.generator.startswith("Overpass API")
    assert snap.osm_base == "2026-09-11T20:46:21Z"
    sent = [body for path, body in local_overpass.seen if path.endswith("interpreter")]
    assert all(b.startswith("data=%5Bout%3Ajson%5D") for b in sent)


def test_local_server_unhealthy_mirror_is_put_aside(local_overpass) -> None:  # type: ignore[no-untyped-def]
    port = local_overpass.server_address[1]
    local_overpass.answers = {
        "/first/status": (503, b"", {}),
        "/second/status": (200, b"ok", {}),
        "/first/interpreter": (200, COASTLINE, {}),
        "/second/interpreter": (200, COASTLINE, {}),
    }
    c = OverpassClient(
        _local_mirrors(port), CurlTransport(), attempt_delay_s=0.0, min_interval_s=0.0
    )

    async def go() -> OsmSnapshot:
        async with c:
            await c.check_health()
            return await c.fetch_layer(TILE, "coastline")

    assert asyncio.run(go()).mirror == "second"


# -- the rounds know when the caller stops waiting ---------------------------------------------


def test_a_layer_does_not_start_a_round_it_has_no_time_for() -> None:
    """A third round sleeps forty seconds and asks three machines. Begun with five seconds left,
    it wastes them and the build then says "timed out" instead of naming the servers that
    refused (review of 2026-09-23, section 2)."""
    import time as _time

    busy = HttpReply(504, b"", {}, 0.01)
    transport = ScriptedTransport({m.interpreter.split("/")[2]: [busy] for m in MIRRORS})
    c = client(transport, rounds=3)

    async def go() -> float:
        started = _time.monotonic()
        with pytest.raises(OsxpError) as caught:
            await c.fetch_layer(TileRef(43, 5), "coastline", deadline=_time.monotonic() + 0.2)
        assert caught.value.code == "OSM_LAYER_UNAVAILABLE"
        assert "no time left" in str(caught.value.context.get("attempts", ""))
        return _time.monotonic() - started

    took = run(go())
    assert took < 5.0, f"it waited {took:.1f} s for rounds the caller would never see"


def test_the_deadline_is_the_budget_and_more_room_is_more_rounds(clock: VirtualClock) -> None:
    """Since 0.1.15 the caller's deadline is what bounds the asking, not a count of our own:
    more room is more attempts, and no deadline at all is one round and the answer.

    On the machine's clock it failed a full parallel run with ``10 <= 9`` (2026-09-25). A round
    after the first starts when the first breaker is due, and one set a moment later than the
    others was still shut when the pass reached it: that run asked four mirrors where the other
    asked five. ``rounds=2`` had made both runs two rounds anyway, which left the deadline
    nothing to decide. On a clock of its own each round comes exactly when its breakers are due,
    and the deadline alone says how many there are.
    """
    busy = HttpReply(504, b"", {}, 0.01)
    aside = 0.02  # how long a busy machine is set aside, so how far apart the rounds are

    def asked(deadline_in: float | None) -> int:
        transport = ScriptedTransport({m.interpreter.split("/")[2]: [busy] for m in MIRRORS})
        c = client(transport, cooldown_s=aside, busy_cooldown_s=aside)

        async def go() -> None:
            with pytest.raises(OsxpError):
                await c.fetch_layer(
                    TileRef(43, 5),
                    "coastline",
                    deadline=None if deadline_in is None else clock.monotonic() + deadline_in,
                )

        clock.run(go())
        return len(transport.sent)

    # the deadline is the budget, so more room is more rounds, and none at all is one round.
    # ROUNDS, forty, is far off: what stops the asking here is the deadline
    assert asked(None) == len(MIRRORS)
    assert asked(2.5 * aside) == 3 * len(MIRRORS)  # rounds at 0, 1 and 2 times aside
    assert asked(5.5 * aside) == 6 * len(MIRRORS)


def test_a_busy_machine_is_set_aside_for_seconds_not_for_ten_minutes() -> None:
    """A 504 means the machine or its upstream could not finish this query, not that it is down.

    It took the cooldown built for a machine that is down, 600 s and doubling, and nothing showed
    while the rounds gave every breaker back before asking again. With the breakers as the one
    clock that mis-tuning cost a layer two thirds of its attempts (measured, 2026-09-25).
    """
    from orthostudio.sources.osm import BUSY_COOLDOWN_S, MAX_COOLDOWN_S, OverpassClient

    # what the rounds are willing to wait for and what gets the busy wait must be one set, or
    # one keeps asking while the other shuts the machine for ten minutes (review, 2026-09-25)
    assert all(OverpassClient.busy(code) for code in (500, 501, 502, 503, 504, 520))
    assert not OverpassClient.busy(403) and not OverpassClient.busy(429)
    assert BUSY_COOLDOWN_S < MAX_COOLDOWN_S / 10, "busy is not down"

    busy = HttpReply(504, b"", {}, 0.01)
    t = ScriptedTransport({m.interpreter.split("/")[2]: [busy] for m in MIRRORS})
    c = client(t)
    with pytest.raises(OsxpError):
        run(c.fetch_layer(TILE, "coastline", deadline=time.monotonic() + 0.1))
    held = c._board.soonest(["de"]) - time.monotonic()
    assert 0 < held <= BUSY_COOLDOWN_S, (
        f"held for {held:.0f} s, not the {BUSY_COOLDOWN_S:.0f} of a busy machine"
    )


def test_a_wait_longer_than_the_budget_is_not_taken() -> None:
    """A server that names ten minutes when the tile has five has said no, not "later".

    Until 0.1.15 this was a schedule of our own: the round slept twenty seconds, gave every
    breaker back and asked again, which learnt nothing and cost forty seconds a layer. Now the
    breakers are the one clock and the caller's deadline is the budget for them, so a wait that
    does not fit ends the layer at once, with the reason said.
    """
    import time as _time

    quota = HttpReply(429, b"", {"retry-after": "600"}, 0.01)
    transport = ScriptedTransport({m.interpreter.split("/")[2]: [quota] for m in MIRRORS})
    c = client(transport, rounds=3)

    async def go() -> float:
        started = _time.monotonic()
        with pytest.raises(OsxpError) as caught:
            await c.fetch_layer(TileRef(43, 5), "coastline", deadline=started + 30.0)
        assert "no time left for another round" in str(caught.value.context.get("attempts", ""))
        return _time.monotonic() - started

    took = run(go())
    assert took < 25.0, f"it waited {took:.0f} s for a slot it had no time for"
    queried = [host for host, what in transport.sent if what != "GET"]  # the status pages aside
    assert len(queried) <= len(MIRRORS), "nobody is asked twice while the quota holds"


def test_a_quota_refusal_never_doubles_whether_or_not_a_delay_is_named() -> None:
    """The public servers mostly send 429 with no ``Retry-After``. Telling a quota refusal apart
    by whether that header came meant the commonest one fell through to the cooldown built for a
    machine that is down: the cluster shut for ten minutes, then twenty, then forty, which is the
    outage of 22 September made by us instead of by them (found in review, 2026-09-23)."""
    from orthostudio.sources.osm import COOLDOWN_S, QUOTA_COOLDOWN_S, MirrorBoard, _retry_after

    def closes(*, seconds: float | None, quota: bool) -> list[int]:
        board = MirrorBoard()
        board.register(MIRRORS, COOLDOWN_S)
        out: list[int] = []
        for _ in range(3):
            board.open("de", reason="t", seconds=seconds, quota=quota)
            state = board._states["de"]
            out.append(round(state.open_until - time.monotonic()))
            state.open_until = 0.0
        return out

    assert closes(seconds=None, quota=True) == [QUOTA_COOLDOWN_S] * 3
    assert closes(seconds=5.0, quota=True) == [5, 5, 5]
    assert closes(seconds=7200.0, quota=True) == [3600, 3600, 3600]  # an hour is the most
    doubling = closes(seconds=None, quota=False)  # a machine that is down still doubles
    assert doubling == [COOLDOWN_S, 2 * COOLDOWN_S, 4 * COOLDOWN_S]

    # and the header is read however it is written (RFC 9110 allows a date)
    assert _retry_after({"retry-after": "5.5"}) == 5.5
    assert _retry_after({"retry-after": "nonsense"}) is None
    assert (_retry_after({"retry-after": "Wed, 23 Sep 2036 20:00:00 GMT"}) or 0) > 0


def test_a_429_shuts_the_cluster_for_what_it_asked_and_no_longer() -> None:
    """Through the client, not the board: what a tile actually meets."""
    quota = HttpReply(429, b"", {}, 0.01)  # no Retry-After, as they send
    transport = ScriptedTransport({m.interpreter.split("/")[2]: [quota] for m in MIRRORS})
    c = client(transport, rounds=1)

    async def go() -> None:
        with pytest.raises(OsxpError):
            await c.fetch_layer(TileRef(43, 5), "coastline")

    run(go())
    aside = c._board.last_errors()
    assert aside, "every mirror answered 429"
    for code in aside:
        state = c._board._states[code]
        left = state.open_until - time.monotonic()
        assert left <= 61.0, f"{code} is shut for {left:.0f} s over a quota refusal"


def test_a_failure_never_brings_a_reopen_forward() -> None:
    """The doctor probes every mirror without asking the breaker, so running it because builds
    had started failing replaced the hour a server had asked for with the ten minutes of an
    ordinary failure, and the next build asked that server again at once (found in review,
    2026-09-23)."""
    from orthostudio.sources.osm import Mirror, MirrorBoard

    def board() -> MirrorBoard:
        b = MirrorBoard()
        b.register(
            [Mirror(code="A", interpreter="https://example.invalid/api", cluster="A")], 600.0
        )
        return b

    asked = board()
    asked.open("A", reason="429 Too Many Requests", seconds=3600.0, quota=True)
    hour = asked._states["A"].open_until
    asked.open("A", reason="the doctor could not reach it")  # a health probe, not a refusal
    assert asked._states["A"].open_until >= hour
    # ``rate_limited`` went with the blanket reopen it was written for: since 0.1.15 the rounds
    # never clear a breaker, so nothing needs to be told apart from an ordinary failure

    # a machine that is down still backs off as it did
    down = board()
    waits = []
    for _ in range(3):
        down.open("A", reason="down")
        waits.append(round(down._states["A"].open_until - time.monotonic()))
        down._states["A"].open_until = 0.0  # as time passing would leave it
    assert waits == [600, 1200, 2400]

    # and a success clears everything, whatever was asked for
    done = board()
    done.open("A", reason="429", seconds=3600.0, quota=True)
    done.close("A", cooldown_s=600.0)
    assert done._states["A"].open_until == 0.0
