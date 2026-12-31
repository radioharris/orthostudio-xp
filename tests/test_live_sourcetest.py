# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The test of a photo source before a flight (orthostudio.live.sourcetest)."""

from __future__ import annotations

import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from orthostudio.imagery.grid import wgs84_to_tile
from orthostudio.live import providers, sourcetest
from serving import serve

PHOTO = b"\xff\xd8" + bytes(20_000)


@pytest.fixture
def server():
    """A source's server: ``answer(path)`` gives the status and the body, sent in pieces with
    ``pause`` seconds between them."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            http.asked.append(self.path)
            status, body = http.answer(self.path)
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Type", http.kind)
            self.end_headers()
            for i in range(0, len(body), 4000):
                self.wfile.write(body[i : i + 4000])
                time.sleep(http.pause)

        def log_message(self, *_args: object) -> None:
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    http.daemon_threads = True
    http.handle_error = lambda *_: None  # the test leaves before the last answers
    http.asked = []
    http.answer = lambda _path: (200, PHOTO)
    http.kind, http.pause = "image/jpeg", 0
    serve(http)
    yield http
    http.shutdown()
    http.server_close()


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, seconds in (("RAMP_S", 0.05), ("RATE_S", 0.4), ("TIMEOUT_S", 1.0)):
        monkeypatch.setattr(sourcetest, name, seconds)


def source(server: Any, **changed: Any) -> providers.Provider:
    url = f"http://127.0.0.1:{server.server_address[1]}/{{zoom}}/{{x}}/{{y}}"
    fixed = {"url_template": url, "max_in_flight": 4, "placeholder": None}
    return providers.provider("Arc").model_copy(update={**fixed, **changed})


def test_a_source_that_answers_has_its_figures(
    server: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sourcetest, "FAST_MB_S", 0.1)
    got = sourcetest.try_source(source(server), (43.66, 7.21))
    assert got["answer"] == "fast" and got["mb_s"] > 0.1 and got["ms"] >= 0
    monkeypatch.setattr(sourcetest, "FAST_MB_S", 1e6)
    assert sourcetest.try_source(source(server), (43.66, 7.21))["answer"] == "slow"


def test_the_rate_keeps_under_the_source_s_ceiling(server: Any) -> None:
    sourcetest.try_source(source(server, server_req_per_s=20), (43.66, 7.21))
    assert len(server.asked) < 25  # the first photos, the pings, then 20 a second


@pytest.mark.parametrize(
    ("status", "answer"),
    [(401, "refused"), (403, "refused"), (502, "silent"), (404, "no_photo")],
)
def test_a_source_that_gives_no_photo(server: Any, status: int, answer: str) -> None:
    server.answer = lambda _path: (status, b"no")
    assert sourcetest.try_source(source(server), (43.66, 7.21)) == {"answer": answer}


def test_a_source_asked_too_fast_does_not_refuse(server: Any) -> None:
    server.answer = lambda _path: (403, b"no")
    assert sourcetest.try_source(source(server, pushback_status=(403,))) == {"answer": "silent"}


def test_a_source_that_never_answers(server: Any) -> None:
    server.answer = lambda _path: (time.sleep(3), (200, PHOTO))[1]
    assert sourcetest.try_source(source(server)) == {"answer": "silent"}


def test_a_lost_request_is_asked_again(server: Any) -> None:
    server.answer = lambda _path: (502, b"") if len(server.asked) == 1 else (200, PHOTO)
    assert "mb_s" in sourcetest.try_source(source(server))


def test_a_page_is_not_a_photo(server: Any) -> None:
    server.kind = "text/html; charset=utf-8"
    assert sourcetest.try_source(source(server)) == {"answer": "silent"}


def test_a_connection_too_slow_for_a_whole_photo_has_its_rate(server: Any) -> None:
    server.answer = lambda _path: (200, PHOTO if len(server.asked) < 6 else bytes(400_000))
    server.pause = 0.02
    assert sourcetest.try_source(source(server))["mb_s"] > 0


def test_a_source_that_asks_to_slow_down_is_left_alone(server: Any) -> None:
    server.answer = lambda _path: (200, PHOTO) if len(server.asked) < 20 else (429, b"")
    assert sourcetest.try_source(source(server))["answer"] == "slow"
    assert len(server.asked) <= 20 + 4  # one more for each photo asked at once


def test_a_source_that_stops_after_its_first_photos(server: Any) -> None:
    server.answer = lambda _path: (200, PHOTO) if len(server.asked) <= 4 else (time.sleep(9), b"")
    began = time.monotonic()
    assert sourcetest.try_source(source(server)) == {"answer": "silent"}
    assert time.monotonic() - began < 7  # one photo waited for, then the rate's first bytes


def test_the_time_of_a_photo_is_one_server_s(server: Any) -> None:
    """A new server would add the time to open a connection."""
    url = f"http://127.0.0.1:{server.server_address[1]}/{{switch:a,b,c,d}}/{{zoom}}/{{x}}/{{y}}"
    sourcetest.try_source(source(server, url_template=url), (43.66, 7.21))
    first = 2 * 2  # two places, each asked twice
    assert len({path.split("/")[1] for path in server.asked[first : first + 3]}) == 1


def test_where_a_source_is_tested(server: Any) -> None:
    """Where the map is, else where the source has photos: a map over the sea or another country
    says nothing of the source."""

    def tested_at(p: providers.Provider, at: tuple[float, float] | None) -> str | None:
        server.asked.clear()
        sourcetest.try_source(p, at)
        x, y = (int(v) for v in server.asked[-1].split("/")[2:])
        for name, place in places.items():
            u, v = wgs84_to_tile(*place, 16)
            if max(abs(x - int(u)), abs(y - int(v))) <= sourcetest.AROUND:
                return name
        return None

    places = {
        "nice": (43.66, 7.21),
        "paris": (48.86, 2.35),
        "madrid": (40.42, -3.70),
    }
    world = source(server)
    assert tested_at(world, places["nice"]) == "nice"
    assert tested_at(world, None) == "paris"
    x, y = (int(v) for v in wgs84_to_tile(*places["nice"], 16))
    server.answer = lambda asked: (404, b"") if asked == f"/16/{x}/{y}" else (200, PHOTO)
    assert tested_at(world, places["nice"]) == "paris"
    server.answer = lambda _path: (200, PHOTO)
    # its bounds hold a part of France, where it has no photo
    spain = source(server, extent="Spain", extent_bounds=(-9.5, 35.9, 4.4, 43.9))
    assert tested_at(spain, (43.60, 1.44)) == "madrid"
    # a source the pilot added may have photos of one region only
    assert tested_at(spain.model_copy(update={"custom": True}), places["nice"]) == "nice"


def test_every_country_shipped_has_its_place() -> None:
    for p in providers.registry().values():
        if p.extent and not p.custom:
            x, y = (int(v) for v in wgs84_to_tile(*sourcetest.IN_COUNTRY[p.extent], 16))
            assert providers.covers(p, x, y, 16), p.code
            assert not providers.no_photo(p, (16, x, y)), p.code
