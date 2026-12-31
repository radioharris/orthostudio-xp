# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The squares a zone will take, shown on the map before the build (idea 7, 2026-10-11).

Every mesh cell a zone covers a part of takes its level, so the sharp area runs in straight lines
up to a cell beyond the outline, and a zone under the zones above it may take none; a user saw it
only in X-Plane. The page now draws the cells, which must be the build's own: they are checked
here against :func:`orthostudio.dsf.zones.texture_map`, what the DSF is written from.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from orthostudio.api.zones_api import zones_router
from orthostudio.dsf.params import DsfParams
from orthostudio.dsf.zones import lowest_zl, texture_map
from orthostudio.model import TileRef
from orthostudio.zone_cells import zone_cells
from orthostudio.zones import parse_zones_document, zones_for_tile

anyio_backend = "asyncio"


def _ring(west: float, south: float, east: float, north: float) -> list[list[float]]:
    return [[west, south], [east, south], [east, north], [west, north], [west, south]]


ZONES = [
    {"id": "a", "name": "LSGG", "zl": 18, "polygon": _ring(6.09, 46.225, 6.13, 46.25)},
    {"id": "b", "name": "around", "zl": 17, "polygon": _ring(6.05, 46.20, 6.20, 46.30)},
    {"id": "c", "name": "inside a", "zl": 17, "polygon": _ring(6.10, 46.23, 6.11, 46.24)},
    {"id": "d", "name": "across", "zl": 17, "polygon": _ring(6.98, 46.50, 7.03, 46.53)},
]


def test_the_cells_are_the_builds_own() -> None:
    doc = parse_zones_document({"format": "osxp-zones-1", "zones": ZONES})
    got = {z["id"]: z for z in zone_cells(doc.zones, "BI", mesh_zl=19)}
    built: dict[int, int] = {17: 0, 18: 0}
    for tile in (TileRef(46, 6), TileRef(46, 7)):
        entries = zones_for_tile(doc.zones, tile, "BI", mesh_zl=19)
        params = DsfParams(default_zl=16, default_website="BI", mesh_zl=19, zone_list=entries)
        tmap = texture_map(tile, params)
        for zl in built:
            built[zl] += int((tmap.zl == zl).sum())
    assert got["a"]["count"] == built[18] == 20
    assert got["b"]["count"] + got["d"]["count"] == built[17]
    assert got["c"]["count"] == 0, "under the zone above it, it takes nothing"
    assert got["c"]["area"] == [] and got["d"]["count"] > 0
    # a's twenty cells are one rectangle: it covers what was drawn and runs less than a cell beyond
    (rings,) = got["a"]["area"]
    (outer,) = rings
    lons, lats = [p[0] for p in outer], [p[1] for p in outer]
    assert len(outer) == 5, "a rectangle of cells is four corners, not every cell's"
    assert min(lons) <= 6.09 < 6.13 <= max(lons) and min(lats) <= 46.225 < 46.25 <= max(lats)
    assert 6.09 - min(lons) < 0.02 and max(lons) - 6.13 < 0.02
    # b, around a, takes everything but a's cells: one polygon with a hole where a is
    (b_rings,) = got["b"]["area"]
    assert len(b_rings) == 2


def test_the_lowest_level_is_the_builds_own() -> None:
    """A tile's masks come down to its coarsest texture (``BuildSpec.tile_config``, a user at ZL15
    with the masks at 16, 2026-11-02): that level must be the one the DSF is written with."""
    low = {"id": "e", "name": "low", "zl": 14, "polygon": _ring(6.30, 46.30, 6.40, 46.40)}
    whole = {"id": "f", "name": "whole", "zl": 17, "polygon": _ring(6.0, 46.0, 7.0, 47.0)}
    seen = set()
    for zones in (ZONES, [*ZONES, low], [whole], [low, whole], [whole, low]):
        doc = parse_zones_document({"format": "osxp-zones-1", "zones": zones})
        for tile in (TileRef(46, 6), TileRef(46, 7)):
            entries = zones_for_tile(doc.zones, tile, "BI", mesh_zl=19)
            params = DsfParams(default_zl=16, default_website="BI", mesh_zl=19, zone_list=entries)
            lowest = lowest_zl(tile, entries, 16, 19)
            assert lowest == int(texture_map(tile, params).zl.min()), (tile, zones)
            seen.add(lowest)
    assert seen == {14, 16, 17}, "a coarser zone, the tile's own level, a zone over it all"


def _cells(zones: list[dict[str, Any]]) -> list[dict[str, Any]]:
    doc = parse_zones_document({"format": "osxp-zones-1", "zones": zones})
    return zone_cells(doc.zones, "BI", mesh_zl=19)


def test_an_edit_gives_the_cells_of_a_fresh_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tiles of the last call are kept: an edit, a new order or a zone less must not show
    the cells of before."""
    moved = {**ZONES[0], "polygon": _ring(6.16, 46.225, 6.18, 46.25)}
    for zones in (ZONES, [moved, *ZONES[1:]], ZONES[::-1], ZONES[1:], ZONES):
        after_the_last = _cells(zones)
        monkeypatch.setattr("orthostudio.zone_cells._last", {})
        assert after_the_last == _cells(zones)


def test_a_tile_with_too_many_zones_leaves_the_others_their_cells() -> None:
    full = [
        {"id": f"f{i}", "zl": 17, "polygon": _ring(8.1, 46.1 + i / 400, 8.2, 46.101 + i / 400)}
        for i in range(255)
    ]
    assert [z["id"] for z in _cells([*full, *ZONES])] == ["a", "b", "c", "d"]
    assert len(_cells([*full[:254], *ZONES])) == 258
    # one zone can be too many by itself: a comb whose teeth enter the tile
    edge = [[8.1 + (i // 2) / 700, 46.1 if i % 4 in (1, 2) else 45.95] for i in range(1040)]
    comb = {"id": "comb", "zl": 17, "polygon": [*edge, [edge[-1][0], 45.9], [8.1, 45.9]]}
    assert [z["id"] for z in _cells([comb, *ZONES])] == ["a", "b", "c", "d"]


@pytest.mark.anyio
async def test_the_page_asks_for_the_zones_it_holds(tmp_path: Path) -> None:
    app = FastAPI()
    app.include_router(zones_router(lambda: tmp_path / "zones.json", mesh_zl_of=lambda: 19))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://osxp") as c:
        got = await c.post("/api/zones/cells", json={"zones": ZONES[:1], "provider": "BI"})
        bad = await c.post("/api/zones/cells", json={"zones": [{**ZONES[0], "zl": 21}]})
    assert got.status_code == 200
    body = got.json()
    assert body["mesh_zl"] == 19 and body["zones"][0]["id"] == "a"
    assert body["zones"][0]["count"] == 20
    assert not (tmp_path / "zones.json").exists(), "asking writes nothing"
    assert bad.status_code == 422 and bad.json()["error"]["code"].startswith("ZONE_")
