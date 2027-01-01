# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Static checks of the web page.

The directory is served exactly as ``create_app`` will serve it (``/`` → ``index.html``,
``/static/*`` → the rest) through FastAPI's ``StaticFiles`` and an in-process ASGI transport,
so no server, no browser and no network are involved. The i18n dictionary and the map's
geometry (``geo.js``) are run under ``node`` (skipped when ``node`` is missing).
"""

from __future__ import annotations

import ast
import itertools
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from orthostudio.imagery.grid import (
    texture_at,
    texture_bbox,
    textures_covering,
    tile_to_wgs84,
    wgs84_to_gtile,
)
from orthostudio.ui import INDEX_FILE, STATIC_FILES, ui_dir

fastapi = pytest.importorskip("fastapi")
httpx = pytest.importorskip("httpx")

from fastapi import FastAPI  # noqa: E402
from fastapi.responses import FileResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402

UI = ui_dir()
NODE = shutil.which("node")
PAGE_MODULES = (
    "app.js",
    "credits.js",
    "find.js",
    "flightplan.js",
    "foot.js",
    "geo.js",
    "legend.js",
    "map.js",
    "polygons.js",
    "settings.js",
    "sources.js",
    "subjects.js",
    "textsize.js",
    "theme.js",
    "update.js",
    "version.js",
    "wheelzoom.js",
    "mapsize.js",
    "zoom.js",
)
"""The page's own modules: every visible string of theirs goes through a literal t() key."""
TEXT_FILES = ("index.html", "i18n.js", "styles.css", *PAGE_MODULES)
LEAFLET_SCRIPT = '<script src="static/vendor/leaflet/leaflet.js">'
LEAFLET_CSS = '<link rel="stylesheet" href="static/vendor/leaflet/leaflet.css">'
ZONE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MOCK_FILES = {
    "status": ("version", "xplane", "doctor", "home"),
    "providers": None,
    "settings": ("essential", "advanced", "expert"),
    "settings_schema": ("properties", "x-levels"),
    "airports": None,
    "plan": ("network", "compute", "disk", "tiles", "warnings"),
    "jobs": None,
    "job": ("id", "status", "tiles", "errors", "stats"),
    "job_done": ("id", "status", "tiles", "errors", "stats", "report"),
    "job_events": ("format", "osm", "osm_hit", "tile"),
    "library": None,
    "zones": ("format", "revision", "zones", "problems"),
}
STEPS = ("osm", "relief", "terrain", "coast", "imagery", "assembly", "install")
JOURNAL_EVENTS = {"started", "progress", "done", "failed", "stats", "log", "finished"}
STATS_KEYS = {"running", "pending", "done", "failed", "hits", "elapsed_s", "progress", "eta_low_s"}
STATS_KEYS |= {"eta_high_s", "overdue", "phase"}
NODE_KEYS = {"node", "role", "status", "key", "hit", "wall_s", "fraction", "weight_s"}


def _app() -> FastAPI:
    app = FastAPI()
    app.mount("/static", StaticFiles(directory=UI), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(UI / INDEX_FILE)

    return app


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def client() -> AsyncClient:
    transport = ASGITransport(app=_app())
    return AsyncClient(transport=transport, base_url="http://ui")


def _index_refs() -> list[str]:
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    refs = re.findall(r'(?:src|href)="([^"]+)"', html)
    return [r for r in refs if not r.startswith(("#", "data:"))]


def _plan(**figures: int) -> dict[str, int]:
    """What ``freeSpacePlan`` answers: every figure 0 but those named."""
    names = ("unused", "doubles", "apart", "twice", "pictures", "heights", "filed", "total")
    return {name: figures.get(name, 0) for name in names}


def _node_json(module: str, expression: str) -> Any:
    """Import ``module`` of the page as ``m`` under node and return ``expression`` as JSON."""
    if NODE is None:
        pytest.skip("node is not installed")
    script = f"import('./{module}').then(m => process.stdout.write(JSON.stringify({expression})))"
    return _run_node(script)


def _run_node(script: str, env: dict[str, str] | None = None) -> Any:
    """Run the ES module ``script`` from the page's directory and return what it writes, as JSON.

    The script goes through stdin, not ``-e``: the mock prelude alone is longer than a Windows
    command line (``WinError 206``). The output is read as UTF-8 whatever the locale says.
    """
    assert NODE is not None
    out = subprocess.run(
        [NODE, "--input-type=module"],
        input=script,
        cwd=UI,
        capture_output=True,
        encoding="utf-8",
        check=True,
        env=env,
    )
    return json.loads(out.stdout)


def _i18n_tables() -> dict[str, dict[str, str]]:
    return _node_json("i18n.js", "m.STRINGS")


# -- serving ---------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_index_and_referenced_files_are_served(client: AsyncClient) -> None:
    async with client:
        res = await client.get("/")
        assert res.status_code == 200
        assert "<title>OrthoStudio XP</title>" in res.text
        for ref in _index_refs():
            if ref == LIVE_ENTRY:  # served by OrthoStudio XP Live's router (tests/test_live_app.py)
                continue
            assert ref.startswith("static/"), ref
            assert (UI / ref.removeprefix("static/")).is_file(), ref
            got = await client.get(f"/{ref}")
            assert got.status_code == 200, ref
        for name in STATIC_FILES:
            assert (UI / name).is_file()


@pytest.mark.anyio
async def test_mock_files_are_served_and_valid(client: AsyncClient) -> None:
    async with client:
        for name, keys in MOCK_FILES.items():
            res = await client.get(f"/static/mock/{name}.json")
            assert res.status_code == 200, name
            doc = res.json()
            if keys is None:
                assert isinstance(doc, list), name
            else:
                for key in keys:
                    assert key in doc, (name, key)


# -- hygiene ---------------------------------------------------------------------------------


def test_no_external_url() -> None:
    # The page's own files only: Leaflet's (vendor/) carry its licence and bug-tracker links in
    # comments, and the page disables its attribution prefix, the only link it would render.
    for name in TEXT_FILES:
        text = (UI / name).read_text(encoding="utf-8")
        # an SVG's namespace is a name, never fetched: the lists' arrows are drawn in the stylesheet
        text = text.replace("http://www.w3.org/2000/svg", "")
        assert not re.search(r"https?://", text), name
    for path in (UI / "mock").glob("*.json"):
        assert not re.search(r"https?://", path.read_text(encoding="utf-8")), path.name
    assert "attributionControl.setPrefix(false)" in (UI / "map.js").read_text(encoding="utf-8")


LIVE_ENTRY = "api/live-app/entry.js"


def test_no_framework_or_cdn_script() -> None:
    # Leaflet 1.9.4 is the one library, vendored under static/vendor/leaflet/ (same origin, no
    # CDN) and loaded as a classic script before app.js.
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    scripts = re.findall(r"<script[^>]*>", html)
    assert scripts == [
        '<script type="application/json" id="page-kept">',  # data, kept by the engine
        LEAFLET_SCRIPT,
        '<script type="module" src="static/app.js">',
        f'<script type="module" src="{LIVE_ENTRY}">',  # OrthoStudio XP Live's button, where it is
    ]
    links = re.findall(r'<link rel="stylesheet"[^>]*>', html)
    assert links == [LEAFLET_CSS, '<link rel="stylesheet" href="static/styles.css">']
    assert (UI / "vendor" / "leaflet" / "LICENSE").is_file()
    banner = (UI / "vendor" / "leaflet" / "leaflet.js").read_text(encoding="utf-8")[:200]
    assert "Leaflet 1.9.4" in banner


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_javascript_syntax() -> None:
    assert NODE is not None
    for path in UI.glob("*.js"):
        subprocess.run([NODE, "--check", str(path)], check=True)


# -- i18n ------------------------------------------------------------------------------------


def test_every_literal_key_exists_in_both_languages() -> None:
    tables = _i18n_tables()
    assert set(tables) == {"fr", "en"}
    assert set(tables["fr"]) == set(tables["en"])
    code = "\n".join((UI / name).read_text(encoding="utf-8") for name in PAGE_MODULES)
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    keys = set(re.findall(r"""\bt\(\s*["']([^"']+)["']""", code))
    keys |= set(re.findall(r'data-i18n(?:-title|-placeholder)?="([^"]+)"', html))
    assert keys, "no t() call found"
    for lang in ("fr", "en"):
        missing = sorted(k for k in keys if k not in tables[lang])
        assert not missing, (lang, missing)


def test_an_engine_that_answers_with_an_error_is_announced() -> None:
    """A user on Windows saw the fields greyed and nothing else: the engine was answering with an
    error, and the only sign was one line at the foot of the page (flusi.info, 2026-09-20). The
    banner that already announces an engine older than the page says this too."""
    code = (UI / "app.js").read_text(encoding="utf-8")
    load = re.search(r"\nasync function loadStatus\(\) \{.*?\n\}\n", code, re.S)
    assert load is not None
    assert "state.engineError = errorMessage(err)" in load.group(0)
    assert "renderEngineBanner()" in load.group(0)
    assert "state.engineError = null" in load.group(0)  # gone as soon as it answers again
    banner = re.search(r"\nfunction renderEngineBanner\(\) \{.*?\n\}\n", code, re.S)
    assert banner is not None
    assert 't("app.engine_error"' in banner.group(0) and 't("app.engine_outdated")' in banner.group(
        0
    )
    assert "location.reload()" in banner.group(0)


def test_no_dynamic_t_call() -> None:
    """Dynamic keys must go through tOpt() so the literal-key check stays complete."""
    for name in PAGE_MODULES:
        code = (UI / name).read_text(encoding="utf-8")
        dynamic = re.findall(r"""\bt\(\s*(?!["'])[^)]*\)""", code)
        assert dynamic == [], (name, dynamic)


def test_languages_differ() -> None:
    tables = _i18n_tables()
    same = [k for k, v in tables["fr"].items() if v == tables["en"][k]]
    # A few keys are legitimately identical (Plan, ZL, OrthoStudio XP…); most must be translated.
    assert len(same) < len(tables["fr"]) // 4, same


def test_the_overlay_exclusion_help_names_both_kinds_of_autogen() -> None:
    """X-Plane 12's autogen comes as strings (``.ags``) and blocks (``.agb``): 25 577 and 274 on
    +33-112. The help named ``.ags`` alone, and a user who left it out kept the blocks
    (2026-09-28)."""
    tables = _i18n_tables()
    for lang in ("fr", "en"):
        hint = tables[lang]["settings.x.exclude_pol_hint"]
        assert ".ags" in hint and ".agb" in hint, (lang, hint)


# -- contract mapping ------------------------------------------------------------------------


def test_role_step_mapping_is_the_engines() -> None:
    """The page maps node roles to the seven steps as ``orthostudio.api.stages`` does; the rule
    names of the P2b contract (older mock files and journals) and the last segment of a node id
    still map."""
    from orthostudio.api.stages import ROLE_STAGE, STAGES

    got = _node_json(
        "app.js",
        """({steps: m.STEPS, roles: m.ROLE_STEP, rules: m.NODE_STEP, of: [
          m.stepOfNode("+46+006/BI16/dsf#2"), m.stepOfNode("+46+006/osm", "osm"),
          m.stepOfNode("+43+005/tile.dsf#2"), m.stepOfNode("+43+005/tile.textures"),
          m.stepOfNode("+46+006/BI16/textures", "dsf"), m.stepOfNode("+46+006/constructor"),
          m.stepOfNode(null, "toString"), m.stepOfNode("+46+006/what")]})""",
    )
    assert tuple(got["steps"]) == STAGES == STEPS
    assert got["roles"] == ROLE_STAGE
    assert set(got["rules"].values()) <= set(STEPS)
    # the role wins over the id; unknown names and Object's own keys map to nothing
    assert got["of"] == ["assembly", "osm", "assembly", "imagery", "assembly", None, None, None]


def _mock_json(name: str) -> Any:
    return json.loads((UI / "mock" / f"{name}.json").read_text(encoding="utf-8"))


def test_mock_events_follow_the_engine_journal() -> None:
    """``mock/job_events.json`` holds journal entries in the engine's flat shape:
    ``tile``, ``stage``, ``node``, ``role`` on every node entry, never ``step``, ``node_id`` or a
    ``data`` envelope; the mock adds ``seq`` and ``ts`` when it writes them."""
    from orthostudio.api.stages import ROLE_STAGE

    doc = _mock_json("job_events")
    assert doc["format"] == "osxp-mock-journal-1"
    fields = {
        "started": {"tile", "stage", "node", "role", "key", "kind", "weight_s"},
        "progress": {"tile", "stage", "node", "role", "fraction", "message", "weight_s"},
        "done": {"tile", "stage", "node", "role", "key", "hit", "wall_s", "weight_s"},
        "failed": {"tile", "stage", "node", "role", "error", "skipped", "cause", "weight_s"},
        "log": {"tile", "stage", "node", "role", "message"},
    }
    roles: dict[str, set[str]] = {}
    for part in ("osm", "osm_hit", "tile"):
        for entry in doc[part]:
            data = {k: v for k, v in entry.items() if k not in ("delay_ms", "only")}
            event = data.pop("event")
            assert event in JOURNAL_EVENTS, entry
            assert isinstance(entry["delay_ms"], int) and entry["delay_ms"] >= 0, entry
            assert entry.get("only") in (None, "ok", "failing"), entry
            assert not {"step", "node_id", "data", "seq", "ts"} & set(data), entry
            assert set(data) == fields[event], entry
            assert data["tile"] == "{tile}" and data["node"].startswith("{tile}/"), entry
            role = data["node"].split("/")[-1]
            assert data["role"] == role and ROLE_STAGE[role] == data["stage"], entry
            roles.setdefault(part, set()).add(role)
            if event == "progress":
                assert 0 <= data["fraction"] <= 1
            if event == "done":
                assert isinstance(data["hit"], bool) and data["wall_s"] >= 0
                assert (data["weight_s"] == 0) is data["hit"]  # a hit weighs nothing
            if event == "failed":
                error = data["error"]
                assert {"code", "severity", "action", "message", "remedy"} <= set(error)
                assert data["skipped"] is (data["cause"] is not None)
                assert (data["weight_s"] == 0) is data["skipped"]  # skipped before it started
    assert roles["osm"] == roles["osm_hit"] == {"osm"}
    assert doc["osm_hit"][0]["event"] == "done" and doc["osm_hit"][0]["hit"] is True
    # the mock builds tiles of the workshop: none filed elsewhere is put back (the atelier, step 4)
    assert roles["tile"] == set(ROLE_STAGE) - {"osm", "put_back"}
    tile = doc["tile"]
    assert any(e["event"] == "done" and e["hit"] for e in tile)  # a cache hit in every build
    failing = [e for e in tile if e.get("only") == "failing"]
    codes = [e["error"]["code"] for e in failing]
    assert codes == ["TEX_MISSING", *["SYS_UPSTREAM_FAILED"] * 2]
    assert failing[0]["error"]["action"] == "retry"


def test_mock_jobs_follow_the_engine_state() -> None:
    """``job.json`` (a job that just started, the mock's template) and ``job_done.json`` (a real
    6-tile build, 3 tiles installed, 3 missing a texture) answer like ``Job.state()``; ``jobs.json``
    like ``Job.summary()``."""
    from orthostudio.api.stages import ROLE_STAGE

    summary = {"id", "status", "created_at", "started_at", "finished_at", "install", "tiles"}
    summary |= {"provider", "zl", "levels", "relief", "ok"}
    state = summary | {"request", "errors", "stats", "eta", "last_seq", "report", "decisions"}
    for name in ("job", "job_done"):
        doc = _mock_json(name)
        assert set(doc) == state, name
        assert set(doc["stats"]) == STATS_KEYS, name
        for tile in doc["tiles"]:
            assert tuple(tile["stages"]) == STEPS, name
            for stage, st in tile["stages"].items():
                assert set(st) == {"status", "fraction", "wall_s", "nodes"}
                for node in st["nodes"]:
                    assert set(node) == NODE_KEYS, node
                    assert ROLE_STAGE[node["role"]] == stage and node["node"].startswith(
                        tile["tile"]
                    )
        for err in doc["errors"]:
            assert err["action"] in {"retry", "settings", "none"}
            assert err["severity"] in {"blocking", "degraded", "info"}
            assert "traceback" not in err["context"]
    done = _mock_json("job_done")
    statuses = [t["status"] for t in done["tiles"]]
    assert statuses.count("done") == 3 and statuses.count("failed") == 3
    assert [d["installed"] for d in done["decisions"] if d["kind"] == "pack"] == [True] * 3
    assert {k: done[k] for k in summary} | {"tiles": [t["tile"] for t in done["tiles"]]} == (
        _mock_json("jobs")[0]
    )


def test_mock_schema_is_the_engines() -> None:
    """The mock answers GET /api/settings/schema with the engine's own schema, and its settings
    are a valid document of it."""
    from orthostudio.config import Settings, settings_schema

    doc = json.loads((UI / "mock" / "settings_schema.json").read_text(encoding="utf-8"))
    assert doc == json.loads(json.dumps(settings_schema()))
    Settings.model_validate(_mock_json("settings"))


# -- zones and map geometry ------------------------


def test_mock_zones_follow_the_document_format() -> None:
    doc = json.loads((UI / "mock" / "zones.json").read_text(encoding="utf-8"))
    providers = {
        p["code"]: p for p in json.loads((UI / "mock" / "providers.json").read_text("utf-8"))
    }
    assert doc["format"] == "osxp-zones-1"
    # GET /api/zones: the revision the page sends back in If-Match, and no problem in the fixture
    assert re.fullmatch(r"[0-9a-f]{64}", doc["revision"]) and doc["problems"] == []
    assert doc["zones"]
    ids = [z["id"] for z in doc["zones"]]
    assert len(set(ids)) == len(ids)
    for zone in doc["zones"]:
        assert set(zone) <= {"id", "name", "zl", "provider", "photo", "polygon"}, zone["id"]
        assert {"id", "name", "zl", "provider", "polygon"} <= set(zone), zone["id"]
        assert ZONE_ID_RE.match(zone["id"]), zone["id"]
        assert isinstance(zone["name"], str) and len(zone["name"]) <= 80
        assert isinstance(zone["zl"], int) and 11 <= zone["zl"] <= 20
        if zone["provider"] is not None:
            assert zone["zl"] <= providers[zone["provider"]]["max_zl"]
        ring = zone["polygon"]
        assert 3 <= len(ring) <= 2000 and ring[0] != ring[-1], zone["id"]
        for lon, lat in ring:
            assert -180 <= lon <= 180 and -85 <= lat <= 85, zone["id"]
    # The page's own validator (used by the mock PUT) accepts it, and a zone sharper than its
    # source (built at its finest); a source it does not know and a crossing ring are refused,
    # as the engine refuses them.
    square = [[0, 0], [1, 0], [1, 1], [0, 1]]
    bow_tie = [[0, 0], [1, 1], [0, 1], [1, 0]]
    unknown = {"id": "a", "name": "", "zl": 18, "provider": "NOPE", "polygon": square}
    crossing = {"id": "b", "name": "", "zl": 18, "provider": None, "polygon": bow_tie}
    too_fine = {"id": "c", "name": "", "zl": 19, "provider": "JP", "polygon": square}
    zones = (unknown, crossing, too_fine)
    docs = [doc, *({"format": "osxp-zones-1", "zones": [z]} for z in zones)]
    registry = json.dumps(list(providers.values()))
    calls = ", ".join(f"m.validateZonesDocument({json.dumps(d)}, {registry})" for d in docs)
    problems = _node_json("geo.js", f"[{calls}]")
    assert problems[0] is None
    assert problems[1]["zone"] == "a" and "NOPE" in problems[1]["reason"]
    assert problems[2]["zone"] == "b"
    assert problems[3] is None


POINTS = [  # (lat, lon, zl): airports, both hemispheres, a coarse and the finest level
    (46.2381, 6.1089, 18),
    (43.4393, 5.2214, 17),
    (-33.9465, 151.1731, 16),
    (40.6413, -73.7781, 19),
    (64.1300, -21.9400, 12),
    (-22.8100, -43.2506, 20),
]


def test_texture_square_is_the_engine_texture() -> None:
    """Ctrl+click: the zone is the texture of orthostudio.imagery.grid containing the point."""
    calls = ", ".join(f"m.textureSquare({lon}, {lat}, {zl})" for lat, lon, zl in POINTS)
    squares = _node_json("geo.js", f"[{calls}]")
    for (lat, lon, zl), square in zip(POINTS, squares, strict=True):
        lat_max, lon_min, lat_min, lon_max = texture_bbox(texture_at(lat, lon, zl, "BI"))
        expected = [lon_min, lat_min, lon_max, lat_min, lon_max, lat_max, lon_min, lat_max]
        got = [c for vertex in square for c in vertex]
        assert got == pytest.approx(expected, abs=1e-9), (lat, lon, zl)


def test_snapped_point_is_the_ortho4xp_grid_corner() -> None:
    """Ctrl+Shift+click: Ortho4XP's newPointGrid (next corner once 8 tiles of 16 in)."""
    calls = ", ".join(f"m.snapToTextureCorner({lon}, {lat}, {zl})" for lat, lon, zl in POINTS)
    corners = _node_json("geo.js", f"[{calls}]")
    for (lat, lon, zl), corner in zip(POINTS, corners, strict=True):
        tex = texture_at(lat, lon, zl, "BI")
        gx, gy = wgs84_to_gtile(lat, lon, zl)
        x = tex.til_x + 16 if gx - tex.til_x >= 8 else tex.til_x
        y = tex.til_y + 16 if gy - tex.til_y >= 8 else tex.til_y
        exp_lat, exp_lon = tile_to_wgs84(x, y, zl)
        assert corner == pytest.approx([exp_lon, exp_lat], abs=2e-9), (lat, lon, zl)


def test_zone_tiles_and_sizes() -> None:
    got = _node_json(
        "geo.js",
        """({
          four: m.tilesTouched([[5.9, 45.9], [6.1, 45.9], [6.1, 46.1], [5.9, 46.1]]),
          edge: m.tilesTouched([[6, 46.2], [7, 46.2], [7, 46.8], [6, 46.8]]),
          square: m.zoneTextureKeys(m.textureSquare(6.1089, 46.2381, 18), 18, "+46+006").length,
          outside: m.zoneTextureKeys(m.textureSquare(6.1089, 46.2381, 18), 18, "+46+005").length,
          tile: [m.tileTextureCount("+43+005", 16), m.tileTextureCount("-34+151", 14)],
          simple: [m.polygonIsSimple([[0, 0], [1, 0], [1, 1], [0, 1]]),
                   m.polygonIsSimple([[0, 0], [1, 1], [0, 1], [1, 0]]),
                   m.polygonIsSimple([[0, 0], [2, 0], [1, 0], [1, 1]])],
          insert: m.insertIndexForZl([{zl: 19}, {zl: 18}, {zl: 17}], 18),
          ids: [m.newZoneId([]), m.newZoneId([{id: "zabc"}], 1, () => 0)],
          reach: [m.tilesInBounds([[6.09, 46.22], [6.13, 46.25], [6.09, 46.25]]),
                  m.tilesInBounds([[5.9, 45.9], [6.1, 46.1], [6.1, 45.9], [5.9, 46.1]]),
                  m.tilesInBounds([[6, 46.2], [7, 46.8], ["x", 1]]),
                  m.tilesInBounds("not a polygon")],
        })""",
    )
    # what a request sends: every tile a zone's bounding box reaches, valid polygon or not
    assert got["reach"] == [
        ["+46+006"],
        ["+45+005", "+45+006", "+46+005", "+46+006"],
        ["+46+006"],
        [],
    ]
    assert got["four"] == ["+45+005", "+45+006", "+46+005", "+46+006"]
    # a zone along the meridians 6 and 7 touches +46+005 and +46+007 without covering them
    assert got["edge"] == ["+46+006"]
    # a texture zone overlaps its own texture only (the engine's 1e-10 deg² rule)
    assert got["square"] == 1 and got["outside"] == 0
    for count, (lat, lon, zl) in zip(got["tile"], [(43, 5, 16), (-34, 151, 14)], strict=True):
        assert count == len(textures_covering(lat + 1, lon, lat, lon + 1, zl, "BI"))
    assert got["simple"] == [True, False, False]
    assert got["insert"] == 1  # a finer zone goes above the coarser ones (Ortho4XP's ZL order)
    assert all(ZONE_ID_RE.match(i) for i in got["ids"])


# -- country borders -----------------------------------

BORDERS = UI / "vendor" / "borders" / "borders.json"


def _decode_borders(doc: dict[str, Any]) -> dict[str, list[list[list[float]]]]:
    """``osxp-borders-1`` (tools/borders/build_borders.py) read without geo.js."""
    out: dict[str, list[list[list[float]]]] = {name: [] for name in doc["classes"]}
    for line in doc["lines"]:
        x = y = 0
        points = []
        for i in range(1, len(line), 2):
            x += line[i]
            y += line[i + 1]
            points.append([y / doc["scale"], x / doc["scale"]])
        out[doc["classes"][line[0]]].append(points)
    return out


def test_borders_are_vendored_with_their_source() -> None:
    doc = json.loads(BORDERS.read_text(encoding="utf-8"))
    assert doc["format"] == "osxp-borders-1"
    assert doc["classes"] == ["international", "disputed"]
    readme = (BORDERS.parent / "README.md").read_text(encoding="utf-8")
    assert "Natural Earth" in readme and "public domain" in readme
    assert "vendor/borders/borders.json" in STATIC_FILES
    assert '"static/vendor/borders/borders.json"' in (UI / "map.js").read_text(encoding="utf-8")
    lines = _decode_borders(doc)
    assert all(lines.values())
    # The France-Switzerland border passes west of Geneva: a file regenerated without the land
    # borders, or with latitude and longitude swapped, fails here.
    assert any(
        46.1 < lat < 46.4 and 5.9 < lon < 6.3
        for line in lines["international"]
        for lat, lon in line
    )


def test_decode_borders_reads_the_format_and_refuses_another() -> None:
    doc = json.loads(BORDERS.read_text(encoding="utf-8"))
    by_class: dict[int, list[list[int]]] = {}
    for line in sorted(doc["lines"], key=len):
        by_class.setdefault(line[0], []).append(line)
    sample = {**doc, "lines": [line for lines in by_class.values() for line in lines[:2]]}
    assert {line[0] for line in sample["lines"]} == {0, 1}
    assert _node_json("geo.js", f"m.decodeBorders({json.dumps(sample)})") == _decode_borders(sample)
    head = {"format": "osxp-borders-1", "scale": 10000, "classes": ["international"]}
    wrong = [
        {**head, "format": "osxp-zones-1", "lines": []},
        {**head, "lines": [[0, 1, 2, 3]]},  # one point and a half
        {**head, "lines": [[1, 1, 2, 3, 4]]},  # no class 1
    ]
    verdicts = _node_json(
        "geo.js",
        f"{json.dumps(wrong)}.map((d) => {{ try {{ m.decodeBorders(d); return 'read'; }} "
        "catch (e) { return 'refused'; } })",
    )
    assert verdicts == ["refused", "refused", "refused"]


# -- zones persistence, engine errors and the disk line (review of the map and zones page) -----


def _function_body(code: str, name: str) -> str:
    # at the top of its file or inside another function: closed at its own indentation
    match = re.search(rf"\n( *)(?:export )?(?:async )?function {name}\(.*?\n\1\}}\n", code, re.S)
    assert match is not None, name
    return match.group(0)


def test_the_library_asks_again_for_sizes_and_measures_the_disk_only_when_shown() -> None:
    """On a user's hard disk the Plan and the Library waited minutes at each start for figures:
    every tile's size, and what "Free space" would give back, asked from the Plan too
    (2026-09-28). The engine answers the list at once and measures the sizes in the background:
    the page asks again while any is pending; and the disk space is measured only when its own
    tab, Disk space, shows (2026-10-24: below the Library's table, a long list hid it)."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert "askSizesAgain();" in _function_body(app_js, "loadLibrary")
    again = _function_body(app_js, "askSizesAgain")
    assert "sizesPending(state.library)" in again
    assert "setTimeout(loadLibrarySizes, SIZES_RETRY_MS)" in again
    # asked again for the sizes alone: the whole list ran "Free space"'s measure every five
    # seconds, minutes long on a hard disk, and rebuilt the Plan's colour sliders under the hand
    # (review of 0.1.19, 2026-09-29)
    sizes = _function_body(app_js, "loadLibrarySizes")
    assert "renderLibrary();" in sizes and "askSizesAgain();" in sizes
    for elsewhere in ("loadDisk(", "renderStatus(", "renderTileColours(", "planMap", "toast("):
        assert elsewhere not in sizes, elsewhere
    assert 'state.screen !== "disk"' in _function_body(app_js, "loadDisk")
    assert 'if (name === "disk") loadDisk();' in _function_body(app_js, "showScreen")
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    nav = re.findall(r'data-screen="(\w+)"', html)
    assert nav[:5] == ["plan", "works", "library", "disk", "settings"]
    screen = re.search(r'<section id="screen-disk".*?\n  </section>', html, re.S)
    assert screen is not None and 'id="disk-space"' in screen.group(0)
    library = html.split('<section id="screen-library"')[1].split("\n  </section>")[0]
    assert 'id="disk-space"' not in library
    got = _node_json(
        "app.js",
        "[m.sizesPending([{size_pending: false}, {size_pending: true}]), "
        "m.sizesPending([{size_bytes: 3}]), m.sizesPending(null), m.SIZES_RETRY_MS]",
    )
    assert got == [True, False, False, 5000]


def test_the_disk_space_lines_follow_the_language() -> None:
    """The Library's Disk space lines are written by renderDisk alone: after a switch from English
    to French they still said "Data used by your 5 tile(s)" and "7.4 GB" under a French title,
    until the next measure (2026-10-05). The switch draws them again from the last measure and
    measures nothing: that walk takes minutes on a hard disk."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    switch = _function_body(app_js, "rerenderAll")
    assert "renderDisk();" in switch
    assert "loadDisk(" not in switch
    assert "api(" not in _function_body(app_js, "renderDisk")


def test_saved_zones_with_problems_stay_listed() -> None:
    """A zone the engine flags stays in the list, marked; problems naming no zone of the list are
    kept for the notice; ids stay unique so that a row never acts on its twin."""
    square = [[6.1, 46.2], [6.2, 46.2], [6.2, 46.3], [6.1, 46.3]]
    doc = {
        "format": "osxp-zones-1",
        "revision": "ab" * 32,
        "zones": [
            {"id": "a", "name": "A", "zl": 18, "provider": None, "polygon": square},
            {"id": "b", "name": "B", "zl": 19, "provider": "USGS", "polygon": square},
            {"id": "a", "name": "twin", "zl": 17, "provider": None, "polygon": square},
            {"name": "no id", "zl": 16, "provider": None, "polygon": square},
        ],
        "problems": [
            {
                "zone": "b",
                "index": 1,
                "code": "ZONE_INVALID",
                "reason": "zl 19 is above 18",
                "message": "Zone b is invalid: zl 19 is above 18.",
            },
            {
                "zone": None,
                "index": 4,
                "code": "ZONE_INVALID",
                "reason": "not an object",
                "message": "Zone entry 4 of zones.json could not be read.",
            },
            {
                "zone": None,
                "index": None,
                "code": "ZONE_INVALID",
                "reason": "/h/zones.json: not JSON",
                "message": "",
            },
        ],
    }
    read = f"m.readZonesDocument({json.dumps(doc)})"
    got = _node_json("map.js", f"(r => ({{...r, marks: [...r.marks]}}))({read})")
    assert [z["name"] for z in got["zones"]] == ["A", "B", "twin", "no id"]
    ids = [z["id"] for z in got["zones"]]
    assert ids[:2] == ["a", "b"] and len(set(ids)) == 4
    assert all(ZONE_ID_RE.match(i) for i in ids)
    assert got["revision"] == "ab" * 32
    assert got["marks"] == [["b", "zl 19 is above 18"]]
    assert got["fileProblems"] == [
        "Zone entry 4 of zones.json could not be read.",
        "/h/zones.json: not JSON",
    ]
    empty = _node_json("map.js", "m.readZonesDocument(null)")
    assert empty == {"zones": [], "tiles": {}, "revision": None, "marks": {}, "fileProblems": []}


def test_saves_are_conditional_and_survive_closing_the_page() -> None:
    got = _node_json("map.js", '[m.ifMatch("ab12"), m.ifMatch(""), m.ifMatch(null)]')
    assert got == [{"If-Match": '"ab12"'}, {"If-Match": '""'}, {}]
    # keepalive below 60 KB of UTF-8 only: browsers refuse a keepalive body above 64 KiB
    limits = _node_json(
        "app.js",
        '[m.KEEPALIVE_MAX_BYTES, m.keepaliveAllowed("x".repeat(59999)), '
        'm.keepaliveAllowed("x".repeat(60000)), m.keepaliveAllowed("\u00e9".repeat(29999)), '
        'm.keepaliveAllowed("\u00e9".repeat(30000))]',
    )
    assert limits == [60000, True, False, True, False]
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert "headers: ifMatch(zs.revision), keepalive: true" in map_js
    assert '"ZONE_CONFLICT"' in map_js and "reloadAfterConflict" in map_js
    assert '"visibilitychange"' in map_js and '"beforeunload"' in map_js
    # Every request to the engine goes through api() (headers, mock, keepalive rule); the one
    # fetch left reads a static file of the page itself, the country borders.
    assert map_js.count("fetch(") == map_js.count("fetch(BORDERS_URL)") == 1
    # Estimate and Build always send the zones of the list (none of them when it could not load)
    assert "zones," in _function_body(app_js, "planRequest")
    assert "zonesForRequest" in _function_body(app_js, "planRequest")


def test_zone_errors_show_the_engine_message() -> None:
    got = _node_json(
        "app.js",
        '[m.codeWords({code: "ZONE_INVALID", message: "Zone lsgg is invalid: zl 19 is above 18.",'
        ' remedy: "Fix it."}), m.codeWords({code: "ZONE_TOO_MANY", message: "Too many zones for'
        ' +46+006: 300, at most 254."}), m.codeWords({code: "XP_RUNNING", message: "running"}),'
        ' m.codeWords({code: "NEW_CODE", message: "m", remedy: "r"}),'
        ' m.codeWords({code: "ZONE_TOO_MANY", message: "engine", context:'
        ' {tile: "+46+006", count: 300, limit: 254}})]',
    )
    assert got[0] == ["Zone lsgg is invalid: zl 19 is above 18.", "Fix it."]
    assert got[1] == ["Too many zones for +46+006: 300, at most 254.", ""]
    assert got[4][0] == "Too many zones touch tile +46+006: 300, with 254 at most."
    assert got[2][0] != "running"  # a code the page knows keeps the page's words
    assert got[3] == ["m", "r"]


def test_disk_line_follows_the_engine_verdict() -> None:
    """Step 3 shows needed_gb and the engine's ok (free > 2 x needed), never its own rule."""
    got = _node_json(
        "app.js",
        "[m.diskVerdict({free_gb: 5, dds_gb: 2, needed_gb: 3, ok: false}),"
        " m.diskVerdict({free_gb: 1, dds_gb: 2, needed_gb: 3, ok: true}),"
        " m.diskVerdict({free_gb: 7, dds_gb: 3}), m.diskVerdict({free_gb: 6, dds_gb: 3}),"
        " m.diskVerdict({})]",
    )
    assert got[0] == {"free": 5, "needed": 3, "ok": False}  # more free than needed, still not ok
    assert got[1]["ok"] is True  # the engine's verdict wins
    assert got[2]["ok"] is True and got[3]["ok"] is False  # an older answer: the same rule
    assert got[4] == {"free": None, "needed": None, "ok": None}
    panel = _function_body((UI / "app.js").read_text(encoding="utf-8"), "renderPlanPanel")
    assert "diskVerdict(plan.disk)" in panel and "dds_gb" not in panel
    disk = json.loads((UI / "mock" / "plan.json").read_text(encoding="utf-8"))["disk"]
    assert disk["ok"] == (disk["free_gb"] > 2 * disk["needed_gb"])


def test_ui_dir_is_the_package_directory() -> None:
    assert ui_dir() == Path(__file__).resolve().parents[1] / "src" / "orthostudio" / "ui"


def test_the_plan_says_how_many_tiles_one_build_takes() -> None:
    """A pilot flying IFR long haul asked whether 64 tiles a build was on purpose (2026-09-22): the
    engine refused more with a list error. The cap is 500 now, the page knows it and says it in
    plain words before asking anything, and a Build then starts nothing."""
    import pytest
    from pydantic import ValidationError

    from orthostudio.api.models import MAX_TILES, PlanRequest

    js = (UI / "app.js").read_text(encoding="utf-8")
    level = re.search(r"const MAX_BUILD_TILES = (\d+);", js)
    assert level is not None and int(level.group(1)) == MAX_TILES == 500
    body = re.search(r"\nfunction estimate\(\) \{.*?\n\}\n", js, re.S)
    assert body is not None
    code = body.group(0)
    assert code.index("state.tiles.length > MAX_BUILD_TILES") < code.index("await planRequest()")
    names = [f"+{lat:02d}+{lon:03d}" for lat in range(10, 40) for lon in range(0, 20)]
    PlanRequest.model_validate({"tiles": names[:500], "zoom_level": 14})
    with pytest.raises(ValidationError):
        PlanRequest.model_validate({"tiles": names[:501], "zoom_level": 14})
    for lang in ("en", "fr"):
        text = _node_json(
            "i18n.js",
            f'(globalThis.document = {{documentElement: {{}}}}, m.setLanguage("{lang}"),'
            ' m.t("plan.too_many_tiles", {max: 500, n: 612}))',
        )
        assert "500" in text and "612" in text, text


def test_works_writes_every_level_of_a_build() -> None:
    """The tiles' most common level, then how many tiles are at each other one: Build again of 25
    tiles, 2 of them at ZL13, read ZL16 alone (a user, 2026-10-25). An engine without ``levels``
    gives its level alone."""
    if NODE is None:
        pytest.skip("node is not installed")
    got = _run_node(
        """const m = await import("./app.js");
        const i18n = await import("./i18n.js");
        globalThis.document = { documentElement: {} };
        const cases = [{ levels: { 16: 23, 13: 2 } }, { levels: { 16: 5, 17: 2, 18: 1 } },
                       { levels: { 16: 3 } }, { zl: 16 }, { levels: { 17: 1, 16: 1 } }];
        const out = {};
        for (const lang of ["en", "fr"]) {
          i18n.setLanguage(lang);
          out[lang] = cases.map((c) => m.jobLevel(c));
        }
        process.stdout.write(JSON.stringify(out));"""
    )
    assert got["en"] == [
        "ZL16 (2 tiles at ZL13)",
        "ZL16 (2 tiles at ZL17, 1 tile at ZL18)",
        "ZL16",
        "ZL16",
        "ZL17 (1 tile at ZL16)",
    ]
    assert got["fr"] == [
        "ZL16 (2 tuiles en ZL13)",
        "ZL16 (2 tuiles en ZL17, 1 tuile en ZL18)",
        "ZL16",
        "ZL16",
        "ZL17 (1 tuile en ZL16)",
    ]


def test_the_page_and_the_engine_agree_on_the_api_level() -> None:
    """The page asks for a restart when the engine is older than itself (a ``osxp serve`` started
    before an update showed "Not Found" and a blank map): both numbers move together."""
    from orthostudio.api.app import API_LEVEL

    level = re.search(r"const PAGE_API_LEVEL = (\d+);", (UI / "app.js").read_text(encoding="utf-8"))
    assert level is not None and int(level.group(1)) == API_LEVEL
    assert (
        json.loads((UI / "mock" / "status.json").read_text(encoding="utf-8"))["api_level"]
        == API_LEVEL
    )


# -- library ---------------------------------------------------

LIBRARY_ROW_KEYS = {
    "photo",  # the colours the pack was built with, or null
    "built",  # {facts, at}: what the pack was built with, and when (null for what we did not build)
    "tile",
    "kind",
    "provider",
    "zl",
    "path",
    "name",
    "built_by",
    "installed",
    "keys",
    "registered_at",
    "updated_at",
    "size_bytes",
    "present",
    "disk_absent",  # gone with its disk rather than from a disk that is here (the atelier, step 2)
    "overlay",
}
MOCK_PRELUDE = """
import { readFileSync } from "node:fs";
const query = `mock=1&fail=${process.env.OSXP_FAIL || ""}&speed=${process.env.OSXP_SPEED || ""}`;
globalThis.location = new URL(`http://ui/index.html?${query}`);
globalThis.fetch = async (url) => {
  const file = String(url).replace(/^static\\//, "");
  return { ok: true, status: 200, json: async () => JSON.parse(readFileSync(file, "utf8")) };
};
const m = await import("./app.js");
const i = await import("./i18n.js");
const call = (method, path, body) => m.mockApi(method, path, body).then(
  (ok) => ({ ok }),
  (err) => ({ status: err.status, code: err.detail?.error?.code ?? null }),
);
"""
# put before a script that starts no build: a build's steps are timed by the same timers
AT_ONCE = """
{ // every timer ends at once: the waits the mock puts before its answers
  const later = globalThis.setTimeout;
  globalThis.setTimeout = (run, _ms, ...args) => later(run, 0, ...args);
}
"""


def _node_mock(script: str, fail: str = "", speed: float = 1) -> Any:
    """Run ``script`` after ``MOCK_PRELUDE`` (the page's mock API under node, its JSON files read
    from disk) and return what it writes as JSON."""
    if NODE is None:
        pytest.skip("node is not installed")
    return _run_node(
        MOCK_PRELUDE + script, env={**os.environ, "OSXP_FAIL": fail, "OSXP_SPEED": str(speed)}
    )


def _tile_order(row: dict[str, Any]) -> tuple[int, int, str, str]:
    return int(row["tile"][:3]), int(row["tile"][3:]), row["kind"], row["path"]


def test_mock_library_looks_like_the_engine() -> None:
    """One tile pack row per tile, plus one row of the shared overlays pack per OrthoStudio XP tile,
    in the engine's order; the status counts tiles, not rows."""
    rows = json.loads((UI / "mock" / "library.json").read_text(encoding="utf-8"))
    status = json.loads((UI / "mock" / "status.json").read_text(encoding="utf-8"))
    assert rows == sorted(rows, key=_tile_order)
    ortho = [r for r in rows if r["kind"] == "ortho"]
    overlay = [r for r in rows if r["kind"] == "overlay"]
    assert len(ortho) + len(overlay) == len(rows) and overlay
    for r in rows:
        assert set(r) == LIBRARY_ROW_KEYS, r
        assert r["built_by"] in {"osxp", "ortho4xp"}, r
        assert r["name"] == Path(r["path"]).name
    tiles = [r["tile"] for r in ortho]
    assert len(set(tiles)) == len(tiles)
    assert status["library_count"] == len(tiles)
    for r in ortho:
        prefix = "zOrthoStudio_" if r["built_by"] == "osxp" else "zOrtho4XP_"
        assert r["name"] == f"{prefix}{r['tile']}" and r["zl"]
        assert (r["size_bytes"] is None) == (r["present"] is False), r["tile"]
    for r in overlay:
        assert r["name"] == "yOrthoStudio_Overlays" and r["tile"] in tiles
        assert r["zl"] is None and r["size_bytes"] is None
    assert sorted(r["tile"] for r in overlay) == sorted(
        r["tile"] for r in ortho if r["built_by"] == "osxp"
    )
    # every rendering path of the screen: in X-Plane or not, files missing, both builders
    assert {r["installed"] for r in ortho} == {True, False}
    assert any(r["present"] is False and r["built_by"] == "osxp" for r in ortho)
    assert {r["built_by"] for r in ortho} == {"osxp", "ortho4xp"}


def test_library_table_and_delete_dialog_markup() -> None:
    """No Path column; the empty row spans the table; a native dialog asks before deleting."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    table = re.search(r'<table[^>]*id="library-table".*?</thead>', html, re.S)
    assert table is not None
    spans = [re.search(r'colspan="(\d+)"', th) for th in re.findall(r"<th\b[^>]*>", table.group(0))]
    columns = sum(int(span.group(1)) if span else 1 for span in spans)
    keys = re.findall(r'data-i18n="([^"]+)"', table.group(0))
    assert "library.path" not in keys and "library.zl" not in keys
    # Sizes count the cache's hard-linked textures, which Store counts too: the header says so,
    # its words on the button that sorts the column (2026-09-26)
    size = re.search(r'<th\b[^>]*data-sort="size"[^>]*>(.*?)</th>', table.group(0), re.S)
    assert size is not None and 'data-i18n-title="library.size_help"' in size.group(0)
    assert 'data-i18n="library.size"' in size.group(1)
    render = _function_body((UI / "app.js").read_text(encoding="utf-8"), "renderLibrary")
    assert f"colspan: {columns}" in render  # the "no tile" row spans the whole table
    assert "libraryTiles(state.library)" in render  # overlay rows are not rows of their own
    dialog = re.search(r'<dialog id="library-delete".*?</dialog>', html, re.S)
    assert dialog is not None and 'method="dialog"' in dialog.group(0)
    assert 'value="delete"' in dialog.group(0) and "autofocus" in dialog.group(0)


def test_library_rows_and_the_delete_question() -> None:
    got = _node_mock(
        """
        const rows = (await call("GET", "/api/library")).ok;
        const name = "zOrthoStudio_+45+005";
        const base = {tile: "+45+005", name, path: `/h/${name}`};
        const ask = (extra) => m.deleteQuestion({...base, present: true, ...extra});
        process.stdout.write(JSON.stringify({
          tiles: m.libraryTiles(rows).map((e) => e.tile),
          noKind: m.libraryTiles([{tile: "+1+1"}, {tile: "+1+1", kind: "overlay"}]).length,
          installed: ask({installed: true, size_bytes: 1.2e9}),
          notInstalled: ask({installed: false, size_bytes: 1.2e9}),
          noSize: ask({installed: true, size_bytes: null}),
          missing: [ask({installed: true, present: false}),
                    ask({installed: false, present: false})],
          size: i.fmtBytes(1.2e9),
          freed: [1.1e9, 0, 830].map((bytes) => m.deletedMessage("+45+005", bytes)),
          freedSize: i.fmtBytes(1.1e9),
          deleted: i.t("library.deleted", {tile: "+45+005"}),
          warned: [m.deletedMessage("+45+005", 1.1e9, "no clean"),
                   m.deletedMessage("+45+005", 1.1e9, null)],
          later: i.t("library.deleted_cache_later", {tile: "+45+005"}),
          requests: ["install", "uninstall", "delete"].map((a) => m.libraryRequest(base, a)),
        }));
        """
    )
    rows = json.loads((UI / "mock" / "library.json").read_text(encoding="utf-8"))
    assert got["tiles"] == [r["tile"] for r in rows if r["kind"] == "ortho"]
    assert got["noKind"] == 1  # a row without kind (an older engine) is a tile pack

    def says(question: dict[str, Any], words: str) -> bool:
        return any(words in line for line in question["body"])

    for question in (got["installed"], got["notInstalled"], got["noSize"], *got["missing"]):
        assert "+45+005" in question["title"]
    # X-Plane is named only when the tile is in it, the size only when it is known
    assert says(got["installed"], "X-Plane") and not says(got["notInstalled"], "X-Plane")
    assert says(got["installed"], got["size"]) and says(got["notInstalled"], got["size"])
    assert not re.search(r"\d", " ".join(got["noSize"]["body"]))
    assert says(got["missing"][0], "X-Plane") and not says(got["missing"][1], "X-Plane")
    assert not any(re.search(r"\d", " ".join(q["body"])) for q in got["missing"])
    assert got["freedSize"] in got["freed"][0] and got["freed"][1] == got["deleted"]
    assert got["freed"][2] == got["deleted"]  # a fresh tile frees next to nothing at once
    # the engine's warning (the cache space could not be freed yet): no size, "later"
    assert got["warned"][0] == got["later"] and got["freedSize"] not in got["later"]
    assert got["freedSize"] in got["warned"][1]  # warning null: the space freed, as before
    # the name alone is ambiguous (two builds of the tile in two output folders share it): the
    # path goes too, for every change of a row
    assert got["requests"] == [
        {
            "path": f"/api/library/zOrthoStudio_%2B45%2B005/{action}",
            "body": {"path": "/h/zOrthoStudio_+45+005"},
        }
        for action in ("install", "uninstall", "delete")
    ]


LIBRARY_REFUSAL_CODES = (
    "XP_RUNNING",
    "SYS_BUSY",
    "SYS_PACK_NOT_OSXP",
    "SYS_WRITE_FAILED",
    "SYS_WORKING_DIR_INVALID",
    "XP_PACK_CONFLICT",
)


def test_library_refusals_are_in_plain_words() -> None:
    """The engine's text for these codes speaks of installing, paths, orthostudio.toml or osxp
    clean; the Library says what happened and what to do, with no Settings button under the card."""
    engine = {
        "message": "/Users/x/.orthostudio/tiles/zOrthoStudio_+45+005/orthostudio.toml could not be "
        "written.",
        "remedy": "Run osxp clean, then run Install again.",
        "severity": "info",
        "action": "settings",
    }
    got = _node_mock(
        f"""
        const engine = {json.dumps(engine)};
        const codes = {json.dumps(LIBRARY_REFUSAL_CODES)};
        process.stdout.write(JSON.stringify({{
          known: codes.map((code) => m.libraryCardContent({{...engine, code}})),
          other: m.libraryCardContent({{...engine, code: "NET_TIMEOUT", action: "retry"}}),
        }}));
        """
    )
    seen = set()
    for code, card in zip(LIBRARY_REFUSAL_CODES, got["known"], strict=True):
        assert card["error"]["code"] == code
        assert card["error"]["action"] == "none" and card["error"]["severity"] == "blocking"
        message, remedy = card["words"]
        assert message and remedy and (message, remedy) not in seen, code
        seen.add((message, remedy))
        for words in (message, remedy):
            assert not re.search(r"orthostudio\.toml|osxp clean|/|Install again", words), (
                code,
                words,
            )
    assert got["other"]["words"] is None
    assert got["other"]["error"] == {**engine, "code": "NET_TIMEOUT", "action": "retry"}


def test_a_failed_library_change_reloads_before_its_card() -> None:
    """A refusal may come after the engine changed something (a deletion stopped halfway, a tile
    deleted meanwhile): the library, the map and the status bar are read again, as after a
    success, before the card shows; a reload that fails keeps the rows shown."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    change = _function_body(app_js, "runLibraryChange")
    assert change.count("await loadLibrary()") == 1 and change.count("loadStatus()") == 1
    assert "renderLibrary()" not in change  # never the rows of before the change
    assert change.index("await loadLibrary()") < change.index("errors.append(")
    load = _function_body(app_js, "loadLibrary")
    assert "planMap?.libraryChanged()" in load and "state.library = []" not in load
    # install and uninstall send the row's path too, as JSON (the engine refuses another type)
    assert "libraryRequest(e, action)" in _function_body(app_js, "libraryAction")
    assert 'init.headers["Content-Type"] = "application/json"' in _function_body(app_js, "api")


def test_mock_api_changes_the_library_like_the_engine() -> None:
    script = """
    const rows = (await call("GET", "/api/library")).ok;
    const pick = (fn) => rows.find((e) => e.kind === "ortho" && fn(e));
    const send = (e, action, body) => {
      const r = m.libraryRequest(e, action);
      return call("POST", r.path, body === undefined ? r.body : body);
    };
    const installed = pick((e) => e.built_by === "osxp" && e.installed && e.present);
    const idle = pick((e) => e.built_by === "osxp" && !e.installed && e.present);
    const missing = pick((e) => e.built_by === "osxp" && e.present === false);
    const imported = pick((e) => e.built_by === "ortho4xp" && !e.installed);
    const before = (await call("GET", "/api/status")).ok.library_count;
    const nowhere = {path: "/not/in/the/library"};
    const out = {
      elsewhere: [await send(idle, "install", nowhere), await send(installed, "uninstall", nowhere),
                  await send(installed, "delete", nowhere)],
      add: await send(imported, "install"),
      imported: await send(imported, "delete"),
      installed: await send(installed, "delete"),
      idle: await send(idle, "delete"),
      missing: await send(missing, "delete"),
    };
    const after = (await call("GET", "/api/library")).ok;
    out.gone = [installed, idle, missing].map((e) => after.filter((r) => r.tile === e.tile).length);
    out.kept = after.filter((r) => r.path === imported.path).map((r) => r.installed);
    out.count = [before, (await call("GET", "/api/status")).ok.library_count];
    process.stdout.write(JSON.stringify(out));
    """
    got = _node_mock(AT_ONCE + script)
    # the row's path picks the pack, for every change: a path the library does not have is refused
    assert [answer["status"] for answer in got["elsewhere"]] == [422, 422, 422]
    assert got["add"]["ok"]["format"] == "osxp-install-1" and got["kept"] == [True]
    assert got["imported"] == {"status": 409, "code": "SYS_PACK_NOT_OSXP"}  # never deleted
    for name in ("installed", "idle", "missing"):
        answer = got[name]["ok"]
        assert answer["format"] == "osxp-delete-1" and answer["warning"] is None, name
    for name in ("installed", "idle"):
        assert got[name]["ok"]["pack_deleted"] is True and got[name]["ok"]["freed_bytes"] > 0
    assert got["installed"]["ok"]["removed_from_xplane"] is True
    assert got["idle"]["ok"]["removed_from_xplane"] is False
    assert got["missing"]["ok"]["freed_bytes"] == 0  # the engine only forgets it
    assert got["gone"] == [0, 0, 0]  # the tile's overlay row goes with it
    assert got["count"][1] == got["count"][0] - 3

    refusals = """
    const rows = (await call("GET", "/api/library")).ok;
    const send = (e, action) => {
      const r = m.libraryRequest(e, action);
      return call("POST", r.path, r.body);
    };
    const ours = rows.filter((e) => e.kind === "ortho" && e.built_by === "osxp" && e.present);
    const out = [await send(ours.find((e) => e.installed), "delete")];
    out.push(await send(ours.find((e) => !e.installed), "delete"));
    out.push(await send(ours.find((e) => e.installed), "uninstall"));
    process.stdout.write(JSON.stringify(out));
    """
    # X-Plane running: every change is refused, the delete of a tile X-Plane does not show too
    assert (
        _node_mock(AT_ONCE + refusals, fail="xplane") == [{"status": 409, "code": "XP_RUNNING"}] * 3
    )
    busy = _node_mock(AT_ONCE + refusals, fail="busy")
    assert busy[:2] == [{"status": 409, "code": "SYS_BUSY"}] * 2

    clean = """
    const rows = (await call("GET", "/api/library")).ok;
    const idle = rows.find((e) => e.built_by === "osxp" && e.kind === "ortho" && !e.installed);
    const r = m.libraryRequest(idle, "delete");
    const answer = await call("POST", r.path, r.body);
    const left = (await call("GET", "/api/library")).ok.filter((e) => e.tile === idle.tile).length;
    process.stdout.write(JSON.stringify({answer, left}));
    """
    warned = _node_mock(AT_ONCE + clean, fail="clean")
    assert isinstance(warned["answer"]["ok"]["warning"], str) and warned["left"] == 0


def test_library_keys_are_all_used() -> None:
    """The columns and buttons the Library dropped (Path, Provider, ZL, Install...) left no key."""
    tables = _i18n_tables()
    code = "\n".join((UI / name).read_text(encoding="utf-8") for name in PAGE_MODULES)
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    used = set(re.findall(r"""\bt\(\s*["']([^"']+)["']""", code))
    used |= set(re.findall(r'data-i18n(?:-title|-placeholder|-aria-label)?="([^"]+)"', html))
    for lang in ("fr", "en"):
        unused = sorted(k for k in tables[lang] if k.startswith("library.") and k not in used)
        assert not unused, (lang, unused)


def test_the_map_paints_a_tile_installed_by_its_own_pack_only() -> None:
    """A tile's overlay row reports the shared overlays pack, which stays in X-Plane while any
    OrthoStudio XP tile is: counted, it kept painting a tile removed from X-Plane as installed."""
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    body = re.search(r"\n  function listedInstalled\(\) \{.*?\n  \}\n", map_js, re.S)
    assert body is not None
    assert '(e.kind == null || e.kind === "ortho")' in body.group(0)


# -- works: the job's events, its panel and its report ----------


def _job_state(tiles: tuple[str, ...], *, last_seq: int = 1) -> dict[str, Any]:
    """GET /api/jobs/{id} of a job that just started: every node pending, as the engine lists."""

    def node(nid: str) -> dict[str, Any]:
        role = nid.split("/")[-1]
        return {"node": nid, "role": role, "status": "pending", "key": None, "hit": None}

    def stage(*ids: str) -> dict[str, Any]:
        nodes = [{**node(i), "wall_s": 0.0, "fraction": 0.0} for i in ids]
        return {"status": "pending", "fraction": 0.0, "wall_s": 0.0, "nodes": nodes}

    return {
        "id": "20260913-183959-fe0d",
        "status": "running",
        "created_at": 1789317599.0,
        "started_at": 1789317599.0,
        "finished_at": None,
        "install": True,
        "provider": "BI",
        "zl": 16,
        "tiles": [
            {
                "tile": t,
                "status": "pending",
                "errors": [],
                "stages": {
                    "osm": stage(f"{t}/osm", f"{t}/coastline"),
                    "relief": stage(f"{t}/dem"),
                    "terrain": stage(f"{t}/vectors", f"{t}/mesh"),
                    "coast": stage(f"{t}/masks"),
                    "imagery": stage(f"{t}/BI16/textures"),
                    "assembly": stage(
                        f"{t}/xp12", f"{t}/BI16/dsf", f"{t}/overlay", f"{t}/BI16/pack"
                    ),
                    "install": stage(f"{t}/BI16/install"),
                },
            }
            for t in tiles
        ],
        "errors": [],
        "stats": None,
        "last_seq": last_seq,
        "report": None,
        "decisions": [],
    }


TEXTURES_7 = {"tile": "+46+007", "stage": "imagery", "node": "+46+007/BI16/textures"}
TEXTURES_7["role"] = "textures"
OSM = {"stage": "osm", "role": "osm"}
TEX_MISSING = {
    "schema": 1,
    "code": "TEX_MISSING",
    "severity": "blocking",
    "action": "retry",
    "message": "1 of 216 BI16 texture(s) of tile +46+007 could not be built (IMG_TILE_MISSING).",
    "remedy": "Run osxp build again.",
    "context": {"count": 1, "tile": "+46+007"},
    "cause": None,
}
REAL_EVENTS = [  # the journal of a real build (trimmed): phase data, then the build
    {"seq": 2, "ts": 0.046, "event": "started", "tile": "+46+007", "node": "+46+007/osm", **OSM},
    {"seq": 3, "ts": 0.047, "event": "progress", "tile": "+46+007", "node": "+46+007/osm", **OSM}
    | {"fraction": 0.0, "message": "+46+007: 4 OSM layers"},
    {"seq": 4, "ts": 1.048, "event": "stats", "stats": {"running": 1, "pending": 3, "done": 0}}
    | {"elapsed_s": 1.002, "progress": 0.01, "eta_low_s": None, "eta_high_s": None},
    {"seq": 5, "ts": 1.2, "event": "done", "tile": "+46+006", "node": "+46+006/osm", **OSM}
    | {"key": "2bb2d1bf6c0e", "hit": True, "wall_s": 0.0},
    {"seq": 29, "ts": 25.23, "event": "done", "tile": "+46+007", "node": "+46+007/osm", **OSM}
    | {"key": "4b40c0a128bf", "hit": False, "wall_s": 25.184},
    {"seq": 124, "ts": 113.618, "event": "started", "tile": "+46+007", "stage": "osm"}
    | {"node": "+46+007/coastline", "role": "coastline", "key": "f68065df", "kind": "io"},
    {"seq": 128, "ts": 113.63, "event": "done", "tile": "+46+007", "stage": "osm"}
    | {"node": "+46+007/coastline", "role": "coastline", "key": "f68065df", "hit": False}
    | {"wall_s": 0.011},
    {"seq": 258, "ts": 153.308, "event": "started", **TEXTURES_7, "key": "3aba2dc1", "kind": "net"},
    {"seq": 265, "ts": 155.223, "event": "progress", **TEXTURES_7, "fraction": 0.5}
    | {"message": "BI16: tiles 0/0, textures 0/213 (0 req/s)"},
    {"seq": 266, "ts": 155.225, "event": "log", **TEXTURES_7}
    | {"message": "BI16: tiles 0/0, textures 0/213 (0 req/s)"},
    {
        "seq": 300,
        "ts": 160.0,
        "event": "progress",
        **TEXTURES_7,
        "fraction": 0.4,
        "message": "slow",
    },
    {"seq": 1019, "ts": 334.988, "event": "failed", **TEXTURES_7, "error": TEX_MISSING}
    | {"skipped": False, "cause": None},
    {"seq": 1020, "ts": 334.988, "event": "failed", "tile": "+46+007", "stage": "assembly"}
    | {"node": "+46+007/BI16/pack", "role": "pack", "skipped": True}
    | {"cause": "+46+007/BI16/textures", "error": {**TEX_MISSING, "code": "SYS_UPSTREAM_FAILED"}},
    {
        "seq": 1021,
        "ts": 335.0,
        "event": "progress",
        **TEXTURES_7,
        "fraction": 0.9,
        "message": "late",
    },
]


def test_the_reducer_reads_the_engine_events() -> None:
    """The flat journal entries move the steps (``stage`` and ``node``, ``stats`` unwrapped, an OSM
    row that turns into a hit); an entry the job already reflects changes nothing; the fields of the
    P2b contract (``step``, ``node_id``, flat stats) are still read."""
    state = _job_state(("+46+006", "+46+007"))
    got = _node_mock(
        f"""
        const job = m.normalizeJob({json.dumps(state)}, 1000);
        const events = {json.dumps(REAL_EVENTS)};
        const slow = m.normalizeJob({json.dumps(state)});
        for (const e of events.slice(0, 11)) m.applyEvent(slow, e.event, e);
        const bar = slow.tiles[1].steps.imagery;
        const applied = events.map((e) => m.applyEvent(job, e.event, e, 5000));
        const steps = (tile) => Object.fromEntries(Object.entries(
          job.tiles.find((t) => t.tile === tile).steps,
        ).map(([s, v]) => [s, [v.status, Math.round(v.fraction * 1000) / 1000]]));
        const out = {{applied, t6: steps("+46+006"), t7: steps("+46+007"), stats: job.stats,
          statsAt: job.statsAt, errors: job.errors.map((e) => [e.code, e.tile, e.step, e.action]),
          log: job.log, seq: job.seq, phaseTiles: m.dataPhaseTiles(job),
          slow: [bar.status, bar.fraction, bar.nodes["+46+007/BI16/textures"].fraction],
          late: job.tiles[1].steps.imagery.nodes["+46+007/BI16/textures"],
          again: events.map((e) => m.applyEvent(job, e.event, e, 9000))}};
        const old = m.normalizeJob({json.dumps(_job_state(("+43+005",), last_seq=10))});
        out.skipped = m.applyEvent(old, "done", {{seq: 10, event: "done", tile: "+43+005",
          stage: "terrain", node: "+43+005/mesh", role: "mesh", hit: false, wall_s: 3}});
        const p2b = m.normalizeJob({{id: "j", status: "running", tiles: [], errors: []}});
        out.p2b = [m.applyEvent(p2b, "started", {{node_id: "+43+005/tile.dsf", step: "assembly"}}),
          m.applyEvent(p2b, "started", {{node_id: "+43+005/tile.textures"}}),
          m.applyEvent(p2b, "progress", {{node_id: "+43+005/tile.textures", fraction: 0.35}}),
          m.applyEvent(p2b, "stats", {{running: 1, elapsed_s: 2.0, eta_s: 150}}, 7000)];
        out.p2bSteps = [p2b.tiles[0].steps.assembly.status, p2b.tiles[0].steps.imagery.fraction,
          p2b.stats, p2b.statsAt];
        process.stdout.write(JSON.stringify(out));
        """
    )
    assert got["applied"] == [True] * len(REAL_EVENTS)
    # +46+006 had its map data already: a hit alone does not start its Map step (these entries
    # carry no weights, as an older engine's: the fraction counts rows)
    assert got["t6"]["osm"] == ["pending", 0.5]
    assert got["t6"]["imagery"] == ["pending", 0]
    # +46+007: OSM and coastline done, its map is; its relief has not started
    assert got["t7"]["osm"] == ["done", 1]
    assert got["t7"]["relief"] == ["pending", 0]
    # a progress below the one before leaves the bar where it was
    assert got["slow"] == ["running", 0.5, 0.4]
    # a progress after the failure moves the row's fraction (as the engine's), not its step
    assert got["late"]["status"] == "failed" and got["late"]["fraction"] == 0.9
    assert got["t7"]["imagery"][0] == "failed"
    assert got["t7"]["assembly"][0] == "skipped"
    assert got["stats"] == REAL_EVENTS[2]["stats"] and got["statsAt"] == 5000
    # one card for the failure, none for the node skipped because of it
    assert got["errors"] == [["TEX_MISSING", "+46+007", "imagery", "retry"]]
    assert got["log"] == [
        {
            "at": 1789317599.0 + 155.225,
            "ts": 155.225,
            "level": "info",
            "tile": "+46+007",
            "message": "BI16: tiles 0/0, textures 0/213 (0 req/s)",
        }
    ]
    assert got["seq"] == 1021 and got["phaseTiles"] == 1
    assert got["again"] == [False] * len(REAL_EVENTS)  # the stream replayed: nothing twice
    assert got["skipped"] is False  # already in the state read (seq <= last_seq)
    assert got["p2b"] == [True, True, True, True]
    assert got["p2bSteps"] == [
        "running",
        0.35,
        {"running": 1, "elapsed_s": 2.0, "eta_s": 150},
        7000,
    ]


STEP_CASES = [  # rows as (status, fraction, expected seconds, started): the engine decides
    [("pending", 0, 5, False), ("pending", 0, 3, False)],
    [("running", 0.5, 5, True), ("pending", 0, 3, False)],
    [("done", 1, 5, True), ("pending", 0, 3, False)],  # real work done, the rest waits
    [("hit", 1, 5, False), ("pending", 0, 3, False), ("pending", 0, 1, False)],  # hits alone
    [("hit", 1, 5, False), ("running", 0.25, 2, True)],
    [("hit", 1, 5, False), ("hit", 1, 3, False)],  # nothing weighs: by count
    [("hit", 1, 5, False), ("done", 1, 3, True)],
    [
        ("done", 1, 0.4, True),
        ("done", 1, 5.5, True),
        ("done", 1, 2.8, True),
        ("pending", 0, 0.8, False),
    ],
    [("done", 1, 6.2, True), ("skipped", 0, 11.1, False), ("running", 0.2, 8.4, True)],
    [("cancelled", 0.4, 60.8, True), ("skipped", 0, 0.8, False)],
    [("cancelled", 0, 60.8, False), ("pending", 0, 0.8, False)],  # cancelled before it started
    [("failed", 0.9977, 60.8, True), ("cancelled", 0, 1, False), ("running", 0.5, 2, True)],
    [("hit", 1, 26.0, False), ("done", 1, 0.0504, True), ("running", 0.3333, 11.1234, True)],
    [("hit", 1, 26.0, False), ("pending", 0, 0, False)],  # nothing weighs, one row ended
]


def test_step_totals_follow_the_engines_rules() -> None:
    """A step's status and fraction are the engine's (``stage_status``, ``weighted_progress``),
    recomputed by the page from the rows as the engine sends them (``_NodeState.to_dict``: the
    weight a row has in its stage, rounded)."""
    from orthostudio.api.jobs import _NodeState, stage_status
    from orthostudio.api.progress import weighted_progress

    cases, expected = [], []
    for rows in STEP_CASES:
        nodes = [
            _NodeState(
                f"+46+006/n{i}",
                "mesh",
                "terrain",
                status=status,
                fraction=fraction,
                weight_s=weight,
                started_at=1.0 if started else None,
            )
            for i, (status, fraction, weight, started) in enumerate(rows)
        ]
        cases.append([n.to_dict() for n in nodes])
        expected.append([stage_status([n.status for n in nodes]), weighted_progress(nodes)])
    got = _node_json(
        "app.js",
        f"{json.dumps(cases)}.map((rows) => m.stepTotals({{nodes: Object.fromEntries(rows.map("
        "(n) => [n.node, {...n, weight: n.weight_s}]))}))",
    )
    for rows, (status, fraction), page in zip(STEP_CASES, expected, got, strict=True):
        assert page["status"] == status, rows
        assert page["fraction"] == pytest.approx(fraction, abs=2e-4), rows
    # the page's words for them exist (waiting included)
    assert {"pending", "running", "waiting", "done", "hit", "skipped", "cancelled", "failed"} >= {
        status for status, _ in expected
    }


ENGINE_TILES = ("+46+005", "+46+006", "+46+007")
ENGINE_ROWS = (  # a tile's main graph: (row, kind, rule, start, entries (after, what, value))
    ("dem", "net", "orthostudio.dem", 0, ((0, "started", 0), (3, "done", 3))),
    ("coastline", "io", "orthostudio.coastline", 0, ((0, "started", 0), (0.01, "done", 0.01))),
    ("xp12", "io", "xp12.rasters", 0.02, ((0, "started", 0), (0, "hit", 0))),
    ("overlay", "subprocess", "tile.overlay", 0.05, ((0, "started", 0), (2.5, "done", 2.5))),
    ("vectors", "subprocess", "orthostudio.vectors", 3, ((0, "started", 0), (6, "done", 6))),
    ("mesh", "subprocess", "orthostudio.mesh", 9, (
        (0, "started", 0), (2, "progress", 0.5), (5, "done", 5),
    )),
    ("masks", "subprocess", "orthostudio.masks", 14, ((0, "started", 0), (1, "done", 1))),
    ("BI16/dsf", "cpu", "tile.dsf", 14.5, ((0, "started", 0), (3.5, "done", 3.5))),
    ("BI16/textures", "net", "tile.textures", 18, (
        (0, "started", 0), (4, "progress", 0.25), (8, "progress", 0.5), (12, "progress", 0.9),
        (14, "done", 14),
    )),
    ("BI16/pack", "io", "tile.pack", 32, ((0, "started", 0), (1, "done", 1))),
    ("BI16/install", "io", "tile.install", 33, ((0, "started", 0), (0.2, "done", 0.2))),
)  # fmt: skip


def _engine_event(what: str, node: str, kind: str, value: float) -> Any:
    """One scheduler event of ``ENGINE_ROWS`` for the engine's ``Job``."""
    from orthostudio.errors import OsxpError
    from orthostudio.model import ArtifactRef
    from orthostudio.sched import Done, Failed, Progress, Started

    key = "a" * 64
    if what == "started":
        return Started(node, kind, key)
    if what == "progress":
        return Progress(node, value, "")
    if what == "failed":
        return Failed(node, OsxpError("TEX_MISSING"), None)
    ref = ArtifactRef(key, "0" * 64, Path("/nonexistent"), "r", "dir")
    return Done(node, key, what == "hit", 0.0 if what == "hit" else value, ref)


def _engine_job(path: Path) -> dict[str, Any]:
    """Drive the engine's ``Job`` through a three-tile build and write its journal and its state
    after every engine event to ``path``: +46+005 has its map data (its OSM row is reused) and
    finds its elevation, terrain and coast in the store, the two others download theirs one after
    the other; every tile finds its XP12 rasters in the store; +46+007 misses a texture, so its
    pack and install are skipped. The expectations of the page come from what the engine
    computed."""
    from orthostudio.api.jobs import Job
    from orthostudio.errors import OsxpError
    from orthostudio.model import ArtifactRef, TileRef
    from orthostudio.pipeline.build import BuildSpec, Phase
    from orthostudio.sched import Done, Failed, Progress, Started

    key = "a" * 64
    ref = ArtifactRef(key, "0" * 64, Path("/nonexistent"), "r", "dir")
    warm, cold, failing = ENGINE_TILES
    declared = tuple(
        (f"{tile}/{row}", kind, rule)
        for tile in ENGINE_TILES
        for row, kind, rule, _, _ in ENGINE_ROWS
    )
    stream: list[tuple[float, Any]] = [
        (0.0, Phase("data", nodes=((f"{cold}/osm", "net", "orthostudio.osm"),
                                   (f"{failing}/osm", "net", "orthostudio.osm")),
                    reused=((f"{warm}/osm", None),))),
        (20.0, Phase("build")),
        (20.5, Phase("build", nodes=declared)),
    ]  # fmt: skip
    for start, tile in ((0.1, cold), (9.5, failing)):
        node = f"{tile}/osm"
        stream.append((start, Started(node, "net", key)))
        stream.append((start + 4, Progress(node, 0.4, "")))
        stream.append((start + 9, Done(node, key, False, 9.0, ref)))
    for i, tile in enumerate(ENGINE_TILES):
        textures = f"{tile}/BI16/textures"
        for row, kind, _rule, start, entries in ENGINE_ROWS:
            node = f"{tile}/{row}"
            at = 21.0 + 2 * i + start
            if tile == failing and row in ("BI16/pack", "BI16/install"):
                error = OsxpError("SYS_UPSTREAM_FAILED")
                stream.append((21.0 + 2 * i + 32, Failed(node, error, textures)))
                continue
            for after, what, value in entries:
                if tile == warm and row in ("dem", "mesh", "masks") and what != "started":
                    if what != "done":
                        continue  # found in the store: no progress
                    what = "hit"
                if tile == failing and row == "BI16/textures" and what == "done":
                    what = "failed"
                at_entry = at if what == "hit" else at + after
                stream.append((at_entry, _engine_event(what, node, kind, value)))
    stream.sort(key=lambda item: (item[0], not isinstance(item[1], Phase)))

    class Clock:
        t = 0.0

        def __call__(self) -> float:
            return self.t

    clock = Clock()
    specs = [
        BuildSpec(
            tile=TileRef.parse(tile),
            zl=16,
            install=True,
            provider="BI",
            out_dir=Path("/nonexistent/tiles"),
            custom_scenery=Path("/nonexistent/Custom Scenery"),
            store_root=Path("/nonexistent/store"),
            chunks_root=Path("/nonexistent/chunks"),
            relief="xplane",
        )
        for tile in ENGINE_TILES
    ]
    job = Job(
        specs, install=True, request=None, journal_path=path.with_suffix(".jsonl"), clock=clock
    )
    job.begin()
    doc: dict[str, Any] = {"initial": job.state(), "states": {}}
    for t, event in stream:
        clock.t = t
        job.on_event(event)
        doc["states"][str(job.last_seq)] = job.state()
    clock.t = stream[-1][0] + 1
    job._finish("failed", None, None)
    doc["final"] = job.state()
    doc["journal"] = job.events()
    path.write_text(json.dumps(doc), encoding="utf-8")
    return doc


ENGINE_REPLAY = """
const doc = JSON.parse(readFileSync(process.env.OSXP_REPLAY, "utf8"));
const seqs = Object.keys(doc.states).map(Number).sort((a, b) => a - b);
const stateAt = (seq) => doc.states[String(seqs.find((x) => x >= seq) ?? seqs[seqs.length - 1])];
const T0 = 1789317599;
const read = (state, nowMs) =>
  m.normalizeJob(structuredClone({...state, created_at: T0, started_at: T0}), nowMs);
const PARTIAL = new Set(["pending", "waiting", "running"]);

function run(mode, lag) {
  let job = read(doc.initial, 0);
  let shown = {};
  const recedes = [];
  const mismatches = [];
  const statuses = new Set();
  let compared = 0;
  let late = null;
  const buffer = [];
  const observe = (seq) => {
    for (const tile of job.tiles) for (const s of m.STEPS) {
      const k = `${tile.tile} ${s}`;
      const v = m.stepView(job, tile, s);
      statuses.add(v.status);
      const was = shown[k];
      if (was && PARTIAL.has(was.status) && PARTIAL.has(v.status) && v.pct < was.pct) {
        recedes.push([mode, lag, seq, k, `${was.status} ${was.pct}`, `${v.status} ${v.pct}`]);
      }
      shown[k] = v;
    }
  };
  const answer = (state, nowMs) => {
    const fresh = read(state, nowMs);
    fresh.log = job.log;
    fresh.logSeq = job.logSeq;
    for (const e of buffer.splice(0)) if (e.event !== "log") m.applyEvent(fresh, e.event, e, nowMs);
    m.keepLive(fresh, job, nowMs);
    job = fresh;
  };
  for (const e of doc.journal) {
    const nowMs = e.ts * 1000;
    const changed = m.applyEvent(job, e.event, e, nowMs);
    // the page's clock: the steps that report nothing move by their time between two entries
    m.advanceSteps(job, nowMs);
    if (late) buffer.push(e);
    observe(e.seq);
    if (mode === "local" && doc.states[String(e.seq)]) {
      compared += 1;
      for (const t of doc.states[String(e.seq)].tiles) {
        const mine = job.tiles.find((x) => x.tile === t.tile);
        for (const [s, st] of Object.entries(t.stages)) {
          const p = mine.steps[s];
          if (p.status !== st.status || Math.abs(p.fraction - st.fraction) > 2e-4) {
            mismatches.push([e.seq, t.tile, s, p.status, p.fraction, st.status, st.fraction]);
          }
        }
      }
    }
    if (mode === "local") continue;
    if (late && e.seq >= late.due) {
      answer(late.state, nowMs);
      late = null;
      observe(e.seq);
    }
    if (changed && (e.event === "done" || e.event === "failed") && !late) {
      if (mode === "late") late = { state: stateAt(e.seq), due: e.seq + lag };
      else {
        answer(stateAt(mode === "ahead" ? e.seq + lag : e.seq), nowMs);
        observe(e.seq);
      }
    }
  }
  answer(doc.final, 10 ** 7);
  observe(null);
  const final = [];
  for (const t of doc.final.tiles) {
    for (const [s, st] of Object.entries(t.stages)) {
      const v = m.stepView(job, job.tiles.find((x) => x.tile === t.tile), s);
      final.push([t.tile, s, st.status, v.status]);
    }
  }
  return { compared, mismatches, recedes, statuses: [...statuses].sort(), final };
}
const runs = [run("local", 0), run("ontime", 0), run("late", 2), run("late", 12), run("ahead", 2),
  run("ahead", 12)];
process.stdout.write(JSON.stringify(runs));
"""


def test_the_steps_follow_the_engine_whenever_its_state_is_read(tmp_path: Path) -> None:
    """A build driven through the engine's ``Job``: the page applies its journal and reads its
    state after each node ends, the answer arriving at once, a few entries late (the entries in
    between applied again to it) or already ahead of the stream. Without any read, what the page
    recomputes from the entries is the engine's state after every one of them (status and
    fraction: the rows' ``weight_s``, the stage rules); whenever the reads arrive, no step's bar
    moves back while it shows a share of its step (review of 2026-09-13: sixteen recedes a
    second on a real six-tile job); at the end the page shows the engine's statuses."""
    path = tmp_path / "engine-job.json"
    doc = _engine_job(path)
    for entry in doc["journal"]:
        if entry["event"] in ("started", "progress", "done", "failed"):
            assert isinstance(entry["weight_s"], float | int), entry  # what the page weighs by
    runs = _node_mock(
        f"process.env.OSXP_REPLAY = {json.dumps(str(path))};\n" + ENGINE_REPLAY, speed=1
    )
    local = runs[0]
    assert local["compared"] == len(doc["states"]) and local["mismatches"] == []
    seen = {status for status in local["statuses"]}
    assert {"pending", "running", "waiting", "done", "hit"} <= seen
    for run in runs:
        assert run["recedes"] == [], run["recedes"][:5]
        # once the job ended the engine says skipped or failed; "stopped" is an older engine's case
        assert [page for *_, page in run["final"]] == [engine for *_, engine, _ in run["final"]]
    final = {(t, s): status for t, s, status, _ in runs[0]["final"]}
    assert final[("+46+007", "imagery")] == "failed"
    assert final[("+46+007", "assembly")] == "skipped"
    assert final[("+46+005", "osm")] == "done"  # its OSM a hit, its coastline built
    assert final[("+46+005", "relief")] == "hit"


def test_a_refresh_replaces_the_steps_with_the_engines() -> None:
    """``normalizeJob`` rebuilds the steps from ``stages`` at every read, even for tiles that
    already have steps; a running step's bar does not move back between two reads."""
    early = _job_state(("+46+006",), last_seq=12)
    state = _job_state(("+46+006",), last_seq=40)
    stages = state["tiles"][0]["stages"]
    stages["imagery"] |= {"status": "done", "fraction": 1.0, "wall_s": 14.6}
    stages["imagery"]["nodes"][0] |= {"status": "done", "fraction": 1.0, "wall_s": 14.6}
    stages["terrain"] |= {"status": "running", "fraction": 0.6}
    state["errors"] = [{"code": "TEX_MISSING", "stage": "imagery", "tile": "+46+006"}]
    textures = {"tile": "+46+006", "stage": "imagery", "node": "+46+006/BI16/textures"}
    got = _node_mock(
        f"""
        const job = m.normalizeJob({json.dumps(early)});
        const row = {{...{json.dumps(textures)}, role: "textures"}};
        m.applyEvent(job, "started", row);
        m.applyEvent(job, "progress", {{...row, fraction: 0.2}});
        const before = [job.tiles[0].steps.imagery.status, job.tiles[0].steps.imagery.fraction];
        // the next read: the tile object still carries the steps the events moved
        const fresh = {json.dumps(state)};
        fresh.tiles[0].steps = job.tiles[0].steps;
        const again = m.normalizeJob(fresh, 123);
        const terrain = again.tiles[0].steps.terrain;
        m.applyEvent(again, "done", {{tile: "+46+006", stage: "terrain",
          node: "+46+006/vectors", role: "vectors", hit: false, wall_s: 4}});
        process.stdout.write(JSON.stringify({{before, imagery: again.tiles[0].steps.imagery,
          terrainAfter: [terrain.status, terrain.fraction], zoom: again.zoom_level, seq: again.seq,
          statsAt: again.statsAt, step: again.errors[0].step}}));
        """
    )
    assert got["before"] == ["running", 0.2]
    assert got["imagery"]["status"] == "done" and got["imagery"]["fraction"] == 1
    assert got["imagery"]["nodes"]["+46+006/BI16/textures"]["status"] == "done"
    # the engine said 0.6; without weights one row of two done is 0.5 for the page: kept at 0.6
    assert got["terrainAfter"] == ["waiting", 0.6]
    assert got["zoom"] == 16 and got["seq"] == 40 and got["statsAt"] is None
    assert got["step"] == "imagery"


def test_progress_elapsed_and_remaining() -> None:
    """The header's numbers are the whole job's: ``stats.progress`` and a clock from
    ``stats.elapsed_s``; from an older engine (no ``progress`` or ``phase``) the steps' fractions
    and the clock since ``started_at``; nothing to estimate yet is ``null``."""
    state = _job_state(("+46+006",))
    stages = state["tiles"][0]["stages"]
    for name in ("osm", "relief"):
        for node in stages[name]["nodes"]:
            node["status"] = "done"
        stages[name]["status"] = "done"
    stages["imagery"] |= {"status": "running", "fraction": 0.5}
    stages["install"] = {"status": "skipped", "fraction": 0.0, "wall_s": 0.0, "nodes": []}
    got = _node_mock(
        f"""
        const job = m.normalizeJob({json.dumps(state)}, 0);
        const running = {{status: "running", started_at: 1000, statsAt: 5000,
          stats: {{elapsed_s: 100, progress: 0.3, phase: "build"}}}};
        const older = {{...running, stats: {{elapsed_s: 4, eta_low_s: 10, eta_high_s: 15}}}};
        process.stdout.write(JSON.stringify({{
          engine: m.jobProgress({{stats: {{progress: 0.42}}, tiles: job.tiles}}),
          fallback: m.jobProgress(job),
          done: m.jobProgress({{status: "done", tiles: []}}),
          elapsed: [m.jobElapsed(running, 8000), m.jobElapsed(older, 1060000),
            m.jobElapsed({{status: "failed", started_at: 1000, finished_at: 1538.5,
              stats: {{elapsed_s: 424}}}}), m.jobElapsed({{status: "cancelled",
              stats: {{elapsed_s: 12}}}}), m.jobElapsed({{status: "queued"}})],
          eta: [m.etaRange({{eta_low_s: null, eta_high_s: null}}), m.etaRange({{eta_low_s: 60,
            eta_high_s: 90}}), m.etaRange({{eta_s: 100}}), m.etaRange(null)],
        }}));
        """
    )
    assert got["engine"] == 0.42 and got["done"] == 1
    # 12 nodes: the map's 2 and the relief's 1 done, imagery's 1 at a half, 7 waiting; install
    # without nodes not counted
    assert got["fallback"] == pytest.approx(3.5 / 11)
    assert got["elapsed"] == [103, 60, 538.5, 12, None]
    assert got["eta"] == [[None, None], [60, 90], [80, 150], [None, None]]


def test_the_header_says_longer_than_expected_while_a_step_is_overdue() -> None:
    """``stats.overdue`` (api/progress.py ``overdue``) names the steps past their time: the header
    then says "longer than expected" rather than a range already gone by, and such a step says
    "longer than usual" whatever fraction it reported (a terrain step at 3 % for twelve minutes,
    2026-10-18)."""
    got = _node_mock(
        """
        const late = {overdue: ["+48+011/vectors"], eta_low_s: 90, eta_high_s: 194};
        process.stdout.write(JSON.stringify({
          set: [...m.overdueNodes(late)], none: [...m.overdueNodes(null)],
          longer: m.etaWords(late), range: m.etaWords({eta_low_s: 90, eta_high_s: 194}),
        }));
        """
    )
    assert got["set"] == ["+48+011/vectors"] and got["none"] == []
    assert got["longer"] != got["range"] and not any(c.isdigit() for c in got["longer"])
    i18n = (UI / "i18n.js").read_text(encoding="utf-8")
    assert i18n.count('"works.eta_longer":') == 2  # French and English
    app = (UI / "app.js").read_text(encoding="utf-8")
    assert 'if (late.has(id)) words += `, ${t("works.act_longer")}`;' in app


def test_the_data_phase_names_the_layers_it_downloads() -> None:
    """Phase 0 downloads the OSM layers airports, big and small roads, coastline and water
    (``orthostudio.sources.osm.LAYERS``): the hint said "roads, water, buildings"."""
    from orthostudio.sources.osm import LAYERS

    assert {spec.name for spec in LAYERS.values()} == {
        "airports",
        "big_roads",
        "small_roads",
        "coastline",
        "water",
    }
    tables = _i18n_tables()
    words = {"en": ("airports", "roads", "coastline", "water"), "fr": ("aéroports", "routes")}
    words["fr"] += ("côtes", "eau")
    for lang, expected in words.items():
        for key in ("works.phase_data", "works.phase_data_any"):
            text = tables[lang][key]
            assert all(w in text for w in expected), (lang, key)
            assert "build" not in text.split("(")[1].split(")")[0], (lang, key)
            assert "bâtiment" not in text, (lang, key)


def test_works_says_the_check_of_an_interrupted_build() -> None:
    """While a build reads again what an interrupted one left (``stats.phase`` ``check``), the
    line under the bar says so with the count, and goes once all are read: it stood at 0 % for
    minutes on a hard disk without a word (review of 0.1.19)."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert 'st.phase === "check"' in app_js
    assert 't("works.phase_check", { done: fmtInt(check.done), total: fmtInt(check.total) })' in (
        app_js
    )
    tables = _i18n_tables()
    for lang in tables:
        text = tables[lang]["works.phase_check"]
        assert "{done}" in text and "{total}" in text, lang


def test_the_log_is_appended_to_and_never_rebuilt() -> None:
    """Opening the log survived one event only: the panel was rebuilt on each. The log's element is
    built once per job and language, new lines are appended (the oldest leave past 500), and it
    follows new lines only when scrolled to the end."""
    got = _node_json(
        "app.js",
        """(() => { const [a, b, c, d, x] = [{}, {}, {}, {}, {}];
          const show = (shown, log) => {
            const r = m.logDelta(shown, log);
            return [r.drop, r.add.map((l) => log.indexOf(l))];
          };
          return [show([], [a, b]), show([a, b], [a, b, c]), show([a, b, c], [b, c, d]),
            show([a], [x, d]), show([a, b], [a, b])]; })()""",
    )
    assert got == [[0, [0, 1]], [0, [2]], [1, [2]], [1, [0, 1]], [0, []]]
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    render = _function_body(app_js, "renderJob")
    build = _function_body(app_js, "buildJobView")
    update = _function_body(app_js, "updateJobView")
    log = _function_body(app_js, "updateLog")
    assert "details" not in render and "details" not in update
    assert build.count('h("details"') == 1 and "logDetails.open" in build
    assert "logDelta(v.logLines, log)" in log and "clear(" not in log
    assert "logAtBottom" in build and "v.logFollow" in log
    # events redraw through the throttle (four times a second at most), never directly; one read of
    # the job at a time
    assert "again = true" in _function_body(app_js, "watchJob")
    after_first_draw = _function_body(app_js, "watchJob").split("const refresh")[1]
    assert (
        after_first_draw.count("scheduleRenderJob()") == 2 and "renderJob()" not in after_first_draw
    )
    assert "RENDER_EVERY_MS = 250" in app_js


def test_the_report_counts_each_tile_once() -> None:
    """A real 6-tile build: 3 tiles installed and 3 missing a texture. The report gave both
    ``installed`` and a ``pack`` decision for the same tiles and read "Install 6 / 6"; the missing
    textures were counted from the textures decisions and again from the errors."""
    done = _mock_json("job_done")
    packs = [d for d in done["decisions"] if d["kind"] == "pack"]
    missing = sum(d["missing"] for d in done["decisions"] if d["kind"] == "textures")
    both = {
        "tiles": [{"tile": "+1+001"}, {"tile": "+1+002"}],
        "report": {
            "tiles": [
                {"tile": "+1+001", "installed": True, "pack_bytes": 100},
                {"tile": "+1+002", "installed": None},
            ]
        },
        "decisions": [
            {"tile": "+1+001", "kind": "pack", "bytes": 999, "installed": True},
            {"tile": "+1+002", "kind": "pack", "bytes": 50, "installed": True},
        ],
        "errors": [{"code": "TEX_MISSING", "tile": "+1+003", "context": {"count": 2}}],
    }
    got = _node_mock(
        f"""
        const done = m.normalizeJob({json.dumps(done)});
        const both = {json.dumps(both)};
        const pass = (d) => Object.fromEntries(m.decisionCounts({{decisions: [{{kind: "textures",
          tile: "+1+001", total: 10, built: 10, hits: 0, missing: 0, ...d}}]}}));
        process.stdout.write(JSON.stringify({{done: m.reportTotals(done),
          counts: Object.fromEntries(m.decisionCounts(done)), both: m.reportTotals(both),
          bothCounts: Object.fromEntries(m.decisionCounts(both)),
          none: m.reportTotals({{tiles: [{{tile: "+1+001"}}], report: {{}}, decisions: []}}),
          secondPass: [pass({{second_pass: 12, recovered: 0}}),
            pass({{second_pass: 12, recovered: 9}}), pass({{second_pass: 0, recovered: 0}}),
            pass({{}})]}}));
        """
    )
    assert got["done"] == {"tiles": 6, "installed": 3, "bytes": sum(d["bytes"] for d in packs)}
    assert got["counts"]["TEX_MISSING"] == missing == 4
    assert got["counts"]["SYS_UPSTREAM_FAILED"] == 6
    # the report's tile wins; the decision fills in what it does not say
    assert got["both"] == {"tiles": 2, "installed": 2, "bytes": 150}
    assert got["bothCounts"] == {"TEX_MISSING": 2}  # no textures decision for that tile
    assert got["none"] == {"tiles": 1, "installed": 0, "bytes": None}
    # a second pass that brought nothing back still shows both rows, zero included
    with_zero, recovered, no_pass, older = got["secondPass"]
    assert with_zero["textures_second_pass"] == 12 and with_zero["textures_recovered"] == 0
    assert recovered["textures_recovered"] == 9 and with_zero["TEX_MISSING"] == 0
    for counts in (no_pass, older):
        assert "textures_second_pass" not in counts and "textures_recovered" not in counts


MOCK_BUILD = """
const watch = async (id) => {
  let job = m.normalizeJob((await call("GET", `/api/jobs/${id}`)).ok);
  const entries = [];
  let reads = 0;
  let ended;
  const finished = new Promise((resolve) => { ended = resolve; });
  const names = ["started", "progress", "done", "failed", "stats", "log", "finished"];
  const source = await m.mockSubscribe(id, Object.fromEntries(names.map((name) => [name, (data) => {
    entries.push(data);
    const changed = m.applyEvent(job, name, data);
    if (name === "finished") ended();
    else if (changed && (name === "done" || name === "failed")) {
      call("GET", `/api/jobs/${id}`).then(({ok}) => {
        reads += 1;
        const fresh = m.normalizeJob(ok);
        fresh.log = job.log;
        fresh.logSeq = job.logSeq;
        for (const e of entries.filter((x) => x.seq > ok.last_seq)) m.applyEvent(fresh, e.event, e);
        job = fresh;
      });
    }
  }])));
  await finished;
  await new Promise((resolve) => setTimeout(resolve, 150));
  source.close();
  const state = (await call("GET", `/api/jobs/${id}`)).ok;
  return { job, state, entries, reads };
};
"""


def test_a_mock_build_streams_what_the_engine_would() -> None:
    """``?mock=1``: a 3-tile build journals the engine's entries (dense ``seq``, flat node entries
    with their ``weight_s``, ``stats`` with the whole job's progress, elapsed time, a range once
    known and the phase); the first tile's OSM row turns into a hit, the others download their map
    data one after the other, each tile's build going on once its own is in, every tile has a
    cache hit, the last misses a texture. The mock computes its steps
    with the page's own rules, so comparing the two would prove nothing: the rules are checked
    against the engine (``test_step_totals_follow_the_engines_rules``,
    ``test_the_steps_follow_the_engine_whenever_its_state_is_read``)."""
    got = _node_mock(
        MOCK_BUILD
        + """
        const body = {tiles: ["+43+005", "+43+006", "+44+005"], provider: "BI", zoom_level: 16,
          install: true, zones: []};
        const {job_id: id} = (await call("POST", "/api/jobs", body)).ok;
        const busy = await call("POST", "/api/jobs", body);
        const run = await watch(id);
        const list = (await call("GET", "/api/jobs")).ok;
        process.stdout.write(JSON.stringify({id, busy, list: list.map((j) => [j.id, j.status]),
          entries: run.entries, reads: run.reads,
          errors: run.job.errors.map((e) => [e.code, e.tile, e.step]), status: run.job.status,
          state: run.state, progress: m.jobProgress(run.job), log: run.job.log.length}));
        """,
        speed=40,
    )
    entries = got["entries"]
    assert [e["seq"] for e in entries] == list(range(1, len(entries) + 1))
    assert got["busy"] == {"status": 409, "code": "SYS_BUSY"}
    assert got["list"][0] == [got["id"], "failed"]
    stats = [e["stats"] for e in entries if e["event"] == "stats"]
    assert all(set(s) == STATS_KEYS for s in stats)
    assert [s["progress"] for s in stats] == sorted(s["progress"] for s in stats)
    assert {s["phase"] for s in stats} == {"build"}
    assert stats[0]["eta_low_s"] is None and any((s["eta_low_s"] or 0) > 0 for s in stats)
    # this mock build ends *failed*: the bar stops where the work stopped. A build that really
    # finishes is set to 1 by the engine itself (``Job._stats_now``), and the page's fallback
    # has the same rule (found in review, 2026-09-23).
    assert 0.98 < stats[-1]["progress"] < 1
    assert [s["elapsed_s"] for s in stats] == sorted(s["elapsed_s"] for s in stats)
    for e in entries:
        assert e["event"] in JOURNAL_EVENTS
        assert "step" not in e and "node_id" not in e and "data" not in e
    osm = [(e["tile"], e["event"], e.get("hit")) for e in entries if e.get("role") == "osm"]
    assert osm[0] == ("+43+005", "done", True)  # already there: a hit, never started
    assert ("+43+006", "started", None) in osm and ("+44+005", "done", False) in osm

    def seq(tile: str, role: str, event: str) -> int:
        return next(e["seq"] for e in entries if e.get("node", "").startswith(tile) and
                    e.get("role") == role and e["event"] == event)  # fmt: skip

    # a tile's build waits for its own map data, not for the other tiles'
    assert seq("+44+005", "osm", "done") < seq("+44+005", "vectors", "started")
    assert seq("+43+005", "vectors", "started") < seq("+44+005", "osm", "done")
    hits = {e["tile"] for e in entries if e["event"] == "done" and e["hit"] and e["role"] != "osm"}
    assert hits == {"+43+005", "+43+006", "+44+005"}
    assert got["reads"] > 0
    weights = [e["weight_s"] for e in entries if e["event"] in ("started", "progress", "done")]
    assert all(isinstance(w, int | float) and w >= 0 for w in weights) and max(weights) > 0
    # ends failed, so the bar stops where the work stopped (see the stats assertion above)
    assert got["status"] == "failed" and 0.98 < got["progress"] < 1 and got["log"] > 3
    assert got["errors"] == [["TEX_MISSING", "+44+005", "imagery"]]
    stages = {
        t["tile"]: {s: v["status"] for s, v in t["stages"].items()} for t in got["state"]["tiles"]
    }
    assert stages["+44+005"] == dict(
        zip(STEPS, ["done", "done", "done", "done", "failed", "skipped", "skipped"], strict=True)
    )
    assert stages["+43+005"] == dict.fromkeys(STEPS, "done")
    assert got["state"]["report"]["tiles"][2]["ok"] is False


def test_mock_retry_reuses_the_build_and_cancel_stops_it() -> None:
    """A retry is a new job with the same tiles, where what the job before built comes back as
    hits; Stop ends the running nodes with SYS_CANCELLED and the job as cancelled."""
    got = _node_mock(
        MOCK_BUILD
        + """
        const done = (await call("GET", "/api/jobs/20260912-174000-7a3c")).ok;
        const retry = (await call("POST", "/api/jobs/20260912-174000-7a3c/retry")).ok;
        const run = await watch(retry.job_id);
        const stages = run.state.tiles.flatMap((t) => Object.values(t.stages));
        const nodes = stages.flatMap((s) => s.nodes);
        process.stdout.write(JSON.stringify({retry, status: run.state.status,
          hits: nodes.filter((n) => n.status === "hit").length,
          tiles: done.tiles.length,
          ran: nodes.filter((n) => n.status === "done").map((n) => n.node)}));
        """,
        speed=40,
    )
    assert got["retry"]["retry_of"] == "20260912-174000-7a3c"
    assert got["status"] == "done"
    # the three tiles that failed build their textures, pack and install again; nothing else runs
    failed = ("+46+008", "+46+009", "+46+010")
    roles = ("textures", "pack", "install")
    assert sorted(got["ran"]) == sorted(f"{t}/BI16/{r}" for t in failed for r in roles)
    assert got["hits"] == got["tiles"] * 12 - len(got["ran"])

    # slower here: Stop must find the map data download of the tile under way
    stop = _node_mock(
        """
        const body = {tiles: ["+43+005"], provider: "BI", zoom_level: 16, install: false};
        const {job_id: id} = (await call("POST", "/api/jobs", {...body, zones: []})).ok;
        const heard = [];
        const names = ["started", "progress", "done", "failed", "stats", "log", "finished"];
        await m.mockSubscribe(id, Object.fromEntries(names.map((n) => [n, (d) => heard.push(d)])));
        // the download starts 75 ms after the job and lasts 600 ms at this speed
        await new Promise((resolve) => setTimeout(resolve, 200));
        const cancel = await call("POST", `/api/jobs/${id}/cancel`);
        const again = await call("POST", `/api/jobs/${id}/cancel`);
        const stopped = (await call("GET", `/api/jobs/${id}`)).ok;
        process.stdout.write(JSON.stringify({cancel, again, status: stopped.status,
          install: stopped.tiles[0].stages.install, report: stopped.report, last: heard.at(-1),
          cancelled: heard.filter((e) => e.event === "failed").map((e) => [e.role, e.error.code]),
        }));
        """,
        speed=4,
    )
    assert (
        stop["cancel"]["ok"]["status"] == "cancelled" and stop["cancel"]["ok"]["cancel_requested"]
    )
    assert stop["again"] == {"status": 409, "code": "SYS_BUSY"}
    assert stop["status"] == "cancelled" and stop["report"] is None
    assert stop["cancelled"] == [["osm", "SYS_CANCELLED"]]
    assert stop["last"]["event"] == "finished" and stop["last"]["status"] == "cancelled"
    assert stop["install"] == {"status": "skipped", "fraction": 0, "wall_s": 0, "nodes": []}


def test_imagery_shows_the_download_rate_the_engine_reports() -> None:
    """The Imagery step reads its MB/s in the textures node's line (build.py
    ``textures_progress_message``), and Data in the OSM node's (``osm_progress_message``): the
    formats must move together. A user asked for the rate wherever the network works."""
    from orthostudio.model import TileRef
    from orthostudio.pipeline import build as build_mod
    from orthostudio.pipeline import textures as textures_mod
    from orthostudio.sources.osm import osm_progress_message

    snapshot = textures_mod.ProgressSnapshot(
        tiles_done=10, tiles_total=20, parents_done=0, parents_total=0, req_per_s=1392.4,
        bytes=0, in_flight=0, hedges=0, retries=0, net_errors=0, throttled=False,
        textures_total=4, built=1, hits=1, failed=0, incomplete=0, encoding=0, eta_s=None,
        elapsed_s=1.0,
    )  # fmt: skip
    with_rate = build_mod.textures_progress_message("BI16", snapshot, 21.64)
    without = build_mod.textures_progress_message("BI16", snapshot)
    job = {"status": "running", "install": True, "tiles": []}
    textures = {"role": "textures", "status": "running", "fraction": 0.42}
    imagery = {"status": "running", "fraction": 0.42, "message": with_rate,
               "nodes": {"+46+006/BI16/textures": textures}}  # fmt: skip
    tile = {"tile": "+46+006", "steps": {"imagery": imagery}}
    osm_line = osm_progress_message(
        TileRef(46, 6),
        ["airports", "big_roads", "water", "coastline"],
        ["airports"],
        4_200_000,
        3.0,
    )
    relief_line = build_mod.dem_downloading_message(
        TileRef(46, 6), 2, 4_000_000, 9_000_000, 9_300_000, 3.0
    )
    osm = {"role": "osm", "status": "running", "fraction": 0.3}
    data = {"status": "running", "fraction": 0.3, "message": osm_line,
            "nodes": {"+46+006/osm": osm}}  # fmt: skip
    tile["steps"]["osm"] = data
    got = _node_json(
        "app.js",
        f"[m.downloadRate({json.dumps(with_rate)}), m.downloadRate({json.dumps(without)}), "
        f"m.stepView({json.dumps(job)}, {json.dumps(tile)}, 'imagery'), "
        f"m.stepView({json.dumps(job)}, {json.dumps(tile)}, 'osm'), "
        f"m.downloadRate({json.dumps(relief_line)}), "
        f"m.tileActivity({json.dumps(job)}, {json.dumps(tile)})]",
    )
    assert got[0] == 21.6 and got[1] is None
    # the rate beside the percentage, as in 0.1.19: a user missed it once the tile's line that
    # said it was set aside (2026-10-02); the rest of the line, a phrase, stays out of the cell
    assert got[2]["text"] == "42%" and got[2]["detail"] == "21.6 MB/s"
    assert got[2]["help"] == with_rate  # the whole line stays in the tooltip
    assert got[3]["detail"] == "1.4 MB/s" and got[3]["help"] == osm_line
    assert got[4] == 3.1  # a downloaded relief
    assert got[5] == [
        {"step": "osm", "words": "layers received: 1 of 4, 1.4 MB/s"},
        {"step": "imagery", "words": "2 of 4 images, 21.6 MB/s"},
    ]


def test_the_relief_step_says_whether_it_downloads_or_reads() -> None:
    """The Relief step showed the rate of a file once the file was in, then kept it over the
    45 s the file took to read, and a user took the relief for stuck (2026-09-29). As a file
    arrives the step shows its rate; before the first second, that it downloads; after, and
    for a relief already on disk, that it reads, the whole line kept in the tooltip."""
    from orthostudio.model import TileRef
    from orthostudio.pipeline import build as build_mod

    square = TileRef(46, 6)
    lines = [
        build_mod.dem_reading_message(square),
        build_mod.dem_downloading_message(square, 1, 0, None, 0, 0.0),
        build_mod.dem_downloading_message(square, 1, 210_000_000, 430_000_000, 210_000_000, 13.0),
        build_mod.dem_reading_message(square, 1, 430_000_000, 27.0),
    ]
    job = {"status": "running", "install": True, "tiles": []}
    views = []
    for message in lines:
        dem = {"role": "dem", "status": "running", "fraction": 0}
        relief = {"status": "running", "fraction": 0, "message": message,
                  "nodes": {"+46+006/dem": dem}}  # fmt: skip
        tile = {"tile": "+46+006", "steps": {"relief": relief}}
        views.append(
            f"[m.stepView({json.dumps(job)}, {json.dumps(tile)}, 'relief'), "
            f"m.tileActivity({json.dumps(job)}, {json.dumps(tile)})]"
        )
    got = _node_json("app.js", "[" + ", ".join(views) + "]")
    # said in the tile's line under its steps, set aside since 2026-10-02 (2026-09-30)
    assert [act[0]["words"] for _view, act in got] == [
        "reading the relief",
        "downloading",
        "downloading, 210 of 430 MB, 16.2 MB/s",
        "reading the relief",
    ]
    # the cell shows the rate of the file as it arrives, never the last one over the reading
    assert [view["detail"] for view, _ in got] == ["", "", "16.2 MB/s", ""]
    assert got[3][0]["help"] == lines[3] and "at 15.9 MB/s" in lines[3]


def test_a_step_tooltip_changes_its_words_in_place() -> None:
    """The system's tooltip cannot change its words without hiding and showing again. Written at
    every redraw with a percentage and a rate that move, the tooltip of every running step blinked
    and could not be read; kept still under the pointer, it then showed words gone stale (a user,
    2026-10-02). The steps have the page's own tooltip: it shows once the pointer rests on a cell,
    its two lines follow the cell in place without hiding, and it goes when the pointer leaves. No
    cell carries a `title` any more, which would show the system's beside it."""
    if NODE is None:
        pytest.skip("node is not installed")
    script = """
class El {
  constructor(tag) {
    Object.assign(this, { tag, attrs: {}, kids: [], on: {}, style: {}, dataset: {} });
    Object.assign(this, { className: "", textContent: "", shown: 0, isConnected: true });
    Object.assign(this, { offsetWidth: 220, offsetHeight: 48, _hidden: false, classes: new Set() });
    this.classList = {
      contains: (name) => this.classes.has(name),
      toggle: (name, on) => (on ? this.classes.add(name) : this.classes.delete(name), on),
    };
  }
  get hidden() { return this._hidden; }
  set hidden(v) { if (this._hidden && !v) this.shown += 1; this._hidden = Boolean(v); }
  setAttribute(k, v) { if (k === "hidden") this.hidden = true; else this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  addEventListener(name, fn) { (this.on[name] ||= []).push(fn); }
  append(...kids) { this.kids.push(...kids); }
  fire(name, x = 0, y = 0) { for (const fn of this.on[name] || []) fn({ clientX: x, clientY: y }); }
}
globalThis.Node = El;
const body = new El("body");
globalThis.document = {
  body,
  documentElement: {},
  getElementById: () => null,
  createElement: (tag) => new El(tag),
  createTextNode: (text) => Object.assign(new El("#text"), { textContent: text }),
};
Object.assign(globalThis, { innerWidth: 1440, innerHeight: 900 });
const m = await import("./app.js");
const timers = [];
globalThis.setTimeout = (fn) => timers.push(fn);  // run by hand: the pointer has rested
globalThis.clearTimeout = () => {};
const job = { status: "running", install: true, tiles: [] };
const node = (status, fraction) => ({
  "+46+006/BI16/textures": { role: "textures", status, fraction },
});
const at = (fraction, req, rate) => ({ tile: "+46+006", steps: { imagery: {
  status: "running", fraction, nodes: node("running", fraction),
  message: `BI16: tiles 1/9, textures 1/9 (${req} req/s, ${rate} MB/s)`,
} } });
const done = { tile: "+46+006", steps: { imagery: {
  status: "done", fraction: 1, wall_s: 5, nodes: node("done", 1),
} } };
const c = m.buildStepCell("+46+006", "imagery");
const other = m.buildStepCell("+46+007", "imagery");
m.updateStepCell(c, job, at(0.08, 1106, 14.2), "imagery");
const tip = () => body.kids[0];
const first = tip() === undefined;  // nothing shown before the pointer rests on a cell
c.root.fire("pointerenter", 300, 200);
timers.shift()();
const words = () => tip().kids.map((line) => line.textContent).join(" | ");
const seen = [words()];
const atWork = [tip().classList.contains("is-at-work")];
m.updateStepCell(c, job, at(0.17, 1240, 15.9), "imagery");
seen.push(words());
m.updateStepCell(other, job, at(0.5, 1300, 16.0), "imagery");  // another cell leaves it alone
m.updateStepCell(c, job, at(0.26, 1302, 16.7), "imagery");
seen.push(words());
m.updateStepCell(c, job, done, "imagery");
seen.push(words());
atWork.push(tip().classList.contains("is-at-work"));
const steady = [tip().hidden, tip().shown, tip().style.left, tip().style.top];
c.root.fire("pointerleave");
const gone = tip().hidden;
m.updateStepCell(c, job, at(0.3, 1300, 16.1), "imagery");
process.stdout.write(JSON.stringify({
  first, seen, steady, gone, after: words(), title: c.root.getAttribute("title"), atWork,
}));
"""
    got = _run_node(script)
    assert got["first"] is True
    # its words follow the cell in place, the status's change included, and only this cell's
    assert got["seen"] == [
        "Imagery · 8% · 14.2 MB/s | 1 of 9 images",
        "Imagery · 17% · 15.9 MB/s | 1 of 9 images",
        "Imagery · 26% · 16.7 MB/s | 1 of 9 images",
        "Imagery · done · 5 s | ",
    ]
    # shown once, never hidden while they changed, under and right of the pointer
    assert got["steady"] == [False, 1, "314px", "218px"]
    assert got["gone"] is True
    assert got["after"] == "Imagery · done · 5 s | "  # once gone, the cell's words leave it
    assert got["title"] is None  # no system tooltip beside the page's own
    # one size while the step works, fitted to its words once it has ended (a user, 2026-10-02)
    assert got["atWork"] == [True, False]


def test_a_step_tooltip_says_the_step_then_what_it_does() -> None:
    """Two lines in a bubble of a fixed size (a user, 2026-10-02): the step and how far it is, as
    its cell says it, then what it is doing in the page's words, or why it waits, what went wrong,
    what the step holds. The engine's own line, in English and up to some eighty characters, did
    not fit; the rate of a download is on the first line, once."""
    now = 1_000_000
    job = {"status": "running", "install": True, "tiles": [], "errors": []}

    def tile(step: str, **state: Any) -> dict[str, Any]:
        return {"tile": "+46+006", "steps": {step: state}}

    textures = {"role": "textures", "status": "running", "fraction": 0.42}
    imagery = tile(
        "imagery", status="running", fraction=0.42, nodes={"+46+006/BI16/textures": textures},
        message="BI16: tiles 4424/55296, textures 19/234 (1106 req/s, 14.2 MB/s)",
    )  # fmt: skip
    dem = {"role": "dem", "status": "running", "fraction": 0}
    reading = tile(
        "relief", status="running", fraction=0.8, nodes={"+46+006/dem": dem},
        message="+46+006: elevation, reading",
    )  # fmt: skip
    mesh = {"role": "mesh", "status": "running", "fraction": 0, "startedMs": now - 5000,
            "weight": 15}  # fmt: skip
    meshing = tile("terrain", status="running", fraction=0.33, nodes={"+46+006/mesh": mesh})
    waiting = tile("imagery", status="waiting", fraction=0.36, nodes={})
    hit = tile("coast", status="hit", fraction=1, nodes={})
    failed = tile("imagery", status="failed", fraction=1, nodes={})
    failing = {**job, "errors": [{"tile": "+46+006", "step": "imagery", "code": "TEX_MISSING"}]}
    pending = tile("osm", status="pending", nodes={})
    installed = tile("install", status="done", fraction=1, wall_s=3, nodes={})
    calls = [
        (job, imagery, "imagery"), (job, reading, "relief"), (job, meshing, "terrain"),
        (job, waiting, "imagery"), (job, hit, "coast"), (failing, failed, "imagery"),
        (job, pending, "osm"), (job, installed, "install"),
    ]  # fmt: skip
    got = _node_json(
        "app.js",
        "["
        + ", ".join(
            f"m.stepTipLines({json.dumps(j)}, {json.dumps(t)}, '{s}', {now})" for j, t, s in calls
        )
        + "]",
    )
    assert got[0] == ["Imagery · 42% · 14.2 MB/s", "19 of 234 images"]
    assert got[1] == ["Relief · 80%", "reading the relief"]
    assert got[2] == ["Terrain · 33%", "meshing the terrain, about 10 s to go"]
    assert got[3] == ["Imagery · waiting", "36% · Partly done: the rest waits for its turn."]
    assert got[4] == ["Coast · already done", "Kept from an earlier build: nothing to redo."]
    assert got[5][0] == "Imagery · failed" and got[5][1].startswith("TEX_MISSING: ")
    assert got[6] == [
        "OSM · pending",
        "Airports, roads, coastline and water from OpenStreetMap, read from the prepared"
        " library or asked of the public servers.",
    ]  # what it holds, cut by the bubble's ellipsis
    assert got[7] == ["Install · done · 3 s", ""]
    css = (UI / "styles.css").read_text(encoding="utf-8")
    rules = dict(_css_rules(css))
    # one size while the step is at work, its words changing; fitted to its words otherwise
    assert "width: 330px;" in rules[".step-tip.is-at-work"]
    assert "width: max-content; max-width: 330px;" in rules[".step-tip"]
    assert "display: none;" in rules[".step-tip:not(.is-at-work) .step-tip-line:empty"]
    for prop in ("white-space: nowrap;", "text-overflow: ellipsis;", "height: 1.35em;"):
        assert prop in rules[".step-tip-line"], prop


def test_a_started_build_empties_the_selection_and_the_job_list_follows() -> None:
    """After a 6-tile build, the user added 3 tiles and got a job of 9: the selection had kept the
    6. And the job list still marked the previous job, drawn before the new one was watched."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    build = _function_body(app_js, "build")
    assert build.index('api("POST", "/api/jobs"') < build.index("state.tiles = [];")
    assert build.index("state.tiles = [];") < build.index("selectionChanged();")
    assert "forgetFlightPlan();" in build  # restored at the next visit, it chose them again
    watch = _function_body(app_js, "watchJob")
    assert watch.index("state.jobId = jobId;") < watch.index("renderJobList();")


def test_the_library_frees_disk_space_after_asking() -> None:
    """A user deleted every tile and got no space back, then asked for a button that empties the
    cache and the images: the Library measures (GET /api/disk), asks, then frees (POST
    /api/clean). The mock answers like the engine, a running build included."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    for element in (
        'id="disk-space"',
        'id="disk-free"',
        'id="disk-images"',
        'id="disk-relief"',
        'id="disk-confirm"',
    ):
        assert element in html, element
    # the relief is its own choice, counted apart: a user emptied everything and 1.4 GB of
    # elevation cells stayed, because nothing counted or freed them (2026-09-18)
    disk = "{unused_bytes: 5, images_bytes: 7, mapcache_bytes: 1, relief_bytes: 9}"
    # the relief and the mesh kept in a second form go with their own choice, which compacts the
    # cache, and whatever the choices in a cache compacted already (2026-10-24)
    twice = "{unused_bytes: 5, twice_bytes: 3}"
    compacted = "{unused_bytes: 5, twice_bytes: 3, compacted: true}"
    # the atelier's tiles' copies of the store's files are made one file whatever the choices: a
    # tile brought back from another disk held its photos twice (2026-10-25)
    doubles = "{unused_bytes: 5, doubles_bytes: 4}"
    plans = _node_json(
        "app.js",
        f"[m.freeSpacePlan({disk}, false, false), m.freeSpacePlan({disk}, true, false), "
        f"m.freeSpacePlan({disk}, false, true), m.freeSpacePlan(null, true, true), "
        f"m.freeSpacePlan({twice}, false, false), "
        f"m.freeSpacePlan({twice}, false, false, false, false, true), "
        f"m.freeSpacePlan({compacted}, false, false), m.freeSpacePlan({doubles}, false, false)]",
    )
    assert plans == [
        _plan(unused=5, total=5),
        _plan(unused=5, pictures=8, total=13),
        _plan(unused=5, heights=9, total=14),
        _plan(),
        _plan(unused=5, total=5),
        _plan(unused=5, twice=3, total=8),
        _plan(unused=5, twice=3, total=8),
        _plan(unused=5, doubles=4, total=9),
    ]
    script = """
    const before = (await call("GET", "/api/disk")).ok;
    const freed = (await call("POST", "/api/clean", {images: true, relief: true})).ok;
    const after = (await call("GET", "/api/disk")).ok;
    process.stdout.write(JSON.stringify({before, freed, after}));
    """
    got = _node_mock(AT_ONCE + script)
    assert got["before"]["unused_bytes"] > 0 and got["before"]["building"] is False
    assert got["before"]["relief_bytes"] > 0
    assert got["freed"]["freed_bytes"] == got["before"]["unused_bytes"]
    assert got["freed"]["apart_freed_bytes"] == 0  # not asked: the tiles on another disk keep it
    assert got["freed"]["relief_freed_bytes"] == got["before"]["relief_bytes"]
    assert got["after"]["unused_bytes"] == got["after"]["images_bytes"] == 0
    assert got["after"]["apart_bytes"] == got["before"]["apart_bytes"] > 0
    assert got["after"]["relief_bytes"] == 0
    refused = 'process.stdout.write(JSON.stringify(await call("POST", "/api/clean", {})));'
    busy = _node_mock(AT_ONCE + refused, fail="busy")
    assert busy == {"status": 409, "code": "SYS_BUSY"}


def test_free_space_says_a_running_build_and_a_few_kilobytes() -> None:
    """Two things the Windows and Mac campaign of 2026-10-23 saw. Right after a build started,
    the panel said "Nothing to free" from its last measure before it said a build was running:
    the builds the page itself knows count too, and a change of the builds draws the panel again.
    And a confirmation showed "0 MB" for a few kilobytes left: a size under 50 kB is said in
    kilobytes, nothing at all as before."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    render = _function_body(app_js, "renderDisk")
    assert "activeJobs().length > 0" in render
    assert "d.building ?" not in render  # the note reads the building the page knows too
    assert "renderDisk()" in _function_body(app_js, "jobsChanged")
    confirm = _function_body(app_js, "confirmFreeSpace")
    assert "fmtFreeBytes(" in confirm and "fmtBytes(" not in confirm
    sizes = _node_json(
        "app.js",
        "[m.fmtFreeBytes(0), m.fmtFreeBytes(3000), m.fmtFreeBytes(49999), m.fmtFreeBytes(50000), "
        "m.fmtFreeBytes(null), m.fmtFreeBytes(2.5e9)]",
    )
    assert sizes[1:3] == ["3 KB", "50 KB"]
    assert "KB" not in sizes[0] and "MB" in sizes[0] and sizes[4] == sizes[0]
    assert "KB" not in sizes[3] and "MB" in sizes[3]
    assert sizes[5] == "2.5 GB"


def test_the_cache_of_the_tiles_filed_outside_is_its_own_choice() -> None:
    """The atelier, step 5: "Free space" offers the cache of the tiles filed outside the atelier as
    a line and a choice of its own, shown only while some tile is filed outside. Each choice frees
    its own line: the image pieces of those tiles are theirs, not the images'."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    choice = re.search(r'<div id="disk-filed-choice" hidden>.*?</div>', html, re.S)
    assert choice is not None and 'id="disk-filed"' in choice.group(0)
    assert html.index('id="disk-filed"') > html.index('id="disk-compact"')  # the last box
    disk = (
        "{unused_bytes: 5, images_bytes: 7, mapcache_bytes: 1, relief_bytes: 9, "
        "filed_tiles: 2, filed_bytes: 3, filed_images_bytes: 4}"
    )
    plans = _node_json(
        "app.js",
        f"[m.freeSpacePlan({disk}, false, false, true), m.freeSpacePlan({disk}, true, true, true),"
        f" m.freeSpacePlan({disk}, true, false),"
        f" m.freeSpacePlan({{filed_bytes: -1}}, false, false, true)]",
    )
    assert plans == [
        _plan(unused=5, filed=7, total=12),
        _plan(unused=5, pictures=8, heights=9, filed=7, total=29),
        _plan(unused=5, pictures=8, total=13),
        _plan(),
    ]
    offered = _node_json(
        "app.js",
        "[m.filedOffered({filed_tiles: 2, filed_bytes: 3, filed_images_bytes: 0}),"
        " m.filedOffered({filed_tiles: 2, filed_bytes: 0, filed_images_bytes: 0}),"
        " m.filedOffered({filed_tiles: 0, filed_bytes: 3}), m.filedOffered(null)]",
    )
    # a tile of a data folder chosen before has its cache there: no line of 0 bytes for ever
    assert offered == [True, False, False, False]
    app = (UI / "app.js").read_text(encoding="utf-8")
    render = re.search(r"\nfunction renderDisk\(\) \{.*?\n\}\n", app, re.S)
    assert render is not None
    body = render.group(0)
    # the line and the choice only while some tile is filed outside, the choice read only then
    assert '$("disk-filed-choice").hidden = !offered;' in body
    # unticked as it hides: it came back ticked with the next tile filed (a review, 2026-10-06)
    assert 'if (!offered) $("disk-filed").checked = false;' in body
    assert 'offered && $("disk-filed").checked' in body
    assert "Number(d.filed_bytes) || 0" in body  # the data in use leaves their cache out
    # "Free space" waits for a filing, which the engine refuses meanwhile
    assert "Boolean(state.filing)" in body and 't("disk.filing_note")' in body
    free = re.search(r"\nasync function freeSpace\(\) \{.*?\n\}\n", app, re.S)
    assert free is not None and "{ images, relief, filed, apart, compact }" in free.group(0)
    assert "res?.filed_freed_bytes" in free.group(0)
    script = """
    const file = await call("POST", "/api/library/zOrthoStudio_%2B43%2B004/file", {
      path: "/Users/pilot/.orthostudio/tiles/zOrthoStudio_+43+004",
      folder: "/Volumes/Tiles/Alps",
    });
    const before = (await call("GET", "/api/disk")).ok;
    const freed = (await call("POST", "/api/clean", {filed: true})).ok;
    const after = (await call("GET", "/api/disk")).ok;
    process.stdout.write(JSON.stringify({file: file.ok, before, freed, after}));
    """
    got = _node_mock(AT_ONCE + script)
    assert got["file"]["to"] == "/Volumes/Tiles/Alps/zOrthoStudio_+43+004"
    assert got["before"]["filed_tiles"] == 1 and got["before"]["filed_bytes"] > 0
    cache = got["before"]["filed_bytes"] + got["before"]["filed_images_bytes"]
    assert got["freed"]["filed_freed_bytes"] == cache
    assert got["after"]["filed_tiles"] == 1  # the tile stays filed, its cache went
    assert got["after"]["filed_bytes"] == got["after"]["filed_images_bytes"] == 0
    untouched = _node_mock(
        'process.stdout.write(JSON.stringify((await call("GET", "/api/disk")).ok));'
    )
    assert untouched["filed_tiles"] == 0 and untouched["filed_bytes"] == 0


def test_the_copy_of_the_images_of_the_tiles_on_another_disk_is_its_own_choice() -> None:
    """The store's copy of the images of the tiles on another disk or partition, which hold their
    own: a line and a choice of their own, shown only while there is some, unticked as they hide.
    A tile filed on another disk has its images counted once (its cache's line counts what is left
    once they went); the words say a build downloads the images again when those were deleted."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    choice = re.search(r'<div id="disk-apart-choice" hidden>.*?</div>', html, re.S)
    assert choice is not None and 'id="disk-apart"' in choice.group(0)
    assert html.index('id="disk-relief"') < html.index('id="disk-apart"')
    disk = (
        "{unused_bytes: 5, images_bytes: 7, mapcache_bytes: 1, apart_tiles: 1, apart_bytes: 3, "
        "filed_tiles: 1, filed_bytes: 6, filed_apart_bytes: 4, filed_images_bytes: 1}"
    )
    plans = _node_json(
        "app.js",
        f"[m.freeSpacePlan({disk}, false, false, false, true),"
        f" m.freeSpacePlan({disk}, true, false, false, true),"
        f" m.freeSpacePlan({disk}, true, false, false, false),"
        f" m.freeSpacePlan({disk}, false, false, true, true),"
        f" m.freeSpacePlan({disk}, false, false, true, false)]",
    )
    assert plans == [
        _plan(unused=5, apart=3, total=8),
        _plan(unused=5, apart=3, pictures=8, total=16),
        _plan(unused=5, pictures=8, total=13),
        _plan(unused=5, apart=3, filed=5, total=13),
        _plan(unused=5, filed=7, total=12),
    ]
    offered = _node_json(
        "app.js",
        "[m.apartOffered({apart_bytes: 3}), m.apartOffered({apart_bytes: 0}),"
        " m.apartOffered(null)]",
    )
    assert offered == [True, False, False]
    app = (UI / "app.js").read_text(encoding="utf-8")
    render = re.search(r"\nfunction renderDisk\(\) \{.*?\n\}\n", app, re.S)
    assert render is not None
    body = render.group(0)
    assert '$("disk-apart-choice").hidden = copies <= 0;' in body
    assert 'if (copies <= 0) $("disk-apart").checked = false;' in body
    i18n = (UI / "i18n.js").read_text(encoding="utf-8")
    for key in ("disk.also_apart", "disk.also_apart_one", "disk.apart_ok", "disk.apart_same",
                "disk.apart_dl", "disk.confirm_apart", "disk.confirm_apart_one"):  # fmt: skip
        assert i18n.count(f'"{key}":') == 2, key  # French and English
    # the textures are made again from the downloaded images, identical, nothing downloaded,
    # unless its photos went too: "these images", the images box, does not hold a tile filed
    # elsewhere's own photos, its own box does (23 MB of 346 came back, a campaign, 2026-10-25)
    assert "its textures again from the downloaded images, with nothing downloaded" in i18n
    assert "ses textures depuis les images téléchargées, sans rien retélécharger" in i18n
    assert "If its downloaded photos are deleted too, they will be downloaded again." in i18n
    assert "these images" not in i18n and "ces images," not in i18n
    assert "without downloading anything" not in i18n.split('"disk.also_apart"')[1][:2000]
    assert '"disk.held' not in i18n and "held_bytes" not in app
    script = """
    const before = (await call("GET", "/api/disk")).ok;
    const kept = (await call("POST", "/api/clean", {images: true})).ok;
    const freed = (await call("POST", "/api/clean", {apart: true})).ok;
    const after = (await call("GET", "/api/disk")).ok;
    process.stdout.write(JSON.stringify({before, kept, freed, after}));
    """
    got = _node_mock(AT_ONCE + script)
    assert got["before"]["apart_bytes"] > 0 and got["kept"]["apart_freed_bytes"] == 0
    assert got["freed"]["apart_freed_bytes"] == got["before"]["apart_bytes"]
    assert got["after"]["apart_bytes"] == 0


def test_compacting_the_relief_and_the_mesh_is_its_own_choice_with_its_cost_in_yellow() -> None:
    """The relief and the mesh kept in two forms, the second the one older versions read: their
    own box, offered while the cache keeps both and has some, with what it costs under it in the
    warning's colour, an older version no longer able to use the cache (the owner's words,
    2026-10-24). A compacted cache shows the box ticked, for good: refusing any change rather
    than disabled, which paled its tick until it read unticked in the light theme (a campaign,
    2026-10-24)."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    choice = re.search(r'<div id="disk-compact-choice" hidden>.*?</div>', html, re.S)
    assert choice is not None and 'id="disk-compact"' in choice.group(0)
    assert '<li class="pt-warn" id="disk-compact-note"></li>' in choice.group(0)
    assert html.index('id="disk-apart"') < html.index('id="disk-compact"')
    css = (UI / "styles.css").read_text(encoding="utf-8")
    assert ".disk-points > .pt-warn { color: var(--warn); }" in css
    offered = _node_json(
        "app.js",
        "[m.compactOffered({twice_bytes: 3}), m.compactOffered({twice_bytes: 3, compacted: true}),"
        " m.compactOffered({twice_bytes: 0}), m.compactOffered(null)]",
    )
    assert offered == [True, False, False, False]
    app = (UI / "app.js").read_text(encoding="utf-8")
    render = re.search(r"\nfunction renderDisk\(\) \{.*?\n\}\n", app, re.S)
    assert render is not None
    body = render.group(0)
    assert '$("disk-compact-choice").hidden = !compact && !d.compacted;' in body
    assert "box.disabled = !compact && !d.compacted;" in body
    assert 'box.setAttribute("aria-disabled", d.compacted ? "true" : "false");' in body
    assert "if (d.compacted) box.checked = true;" in body
    boot = re.search(r"\nasync function boot\(\) \{.*?\n\}\n", app, re.S)
    assert boot is not None
    assert 'getAttribute("aria-disabled") === "true") ev.preventDefault();' in boot.group(0)
    assert '.disk-check input[aria-disabled="true"]' in css
    assert 'd.compacted ? t("disk.compacted_note") : t("disk.compact_warn")' in body
    i18n = (UI / "i18n.js").read_text(encoding="utf-8")
    for key in ("disk.compact", "disk.compact_warn", "disk.compacted_note", "disk.confirm_twice",
                "disk.confirm_compact_warn"):  # fmt: skip
        assert i18n.count(f'"{key}":') == 2, key  # French and English
    # and on a line of its own in the confirmation, in the warning's colour, when it compacts
    ask = re.search(
        r"\nfunction confirmFreeSpace\(plan, compact = false, disk = null\) \{.*?\n\}\n", app, re.S
    )
    assert ask is not None and 't("disk.confirm_compact_warn")' in ask.group(0)
    assert '{ class: "is-warn" }' in ask.group(0)
    assert ".dialog-text p.is-warn { color: var(--warn); font-weight: 600; }" in css
    assert "await confirmFreeSpace(plan, compact, state.disk)" in app
    assert "Une ancienne version réinstallée devra tout recalculer." in i18n
    assert "An older version reinstalled will have to calculate everything again." in i18n
    script = """
    const before = (await call("GET", "/api/disk")).ok;
    const kept = (await call("POST", "/api/clean", {images: true, apart: true})).ok;
    const freed = (await call("POST", "/api/clean", {compact: true})).ok;
    const after = (await call("GET", "/api/disk")).ok;
    process.stdout.write(JSON.stringify({before, kept, freed, after}));
    """
    got = _node_mock(script)
    assert got["before"]["twice_bytes"] > 0 and got["before"]["compacted"] is False
    assert got["kept"]["twice_freed_bytes"] == 0 and got["kept"]["compacted"] is False
    assert got["freed"]["twice_freed_bytes"] == got["before"]["twice_bytes"]
    assert got["freed"]["compacted"] is True
    assert got["after"]["twice_bytes"] == 0 and got["after"]["compacted"] is True


def test_free_space_says_what_each_box_changes_in_words_chosen_one_by_one() -> None:
    """The panel was read box by box with the owner, who understood none of it (2026-10-24):
    where everything is, said once under the title; what was downloaded first, what was calculated
    after, since the later boxes speak of the images; each box with its size on its right and what
    it changes under it; no "cache", which nobody could place; the button says how much goes, and
    the confirmation lists it in the same words."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    ids = ("disk-where", "disk-list", "disk-shared", "disk-images", "disk-relief", "disk-apart",
           "disk-compact", "disk-filed", "disk-free")  # fmt: skip
    places = [html.index(f'id="{i}"') for i in ids]
    assert places == sorted(places)
    for box in ("images", "relief", "apart", "compact", "filed"):
        assert f'id="disk-{box}-size"' in html, box
    assert 'data-i18n="disk.where_note"' in html
    tables = _i18n_tables()
    for lang in ("fr", "en"):
        words = {k: v for k, v in tables[lang].items() if k.startswith("disk.")}
        assert not [k for k, v in words.items() if "cache" in v.lower()], lang
        assert set(words) == {k for k in tables["en"] if k.startswith("disk.")}
    assert tables["fr"]["disk.where_note"] == (
        "Ce qui est supprimé ici se trouve dans ce dossier. Vos tuiles ne sont jamais supprimées."
    )
    assert tables["fr"]["disk.also_filed"] == (
        "Supprimer ce qui sert à reconstruire les {n} tuiles rangées ailleurs"
    )
    app = (UI / "app.js").read_text(encoding="utf-8")
    body = _function_body(app, "renderDisk")
    assert 't("disk.free_size", { size: fmtFreeBytes(plan.total) })' in body
    # the atelier's tiles alone: the tiles filed elsewhere have their own box (a review)
    assert 'tCount("disk.in_use", Number(d.atelier_tiles ?? d.tiles) || 0)' in body
    assert 't("disk.always")' in body
    assert "fileManager(state.status?.platform)" in body  # the Finder, File Explorer
    ask = _function_body(app, "confirmFreeSpace")
    assert '"disk-confirm-list"' in ask and 't("disk.confirm_line"' in ask
    order = [ask.index(k) for k in ('t("disk.unused")', 't("disk.confirm_images")',
             't("disk.confirm_relief")', '"disk.confirm_apart"', 't("disk.confirm_twice")',
             '"disk.confirm_filed"')]  # fmt: skip
    assert order == sorted(order)  # the panel's order


def test_disk_space_says_it_measures_the_first_time_too() -> None:
    """Opened for the first time, with no figure yet, the tab showed its title and its buttons and
    nothing else for the 2.5 s a cache of 300 tiles took to measure, 9 s on a Windows disk not read
    yet (a campaign, 2026-10-25): it says so in the middle of the panel, with a spinner."""
    html = (UI / "index.html").read_text(encoding="utf-8")
    opening = '<div class="disk-measuring" id="disk-measuring" role="status" hidden>'
    block = re.search(re.escape(opening) + ".*?</div>", html)
    assert block is not None
    assert '<span class="spinner"' in block.group(0)
    assert 'data-i18n="disk.measuring"' in block.group(0)
    body = _function_body((UI / "app.js").read_text(encoding="utf-8"), "renderDisk")
    first = body[body.index("if (away || !d) {") :]
    first = first[: first.index("return;")]
    assert '$("disk-measuring").hidden = away || !state.diskMeasuring;' in first
    assert body.count('$("disk-measuring").hidden = true;') == 1  # figures there: the note says it
    css = (UI / "styles.css").read_text(encoding="utf-8")
    assert re.search(r"\.disk-measuring \{[^}]*justify-content: center", css)


def test_disk_space_counts_waits_and_unticks_as_its_review_asked() -> None:
    """A review of the tab (2026-10-24): the data kept for older versions left out the tiles filed
    outside, though compacting alone trims theirs too; a box ticked on a compacted folder stayed
    ticked on the next one; the tab showed minutes-old figures with its button free until the new
    measure came; the demo answered unlike the engine."""
    disk = "{unused_bytes: 0, twice_bytes: 5, twice_filed_bytes: 2, filed_tiles: 1, filed_bytes: 7}"
    plans = _node_json(
        "app.js",
        f"[m.freeSpacePlan({disk}, false, false, false, false, true),"
        f" m.freeSpacePlan({disk}, false, false, true, false, true)]",
    )
    assert [p["twice"] for p in plans] == [5, 3]  # their share goes with their own box
    assert [p["total"] for p in plans] == [5, 10]
    app = (UI / "app.js").read_text(encoding="utf-8")
    body = _function_body(app, "renderDisk")
    assert 'const shownDone = box.getAttribute("aria-disabled") === "true";' in body
    assert "else if (!compact || shownDone) box.checked = false;" in body
    assert "state.diskMeasuring" in body and 't("disk.measuring")' in body
    load = _function_body(app, "loadDisk")
    assert load.index("state.diskMeasuring = true;") < load.index('api("GET", "/api/disk")')
    assert "renderDisk(); // the last figures at once" in load
    tables = _i18n_tables()
    assert tables["fr"]["disk.measuring"] == "Mesure en cours…"
    got = _node_mock('process.stdout.write(JSON.stringify((await call("GET", "/api/disk")).ok));')
    store = got["store_bytes"] - got["shared_bytes"]
    assert store > got["unused_bytes"] + got["apart_bytes"] + got["twice_bytes"]  # data in use > 0
    assert "twice_filed_bytes" in got and "filed_apart_bytes" in got
    assert got["atelier_tiles"] == got["tiles"] - got["filed_tiles"]


def test_disk_space_after_the_campaign_says_what_it_could_not_measure_and_what_it_offers() -> None:
    """The hybrid campaign of the tab (2026-10-24): a cache a newer version made left it blank; its
    disk unplugged, its lines read "your 24 tiles 0 MB"; boxes of 0 MB stood on an empty folder;
    the help of one tile spoke of "these tiles"; the compacted box's tick read unticked once
    disabled; the folded note said how much larger the store looks, not the data folder."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    assert html.index('id="disk-list"') < html.index('id="disk-measure-error"')
    for box in ("images", "relief"):
        assert f'<div id="disk-{box}-choice">' in html
    for point in ("apart-ok", "apart-same", "filed-ok", "filed-dl"):
        assert f'id="disk-{point}"' in html, point
    app = (UI / "app.js").read_text(encoding="utf-8")
    load = _function_body(app, "loadDisk")
    assert "const status = loadStatus();" in load and "await status;" in load
    assert "state.diskError = found?.code ? found : null;" in load
    boot = _function_body(app, "boot")
    assert 'window.addEventListener("focus", recheckStatus);' in boot
    assert "if (disk && state.status?.data_dir?.present !== was) loadDisk();" in boot
    # the yellow banner, on any screen, is read again too: a disk plugged back left it showing
    # (a campaign, 2026-10-25)
    assert "if (!disk && !failedChecks().length) return;" in boot
    body = _function_body(app, "renderDisk")
    assert "if (!d && state.diskError) failed.append(errorCard(state.diskError));" in body
    assert "const away = data?.present === false;" in body
    assert body.index("if (away || !d) {") < body.index("list.append(")
    assert '$("disk-images-choice").hidden = pictures <= 0;' in body
    assert '$("disk-relief-choice").hidden = heights <= 0;' in body
    assert 'apartTiles === 1 ? t("disk.apart_ok_one") : t("disk.apart_ok")' in body
    assert 'apartTiles === 1 ? t("disk.apart_same_one") : t("disk.apart_same")' in body
    assert 'filedTiles === 1 ? t("disk.filed_ok_one") : t("disk.filed_ok")' in body
    assert 'filedTiles === 1 ? t("disk.filed_dl_one") : t("disk.filed_dl")' in body
    assert "Number(d.finder_extra_bytes ?? d.shared_bytes)" in body
    tables = _i18n_tables()
    for lang in ("fr", "en"):
        for key in ("disk.apart_ok_one", "disk.apart_same_one", "disk.filed_ok_one",
                    "disk.filed_dl_one",
                    "plan.built_change_where"):  # fmt: skip
            assert tables[lang].get(key), (lang, key)
    assert "le compte plusieurs fois" in tables["fr"]["disk.shared_note"]
    assert "counts it several times" in tables["en"]["disk.shared_note"]
    # no "cache" left in what the page says of a tile, its images or the atelier
    said = ("works.dec_cached", "works.act_images_cache", "library.size_help",
            "library.delete_cache", "library.deleted_cache_later", "library.file_kept")  # fmt: skip
    for lang in ("fr", "en"):
        for key in said:
            assert "cache" not in tables[lang][key].lower(), (lang, key)
    got = _node_mock('process.stdout.write(JSON.stringify((await call("GET", "/api/disk")).ok));')
    assert got["finder_extra_bytes"] > got["shared_bytes"]
    refused = _node_mock(
        'process.stdout.write(JSON.stringify(await call("GET", "/api/disk")));', fail="store_newer"
    )
    assert refused == {"status": 409, "code": "SYS_STORE_NEWER"}


def test_each_disk_space_box_lists_its_cases_as_points_in_one_order() -> None:
    """In one paragraph per box, "if you rebuild a tile, its photos will be downloaded again" read
    as always, where a tile rebuilt the same downloads nothing (the Shadow campaign, 2026-10-24):
    each box says what it is, then its points in one order with their signs, what does not
    change, what costs nothing, what is downloaded again and when, the warning; every case
    checked against the code (the owner: "mets tous les cas possibles en étant clair"). Then
    "ça fait beaucoup de texte": three points at most in sight, the rarer cases folded under
    "See all the cases", its chevron in the signs' column (the owner, 2026-10-24)."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    order = {"pt-ok": 0, "pt-same": 1, "pt-dl": 2, "pt-warn": 3}
    for box in ("images", "relief", "apart", "compact", "filed"):
        block = re.search(rf'<div id="disk-{box}-choice"[^>]*>.*?\n {{8}}</div>', html, re.S)
        assert block is not None, box
        lists = re.findall(r'<ul class="help disk-points">(.*?)</ul>', block.group(0), re.S)
        assert lists, box
        for i, listed in enumerate(lists):
            points = re.findall(r'<li class="(pt-[a-z]+)', listed)
            assert points and (i or points[0] == "pt-ok"), box  # what does not change first
            assert [order[p] for p in points] == sorted(order[p] for p in points), box
        shown = re.findall(r'<li class="pt-', block.group(0).split("<details")[0])
        assert len(shown) <= 3, box  # three points at most in sight
        if box in ("images", "relief"):  # their rarer cases folded under "See all the cases"
            assert '<details class="disk-more">' in block.group(0), box
            assert '<summary data-i18n="disk.all_cases">' in block.group(0), box
    css = (UI / "styles.css").read_text(encoding="utf-8")
    for sign, point in (("✓", "pt-ok"), ("↻", "pt-same"), ("↓", "pt-dl"), ("⚠", "pt-warn")):
        assert f'.disk-points > .{point}::before {{ content: "{sign}";' in css, point
    tables = _i18n_tables()
    fr, en = tables["fr"], tables["en"]
    keys = re.findall(r'data-i18n="(disk\.[a-z_]+)"', html)
    for key in keys:
        assert fr.get(key) and en.get(key), key
    # the cases the code has: the same tile reuses its textures and its relief; other colours, a
    # tile deleted, another terrain and an update make the textures again; a level or source
    # other needs new photos anyway; the relief only for its own settings
    same = "Reconstruire une tuile sans rien changer ne retélécharge rien."
    assert fr["disk.images_same"] == same
    cases = (
        "disk.images_dl", "disk.images_other", "disk.images_dl_terrain", "disk.images_dl_update",
        "disk.images_provider", "disk.images_map", "disk.relief_dl_settings",
        "disk.relief_dl_deleted", "disk.relief_dl_update",
    )  # fmt: skip
    for key in cases:
        assert key in keys, key
    assert "couleurs" in fr["disk.images_dl"] and "supprimée" in fr["disk.images_dl"]
    assert "même autrement" in fr["disk.relief_same"]
    assert "de toute façon" in fr["disk.images_other"]
    # any terrain change downloads a tile's deleted photos again, inland too: "by the sea… the
    # coastline's photos" was wrong (475 MB for a Swiss tile whose relief alone changed, a
    # campaign, 2026-10-25)
    assert "relief" in fr["disk.images_dl_terrain"] and "routes" in fr["disk.images_dl_terrain"]
    assert "mer" not in fr["disk.images_dl_terrain"] and "sea" not in en["disk.images_dl_terrain"]
    assert '.disk-more > summary::before { content: "▶";' in css
    assert ".disk-choices .disk-more { margin: 6px 0 0 22px;" in css
    # each point a sentence of its own, what you do then what follows: a sentence ending on a
    # colon over a list of cases read as nothing (the owner, 2026-10-24)
    assert "<ul>" not in html.split('id="disk-images-choice"')[1].split('class="disk-actions"')[0]
    for key in keys:
        if key not in ("disk.images_what", "disk.relief_what", "disk.all_cases"):
            assert not fr[key].endswith(" :") and not en[key].endswith(":"), key
    for gone in ("disk.images_help", "disk.relief_help", "disk.apart_check_help",
                 "disk.filed_check_help", "disk.compact_help"):  # fmt: skip
        assert gone not in fr and gone not in en, gone
    assert not fr["disk.compact_warn"].startswith("⚠")  # the point's sign says it


def test_the_zone_help_follows_a_language_switch() -> None:
    """The help under the zone buttons was written once, at the map's start: after a switch from
    English to French it stayed in English under French buttons (a campaign, 2026-10-25). The
    map's redraw for a new language writes it again."""
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    body = re.search(r"\n  function rerender\(\) \{.*?\n  \}\n", map_js, re.S)
    assert body is not None and "renderWhichShape();" in body.group(0)
    assert "planMap?.rerender();" in (UI / "app.js").read_text(encoding="utf-8")


def test_a_zone_whose_level_changes_goes_to_its_place() -> None:
    """A user drew zones at ZL19, ZL18 and another, then set the last one to ZL15: it stayed above
    the ZL18 one and hid it. A changed level now moves the zone where a new zone of that level
    goes (sharpest first), and a zone less sharp than the tiles says it will look blurrier."""
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    body = re.search(r"\n  function placeByZl\(z\) \{.*?\n  \}\n", map_js, re.S)
    assert body is not None and "insertIndexForZl(zs.zones, z.zl)" in body.group(0)
    change = map_js.index('detail.addEventListener("change"')
    assert map_js.index("placeByZl(z);", change) < map_js.index("changed();", change)
    assert 't("zones.below_tiles"' in map_js
    order = _node_json(
        "geo.js",
        "(() => { const zones = [{id: 'a', zl: 19}, {id: 'b', zl: 18}, {id: 'c', zl: 17}];"
        " const place = (z) => zones.splice(m.insertIndexForZl(zones, z.zl), 0, z);"
        " const c = zones.pop(); c.zl = 15; place(c);"
        " const b = zones.splice(1, 1)[0]; b.zl = 15; place(b);"
        " return zones.map((z) => z.id); })()",
    )
    assert order == ["a", "b", "c"]  # same level: the zone changed last goes first


def test_the_trash_deletes_the_zones_in_the_list_after_asking() -> None:
    """A user deleting a dozen zones row by row asked for a trash that deletes them all: shown above
    the list when it has rows, it asks first, then deletes the zones of all its pages. Those of
    other tiles, which the list leaves out, stay."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    head_re = r'<div class="zone-list-head" id="zone-list-head" hidden>.*?\n {10}</div>'
    head = re.search(head_re, html, re.S)
    assert head is not None
    assert 'id="zones-clear"' in head.group(0) and 'data-i18n="zones.clear"' in head.group(0)
    assert html.index('id="zone-list-head"') < html.index('id="zone-list"')
    dialog = re.search(r'<dialog id="zones-clear-confirm".*?</dialog>', html, re.S)
    assert dialog is not None
    assert 'value="keep" autofocus' in dialog.group(0) and 'value="clear"' in dialog.group(0)

    map_js = (UI / "map.js").read_text(encoding="utf-8")
    body = re.search(r"\n  async function removeAllZones\(\) \{.*?\n  \}\n", map_js, re.S)
    assert body is not None
    code = body.group(0)
    assert "zs.zones.length - shown" in code  # the dialog says how many stay
    assert code.index("await confirmRemoveAll(") < code.index("const gone = new Set(listed()")
    steps = (
        "!gone.has(z.id)",
        "zs.marks.delete(id)",
        "if (gone.has(zs.selected)) zs.selected = null;",
        "changed();",
        't("zones.cleared", { n: fmtInt(gone.size) })',
    )
    for step in steps:
        assert step in code, step
    assert "zs.zones.splice(0);" not in code  # never every zone at once any more
    assert 'dialog.returnValue === "clear"' in map_js
    assert 't("zones.clear_others", { n: fmtInt(others) })' in map_js
    assert '$("zone-list-head").hidden = !zs.loaded || shown === 0;' in map_js
    assert '$("zones-clear")?.addEventListener("click", removeAllZones);' in map_js
    for lang in ("en", "fr"):
        texts = _node_json(
            "i18n.js",
            f'(globalThis.document = {{documentElement: {{}}}}, m.setLanguage("{lang}"),'
            ' ["zones.clear", "zones.clear_title", "zones.clear_others",'
            ' "zones.clear_confirm"].map((k) => m.t(k, {n: 3})))',
        )
        assert all(texts) and not any("toutes" in s or " all" in s for s in texts), texts


def test_a_long_zone_list_comes_a_page_at_a_time() -> None:
    """Every row of a list of thousands would freeze the page: it shows a hundred, and two arrows
    turn to the others."""
    got = _node_json(
        "geo.js",
        "[[0, 0], [100, 0], [101, 0], [101, 1], [101, 7], [250, -1]]"
        ".map(([count, page]) => m.pageRows(count, page))",
    )
    assert [(p["page"], p["last"], p["from"], p["to"]) for p in got] == [
        (0, 0, 0, 0),
        (0, 0, 0, 100),
        (0, 1, 0, 100),
        (1, 1, 100, 101),
        (1, 1, 100, 101),  # the last page went with its zones
        (0, 2, 0, 100),
    ]
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    pages = re.search(r'<p [^>]*id="zones-pages".*?</p>', html, re.S)
    assert pages is not None and " hidden" in pages.group(0).split(">", 1)[0]
    for name in ("prev", "next"):
        assert f'id="zones-pages-{name}"' in pages.group(0)
        assert f'data-i18n-aria-label="zones.pages_{name}"' in pages.group(0)
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    assert '$("zones-pages").hidden = !zs.loaded || last === 0;' in map_js


def test_the_zone_list_shows_the_zones_of_the_chosen_tiles() -> None:
    """A helicopter pilot with a zone per landing site went through all of them to reach the few of
    one square (X-Plane.Org, 2026-09-22): step 2 lists the zones touching a chosen tile, the
    selected one and those with a problem to fix; a line under the list names the others and shows
    them. The order is the list's, which decides overlaps, and the arrows move a zone among the
    rows shown, over those left out."""
    got = _node_json(
        "geo.js",
        """(() => {
          const sq = (lon, lat) =>
            [[lon + 0.1, lat + 0.1], [lon + 0.3, lat + 0.1], [lon + 0.3, lat + 0.3]];
          const zones = [
            {id: "a", zl: 19, polygon: sq(6, 46)},
            {id: "b", zl: 18, polygon: sq(8, 47)},
            {id: "c", zl: 17, polygon: sq(6, 46)},
            {id: "d", zl: 17, polygon: [[5.9, 45.9], [6.1, 45.9], [6.1, 46.1]]},
          ];
          const ids = (list) => list && list.map((z) => z.id);
          const shown = m.listedZones(zones, ["+46+006"]);
          return {
            shown: ids(shown),
            none: ids(m.listedZones(zones, [])),
            all: ids(m.listedZones(zones, ["+46+006"], {all: true})),
            kept: ids(m.listedZones(zones, ["+46+006"], {keep: (z) => z.id === "b"})),
            other: ids(m.listedZones(zones, ["+47+008"])),
            up: ids(m.movedInList(zones, shown, "c", -1)),
            down: ids(m.movedInList(zones, shown, "a", 1)),
            swap: ids(m.movedInList(zones, zones, "c", -1)),
            top: m.movedInList(zones, shown, "a", -1),
            bottom: m.movedInList(zones, shown, "d", 1),
          };
        })()""",
    )
    assert got["shown"] == ["a", "c", "d"]  # b is in +47+008; d spans four tiles, +46+006 too
    assert got["none"] == got["all"] == ["a", "b", "c", "d"]  # no tile chosen, or all asked for
    assert got["kept"] == ["a", "b", "c", "d"]  # the selected zone is listed wherever it is
    assert got["other"] == ["b"]
    assert got["up"] == ["c", "a", "b", "d"]  # c passes a, the row above, and b on the way
    assert got["down"] == ["b", "c", "a", "d"]  # a passes c, and b on the way: only a moves
    assert got["swap"] == ["a", "c", "b", "d"]  # everything shown: the swap it always was
    assert got["top"] is None and got["bottom"] is None

    map_js = (UI / "map.js").read_text(encoding="utf-8")
    render = re.search(r"\n  function renderList\(\) \{.*?\n  \}\n", map_js, re.S)
    assert render is not None and "const rows = listed();" in render.group(0)
    assert "rows.slice(from, to).forEach(" in render.group(0), "one page of rows is built"
    assert "renderListHead();" in render.group(0)
    listed = re.search(r"\n  function listed\(.*?\n  \}\n", map_js, re.S)
    assert listed is not None
    assert "z.id === zs.selected || zs.marks.has(z.id) || z.polygon.length < 3" in listed.group(0)
    move = re.search(r"\n  function moveZone\(id, delta\) \{.*?\n  \}\n", map_js, re.S)
    assert move is not None and "movedInList(zs.zones, listed(), id, delta)" in move.group(0)
    assert "index === count - 1" in map_js  # the last row shown, not the last zone
    # a zone of another tile clicked on the map joins the list, and leaves it once deselected
    relist = "if (away || (!next && [before, ...shown].some((id) => !rows.has(id)))) renderList();"
    assert "const away = Boolean(next) && !shown.includes(next);" in map_js and relist in map_js
    assert "if (away) turnTo(next);" in map_js, "the list turns to the page of that zone"
    assert 'if (moved || (next && source === "map")) {' in map_js, "clicked again, it comes back"
    assert "zs.scrollTo = id;" in _function_body(map_js, "turnTo")
    drawn = render.group(0)
    assert drawn.index("restoreFocus(list, saved);") < drawn.index("list.scrollTop = top;")
    assert "scrollItemIntoView(zs.scrollTo);" in drawn, "the zone in hand stays in view"
    add = map_js[map_js.index('        onclick: () => {\n          select(z.id, "list");') :]
    assert "ctx.chooseTiles(touched);" in add[:200], "the row stays in the list and its page"
    toggle = map_js.index('$("zones-others-toggle")?.addEventListener("click"')
    assert map_js.index("zs.showAll = !zs.showAll;", toggle) < map_js.index("renderList();", toggle)

    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    at = [html.index(f'id="{name}"') for name in ("zone-list", "zones-others", "zones-help")]
    assert at == sorted(at)  # under the list, above the shortcuts
    for lang, words in (
        ("en", "outside the selected tiles"),
        ("fr", "hors des tuiles sélectionnées"),
    ):
        texts = _node_json(
            "i18n.js",
            f'(globalThis.document = {{documentElement: {{}}}}, m.setLanguage("{lang}"),'
            ' [m.t("zones.others", {n: 12}), m.t("zones.others_show"),'
            ' m.t("zones.others_hide")])',
        )
        assert "12" in texts[0] and words in texts[0] and texts[1] and words in texts[2], texts


def test_the_job_list_empties_after_asking() -> None:
    """A user asked to empty the Works list: a trash beside its title, shown when a finished job is
    listed, asks first, then POST /api/jobs/clear; a running job stays, and the job shown leaves
    the screen when it was cleared. The mock clears like the engine."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    head = re.search(r'<div class="jobs-head">.*?\n {8}</div>', html, re.S)
    assert head is not None and 'id="jobs-clear"' in head.group(0)
    assert html.index('id="jobs-clear"') < html.index('id="job-list"')
    dialog = re.search(r'<dialog id="jobs-clear-confirm".*?</dialog>', html, re.S)
    assert dialog is not None
    assert 'value="keep" autofocus' in dialog.group(0) and 'value="clear"' in dialog.group(0)

    app_js = (UI / "app.js").read_text(encoding="utf-8")
    code = _function_body(app_js, "clearJobs")
    assert code.index("await confirmClearJobs(") < code.index('api("POST", "/api/jobs/clear")')
    assert code.index('api("POST", "/api/jobs/clear")') < code.index("await refreshJobList();")
    assert "await followJobGone();" in code and 't("works.cleared"' in code
    gone = _function_body(app_js, "followJobGone")
    assert "forgetShownJob();" in gone and "watchJob(next.id)" in gone
    listing = _function_body(app_js, "renderJobList")
    assert "!state.jobs.some((j) => !jobActive(j))" in listing
    assert '$("jobs-clear").addEventListener("click", clearJobs);' in app_js

    script = """
    const request = {tiles: ["+46+006"], provider: "BI", zoom_level: 16};
    const run = (await call("POST", "/api/jobs", request)).ok;
    const before = (await call("GET", "/api/jobs")).ok.map((j) => [j.id, j.status]);
    const cleared = (await call("POST", "/api/jobs/clear")).ok;
    const after = (await call("GET", "/api/jobs")).ok.map((j) => j.id);
    const gone = await call("GET", "/api/jobs/20260912-174000-7a3c");
    const out = JSON.stringify({run: run.job_id, before, cleared, after, gone});
    process.stdout.write(out, () => process.exit(0));  // the running mock job keeps node alive
    """
    got = _node_mock(script)
    assert ["20260912-174000-7a3c", "failed"] in got["before"] and len(got["before"]) == 2
    assert got["cleared"] == {"removed": ["20260912-174000-7a3c"]}
    assert got["after"] == [got["run"]]  # the running job stays
    assert got["gone"]["status"] == 404


def test_works_finds_a_tile_among_the_jobs() -> None:
    """A user asked to find a tile in Works, among many jobs or the 33 of a flight plan
    (2026-09-26): a field like Settings' keeps the jobs holding a tile that matches, the tiles
    found first in each row, and in the job shown the rows of those tiles; the job's own numbers
    stay whole. The list and the removal of a job count on the same jobs shown."""
    got = _node_json(
        "app.js",
        """[m.tileMatches("+49+011", "+49"), m.tileMatches("+49+011", "49+011"),
          m.tileMatches("+49+011", " +49+01 "), m.tileMatches("+47+011", "+49"),
          m.tileMatches("+49+011", ""), m.tileMatches("+49+011", null)]""",
    )
    assert got == [True, True, True, False, True, True]

    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    assert html.index('<div class="jobs-head">') < html.index('id="works-search"')
    assert html.index('id="works-search"') < html.index('id="job-list"')
    assert 'data-i18n-placeholder="works.search_ph" data-i18n-aria-label="works.search"' in html
    assert 'id="works-search-note" aria-live="polite" hidden' in html
    css = (UI / "styles.css").read_text(encoding="utf-8")
    assert ".settings-search-input, .works-search-input, .library-search-input {" in css

    app_js = (UI / "app.js").read_text(encoding="utf-8")
    field = app_js[app_js.index('$("works-search").addEventListener("input"') :]
    field = field[: field.index("});") + 3]
    assert "state.worksSearch = e.target.value;" in field and "renderJobList();" in field
    assert "if (state.job) renderJob();" in field
    listing = _function_body(app_js, "renderJobList")
    assert "const listed = listedJobs();" in listing and "for (const j of listed) {" in listing
    assert "[...found, ...all.filter((name) => !found.includes(name))]" in listing
    assert 't("works.search_found"' in listing and 't("works.search_none")' in listing
    rows = _function_body(app_js, "updateTileRows")
    assert "const keep = tileMatches(name, query);" in rows and "row.hidden = !keep" in rows
    assert "v.rowsNote.hidden = !(query.trim() && tiles.length && !kept);" in rows
    forget = _function_body(app_js, "forgetJob")
    assert "const was = listedJobs().findIndex((x) => x.id === j.id);" in forget
    i18n = (UI / "i18n.js").read_text(encoding="utf-8")
    for key in (
        "works.search",
        "works.search_ph",
        "works.search_found",
        "works.search_none",
        "works.search_rows_none",
    ):
        assert i18n.count(f'"{key}":') == 2, key  # French and English


def test_a_count_of_one_reads_right_in_french() -> None:
    """ "1 lots sur 6." is what the French note first said for one job found, which is what a
    search mostly finds: the noun comes after the total, as in Settings' note (review of
    2026-09-26)."""
    i18n = (UI / "i18n.js").read_text(encoding="utf-8")
    for key, noun in (
        ("works.search_found", "lots"),
        ("library.search_found", "tuiles"),
        ("settings.search_found", "réglages"),
    ):
        assert f'"{key}": "{{n}} sur {{total}} {noun}.",' in i18n, key


def test_the_library_finds_and_sorts_its_tiles() -> None:
    """A user asked for Works' search in the Library too, and for sorts (2026-09-26): the same
    field keeps the tiles whose name has what is typed, and each header sorts its column, first
    in its most useful order (tiles south to north, imagery by name then level, the tiles in
    X-Plane, the largest and OrthoStudio XP's own first), again the other way round; ties keep
    the tile order. The sort stays from one visit to the next (kept.js)."""
    rows = [
        {
            "tile": "+49+011",
            "provider": "BI",
            "zl": 16,
            "installed": True,
            "size_bytes": 5,
            "built_by": "osxp",
        },
        {
            "tile": "+47+011",
            "provider": "Arc",
            "zl": 17,
            "installed": False,
            "size_bytes": 9,
            "built_by": "osxp",
        },
        {
            "tile": "-12+045",
            "provider": "BI",
            "zl": 14,
            "installed": True,
            "size_bytes": None,
            "built_by": "ortho4xp",
        },
        {
            "tile": "+49+008",
            "provider": "BI",
            "zl": 16,
            "installed": False,
            "size_bytes": 7,
            "built_by": "osxp",
        },
    ]
    got = _node_json(
        "app.js",
        f"""(() => {{
          const rows = {json.dumps(rows)};
          const order = (key, dir) =>
            m.sortLibrary(rows, {{key, dir}}).map((e) => e.tile);
          return {{tile: order("tile", 1), tileBack: order("tile", -1),
                   imagery: order("imagery", 1), xplane: order("xplane", 1),
                   size: order("size", 1), sizeBack: order("size", -1), built: order("built", 1),
                   unknown: order("what", 1), rows: rows.map((e) => e.tile)}};
        }})()""",
    )
    assert got["tile"] == ["-12+045", "+47+011", "+49+008", "+49+011"]
    assert got["tileBack"] == ["+49+011", "+49+008", "+47+011", "-12+045"]
    assert got["imagery"] == [
        "+47+011",
        "-12+045",
        "+49+008",
        "+49+011",
    ]  # Arc, then BI at ZL14, 16, 16: the codes the column shows, not the sources' names
    assert got["xplane"] == ["-12+045", "+49+011", "+47+011", "+49+008"]  # in X-Plane first
    assert got["size"] == ["+47+011", "+49+008", "+49+011", "-12+045"]  # largest first, none last
    assert got["sizeBack"] == ["-12+045", "+49+011", "+49+008", "+47+011"]
    assert got["built"] == ["+47+011", "+49+008", "+49+011", "-12+045"]  # OrthoStudio XP's first
    assert got["unknown"] == got["tile"] and got["rows"][0] == "+49+011"  # the rows stay as given

    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    assert html.index('id="library-search"') < html.index('id="library-table"')
    assert 'data-i18n-placeholder="library.search_ph" data-i18n-aria-label="library.search"' in html
    for key in ("tile", "imagery", "xplane", "size", "built"):
        assert f'data-sort="{key}"' in html, key
    assert html.count('class="th-sort"') == 5
    css = (UI / "styles.css").read_text(encoding="utf-8")
    assert 'th[aria-sort="ascending"] .th-sort::after' in css
    assert ".settings-search-input, .works-search-input, .library-search-input {" in css

    app_js = (UI / "app.js").read_text(encoding="utf-8")
    body = _function_body(app_js, "renderLibrary")
    assert "const shown = sortLibrary(view.rows, sort);" in body
    view = _function_body(app_js, "libraryView")
    assert (
        "tiles.filter((e) => inFolder(e) && tileMatches(e.tile, q) && (!shown || shown.test(e)));"
        in view
    )
    assert 't("library.search_found"' in view and 't("library.search_none")' in view
    assert "pageKeep(LIBRARY_SORT_KEY, JSON.stringify(state.librarySort));" in app_js
    assert (
        "state.librarySort = now.key === key ? { key, dir: -now.dir } : { key, dir: 1 };" in app_js
    )
    i18n = (UI / "i18n.js").read_text(encoding="utf-8")
    for key in (
        "library.search",
        "library.search_ph",
        "library.search_found",
        "library.search_none",
        "library.sort_help",
    ):
        assert i18n.count(f'"{key}":') == 2, key


def test_one_finished_build_can_leave_the_list_alone() -> None:
    """A user asked to remove a finished build from the Works list without emptying it (2026-09-24):
    a bin on the row, only on a row that has finished, DELETE /api/jobs/{id}. Its progress and its
    journal go with it, the tiles it built stay, and the keyboard is left on the row that takes its
    place. A build running or waiting has no bin, and the engine refuses it anyway (409).
    """
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    listing = _function_body(app_js, "renderJobList")
    assert "if (!jobActive(j)) row.append(forgetButton(j, all));" in listing, "finished rows only"
    code = _function_body(app_js, "forgetJob")
    assert code.index('api("DELETE", `/api/jobs/${encodeURIComponent(j.id)}`)') < code.index(
        "await refreshJobList();"
    )
    assert "state.jobsClearing" in code and ".focus({ preventScroll: true })" in code
    # the row that takes the gone one's place, the next one down or else the one above, is the one
    # shown when the gone one was (a user expected the next job, not an empty screen, 2026-09-25)
    # and the one the keyboard lands on; a removal refused moves nothing
    assert "const at = Math.min(was, listed.length - 1);" in code  # the rows shown, search or not
    assert "if (gone && state.jobId === j.id) {" in code
    assert code.index("await watchJob(next.id);") < code.index("forgetShownJob();")
    assert 'const row = at >= 0 ? $("job-list").children[at] : null;' in code

    # a cross astride the row's corner, not a bin beside the row nor a cross inside the corner: the
    # bin took the row's width, the inner cross pushed the status pill left (a user, 2026-09-25)
    cross = _function_body(app_js, "forgetButton")
    assert 'class: "job-forget"' in cross and '"\\u00d7"' in cross and "TRASH_PATH" not in app_js
    css = (UI / "styles.css").read_text(encoding="utf-8")
    rule = css[css.index(".job-forget {") : css.index("}", css.index(".job-forget {"))]
    assert "position: absolute; top: -6px; right: -6px; width: 16px; height: 16px;" in rule
    assert ".job-list li { position: relative; }" in css
    # nothing reserved inside the row for it, and more room around what the row says
    item = css[css.index(".job-item {") : css.index("}", css.index(".job-item {"))]
    assert "padding: 10px 12px;" in item
    # the list leaves the badge room above every row, the first one included
    assert "padding: 6px 0 0; display: flex; flex-direction: column; gap: 8px;" in css
    # the trash above the list is untouched
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    assert 'class="btn btn-icon btn-danger btn-trash" id="jobs-clear"' in html

    # the bin says what goes, and both languages have the words
    tables = _i18n_tables()
    for lang in ("fr", "en"):
        assert "works.forget" in tables[lang] and "works.forget_one" in tables[lang]

    script = """
    const request = {tiles: ["+46+006"], provider: "BI", zoom_level: 16};
    const run = (await call("POST", "/api/jobs", request)).ok;
    const live = await call("DELETE", "/api/jobs/" + run.job_id);
    const past = await call("DELETE", "/api/jobs/20260912-174000-7a3c");
    const left = (await call("GET", "/api/jobs")).ok.map((j) => j.id);
    const again = await call("DELETE", "/api/jobs/20260912-174000-7a3c");
    const out = JSON.stringify({run: run.job_id, live, past, left, again});
    process.stdout.write(out, () => process.exit(0));  // the running mock job keeps node alive
    """
    got = _node_mock(script)
    assert got["live"]["status"] == 409, "a build under way is refused"
    assert got["live"]["code"] == "SYS_BUSY"
    assert got["past"]["ok"] == {"job_id": "20260912-174000-7a3c", "removed": True}
    assert got["left"] == [got["run"]], "the running build stays, and only it"
    assert got["again"]["status"] == 404, "gone is gone"


def test_the_step_1_trash_unselects_every_tile_at_once() -> None:
    """The trash of the Plan's step 1 removes every selected tile: beside the step's title, shown
    when tiles are selected, it empties the selection without asking (nothing
    on the disk changes, and the selection is not saved), drops the estimate and says how many
    tiles it unselected."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    row = re.search(r'<div class="plan-step-head">.*?\n {10}</div>', html, re.S)
    assert row is not None and 'id="step1-title"' in row.group(0)
    assert re.search(r'<button [^>]*id="tiles-clear"[^>]* hidden>', row.group(0))
    assert 'data-i18n="plan.tiles_clear"' in row.group(0)
    ids = ("tiles-clear", "tile-chips", "tile-count", "selection-size")
    places = [html.index(f'id="{name}"') for name in ids]
    assert places == sorted(places)
    assert '<section class="plan-step" id="tiles-panel" tabindex="-1"' in html

    app_js = (UI / "app.js").read_text(encoding="utf-8")
    code = _function_body(app_js, "clearTiles")
    assert "confirm" not in code and "showModal" not in code  # a selection is unselected at once
    assert code.index("state.tiles = [];") < code.index("selectionChanged();")
    for step in (
        "state.byHand.clear();",
        "forgetFlightPlan();",
        '$("tiles-panel").focus(',
        't("plan.tiles_cleared"',
    ):
        assert step in code, step
    changed = _function_body(app_js, "selectionChanged")
    for step in ("renderTiles();", "renderZlOptions();", "planChanged();"):
        assert step in changed, step
    assert '$("tiles-clear").hidden = !state.tiles.length;' in _function_body(app_js, "renderTiles")
    assert '$("tiles-clear").addEventListener("click", clearTiles);' in app_js


MOCK_CALL = """
const api = (method, path, body) => m.mockApi(method, path, body).then(
  (ok) => ({ ok }),
  (err) => ({ status: err.status, error: err.detail?.error ?? null }),
);
const until = async (test) => {
  for (let i = 0; i < 400 && !(await test()); i += 1) await new Promise((r) => setTimeout(r, 25));
};
const body = (tiles) => ({ tiles, provider: "BI", zoom_level: 16, install: false, zones: [] });
"""


def test_a_build_asked_for_during_another_waits_in_the_queue() -> None:
    """A user asked to start builds while one runs: the page asks with ``queue`` and the build
    waits for its turn, as in the engine. The Plan stays for the next ones and step 4 says
    beforehand that it will wait; Works says that a build waits and can take it out of the queue;
    off Works the page follows the build under way; Quit says that the waiting builds are
    cancelled too."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    build = _function_body(app_js, "build")
    assert "{ ...req, install, queue: true }" in build
    waits = build[build.index("if (res.queue_position > 0) {") : build.index("} else {")]
    assert 't("plan.queued"' in waits and "await refreshJobList();" in waits
    assert "showScreen" not in waits
    assert 't("plan.tiles_in_build_refused"' in build and 't("plan.busy_deleting")' in build
    assert 't("step4.queue_note")' in _function_body(app_js, "renderBuildActions")
    assert "/retry`, { queue: true })" in _function_body(app_js, "retryJob")
    view = _function_body(app_js, "updateJobView")
    assert 't("works.queued_note")' in view and 't("works.unqueue")' in view
    assert 't("quit.queued"' in _function_body(app_js, "confirmQuit")
    follow = _function_body(app_js, "followBuildUnderWay")
    assert 'state.screen === "works"' in follow and 'j.status === "running"' in follow
    assert "followBuildUnderWay();" in _function_body(app_js, "jobsChanged")
    assert "jobsChanged();" in _function_body(app_js, "refreshJobList")

    script = """
    const first = (await api("POST", "/api/jobs", { ...body(["+46+006"]), queue: true })).ok;
    const busy = await api("POST", "/api/jobs", body(["+46+007"]));
    const second = (await api("POST", "/api/jobs", { ...body(["+46+007"]), queue: true })).ok;
    const third = (await api("POST", "/api/jobs", { ...body(["+46+008"]), queue: true })).ok;
    const tiles = ["+46+009", "+46+006", "+46+007"];
    const refused = await api("POST", "/api/jobs", { ...body(tiles), queue: true });
    const active = (await api("GET", "/api/status")).ok.active_job;
    const job = async (id) => (await api("GET", `/api/jobs/${id}`)).ok;
    const waiting = await job(second.job_id);
    const unqueued = (await api("POST", `/api/jobs/${third.job_id}/cancel`)).ok;
    await until(async () => (await job(second.job_id)).status === "running");
    const ids = [first, second, third].map((x) => x.job_id);
    const [firstEnd, secondRun, thirdEnd] = await Promise.all(ids.map(job));
    const fourth = (await api("POST", "/api/jobs", { ...body(["+46+006"]), queue: true })).ok;
    const quit = (await api("POST", "/api/quit", { force: true })).ok;
    const listed = (await api("GET", "/api/jobs")).ok.map((j) => [j.id, j.status]);
    const out = { first, busy: busy.error.code, second, third, active, unqueued, fourth, quit,
      listed, refused: [refused.status, refused.error.code, refused.error.context],
      waiting: [waiting.status, waiting.started_at],
      firstEnd: [firstEnd.status, firstEnd.finished_at],
      secondRun: [secondRun.status, secondRun.started_at],
      thirdEnd: [thirdEnd.status, thirdEnd.started_at] };
    process.stdout.write(JSON.stringify(out), () => process.exit(0));
    """
    got = _node_mock(MOCK_CALL + script, speed=4)  # the first build lasts a few seconds
    first, second = got["first"]["job_id"], got["second"]["job_id"]
    assert got["first"]["queue_position"] == 0 and got["first"]["status"] == "running"
    assert got["busy"] == "SYS_BUSY"  # without queue, as before
    assert got["second"]["status"] == "queued" and got["second"]["queue_position"] == 1
    assert got["third"]["queue_position"] == 2
    assert got["refused"] == [
        409, "SYS_TILE_IN_BUILD", {"tiles": ["+46+006", "+46+007"], "jobs": sorted([first, second])}
    ]  # fmt: skip
    assert got["active"] == first and got["waiting"] == ["queued", None]
    assert got["unqueued"]["cancel_requested"] is True
    # the second started once the first had ended (the mock's clock runs faster: no date to compare)
    assert got["firstEnd"][0] == "done" and got["secondRun"][0] == "running"
    assert got["secondRun"][1] is not None
    assert got["thirdEnd"] == ["cancelled", None]  # taken out of the queue, never started
    assert got["fourth"]["queue_position"] == 1  # +46+006 is free again: its build ended
    fourth = got["fourth"]["job_id"]
    assert got["quit"] == {"stopping": True, "cancelled": second, "queued_cancelled": [fourth]}
    assert dict(got["listed"])[fourth] == "cancelled"


def test_a_tile_in_a_build_cannot_be_chosen_again() -> None:
    """A user asked what a click on a tile being built did: it was chosen again, and with the
    queue it would have been built twice. A tile in a build, under way or waiting, is not chosen
    (a toast says why; the other ways of adding tiles leave it out and say so). In the Library the
    buttons of such a tile wait for the build's end, and deleting waits for the builds to end. The
    mock refuses like the engine."""
    jobs = """[
      {id: "a", status: "running", tiles: ["+46+006", "+46+007"]},
      {id: "b", status: "queued", tiles: ["+46+007", "+46+008"]},
      {id: "c", status: "done", tiles: ["+46+009"]},
      {id: "d", status: "running", tiles: [
        {tile: "+47+006", status: "done", steps: {install: {status: "done", nodes: {n: {}}}}},
        {tile: "+47+007", status: "running", steps: {data: {status: "running", nodes: {n: {}}}}},
        {tile: "+47+008", status: "failed", steps: {data: {status: "failed", nodes: {n: {}}}}},
      ]},
    ]"""
    got = _node_json("app.js", f"[...m.tilesInBuilds({jobs}).entries()]")
    # a summary says nothing of its tiles; a job's state does: the finished +47+006 is free again
    assert got == [["+46+006", "a"], ["+46+007", "a"], ["+46+008", "b"], ["+47+007", "d"],
                   ["+47+008", "d"]]  # fmt: skip

    app_js = (UI / "app.js").read_text(encoding="utf-8")
    toggle = _function_body(app_js, "toggleTile")
    assert toggle.index("tilesInBuilds(activeJobs()).has(name)") < toggle.index("addTiles([name])")
    assert 't("plan.tile_in_build"' in toggle
    add = _function_body(app_js, "addTiles")
    assert "if (building.has(n)) skipped.push(n);" in add
    assert "return { skipped, capped };" in add
    # the cap lived in the mouse sweep alone, so a flight plan added nine hundred squares and the
    # estimate then refused the whole selection (found in review, 2026-09-23)
    assert "state.tiles.length >= MAX_BUILD_TILES" in add, "every way of adding squares is capped"
    chosen = _function_body(app_js, "chooseFlightPlan")
    assert "building: tilesInBuilds(activeJobs())" in chosen and "cap: MAX_BUILD_TILES" in chosen
    for name in ("replaceFlightPlan", "setFlightPlanRadius"):
        body = _function_body(app_js, name)
        assert "sayTilesInBuild(added);" in body, name
    assert "sayTilesInBuild(addTiles(" in _function_body(app_js, "addTilesFromPlace")
    row = _function_body(app_js, "libraryRow")
    # Add, Remove and Find again (a moved tile in a build waits for the build's end as well)
    assert row.count("disabled: busy || inBuild") == 3 and "disabled: busy || building" in row
    assert 't("library.in_build")' in row
    library = _function_body(app_js, "renderLibrary")
    assert '$("library-building").hidden = !activeJobs().length;' in library
    assert "SYS_TILE_IN_BUILD: () =>" in app_js
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    assert re.search(
        r'<p [^>]*id="library-building" data-i18n="library.building_note" hidden>', html
    )

    script = """
    await api("GET", "/api/library");
    const job = (await api("POST", "/api/jobs", body(["+43+005", "+44+005"]))).ok;
    const osxp = await api("POST", "/api/library/+43+005/uninstall", {});
    const ortho4xp = await api("POST", "/api/library/+44+005/uninstall", {});
    const deleted = await api("POST", "/api/library/+43+006/delete", {});
    await api("POST", `/api/jobs/${job.job_id}/cancel`);
    const after = await api("POST", "/api/library/+43+005/uninstall", {});
    const out = { job: job.job_id, osxp: [osxp.status, osxp.error?.code, osxp.error?.context],
      ortho4xp: Boolean(ortho4xp.ok), deleted: [deleted.status, deleted.error?.code],
      after: Boolean(after.ok) };
    process.stdout.write(JSON.stringify(out), () => process.exit(0));
    """
    got = _node_mock(MOCK_CALL + script)
    assert got["osxp"] == [409, "SYS_TILE_IN_BUILD", {"tiles": ["+43+005"], "jobs": [got["job"]]}]
    assert got["ortho4xp"] is True  # the Ortho4XP tile of a square being built stays free
    assert got["deleted"] == [409, "SYS_BUSY"]
    assert got["after"] is True


def test_a_tile_its_build_has_finished_is_free_again() -> None:
    """A user was refused +27+035, built and installed, while the two other tiles of its build
    ran: a tile the running build has finished can be chosen and queued again, in the mock as in
    the engine; one still being built stays refused."""
    script = """
    const job = (await api("POST", "/api/jobs", body(["+46+006", "+46+007"]))).ok;
    const read = async () => (await api("GET", `/api/jobs/${job.job_id}`)).ok;
    await until(async () => {
      const s = await read();
      return s.tiles[0].status === "done" || s.status !== "running";
    });
    const state = await read();
    const again = await api("POST", "/api/jobs", { ...body(["+46+006"]), queue: true });
    const other = await api("POST", "/api/jobs", { ...body(["+46+007"]), queue: true });
    await api("POST", "/api/quit", { force: true });
    const out = { running: state.status, first: state.tiles[0].status, other: other.error?.code,
      again: again.ok ? again.ok.queue_position : again.error?.code };
    process.stdout.write(JSON.stringify(out), () => process.exit(0));
    """
    got = _node_mock(MOCK_CALL + script, speed=2)
    assert got == {"running": "running", "first": "done", "again": 1, "other": "SYS_TILE_IN_BUILD"}


def test_a_page_loaded_again_finds_the_plan_as_it_was() -> None:
    """The tiles chosen by hand, the source and the level, for as long as the window is open; the
    flight plan's own tiles come back with it. Nothing drawn before they are back replaces them."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    keep = app_js[app_js.index('const CHOSEN_KEY = "') : app_js.index("/** What `keepChosen` kept")]
    got = _run_node(
        "const store = {}, select = { value: 'BI' };"
        "globalThis.sessionStorage = { getItem: (k) => store[k] ?? null,"
        " setItem: (k, v) => { store[k] = v; } };"
        "const $ = () => select, planZl = () => 17;"
        "const state = { tiles: ['+43+005', '+44+006'], byHand: new Set(['+44+006']) };"
        f"{keep}{_function_body(app_js, 'chosenKept')}"
        "const out = [chosenKept()]; keepChosen(); out.push(chosenKept());"
        "chosenBack = true; select.value = 'Arc'; keepChosen(); out.push(chosenKept());"
        "select.value = ''; keepChosen(); out.push(chosenKept().provider);"
        "process.stdout.write(JSON.stringify(out));"
    )
    kept = {"tiles": ["+44+006"], "provider": "Arc", "zl": 17}
    assert got == [None, None, kept, "Arc"]  # the source stays when the list did not come
    assert "keepChosen();" in _function_body(app_js, "planChanged")
    boot = _function_body(app_js, "boot")
    drawn = boot.index("renderProviders(kept?.provider")  # the source known before the estimate
    assert boot.index("state.planZl = kept.zl;") < drawn < boot.index("chosenBack = true;")
    assert boot.index("chosenBack = true;") < boot.index("addTiles(kept?.tiles || []);")


def test_the_cost_follows_the_plan_and_build_needs_no_estimate_first() -> None:
    """A user found pressing Estimate before Build tedious, and chose a live estimate: step 3
    works the cost out by itself a moment after each change of the tiles, the source, the level,
    the zones or the settings, dimming the figures of before; an answer older than the last change
    is dropped. Build is there as soon as tiles are chosen, sums the estimate up under its buttons,
    and waits only when the estimate was refused or the disk cannot hold the build, saying why; a
    click during a change waits for its estimate. The top bar and the status bar are pinned."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    changed = _function_body(app_js, "planChanged")
    assert "estimateTimer = setTimeout(estimate, ESTIMATE_DELAY_MS);" in changed
    assert "state.planStale = true;" in changed and "estimateSeq += 1;" in changed
    assert re.search(r"const ESTIMATE_DELAY_MS = \d{3};", app_js)
    estimate = _function_body(app_js, "estimate")
    assert estimate.count("if (seq !== estimateSeq) return;") == 1  # a late answer is dropped
    assert estimate.index('api("POST", "/api/plan", req)') < estimate.index(
        "if (seq !== estimateSeq)"
    )
    assert "persistSettings" not in estimate  # a live estimate saves nothing
    assert "planChanged();" in _function_body(app_js, "selectionChanged")
    for name in ("addTiles", "removeTile", "clearTiles", "deleteFlightPlan", "setFlightPlanLevel"):
        assert "selectionChanged();" in _function_body(app_js, name), name
    # the zones changing re-plans, and redraws the Library, which marks a tile whose square
    # now asks for other colours (2026-09-18)
    assert "onZonesChanged: () => {" in app_js
    assert "planChanged();" in app_js and "renderLibrary();" in app_js
    # the source, step 1's level, and the level of a group of the flight plan (2026-09-22)
    assert app_js.count("planChanged();\n    planMap?.planChanged();") == 1
    assert "selectionChanged();\n    renderTilesBuilt();\n    planMap?.planChanged();" in app_js
    level = _function_body(app_js, "setFlightPlanLevel")
    assert "selectionChanged();" in level and "planMap?.planChanged();" in level
    assert "state.plan = null;" not in "".join(
        _function_body(app_js, n) for n in ("addTiles", "removeTile", "clearTiles", "build")
    )
    actions = _function_body(app_js, "renderBuildActions")
    # a disk that may run short is said, never a reason to refuse (a user, 2026-10-16)
    assert "const blocked = !tiles || refused || Boolean(state.buildStarting);" in actions
    assert '$("build-note").classList.toggle("is-warn", short && !refused);' in actions
    assert "state.buildStarting = true;" in _function_body(app_js, "build")  # never asked twice
    for key in ("step4.need_tiles", "step4.refused", "step4.disk_short", "step4.summary"):
        assert f't("{key}"' in actions, key
    build = _function_body(app_js, "build")
    waits = "await (estimateTimer || !estimateRun ? estimate() : estimateRun);"
    assert build.index(waits) < build.index("if (!state.plan) return;")
    assert "diskVerdict" not in build
    panel = _function_body(app_js, "renderPlanPanel")
    assert 'panel.classList.toggle("is-stale", Boolean(plan) && working);' in panel

    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    assert re.search(
        r'<button [^>]*id="estimate-btn" data-i18n="plan.estimate_again" hidden>', html
    )
    assert '<div id="plan-panel" class="plan-panel">' in html  # no live region re-read each time
    assert 'id="build-note" aria-live="polite"' in html and 'id="build-queue" hidden' in html
    i18n = (UI / "i18n.js").read_text(encoding="utf-8")
    assert "step4.need_estimate" not in i18n and '"plan.estimate":' not in i18n
    css = (UI / "styles.css").read_text(encoding="utf-8")
    topbar = css[css.index(".topbar {") : css.index("}", css.index(".topbar {"))]
    statusbar = css[css.index(".statusbar {") : css.index("}", css.index(".statusbar {"))]
    assert "position: sticky;" in topbar and "top: 0;" in topbar
    assert "position: sticky; bottom: 0;" in statusbar
    assert ".map-col { position: sticky; top: calc(var(--topbar-h) + 16px);" in css
    assert "bottom: var(--statusbar-h);" in css
    # what the page scrolls to stops between the bars, and the bars' own controls are not taken
    # for hidden: a click on the text size at the foot scrolled the page (a user, 2026-10-03)
    assert "scroll-padding" not in css
    assert (
        "main * { scroll-margin-top: calc(var(--topbar-h) + 8px); "
        "scroll-margin-bottom: calc(var(--statusbar-h) + 8px); }"
    ) in css
    assert "trackStatusbarHeight();" in _function_body(app_js, "boot")
    # a minimum height, the one of every control, never a fixed one: a label that wraps stays inside
    assert "min-height: var(--control-h);" in dict(_css_rules(css))[".btn"]
    assert "height: 30px;" not in css


def test_the_sources_are_grouped_by_what_they_cover_bing_and_esri_first() -> None:
    """A user found the sources of several countries mixed in one list, and asked for Bing and
    Esri first: step 1 lists the whole world's (in the engine's order: Bing Maps, Esri), then the
    countries' that cover every tile chosen, the user's own, and the other countries' by country,
    each with its country ("Netherlands · PDOK 2020"); NL, the same imagery as PDOK, is listed
    once. A source that misses a chosen tile says so under the list; the zones' list and the
    Settings question follow the same order."""
    providers = _mock_json("providers")
    script = f"""(() => {{
      const rows = {json.dumps(providers)};
      const codes = (g) => Object.fromEntries(
        Object.entries(g).map(([k, v]) => [k, v.map((p) => p.code)]));
      const mine = {{code: "Mine", name: "Mine", custom: true, extent: null, extent_bounds: null}};
      return {{
        none: codes(m.sourceGroups(rows, [], "BI")),
        netherlands: codes(m.sourceGroups([...rows, mine], ["+52+004", "+51+005"], "BI")),
        border: codes(m.sourceGroups(rows, ["+52+004", "+46+006"], "NL")),
        labels: rows.filter((p) => ["BI", "PDOK20", "USGS"].includes(p.code)).map(m.sourceLabel),
        covers: [m.sourceCovers(rows[0], "+27+034"),
                 m.sourceCovers(rows.find((p) => p.code === "SP"), "+40+000"),
                 m.sourceCovers(rows.find((p) => p.code === "SP"), "+52+004")],
        missing: m.tilesNotCovered(rows.find((p) => p.code === "JP"), ["+35+139", "+46+006"]),
        addresses: ["https://a/{{zoom}}/{{x}}/{{y}}.jpg", "https://a/t?q={{quadkey}}",
                    "ftp://a/{{x}}/{{y}}/{{zoom}}", "https://a/15/1/2.jpg",
                    "https://a/{{x}}/{{y}}"].map(m.sourceAddressProblem),
      }};
    }})()"""
    got = _node_json("sources.js", script)
    countries = ["Lux", "PDOK", "PDOK18", "PDOK19", "PDOK20", "SP", "JP", "USGS"]
    assert got["none"] == {"world": ["BI", "Arc", "Arc@"], "tiles": [], "mine": [], "other": [
        "JP", "Lux", "PDOK", "PDOK18", "PDOK19", "PDOK20", "SP", "USGS"]}  # fmt: skip
    assert sorted(got["none"]["other"]) == sorted(countries)  # NL (same as PDOK) left out
    assert got["netherlands"]["tiles"] == ["PDOK", "PDOK18", "PDOK19", "PDOK20"]
    assert got["netherlands"]["mine"] == ["Mine"] and got["netherlands"]["world"][0] == "BI"
    assert got["border"]["tiles"] == [] and "NL" in got["border"]["other"]  # the one selected
    assert got["labels"] == [
        "Bing Maps",
        "Netherlands · PDOK 2020",
        "United States · USGS The National Map",
    ]
    assert got["covers"] == [True, True, False] and got["missing"] == ["+46+006"]
    assert got["addresses"] == [None, None, "scheme", "place", "place"]

    app_js = (UI / "app.js").read_text(encoding="utf-8")
    options = _function_body(app_js, "renderSourceOptions")
    assert 'for (const key of ["world", "tiles", "mine", "other"])' in options
    assert 'h("optgroup", { label: sourceGroupTitle(key, state.tiles.length > 0) }' in options
    assert "renderSourceCoverage();" in options
    assert 't("plan.source_coverage"' in _function_body(app_js, "renderSourceCoverage")
    assert "renderSourceOptions();" in _function_body(app_js, "renderTiles")
    assert 'kept?.provider || state.settings?.essential?.provider || "BI");' in _function_body(
        app_js, "boot"
    )
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    assert (
        "sourceGroups(list, [], current)" in map_js
        and 'for (const key of ["world", "mine", "other"])' in map_js
    )
    settings_js = (UI / "settings.js").read_text(encoding="utf-8")
    assert "[...groups.world, ...groups.mine, ...groups.other]" in settings_js
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    assert re.search(r'<p class="help is-fail" id="provider-coverage" role="status" hidden>', html)


def test_a_user_adds_a_source_of_their_own_at_their_own_risk() -> None:
    """A user asked for sources OrthoStudio XP does not ship (Google Maps, used a lot in the USA):
    OrthoStudio XP does not ship them, but "My sources…" under step 1's list adds one. The dialog
    says its terms apply to the user, checks the address before sending it, tries one tile where
    the page is looking, adds the source (chosen at once) and removes it unless a zone uses it.
    The mock answers like the engine, the refusal of a country's source outside its
    country included."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    dialog = re.search(r'<dialog id="sources-dialog".*?</dialog>', html, re.S)
    assert dialog is not None
    needles = ('data-i18n="sources.warning"', 'id="source-name"', 'id="source-url"',
               'id="source-zl"', 'id="source-try"', 'id="sources-list"',
               'type="submit"')  # fmt: skip
    for needle in needles:
        assert needle in dialog.group(0), needle
    assert 'id="sources-open" data-i18n="sources.open"' in html
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    form = _function_body(app_js, "sourceForm")
    assert "sourceAddressProblem(form.url_template)" in form
    trying = _function_body(app_js, "trySource")
    assert trying.index("sourceForm(false)") < trying.index('api("POST", "/api/sources/test"')
    assert "...sourceTryPoint()" in trying
    added = _function_body(app_js, "addSource")
    assert "await reloadProviders(added.code);" in added
    assert 't("sources.in_use"' in _function_body(app_js, "removeSource")
    for wiring in ('$("sources-open").addEventListener("click", openSources);',
                   '$("sources-form").addEventListener("submit", addSource);',
                   '$("source-try").addEventListener("click", trySource);'):  # fmt: skip
        assert wiring in app_js, wiring

    script = """
    const address = "https://tiles.example/{zoom}/{x}/{y}.jpg";
    const post = (path, body) => api("POST", path, body);
    const bad = await post("/api/sources", { name: "Bad", url_template: "ftp://x/{x}/{y}/{zoom}" });
    const where = { url_template: address, lat: 46.5, lon: 6.5 };
    const tried = (await post("/api/sources/test", where)).ok;
    const mine = { name: "My satellite", url_template: address };
    const added = (await post("/api/sources", { ...mine, max_zl: 20 })).ok;
    const twice = (await post("/api/sources", mine)).ok;
    const custom = async () => (await api("GET", "/api/providers")).ok
      .filter((p) => p.custom).map((p) => p.code);
    const listed = await custom();
    const plan = (tiles, provider) =>
      post("/api/plan", { tiles, provider, zoom_level: 16, zones: [] });
    const planned = await plan(["+46+006"], added.code);
    const outside = await plan(["+27+034"], "PDOK20");
    const unknown = await api("DELETE", "/api/sources/BI");
    const removed = (await api("DELETE", `/api/sources/${twice.code}`)).ok;
    const after = await custom();
    const out = { bad: [bad.status, bad.error.code], tried, added, twice: twice.code, listed,
      planned: Boolean(planned.ok), unknown: unknown.status, removed, after,
      outside: [outside.status, outside.error.code, outside.error.context] };
    process.stdout.write(JSON.stringify(out), () => process.exit(0));
    """
    got = _node_mock(AT_ONCE + MOCK_CALL + script, speed=20)
    assert got["bad"] == [422, "CFG_VALUE_INVALID"]
    assert got["tried"]["ok"] is True and got["tried"]["image"] == "jpeg"
    assert got["added"]["code"] == "Mysatellite" and got["added"]["custom"] is True
    assert got["added"]["max_zl"] == 20 and got["twice"] == "Mysatellite_2"
    assert got["listed"] == ["Mysatellite", "Mysatellite_2"] and got["planned"] is True
    refusal = {"provider": "PDOK20", "extent": "Netherlands", "tiles": "+27+034"}
    assert got["outside"] == [422, "CFG_PROVIDER_OUT_OF_COVERAGE", refusal]
    assert got["unknown"] == 404
    assert got["removed"] == {"removed": "Mysatellite_2", "settings_provider": None}
    assert got["after"] == ["Mysatellite"]


def test_the_library_says_when_roads_come_twice_and_mends_it_in_one_click() -> None:
    """A user asked what happens with AutoOrtho or XPME and OrthoStudio XP together: X-Plane draws
    every active pack's overlays, so a square both have gets its roads, forests and buildings
    twice. The Library says it above the table and on the row, and one click leaves those roads to
    the other pack; a square whose roads went to a pack no longer active says so too, and one click
    takes OrthoStudio XP's back."""
    got = _node_json("app.js", '["yAutoOrtho_Overlays", "XPME_Overlays", "yOrtho4XP_Overlays", '
                     '"yOther_Overlays"].map(m.overlayPackLabel)')  # fmt: skip
    assert got == ["AutoOrtho", "XPME", "Ortho4XP", "yOther_Overlays"]
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    notices = _function_body(app_js, "renderOverlayNotices")
    assert 'tiles("double")' in notices and 'tiles("missing")' in notices
    assert 'setOverlays(doubles.map((e) => e.tile), "others")' in notices
    assert 'setOverlays(missing.map((e) => e.tile), "own")' in notices
    marks = _function_body(app_js, "overlayPill")
    assert 'onclick: () => setOverlays([e.tile], "own")' in marks
    assert "renderOverlayNotices(rows);" in _function_body(app_js, "renderLibrary")
    assert '"/api/library/overlays"' in _function_body(app_js, "setOverlays")
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    assert '<div class="library-overlays" id="library-overlays" role="status" hidden></div>' in html

    script = """
    const row = async () => (await api("GET", "/api/library")).ok
      .find((e) => e.kind === "ortho" && e.tile === "+43+005").overlay;
    const before = await row();
    const set = async (use) =>
      (await api("POST", "/api/library/overlays", { use, tiles: ["+43+005"] })).ok;
    const left = await set("others");
    const leftRow = await row();
    const back = await set("own");
    const out = { before, left, leftRow, back, after: await row() };
    process.stdout.write(JSON.stringify(out), () => process.exit(0));
    """
    got = _node_mock(AT_ONCE + MOCK_CALL + script)
    double = {"state": "double", "others": ["yAutoOrtho_Overlays"]}
    left = {"state": "left", "others": ["yAutoOrtho_Overlays"]}
    assert got["before"] == double and got["leftRow"] == left and got["after"] == double
    assert got["left"] == {"changed": ["+43+005"], "states": {"+43+005": left}}
    assert got["back"] == {"changed": ["+43+005"], "states": {"+43+005": double}}


def test_borders_that_failed_to_load_are_tried_again() -> None:
    """A failed reading of the borders used to grey the box out until the page was reloaded (the
    likely cause, OrthoStudio XP being restarted, lasts seconds): it is tried again after a growing
    delay, and at once when the box is ticked again or the browser is back online."""
    delays = _node_json("map.js", "[0, 1, 2, 3, 4, 9].map((n) => m.bordersRetryDelay(n))")
    assert delays == [5000, 5000, 15000, 60000, 300000, 300000]
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    load = re.search(r"\n  async function loadBorders\(\) \{.*?\n  \}\n", map_js, re.S)
    assert load is not None
    assert "borders.tries += 1;" in load.group(0)
    assert "setTimeout(" in load.group(0) and "bordersRetryDelay(borders.tries)" in load.group(0)
    toggle = re.search(r"\n  function bordersToggle\(\) \{.*?\n  \}\n", map_js, re.S)
    assert toggle is not None and "disabled" not in toggle.group(0)
    assert 'window.addEventListener("online"' in map_js


# -- settings in plain words ---------------


def test_every_setting_is_offered_somewhere() -> None:
    """A question, a field under For experts, or the retired list: a setting added to the engine
    cannot be forgotten by the page, and each expert field has its plain label and note."""
    from orthostudio.config import leaf_properties

    got = _node_json(
        "settings.js",
        "{covered: m.coveredPaths(), labels: [...m.EXPERT_GROUPS.flatMap((g) => g.fields),"
        " ...m.RETIRED].map((p) => [p, m.fieldLabel(p), m.fieldHint(p)])}",
    )
    assert got["covered"] == sorted(leaf_properties())
    for path, label, hint in got["labels"]:
        assert label != path and hint, path


def test_viewfinderpanoramas_is_offered_only_where_config_toml_turns_it_on() -> None:
    """``relief.private_sources``, set by hand and never shown, adds viewfinderpanoramas at 30 m
    and at 90 m to the relief question, before one's own file; a saved choice of either stays
    offered, so the question never loses the answer it holds (2026-10-30)."""
    doc = _mock_json("settings")

    def offered(relief: dict[str, object]) -> list[str]:
        settings = {
            **doc,
            "essential": {**doc["essential"], "relief": {**doc["essential"]["relief"], **relief}},
        }
        got = _node_json(
            "settings.js", f"m.questionChoices('relief', {json.dumps(settings)}, {{}})"
        )
        return [c["value"] for c in got]

    plain = offered({})
    assert "vf30" not in plain and "vf90" not in plain
    turned_on = offered({"private_sources": True})
    assert turned_on[-3:] == ["vf30", "vf90", "file"]
    assert offered({"source": "vf90"})[-3:] == ["vf30", "vf90", "file"]


def test_the_overlay_question_recommends_x_planes() -> None:
    """X-Plane's roads, forests and buildings are the recommended answer, simHeaven X-World or
    not: listed above, it hides what it replaces; roads only tells to turn a pack's roads off."""
    doc = _mock_json("settings")
    choices = _node_json("settings.js", f"m.questionChoices('overlays', {json.dumps(doc)}, {{}})")
    assert [bool(c.get("recommended")) for c in choices] == [True, False, False]
    assert "turn its roads pack off" in choices[1]["note"]


def test_questions_offer_valid_answers_and_one_recommended_each() -> None:
    from orthostudio.config import leaf_properties

    leaves = leaf_properties()
    doc = _mock_json("settings")
    providers = _mock_json("providers")
    script = (
        "Object.fromEntries(['provider', 'detail', 'airports', 'coast', 'width', 'water', 'lakes',"
        " 'relief', 'holes', 'overlays'].map((id) => [id, m.questionChoices(id, "
        f"{json.dumps(doc)}, {{providers: {json.dumps(providers)}}})]))"
    )
    choices = _node_json("settings.js", script)
    paths = {
        "detail": "essential.zoom_level",
        "airports": "essential.airports.mode",
        "coast": "essential.coast_transition.profile",
        "width": "essential.coast_transition.width_m",
        "water": "essential.water_rendering",
        "lakes": "advanced.ratio_water_pct",
        "relief": "essential.relief.source",
        "holes": "essential.relief.fill_nodata",
        "overlays": "essential.overlays",
    }
    for qid, options in choices.items():
        assert sum(1 for c in options if c.get("recommended")) == 1, qid
        assert all(c["label"] for c in options), qid
        prop = leaves.get(paths.get(qid, ""), {})
        for c in options:
            if "enum" in prop:
                assert c["value"] in prop["enum"], (qid, c)
            elif prop.get("type") in ("integer", "number"):
                assert prop.get("minimum", 0) <= c["value"] <= prop.get("maximum", 10**6), (qid, c)
    assert [c["value"] for c in choices["detail"]] == [15, 16, 17, 18]
    assert choices["provider"][0]["value"] == "BI"
    # a value set by hand is one more choice, never hidden
    doc["advanced"]["ratio_water_pct"] = 40
    doc["essential"]["airports"]["mode"] = "existing"
    extra = _node_json(
        "settings.js",
        f"[m.questionChoices('lakes', {json.dumps(doc)}), m.questionChoices('airports', "
        f"{json.dumps(doc)})].map((cs) => cs.map((c) => c.value))",
    )
    assert extra == [[10, 25, 50, 40], ["icao", "on", "off", "existing"]]


def test_presets_set_their_answers_and_are_recognised() -> None:
    doc = _mock_json("settings")
    got = _node_json(
        "settings.js",
        f"(() => {{ const d = {json.dumps(doc)}; const before = m.matchingPreset(d);"
        " const out = {before};"
        " for (const id of ['recommended', 'best', 'light']) {"
        "   const x = m.applyPreset(structuredClone(d), id);"
        "   out[id] = {match: m.matchingPreset(x), zl: x.essential.zoom_level,"
        "     airports: x.essential.airports.mode, provider: x.essential.provider,"
        "     overlays: x.essential.overlays, curvature: x.advanced.curvature_tol}; }"
        " return out; })()",
    )
    assert got["before"] is None  # Ortho4XP's defaults: no extra detail at airports
    assert got["recommended"] == {
        "match": "recommended", "zl": 16, "airports": "icao", "provider": "BI",
        "overlays": "xplane", "curvature": 2.0,
    }  # fmt: skip
    assert (got["best"]["match"], got["best"]["zl"], got["best"]["airports"]) == ("best", 17, "on")
    assert (got["light"]["match"], got["light"]["zl"], got["light"]["airports"]) == (
        "light", 15, "off"
    )  # fmt: skip


def test_the_fade_in_three_steps_and_the_answers_that_go_with_it() -> None:
    doc = _mock_json("settings")
    got = _node_json(
        "settings.js",
        f"(() => {{ const d = {json.dumps(doc)}; const out = {{}};"
        " const ct = () => structuredClone(d.essential.coast_transition);"
        " out.bad = m.applyThreeSteps(d, '100, 200'); out.unchanged = ct();"
        " out.ok = m.applyThreeSteps(d, '100; 200 50'); out.three = ct();"
        " out.text = m.threeStepsText(d); out.widthShown = m.questionShown('width', d);"
        " m.answer(d, 'coast', 'rocks'); out.rocks = ct();"
        " m.applyThreeSteps(d, '1, 2, 3'); m.applyThreeSteps(d, '');"
        " out.back = d.essential.coast_transition; out.list = m.parseList('0, .for, 22001');"
        " return out; })()",
    )
    assert got["bad"] is False and got["unchanged"] == {"profile": "sand", "width_m": 100}
    assert got["ok"] is True and got["three"] == {"profile": "3steps", "width_m": [100, 200, 50]}
    assert got["text"] == "100, 200, 50" and got["widthShown"] is False
    assert got["rocks"] == {"profile": "rocks", "width_m": 100}
    assert got["back"] == {"profile": "sand", "width_m": 100}
    assert got["list"] == [0, ".for", 22001]


def test_the_lakes_question_is_greyed_while_lakes_fade_like_the_sea() -> None:
    """Lakes and rivers faded like the sea have no fixed transparency: the photo's share on them
    changes nothing then, and the question says why with its choices greyed. A fade in three steps
    still takes that share for its middle step, so there it stays open."""
    doc = _mock_json("settings")
    got = _node_json(
        "settings.js",
        f"(() => {{ const d = {json.dumps(doc)}; const out = {{}};"
        " const look = () => ({idle: m.questionIdleReason('lakes', d),"
        "   greyed: m.questionChoices('lakes', d).map((c) => Boolean(c.disabled))});"
        " out.plain = look();"
        " d.advanced.use_masks_for_inland = true; out.faded = look();"
        " m.applyThreeSteps(d, '100, 200, 100'); out.three = look();"
        " return out; })()",
    )
    assert got["plain"] == {"idle": None, "greyed": [False, False, False]}
    assert got["faded"]["idle"] and got["faded"]["greyed"] == [True, True, True]
    assert got["three"] == {"idle": None, "greyed": [False, False, False]}
    tables = _i18n_tables()
    for lang in ("fr", "en"):
        reason = tables[lang]["settings.q.lakes_idle"]
        assert tables[lang]["settings.x.inland_masks"].split(" (")[0] in reason, lang
        assert tables[lang]["settings.experts"] in reason, lang
    body = _function_body((UI / "settings.js").read_text(encoding="utf-8"), "questionBox")
    assert "questionIdleReason(id, view.draft)" in body and "question-detected" in body


def test_the_plan_sums_up_the_settings_in_words() -> None:
    doc = _mock_json("settings")
    doc["essential"]["airports"]["mode"] = "icao"
    doc["essential"]["overlays"] = "none"
    got = _node_json("settings.js", f"m.settingsSummary({json.dumps(doc)})")
    assert got == [
        "main airports sharper (Very sharp · ZL18)",
        "coast fading gradually over about 100 m",
        "X-Plane's clear water",
        "X-Plane 12 relief",
        "no overlays from OrthoStudio XP",
    ]
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    assert 'id="plan-settings-summary"' in html and 'id="plan-settings-change"' in html
    assert 'id="settings-tabs"' not in html and 'id="settings-questions"' in html
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert "renderFields" not in app_js and 'from "./settings.js"' in app_js


def test_settings_start_with_x_plane_and_say_simheaven_first() -> None:
    """The X-Plane folder and the overlay question come first, and the first answer's note names
    simHeaven X-World."""
    code = (UI / "settings.js").read_text(encoding="utf-8")
    body = re.search(r"\nfunction renderQuestions\(box, view\) \{.*?\n\}\n", code, re.S)
    assert body is not None
    order = [
        body.group(0).index(f'questionBox(view, "{qid}"')
        for qid in ("xplane", "overlays", "provider", "detail", "relief")
    ]
    assert order == sorted(order)
    tables = _i18n_tables()
    for lang in ("en", "fr"):
        assert "simHeaven X-World" in tables[lang]["settings.q.overlays_xplane_note"]


def test_quit_and_the_file_manager_from_the_page() -> None:
    """A user asked for a Quit button, and for a button that opens the Finder, the Windows File
    Explorer or the Linux file manager: the top bar quits after asking, the Library, the disk
    space and the X-Plane question show their folders; the mock answers like the engine."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    for element in ('id="quit-btn"', 'id="quit-confirm"', 'id="stopped"', 'id="disk-reveal"'):
        assert element in html, element
    css = (UI / "styles.css").read_text(encoding="utf-8")
    assert ".icon-folder { --icon:" in css and '<th scope="col" colspan="3">' in html
    # every icon's drawing well formed: a mask that cannot be read paints nothing (the stop square
    # had two strokes and never showed, a review, 2026-11-07)
    from xml.dom import minidom

    drawn = (
        r"^(?::root:not\(\[data-theme\]\) |\.is-small-map )?\.icon-[\w-]+ "
        r'\{ --icon: url\("data:image/svg\+xml,(.+?)"\); \}$'
    )
    drawings = re.findall(drawn, css, re.M)
    assert len(drawings) == css.count("--icon: url(") >= 11
    for svg in drawings:
        minidom.parseString(svg)
    labels = _node_json("app.js", '["mac", "win", "lin", undefined].map((p) => m.revealLabel(p))')
    assert labels == [
        "Show in Finder",
        "Show in File Explorer",
        "Open the folder",
        "Open the folder",
    ]
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    quit_body = _function_body(app_js, "quitOsxp")
    assert quit_body.index("await confirmQuit(") < quit_body.index('api("POST", "/api/quit"')
    assert '$("stopped").hidden = false;' in quit_body
    assert '$("quit-btn").hidden = !s.can_quit;' in app_js
    script = """
    const quit = (await call("POST", "/api/quit", {})).ok;
    const shown = (await call("POST", "/api/reveal", {path: "/Users/pilot/.orthostudio"})).ok;
    const refused = await call("POST", "/api/reveal", {path: "relative"});
    const status = (await call("GET", "/api/status")).ok;
    process.stdout.write(JSON.stringify({quit, shown, refused, platform: status.platform}));
    """
    got = _node_mock(script)
    assert got["quit"] == {"stopping": True, "cancelled": None, "queued_cancelled": []}
    assert got["shown"] == {"revealed": "/Users/pilot/.orthostudio"}
    assert got["refused"] == {"status": 403, "code": "SYS_FORBIDDEN_PATH"}
    assert got["platform"] == "mac"


def test_a_save_drops_an_estimate_that_no_longer_holds() -> None:
    """Saving changes what a build would cost, so the estimate on the Plan is worked out again,
    and the Plan says when Settings hold answers not saved.

    This test used to check that the Plan *took* the saved detail level, which a user had asked
    for on 2026-09-14. That was undone on 2026-09-21, for the reason
    test_settings_are_where_the_next_plan_starts_and_nothing_more has: the two screens were
    writing over each other in both directions. The estimate is what survives of it."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert "planChanged();" in _function_body(app_js, "saveSettings")
    assert "renderUnsaved();" in _function_body(app_js, "renderPlanSettings")


def test_step_3_says_when_x_plane_is_not_found() -> None:
    """A user opened the Windows app in a virtual machine whose X-Plane is on the Mac around it:
    "Estimate" answered "XP_GLOBAL_SCENERY_NOT_FOUND: Global Scenery is not installed in <not
    detected>." and nothing on what to do. Step 3 says it before any estimate, with a button to the
    X-Plane question; a refusal is a card with its remedy and a Settings button; the status is read
    again after Save, so that the folder just chosen shows."""
    got = _node_json(
        "app.js",
        "[m.xplaneNotice({xplane: {path: null, detected: false, running: false}}, "
        "{essential: {xplane_dir: null}}), "
        "m.xplaneNotice({xplane: {path: null, detected: false}}, "
        '{essential: {xplane_dir: "E:\\\\X-Plane 12"}}), '
        'm.xplaneNotice({xplane: {path: "C:\\\\X-Plane 12", detected: true}}, null), '
        "m.xplaneNotice(null, null)]",
    )
    assert got[0].startswith("X-Plane 12 not found on this computer:")
    assert "E:\\X-Plane 12" in got[1] and got[2] is None and got[3] is None
    tables = _node_json(
        "i18n.js",
        '(globalThis.document = {documentElement: {}}, ["fr", "en"].map((lang) => '
        '(m.setLanguage(lang), [m.codeText("XP_DIR_NOT_FOUND"), '
        'm.codeText("XP_GLOBAL_SCENERY_NOT_FOUND")])))',
    )
    for words in (w for lang in tables for pair in lang for w in pair):
        assert words and "<not detected>" not in words and "Essential" not in words, words
    assert tables[0] != tables[1]

    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    assert '<div class="plan-error" id="plan-error" role="alert" hidden></div>' in html
    assert 'id="plan-xplane-choose" data-i18n="plan.xplane_choose"' in html
    assert html.index('id="plan-xplane"') < html.index('id="plan-panel"')  # above the cost
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert "renderPlanXplane();" in _function_body(app_js, "renderStatus")
    assert "renderPlanXplane();" in _function_body(app_js, "renderPlanSettings")
    body = _function_body(app_js, "estimate")
    assert 'showPlanError(null, refusal, "estimate");' in body and "xplaneRefused(refusal);" in body
    body = _function_body(app_js, "build")
    assert "showPlanError(null, err);" in body and "xplaneRefused(err);" in body
    # the reason of a refusal is brought into view, and goes once the tiles change
    assert 'if (state.planError) $("plan-error").scrollIntoView' in body
    assert "showPlanError(null);" in _function_body(app_js, "addTilesFromPlace")
    for name in ("estimate", "build"):
        assert "errorMessage(" not in _function_body(app_js, name), name
    assert "errorCard(" in _function_body(app_js, "renderPlanError")
    assert "renderPlanError();" in _function_body(app_js, "rerenderAll")
    assert "onclick: () => openSettingsFor(err)" in _function_body(app_js, "errorCard")
    assert 'focusSettingsField("q-xplane-dir");' in _function_body(app_js, "chooseXplaneFolder")
    assert "$(id)" in _function_body(app_js, "focusSettingsField")
    # what follows a save, Save's or a new profile's
    assert 'await settingsSaved(t("settings.saved"));' in _function_body(app_js, "saveSettings")
    assert 'await settingsSaved(t("settings.new_done"' in _function_body(app_js, "createProfile")
    save = _function_body(app_js, "settingsSaved")
    order = ("await loadStatus();", "showPlanError(null);", "renderSettings(message);")
    assert [save.index(line) for line in order] == sorted(save.index(line) for line in order)
    # "empty = the detected folder" is no hint when none was detected
    questions = (UI / "settings.js").read_text(encoding="utf-8")
    assert 'placeholder: found ? t("settings.q.xplane_placeholder") : ""' in questions

    script = """
    const before = (await call("GET", "/api/status")).ok;
    const saved = (await call("GET", "/api/settings")).ok;
    const plan = {tiles: ["+43+005"], provider: "BI", zoom_level: 16, zones: []};
    const refused = await call("POST", "/api/plan", plan);
    const job = await call("POST", "/api/jobs", {...plan, install: true});
    const detail = await m.mockApi("POST", "/api/plan", plan).catch((err) => err.detail.error);
    await call("PUT", "/api/settings", {...saved, essential: {...saved.essential,
                                         xplane_dir: "C:\\\\X-Plane 12"}});
    const after = (await call("GET", "/api/status")).ok;
    const estimated = await call("POST", "/api/plan", plan);
    process.stdout.write(JSON.stringify({before: before.xplane, doctor: before.doctor,
      dir: saved.essential.xplane_dir, refused, job, detail, after: after.xplane,
      estimated: Boolean(estimated.ok)}));
    """
    mocked = _node_mock(AT_ONCE + script, fail="no-xplane", speed=100)
    assert mocked["before"] == {"path": None, "detected": False, "running": False}
    assert mocked["dir"] is None
    (check,) = [c for c in mocked["doctor"] if c["name"] == "xplane"]
    assert check["status"] == "warn" and check["summary"].startswith("X-Plane 12 not found")
    assert mocked["refused"] == mocked["job"] == {"status": 422, "code": "XP_DIR_NOT_FOUND"}
    assert mocked["detail"]["action"] == "settings" and mocked["detail"]["remedy"]
    assert mocked["after"] == {"path": "C:\\X-Plane 12", "detected": True, "running": False}
    assert mocked["estimated"] is True


def test_the_data_folder_is_asked_beside_x_plane_and_its_refusals_are_explained() -> None:
    """The tiles and the downloaded imagery on an external disk (a user asked, 2026-09-15): Settings
    ask for the folder under X-Plane's, with the system's dialog; the status bar and the Library say
    when its disk is unplugged; the engine's refusals come in the page's words with the folder, the
    reason and the tiles they name, and a button to where the fix is."""
    from orthostudio.home import _DATA_DIR_REFUSALS

    questions = (UI / "settings.js").read_text(encoding="utf-8")
    render = _function_body(questions, "renderQuestions")
    xplane = render.index('questionBox(view, "xplane"')
    assert xplane < render.index("box.append(dataQuestion(view));")
    assert render.index("box.append(dataQuestion(view));") < render.index('"overlays"')
    body = _function_body(questions, "dataQuestion")
    assert 'id: "q-data-dir"' in body and "view.chooseFolder(" in body
    assert 'setPath(d, "essential.data_dir", path);' in body
    assert 't("settings.q.data_kept")' in body and "dataFormats(view.platform)" in body
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert "dataDir: state.status?.data_dir || null," in _function_body(app_js, "renderSettings")
    assert 'focusSettingsField("q-data-dir")' in _function_body(app_js, "openSettingsFor")
    assert 'pill(t("status.data_missing"), "fail")' in _function_body(app_js, "renderStatus")
    assert 't("disk.data_missing"' in _function_body(app_js, "renderDisk")
    assert "revealPath(dataFolderShown(state.status))" in app_js
    # "Default values" is about the look of the tiles: the folders of the computer stay, and the
    # places its map data comes from (the defaults emptied a library's address and key, and a
    # build from source went to the public servers, 2026-10-02)
    assert "defaultsKeepingFolders(state.schema, state.settingsDraft)" in app_js
    schema = _mock_json("settings_schema")
    draft = {
        "essential": {
            "xplane_dir": "D:\\X-Plane 12",
            "data_dir": "E:\\OrthoStudio",
            "relief": {"source": "vf90", "private_sources": True},
        },
        "expert": {
            "osm_folder": "E:\\OSM",
            "osm_library": "https://maps.example",
            "osm_library_token": "k",
        },
    }
    back = _node_json("settings.js", f"m.defaultsKeepingFolders({json.dumps(schema)}, "
                                     f"{json.dumps(draft)})")  # fmt: skip
    assert back["essential"]["xplane_dir"] == "D:\\X-Plane 12"
    assert back["essential"]["data_dir"] == "E:\\OrthoStudio"
    assert back["essential"]["zoom_level"] == 16 and back["essential"]["provider"] == "BI"
    assert back["expert"]["osm_folder"] == "E:\\OSM"
    assert back["expert"]["osm_library"] == "https://maps.example"
    assert back["expert"]["osm_library_token"] == "k"
    # the switch set by hand stays, the relief chosen goes back to the default one
    assert back["essential"]["relief"]["private_sources"] is True
    assert back["essential"]["relief"]["source"] == "auto"

    whys = json.dumps(sorted(_DATA_DIR_REFUSALS))
    script = f"""
    globalThis.document = {{ documentElement: {{}}, getElementById: () => null }};
    const i = await import("./i18n.js");
    const s = await import("./settings.js");
    const a = await import("./app.js");
    const t7 = "/Volumes/T7/OrthoStudio";
    const out = {{}};
    for (const lang of ["fr", "en"]) {{
      i.setLanguage(lang);
      out[lang] = {{
        home: s.dataFolderLine({{ path: "/Users/pilot/.orthostudio", chosen: false }}),
        chosen: s.dataFolderLine({{ path: t7, chosen: true, present: true }}),
        away: s.dataFolderLine({{ path: t7, chosen: true, present: false }}),
        unknown: s.dataFolderLine(null),
        formats: ["mac", "win", "lin", null].map((p) => s.dataFormats(p)),
        why: Object.fromEntries({whys}.map((why) => [why,
          i.codeText("CFG_DATA_DIR_INVALID", {{ path: "/Volumes/T7", reason: "r", why }})])),
        missing: i.codeText("CFG_DATA_DIR_MISSING", {{ path: "/Volumes/T7" }}),
        kept: i.t("settings.q.data_kept"),
      }};
    }}
    const disk = (present) => ({{ path: "/Volumes/T7", chosen: true, present }});
    out.shown = [
      a.dataFolderShown({{ home: "/h", data_dir: disk(true) }}),
      a.dataFolderShown({{ home: "/h", data_dir: disk(false) }}),
      a.dataFolderShown({{ home: "/h" }}),
      a.dataFolderShown(null),
    ];
    process.stdout.write(JSON.stringify(out));
    """
    got = _run_node(script)
    assert got["shown"] == ["/Volumes/T7", None, "/h", None]
    assert got["fr"] != got["en"]
    for lang in ("fr", "en"):
        words = got[lang]
        assert "/Users/pilot/.orthostudio" in words["home"]["text"] and not words["home"]["warn"]
        assert "/Volumes/T7/OrthoStudio" in words["chosen"]["text"] and not words["chosen"]["warn"]
        assert "/Volumes/T7/OrthoStudio" in words["away"]["text"] and words["away"]["warn"]
        assert words["unknown"] is None
        mac, win, lin, unknown = words["formats"]
        assert "APFS" in mac and win == "NTFS" and "ext4" in lin and unknown == mac
        pairs = [*words["why"].values(), words["missing"]]
        for message, remedy in pairs:
            assert message and remedy and "{" not in message + remedy, (lang, message, remedy)
        assert all("/Volumes/T7" in message for message, _ in [*words["why"].values()])
        assert "exFAT" in words["why"]["links"][0] and "/Volumes/T7" in words["missing"][0]
        # a shared folder is named, and its remedy says not to format a disk that is not the
        # cause: the old words advised formatting a user's APFS disk (2026-09-27)
        shared, dont = {
            "fr": ("partagé", "ne le formatez pas"),
            "en": ("shared", "do not format"),
        }[lang]
        assert shared in words["why"]["links"][0] and dont in words["why"]["links"][1]
        # nothing to delete first: the tiles of the folder before keep working (user, 2026-09-15)
        assert "X-Plane" in words["kept"] and "Library" not in words["kept"]
        assert "Bibliothèque" not in words["kept"]

    script = """
    const plan = {tiles: ["+43+005"], provider: "BI", zoom_level: 16, zones: []};
    const status = (await call("GET", "/api/status")).ok;
    const saved = (await call("GET", "/api/settings")).ok;
    const refused = await call("POST", "/api/plan", plan);
    const job = await call("POST", "/api/jobs", {...plan, install: true});
    const exfat = await m.mockApi("PUT", "/api/settings", {...saved, essential: {...saved.essential,
      data_dir: "/Volumes/EXFAT/OrthoStudio"}}).catch((err) => ({status: err.status,
      ...err.detail.error}));
    await call("PUT", "/api/settings", {...saved, essential: {...saved.essential,
      data_dir: "/Volumes/T7/OrthoStudio"}});
    const after = (await call("GET", "/api/status")).ok;
    const estimated = await call("POST", "/api/plan", plan);
    process.stdout.write(JSON.stringify({status: status.data_dir, dir: saved.essential.data_dir,
      refused, job, exfat, after: after.data_dir, estimated: Boolean(estimated.ok)}));
    """
    mocked = _node_mock(AT_ONCE + script, fail="no-data-disk", speed=100)
    away = {"path": "/Volumes/SSD/OrthoStudio", "chosen": True, "present": False}
    assert mocked["status"] == away and mocked["dir"] == away["path"]
    assert mocked["refused"] == mocked["job"] == {"status": 422, "code": "CFG_DATA_DIR_MISSING"}
    exfat = mocked["exfat"]
    assert exfat["status"] == 422 and exfat["code"] == "CFG_DATA_DIR_INVALID"
    assert exfat["context"]["why"] == "links"
    assert mocked["after"] == {"path": "/Volumes/T7/OrthoStudio", "chosen": True, "present": True}
    assert mocked["estimated"] is True
    plain = _node_mock(
        'process.stdout.write(JSON.stringify((await call("GET", "/api/status")).ok))'
    )
    assert plain["data_dir"] == {"path": plain["home"], "chosen": False, "present": True}


def test_the_status_bar_counts_the_tiles_as_soon_as_the_library_changes() -> None:
    """A user saw "0 tile(s) in the library" stay in the status bar after builds (2026-09-15): the
    count was read with the status only, which a build ending did not read again. Every read of the
    library now counts its tiles there, and a build that ends reads the status again for the
    sizes of the store and of the downloaded images."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    load = _function_body(app_js, "loadLibrary")
    count = "state.status.library_count = new Set(libraryTiles(state.library).map((e) => e.tile))"
    assert count in load and load.index(count) < load.index("renderStatus();")
    watch = _function_body(app_js, "watchJob")
    finished = watch[watch.index('if (event === "finished") {') :]
    assert (
        finished.index("loadLibrary();")
        < finished.index("loadStatus();")
        < finished.index("} else if")
    )


def test_settings_keep_their_scroll_position_when_an_answer_changes() -> None:
    """A user scrolled to the bottom of Settings: every answer changed brought the top of the
    screen back. The screen is drawn again on each answer, and removing the answer just clicked,
    which has the focus, made the browser lay the page out while it was half drawn."""
    code = (UI / "settings.js").read_text(encoding="utf-8")
    body = _function_body(code, "renderSettingsView")
    assert body.index("keptScroll()") < body.index("renderPresets(")
    assert body.index("restoreFocus(") < body.index("scroll?.restore();")
    got = _node_json(
        "settings.js",
        """(() => {
          const calls = [];
          globalThis.window = {scrollX: 0, scrollY: 640, scrollTo: (x, y) => calls.push([x, y])};
          const kept = m.keptScroll();
          window.scrollY = 137;  // the page, half drawn, scrolled up
          kept.restore();
          const same = m.keptScroll();
          same.restore();  // nothing moved: no scroll
          delete globalThis.window;
          return {calls, none: m.keptScroll()};
        })()""",
    )
    assert got == {"calls": [[0, 640]], "none": None}


def test_each_screen_keeps_its_own_scroll_place() -> None:
    """The window scrolls, not the screens: a screen opened where the last one was left, which a
    user saw once a screen had been scrolled two or three times (2026-10-07). Each screen keeps its
    own place, as tabs do; Works opened on the build just started shows it from its top (the fourth
    campaign, 2026-10-06: it opened halfway down, its head above the window)."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert "const screenScroll = new Map();" in app_js
    body = _function_body(app_js, "showScreen")
    leave = body.index("if (left !== name) screenScroll.set(left, window.scrollY);")
    # written down while the screen left still shows: hidden, a shorter page scrolls it up
    assert body.index("const left = state.screen;") < leave < body.index("state.screen = name;")
    assert leave < body.index("for (const s of SCREENS) $(`screen-${s}`).hidden = s !== name;")
    # given back last, once the screen shown is drawn; the same screen shown again stays put
    back = "if (left !== name) window.scrollTo(0, arg ? 0 : screenScroll.get(name) || 0);"
    assert body.rstrip().endswith(back + "\n}")
    assert body.index("markWideTables();") < body.index(back)
    # a screen is opened on something only by its address and by the build just started, from
    # the Plan or from the Library's Build again (2026-10-15)
    assert 'showScreen("works", res.job_id);' in _function_body(app_js, "build")
    assert 'showScreen("works", started);' in _function_body(app_js, "rebuildLibraryTiles")
    calls = re.findall(r"(?<!function )showScreen\(([^)]*)\)", app_js)
    assert [c for c in calls if "," in c] == [
        'm ? m[1] : "plan", m ? m[2] : undefined',
        '"works", res.job_id',
        '"works", started',
    ]
    # the Settings field a refusal points to is scrolled to after, so the field wins
    focus = _function_body(app_js, "focusSettingsField")
    assert focus.index('showScreen("settings");') < focus.index("field.scrollIntoView?.(")


def test_the_plan_map_shows_what_the_running_build_does() -> None:
    """A user building tiles lost the blue of the selection (it empties on purpose when a build
    starts), saw no green appear as tiles went into X-Plane, and asked to see on the map what is
    being built. The map draws the running build's tiles: the one worked on pulses, a waiting one
    is dashed, a failed one dashed red; the Library is read again as each tile is installed and
    when the build ends; a page opened during a build follows it."""
    got = _node_json(
        "app.js",
        """(() => {
          const step = (status, n = 1) => ({status, nodes: Object.fromEntries(
            Array.from({length: n}, (_, i) => [`n${i}`, {}]))});
          const tile = (name, status, steps) => ({tile: name, status, steps});
          const job = {status: "running", tiles: [
            tile("+46+006", "running", {osm: step("done"), terrain: step("running"),
              install: step("pending", 0)}),
            tile("+46+007", "running", {osm: step("waiting"), terrain: step("pending")}),
            tile("+46+008", "pending", {osm: step("pending")}),
            tile("+46+009", "failed", {osm: step("failed")}),
            tile("+46+010", "done", {osm: step("done")}),
            tile("+47+006", "running", {osm: step("done"), imagery: step("hit"),
              install: step("pending", 0)}),
          ]};
          return [[...m.buildingTiles(job)], [...m.buildingTiles({...job, status: "done"})],
                  [...m.buildingTiles(null)]];
        })()""",
    )
    assert got[0] == [
        ["+46+006", "working"],
        ["+46+007", "queued"],
        ["+46+008", "queued"],
        ["+46+009", "failed"],
    ]
    assert got[1] == [] and got[2] == []

    map_js = (UI / "map.js").read_text(encoding="utf-8")
    found = re.search(r"\n  function renderGrid\(\) \{.*?\n  \}\n", map_js, re.S)
    assert found is not None
    grid = found.group(0)
    assert "if (building.has(name)) busy.push([frame, building.get(name)]);" in grid
    assert "className: `osxp-tile-${state}`" in grid
    drawn = [grid.index(mark) for mark in ("osxp-tile-${kind}${both}", "osxp-tile-${state}")]
    assert drawn == sorted(drawn), "the frames first, then the running build on top"
    assert "JSON.stringify([...buildingNow().entries()])" in map_js  # redrawn on change only
    css = (UI / "styles.css").read_text(encoding="utf-8")
    # marks are outlines, never fills (2026-09-18): the tile worked on pulses on its stroke
    assert re.search(r"\.osxp-tile-working \{[^}]*fill: none;[^}]*animation: tile-pulse", css)
    assert re.search(r"@keyframes tile-pulse \{[^}]*stroke-opacity", css)
    assert ".osxp-tile-queued {" in css and "stroke-dasharray" in css.split(".osxp-tile-queued")[1]
    assert ".osxp-tile-failed {" in css and "@keyframes tile-pulse" in css
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert "planMap?.jobChanged();" in _function_body(app_js, "renderJob")
    watch = _function_body(app_js, "watchJob")
    assert "loadLibrary();" in watch and 'data?.role === "install") loadLibrarySoon();' in watch
    assert "building: () => buildingOnMap()," in app_js
    assert "const out = buildingTiles(state.job);" in _function_body(app_js, "buildingOnMap")
    boot = _function_body(app_js, "boot")
    assert "watchJob(state.status.active_job)" in boot


def test_the_credits_name_the_author_and_the_licence() -> None:
    """The notices GPL v3 asks an interactive program to show (its Appropriate Legal Notices): who
    holds the copyright, the licence, and that there is no warranty, which a reuse of the page must
    keep showing (NOTICE says the same). They open from a link at the foot of each page and of the
    app's window."""
    words = _node_json(
        "i18n.js",
        '(globalThis.document = {documentElement: {}}, ["fr", "en"].map((lang) => '
        '(m.setLanguage(lang), m.t("credits.app") + " " + m.t("credits.data"))))',
    )
    for text in words:
        assert text.startswith("OrthoStudio XP © 2026 radioharris"), text
        assert "GPL v3" in text and "LICENSE" in text and "OpenStreetMap" in text
    link = 'id="status-credits" data-i18n="credits.link" data-frame-owned>Credits</button>'
    assert link in (UI / INDEX_FILE).read_text(encoding="utf-8")
    assert link in (UI.parent / "live" / "ui" / "index.html").read_text(encoding="utf-8")
    frame = (UI.parent / "live" / "ui" / "frame" / "frame.html").read_text(encoding="utf-8")
    assert "<!-- osxp: .status-credits -->" in frame


def test_the_data_folder_can_be_found_and_its_refusal_read() -> None:
    """A French tester (2026-09-22) could not find his tiles in the hidden `~/.orthostudio`, and
    tried an external disk "without success": the refusal of an exFAT disk showed at the foot of
    the form, under every question, and began "Settings rejected by the engine". The status bar
    now shows the folder in the file manager, and the refusal says why in the Save bar, with where
    a disk's format is read."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    status = _function_body(app_js, "renderStatus")
    assert "const shown = dataFolderShown(s);" in status and "revealPath(shown)" in status
    assert "status-reveal" in status and "revealLabel(s.platform)" in status
    rules = dict(_css_rules((UI / "styles.css").read_text(encoding="utf-8")))
    assert "height: 18px;" in rules[".status-home .status-reveal"]  # the bar keeps its height
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    actions = html[html.index('<div class="actions settings-actions">') :]
    assert actions.index('id="settings-error"') < actions.index("</form>")  # in the Save bar
    assert actions.index('id="settings-error"') > actions.index('id="settings-new"')
    assert "flex-basis: 100%;" in rules[".settings-actions .error-inline"]
    words = _node_json(
        "i18n.js",
        '(globalThis.document = {documentElement: {}}, ["fr", "en"].map((lang) => '
        '(m.setLanguage(lang), [m.t("settings.invalid", {detail: "x"}), '
        'm.codeText("CFG_DATA_DIR_INVALID", {path: "/Volumes/T7", why: "links"})])))',
    )
    (fr_saved, fr_links), (en_saved, en_links) = words
    assert fr_saved == "Non enregistré : x" and en_saved == "Not saved: x"
    assert "Utilitaire de disque" in fr_links[1] and "Disk Utility" in en_links[1]


def test_a_missing_x_plane_region_is_said_plainly() -> None:
    """Building Hawaii, a user read "the Global DSF was missing" and, from the engine, command-line
    options (2026-09-22): the region was not installed in his X-Plane 12. The page names the square
    and says what to do; the estimate of step 3 already stops on it, before anything downloads."""
    words = _node_json(
        "i18n.js",
        '(globalThis.document = {documentElement: {}}, ["fr", "en"].map((lang) => '
        '(m.setLanguage(lang), m.codeText("DSF_GLOBAL_SCENERY_MISSING", {tile: "+19-156"}))))',
    )
    for message, remedy in words:
        assert "+19-156" in message and "DSF" not in message
        assert "X-Plane" in remedy and "--" not in remedy
    assert "installeur" in words[0][1] and "installer" in words[1][1]


def test_a_table_wider_than_its_box_keeps_its_scrollbar() -> None:
    """Where a scrollbar takes room, WebKit added a table's after placing what follows it: the line
    under step 3's per-tile table overlapped the table until the page moved (a user, 2026-09-22).
    A table that is wider keeps its scrollbar from the start, checked whenever tables are drawn."""
    if NODE is None:
        pytest.skip("node is not installed")
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    helper = _function_body(app_js, "markWideTables")
    run = """
      const made = [];
      function wrap(scrollWidth, clientWidth) {
        const classes = new Set(["table-wrap"]);
        const toggle = (name, on) => (on ? classes.add(name) : classes.delete(name));
        made.push(classes);
        return { scrollWidth, clientWidth, classList: { toggle } };
      }
      // wider than its box, as wide, and hidden (a screen not shown measures nothing)
      const document = { querySelectorAll: () => [wrap(535, 378), wrap(378, 378), wrap(0, 0)] };
    """
    end = "markWideTables(); process.stdout.write(JSON.stringify(made.map((c) => [...c])));"
    got = _run_node(run + helper + end)
    assert got == [["table-wrap", "is-wide"], ["table-wrap"], ["table-wrap"]]
    rules = dict(_css_rules((UI / "styles.css").read_text(encoding="utf-8")))
    assert "overflow-x: scroll;" in rules[".table-wrap.is-wide"]
    assert "overflow-x: auto;" in rules[".table-wrap"]
    # wherever tables are drawn, and when the window's size changes
    for name in ("showScreen", "renderPlanPanel"):
        assert "markWideTables();" in _function_body(app_js, name), name
    assert _function_body(app_js, "renderLibrary").count("markWideTables();") == 2
    assert 'window.addEventListener("resize", markWideTables);' in _function_body(app_js, "boot")


def test_osm_has_a_step_of_its_own() -> None:
    """A user took the minutes of a tile's Data step for downloading: at road level 5 on Swiss
    tiles the library's files took 2 to 3 s, the relief 17 to 36 s and the tracing of the map for
    the mesh 46 to 75 s (2026-09-25). Then "Data 28 s" hid a map read in 1.9 s behind 21.5 s of
    relief (2026-09-26): OSM and the relief have a step each, the tracing joins Terrain, and
    the two steps whose name says less than they hold say it in their tooltip."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    i18n = (UI / "i18n.js").read_text(encoding="utf-8")
    help_line = (
        'export const STEP_HELP = { osm: () => t("step.osm_help"), '
        'terrain: () => t("step.terrain_help") };'
    )
    assert help_line in app_js
    # the second line of the step's tooltip, when the step says nothing else (2026-10-02)
    assert "|| STEP_HELP[s]?.() ||" in _function_body(app_js, "stepTipLines")
    assert i18n.count('"step.osm": "OSM",') == 2 and '"step.relief": "Relief",' in i18n
    assert '"step.terrain_help": "Tracé des routes, de l\'eau et des aéroports, puis' in i18n
    assert '"step.terrain_help": "The roads, water and airports traced, then' in i18n
    assert "step.data" not in i18n


def test_a_chosen_tile_a_build_would_change_is_marked_at_a_glance() -> None:
    """Under the chips, what a build would change is a warning line; a user asked it to line up
    and stand apart from the tile's line, and the tile's chip to take its colour (2026-09-22)."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert "dataset: { tile: name }" in _function_body(app_js, "renderTiles")
    built = _function_body(app_js, "renderTilesBuilt")
    assert 'chip.classList.toggle("is-warn", Boolean(change));' in built
    assert "if (change) chip.title = change;" in built
    # the text in an element of its own: its second line goes under its first, not under the mark
    assert 'h("p", { class: "tiles-built-warn" }, h("span", null, change))' in built
    rules = dict(_css_rules((UI / "styles.css").read_text(encoding="utf-8")))
    warn = rules[".tiles-built-warn"]
    assert "display: flex;" in warn and "padding-left" not in warn
    assert "gap: var(--help-gap);" in rules[".tiles-built-item"]
    chip = rules[".chip.is-warn"]
    assert "var(--warn)" in chip and "var(--warn-soft)" in chip


def test_the_screen_shows_before_the_engine_answers() -> None:
    """Users on Windows saw the menu alone until they clicked it: the page waited for every answer
    of the engine before showing a screen, and one of them was slow (2026-09-22). The screen now
    shows first and fills in: the top bar, the Plan's source and Settings do not wait for the
    status, the map waits for the library alone, and the sizes come on their own."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    boot = _function_body(app_js, "boot")
    wait = boot.index("await Promise.allSettled([")
    assert boot.index("routeFromHash();") < wait < boot.rindex("routeFromHash();")
    first = boot.index("const early = Promise.allSettled([providers, settings, schema, profiles])")
    early = boot[first:wait]
    assert 'kept?.provider || state.settings?.essential?.provider || "BI");' in early
    assert 'if (state.screen === "settings") renderSettings();' in early
    # the top bar from the engine's quick answer, not from the status
    assert 'api("GET", "/api/engine").then(renderEngine, () => {});' in boot[:wait]
    engine = _function_body(app_js, "renderEngine")
    assert "if (!e || state.status) return;" in engine and "renderEngineBanner();" in engine
    # the map waits for the library, to open on the tiles installed rather than on Europe first
    library = boot[boot.index('api("GET", "/api/library")') :]
    finished = library[library.index(".finally(() => {") :]
    assert "state.libraryKnown = true;" in finished
    assert 'if (state.screen === "plan") planMap.show();' in finished
    assert "if (state.libraryKnown) planMap?.show();" in _function_body(app_js, "showScreen")
    status = _function_body(app_js, "loadStatus")
    assert "  loadSizes();" in status  # not awaited
    sizes = _function_body(app_js, "loadSizes")
    assert 'api("GET", "/api/sizes")' in sizes and "renderDiskSizes();" in sizes
    assert "renderStatus()" not in sizes  # the checks' open fold stays open
    assert "renderDiskSizes();" in _function_body(app_js, "renderStatus")
    assert 'if (p === "/api/sizes")' in app_js and 'if (p === "/api/engine")' in app_js  # mock
    # until the status comes, X-Plane is looked for, not "not detected"
    settings_js = (UI / "settings.js").read_text(encoding="utf-8")
    assert 'let detected = t("settings.q.xplane_looking");' in settings_js
    assert 'else if (xp) detected = t("settings.q.xplane_not_detected");' in settings_js


def test_a_chosen_installed_tile_shows_both_outlines() -> None:
    """A tile both installed and chosen keeps its green outline and shows its blue one 4px inside
    it, each over a wider line of ``--map-casing`` that parts them from each other and from the
    photo: on the same line the green hid the blue, and a thin blue beside the green hardly showed
    (a user chose this drawing, 2026-09-22). Too small on the screen for both, under 16px, the
    tile shows the green: zoomed out on the world, the map shows which tiles are installed (the
    same user). The outlines are drawn on whole pixels: blended over two, the parting line faded at
    the zooms where Leaflet leaves the layer between two pixels."""
    if NODE is None:
        pytest.skip("node is not installed")
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    found = re.search(r"\n  function insetBox\(box, px\) \{.*?\n  \}\n", map_js, re.S)
    assert found is not None
    # Maps of 100, 16 and 15 pixels a degree: the inset is counted in pixels, whatever the zoom,
    # and a tile of 16px still holds both outlines (zoom 5, where tiles are chosen, gives 22px).
    fake_map = """
      const L = { point: (x, y) => ({ x, y }) };
      let scale = 100;
      const map = {
        latLngToLayerPoint: ([lat, lng]) => ({ x: lng * scale, y: -lat * scale }),
        layerPointToLatLng: (p) => ({ lat: -p.y / scale, lng: p.x / scale }),
      };
    """
    run = """
      const got = [100, 16, 15].map((s) => { scale = s; return insetBox([[43, 5], [44, 6]], 4); });
      process.stdout.write(JSON.stringify(got));
    """
    got = _run_node(fake_map + found.group(0) + run)
    assert got[0] == [
        [pytest.approx(43.04), pytest.approx(5.04)],
        [pytest.approx(43.96), pytest.approx(5.96)],
    ]
    assert got[1] == [
        [pytest.approx(43.25), pytest.approx(5.25)],
        [pytest.approx(43.75), pytest.approx(5.75)],
    ]
    assert got[2] is None

    grid = re.search(r"\n  function renderGrid\(\) \{.*?\n  \}\n", map_js, re.S)
    assert grid is not None
    body = grid.group(0)
    assert "const kept = installed.has(name) || built.has(name);" in body
    assert "const frame = insetBox(box, FRAME_INSET) || box;" in body
    assert (
        "(kept || other.has(name)) && selected.has(name) ? insetBox(box, FRAME_INSET + 4)" in body
    )
    assert "for (const b of [frame, inner])" in body, "the casing under both lines"
    # the casings under both lines, then the green on the edge, then the blue inside it
    casing = body.index('className: "osxp-tile-casing"')
    green = body.index("className: `osxp-tile-${kind}${both}${by}`")
    assert 'installed.has(name) ? "installed" : built.has(name) ? "built" : "other";' in body
    # the blue after the green, the route's ends in their own colour (2026-09-22)
    assert casing < green < body.index("className: `osxp-tile-selected${both}${end}`")
    assert 'const both = inner ? " is-both" : "";' in body
    assert "L.rectangle(inner || frame," in body
    # too small for both, the blue is left out and the green shows
    assert "if (selected.has(name) && (inner || !kept)) {" in body
    rules = dict(_css_rules((UI / "styles.css").read_text(encoding="utf-8")))
    assert "stroke-width: 3;" in rules[".plan-map .osxp-tile-installed"]
    assert "stroke-width: 3;" in rules[".plan-map .osxp-tile-selected"]
    # 5px under lines of 2.5px, 4px apart: a line of 1 to 1.5px each side of each of them, which
    # whole pixels keep at two pixels of a Retina screen wherever the layer lies
    casing_rule = rules[".plan-map .osxp-tile-casing"]
    assert "stroke: var(--map-casing);" in casing_rule and "stroke-width: 5;" in casing_rule
    both_rule = (
        ".plan-map .osxp-tile-installed.is-both, .plan-map .osxp-tile-built.is-both, "
        ".plan-map .osxp-tile-other.is-both, .plan-map .osxp-tile-selected.is-both"
    )
    assert "stroke-width: 2.5;" in rules[both_rule]
    marks = ("selected", "installed", "built", "other", "casing")
    crisp = ", ".join(f".plan-map .osxp-tile-{mark}" for mark in marks)
    assert "shape-rendering: crispEdges;" in rules[crisp]
    for theme in (":root", ':root:not([data-theme="light"])', ':root[data-theme="dark"]'):
        assert "--map-casing:" in rules[theme], theme


def test_a_tile_built_and_not_in_x_plane_is_on_the_map() -> None:
    """A user asked to see the tiles built on the map (2026-09-24): a tile built with *Build only*,
    or taken out of X-Plane with its files kept, was nowhere to be seen. The Library rows already
    said it (`installed`, `present`): only the page changes.

    Then, looking at his own (2026-09-25): two built neighbours showed a solid line between them,
    since each laid its dashes over the shared edge out of step, and beside a square in X-Plane
    and chosen ones the edges read as a patchwork, one colour winning each shared line. Every
    square is now framed inside itself (``FRAME_INSET``), so neighbours never share a line.
    Measured in the page on his layout: seven frames, every pair of neighbours 5 or 6 px apart. It
    is dashed, in the green of the tiles in X-Plane since the same user asked (2026-09-26) that
    the colour say who built a tile and the line whether X-Plane has it (the pink it was came
    from the shared edges the frames inside now avoid), and the legend line is a checkbox,
    remembered, as the airports' is."""
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    built = map_js[map_js.index("  function builtTiles() {") : map_js.index("  function insetBox(")]
    assert "!e.installed && e.present !== false && parseTile(e.tile)" in built, "on the disk only"
    assert ".filter((name) => !installed.has(name))" in built, (
        "another pack of it in X-Plane: green"
    )

    grid = map_js[
        map_js.index("  function renderGrid() {") : map_js.index("    if (zoom < LABEL_MIN_ZOOM")
    ]
    assert "const built = new Set(builtShown());" in grid, "hidden when unticked"
    assert "const installed = new Set(installedShown());" in grid, "the same for those in X-Plane"
    assert "new Set([...installed, ...built, ...selected, ...building.keys()])" in grid
    assert "const frame = insetBox(box, FRAME_INSET) || box;" in grid, "inside its own square"
    assert "L.rectangle(frame, " in grid and "L.rectangle(box, " not in grid, (
        "none on the grid line"
    )
    assert "const FRAME_INSET = 2.5;" in map_js, "half the 3 px line and a pixel: the grid between"
    hover = map_js[map_js.index("  function showTip(ev) {") :]
    assert (
        "!byHand && (inXPlane || builtShown().includes(name)) ? ctx.builtSummary?.(name) : null"
        in hover[: hover.index("\n  }\n")]
    )

    # the legend line is a checkbox, remembered, and shown when there are such tiles
    legend = map_js[
        map_js.index("function renderLegend()") : map_js.index("function bordersToggle()")
    ]
    assert "built: built.some((name) => !ortho4xp.has(name))," in legend
    assert ".filter((kind) => has[kind]).map(tileToggle);" in legend
    assert 'const BUILT_KEY = "osxp.mapBuilt";' in map_js
    assert 'builtWanted: pageKept(BUILT_KEY) !== "0",' in map_js, "shown unless unticked"
    toggle = map_js[
        map_js.index("  function tileToggle(kind) {") : map_js.index("  function bordersToggle(")
    ]
    assert 'built: ["builtWanted", BUILT_KEY],' in toggle
    assert 'pageKeep(stored[1], wanted ? "1" : "0");' in toggle
    assert "renderGrid();" in toggle and "renderLegend();" in toggle
    changed = map_js[map_js.index("    libraryChanged() {") :]
    assert "renderLegend();" in changed[: changed.index("},")], "the legend follows the Library"

    rules = dict(_css_rules((UI / "styles.css").read_text(encoding="utf-8")))
    assert "stroke: var(--ok);" in rules[".plan-map .osxp-tile-built"]
    assert "stroke-dasharray: 7 5;" in rules[".plan-map .osxp-tile-built"]
    assert "border: 2px dashed var(--ok);" in rules[".legend-built"]
    assert "--map-built" not in (UI / "styles.css").read_text(encoding="utf-8")
    tables = _i18n_tables()
    for lang in ("fr", "en"):
        for key in ("map.legend_built", "map.built_hint", "map.legend_hide", "map.legend_show"):
            assert key in tables[lang], (lang, key)


def test_a_tile_ortho4xp_built_is_violet_on_the_map() -> None:
    """A user asked to tell on the map the tiles Ortho4XP built (2026-09-26): the colour of a
    frame says who built the tile, its line whether X-Plane has it. The frame is the pack's in
    X-Plane, or, none being there, the one kept on the disk; a tile with a pack of OrthoStudio
    XP's there keeps its green. Runs the map's own rule under node."""
    if NODE is None:
        pytest.skip("node is not installed")
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    rule = "".join(
        _function_body(map_js, name)
        for name in ("listedInstalled", "putByHand", "ortho4xpTiles", "installedTiles")
    )
    rows = [
        {"tile": "+44+005", "built_by": "ortho4xp", "installed": True},
        {"tile": "+45+005", "built_by": "osxp", "installed": True},
        {"tile": "+45+005", "built_by": "ortho4xp", "installed": False},
        {"tile": "+46+005", "built_by": "ortho4xp", "installed": True},
        {"tile": "+46+005", "built_by": "osxp", "installed": False},
        {"tile": "+47+005", "built_by": "ortho4xp", "installed": False},
        {"tile": "+48+005", "built_by": "osxp", "installed": False},
        {"tile": "+48+005", "built_by": "ortho4xp", "installed": False},
        {"tile": "+49+005", "built_by": "ortho4xp", "installed": False, "present": False},
        {"tile": "+50+005", "kind": "overlay", "built_by": "ortho4xp", "installed": True},
    ]
    script = "\n".join(
        [
            'import { parseTile } from "./geo.js";',
            f"const ctx = {{ library: () => {json.dumps(rows)} }};",
            "const zs = { ground: new Map() };",
            rule,
            "const got = [[...ortho4xpTiles()].sort()];",
            'const theirs = { pack: "zOrtho4XP", kind: "ortho4xp" };',
            'zs.ground = new Map(["+45+005", "+48+005", "+51+005"].map((tile) => [tile, theirs]));',
            "got.push([...ortho4xpTiles()].sort(), installedTiles().sort());",
            "process.stdout.write(JSON.stringify(got));",
        ]
    )
    # in X-Plane (+44), in X-Plane over OrthoStudio XP's kept one (+46), on the disk only (+47);
    # not +45 (OrthoStudio XP's in X-Plane), +48 (both kept), +49 (gone), +50 (an overlay)
    listed, by_hand, installed = _run_node(script)
    assert listed == ["+44+005", "+46+005", "+47+005"]
    # put in X-Plane by hand, the Library not listing them there: +48 and +51, still not +45
    assert by_hand == ["+44+005", "+46+005", "+47+005", "+48+005", "+51+005"]
    assert installed == ["+44+005", "+45+005", "+46+005", "+48+005", "+51+005"]

    grid = map_js[map_js.index("  function renderGrid() {") :]
    grid = grid[: grid.index("    if (zoom < LABEL_MIN_ZOOM")]
    assert "const ortho4xp = ortho4xpTiles();" in grid
    assert 'const by = ortho4xp.has(name) ? " is-ortho4xp" : "";' in grid
    assert "className: `osxp-tile-${kind}${both}${by}`" in grid
    legend = map_js[
        map_js.index("function renderLegend()") : map_js.index("function bordersToggle()")
    ]
    # a line for each kind of tile, its sign first, each only when the map has such tiles and each
    # with its own box, the tiles in X-Plane too (the same user, 2026-09-26: "on généralise")
    assert "const lists = [legendList(items, true)];" in legend
    assert '"installed-ortho4xp": installed.some((name) => ortho4xp.has(name)),' in legend
    assert '"built-ortho4xp": built.some((name) => ortho4xp.has(name)),' in legend
    toggle = map_js[
        map_js.index("  function tileToggle(kind) {") : map_js.index("  function bordersToggle(")
    ]
    assert '"installed-ortho4xp": ["installedOrtho4xpWanted", INSTALLED_ORTHO4XP_KEY],' in toggle
    assert '"built-ortho4xp": ["builtOrtho4xpWanted", BUILT_ORTHO4XP_KEY],' in toggle
    assert "keep: kind," in toggle
    stored = (
        ("INSTALLED_KEY", "osxp.mapInstalled"),
        ("INSTALLED_ORTHO4XP_KEY", "osxp.mapInstalledOrtho4xp"),
        ("BUILT_ORTHO4XP_KEY", "osxp.mapBuiltOrtho4xp"),
    )
    for key, name in stored:
        assert f'const {key} = "{name}";' in map_js, key
    assert 'installedOrtho4xpWanted: pageKept(INSTALLED_ORTHO4XP_KEY) !== "0",' in map_js
    shown = map_js[map_js.index("  function installedShown() {") :]
    assert "(ortho4xp.has(name) ? zs.installedOrtho4xpWanted : zs.installedWanted)" in shown[:400]
    shown = map_js[map_js.index("  function builtShown() {") :]
    assert "(ortho4xp.has(name) ? zs.builtOrtho4xpWanted : zs.builtWanted)" in shown[:400]
    rules = dict(_css_rules((UI / "styles.css").read_text(encoding="utf-8")))
    violet = ".plan-map .osxp-tile-installed.is-ortho4xp, .plan-map .osxp-tile-built.is-ortho4xp"
    assert "stroke: var(--map-ortho4xp);" in rules[violet]
    assert "border: 2px solid var(--map-ortho4xp);" in rules[".legend-ortho4xp"]
    assert "border: 2px dashed var(--map-ortho4xp);" in rules[".legend-built-ortho4xp"]
    assert "--map-ortho4xp: #a37bff;" in rules[":root"]
    tables = _i18n_tables()
    lines = ("legend_installed", "legend_built", "legend_ortho4xp", "legend_ortho4xp_built")
    assert [tables["fr"][f"map.{k}"] for k in lines] == [
        "OrthoStudio, dans XP",
        "OrthoStudio, hors XP",
        "Ortho4XP, dans XP",
        "Ortho4XP, hors XP",
    ]
    assert [tables["en"][f"map.{k}"] for k in lines] == [
        "OrthoStudio, in XP",
        "OrthoStudio, not in XP",
        "Ortho4XP, in XP",
        "Ortho4XP, not in XP",
    ]
    for key in ("map.installed_hint", "map.installed_ortho4xp_hint", "map.built_ortho4xp_hint"):
        assert key in tables["fr"] and key in tables["en"], key


def test_the_plan_frames_the_tiles_of_another_scenery() -> None:
    """The tiles X-Plane takes from a scenery made elsewhere are framed in grey, as on Live's map,
    with their own line in the legend."""
    if NODE is None:
        pytest.skip("node is not installed")
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    ground = {
        "+44+005": {"pack": "Photo Lyon", "kind": "other"},
        "+45+005": {"pack": "zOrtho4XP_+45+005", "kind": "ortho4xp"},
        "+46+005": {"pack": "zOrthoStudio_+46+005", "kind": "osxp"},
        "+47+005": {"pack": "z_ao_alps", "kind": "mesh"},
        "+48+005": {"pack": "My Alps", "kind": "other"},
    }
    # an imported tile whose folder was renamed
    library = [{"tile": "+48+005", "name": "My Alps", "built_by": "ortho4xp", "installed": True}]
    script = "\n".join(
        [
            f"const ctx = {{ library: () => {json.dumps(library)} }};",
            f"const ground = new Map(Object.entries({json.dumps(ground)}));",
            "const zs = { otherWanted: true, ground };",
            _function_body(map_js, "otherTiles"),
            _function_body(map_js, "otherShown"),
            "const got = [[...otherShown()]];",
            "zs.otherWanted = false;",
            "got.push([...otherShown()], [...otherTiles()].length);",
            "process.stdout.write(JSON.stringify(got));",
        ]
    )
    assert _run_node(script) == [[["+44+005", "Photo Lyon"]], [], 1]

    assert "readGround();" in _function_body(map_js, "show"), "asked once the map is there"
    changed = map_js[map_js.index("    libraryChanged() {") :]
    assert "readGround();" in changed[: changed.index("},")], "and after each change in X-Plane"
    rules = dict(_css_rules((UI / "styles.css").read_text(encoding="utf-8")))
    assert "stroke: var(--fg-2);" in rules[".plan-map .osxp-tile-other"], "the grey of Live's map"
    assert "border: 2px solid var(--fg-2);" in rules[".legend-other"]
    live = (UI.parent / "live" / "ui" / "strings.js").read_text(encoding="utf-8")
    for lang in _i18n_tables().values():
        assert f'"map.legend_own_other": "{lang["map.legend_other"]}"' in live, "Live's words"


def test_the_legend_lines_up_folds_away_and_keeps_the_keyboard() -> None:
    """Three things a user asked of the legend (2026-09-25). Its labels started at three places
    (52, 67 and 71 px, measured): a line without a checkbox now keeps the checkbox's room and every
    mark is as wide as the others, and they all start at 71. It can be folded away to see the map
    under it, and the choice is remembered. And a redraw, on every zoom, gives the focus back to
    the control that had it: it used to go to the first checkbox, whichever had it."""
    rules = dict(_css_rules((UI / "styles.css").read_text(encoding="utf-8")))
    # among the tiles' marks a line without a box keeps its room; the zones' lines start at the
    # legend's edge (2026-09-26)
    spacer = rules[".map-legend .legend-marks li:not(.legend-toggle)::before"]
    assert 'content: "";' in spacer and "width: 13px;" in spacer
    assert (
        sum(
            "::before" in selector
            for selector in rules
            if ".map-legend" in selector and " li" in selector
        )
        == 1
    )
    assert "width: 13px; height: 13px;" in rules[".map-legend .legend-toggle input"]
    assert "margin: 0 2px;" in rules[".legend-airport"], "a 10 px ring in a 14 px place"
    # the stylesheet's own spaces, and the chevron on its line: it sat 2 px above it, placed by hand
    head = rules[".map-legend .legend-head"]
    assert "gap: var(--label-gap);" in head and "margin-bottom: var(--title-gap);" in head
    fold = rules[".legend-fold"]  # Live's Settings fold their long lists with it too
    assert "width: calc(var(--lh) * 1em); height: calc(var(--lh) * 1em);" in fold, "one line high"
    assert "position: absolute" not in fold
    folded_box = rules[".map-legend.is-folded"]
    assert "padding: 0; border: 0;" in folded_box, "only the button left"
    # on the open legend's ground, dark or light with the theme
    assert "background" not in folded_box and ".map-legend .legend-unfold" not in rules

    # one legend for Build's map and Live's: drawn by the shared module (legend.js)
    shared = (UI / "legend.js").read_text(encoding="utf-8")
    draw = _function_body(shared, "drawLegend")
    assert 'box.classList.toggle("is-folded", !open);' in draw
    folded = draw[draw.index("} else {") :]
    assert 'class: "btn legend-unfold"' in folded, "an ordinary button, as on the map"
    assert "onclick: () => setOpen(true)" in folded
    assert 'class: "legend-fold"' in draw and "onclick: () => setOpen(false)" in draw
    assert '"aria-expanded": "false"' in draw
    # the chevron's state in one place, the legend's, its groups' and Live's Settings' lists
    assert all("setChevron(" in _function_body(shared, f) for f in ("drawLegend", "groupHead"))
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    legend = map_js[
        map_js.index("function renderLegend()") : map_js.index("function bordersToggle()")
    ]
    assert "key: LEGEND_KEY," in legend, "folded or open as kept, by the shared module"
    assert "const open = legendOpen(key);" in draw and "keepOpen(key, on);" in draw
    assert 'return pageKept(key) !== "0";' in _function_body(shared, "legendOpen"), "open unless"
    assert 'pageKeep(key, open ? "1" : "0");' in _function_body(shared, "keepOpen")

    # the focus comes back to the control that had it, each named
    assert 'document.activeElement.closest("[data-keep]")?.dataset.keep' in draw
    for key in ("airports", "street", "borders"):
        assert f'keep: "{key}",' in map_js, key
    # a box on each line of tiles, each program and each state its own (2026-09-26)
    assert "keep: kind," in map_js
    assert shared.count('"data-keep": "fold"') == 2, "the fold and the unfold are one place"
    # the map's own options under "Show", which folds away, remembered (the same user, 2026-09-26)
    assert "legendList([bordersToggle(), airportsToggle(), streetToggle()])" in legend
    assert 'const LEGEND_SHOW_KEY = "osxp.mapLegendShow";' in map_js
    assert 'groupHead(t("map.legend_show_group"), LEGEND_SHOW_KEY, "show-fold",' in legend
    assert "if (legendOpen(LEGEND_SHOW_KEY)) lists.push(legendList([bordersToggle()," in legend
    # the chosen tiles, the route's ends and the build's states have no box: their lines keep its
    # room, so the signs and the words line up with the tiles' lines
    assert 'items.push(legendRow("legend-selected", t("map.legend_selected")));' in legend
    assert 'items.push(legendRow("legend-route-end", t("map.legend_route_ends")));' in legend
    # the zones' levels fold away under their title, remembered (2026-09-26)
    assert 'const LEGEND_ZONES_KEY = "osxp.mapLegendZones";' in map_js
    assert 'groupHead(t("map.legend_zones"), LEGEND_ZONES_KEY, "zones-fold",' in legend
    assert "keepOpen(key, !open);" in _function_body(shared, "groupHead"), "one chevron for both"
    assert "if (legendOpen(LEGEND_ZONES_KEY)) lists.push(legendList(levels.map(" in legend
    assert "rotate(-45deg)" in rules[".legend-fold.is-closed::before"]
    assert "legend-row" not in map_js


def test_a_step_that_reports_nothing_moves_by_its_time() -> None:
    """The mesh, the masks, the DSF report nothing but their end: Terrain sat at 56 % for forty
    seconds, then jumped (a user, 2026-09-29). A running node that has said nothing moves by the
    time since it started against its weight, the seconds its rule takes on this computer, by the
    engine's rule (``sched.costs.timed_fraction``); the tile's line says the time it has left,
    or that it is longer than usual. A read that answers late keeps the start the page saw."""
    from orthostudio.sched.costs import timed_fraction

    samples = [(0, 10), (5, 10), (8.5, 10), (10, 10), (20, 10), (50, 10), (3, 0)]
    mesh = {"role": "mesh", "status": "running", "fraction": 0, "weight": 20, "startedMs": 1000}
    vectors = {"role": "vectors", "status": "done", "fraction": 1, "weight": 10}
    terrain = {"status": "running", "fraction": 0.3, "message": "",
               "nodes": {"+46+006/vectors": vectors, "+46+006/mesh": mesh}}  # fmt: skip
    tile = {"tile": "+46+006", "steps": {"terrain": terrain}}
    job = {"status": "running", "install": True, "tiles": [tile]}
    old = {"tiles": [{"tile": "+46+006", "steps": {"terrain": {"message": "meshing",
        "messageNode": "+46+006/mesh", "nodes": {
        "+46+006/mesh": {**mesh, "startedMs": 500}}}}}]}  # fmt: skip
    fresh = {"tiles": [{"tile": "+46+006", "steps": {"terrain": {"status": "running",
        "fraction": 0.2, "nodes": {"+46+006/mesh": {**mesh, "startedMs": 4000}}}}}]}  # fmt: skip
    got = _node_json(
        "app.js",
        f"(() => {{ const job = {json.dumps(job)}; const tile = job.tiles[0];"
        f" const out = {{ timed: {json.dumps(samples)}.map(([e, w]) => m.timedFraction(e, w)) }};"
        " out.at11 = m.stepTotals(tile.steps.terrain, 11000).fraction;"
        " m.advanceSteps(job, 11000); out.step11 = tile.steps.terrain.fraction;"
        " out.line11 = m.tileActivity(job, tile, 11000);"
        " out.line51 = m.tileActivity(job, tile, 51000);"
        f" const fresh = {json.dumps(fresh)}; m.keepLive(fresh, {json.dumps(old)}, 11000);"
        " out.kept = fresh.tiles[0].steps.terrain.nodes['+46+006/mesh'].startedMs;"
        " out.moved = fresh.tiles[0].steps.terrain.fraction;"
        " const t = fresh.tiles[0].steps.terrain; out.line = [t.messageNode, t.message];"
        " return out; })()",
    )
    assert got["timed"] == pytest.approx([timed_fraction(e, w) for e, w in samples])
    # vectors done (10 of 30 s), the mesh 10 s into its 20: half of it
    assert got["at11"] == pytest.approx((10 + 20 * 0.5) / 30)
    assert got["step11"] == pytest.approx(got["at11"])  # the clock moves the step
    assert got["line11"] == [{"step": "terrain", "words": "meshing the terrain, about 10 s to go"}]
    assert got["line51"] == [{"step": "terrain", "words": "meshing the terrain, longer than usual"}]
    # the read came late, its start 3.5 s after the one the page saw: the page's stays
    assert got["kept"] == 500
    assert got["moved"] == pytest.approx(timed_fraction(10.5, 20.0))
    assert got["line"] == ["+46+006/mesh", "meshing"]  # the line the read does not carry


def test_a_waiting_imagery_says_what_it_waits_for() -> None:
    """Both tiles were done up to Coast, and the first Imagery said "pending" for a long while on
    Windows: it waited for its DSF, shown under Assembly, and the second waits for the first's
    images (one tile downloads at a time). A user, 2026-09-15."""
    running_dsf = {
        "assembly": {
            "status": "running",
            "nodes": {"+46+006/BI16/dsf": {"role": "dsf", "status": "running"}},
        }
    }
    first = {
        "tile": "+46+006",
        "steps": {"imagery": {"status": "pending", "nodes": {}}, **running_dsf},
    }
    job = {"status": "running", "install": True, "tiles": [first]}
    done_dsf = {
        "assembly": {
            "status": "running",
            "nodes": {"+46+007/BI16/dsf": {"role": "dsf", "status": "done"}},
        }
    }
    second = {
        "tile": "+46+007",
        "steps": {"imagery": {"status": "pending", "nodes": {}}, **done_dsf},
    }
    downloading = {
        "tile": "+46+006",
        "steps": {"imagery": {"status": "running", "fraction": 0.2, "nodes": {}}},
    }
    job2 = {"status": "running", "install": True, "tiles": [downloading, second]}
    alone = {"tile": "+46+008", "steps": {"imagery": {"status": "pending", "nodes": {}}}}
    got = _node_json(
        "app.js",
        f"[m.stepView({json.dumps(job)}, {json.dumps(first)}, 'imagery'), "
        f"m.stepView({json.dumps(job2)}, {json.dumps(second)}, 'imagery'), "
        f"m.stepView({json.dumps(job)}, {json.dumps(alone)}, 'imagery').text, "
        f"m.tileActivity({json.dumps(job)}, {json.dumps(first)}), "
        f"m.tileActivity({json.dumps(job2)}, {json.dumps(second)}), "
        f"m.tileActivity({json.dumps(job)}, {json.dumps(alone)})]",
    )
    # the cell says "pending" and its tooltip why; the tile's line says what runs, or why it waits
    assert got[0]["text"] == "pending" and got[0]["help"] == "waits for the DSF (Assembly)"
    assert got[1]["help"] == "waits for the images of +46+006"
    assert got[2] == "pending"
    assert got[3] == [{"step": "assembly", "words": "writing the X-Plane terrain"}]
    assert got[4] == [{"step": "imagery", "words": "waits for the images of +46+006"}]
    assert got[5] == []


def test_the_line_of_what_a_tile_does_is_set_aside_ready_to_come_back() -> None:
    """The line under a tile's steps that said in words what it was doing (``tileActivity``) was
    too much to read on every tile (a user, 2026-10-02): no row draws it, and the words stay in
    each running bar's tooltip. Its code stays, commented, as it was made the same day: in every
    row, one line high, a no-break space while nothing of the tile runs (shown only while a step
    ran, it had made the rows grow and shrink), a longer phrase ending in an ellipsis."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    rows = _function_body(app_js, "updateTileRows")
    live = [ln for ln in rows.splitlines() if not ln.strip().startswith("//")]
    assert not [ln for ln in live if "tile-activity" in ln or "updateActivity(" in ln]
    row = 'const row = h("div", { class: "tile-row" }, h("span", { class: "tile-name" }, tile.tile)'
    assert f"{row}, steps);" in rows
    # ready to come back: the commented lines, and the function they call
    assert '// const activity = h("div", { class: "tile-activity" }, "\\u00a0");' in rows
    assert f"// {row}, steps, activity);" in rows
    assert "// updateActivity(v.activity.get(tile.tile), job, tile);" in rows
    line = _function_body(app_js, "updateActivity")
    assert ".hidden" not in line
    assert 'if (!parts.length) line.append("\\u00a0");' in line
    assert 'line.title = parts.length ? line.textContent : "";' in line
    css = (UI / "styles.css").read_text(encoding="utf-8")
    rule = re.search(r"\n\.tile-activity \{(.*?)\}", css, re.S)
    assert rule is not None
    for prop in ("white-space: nowrap;", "overflow: hidden;", "text-overflow: ellipsis;"):
        assert prop in rule.group(1)
    assert "min-width: 0;" in rule.group(1)  # a grid item would widen the row to the phrase


def test_two_squares_with_the_same_answer_are_not_called_different() -> None:
    """The Plan said "the chosen squares differ" for squares that did not (a user, 2026-09-18).

    Two choices are the same answer when their key is: the key of a named look is its name, since
    its numbers are never read, and the order of an object's keys never matters.
    """
    calls = ", ".join(
        [
            "m.photoKey(null)",
            "m.photoKey({look: null, brightness: 0, contrast: 0, saturation: 0})",
            'm.photoKey({look: "softer", brightness: 0, contrast: 0, saturation: 0})',
            'm.photoKey({saturation: -0.4, look: "softer", contrast: 0.2, brightness: 0})',
            'm.photoKey({look: "custom", brightness: 0, contrast: 0, saturation: -0.4})',
            'm.photoKey({saturation: -0.4, contrast: 0, brightness: 0, look: "custom"})',
            'm.photoKey({look: "custom", brightness: 0, contrast: 0, saturation: -0.35})',
        ]
    )
    empty, none, named, named_other_order, custom, custom_other_order, custom_other = _node_json(
        "geo.js", f"[{calls}]"
    )
    assert empty == none == ""  # nothing set: the level above applies
    assert named == named_other_order  # a named look ignores the numbers beside it
    assert custom == custom_other_order  # and the key order never matters
    assert custom != custom_other and custom != named


def test_a_folder_under_the_home_is_written_with_a_tilde() -> None:
    """The page showed "/Users/hap/X-Plane 12" in the status bar, in the Library and in Settings.

    It is longer to read than it needs to be, and it carries the name of whoever runs OrthoStudio
    XP into every picture they post with a report (2026-09-19). What the engine is asked to open or
    to save is still the path itself: only what is read is shortened.
    """
    calls = ", ".join(
        [
            'm.homely("/Users/pilot/X-Plane 12")',  # before the status says, nothing is assumed
            '(m.setUserHome("/Users/pilot"), m.homely("/Users/pilot/X-Plane 12"))',
            'm.homely("/Users/pilot")',
            'm.homely("/Users/pilotage/X-Plane 12")',  # the home is a folder, not a prefix
            'm.homely("/Volumes/Scenery/tiles")',
            '(m.setUserHome("C:\\\\Users\\\\pilot"),'
            ' m.homely("C:\\\\Users\\\\pilot\\\\X-Plane 12"))',
        ]
    )
    unknown, under, itself, alike, elsewhere, windows = _node_json("i18n.js", f"[{calls}]")
    assert unknown == "/Users/pilot/X-Plane 12"
    assert under == "~/X-Plane 12" and itself == "~"
    assert alike == "/Users/pilotage/X-Plane 12" and elsewhere == "/Volumes/Scenery/tiles"
    assert windows == "~\\X-Plane 12"


def test_the_legend_says_when_this_machine_has_no_airports() -> None:
    """A user ticked Airports on a machine without X-Plane's apt.dat, nothing came, and he had to
    ask why (2026-09-20). The request answers 503 there; the legend now says so instead of
    leaving the box ticked over an empty map."""
    js = (UI / "map.js").read_text(encoding="utf-8")
    call = js[js.index("icao_only=true") :]  # the request itself, not the comment above it
    fail = call[call.index(".catch(") : call.index(".finally(")]
    assert "missing = true" in fail and "renderLegend()" in fail
    # and it stops saying it the moment airports do come back
    ok = call[call.index(".then(") : call.index(".catch(")]
    assert "missing = false" in ok
    for key in ("map.airports_missing", "map.airports_missing_hint"):
        assert f'"{key}"' in js, key


def test_a_browser_only_system_is_told_at_the_top_of_the_page() -> None:
    """The doctor's window check said it at the foot of the page, behind a fold nobody opens (a
    user asked, 2026-09-20). It is said once at the top too, in the reader's own words, and stays
    away once put away."""
    js = (UI / "app.js").read_text(encoding="utf-8")
    note = js[js.index("function renderWindowNote") : js.index("function renderEngineBanner")]
    assert "browser_only" in note and "details.install" in note  # what the doctor found
    assert 'pageKeep(WINDOW_NOTE_KEY, "1")' in note  # put away, it stays away
    assert "app.window_browser_only" in note
    # a WebView2 too old to start the window is told so, with both versions: Microsoft's installer
    # then has to be run as administrator (a Shadow PC, 2026-10-01)
    assert "details?.webview2_found" in note and "app.window_webview2_old" in note
    i18n = (UI / "i18n.js").read_text(encoding="utf-8")
    words = [ln for ln in i18n.splitlines() if '"app.window_webview2_old"' in ln]
    assert len(words) == 2  # French and English
    assert all("{found}" in w and "{needed}" in w for w in words)
    # put away it must still be findable, so it says where it stays before it goes
    assert "app.window_browser_only_again" in note
    # the banner of problems still has its say: this only shows when there is nothing else
    assert "renderWindowNote();" in js[js.index("function renderEngineBanner") :]
    css = (UI / "styles.css").read_text(encoding="utf-8")
    assert ".window-note {" in css and "--warn" not in css[css.index(".window-note {") :][:200]


def test_a_check_that_failed_is_said_at_the_top_of_the_page() -> None:
    """Triangle4XP missing makes every build impossible, and a red pill at the foot of the page
    was the only sign of it (a user asked, 2026-09-20). What stops you belongs where you are."""
    js = (UI / "app.js").read_text(encoding="utf-8")
    banner = js[js.index("function renderEngineBanner") :]
    banner = banner[: banner.index("\nfunction ", 10)]
    assert "failedChecks()" in banner and "failed.map(checkSentence)" in banner
    # loud, like the other things that stop you: the same banner, not the quiet note
    assert "window-note" not in banner
    # and it gives the way to what failed, rather than leaving the user to find the foot
    assert "app.checks_failed_show" in banner and "showChecks" in banner
    # the list stays open when the status bar is drawn again
    assert "{ open: opened }" in _function_body(js, "renderStatus")
    # it yields to what is more urgent: an engine that cannot answer says so first
    assert banner.index("app.engine_error") < banner.index("failed.map(checkSentence)")


def test_the_banner_says_each_failed_check_in_the_page_s_words() -> None:
    """The banner gave the checks' own names, the program's, in English: "… is not working:
    disk." on a French page whose data folder's disk was unplugged, "store" for a cache a newer
    version wrote (a campaign, 2026-10-25). Each check that can fail has a sentence of its own,
    in both languages; the four that only warn or skip keep the old sentence should one ever
    fail. The banner follows a change of language at once, as the rest of the page does."""
    doctor = (Path(__file__).resolve().parents[1] / "src" / "orthostudio" / "doctor.py").read_text(
        encoding="utf-8"
    )
    names = set(re.findall(r'Check\(\s*"(\w+)"', doctor))
    never_fail = {"xplane", "architecture", "window", "chunks"}
    assert never_fail < names
    js = (UI / "app.js").read_text(encoding="utf-8")
    sentence = _function_body(js, "checkSentence")
    for name in sorted(names - never_fail):
        assert f'case "{name}":' in sentence, name
    for name in never_fail:
        assert f'case "{name}":' not in sentence, name
    assert 'default:\n      return t("app.checks_failed", { list: check.name });' in sentence
    # the disk check fails for two reasons, said apart
    assert 'd.exists === false\n        ? t("check.disk_missing")' in sentence
    assert "check.disk_full" in sentence
    tables = _i18n_tables()
    for key in ("check.disk_missing", "check.disk_full", "check.store", "check.junctions"):
        for lang in ("fr", "en"):
            assert tables[lang][key].endswith("."), (lang, key)
    for lang in ("fr", "en"):
        assert "{free}" in tables[lang]["check.disk_full"], lang
    # no name of the program's in what it says
    for lang, words in (("fr", r"\b(disk|store|chunks)\b"), ("en", r"\b(store|chunks)\b")):
        for key, text in tables[lang].items():
            if key.startswith("check."):
                assert not re.search(words, text), (lang, key)
    # a change of language writes the banner again (it stayed in the other one)
    assert "renderEngineBanner();" in _function_body(js, "rerenderAll")


def test_the_map_leaves_room_for_the_status_bar_under_it() -> None:
    """The map ends above the status bar, so that the bottom of its legend shows."""
    css = (UI / "styles.css").read_text(encoding="utf-8")
    rule = css[css.index(".plan-map {") : css.index("@media (max-width: 960px) { .plan-map")]
    assert "var(--statusbar-h)" in rule  # the bar at the foot has its room
    assert "var(--map-top" in rule  # and so has whatever stands above the map
    # the page keeps a few pixels free, so it does not scroll when the zoom rounds sizes up
    under_map = int(re.search(r"var\(--statusbar-h\) - (\d+)px", rule)[1]) - 2  # its frame's
    foot = re.search(r"\.main:has\(> \.screen[^{]+\{[^}]*padding-bottom: (\d+)px", css)
    assert int(foot[1]) <= under_map - 4
    # the map is as wide with a scrollbar as without, so Build and Live show the same
    assert "padding-inline: var(--side) calc(var(--side) - (100vw - 100%));" in css

    js = (UI / "app.js").read_text(encoding="utf-8")

    def body(name: str) -> str:
        start = js.index(f"function {name}")
        return js[start : js.index("\nfunction ", start + 1)]

    measure = body("measureMapTop")
    assert ".plan-flow" in measure  # not the map: .map-col sticks to the top as the page scrolls
    assert "offsetParent === null" in measure  # a hidden screen measures zero and is not written
    # the title sticks with the map, so neither moves when the page scrolls
    assert 'y(".map-wrap") - y(".map-col")' in measure
    assert "margin-top: var(--map-head" in css  # the column starts where the map does
    # and its cards scroll away there too, in Build and in Live
    assert '.plan-steps::before { content: ""; flex: none; position: sticky;' in css
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    side = html[html.index('class="map-col"') : html.index('id="map-wrap"')]
    assert 'id="plan-title"' in side
    # one line over the map, as high on Live's page
    assert ".map-col > .screen-head { display: flex; flex-wrap: wrap;" in css
    title = dict(_css_rules(css))[".screen-head > h1, .screen-head > h2"]
    assert "line-height: var(--control-h);" in title  # at the same height on every tab
    # called where the page changes above the map, rather than watched: a ResizeObserver on a
    # screen still hidden never reported it being shown (measured, 2026-09-20)
    assert "measureMapTop();" in body("showScreen")
    assert "measureMapTop();" in body("renderEngineBanner")


def test_the_final_report_folds_before_it_runs_out_of_room() -> None:
    """Its three columns cannot go below 740px: 170 + 330 + 200, and two 20px gutters. Beside the
    260px job list, inside the report's own border and the page's padding, that asks for 1070px of
    window, and it folded only under 920: from 920 to 1070 it pushed the page wider than the
    window, and the decisions were cut off at the right (a user, at the smallest window the app
    allows, 2026-09-20).

    The room it needs is read back from the stylesheet rather than written down here, so that
    narrowing a column or widening the job list moves the fold with it."""
    css = (UI / "styles.css").read_text(encoding="utf-8")
    grid = css[css.index(".report-grid {") :][:220]
    columns = [int(px) for px in re.findall(r"minmax\((\d+)px", grid)]
    gap = int(re.search(r"gap: \d+px (\d+)px", grid).group(1))
    assert len(columns) == 3, columns
    beside = int(re.search(r"\.cols-works \{ grid-template-columns: (\d+)px", css).group(1))
    between = int(re.search(r"^\.cols \{[^}]*gap: (\d+)px", css, re.MULTILINE).group(1))
    page = int(re.search(r"--pad: (\d+)px", css).group(1))
    side = int(re.search(r"--card-pad: \d+px (\d+)px", css).group(1))
    report = side * 2 + 2  # .report: its padding either side, and its border

    needs = sum(columns) + gap * 2 + report + beside + between + page * 2
    folds_at = int(re.search(r"@media \(max-width: (\d+)px\) \{ \.report-grid", css).group(1))
    assert folds_at >= needs, (
        f"three columns need {needs}px of window, folded only under {folds_at}"
    )


def test_the_three_tools_at_the_top_right_are_one_height() -> None:
    """Quit took its height from .btn-small, which sets a minimum and not a height: 24px against
    the 26px of the language select and the theme button beside it, so it stood 1px inside them.
    Invisible on macOS, plain on Windows. Giving all three `height: 26px` was not enough there:
    the rule sat above `.btn`, which Quit also carries and which sets a min-height of its own, so
    a single class lost on source order; and a `<select>` is drawn by the engine, which gives it
    metrics of its own. The rule is scoped to the bar, so it wins, and holds the height on both
    sides (a user, twice, 2026-09-20)."""
    css = (UI / "styles.css").read_text(encoding="utf-8")
    start = css.index(".topbar-tools .tool-select")
    rule = css[start : css.index("}", start)]
    head = rule[: rule.index("{")]
    assert ".quit-btn" in head, "Quit is sized apart from the tools beside it"
    # two classes deep, so it beats `.btn` whatever the order of the file
    assert head.count(".topbar-tools ") == 3
    for held in (
        "height: var(--control-h)",
        "min-height: var(--control-h)",
        "max-height: var(--control-h)",
    ):
        assert held in rule, held
    # and no line-height of its own: pinning the line box to the font's exact height left Quit's
    # label standing off its own icon on Windows, where the font is not the Mac's (2026-09-21)
    assert "line-height" not in rule
    assert css.index(".btn {") > start  # and the rule it has to beat really does come later


def test_quits_label_stands_on_its_icon() -> None:
    """On Windows, Quit's label stood under its icon, with more room on its left than on its right
    (a user, 2026-10-04). Segoe UI sets its letters lower in their line than the Mac's font: the
    label's box is trimmed to its capitals and its line, which the flex centring puts on the middle
    of the icon's box. The icon's ring, 15.8 units high with its stroke, is taller than the 14.5 of
    the 12px label's capitals: drawn in the middle of its box, it hung 0.7px below the text, and
    the same user saw that at once on his Mac. It sits on the baseline now, as a round letter does,
    its middle 0.5 unit above the box's. Its margin inside its box widened the left: the right
    takes as much."""
    css = (UI / "styles.css").read_text(encoding="utf-8")
    drawn = next(line for line in css.splitlines() if line.startswith(".icon-quit {"))
    d = re.search(r"<path d='([^']+)'", drawn)
    assert d is not None
    # the stem from its top down, then the ring through both ends of a chord, its centre below
    m = re.fullmatch(
        r"M12 ([\d.]+)v([\d.]+)M([\d.]+) ([\d.]+)a([\d.]+) \5 0 1 0 ([\d.]+) 0", d.group(1)
    )
    assert m is not None, d.group(1)
    top, stem, _x, chord_y, radius, chord = (float(v) for v in m.groups())
    centre = chord_y + (radius**2 - (chord / 2) ** 2) ** 0.5
    assert abs(centre - 11.5) < 0.05, centre
    # the stem as it was drawn, into the ring and stopping short of its centre
    assert abs(top + stem - (centre - 0.2)) < 0.05, (top, stem, centre)
    rules = dict(_css_rules((UI / "styles.css").read_text(encoding="utf-8")))
    assert "padding: 0 8px 0 6px;" in rules[".topbar-tools .quit-btn"]
    label = rules[".topbar-tools .quit-btn > [data-i18n]"]
    assert "text-box-trim: trim-both;" in label and "text-box-edge: cap alphabetic;" in label


def test_a_setting_can_be_found_by_name_or_by_its_ortho4xp_name() -> None:
    """The questions are laid out in two CSS columns, so the tenth of them sits halfway down the
    right-hand one: a user with the page in English looked for "How much of the photo on lakes and
    rivers?", read the page from the top, and never reached it (2026-09-20). The window has no
    Find to jump there either. A search box filters instead of highlighting, which no Find does:
    what does not match leaves the column flow and the rest gathers at the top."""
    html = (UI / "index.html").read_text(encoding="utf-8")
    assert 'id="settings-search"' in html
    assert 'data-i18n-placeholder="settings.search_ph"' in html
    tables = _i18n_tables()
    for lang in ("en", "fr"):
        for key in ("settings.search", "settings.search_ph", "settings.search_found"):
            assert tables[lang][key], f"{lang} is missing {key}"

    code = (UI / "settings.js").read_text(encoding="utf-8")
    # drawn, then filtered, then the focus and the scroll put back: filtering moves the page
    body = _function_body(code, "renderSettingsView")
    assert body.index("renderExperts(") < body.index("applySearch(") < body.index("restoreFocus(")
    filt = _function_body(code, "searchFilter")
    assert ".question" in filt and ".gen-field" in filt  # both the questions and the experts
    assert "expert-group" in filt  # a group with nothing left in it hides its title too
    assert "searchFilter(parts, words)" in _function_body(code, "applySearch")

    got = _node_json(
        "settings.js",
        """(() => {
          const w = m.searchWords;
          const hit = (text, q) => m.matchesSearch(text, w(q));
          return {
            accents: w("Rivières"),
            plural: w("rivers"),
            short: w("gps"),
            words: w("  photo   lakes "),
            singular: hit("Simplify lake and river outlines", "rivers"),
            ortho4xp: hit("Smallest pond drawn as water min_area", "min_area"),
            accented: hit("Quelle part de la photo sur les lacs et les rivières ?", "rivieres"),
            both: hit("How much of the photo on lakes and rivers?", "photo lakes"),
            one_word_missing: hit("How much of the photo on lakes and rivers?", "photo runway"),
            empty: w(""),
          };
        })()""",
    )
    assert got == {
        "accents": ["riviere"],  # accents folded, and the plural s dropped
        "plural": ["river"],
        "short": ["gps"],  # too short to lose its s: "gps" is not "gp"
        "words": ["photo", "lake"],
        "singular": True,
        "ortho4xp": True,
        "accented": True,
        "both": True,
        "one_word_missing": False,  # every word has to be found
        "empty": [],
    }


def test_the_page_finds_its_own_text_because_the_window_has_no_find() -> None:
    """Since 0.1.8 the app opens in a window of its own: neither WKWebView nor WebView2 carries a
    Find, and pywebview's Edit menu is Cut, Copy, Paste and Select All only. A user who reached a
    setting with Cmd+F in the browser found the key dead (2026-09-20). In a browser the key is
    left alone: its own Find does more than this one."""
    html = (UI / "index.html").read_text(encoding="utf-8")
    for el in ("find-bar", "find-input", "find-count", "find-prev", "find-next", "find-close"):
        assert f'id="{el}"' in html
    tables = _i18n_tables()
    for lang in ("en", "fr"):
        for key in ("find.label", "find.count", "find.none", "quit.stopped_text_window"):
            assert tables[lang][key], f"{lang} is missing {key}"
    # the window has no tab to close, and said so until 0.1.8
    assert "tab" not in tables["en"]["quit.stopped_text_window"]
    assert "onglet" not in tables["fr"]["quit.stopped_text_window"]

    code = (UI / "find.js").read_text(encoding="utf-8")
    # nothing is written into the page: app.js draws its screens again and compares what it drew,
    # so matches wrapped in <mark> would be torn out from under the reader. The prose of the
    # module says all this, so only what it runs is read here.
    runs = "\n".join(
        line for line in code.splitlines() if not line.lstrip().startswith(("//", "*", "/*"))
    )
    assert "innerHTML" not in runs and "<mark" not in runs
    assert "CSS.highlights" in code and "new Highlight(" in code
    assert "window.find?.(" in code  # where the highlight API is missing
    assert "::highlight(osxp-find)" in (UI / "styles.css").read_text(encoding="utf-8")

    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert "window.pywebview" in _function_body(app_js, "inOwnWindow")
    assert "bindFindKeys();" in _function_body(app_js, "boot")
    assert "findForget();" in _function_body(app_js, "showScreen")

    got = _node_json(
        "find.js",
        """(() => {
          const text = (s) => ({nodeType: 3, nodeValue: s, childNodes: []});
          const el = (tag, kids, extra = {}) =>
            ({nodeType: 1, tagName: tag, childNodes: kids, ...extra});
          const classes = (names) => ({contains: (name) => names.split(" ").includes(name)});
          globalThis.document = {
            createRange: () => ({
              setStart(node, at) { this.startContainer = node; this.from = at; },
              setEnd(node, at) { this.to = at; },
            }),
          };
          const tree = el("DIV", [
            text("The Copernicus relief"),
            el("SCRIPT", [text("copernicus in a script")]),
            el("P", [text("copernicus twice: copernicus")], {hidden: false}),
            el("P", [text("hidden copernicus")], {hidden: true}),
            el("DETAILS", [text("body copernicus")], {open: false, querySelector: () => null}),
            el("DIV", [text("folded copernicus")], {classList: classes("fold-body is-folded")}),
            el("DIV", [text("open copernicus")], {classList: classes("fold-body")}),
            el("DIV", [el("BUTTON", [text("Copernicus")])],
              {classList: classes("map-legend is-folded")}),
          ]);
          const found = m.findRanges(tree, "copernicus");
          return {
            hits: found.length,
            offsets: found.map((r) => [r.from, r.to]),
            words: found.map((r) => r.startContainer.nodeValue),
            nothing: m.findRanges(tree, "").length,
          };
        })()""",
    )
    assert got == {
        # the script, the hidden paragraph, the closed details and a list folded away under its
        # title (Live's Settings) are not read; the folded legend's button is shown
        "hits": 5,
        "offsets": [[4, 14], [0, 10], [18, 28], [5, 15], [0, 10]],
        "words": ["The Copernicus relief"]
        + ["copernicus twice: copernicus"] * 2
        + ["open copernicus", "Copernicus"],
        "nothing": 0,
    }


def test_a_build_that_stopped_short_offers_to_be_built_again() -> None:
    """The engine has had POST /api/jobs/{id}/retry all along, and the page called it from one
    place only: a button inside an error card, drawn for the handful of codes that carry the
    action "retry" (network, missing textures, OSM mirror, elevation). A build that failed for
    any other reason, or was stopped, offered nothing at all (a user, 2026-09-20). The button now
    sits in the job's own header, beside Stop, and is left out only where there is nothing to
    redo: a build under way, and one that finished with everything built."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    head = _function_body(app_js, "buildJobView")
    assert "onclick: retryJob" in head and 't("works.again")' in head
    assert "v.again, v.stop" in head  # beside Stop, before it: Stop is the dangerous one
    update = _function_body(app_js, "updateJobView")
    rule = 'v.again.hidden = active || (job.status === "done" && !(job.errors || []).length);'
    assert rule in update
    tables = _i18n_tables()
    for lang in ("en", "fr"):
        assert tables[lang]["works.again"] and tables[lang]["works.again_help"]


def test_the_usgs_relief_at_one_arc_second_is_offered_too() -> None:
    """A user on X-Plane.Org asked for the USGS NED at 1 arc-second, saying it reaches Canada.
    It does: only the 1/3" layer stops at the border (the 1" answers for the United States,
    Canada, Mexico and Alaska, probed 2026-09-20), and the engine has read `NED1` all along.
    The list offered the 1/3" one alone, and the refusal claimed the USGS is the United States."""
    from orthostudio.config import Settings
    from orthostudio.config.overrides import to_build_overrides

    chosen = Settings.model_validate({"essential": {"relief": {"source": "usgs1"}}})
    assert to_build_overrides(chosen)["custom_dem"] == "NED1"

    code = (UI / "settings.js").read_text(encoding="utf-8")
    assert '{ value: "usgs1", label: t("settings.q.relief_usgs1")' in code
    assert 'relief === "usgs1"' in code  # and the Plan says which relief a build will use
    assert 'relief === "usgs1"' in (UI / "app.js").read_text(encoding="utf-8")  # so does Works

    tables = _i18n_tables()
    for lang in ("en", "fr"):
        for key in (
            "settings.q.relief_usgs1",
            "settings.q.relief_usgs1_note",
            "plan.s.relief_usgs1",
            "works.relief_usgs1",
        ):
            assert tables[lang][key], f"{lang} is missing {key}"
    # the note warns what the measurement showed: over Canada it was drawn from contour lines
    assert "contour" in tables["en"]["settings.q.relief_usgs1_note"]
    assert "courbes de niveau" in tables["fr"]["settings.q.relief_usgs1_note"]
    # and the refusal no longer sends a Canadian user away from a layer that covers them
    i18n = (UI / "i18n.js").read_text(encoding="utf-8")
    assert "the USGS covers the United States only" not in i18n
    assert 'c.source === "NED1" ? "North America" : "the United States"' in i18n


def test_settings_are_where_the_next_plan_starts_and_nothing_more() -> None:
    """Settings hold where a plan starts; the Plan on screen is this build's and is never written
    over, in either direction.

    Saving put the settings' source and detail level back into the Plan, so a user who chose Bing
    there, changed only the relief in Settings and saved, built his tile with the source of the
    settings and was never told (2026-09-20). Narrowing that to the settings a save had really
    changed was not enough: changing the source on purpose, for the builds to come, still moved
    the plan already set up on screen (the next day).

    And the traffic went the other way too: starting a build wrote the Plan's source and level
    into the settings, so the "default" followed the last build. It no longer does. The Plan
    takes the settings when the page opens, and that is the whole of it."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    save = _function_body(app_js, "saveSettings")
    assert "renderProviders();" in save  # the list of sources, never the one the Plan shows
    assert '$("zl-select")' not in save
    assert "planChanged();" in save  # the cost is worked out again with what was saved
    # nothing of the three attempts at making the two screens talk is left
    for gone in ("sourceChanged", "planSourceChosen", "persistSettings"):
        assert gone not in app_js, gone
    assert "renderUnsaved();" in _function_body(app_js, "renderPlanSettings")

    # the Plan starts from the settings, and only there
    assert "state.settings?.essential?.provider" in _function_body(app_js, "renderSourceOptions")
    assert "state.settings?.essential?.zoom_level" in _function_body(app_js, "renderZlOptions")


def _zoom_control(scales: bool, platform: str = "Win32") -> Any:
    """``bindZoom`` with its control, in a window that scales the page (``scales``) or not, on a
    system (``platform``): what the control shows and asks of the window as it is clicked."""
    script = """
    Object.defineProperty(globalThis, "navigator", {
      value: { platform: "@PLATFORM@" }, configurable: true,
    });
    const store = {};
    globalThis.localStorage = {
      getItem: (k) => (k in store ? store[k] : null),
      setItem: (k, v) => { store[k] = v; },
      removeItem: (k) => { delete store[k]; },
    };
    globalThis.document = { addEventListener: () => {} };
    const asked = [];
    const setZoom = async (f) => { asked.push(f); return @SCALES@; };
    globalThis.window = { pywebview: { api: { set_zoom: setZoom } }, addEventListener: () => {} };
    const button = () => {
      const b = { dataset: {}, title: "", textContent: "", attrs: {}, click: null };
      b.setAttribute = (k, v) => { b.attrs[k] = v; };
      b.addEventListener = (type, fn) => { if (type === "click") b.click = fn; };
      return b;
    };
    const parts = { out: button(), level: button(), in: button() };
    const having = { "[data-i18n-title]": "i18nTitle", "[data-i18n-aria-label]": "i18nAriaLabel" };
    const box = {
      hidden: true,
      querySelector: (sel) => parts[/data-zoom='(\\w+)'/.exec(sel)[1]],
      querySelectorAll: (sel) => Object.values(parts).filter((b) => having[sel] in b.dataset),
    };
    const tick = () => new Promise((r) => setTimeout(r, 0));
    import("./zoom.js").then(async (m) => {
      const refresh = m.bindZoom(() => {}, box);
      await tick();
      const seen = [[box.hidden, parts.level.textContent]];
      for (const part of ["in", "in", "level", "out"]) {
        parts[part].click();
        await tick();
        seen.push([part, parts.level.textContent]);
      }
      process.stdout.write(JSON.stringify({
        seen, asked, saved: store["osxp.zoom"] ?? null, refresh: typeof refresh,
        titles: [parts.out.title, parts.level.title, parts.in.title],
        aria: parts.in.attrs["aria-label"], keys: parts.in.dataset,
      }));
    });
    """
    script = script.replace("@PLATFORM@", platform).replace("@SCALES@", str(scales).lower())
    return _run_node(script)


def test_the_zoom_control_shows_once_pywebview_has_made_the_pages_functions_for_good() -> None:
    """On a Mac the control showed at one start in two (2026-10-03). As the window opens, the
    opening page hands over to the engine's at once, and pywebview's making of the page's
    functions for the opening page can land in the engine's page: they are then made twice, and a
    question asked in between finds no function yet, or has its answer sent to the object made
    after it. The window is asked again each time pywebview says its functions are ready."""
    script = """
    globalThis.localStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
    globalThis.document = { addEventListener: () => {} };
    const ready = [];
    globalThis.window = {
      addEventListener: (type, fn) => { if (type === "pywebviewready") ready.push(fn); },
    };
    const box = { hidden: true, querySelector: () => null, querySelectorAll: () => [] };
    const tick = () => new Promise((r) => setTimeout(r, 0));
    const remade = async (api) => {
      window.pywebview = { api };
      for (const fn of ready) fn();
      await tick();
    };
    import("./zoom.js").then(async (m) => {
      const seen = [];
      // the opening page's object, its functions not made yet
      window.pywebview = { api: {} };
      m.bindZoom(() => {}, box);
      await tick();
      seen.push(box.hidden);
      // its functions made, but the answer goes to an object made after it: never answered
      await remade({ set_zoom: () => new Promise(() => {}) });
      seen.push(box.hidden);
      // the engine's page's own, for good
      await remade({ set_zoom: async () => true });
      seen.push(box.hidden);
      process.stdout.write(JSON.stringify(seen));
    });
    """
    assert _run_node(script) == [True, True, False]


def test_the_zoom_shows_its_level_and_steps_at_the_foot_of_the_page() -> None:
    """A user on an ultrawide screen, whose text was too small, asked for a way to make it bigger:
    the zoom was there, on keys nothing showed (TinkerNZ, 2026-10-03). The window's zoom has a
    control in the status bar (minus, the level, plus), whose level brings it back to 100 %; its
    help names the keys, and it shows once the window has said it scales the page."""
    got = _zoom_control(True)
    assert got["seen"] == [
        [False, "100%"],  # shown, at the size the window was left at
        ["in", "110%"],
        ["in", "125%"],
        ["level", "100%"],
        ["out", "90%"],
    ]
    assert got["asked"] == [1, 1.1, 1.25, 1, 0.9]  # the window does the scaling
    assert got["saved"] == "0.9"  # and the next start opens there
    titles = ["Zoom out (Ctrl+minus)", "Back to 100% (Ctrl+0)", "Zoom in (Ctrl+plus)"]
    assert got["titles"] == titles
    assert got["aria"] == "Zoom in (Ctrl+plus)"
    # the page's language changing writes them again (i18n.js applyStatic, app.js rerenderAll)
    assert got["keys"] == {"i18nTitle": "app.zoom_in", "i18nAriaLabel": "app.zoom_in"}
    assert got["refresh"] == "function"
    mac = _zoom_control(True, "MacIntel")["titles"]
    assert mac == ["Zoom out (\u2318\u2212)", "Back to 100% (\u23180)", "Zoom in (\u2318+)"]
    html = (UI / "index.html").read_text(encoding="utf-8")
    bar = html[html.index('<footer class="statusbar"') : html.index("</footer>")]
    assert 'id="status-zoom" hidden' in bar
    assert all(f'data-zoom="{part}"' in bar for part in ("out", "level", "in"))
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert "zoomRefresh?.();" in _function_body(app_js, "rerenderAll")


def test_the_hidden_part_of_the_window_keeps_its_size() -> None:
    """Without a size, the part not shown misses a change of zoom and jumps as it comes back."""
    frame = UI.parent / "live" / "ui" / "frame"
    show = _function_body((frame / "frame.js").read_text(encoding="utf-8"), "show")
    assert 'frames[p].toggleAttribute("inert", p !== part);' in show and ".hidden" not in show
    css = (frame / "frame.css").read_text(encoding="utf-8")
    assert ".frame-page[inert] { transform: translateX(-200%); }" in css
    pages = re.findall(r"<iframe [^>]+>", (frame / "frame.html").read_text(encoding="utf-8"))
    assert [("inert" in x, "hidden" in x) for x in pages] == [(True, False)] * 2


def test_the_zoom_control_stays_hidden_where_the_window_does_not_scale() -> None:
    got = _zoom_control(False)
    assert got["seen"][0] == [True, ""]  # hidden and untouched: a click would do nothing
    assert got["saved"] is None  # and nothing is remembered


def test_the_page_keeps_the_zoom_keys_and_where_it_was_left() -> None:
    """Cmd+plus, Cmd+minus and Cmd+0, which the window took away with the browser. Bound only
    once pywebview says the window is there: asked at boot, `window.pywebview` is not written
    yet, and neither the zoom nor Cmd+F was ever bound in the window itself (measured in a real
    WKWebView, 2026-09-20)."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert "pywebviewready" in _function_body(app_js, "whenInOwnWindow")
    boot = _function_body(app_js, "boot")
    assert "bindFind();" in boot  # the bar's buttons work in a browser too
    assert "bindFindKeys();" in boot
    assert 'bindZoom((text) => toast(text), $("status-zoom"));' in boot
    assert boot.index("whenInOwnWindow(") < boot.index("bindFindKeys();")

    got = _node_json(
        "zoom.js",
        """(() => {
          const store = {};
          globalThis.localStorage = {
            getItem: (k) => (k in store ? store[k] : null),
            setItem: (k, v) => { store[k] = v; },
            removeItem: (k) => { delete store[k]; },
          };
          return {
            up: m.nextZoom(1, 1),
            down: m.nextZoom(1, -1),
            ceiling: m.nextZoom(2, 1),
            floor: m.nextZoom(0.67, -1),
            offStep: m.nextZoom(1.04, 1),
            normal: m.NORMAL,
            fresh: m.savedZoom(),
          };
        })()""",
    )
    assert got == {
        "up": 1.1,
        "down": 0.9,
        "ceiling": 2,  # the ends hold rather than wrapping round
        "floor": 0.67,
        "offStep": 1.1,  # a size that is not a step starts from the nearest one
        "normal": 1,
        "fresh": 1,  # nothing remembered: the page opens at its own size
    }


def test_the_final_report_says_which_tiles_were_patched() -> None:
    """A build read the hand-made patches and said so nowhere: a tile built with its patches
    looked exactly like one built without (a user, 2026-09-20). The report says which tiles had
    them, with the file names under the pointer, and says "none" rather than staying silent when
    there were none: the question is whether they were applied, and no answer is an answer."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    body = _function_body(app_js, "renderReport")
    assert "(tile.patches || []).length" in body  # tiles that had patches, whatever the engine
    assert 't("works.patches_none")' in body  # and the other half of the answer
    assert "tile.patches.join(" in body  # the names, under the pointer
    assert '[t("works.patches"), patchWords' in body
    tables = _i18n_tables()
    for lang in ("en", "fr"):
        assert tables[lang]["works.patches"] and tables[lang]["works.patches_none"]
    # the mock builds a tile with patches, so both halves can be seen without a folder of them
    assert "patch.osm`" in app_js


def test_the_works_line_says_which_relief_was_read_not_only_which_was_chosen() -> None:
    """A user built Banff with "Canada's lidar relief", watched it through without one error,
    and got Copernicus: the lidar has not flown there, a composite relief falls back to what it
    is laid over, and this line named his choice back at him (2026-09-20). The engine already
    recorded DEM_OVERLAY_UNAVAILABLE per square; nothing read it."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    body = _function_body(app_js, "updateJobView")
    assert 'decisionCounts(job).get("DEM_OVERLAY_UNAVAILABLE")' in body
    assert 't("works.relief_gap_one")' in body and 't("works.relief_gap"' in body
    # and the code reads as words in the list of decisions, not as its own name
    assert 'DEM_OVERLAY_UNAVAILABLE: () => t("works.dec_no_overlay")' in app_js
    tables = _i18n_tables()
    for lang in ("en", "fr"):
        for key in ("works.relief_gap", "works.relief_gap_one", "works.dec_no_overlay"):
            assert tables[lang][key], f"{lang} is missing {key}"
    assert "{n}" in tables["en"]["works.relief_gap"]
    assert "{n}" not in tables["en"]["works.relief_gap_one"]  # one square is not "1 square(s)"
    # the mock builds such a job, so the line can be seen without flying to Canada
    jobs = _mock_json("jobs")
    assert jobs[0]["relief"] == "canada"
    codes = [d.get("code") for d in _mock_json("job_done")["decisions"]]
    assert "DEM_OVERLAY_UNAVAILABLE" in codes


def test_the_import_says_it_takes_nothing_from_the_ortho4xp_folder() -> None:
    """ "Import my Ortho4XP tiles" reads and registers, and the word import suggests copying or
    moving: a user asked whether his Ortho4XP tiles would be deleted, copied, or where they
    would be put (2026-09-20). They stay exactly where they are, the library keeps their path,
    and a tile Ortho4XP built is refused by delete (`pipeline/pack.py`). The page said none of
    it."""
    html = (UI / "index.html").read_text(encoding="utf-8")
    assert 'data-i18n="library.import_help"' in html
    assert html.index('data-i18n="library.import"') < html.index('data-i18n="library.import_help"')
    tables = _i18n_tables()
    for lang in ("en", "fr"):
        assert tables[lang]["library.import_help"], f"{lang} is missing it"
    # the three things a user fears, answered
    words = tables["en"]["library.import_help"]
    assert "copied" in words and "moved" in words and "deletes" in words

    # and it is the truth: the import registers, and deleting an imported tile is refused
    from orthostudio.install.library import Library

    source = Path(Library.import_ortho4xp.__code__.co_filename).read_text(encoding="utf-8")
    body = source[source.index("def import_ortho4xp") :]
    body = body[: body.index("\n\n\n")]
    for takes in ("copy", "move", "rmtree", "unlink", "rename"):
        assert takes not in body, f"the import {takes}s something"


def test_an_imported_tile_can_be_taken_off_the_list() -> None:
    """Delete is drawn for tiles OrthoStudio XP built; an imported tile first had nothing in its
    place, then a "not deletable here" (2026-09-20), and a user asked for a way back from an
    import (2026-09-21). "Remove from the list" forgets the tile and touches nothing on the disk;
    not while X-Plane shows the tile, which the Library could then no longer take out."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    row = app_js[app_js.index("const deleteButton = byOsxp") :]
    row = row[: row.index("\n  let missing")]
    assert "onclick: () => forgetLibraryTile(e)" in row and 't("library.forget")' in row
    assert "disabled: busy || Boolean(e.installed)" in row
    assert 'e.installed ? t("library.forget_installed") : t("library.forget_help")' in row
    assert "delete_not_ours" not in app_js  # what stood there before
    # an imported tile still in X-Plane whose files are gone keeps its way out of X-Plane
    assert "if (e.installed && (present || !byOsxp)) {" in _function_body(app_js, "libraryRow")
    forget = _function_body(app_js, "forgetLibraryTile")
    assert 'libraryRequest(e, "forget")' in forget and "runLibraryChange(e," in forget
    assert 't("library.forgotten", { tile: e.tile })' in forget
    for code in ("SYS_PACK_IN_XPLANE", "SYS_PACK_NOT_IMPORTED"):
        assert f"  {code}: () => [" in app_js, code
    tables = _i18n_tables()
    for lang in ("en", "fr"):
        assert "delete_not_ours" not in str(tables[lang])
        for key in ("forget", "forget_help", "forget_installed", "forgotten", "err_in_xplane",
                    "err_not_imported", "err_not_imported_remedy"):  # fmt: skip
            assert tables[lang][f"library.{key}"], (lang, key)
        assert "{tile}" in tables[lang]["library.forgotten"]
    # and it says the files stay, with the way back
    assert "Ortho4XP" in tables["en"]["library.forget_help"]
    assert "again" in tables["en"]["library.forget_help"]


def test_the_mock_takes_an_imported_tile_off_the_list_like_the_engine() -> None:
    script = """
    const before = (await call("GET", "/api/library")).ok;
    const out = {
      shown: await call("POST", "/api/library/zOrtho4XP_+44+005/forget", {}),
      built: await call("POST", "/api/library/+43+005/forget", {}),
      forgot: await call("POST", "/api/library/zOrtho4XP_+44+006/forget", {}),
      again: await call("POST", "/api/library/zOrtho4XP_+44+006/forget", {}),
    };
    const after = (await call("GET", "/api/library")).ok;
    const kept = new Set(after.map((e) => `${e.kind} ${e.path}`));
    out.gone = before.filter((e) => !kept.has(`${e.kind} ${e.path}`)).map((e) => [e.tile, e.kind]);
    process.stdout.write(JSON.stringify(out), () => process.exit(0));
    """
    got = _node_mock(script)
    assert got["shown"] == {"status": 409, "code": "SYS_PACK_IN_XPLANE"}
    assert got["built"] == {"status": 409, "code": "SYS_PACK_NOT_IMPORTED"}
    assert got["forgot"]["ok"]["tile"] == "+44+006" and got["forgot"]["ok"]["forgotten"] == 1
    assert got["again"] == {"status": 422, "code": "SYS_WORKING_DIR_INVALID"}
    assert got["gone"] == [["+44+006", "ortho"]]


def test_the_page_says_when_a_newer_version_is_out() -> None:
    """One line at the top, with a link to the release page, and where the app can replace itself
    *Install and relaunch*; "Not now" hides it until the next version, on Build's page and Live's
    alike: one banner (update.js) both pages bind."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    banner = (UI / "update.js").read_text(encoding="utf-8")
    assert 'request("GET", "/api/update")' in _function_body(banner, "load")
    # asked once the page is up, and never waited for: a slow GitHub must not hold the page back
    boot = _function_body(app_js, "boot")
    assert "loadUpdate();" in boot and "await loadUpdate" not in boot
    assert "bindUpdate({" in _function_body(app_js, "loadUpdate")
    assert "resized: measureMapTop" in _function_body(app_js, "loadUpdate")  # it sits above the map
    note = _function_body(banner, "parts")
    # the button only where the engine says the app can replace itself
    assert "if (offer.installable)" in note and "install(false)" in note
    # a link, not window.open: the window hands only a clicked target="_blank" link to the
    # system's browser
    assert 'h("a", {' in note and 'target: "_blank"' in note and 'rel: "noopener"' in note
    assert "window.open(" not in banner  # a call; the comment above says why there is none
    # put away for this version, not for ever, and for both pages: the server keeps it
    assert '"/api/update/later", { version }' in _function_body(banner, "later")
    # its question closes on Escape, as every other dialog of the pages
    assert 'ev.key !== "Escape"' in _function_body(banner, "confirm")
    # Live's page binds the same banner, asking Live's server the same paths
    live_js = (UI.parent / "live" / "ui" / "live.js").read_text(encoding="utf-8")
    assert 'import("../static/update.js")' in live_js and "request: osxpRequest" in live_js
    tables = _i18n_tables()
    for lang in ("en", "fr"):
        for key in (
            "app.update_available",
            "app.update_open",
            "app.update_later",
            "app.update_install",
            "app.update_notes",
            "app.update_installing",
            "app.version_check",
            "app.version_asking",
            "app.version_new",
            "app.version_have",
            "app.version_latest",
            "app.version_silent",
            "settings.x.group_app",
            "settings.x.check_updates",
            "settings.x.check_updates_hint",
        ):
            assert tables[lang][key], f"{lang} is missing {key}"
    # and it can be turned off, in a group of its own: it has nothing to do with the tiles
    code = (UI / "settings.js").read_text(encoding="utf-8")
    group = '"expert.build_memory", "expert.clouds_half_processor", "expert.check_updates"]'
    assert f"fields: [{group}" in code
    assert '"expert.check_updates": [() => t("settings.x.check_updates")' in code
    # the setting says that GitHub sees the address, rather than leaving it to be found out
    assert "GitHub" in tables["en"]["settings.x.check_updates_hint"]


VERSION_SCRIPT = """
class El {
  constructor(tag) {
    Object.assign(this, { tag, dataset: {}, attrs: {}, on: {}, kids: [], parent: null });
    const names = new Set();
    this.classList = { toggle: (name, on) => (on ? names.add(name) : names.delete(name)) };
    this.names = names;
  }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener(k, fn) { this.on[k] = fn; }
  append(...kids) { this.kids.push(...kids); }
  prepend(kid) { this.kids.unshift(kid); kid.parent = this; }
  remove() { this.parent.kids.splice(this.parent.kids.indexOf(this), 1); }
  replaceChildren(...kids) { this.kids = kids; }
  querySelector() { return null; }
  contains(el) { return el === this || this.kids.includes(el); }
  scrollIntoView() {}
  get text() { return this.words ?? this.kids.map((k) => k.text ?? k).join(""); }
  set textContent(words) { this.words = words; }
}
globalThis.Node = El;
const bar = { "brand-version": new El("button"), "brand-said": new El("span") };
const about = new El("span"), outside = {};
about.append(...Object.values(bar));
bar["brand-version"].parentElement = about;
globalThis.document = {
  documentElement: new El("html"), createElement: (tag) => new El(tag),
  createTextNode: (words) => Object.assign(new El("text"), { words }),
  getElementById: (id) => bar[id], addEventListener: (k, fn) => { outside[k] = fn; },
};
const { setLanguage } = await import("./i18n.js");
const { bindUpdate } = await import("./update.js");
const { bindVersion, drawVersion } = await import("./version.js");
setLanguage("en");
const place = new El("main"), asked = [], out = {};
const offer = { current: "3.3.1", latest: "3.3.1", url: null, available: false };
Object.assign(offer, { later: false, ask: true });
const newer = { latest: "3.4.0", url: "https://github.com/", available: true };
let github = { answered: true }, found = {}, install = { state: "idle" }, poll = null, lost = "";
const request = async (method, path) => {
  asked.push(`${method} ${path}`);
  if (path === lost) throw new Error("lost");
  if (path === "/api/update/install") return install;
  if (path !== "/api/update/check") return { ...offer };
  Object.assign(offer, found);
  return github;
};
const changed = () => drawVersion("3.3.1", banner.version());
const banner = bindUpdate({ request, place, changed });
const see = (name) => {
  const button = bar["brand-version"], answer = bar["brand-said"];
  out[name] = [button.text, button.title, button.names.has("is-new"), place.kids.length];
  out[name].push(answer.hidden ? "" : answer.words);
};
bindVersion(() => banner.check(), () => banner.forget());
const { click } = bar["brand-version"].on, press = (target) => outside.pointerdown({ target });
drawVersion("3.3.1", null);
out.waiting = bar["brand-version"].disabled;
await banner.load(); see("known");
await click(); see("latest");
press(bar["brand-said"]); see("on the answer"); press(place); see("elsewhere");
await click(); see("clicked"); await click(); see("clicked again");
github = null; await banner.check(); see("silent");
github = { answered: true }; found = newer; await banner.check(); see("found");
await place.kids[0].kids.at(-1).on.click(); offer.later = true; see("not now");
const before = asked.length; await banner.check(); see("again"); out.asked = asked.length - before;
await place.kids[0].kids.at(-1).on.click(); offer.ask = false; await banner.load(); see("off");
await banner.check(); see("off, clicked");
offer.later = false; await banner.load(); offer.later = true; await banner.load();
see("not now, on the other page");
globalThis.setTimeout = (fn) => { poll = fn; };
Object.assign(offer, { later: false, ask: true, installable: true }); await banner.load();
install = { state: "starting", version: "3.4.0" };
await place.kids[0].kids[1].on.click(); see("installing"); out.grey = bar["brand-version"].disabled;
lost = "/api/update/install"; await poll(); see("no answer");
install = { state: "idle" }; lost = "/api/update"; await poll(); see("stopped");
out.blue = !bar["brand-version"].disabled;
process.stdout.write(JSON.stringify(out), () => process.exit(0));
"""


def test_the_version_beside_the_name_checks_and_says_a_new_one() -> None:
    if NODE is None:
        pytest.skip("node is not installed")
    got = _run_node(VERSION_SCRIPT)
    assert got["waiting"] is True  # no click before the page's server has answered
    check, have, new = "Check for updates", "You have 3.3.1.", "Update to 3.4.0"
    assert got["known"] == ["3.3.1", check, False, 0, ""]
    said = "Up to date: 3.3.1 is the latest version."
    assert got["latest"] == ["3.3.1", check, False, 0, said]
    # the answer stays until a click elsewhere or a second one on the button
    assert got["on the answer"] == got["clicked"] == got["latest"]
    assert got["elsewhere"] == got["clicked again"] == ["3.3.1", check, False, 0, ""]
    said = "GitHub did not answer. Try again in a moment."
    assert got["silent"] == ["3.3.1", check, False, 0, said]
    assert got["found"] == [new, have, True, 1, ""]
    # Not now takes the line away and leaves the button, whose click brings it back
    assert got["not now"] == [new, have, True, 0, ""]
    assert got["again"] == [new, have, True, 1, ""] and got["asked"] == 0
    # turned off in Settings: a new version is said to a click alone
    assert got["off"] == ["3.3.1", check, False, 0, ""]
    assert got["off, clicked"] == [new, have, True, 1, ""]
    assert got["not now, on the other page"] == ["3.3.1", check, False, 0, ""]
    # the button is disabled while it installs
    assert got["installing"] == [new, have, False, 1, ""] and got["grey"] is True
    # a lost request does not leave it waiting for good
    assert got["no answer"] == got["installing"]
    assert got["stopped"] == [new, have, True, 1, ""] and got["blue"] is True


def test_live_s_page_shows_the_version_as_build_s_does() -> None:
    """Each page has the version in its own bar, for the browser, where there is no app's frame."""
    live = UI.parent / "live" / "ui"
    button = re.compile(r'<span class="brand-about">.*?</span>\s*</span>', re.S)
    build_page = button.search((UI / "index.html").read_text(encoding="utf-8"))
    live_page = button.search((live / "index.html").read_text(encoding="utf-8"))
    assert build_page and live_page and build_page[0] == live_page[0]
    live_js = (live / "live.js").read_text(encoding="utf-8")
    tools = _function_body(live_js, "bindPageTools")
    assert "drawVersion();" in tools and "version.bindVersion(" in tools
    assert "drawVersion();" in _function_body(live_js, "languageChanged")


def test_a_setting_this_computer_cannot_follow_is_left_out() -> None:
    """The clouds' half of the processor, in the app's own group, named in both languages; left
    out where the engine's status says this computer cannot follow it (a Mac)."""
    tables = _i18n_tables()
    for lang in ("en", "fr"):
        for key in ("settings.x.clouds_half", "settings.x.clouds_half_hint"):
            assert tables[lang][key], f"{lang} is missing {key}"
    code = (UI / "settings.js").read_text(encoding="utf-8")
    assert '"expert.clouds_half_processor": [() => t("settings.x.clouds_half")' in code
    assert _node_json("settings.js", 'm.offeredFields(["a", "b", "c"], ["b"])') == ["a", "c"]
    assert _node_json("settings.js", 'm.offeredFields(["a"], undefined)') == ["a"]
    assert "offeredFields(g.fields, view.notHere)" in _function_body(code, "renderExperts")
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert "notHere: state.status?.settings_not_here," in app_js


def test_the_library_says_what_each_tile_was_built_with() -> None:
    """A user asked where to see which data a tile was built with (2026-09-21). The "Built by" cell
    of a tile OrthoStudio XP built opens a row under it; an imported tile's settings are
    Ortho4XP's, which nothing here reads, so it has none. The relief is said as it really was: a
    lidar asked for where it never flew says so, which is how a user at Banff would have known."""
    got = _node_json(
        "app.js",
        """(() => {
          const facts = {version: "0.1.10", relief: "COP30", relief_laid: [],
                         relief_asked: ["HRDEM"], patches: ["CBH2.patch.osm"],
                         zones: [{zl: 17, provider: "BI"}, {zl: 17, provider: "BI"},
                                 {zl: 18, provider: "BI"}]};
          const row = {provider: "BI", zl: 16, photo: null, built: {at: 1790000000, facts}};
          const full = m.builtLines(row, [{code: "BI", name: "Bing Maps"}]);
          const old = m.builtLines({...row, built: {at: 1790000000, facts: {}}});
          return {
            lines: full.lines,
            head: full.head.includes("0.1.10"),
            oldHead: old.head.includes("before OrthoStudio XP 0.1.10"),
            oldLabels: old.lines.map(([k]) => k),
            unknown: m.builtLines({provider: "BI", built: null}).lines.length,
            laid: m.reliefSentence({relief: "COP30", relief_laid: ["HRDEM"],
                                    relief_asked: ["HRDEM"]}),
            own: m.reliefSentence({relief: "XP12", relief_laid: ["/Users/me/lidar"],
                                   relief_asked: ["/Users/me/lidar"]}),
            view30: m.reliefSentence({relief: "View", relief_laid: [], relief_arcsec: 1}),
            view90: m.reliefSentence({relief: "View", relief_laid: [], relief_arcsec: 3}),
            viewBefore: m.reliefSentence({relief: "View", relief_laid: []}),
          };
        })()""",
    )
    assert got["lines"] == [
        ["Imagery", "Bing Maps"],
        ["Detail", "Standard · ZL16"],
        ["Relief", "Copernicus: Canada's lidar asked, none on this square"],
        ["Colours", "as delivered"],
        ["Zones", "3: 2 at ZL17, 1 at ZL18"],
        ["Patches", "CBH2.patch.osm"],
        ["Night textures", "no"],
    ]
    assert got["head"]
    # a pack written before 0.1.10 knows its imagery, detail and colours, and says no more
    assert got["oldHead"] and got["oldLabels"] == ["Imagery", "Detail", "Colours"]
    assert got["unknown"] == 0
    assert got["laid"] == "Copernicus, with Canada's lidar over it"
    assert got["own"] == "X-Plane 12, with your own files over it"
    # viewfinderpanoramas at 30 m says the grid its square was read at; a relief made before, no
    assert got["view30"] == "viewfinderpanoramas, 30 m"
    assert got["view90"] == "viewfinderpanoramas, 90 m (the site has no 30 m over this square)"
    assert got["viewBefore"] == "viewfinderpanoramas"

    app_js = (UI / "app.js").read_text(encoding="utf-8")
    row = _function_body(app_js, "libraryRow")
    assert "libraryOpen.has(key)" in row  # open parts stay open across the table's redraws
    assert 'class: "library-built"' in row and "colspan: 11" in row  # clouds and night
    assert "byOsxp ?" in row  # none for an imported tile
    assert "return detail ? [row, detail] : [row];" in row
    # focus comes back to a row by its place among the tiles, not among the parts under them
    assert 'classList.contains("library-built")' in _function_body(app_js, "libraryRows")
    assert "body.append(...libraryRow(e, view.folders.length > 0));" in _function_body(
        app_js, "renderLibrary"
    )


def test_the_library_names_his_relief_file_or_says_why_it_was_not_used() -> None:
    """A user saw two reliefs come out of one folder of lidar files, X-Plane's taking his file and
    Copernicus not, and nothing said which file a tile stood on (2026-10-05). The Relief line names
    the file, or says why it was not used, the whole path in its tooltip; a relief made before,
    which says nothing of it, keeps the words it had. Settings say the rule."""
    if NODE is None:
        pytest.skip("node is not installed")
    got = _run_node(
        """const i = await import("./i18n.js");
        const m = await import("./app.js");
        const folder = ["/Users/me/lidar"];
        const file = "/Users/me/lidar/Bavaria/N50E011.hgt";
        const coarser = { file, used: false, why: "coarser", own_m: 93, base_m: 31 };
        const say = (relief, laid, own) =>
          m.reliefSentence({ relief, relief_laid: laid, relief_asked: folder, relief_own: own });
        const bs = String.fromCharCode(92);
        const got = {
          used: say("XP12", folder, [{ file, used: true }]),
          coarser: say("COP30", [], [coarser]),
          unreadable: say("COP30", [], [{ file, used: false, why: "unreadable" }]),
          empty: say("COP30", [], [{ file, used: false, why: "empty" }]),
          nofile: say("COP30", [], []),
          windows: say("XP12", ["D:" + bs + "lidar"],
                       [{ file: ["D:", "lidar", "N50E011.hgt"].join(bs), used: true }]),
          base: m.reliefSentence({ relief: "/Users/me/N50E011.hgt", relief_laid: [],
                                   relief_asked: [], relief_own: [] }),
          canada: m.reliefSentence({ relief: "COP30", relief_laid: ["HRDEM"],
                                     relief_asked: ["HRDEM", ...folder], relief_own: [coarser] }),
          before: say("COP30", [], undefined),
          line: m.builtLines({ provider: "BI", zl: 16, photo: null, built: { at: 1790000000,
            facts: { version: "0.1.22", relief: "COP30", relief_laid: [], relief_asked: folder,
                     relief_own: [coarser] } } }).lines[2],
          files: m.reliefFiles({ relief: "/Users/me/N50E011.hgt",
                                 relief_own: [{ file, used: true }] }),
        };
        globalThis.document = { documentElement: {} };
        i.setLanguage("fr");
        got.french = say("COP30", [], [coarser]);
        process.stdout.write(JSON.stringify(got));"""
    )
    left = "Copernicus. Your file N50E011.hgt was not used: "
    assert got["used"] == "X-Plane 12, with your file N50E011.hgt over it" == got["windows"]
    assert got["coarser"] == left + "93 m between points, where Copernicus has 31 m."
    assert got["unreadable"] == left + "it could not be read."
    assert got["empty"] == left + "it has no height on this square."
    assert got["nofile"] == "Copernicus. Your folder has no file for this square."
    assert got["base"] == "Your file N50E011.hgt"  # a file of his as the relief itself
    assert got["canada"] == (
        "Copernicus, with Canada's lidar over it. Your file N50E011.hgt was not used: "
        "93 m between points, where Copernicus has 31 m."
    )
    # a relief made before says nothing of his files: not used, which is true whatever the reason,
    # where "none on this square" was false of a file left aside for being coarser
    assert got["before"] == "Copernicus: your own files asked, not used on this square"
    assert got["line"] == ["Relief", got["coarser"], None, "/Users/me/lidar/Bavaria/N50E011.hgt"]
    assert got["files"] == "/Users/me/N50E011.hgt\n/Users/me/lidar/Bavaria/N50E011.hgt"
    assert got["french"] == (
        "Copernicus. Votre fichier N50E011.hgt n'a pas servi : "
        "93 m entre deux points, contre 31 m pour Copernicus."
    )
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert "title: title || null" in _function_body(app_js, "kv")  # the path, on hovering
    tables = _i18n_tables()
    for lang in ("fr", "en"):
        for key in (
            "relief.name.own_file",
            "library.built_relief_coarser",
            "library.built_relief_unreadable",
            "library.built_relief_empty",
            "library.built_relief_unused",
            "library.built_relief_no_file",
            "library.built_relief_own_unused",
        ):
            assert tables[lang][key], (lang, key)
    # the rule is written where the folder is chosen, where it said "whatever its resolution"
    assert "at least as fine as the relief chosen" in tables["en"]["settings.q.own_rest"]
    assert "au moins aussi fin que le relief choisi" in tables["fr"]["settings.q.own_rest"]


def test_the_plan_says_what_a_built_tile_was_built_with() -> None:
    """Where the user decides to build again (2026-09-21): a tooltip over a built tile's green
    outline, and under the chosen squares a line for each one already built, with what a build
    now would change of the Plan's own two choices, the imagery source and the detail level."""
    got = _node_json(
        "app.js",
        """(() => {
          const facts = {version: "0.1.10", relief: "COP30", relief_laid: [],
                         relief_asked: ["HRDEM"]};
          const library = [
            {tile: "+43+005", kind: "ortho", built_by: "osxp", installed: true, provider: "BI",
             zl: 16, built: {facts, at: 1}},
            {tile: "+43+005", kind: "overlay", built_by: "osxp", installed: true},
            {tile: "+44+005", kind: "ortho", built_by: "ortho4xp", installed: true, provider: "",
             zl: 0, built: null},
          ];
          const providers = [{code: "BI", name: "Bing Maps"}];
          return {
            ours: m.builtSummary("+43+005", library, providers),
            imported: m.builtSummary("+44+005", library, providers),
            none: m.builtSummary("+40+010", library, providers),
          };
        })()""",
    )
    assert got == {
        "ours": "+43+005 · Bing Maps · ZL16 · "
        "Copernicus: Canada's lidar asked, none on this square",
        "imported": "+44+005 · Ortho4XP",
        "none": None,
    }
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    # said again whenever what it depends on changes: the squares, the library, source and level
    assert "renderTilesBuilt();" in _function_body(app_js, "renderTiles")
    assert "renderTilesBuilt();" in _function_body(app_js, "loadLibrary")
    boot = _function_body(app_js, "boot")
    assert boot.count("renderTilesBuilt();") >= 3  # library at boot, source, level
    built = _function_body(app_js, "renderTilesBuilt")
    # short by default: what it was built with is folded, and stays as the user left it
    assert 'class: "tiles-built-detail", hidden: !open }, builtBlock(e)' in built  # as the Library
    assert "tilesBuiltOpen.has(name)" in built
    # what a build would change is never folded: it has to be read before Build is pressed
    warn = built[built.index('class: "tiles-built-warn"') - 120 :]
    assert "hidden" not in warn[: warn.index("tiles-built-warn") + 40]
    assert 'const changed = changes.join(t("plan.built_and"));' in built
    assert 't("plan.built_change", { changes: changed })' in built
    # a tile of another folder is built again there, which is said with its folder: a test
    # atelier's build replaced two tiles of another folder (a campaign, 2026-10-24)
    assert 't("plan.built_change_where", { folder: folder.label, changes: changed })' in built
    assert "atelier ? tileFolder(e, atelier, state.status?.platform) : null;" in built
    assert 'e.built_by !== "osxp"' in built  # an Ortho4XP tile is never built again here
    # the square's colours too, by the Library's own test, and said again as soon as a slider
    # moves: a user moved one and was told nothing here (2026-09-21)
    assert 'if (photoDiffers(e)) changes.push(t("plan.built_colours"));' in built
    colours = _function_body(app_js, "renderTileColours")
    assert colours.index("renderTilesBuilt();") < colours.index("return")  # before any way out

    map_js = (UI / "map.js").read_text(encoding="utf-8")

    def nested(name: str) -> str:
        """A function of the map's factory, indented two spaces, to its closing brace."""
        match = re.search(rf"\n  function {name}\(.*?\n  \}}\n", map_js, re.S)
        assert match is not None, name
        return match.group(0)

    tip = nested("showTip")
    # the tiles the map shows: those in X-Plane unless their line of the legend is unticked
    assert "ctx.builtSummary?.(name)" in tip and "installedShown().includes(name)" in tip
    # an element of the map's own: a Leaflet tooltip needs the outline to be interactive, and an
    # interactive outline would take the clicks that choose the squares
    assert "bindTooltip" not in tip
    assert "hideTip();" in nested("onMapMouseMove")  # not while drawing a zone
    css = (UI / "styles.css").read_text(encoding="utf-8")
    assert "pointer-events: none" in css[css.index(".map-tip {") :][:300]
    for lang in ("en", "fr"):
        tables = _i18n_tables()
        for key in (
            "plan.built_tile",
            "plan.built_tile_o4x",
            "plan.built_change",
            "plan.built_instead",
            "plan.built_and",
            "plan.built_details",
            "plan.built_colours",
        ):
            assert tables[lang][key], f"{lang} is missing {key}"


def test_importing_ortho4xp_tiles_is_one_button_that_says_where_it_looked() -> None:
    """A user pressed "Import my Ortho4XP tiles" with the field still empty: nothing happened at
    all, and he could not tell which folder was meant (2026-09-21). The button then opened the
    folder dialog when no folder was typed, and "Choose…" beside it did the same: two buttons for
    one thing (the same user). One button now asks for the folder and imports it; the field to
    type it in shows only where no dialog opens. The answer counts tiles, not the overlays pack
    beside them, names the folder, and says where it looked when it found none."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    form = html[html.index('<form id="import-form"') :]
    form = form[: form.index("</form>")]
    assert 'id="import-choose"' not in html and "library.import_choose" not in html
    assert '<div class="field field-wide" id="import-path-field" hidden>' in form
    assert form.count("<button") == 1 and 'type="submit"' in form
    # the answer right under the button, the help after it
    assert html.index('id="import-result"') < html.index('data-i18n="library.import_help"')
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert 'id="import-choose"' not in app_js and '$("import-choose")' not in app_js
    body = _function_body(app_js, "importOrtho4xp")
    assert "if (!dir) return;" in body  # a cancel changes nothing
    assert 'await chooseFolder(t("library.import_prompt"), ortho4xpStart(), showImportPath)' in body
    assert 't("library.import_type_first")' in body  # the field shown and still empty
    assert 'e.kind == null || e.kind === "ortho"' in body  # tiles, not the overlays pack
    assert 't("library.imported", { n: fmtInt(tiles), where: homely(dir) })' in body
    assert 't("library.import_none", { where })' in body and "res?.searched" in body
    assert "Array.isArray(res) ? res" in body  # an older engine answered with the list alone
    # no dialog on this system: the field to type the path in is shown
    choose = _function_body(app_js, "chooseFolder")
    assert 'if (errorDetail(err)?.code === "SYS_NO_FOLDER_DIALOG") onMissing?.();' in choose
    assert '$("import-path-field").hidden = false;' in _function_body(app_js, "showImportPath")
    tables = _i18n_tables()
    for lang in ("en", "fr"):
        assert "library.import_choose" not in tables[lang]
        assert "library.import_choose_first" not in tables[lang]
        assert tables[lang]["library.import"].endswith("…")  # it opens a dialog
        assert "{where}" in tables[lang]["library.imported"]
        assert tables[lang]["library.import_none"] and tables[lang]["library.import_type_first"]
    # the help says which folder before anything else
    assert tables["en"]["library.import_help"].startswith(
        "Ortho4XP's folder (the one holding Ortho4XP.py), any folder of photo tiles"
    )
    # the button says what it takes: tiles from anywhere, known by their images since 0.1.14;
    # "Import my Ortho4XP tiles…" said less than it does (a user's remark, 2026-10-15), and since
    # it takes back OrthoStudio XP's own tiles moved by hand, it imports less than it finds
    # (2026-10-22)
    assert tables["en"]["library.import"] == "Find tiles in a folder…"
    assert tables["fr"]["library.import"] == "Chercher des tuiles dans un dossier…"


def _css_rules(css: str) -> list[tuple[str, str]]:
    """``(selector, body)`` of every rule of the page's stylesheet, comments left out; the rules
    inside an ``@media`` block are read as the rules they are."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    css = re.sub(r"@media[^{]*\{", "", css)
    return [(sel.strip(), body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)]


# The only rules with a size of their own: controls and bars, not text (see the "styles" block).
OWN_SIZES = {
    ".topbar-tools .tool-select, .topbar-tools .tool-btn, .topbar-tools .quit-btn",
    ".chip button",
    ".map-notice",
    ".map-legend",
    ".plan-step-num",
    ".clouds-badge",  # a number in a mark of its own size, as a step's
    ".map-tip",
    ".statusbar",
    ".find-input",
    ".experts-chevron::before",
}


def test_the_text_grows_with_its_size_and_the_controls_keep_theirs() -> None:
    """A user on an ultrawide screen found the text too small (TinkerNZ, 2026-10-03). The text size
    draws the page's text styles at 115 or 130 % of their own size, every style and nothing else:
    the controls' own sizes (``OWN_SIZES``) and the map are the zoom's."""
    css = (UI / "styles.css").read_text(encoding="utf-8")
    tokens = _node_json("app.js", "m.TEXT_TOKENS")
    assert set(re.findall(r"^  (--fs[\w-]*): [\d.]+px;", css, re.M)) == set(tokens)
    for token, px in tokens.items():
        assert re.search(rf"^  {re.escape(token)}: {px:g}px;", css, re.M), token
    got = _node_json(
        "app.js",
        """(() => {
          const store = {};
          globalThis.localStorage = {
            getItem: (k) => (k in store ? store[k] : null),
            setItem: (k, v) => { store[k] = v; },
            removeItem: (k) => { delete store[k]; },
          };
          const props = {};
          const root = { style: {
            setProperty: (k, v) => { props[k] = v; },
            removeProperty: (k) => { delete props[k]; },
          } };
          let told = 0;
          const dispatchEvent = (e) => { told += e.type === "resize"; };
          root.ownerDocument = { defaultView: { dispatchEvent } };
          m.applyTextSize(130, root);
          const big = { ...props }, kept = m.savedTextSize();
          m.applyTextSize(100, root);
          const back = { ...props }, after = m.savedTextSize();
          m.applyTextSize(undefined, root);  // an engine too old to say
          return { big, kept, back, after, none: Object.keys(props).length, told };
        })()""",
    )
    assert got["big"] == {
        "--fs-title-1": "23.4px", "--fs-title-2": "19.5px", "--fs-title-3": "17.55px",
        "--fs": "17.55px", "--fs-2": "16.25px", "--fs-3": "14.95px",
    }  # fmt: skip
    assert got["kept"] == 130  # the next start draws it so
    assert got["back"] == {} and got["after"] == 100 and got["none"] == 0
    assert got["told"] == 3  # the map is measured again each time
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    boot = _function_body(app_js, "boot")
    assert boot.index("applyTextSize(savedTextSize());") < boot.index("applyStatic(document);")


def test_the_text_size_is_at_hand_at_the_foot_of_the_page_and_applies_at_once() -> None:
    """``Aa`` and its sizes, beside the zoom: applied as it is chosen and kept, with nothing to
    save. It was a question of Settings first, saved with the rest, and a user wanted it at hand
    and at once (2026-10-03). In a browser too: the page draws its text itself."""
    got = _node_json(
        "app.js",
        """(() => {
          const store = { "osxp.text_size": "115" };
          globalThis.localStorage = {
            getItem: (k) => (k in store ? store[k] : null),
            setItem: (k, v) => { store[k] = v; },
            removeItem: (k) => { delete store[k]; },
          };
          const props = {};
          globalThis.document = {
            createElement: () => ({ value: "", textContent: "", selected: false }),
            documentElement: {
              style: {
                setProperty: (k, v) => { props[k] = v; },
                removeProperty: (k) => { delete props[k]; },
              },
              ownerDocument: { defaultView: { dispatchEvent() {} } },
            },
          };
          let changed = null;
          const select = {
            value: "", options: [],
            replaceChildren(...options) { this.options = options; },
            addEventListener: (type, fn) => { if (type === "change") changed = fn; },
          };
          const refresh = m.bindTextSize(select);
          const shown = [select.options.map((o) => o.textContent), select.value];
          select.value = "130";
          changed();
          const saved = store["osxp.text_size"];
          return { shown, saved, fs: props["--fs"], refresh: typeof refresh };
        })()""",
    )
    assert got["shown"] == [["100%", "115%", "130%"], "115"]  # the size it was left at
    assert got["saved"] == "130" and got["fs"] == "17.55px"  # applied and kept at once
    assert got["refresh"] == "function"
    html = (UI / "index.html").read_text(encoding="utf-8")
    bar = html[html.index('<footer class="statusbar"') : html.index("</footer>")]
    assert 'id="text-size"' in bar and bar.index('id="text-size"') < bar.index('id="status-zoom"')
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert 'textSizeRefresh = bindTextSize($("text-size"));' in _function_body(app_js, "boot")
    assert "textSizeRefresh?.();" in _function_body(app_js, "rerenderAll")
    # one place for it: Settings no longer asks
    assert "text_size" not in (UI / "settings.js").read_text(encoding="utf-8")


def test_the_text_follows_one_set_of_styles() -> None:
    """A user found the page chaotic: eleven sizes of text, titles standing 0 to 14px above their
    text, and asked for it to work like a word processor's template, where every text has a style
    defined once (2026-09-21). Seven styles (three titles, text, secondary, label, small), their
    sizes and the spaces between things are tokens; no rule but a control's or a bar's sets a size
    of its own."""
    css = (UI / "styles.css").read_text(encoding="utf-8")
    for token, value in (
        ("--fs-title-1", "18px"), ("--fs-title-2", "15px"), ("--fs-title-3", "13.5px"),
        ("--fs", "13.5px"), ("--fs-2", "12.5px"), ("--fs-3", "11.5px"),
        ("--title-gap", "6px"), ("--label-gap", "4px"), ("--help-gap", "5px"), ("--gap", "8px"),
        ("--block-gap", "12px"), ("--section-gap", "20px"),
    ):  # fmt: skip
        assert re.search(rf"^  {re.escape(token)}: {re.escape(value)};", css, re.M), token
    rules = _css_rules(css)
    own = {sel for sel, body in rules if re.search(r"font-size: [\d.]+px", body)}
    assert own == OWN_SIZES, own ^ OWN_SIZES
    # a title stands the same space above what follows it, whatever its level
    base = dict(rules)
    assert "margin: 0 0 var(--title-gap);" in base["h1, h2, h3"]
    assert "uppercase" not in base["h2, .h2"]  # "DISK SPACE" and "JOBS" were a style of their own
    assert "margin-bottom: var(--title-gap);" in base[".question > legend"]  # floated: its own
    for title in (".plan-step-title", ".job-head h2", ".cost h3"):
        assert "font-size" not in base[title], title  # the style's own
    assert ".dialog-title" not in base
    # the same space everywhere from a field to the text under it (5px, measured in the page)
    for sel, rule in (
        (".field > .help", "margin-top: calc(var(--help-gap) - var(--label-gap));"),
        (".toolbar > .help", "margin: var(--help-gap) 0 0;"),
        (".disk-check + .help", "margin-top: calc(var(--help-gap) - 3px);"),
        (".gen-field > .hint", "padding: var(--help-gap) 0 var(--block-gap);"),
        (".question-help", "margin: var(--help-gap) 0 var(--gap);"),
        (".actions-build + .help", "margin-top: var(--help-gap);"),
    ):
        assert rule in base[sel], sel
    assert "gap: var(--label-gap);" in base[".field"]  # the label to its field
    # a field's name looks the same in the Plan, in Settings and under For experts
    label = next(sel for sel, _ in rules if ".sub-question-title," in sel)
    for part in (".field > label:not(.switch)", ".label-row > label", "fieldset > legend"):
        assert part in label, part


def test_what_the_macs_window_showed_wrong() -> None:
    """Four things a user saw in the Mac's window (2026-09-21): Settings' second column standing
    12px lower than the first (WebKit carried the space under the first column's last card over
    to the top of the second), *Show in Finder* reading as text, the arrows of a number field
    covering its unit, and *Decisions* standing lower than *Final report*."""
    css = (UI / "styles.css").read_text(encoding="utf-8")
    rules = dict(_css_rules(css))
    # cards of a line each: nothing is carried over a column break
    assert "display: inline-block; width: 100%; vertical-align: top;" in rules[".question"]
    # every button has a frame
    for name in (*PAGE_MODULES, "index.html", "styles.css"):
        assert "btn-quiet" not in (UI / name).read_text(encoding="utf-8"), name
    # a number and its unit in one frame, the unit after the field (and after its arrows)
    assert "border: 1px solid var(--line-2);" in rules[".with-unit"]
    assert "border: 0;" in rules[".with-unit input"]
    assert "position: absolute" not in rules[".unit"] and ".form-grid .with-unit .unit" not in rules
    # the report's two titles on one line, over their own columns
    assert 'grid-template-areas: "title title decisions-title" "summary steps decisions";' in css
    body = _function_body((UI / "app.js").read_text(encoding="utf-8"), "renderReport")
    grid = body[body.index('h("div", { class: "report-grid" },') :]
    assert grid.index("report-title") < grid.index("report-title-decisions") < grid.index("summary")


def test_the_patches_are_named_before_anything_is_built() -> None:
    """A user saw "Patches: none" in a report and took it that his patch had not been found, when
    it was for another square (2026-09-21). The Plan names the chosen tiles that have patches, and
    which files; Settings says what the folder shown holds, saved or not; the report says "none
    for these tiles"."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    order = [html.index(f'id="{name}"') for name in ("tiles-built", "tiles-patched", "tile-count")]
    assert order == sorted(order)
    plan = _function_body(app_js, "renderTilesPatched")
    assert "state.patches?.tiles" in plan and "for (const name of state.tiles)" in plan
    assert 't("plan.patched", { tile: name, files: files.join(", ") })' in plan
    assert "renderTilesPatched();" in _function_body(app_js, "renderTiles")
    # read when the page opens, when the Plan shows (a patch dropped in meanwhile), after a save
    assert 'api("GET", "/api/patches")' in _function_body(app_js, "loadPatches")
    for name in ("boot", "showScreen", "settingsSaved"):
        assert "loadPatches();" in _function_body(app_js, name), name
    # Settings asks about the folder it shows, and only when it changes
    ask = _function_body(app_js, "loadSettingsPatches")
    assert "`/api/patches?dir=${encodeURIComponent(dir)}`" in ask
    assert "if (dir === settingsPatchesDir) return;" in ask
    assert "loadSettingsPatches();" in _function_body(app_js, "renderSettings")
    assert "patches: state.settingsPatches || null," in app_js
    settings_js = (UI / "settings.js").read_text(encoding="utf-8")
    assert (
        'path === PATCHES_DIR ? h("span", { class: "hint-found" }, patchesFoundText(view.patches))'
        in settings_js
    )
    words = _node_json(
        "settings.js",
        "[null, {dir: null}, {dir: '/p', exists: false, tiles: {}}, {dir: '/p', exists: true,"
        " tiles: {}}, {dir: '/p', exists: true, tiles: {'-20-044': ['SBCF.patch.osm']}},"
        " {dir: '/p', exists: true, tiles: Object.fromEntries(['+41+001', '+42+001', '+43+001',"
        " '+44+001', '+45+001', '+46+001', '+47+001', '+48+001'].map((n) => [n, ['a']]))}]"
        ".map((f) => m.patchesFoundText(f))",
    )
    assert words[:2] == ["", ""]
    assert words[2:5] == [
        "This folder does not exist.",
        "No tile has patches in this folder yet.",
        "Patches found for 1 tile(s): -20-044.",
    ]
    assert words[5] == (
        "Patches found for 8 tile(s): +41+001, +42+001, +43+001, +44+001, +45+001, +46+001"
        " and 2 more."
    )
    tables = _i18n_tables()
    for lang in ("en", "fr"):
        for key in ("plan.patched", "settings.x.patches_found", "settings.x.patches_more",
                    "settings.x.patches_none", "settings.x.patches_missing"):  # fmt: skip
            assert tables[lang][key], (lang, key)
    assert tables["en"]["works.patches_none"] == "none for these tiles"
    assert tables["fr"]["works.patches_none"] == "aucune pour ces tuiles"


def test_the_mock_has_a_folder_of_patches() -> None:
    script = """
    const out = {
      saved: await call("GET", "/api/patches"),
      empty: await call("GET", "/api/patches?dir=" + encodeURIComponent("/Users/pilot/empty")),
      missing: await call("GET", "/api/patches?dir=/nowhere/missing"),
    };
    process.stdout.write(JSON.stringify(out), () => process.exit(0));
    """
    got = _node_mock(script)
    assert got["saved"]["ok"]["tiles"]["-20-044"] == ["SBCF.patch.osm"]
    assert got["saved"]["ok"]["exists"] is True
    assert got["empty"]["ok"]["tiles"] == {}
    assert got["missing"]["ok"]["exists"] is False


def test_step_3_says_it_is_working_beside_its_title() -> None:
    """The spinner, "Working out the cost…" and *Estimate again* had a line of their own under
    the build settings, kept 24px high so the cost did not jump when it showed: most of the time
    it stood as 24px of nothing between the settings and the cost (a user, 2026-09-21). Beside
    the step's title they take no room, and nothing jumps either."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    head = html[html.rindex('<div class="plan-step-head">') : html.index('id="plan-xplane"')]
    for part in ("step3-title", "estimate-btn", "estimate-spinner", "estimate-status"):
        assert f'id="{part}"' in head, part
    css = (UI / "styles.css").read_text(encoding="utf-8")
    rules = dict(_css_rules(css))
    assert "min-height" not in rules.get(".estimate-actions", "")
    assert "margin: 0;" in rules[".plan-step-head > .estimate-actions"]


def test_an_estimated_time_has_no_seconds_from_one_minute_on() -> None:
    """What is only expected is said to the minute, what was measured keeps its seconds."""
    said = _node_json(
        "i18n.js",
        "[[683, 1024], [100, 180], [45, 130], [61, 62], [3000, 4800], [null, 90], [null, null]]"
        ".map(([low, high]) => m.fmtRange(low, high))"
        ".concat(m.fmtEstimate(285), m.fmtEstimate(25), m.fmtDuration(285))",
    )
    assert said[:4] == ["11 \u2013 17 min", "2 \u2013 3 min", "45 s \u2013 2 min", "1 min"]
    assert said[4:7] == ["50 min \u2013 1 h 20 min", "2 min", "—"]
    assert said[7:] == ["5 min", "25 s", "4 min 45 s"]


def test_the_plan_folds_its_long_words_and_keeps_build_in_reach() -> None:
    """Each "?" of the Plan opens words that start folded, the page remembers its folded parts,
    and the build's buttons stay at the foot of the window."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    opened = re.findall(r'class="help-toggle" aria-controls="([^"]+)" aria-expanded="false"', html)
    assert len(opened) == 6
    for name in opened:
        assert re.search(rf'<p class="help" id="{name}"[^>]* hidden>', html), name
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    bound = _function_body(app_js, "boot")
    assert "bindHelp(button);" in bound
    assert '<details class="more" id="zones-shortcuts">' in html
    assert 'keepFold($("zones-shortcuts"), ' in bound
    assert 'keepFold(each, "osxp.plan-tiles");' in _function_body(app_js, "renderPlanPanel")
    rules = _css_rules((UI / "styles.css").read_text(encoding="utf-8"))
    bar = next(body for selector, body in rules if selector == ".plan-build")
    assert "position: sticky; bottom: var(--statusbar-h);" in bar
    shadow = next(body for selector, body in rules if selector == ".plan-build, .settings-actions")
    assert "box-shadow: 0 2px 0 var(--bg);" in shadow  # no line of the page shows under it


def test_one_field_takes_an_airport_a_point_or_tile_names() -> None:
    """Step 1's field reads two numbers as a point and tile names as tiles; the rest is
    an airport, its code made of digits alone included."""
    texts = [
        "+43+005 +43+006",
        "+43+005,-13-073",
        "43.4, 5.2",
        "43,4 5,2",
        "-12.02;-77.11",
        "43 5",
        "95, 5",
        "Nice",
        "XC00DD",
        "1651",
        "Lyon -Bron",
    ]
    read = _node_json("app.js", f"{json.dumps(texts)}.map((x) => m.placeTyped(x))")
    assert read[:6] == [
        {"names": ["+43+005", "+43+006"]},
        {"names": ["+43+005", "-13-073"]},
        {"at": {"lat": 43.4, "lon": 5.2}},
        {"at": {"lat": 43.4, "lon": 5.2}},
        {"at": {"lat": -12.02, "lon": -77.11}},
        {"at": {"lat": 43, "lon": 5}},
    ]
    assert list(read[6]) == ["error"]
    assert read[7:] == [None] * 4
    typo = _node_json("app.js", 'm.placeTyped("+43+005 +43+06")["error"]')
    assert typo.endswith(" +43+06")  # the name mistyped alone, without asking for an airport


def test_step_1_starts_with_the_photos_and_each_radius_is_its_own() -> None:
    """Step 1 asks for the photos, then the flight, then an airport or a point, whose radius is
    not the flight's: the flight has its own in the plan's box."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    step = html[html.index('id="tiles-panel"') : html.index('id="zones-panel"')]
    order = [
        'id="plan-profile"',
        'id="provider-select"',
        'id="zl-select"',
        'id="tile-colours-select"',
        'id="night-check"',
        'id="flightplan"',
        'id="flightplan-radius"',
        'id="icao-input"',
        'id="radius-input"',
        'id="way-error"',
    ]
    assert [step.index(part) for part in order] == sorted(step.index(part) for part in order)
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert app_js.count('"radius-input"') == 1  # the field beside it alone reads it


def test_the_airport_of_step_1_is_pinned_on_the_map() -> None:
    """The pin comes with the airport, picked in the list or typed in full, before its tiles are
    added, and goes when the text changes."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert "planMap?.airportChanged();" in _function_body(app_js, "setAirport")
    assert app_js.count("state.airport = ") == 1  # set there alone, so the map always follows
    assert "setAirport(a);" in _function_body(app_js, "pickAirport")
    assert "setAirport(null);" in _function_body(app_js, "onIcaoInput")
    add = _function_body(app_js, "addTilesFromPlace")
    assert add.index("the text changed while waiting") < add.index("setAirport(airport);")
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    pin = _function_body(map_js, "drawPickedAirport")
    assert pin.index("clearLayers()") < pin.index("if (!a) return;")
    assert "escapeHtml(" in pin  # a Leaflet tooltip reads its text as HTML


def test_a_new_radius_keeps_the_plan_and_a_build_waits_for_it() -> None:
    """The box's radius computes the tiles of the same route again: the levels and the tiles taken
    out stay, an answer that comes after another change is dropped, and a build started meanwhile
    waits for the new tiles."""
    got = _node_json(
        "flightplan.js",
        "(() => {"
        + _FP
        + """
        const chosen = { ...m.excluding(fp, ["+44+007"]), levels: { ends: 18, along: 13 } };
        const wide = { ...fp.plan, radius_km: 60,
          squares: { ends: [...fp.plan.squares.ends, "+46+005"], along: fp.plan.squares.along } };
        const next = m.restoredPlan(wide, chosen);
        return { levels: next.levels, groups: [...m.groupsOf(next).keys()],
                 kept: m.readSaved(m.toSaved(next)).route.radius_km };
        })()""",
    )
    assert got["levels"] == {"ends": 18, "along": 13} and got["kept"] == 60
    assert "+46+005" in got["groups"] and "+44+007" not in got["groups"]
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    boot = _function_body(app_js, "boot")
    assert '$("flightplan-radius").addEventListener("change", setFlightPlanRadius);' in boot
    build = _function_body(app_js, "build")
    assert build.index("await radiusSettled()") < build.index("state.planStale")
    got = _run_node(
        """
        let newRadius = null, typed = 0, asked = [], errors = [];
        const state = { flightPlan: null }, planMap = null, $ = () => null;
        const radiusTyped = () => typed, keepInPlace = (el, fn) => fn();
        const api = (method, path, body) =>
          new Promise((yes, no) => asked.push({ yes: () => yes(body), no: () => no("refused") }));
        const restoredPlan = (plan) => ({ plan });
        const chooseFlightPlan = (fp) => (state.flightPlan = fp);
        const showFlightPlanError = (err) => errors.push(err);
        const sayTilesInBuild = () => {}, showWayError = () => {}, renderFlightPlan = () => {};
        """
        + _function_body(app_js, "setFlightPlanRadius")
        + _function_body(app_js, "radiusSettled")
        + """
        const type = (km) => { typed = km; setFlightPlanRadius(); };
        const load = () => (state.flightPlan = { plan: { from: "A", to: "B", points: [] } });
        const out = {};
        const run = async (name, steps) => {
          newRadius = null; asked = []; errors = []; load();
          const late = new Promise((done) => setTimeout(done, 200, "waits for ever"));
          const built = await Promise.race([steps(), late]);
          out[name] = [built, state.flightPlan?.plan.radius_km ?? null, errors.length];
        };
        const answer = (...turns) => turns.forEach(([n, how]) => setTimeout(() => asked[n][how]()));
        await run("none", () => radiusSettled());
        await run("one", () => { type(60); answer([0, "yes"]); return radiusSettled(); });
        await run("refused", () => { type(60); answer([0, "no"]); return radiusSettled(); });
        await run("again", () => {
          type(60); const built = radiusSettled(); type(90); answer([0, "no"], [1, "yes"]);
          return built;
        });
        await run("same on a new plan", () => {
          type(60); load(); type(60); answer([0, "yes"], [1, "yes"]); return radiusSettled();
        });
        await run("plan gone", () => {
          type(60); state.flightPlan = null; type(90); answer([0, "yes"]); return radiusSettled();
        });
        process.stdout.write(JSON.stringify(out));
        """
    )
    assert got == {
        "none": [True, None, 0],
        "one": [True, 60, 0],
        "refused": [False, None, 1],
        "again": [True, 90, 0],
        "same on a new plan": [True, 60, 0],
        "plan gone": [True, None, 0],
    }


def test_a_list_draws_the_same_arrows_in_every_engine() -> None:
    """Chromium (Windows, and Chrome) drew a list's arrow as a chevron almost touching its right
    edge, where the Mac's window drew up and down arrows clear of it: a user put the two side by
    side (2026-09-21). The page draws its own, the Mac's, in each theme's --fg-2."""
    css = (UI / "styles.css").read_text(encoding="utf-8")
    rules = dict(_css_rules(css))
    lists = rules["select"]
    for part in (
        "appearance: none;",
        "-webkit-appearance: none;",
        "padding-right: 24px;",
        "background-image: var(--select-arrow);",
        "background-position: right 8px center;",
    ):
        assert part in lists, part
    # the top bar's list keeps it: its shared rule sets the colour only, not the whole background
    shared = rules[".topbar-tools .tool-select, .topbar-tools .tool-btn, .topbar-tools .quit-btn"]
    assert "background-color: transparent;" in shared and "background:" not in shared
    assert "padding-right: 22px;" in rules[".topbar-tools .tool-select"]
    # one arrow per theme, in its --fg-2 (an image cannot read the tokens)
    arrow = r"--select-arrow: url\(\"data:image/svg\+xml,[^\"]*stroke='%23(\w{6})'"
    arrows = re.findall(arrow, css)
    fg2 = re.findall(r"--fg-2: #(\w{6});", css)
    assert arrows == fg2 and len(arrows) == 3, (arrows, fg2)


def test_a_fields_title_is_text() -> None:
    """A label hands its clicks to its field: a user who double-clicked a setting's name to copy
    it saw the caret jump into the field, or a check box tick (2026-09-21). A click on a title (a
    label naming a field outside it) is left to the text; a label around its own box ("On", a
    choice) is still that box's target."""
    got = _node_json(
        "app.js",
        "(() => { const box = {}; const at = (label) => ({ closest: () => label });"
        " return ["
        " m.isTitleClick(at({ control: box, contains: () => false })),"  # a title
        " m.isTitleClick(at({ control: box, contains: (x) => x === box })),"  # around its box
        " m.isTitleClick(at({ control: null, contains: () => false })),"  # names nothing
        " m.isTitleClick(at(null)), m.isTitleClick(null)]; })()",
    )
    assert got == [True, False, False, False, False]
    boot = _function_body((UI / "app.js").read_text(encoding="utf-8"), "boot")
    assert 'document.addEventListener("click", (ev) => {' in boot
    assert "if (isTitleClick(ev.target)) ev.preventDefault();\n  }, true);" in boot


FAKE_DOM = """
// Just enough of a DOM for app.js morphChildren: nodes, attributes, dataset, a focused element.
class Node {
  constructor(type) { this.nodeType = type; this.childNodes = []; this.parentNode = null; }
  get firstChild() { return this.childNodes[0] || null; }
  get nextSibling() {
    const s = this.parentNode ? this.parentNode.childNodes : [];
    return s[s.indexOf(this) + 1] || null;
  }
  removeChild(n) {
    this.childNodes.splice(this.childNodes.indexOf(n), 1);
    n.parentNode = null;
    return n;
  }
  insertBefore(n, ref) {
    if (n.parentNode) n.parentNode.removeChild(n);
    const i = ref ? this.childNodes.indexOf(ref) : this.childNodes.length;
    this.childNodes.splice(i, 0, n); n.parentNode = this; return n;
  }
  append(...ns) { for (const n of ns) this.insertBefore(n, null); return this; }
}
class Text extends Node { constructor(v) { super(3); this.nodeValue = v; } }
class Element extends Node {
  constructor(tag, attrs = {}) {
    super(1); this.tagName = tag.toUpperCase(); this.attrs = new Map(Object.entries(attrs || {}));
    const el = this;
    const name = (k) => "data-" + String(k).replace(/[A-Z]/g, (c) => "-" + c.toLowerCase());
    this.dataset = new Proxy({}, { get: (_, k) => el.attrs.get(name(k)) });
  }
  get attributes() { return [...this.attrs].map(([name, value]) => ({ name, value })); }
  get id() { return this.attrs.get("id") || ""; }
  getAttribute(n) { return this.attrs.has(n) ? this.attrs.get(n) : null; }
  setAttribute(n, v) { this.attrs.set(n, String(v)); }
  removeAttribute(n) { this.attrs.delete(n); }
  hasAttribute(n) { return this.attrs.has(n); }
}
class Input extends Element {
  constructor(attrs, value) { super("input", attrs); this.value = value; this.checked = false; }
}
globalThis.document = { activeElement: null, getElementById: () => null };
const node = (k) => (typeof k === "string" ? new Text(k) : k);
const el = (tag, attrs, ...kids) => new Element(tag, attrs).append(...kids.map(node));
const m = await import("./app.js");
"""


def test_a_screen_drawn_again_changes_only_what_differs() -> None:
    """A user saw the Settings screen flash in the Mac's window each time a field was left, and a
    number field answer late under its own arrows, since each change drew the whole screen anew;
    and asked for one method that works in all cases, not fixes one by one (2026-09-21). The screen
    is drawn apart and only what differs is put in (app.js morphChildren)."""
    script = (
        FAKE_DOM
        + """
    const out = {};
    // unchanged: every node stays; a text that changed is set in place
    const note = new Text("ZL18");
    const live = el("div", null, el("p", { id: "a" }, "same"), el("p", { id: "b" }, note));
    const [a, b] = live.childNodes;
    const next = el("div", null, el("p", { id: "a" }, "same"), el("p", { id: "b" }, "ZL17"));
    m.morphChildren(live, next);
    out.kept = live.childNodes[0] === a && live.childNodes[1] === b && b.firstChild === note;
    out.text = note.nodeValue;
    // an element's attribute is set in place; a control whose attributes change is replaced
    const box = el("div", { class: "help" });
    const field = new Input({ type: "number", "data-focus-key": "x" }, "17");
    const host = el("div", null, box, field);
    const wanted = new Input({ type: "number", "data-focus-key": "x", min: "12" }, "17");
    m.morphChildren(host, el("div", null, el("div", { class: "help is-warn" }), wanted));
    out.attribute = host.childNodes[0] === box && box.getAttribute("class");
    out.replaced = host.childNodes[1] === wanted;
    // a value is set in place, except in the field being typed in
    const typed = new Input({ "data-focus-key": "t" }, "abc");
    const other = new Input({ "data-focus-key": "o" }, "1");
    const form = el("form", null, typed, other);
    document.activeElement = typed;
    const key = (k) => ({ "data-focus-key": k });
    const drawn = [new Input(key("t"), "ab"), new Input(key("o"), "2")];
    m.morphChildren(form, el("form", null, ...drawn));
    const [t0, o0] = form.childNodes;
    out.values = [t0 === typed && typed.value, o0 === other && other.value];
    document.activeElement = null;
    // what is drawn later (a canvas) is kept or replaced whole by what it says it shows
    const shot = el("div", { "data-version": "v1" }, el("canvas"), "drawn");
    const panel = el("div", null, shot);
    const again = el("div", { "data-version": "v1" }, el("canvas"), "waiting");
    m.morphChildren(panel, el("div", null, again));
    out.version = panel.childNodes[0] === shot && shot.childNodes[1].nodeValue;
    const newer = el("div", { "data-version": "v2" }, el("canvas"));
    m.morphChildren(panel, el("div", null, newer));
    out.versionChanged = panel.childNodes[0] === newer;
    // matched by key wherever they are: reordered, removed, added
    const x = el("p", { id: "x" }), y = el("p", { id: "y" }), z = el("p", { id: "z" });
    const list = el("div", null, x, y, z);
    const w = el("p", { id: "w" });
    m.morphChildren(list, el("div", null, el("p", { id: "z" }), el("p", { id: "x" }), w));
    out.order = list.childNodes.map((n) => n.id).join(" ");
    out.moved = list.childNodes[0] === z && list.childNodes[1] === x && list.childNodes[2] === w;
    process.stdout.write(JSON.stringify(out));
    """
    )
    got = _run_node(script)
    assert got == {
        "kept": True,
        "text": "ZL17",
        "attribute": "help is-warn",
        "replaced": True,
        "values": ["abc", "2"],
        "version": "drawn",
        "versionChanged": True,
        "order": "z x w",
        "moved": True,
    }


def test_settings_are_drawn_apart_and_morphed_in() -> None:
    """Settings draws its three parts apart, filters them as the search will show them, and puts
    in only what differs; the draft keeps its identity, since the parts left in place keep handlers
    that write into it. The cases handled one by one before it are gone."""
    settings_js = (UI / "settings.js").read_text(encoding="utf-8")
    view = _function_body(settings_js, "renderSettingsView")
    assert "box.cloneNode(false)" in view and "searchFilter(drawn," in view
    assert (
        'for (const part of ["presets", "questions", "experts"]) morph(parts[part], drawn[part]);'
        in view
    )
    for gone in ("questionsShow", "numbersPending", "view.from", "view.touched"):
        assert gone not in settings_js, gone
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert "dom: { h, clear, morph: morphChildren }," in app_js
    assert "state.settingsDraft = structuredClone" not in app_js  # always setDraft
    assert app_js.count("setDraft(") >= 6
    set_draft = _function_body(app_js, "setDraft")
    assert "for (const key of Object.keys(draft)) delete draft[key];" in set_draft
    # a canvas drawn later says what it shows
    preview = (UI / "preview.js").read_text(encoding="utf-8")
    assert '"data-version": JSON.stringify([sample.url, look, size])' in preview
    # the check box is named by its title without being tied to it
    assert 'const tied = control.type !== "checkbox";' in settings_js
    assert 'control.setAttribute("aria-labelledby", `${id}-title`);' in settings_js


def test_the_import_dialog_opens_at_the_ortho4xp_folder_already_imported() -> None:
    rows = [
        {"tile": "+43+005", "kind": "ortho", "built_by": "osxp", "path": "/t/zOrthoStudio_+43+005",
         "updated_at": 9},
        {"tile": "+44+005", "kind": "ortho", "built_by": "ortho4xp", "updated_at": 1,
         "path": "/Users/pilot/Ortho4XP/Tiles/zOrtho4XP_+44+005"},
        {"tile": "+45+005", "kind": "ortho", "built_by": "ortho4xp", "updated_at": 2,
         "path": "C:\\Ortho4XP-1.40\\Tiles\\zOrtho4XP_+45+005"},
        {"tile": "+45+005", "kind": "overlay", "built_by": "ortho4xp", "updated_at": 3,
         "path": "/elsewhere/yOrtho4XP_Overlays"},
    ]  # fmt: skip
    got = _node_mock(
        f"const rows = {json.dumps(rows)};\n"
        "const got = [rows, rows.slice(0, 2), rows.slice(0, 1), []].map(m.ortho4xpStart);\n"
        "process.stdout.write(JSON.stringify(got), () => process.exit(0));"
    )
    assert got == ["C:\\Ortho4XP-1.40", "/Users/pilot/Ortho4XP", None, None]


def test_my_sources_is_a_button_that_can_be_seen() -> None:
    """A user could not find "My sources…" in the Plan at all: it was a quiet button, with no
    border, grey text and the panel's own background, so it did not read as a button
    (2026-09-21)."""
    html = (UI / "index.html").read_text(encoding="utf-8")
    tag = html[html.index('id="sources-open"') - 120 : html.index('id="sources-open"')]
    assert "btn-quiet" not in tag and 'class="btn"' in tag


def test_every_button_list_and_field_has_one_height() -> None:
    """There were four heights of buttons and of fields, 24 to 30 px, and *My sources…* stood 4 px
    lower than its list (a user, 2026-11-02): one token, --control-h, 30 px, for every button,
    every list and every field, the top bar's included. The status bar's controls, the cards one
    clicks and the small round crosses keep their own."""
    css = (UI / "styles.css").read_text(encoding="utf-8")
    rules = dict(_css_rules(css))
    assert "--control-h: 30px;" in rules[":root"]
    fields = 'input[type="text"], input[type="number"], input[type="search"], select, textarea'
    assert "height: var(--control-h);" in rules[fields]
    assert "height: var(--control-h);" in rules[".with-unit"]
    assert "min-height: var(--control-h);" in rules[".btn"]
    assert "width: var(--control-h);" in rules[".btn-icon"]
    top = ".topbar-tools .tool-select, .topbar-tools .tool-btn, .topbar-tools .quit-btn"
    assert "height: var(--control-h);" in rules[top]
    search = ".settings-search-input, .works-search-input, .library-search-input"
    assert "height: var(--control-h);" in rules[search]
    # no button, list or field of the screens has a height of its own any more
    for selector, body in rules.items():
        if selector.startswith((".status", ".legend", ".job-forget", ".chip", ".nav")):
            continue
        if re.search(r"\b(btn|select|input)\b", selector):
            assert not re.search(r"(?<![-\w])(min-)?height: (2[0-9]|3[0-4])px", body), selector
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    line = html[html.index('for="provider-select"') : html.index('id="provider-coverage"')]
    assert 'id="provider-select"' in line and 'id="sources-open"' in line


def test_a_field_stands_out_from_its_ground_and_a_button_takes_it() -> None:
    """Buttons and fields had the same ground and looked alike (a user, 2026-11-02). A field or a
    list takes the ground opposite to the one around it, the card's on the page and the page's on
    a card; a button has none of its own and is drawn by its border. The surfaces painted with the
    card's ground say so to their fields, and a zone's line, the page's ground inside its step,
    says the card's again. The Library's groups of actions are cards, so their buttons are not
    bare on the page. The top and bottom bars' controls, their lists included, take the bar's
    ground (the same user, the same day)."""
    css = (UI / "styles.css").read_text(encoding="utf-8")
    rules = _css_rules(css)
    base = dict(rules)
    assert "--field-bg: var(--bg-2);" in base[":root"]
    fields = 'input[type="text"], input[type="number"], input[type="search"], select, textarea'
    for selector in (
        fields,
        ".with-unit",
        ".settings-search-input, .works-search-input, .library-search-input",
        ".find-input",
    ):
        assert "background: var(--field-bg);" in base[selector], selector
    # the top bar's three tools, its list too, take the bar's ground: they are the bar's; and
    # the bottom bar's
    assert "background" not in base[".topbar-tools .tool-select"].replace("background-position", "")
    assert "background: transparent;" in base[".status-select"]
    grey = [".plan-step", ".dialog", ".question", ".find-bar"]
    grey.append(".library-act")
    assert base[", ".join(grey)].strip() == "--field-bg: var(--bg);"
    for surface in grey:  # each of them really is painted with the card's ground
        assert any(sel == surface and "background: var(--bg-2);" in body for sel, body in rules), (
            surface
        )
    zone = [body.strip() for sel, body in rules if sel == ".zone-item"]
    assert "--field-bg: var(--bg-2);" in zone
    assert any(sel == ".zone-item" and "background: var(--bg);" in body for sel, body in rules)
    assert "background: transparent;" in base[".btn"]
    top = ".topbar-tools .tool-select, .topbar-tools .tool-btn, .topbar-tools .quit-btn"
    assert "background-color: transparent;" in base[top]


def test_a_zones_settings_are_lined_up_with_the_steps() -> None:
    """A zone's lists and sliders have a name on the left and start where the step's own do."""
    app_map = (UI / "map.js").read_text(encoding="utf-8")
    for name, control in (("quality", "detail"), ("provider", "imagery"), ("colours", "colours")):
        assert f'line(t("plan.{name}"), {control}),' in app_map
    css = (UI / "styles.css").read_text(encoding="utf-8")
    for selector in (".plan-line, .zone-line", ".plan-steps .colour-row"):
        rule = re.search(re.escape(selector) + r" \{[^}]*\}", css)
        assert rule and "grid-template-columns: var(--name-w) " in rule.group(0), selector
    # the names are narrower in a card, for its lists and its sliders
    assert re.search(r"\.plan-zones \.zone-item \{ --name-w: calc\(var\(--step-name-w\) - ", css)


def test_every_button_has_the_text_of_a_field() -> None:
    """A small button had 12 px of text and the others 13.5, chosen case by case, and a button took
    the size of the note it sat in (a user, 2026-11-02): every button has the text of the field and
    the list beside it, the page's text style, so the text size still draws it larger. The small
    button is gone; the bottom bar keeps its own size, the app's frame's laid over it too (its
    zoom's 100 % stood larger than the text size's beside it, and low in its button, 2026-11-11),
    and the top bar's tools set theirs."""
    css = (UI / "styles.css").read_text(encoding="utf-8")
    rules = dict(_css_rules(css))
    assert "font-size: var(--fs);" in rules[".btn"]
    assert rules[".statusbar .btn, .frame-foot .btn"].strip() == "font-size: inherit;"
    assert (
        "font-size: 12px;"
        in rules[".topbar-tools .tool-select, .topbar-tools .tool-btn, .topbar-tools .quit-btn"]
    )
    for name in ("styles.css", INDEX_FILE, "app.js", "map.js", "settings.js"):
        assert "btn-small" not in (UI / name).read_text(encoding="utf-8"), name


def test_shift_and_a_drag_choose_the_squares_of_a_rectangle() -> None:
    """Clicking every square of a route one by one was long (a user, 2026-09-22): Shift held, the
    mouse down and the pointer moved draws a rectangle, and every whole square in it is chosen as
    it goes; drawn back, they leave again. Started on a square already chosen, the rectangle takes
    squares out instead. A Shift+click that does not move still puts a point of a free shape, and
    the click that ends the drag chooses nothing more."""
    js = (UI / "map.js").read_text(encoding="utf-8")
    press = re.search(r"\n  function sweepPress\(ev, latlng\) \{.*?\n  \}\n", js, re.S)
    assert press is not None
    assert "viewLevel() < GRID_MIN_ZOOM" in press.group(0)
    assert "map.dragging.disable()" in press.group(0)  # the map would follow the pointer
    assert "ctx.tiles().includes(under)" in press.group(0)  # from a chosen square: it takes out
    to = re.search(r"\n  function sweepTo\(latlng, ev\) \{.*?\n  \}\n", js, re.S)
    assert to is not None
    assert "SWEEP_MOVE_PX" in to.group(0)  # a click that does not move is still a zone's point
    assert "ctx.sweep.to(tilesInBounds(box))" in to.group(0)
    assert "drawSweepBox(sweep.from, latlng, sweep.removing)" in to.group(0)
    end_fn = re.search(r"\n  function sweepEnd\(\) \{.*?\n  \}\n", js, re.S)
    assert end_fn is not None
    assert "map?.dragging.enable()" in end_fn.group(0) and "skipClick = true" in end_fn.group(0)
    assert 'if (removing) ctx.toast(t("map.swept_out", { n }));' in end_fn.group(0)
    click = re.search(r"\n  function onMapClick\(ev\) \{.*?\n  \}\n", js, re.S)
    assert click is not None and "if (skipClick)" in click.group(0)
    assert 'el.addEventListener("mousedown"' in js
    assert 'document.addEventListener("mouseup", sweepEnd)' in js
    help_list = re.search(r"\n  function renderHelp\(\) \{.*?\n  \}\n", js, re.S)
    assert help_list is not None and 't("step1.lead", { shift })' in help_list.group(0)

    app_js = (UI / "app.js").read_text(encoding="utf-8")
    taking = _function_body(app_js, "sweepTo")
    assert "sweepBefore.filter((name) => !inside.has(name))" in taking  # the rectangle, taken out
    assert "wanted.length >= MAX_BUILD_TILES" in taking  # never more than one build takes
    assert "tilesInBuilds(activeJobs())" in taking  # a tile being built is not chosen again
    assert "sweep: { start: sweepStart, to: sweepTo, end: sweepEnd }," in app_js
    css = (UI / "styles.css").read_text(encoding="utf-8")
    assert ".plan-map .osxp-sweep-box {" in css and ".osxp-sweep-box.is-removing {" in css
    for lang in ("en", "fr"):
        texts = _node_json(
            "i18n.js",
            f'(globalThis.document = {{documentElement: {{}}}}, m.setLanguage("{lang}"),'
            ' [m.t("step1.lead", {shift: "Shift"}), m.t("map.swept", {n: 7}),'
            ' m.t("map.swept_out", {n: 3}), m.t("map.swept_max", {n: 500})])',
        )
        assert "Shift" in texts[0] and "7" in texts[1] and "3" in texts[2] and "500" in texts[3]


def _sweep_script(app_js: str, scenario: str) -> str:
    """The page's own sweep, hand and flight plan code under node, with the rest stubbed."""
    sweep_end = _function_body(app_js, "sweepEnd")
    sweep = app_js[app_js.index("\nlet sweepBefore = null;") : app_js.index(sweep_end)] + sweep_end
    return "\n".join(
        [
            "import { PLAN_KEY, excluding, groupsOf, levelOf, newFlightPlan, toSaved }"
            ' from "./flightplan.js";',
            "const pageKeep = () => {};",
            "const MAX_BUILD_TILES = 500;",
            "const activeJobs = () => [];",
            "const tilesInBuilds = () => new Set();",
            "const selectionChanged = () => {};",
            "const state = { tiles: [], byHand: new Set(), flightPlan: null };",
            sweep,
            _function_body(app_js, "handChanged"),
            _function_body(app_js, "setFlightPlanState"),
            scenario,
        ]
    )


SWEEP_BACK = """
const squares = { ends: ["+47+008"], along: ["+46+006", "+45+006", "+44+006"] };
const answer = { from: "LSZH", to: "LGAV", points: [], radius_km: 15, squares };
state.flightPlan = newFlightPlan(answer, { ends: 16, along: 14 });
state.tiles = ["+47+008", "+46+006", "+45+006"]; // +44+006 left out, as by the cap
const view = (name) => ({
  chosen: state.tiles.includes(name),
  byHand: state.byHand.has(name),
  zl: levelOf(name, {
    byHand: state.byHand, groups: groupsOf(state.flightPlan),
    levels: state.flightPlan.levels, stepZl: 16, maxZl: 19,
  }),
});
const out = { before: view("+45+006") };
sweepStart(true); // started on a chosen square: the rectangle takes out
sweepTo(["+46+006", "+45+006"]);
out.during = view("+45+006");
sweepTo(["+46+006"]); // drawn back: +45+006 outside it again
sweepEnd();
out.after = view("+45+006");
out.outAfterRemoving = [...state.flightPlan.excluded];
sweepStart(false);
sweepTo(["+44+006"]);
out.added = view("+44+006");
sweepTo([]); // drawn back to nothing
sweepEnd();
out.addedThenLeft = view("+44+006");
out.outAfterAdding = [...state.flightPlan.excluded];
process.stdout.write(JSON.stringify(out));
"""


def test_a_sweep_drawn_back_leaves_the_route_as_it_was() -> None:
    """A sweep that takes two squares of the route out, then is drawn back over one of them, puts
    that one back as it was: the plan's, at the route's level. Each step was measured from the one
    before, so it came back as the pilot's own, at step 1's level (four times the imagery), out of
    the plan, and kept when the plan was deleted (review of 2026-09-26). A sweep that adds a square
    of the plan the cap had left out, then leaves it again, does not take it out of the plan."""
    if NODE is None:
        pytest.skip("node is not installed")
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    got = _run_node(_sweep_script(app_js, SWEEP_BACK))
    assert got["before"] == {"chosen": True, "byHand": False, "zl": 14}
    assert got["during"]["chosen"] is False
    assert got["after"] == got["before"], got["after"]
    assert got["outAfterRemoving"] == ["+46+006"]  # the square still in the rectangle
    assert got["added"] == {"chosen": True, "byHand": True, "zl": 16}
    assert got["addedThenLeft"] == {"chosen": False, "byHand": False, "zl": 14}
    assert got["outAfterAdding"] == ["+46+006"]


def test_the_legend_says_what_the_view_is_worth_in_a_builds_terms() -> None:
    """The map's zoom is the web-mercator level, so what a pilot sees while panning is what that
    level would put on the ground. They asked for it in those words: it "helps to get an impression
    of just how a given provider's imagery will look at the desired ortho ZL" (2026-09-24).

    Below the levels a build offers the name would only repeat the number, so the ground size
    alone is said.
    """
    said = _node_json(
        "map.js",
        "[[18, 46], [16, 46], [12, 46], [8, 46]].map(([z, lat]) => m.viewLabel(z, lat))",
    )
    assert said[0] == "Very sharp, about 40 cm per pixel \u00b7 ZL18"
    assert said[1] == "Standard, about 2 m per pixel \u00b7 ZL16"
    assert said[2] == "Very coarse, about 27 m per pixel \u00b7 ZL12"
    assert said[3] == "about 425 m per pixel \u00b7 ZL8", "no name below the levels a build offers"

    # past the provider's own ceiling the map enlarges what it already has, so the line stops
    # promising a sharpness no build can deliver and says what the provider really gives
    # (a user zoomed to ZL18 on EOX, which stops at ZL14, 2026-09-25)
    over = _node_json(
        "map.js",
        '[[18, 46, 14, "EOX"], [14, 46, 14, "EOX"], [18, 46, null, ""]]'
        ".map(([z, lat, cap, name]) => m.viewLabel(z, lat, cap, name))",
    )
    assert over[0] == "ZL18 enlarged: EOX stops at ZL14, about 7 m per pixel"
    assert over[1] == "Low, about 7 m per pixel \u00b7 ZL14", "at the ceiling nothing is enlarged"
    assert over[2] == "Very sharp, about 40 cm per pixel \u00b7 ZL18", "no ceiling, nothing to warn"

    # and the ceiling the line measures against is the one the base layer stops downloading at,
    # read from the same expression, so the warning cannot land on a different zoom
    caps = _node_json(
        "map.js",
        "[{ max_zl: 14 }, { max_zl: 22 }, { max_zl: 19 }, {}, null].map((p) => m.nativeCeiling(p))",
    )
    assert caps == [14, 19, 19, 19, 19], "a provider claiming more than the engine serves is capped"
    code_ = (UI / "map.js").read_text(encoding="utf-8")
    assert "maxNativeZoom: nativeCeiling(p)," in code_, "the layer reads it"
    assert "const ceiling = shown ? nativeCeiling(shown) : null;" in code_, "the legend reads it"
    assert "viewLabel(...viewNow())" in code_

    # and the legend puts it on the map, redrawn when the zoom or the latitude moves under it
    code = (UI / "map.js").read_text(encoding="utf-8")
    legend = code[code.index("function renderLegend()") : code.index("function bordersToggle()")]
    # the level alone on the line, the whole sentence on hover (the same user found it long,
    # 2026-09-26); past the ceiling the line still says the view is enlarged
    assert (
        'h("p", { class: "legend-view", title: t("map.view", { label: viewLabel(...viewNow()) }) }'
        in legend
    )
    assert 't("map.view", { label: short })' in legend
    assert 't("map.view_over_short", { zl: zoomNow }) : t("map.view_zl", { zl: zoomNow })' in legend
    assert "head: legendView," in legend, "the view line first, the chevron at its end"
    draw = _function_body((UI / "legend.js").read_text(encoding="utf-8"), "drawLegend")
    assert 'h("div", { class: "legend-head" }, head(), fold), ...body()' in draw
    tables = _i18n_tables()
    assert tables["fr"]["map.view_zl"] == tables["en"]["map.view_zl"] == "ZL{zl}"
    assert tables["fr"]["map.view_over_short"] == "ZL{zl}, agrandie"
    for event in ("moveend", "zoomend"):
        handler = code[code.index(f'm.on("{event}"') :]
        called = handler[: handler.index("});")].splitlines()
        assert any(line.strip().startswith("renderLegend();") for line in called), event

    # The source is chosen in step 1, not on the map, and the street map replaces it altogether:
    # both go through setBaseLayer, so the line is drawn again there. A user switched to EOX at
    # ZL18 and the line went on promising 40 cm per pixel over an enlarged ZL14 tile (2026-09-25).
    swap = code[code.index("function setBaseLayer(") :]
    swap = swap[: swap.index("\n  }\n")].splitlines()
    assert any(line.strip().startswith("renderLegend();") for line in swap), "setBaseLayer"
    tables = _i18n_tables()
    for lang in ("fr", "en"):
        assert "map.view" in tables[lang] and "map.view_coarse" in tables[lang]


def test_the_map_says_when_its_imagery_has_nothing_here() -> None:
    """One yellow line at the bottom when the source has nothing where the pilot is looking,
    decided once per view, when Leaflet has every tile back (`load`), so it is the same at every
    zoom and in every window (a user, 2026-09-25).

    It used to count failed tiles and speak at six: at the deepest zoom a view holds four, so a
    switch from Bing to Esri Clarity there, which has no ZL19 over France, left the map blank
    without a word. The coverage is asked first, so a source of one country says the same thing
    at every zoom whether it answers white, black or 404 outside its own.
    """
    code = (UI / "map.js").read_text(encoding="utf-8")
    layer = code[
        code.index("function providerLayer(") : code.index("// -- the colours, live on the map")
    ]
    loading = layer[layer.index('layer.on("loading", () => {') :]
    assert "came = 0;" in loading[: loading.index("});")], "a new view starts with nothing counted"
    assert 'layer.on("tileload", () => {' in layer and "came += 1;" in layer
    load = layer[layer.index('layer.on("load", () => {') :]
    decided = "if (layer !== base) return;\n      setNotice(imageryNotice(code, came));"
    assert decided in load, "decided on load"
    assert ">= 6" not in layer and "failed += " not in layer, "no count of failures, no threshold"
    # an error keeps one tile of the view, asked again to learn why (the next test), not a count
    assert 'layer.on("tileerror", (ev) => {\n      failed = ev.coords;\n    });' in layer

    rule = code[code.index("function imageryNotice(") : code.index("function setNotice(")]
    outside = rule.index("!sourceCovers(p, tileName(c.lat, wrapLon(c.lng)))")
    nothing = rule.index("if (came) return")
    assert outside < nothing, "the coverage first: one fact, one sentence, at every zoom"
    assert "const c = map.getCenter();" in rule and "getBounds" not in rule, "the middle square"

    # the engine's own rule, driven: Paris, Lyon and Toulouse are not PDOK's; Amsterdam is, and a
    # square across the border is too, as for a build
    nl = '{"extent_bounds": [3.06, 50.72, 7.26, 53.76]}'
    said = _node_json(
        "sources.js",
        f'["+48+002", "+45+004", "+43+001", "+52+004", "+50+006"]'
        f".map((name) => m.sourceCovers({nl}, name))",
    )
    assert said == [False, False, False, True, True]
    assert _node_json("sources.js", 'm.sourceCovers({"extent_bounds": null}, "+45+004")') is True
    tables = _i18n_tables()
    for lang in ("fr", "en"):
        assert "map.base_outside" in tables[lang] and "map.base_failed" in tables[lang]


def test_the_map_says_when_its_source_refuses_this_computer() -> None:
    """Esri's network answered "Access Denied" to a user's address for two days, and the map said
    only that no imagery came (his log, 2026-10-07). When not one image of a view came, the page
    asks one of its tiles again through api(), which reads what an <img> cannot: the engine's 502
    carrying NET_FORBIDDEN, its answer to a 403 from the source (`test_api_map.py`), is said as a
    refusal of this computer. Any other answer leaves the notice as it was, and a new view or
    another source since then keeps its own."""
    from orthostudio.api.map_api import _failed
    from orthostudio.errors import OsxpError

    def answer(code: str) -> list[Any]:
        """The engine's own answer for a tile of Esri World Imagery that failed with ``code``."""
        context = {
            "provider": "Arc",
            "host": "services.arcgisonline.com",
            "url": "https://services.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer"
            "/tile/8/154/213",
            "tile": "8/213/154",
            "chunk": "8/213/154",
            "status": 403,
            "timeout": 20,
            "reason": "no answer after 3 attempt(s)",
        }
        res = _failed(OsxpError(code, context=context)).response()
        return [res.status_code, json.loads(bytes(res.body))]

    refused = answer("NET_FORBIDDEN")
    others = [answer(c) for c in ("NET_TIMEOUT", "NET_UNEXPECTED_STATUS", "NET_RATE_LIMITED")]
    cases = [refused, *others, [204, None], [502, None], [403, refused[1]]]
    got = _node_json("map.js", f"{json.dumps(cases)}.map(([s, b]) => m.tileRefused(s, b))")
    assert got == [True, False, False, False, False, False, False]

    code = (UI / "map.js").read_text(encoding="utf-8")
    layer = code[
        code.index("function providerLayer(") : code.index("// -- the colours, live on the map")
    ]
    load = layer[layer.index('layer.on("load", () => {') :]
    # asked only when not one image of the view came, with a tile of that very view
    assert "if (came || !tile) return;" in load
    assert "tileRefusal(layer.getTileUrl(tile)).then((refused) => {" in load
    # said only while that view of that source is still the one on screen
    assert (
        "if (refused && layer === base && failed === tile) "
        'setNotice(t("map.base_refused", { provider: providerLabel(code) }));'
    ) in load
    ask = code[code.index("async function tileRefusal(") :]
    ask = ask[: ask.index("\n  }\n")]
    # through api(), as every request to the engine (the one fetch left reads the borders)
    assert 'await ctx.api("GET", url);' in ask
    assert "return tileRefused(err?.status, err?.detail);" in ask
    tables = _i18n_tables()
    assert tables["fr"]["map.base_refused"].startswith("{provider} refuse votre connexion")
    assert tables["en"]["map.base_refused"].startswith("{provider} refuses your connection")
    # the line never runs under the legend: at the bottom right, as wide as its words up to what
    # the legend, at most 45 % at the bottom left, leaves
    rules = dict(_css_rules((UI / "styles.css").read_text(encoding="utf-8")))
    notice, legend = rules[".map-notice"], rules[".map-legend"]
    for needle in ("bottom: 34px;", "right: 10px;", "width: max-content;"):
        assert needle in notice, needle
    assert "max-width: calc(55% - 30px);" in notice
    assert "left:" not in notice and "transform" not in notice
    assert "left: 10px;" in legend and "max-width: 45%;" in legend


def test_the_map_asks_a_users_source_under_its_address() -> None:
    """A browser keeps a map tile a day under its URL, and the URL named only the source's code:
    after a source of the user's changed address, the map showed the old address's images for the
    tiles already seen. The engine names the folder of such a source (``cache``, its address in
    it); the page ends its tile URLs with it, and a shipped source's URLs stay as they were, so
    the browser keeps every tile it already has."""
    code = (UI / "map.js").read_text(encoding="utf-8")
    version = code[code.index("function tileVersion(code)") : code.index("function providerLayer(")]
    assert (
        'p && p.cache && p.cache !== p.code ? `?v=${encodeURIComponent(p.cache)}` : ""' in version
    )
    urls = [line for line in code.splitlines() if "`api/map/${encodeURIComponent(code)}/" in line]
    assert len(urls) == 2, "the base layer and the colours"
    assert all("${tileVersion(code)}`" in line for line in urls), "the same URL for both"


def test_the_map_stays_where_it_was_left_while_another_screen_is_shown() -> None:
    """While Works, the Library or Settings is shown, the map is hidden and measures 0 by 0.
    Leaflet was told so, and on coming back `show` measured again from it and moved the map by
    half its width and height: every build, which shows Works, left the map elsewhere (a user,
    2026-09-25). Measured in the page: three round trips, the same centre at ZL12 and ZL16."""
    code = (UI / "map.js").read_text(encoding="utf-8")
    watch = code[code.index("new ResizeObserver(") :]
    watch = watch[: watch.index(".observe(el);")]
    assert "if (entry.contentRect.width && entry.contentRect.height)" in watch, (
        "not a box of nothing"
    )
    assert "m.invalidateSize({ animate: false, pan: false })" in watch


def test_the_map_stops_where_every_build_stops() -> None:
    """The level lists, the zones and the engine's map route all stop at ZL19; the map went one
    step further, to 20, where every source was only enlarged (a user, 2026-09-25)."""
    code = (UI / "map.js").read_text(encoding="utf-8")
    assert "const MAX_NATIVE_ZOOM = 19;" in code
    assert "maxZoom: MAX_NATIVE_ZOOM, // the deepest level anything is built at" in code
    assert "maxZoom: 20" not in code
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert "for (let zl = ZONE_ZL_MIN; zl <= Math.min(19, maxZl); zl += 1) {" in app_js


def test_the_level_lists_start_at_the_coarsest_level_named_in_both_languages() -> None:
    """Step 1's list and the zones' start at ZL11: some sources show another photo there, blurred
    but with no clouds, where ZL12 shows cumulus (a user, 2026-11-14)."""
    assert "export const ZONE_ZL_MIN = 11;" in (UI / "geo.js").read_text(encoding="utf-8")
    assert '  11: () => t("detail.11"),' in (UI / "map.js").read_text(encoding="utf-8")
    i18n = (UI / "i18n.js").read_text(encoding="utf-8")
    assert '"detail.11": "Le plus grossier",' in i18n and '"detail.11": "Coarsest",' in i18n


def test_an_error_in_one_line_says_what_to_do_as_well() -> None:
    """The engine sends what happened and what to do. The one-line form,
    used by every toast and every note under a button, kept the first half only, so they said
    what went wrong and never what to do about it (found in review, 2026-09-24). Both halves now,
    the page's own words where it has them and the engine's where it has none."""
    script = """
    const own = await m.mockApi("DELETE", "/api/sources/Nope").catch((e) => e);
    const engines = await m.mockApi("DELETE", "/api/jobs/no-such").catch((e) => e);
    const words = m.codeWords(own.detail.error);
    process.stdout.write(JSON.stringify({
      own: m.errorMessage(own), ownWords: words, engines: m.errorMessage(engines),
      enginesError: engines.detail.error,
    }), () => process.exit(0));
    """
    got = _node_mock(script)
    message, remedy = got["ownWords"]
    assert got["own"] == f"CFG_PROVIDER_UNKNOWN: {message} {remedy}", "the page's own two halves"
    e = got["enginesError"]
    assert e["code"] == "SYS_WORKING_DIR_INVALID" and e["remedy"], (
        "a code the page has no words for"
    )
    assert got["engines"] == f"SYS_WORKING_DIR_INVALID: {e['message']} {e['remedy']}"


# The codes that had French words before the rule below, written for the page on purpose; the
# engine raises each somewhere with a sentence or a remedy of its own, and the page's words stand.
FRENCH_BEFORE_THE_RULE = frozenset(
    {
        "CFG_DATA_DIR_INVALID", "CFG_PROVIDER_UNKNOWN", "DEM_TILE_UNAVAILABLE",
        "DSF_GLOBAL_SCENERY_MISSING", "IMG_TILE_MISSING", "IMG_TILE_PLACEHOLDER", "NET_TIMEOUT",
        "SYS_DISK_FULL", "SYS_UPSTREAM_FAILED", "TEX_MISSING", "XP_DIR_NOT_FOUND",
        "XP_GLOBAL_SCENERY_NOT_FOUND", "XP_RUNNING", "ZONE_INVALID",
    }
)  # fmt: skip


def _codes_raised_with_own_words() -> set[str]:
    """The engine's codes raised somewhere with a ``message`` or a ``remedy`` of their own, read
    from the syntax tree (a code named by a module constant, as ``_CORRUPT_CODE``, counts)."""
    out: set[str] = set()
    for path in UI.parent.rglob("*.py"):  # the orthostudio package
        tree = ast.parse(path.read_text(encoding="utf-8"))
        consts = {
            target.id: node.value.value
            for node in tree.body
            if isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and node.args):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if name != "OsxpError":
                continue
            first = node.args[0]
            code = first.value if isinstance(first, ast.Constant) else None
            if code is None and isinstance(first, ast.Name):
                code = consts.get(first.id)
            if isinstance(code, str) and any(k.arg in ("message", "remedy") for k in node.keywords):
                out.add(code)
    return out


def _page_code_words(lang: str) -> dict[str, str]:
    """The page's words for each code in ``lang``, as their source text (``CODES`` in i18n.js)."""
    js = (UI / "i18n.js").read_text(encoding="utf-8")
    block = js[js.index("const CODES = {") :]
    start = block.index(f"  {lang}: {{")
    body = block[start : block.index("\n  },", start)]
    found = re.finditer(
        r"^\s{4}([A-Z][A-Z0-9_]+)\s*:(.*?)(?=^\s{4}[A-Z][A-Z0-9_]+\s*:|\Z)", body, re.M | re.S
    )
    return {m.group(1): m.group(2) for m in found}


def test_the_engines_errors_are_said_in_french_and_never_with_a_hole() -> None:
    """86 of the engine's 120 codes had no French words, so a French page showed them in English
    (found in review, 2026-09-24). Every code now has French words, but one the engine raises
    somewhere with a sentence or a remedy of its own: there a translation of its general sense
    would replace precise words with vaguer ones, or wrong ones (``MASK_CUSTOM_EXTENT_INVALID``
    would have said to check a PNG where the engine says the feature does not exist yet), so the
    engine's words stand. English keeps the engine's words.

    The words name only what the engine's own sentence names, and a code raised with other facts
    elsewhere cannot print a brace: words naming something the error did not send give way to
    the engine's."""
    from orthostudio import errors

    specs = {spec.code: spec for spec in errors._SPECS}
    own = _codes_raised_with_own_words() & set(specs)
    french = _page_code_words("fr")
    missing = sorted(set(specs) - set(french) - own)
    assert missing == [], f"no French words, and the engine has no words of its own for: {missing}"
    stray = sorted(own & set(french) - FRENCH_BEFORE_THE_RULE)
    assert stray == [], f"raised with words of their own, so leave them to the engine: {stray}"
    for code, text in french.items():
        if code not in specs or code in FRENCH_BEFORE_THE_RULE:
            continue
        named = set(re.findall(r"\{(\w+)\}", text))
        declared = set(re.findall(r"\{(\w+)", specs[code].message + specs[code].remedy))
        assert named <= declared, (code, sorted(named - declared))
    assert "\u2014" not in "".join(french.values()) and "\u2013" not in "".join(french.values())

    # the words in use, and the engine's when the error did not send what they name
    said = _node_json(
        "i18n.js",
        """(() => {
          globalThis.document = { documentElement: {} };
          m.setLanguage("fr");
          const whole = m.codeText("NET_FORBIDDEN", { host: "tiles.example" });
          const hole = m.codeText("NET_FORBIDDEN", {});
          m.setLanguage("en");
          const english = m.codeText("NET_FORBIDDEN", { host: "tiles.example" });
          return [whole, hole, english];
        })()""",
    )
    assert said[0][0] == "Le serveur tiles.example a refusé la requête (HTTP 403)."
    assert said[1] is None, "a hole gives way to the engine's own words (codeWords)"
    assert said[2] is None, "English keeps the engine's words"


def test_a_number_in_settings_says_its_range_and_its_default_first() -> None:
    """A user wanted to see where the recommended value of a setting lies before moving it, above
    all among the expert ones: every number now starts its explanation, in bold, with what it may
    take and what it is unless changed (2026-09-25). Only the bounds the schema holds, which the
    engine checks; a number it does not bound says its default alone. Measured in the page: 23
    fields, in both languages."""
    said = _node_json(
        "settings.js",
        """(() => {
          const cases = [
            [{ minimum: 0, maximum: 30, default: 10 }, "°"],
            [{ minimum: 0, default: 200 }, "km²"],
            [{ exclusiveMinimum: 0, default: 2 }, ""],
            [{ default: 19 }, "ZL"],
            [{ minimum: 14, maximum: 20, default: 18 }, "ZL"],
            [{ minimum: 0, exclusiveMaximum: 50, default: 3 }, "million"],
            [{}, ""],
          ];
          return cases.map(([prop, unit]) => m.rangeText(prop, unit));
        })()""",
    )
    assert said == [
        "From 0 to 30°, 10° by default.",
        "0 km² or more, 200 km² by default.",
        "More than 0, 2 by default.",
        "ZL19 by default.",
        "From ZL14 to ZL20, ZL18 by default.",
        "From 0 to less than 50 million, 3 million by default.",
        "",
    ]
    code = (UI / "settings.js").read_text(encoding="utf-8")
    assert 'const range = control.type === "number" ? rangeText(prop, unit) : "";' in code
    assert 'h("strong", { class: "hint-range" }, range)' in code, "first, and in bold"
    tables = _i18n_tables()
    for lang in ("fr", "en"):
        for key in ("between", "at_least", "above", "default"):
            assert f"settings.x.range_{key}" in tables[lang], (lang, key)


def test_the_colour_previews_in_settings_use_the_room_they_have() -> None:
    """A user found the two colour previews of Settings too small to see the change (Paul,
    2026-09-25): they were 148 px, from a photo of 256 px, with room left beside them. There they
    now share the card's width up to the photo's own 256 px, side by side, the words under them.
    Measured in the page at a window of 1024 px: 222 px each. The Plan's small ones stay as they
    were."""
    settings = (UI / "settings.js").read_text(encoding="utf-8")
    assert "}), { size: 256, wide: true });" in settings, "Settings asks for the wide one"
    preview = (UI / "preview.js").read_text(encoding="utf-8")
    assert 'class: wide ? "photo-preview is-wide" : "photo-preview"' in preview
    assert "wide = false," in preview, "the others keep their size"
    rules = dict(_css_rules((UI / "styles.css").read_text(encoding="utf-8")))
    shot = rules[".photo-preview.is-wide .photo-shot"]
    assert "flex: 1 1 0;" in shot and "max-width: 256px;" in shot, "shared, never above the photo"
    assert "aspect-ratio: 1 / 1;" in rules[".photo-preview.is-wide .photo-canvas"]
    assert "flex-basis: 100%;" in rules[".photo-preview.is-wide .photo-words"], "the words under"
    assert "width: 110px; height: 110px;" in rules["#plan-preview .photo-canvas"]


_PREVIEW_FAKES = """
globalThis.document = { documentElement: {} };
const images = [];
globalThis.Image = class {
  constructor() { this.on = { load: [], error: [] }; images.push(this); }
  addEventListener(name, fn) { this.on[name].push(fn); }
  set src(value) { this.url = value; }
  fire(name) { for (const fn of this.on[name]) fn(); }
};
// the page's h(), reduced to what a redraw compares and to what a canvas is asked
const h = (tag, attrs, ...kids) => {
  const el = { tag, attrs: {}, kids: kids.flat(), classes: [], drawn: [] };
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") el.classes.push(...String(v).split(" "));
    else el.attrs[k] = String(v);
  }
  el.classList = {
    add: (c) => { if (!el.classes.includes(c)) el.classes.push(c); },
    remove: (c) => { el.classes = el.classes.filter((x) => x !== c); },
  };
  Object.defineProperty(el, "textContent", {
    set(v) { el.text = v; },
    get() { return el.text; },
  });
  if (tag === "canvas") {
    const side = Number(el.attrs.width);
    el.getContext = () => ({
      drawImage: (image) => el.drawn.push(images.indexOf(image)),
      getImageData: () => ({
        data: new Uint8ClampedArray(side * side * 4), width: side, height: side,
      }),
      putImageData: () => {},
    });
  }
  return el;
};
const attributes = (el) => JSON.stringify([el.classes.join(" "), el.attrs]);
const shots = (el) => el.kids.filter((k) => k.classes && k.classes.includes("photo-shot"));
const hidden = (el) => shots(el).map((s) => s.classes.includes("is-quiet"));
const drawn = (el) => shots(el)[0].kids[0].drawn;  // which image the "as delivered" canvas shows
const sample = (provider) => ({
  url: `/api/photo-sample?provider=${provider}&lat=39.77477&lon=-56.07422`,
  tile: "+39-057", lat: 39.77477, lon: -56.07422,
});
const plain = { brightness: 0, contrast: 0, saturation: 0 };
const toned = { brightness: -0.1, contrast: -0.1, saturation: -0.2 };
const m = await import("./preview.js");
"""


def test_a_preview_with_no_photo_is_kept_by_the_redraws() -> None:
    """Over water the source has no photo, and the preview hides its two images. Marked on its
    box, it differed from the twin a redraw draws anew, whose image had not failed yet, so every
    change of a setting replaced it: the two images came back for an instant and the whole page
    grew then shrank (the map over the Atlantic, in a Windows VM, 2026-10-02). The mark is on the
    images: the box is the same as its twin, which a redraw keeps (app.js morphNode), and the twin
    itself knows there is no photo there."""
    if NODE is None:
        pytest.skip("node is not installed")
    script = (
        _PREVIEW_FAKES
        + """
    const shown = m.colourPreview(h, sample("BI"), plain, { size: 256, wide: true });
    images[0].fire("error");  // the engine: no photo here (IMG_TILE_PLACEHOLDER)
    const twin = m.colourPreview(h, sample("BI"), plain, { size: 256, wide: true });
    process.stdout.write(JSON.stringify({
      same: attributes(shown) === attributes(twin),
      hidden: hidden(shown),
      twin: hidden(twin),
      asked: images.length,
    }));
    """
    )
    assert _run_node(script) == {
        "same": True,
        "hidden": [True, True],
        "twin": [True, True],
        "asked": 1,
    }
    rules = dict(_css_rules((UI / "styles.css").read_text(encoding="utf-8")))
    assert "display: none;" in rules[".photo-shot.is-quiet"]
    assert ".photo-preview.is-quiet .photo-shot" not in rules


def test_a_preview_drawn_anew_never_shows_empty_frames() -> None:
    """Changing the source or the colours draws a new preview, and it asked for its image again:
    empty frames for an instant, then the image, and over water the frames came and went, the page
    jumping at each change (a Windows VM, 2026-10-02). The preview now remembers the images by
    address and starts a new one from what it showed last."""
    if NODE is None:
        pytest.skip("node is not installed")
    script = (
        _PREVIEW_FAKES
        + """
    const out = {};
    // the colours change, the image is in hand: painted at once, nothing asked again
    const first = m.colourPreview(h, sample("BI"), plain, { size: 256, wide: true });
    images[0].fire("load");
    const recoloured = m.colourPreview(h, sample("BI"), toned, { size: 256, wide: true });
    out.recoloured = { asked: images.length, drawn: drawn(recoloured), hidden: hidden(recoloured) };
    // over water: no photo, and the colours change: the frames stay hidden, nothing asked again
    const sea = m.colourPreview(h, sample("GO2"), plain, { size: 256, wide: true });
    images[1].fire("error");
    const seaToned = m.colourPreview(h, sample("GO2"), toned, { size: 256, wide: true });
    out.sea = { asked: images.length, hidden: hidden(seaToned) };
    // another source over the same water: hidden while it comes, shown if it has a photo
    const other = m.colourPreview(h, sample("EOX"), plain, { size: 256, wide: true });
    out.otherWhileAsked = hidden(other);
    images[2].fire("load");
    out.otherCame = { hidden: hidden(other), drawn: drawn(other) };
    // a source after one with a photo: the last image stays until its own comes
    const next = m.colourPreview(h, sample("ESRI"), plain, { size: 256, wide: true });
    out.nextWhileAsked = { hidden: hidden(next), drawn: drawn(next) };
    // a redraw while that image is under way waits for it rather than asking twice
    m.colourPreview(h, sample("ESRI"), toned, { size: 256, wide: true });
    out.asked = images.length;
    process.stdout.write(JSON.stringify(out));
    """
    )
    assert _run_node(script) == {
        "recoloured": {"asked": 1, "drawn": [0], "hidden": [False, False]},
        "sea": {"asked": 2, "hidden": [True, True]},
        "otherWhileAsked": [True, True],
        "otherCame": {"hidden": [False, False], "drawn": [2]},
        "nextWhileAsked": {"hidden": [False, False], "drawn": [2]},
        "asked": 4,
    }


def test_the_map_goes_to_the_airport_chosen() -> None:
    """A code says nothing about where its airport is: a user chose one and the map stayed where
    it was, so the squares just added were somewhere off the screen (2026-09-24). Choosing from
    the list and typing the code in full both bring the map over it, keeping the zoom the user
    set but never leaving it so far out that the airport and its squares are not drawn."""
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    body = re.search(r"\n    goTo\(lat, lon\) \{.*?\n    \},\n", map_js, re.S)
    assert body is not None, "map.js offers goTo"
    go = body.group(0)
    assert "if (!map || !Number.isFinite(lat) || !Number.isFinite(lon)) return;" in go
    # a floor, never a setting: someone close over one airfield stays that close over the next
    assert "map.setView([lat, lon], Math.max(map.getZoom(), AIRPORTS_MIN_ZOOM));" in go
    js = (UI / "app.js").read_text(encoding="utf-8")
    for name in ("pickAirport", "addTilesFromPlace"):
        assert "planMap?.goTo(" in _function_body(js, name), name


# -- the levels of a flight plan, run rather than read -----------------------------------------


def _run_in_node(script: str) -> str:
    """Run a piece of the page in node, so a rule about its state is checked and not merely read.

    The tests around it assert that the source says a thing; this one asks the source to do it,
    which is what an ordering bug needs (2026-09-23).
    """
    import tempfile

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "run.mjs"
        path.write_text(script, encoding="utf-8")
        out = subprocess.run([node, str(path)], capture_output=True, text=True, check=False)
        assert out.returncode == 0, out.stderr
        return out.stdout.strip()


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_a_selection_full_of_squares_says_so_in_both_languages() -> None:
    """The cap lived in the mouse sweep alone: a flight plan across a continent added its nine
    hundred squares, and the estimate then refused the whole selection with no way forward but
    taking four hundred out by hand (found in review, 2026-09-23)."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert 't("plan.tiles_capped"' in _function_body(app_js, "sayTilesInBuild")
    assert 't("plan.tiles_capped"' in _function_body(app_js, "toggleTile")
    tables = _i18n_tables()
    for lang in ("fr", "en"):
        words = tables[lang]["plan.tiles_capped"]
        assert "{max}" in words and "{n}" in words, lang


def test_the_map_is_told_when_its_box_changes() -> None:
    """Leaflet works out where a click landed from the size it last measured, and it measures
    only when told. Nothing told it: `invalidateSize` was called when the map was shown and
    never again, so a window resized, a panel opened or the browser's own zoom changed put every
    click somewhere else than where the pointer was (a user drawing a shape, 2026-09-24)."""
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    start = map_js.index("new ResizeObserver(")
    watched = map_js[start : map_js.index(".observe(el);", start) + len(".observe(el);")]
    assert "m.invalidateSize({ animate: false, pan: false })" in watched, "told, without moving"
    assert watched.endswith("}).observe(el);"), "the map's own element is watched"
    # and it is set up where the map is made, on that map's element
    assert map_js.index("function createMap") < start
    assert start < map_js.index("function refreshAirports")


def test_a_point_put_on_the_texture_grid_says_so_and_how_far() -> None:
    """Ctrl+Shift+click puts a point on the texture grid rather than under the pointer, and a
    texture is about seven kilometres a side at ZL16: a user clicked in the middle of his
    village and watched two points appear at the far corners of the map, with nothing saying
    why (2026-09-24). The shortcut list had always said it; the moment it happens had not."""
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    start = map_js.index("function draftPoint(")
    body = map_js[start : map_js.index("\n  function ", start + 1)]
    assert "snapToTextureCorner" in body and 't("draw.snapped"' in body
    assert "routeLength(" in body, "it says how far the point moved"

    tables = _i18n_tables()
    for lang in ("fr", "en"):
        words = tables[lang]["draw.snapped"]
        for field in ("{mod}", "{shift}", "{km}"):
            assert field in words, (lang, field)
        # and it says what to do instead, since the two ways differ only by the modifier
        assert words.count("{mod}") == 2, lang


def test_the_texture_grid_is_drawn_while_a_zone_is_drawn() -> None:
    """And while Ctrl or Cmd is held, alone or with Shift: a click then takes a square of the grid,
    or puts the first point of a shape on it."""
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    start = map_js.index("function renderTextureGrid(")
    body = map_js[start : map_js.index("\n  function ", start + 1)]
    # a zone's drawing only: a cloud's outline, drawn the same way, has no textures to take
    assert "if ((!zs.draft || othersShape()) && !gridKeyHeld) return;" in body
    assert "TEXTURE_GRID_MIN_PX" in body, "and only while the squares can be aimed at"
    assert "zs.nextZl" in body, "at the level the zone will take, not the map's"
    assert "map.getBounds()" in body, "the view only, or it is thousands of lines"

    # redrawn when the view moves, and when the draft changes
    assert "renderTextureGrid();  // the view moved" in map_js
    assert map_js.index("renderTextureGrid();\n    layers.draft.clearLayers();") > 0

    shown = _run_node(
        """
        let gridKeyHeld = false, taken = false, shown = [], field = false;
        const inField = () => field;
        const renderTextureGrid = () => shown.push(gridKeyHeld);
        """
        + _function_body(map_js, "onGridKey")
        + """
        const key = (ctrlKey, metaKey, shiftKey) => {
          shown = [];
          onGridKey({ ctrlKey, metaKey, shiftKey });
          return shown;
        };
        const steps = [key(false, false, true), key(false, true, false), key(false, true, true),
          key(false, false, false), key(true, false, false), key(false, false, false)];
        field = true;
        steps.push(key(true, false, false));
        field = false;
        steps.push(key(true, false, false));
        field = true;
        steps.push(key(true, false, false), key(false, false, false));
        field = false;
        taken = true;
        process.stdout.write(JSON.stringify([...steps, key(false, true, false)]));
        """
    )
    assert shown == [[], [True], [], [False], [True], [False], [], [True], [], [False], []]
    for listener in ('"keydown", onGridKey', '"keyup", onGridKey', '"blur", onGridKey'):
        assert listener in map_js, listener

    css = (UI / "styles.css").read_text(encoding="utf-8")
    assert ".osxp-texture-grid" in css


def test_the_map_fills_the_window_and_a_button_makes_it_smaller() -> None:
    """The button shows only in a very wide window; the choice is kept, said to the app's frame, and
    the button then says how to come back."""
    script = """
      const on = new Set(), sent = [], did = [], heard = {};
      const button = { setAttribute(name, value) { this[name] = value; },
        addEventListener: (name, act) => { heard[name] = act; } };
      const classList = { contains: (c) => on.has(c),
        toggle: (c, yes) => (yes ? on.add(c) : on.delete(c)) };
      const kept = { textContent: JSON.stringify(START) };
      globalThis.document = { documentElement: { classList },
        getElementById: (id) => ({ "map-size": button, "page-kept": kept })[id] };
      globalThis.fetch = async (_url, { body }) => { sent.push(JSON.parse(body).values); };
      const parent = { postMessage: (message) => did.push(message) };
      globalThis.window = { parent, location: { ancestorOrigins: ["http://127.0.0.1:8640"] },
        dispatchEvent: (event) => did.push(event.type) };
      const m = await import("./mapsize.js");
      if (ASKED !== null) m.applySmallMap(ASKED);
      const same = () => button.title === button["aria-label"];
      const seen = () => [on.has("is-small-map"), button.title, same()];
      const out = [];
      m.bindMapSize(); out.push(seen());
      heard.click(); out.push(seen());
      m.applySmallMap(true); heard.click(); out.push(seen());
      await new Promise((resolve) => setTimeout(resolve, 20));
      process.stdout.write(JSON.stringify({ out, sent, did }));
    """
    large, small = [False, "Shrink the map", True], [True, "Enlarge the map", True]
    said = [{"type": "page:small-map", "small": on} for on in (True, False)]
    kept = '{"osxp.smallMap": "1"}'
    first = _run_node(script.replace("START", "{}").replace("ASKED", "null"))
    assert first["out"] == [large, small, large]
    assert first["did"] == ["resize", said[0], "resize", said[1]]  # nothing twice
    assert first["sent"] == [{"osxp.smallMap": "1"}, {"osxp.smallMap": None}]
    again = _run_node(script.replace("START", kept).replace("ASKED", "null"))
    assert again["out"][0] == small
    # the frame's choice wins over the page's own, even said before the button is bound
    asked = _run_node(script.replace("START", kept).replace("ASKED", "false"))
    assert asked["out"][0] == large

    css = (UI / "styles.css").read_text(encoding="utf-8")
    assert re.search(r"\.map-size \{[^}]*display: none;", css)
    room = css[css.index("@media (min-width: 2100px) {") :]
    room = room[: room.index("\n}\n")]
    assert ".map-size { display: grid; }" in room and "--side: calc(50vw - 938px);" in room
    assert "  --side: clamp(var(--pad), 3vw, 48px);\n" in css  # without it, the whole width
    from orthostudio.live.web import UI_DIR

    for page in (UI, UI_DIR):
        assert (page / "index.html").read_text(encoding="utf-8").count('id="map-size"') == 1


def test_the_grid_shows_at_every_zoom_the_page_calls_by_the_same_level() -> None:
    """The map can rest between two levels: the grid follows the level the page says."""
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    assert "map ? viewLevel() : GRID_MIN_ZOOM," in _function_body(map_js, "viewNow")
    # what the map allows from a level on follows the level shown
    assert not re.search(r"getZoom\(\) [<>]=? \w+_MIN_ZOOM", map_js)
    values = re.findall(r"  const (?:TEXTURE_PX|TEXTURE_GRID_MIN_PX|viewLevel) = .*\n", map_js)
    assert len(values) == 3
    got = _run_node(
        """
        const lines = [];
        const clearLayers = () => (lines.length = 0), addLayer = (l) => lines.push(l);
        const layers = { textureGrid: { clearLayers, addLayer } };
        const L = { polyline: () => 1 }, zs = { draft: {}, nextZl: 18 }, gridKeyHeld = false;
        let zoom = 0, gridTooFine = false;
        const view = { getWest: () => 7, getEast: () => 7.2 };
        Object.assign(view, { getNorth: () => 49.1, getSouth: () => 49 });
        const map = { getZoom: () => zoom, getBounds: () => view };
        const othersShape = () => false;
        const { textureCoords, textureCorner } = await import("./geo.js");
        """
        + "".join(values)
        + _function_body(map_js, "renderTextureGrid")
        + """
        const shown = [10, 10.4, 10.6, 10.8, 11, 11.4].map((z) => {
          zoom = z;
          renderTextureGrid();
          return [lines.length > 0, gridTooFine];
        });
        process.stdout.write(JSON.stringify(shown));
        """
    )
    assert got == [[False, True]] * 2 + [[True, False]] * 4


def test_every_click_is_a_point_while_a_zone_is_drawn() -> None:
    """Whatever keys are held, on the grid with both; with nothing drawn, a click with Ctrl makes a
    zone of one texture, and one with Shift starts a free shape."""
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    got = _run_node(
        """
        let did = [], lastShortcut = { time: 0 }, zs;
        let level = 12;
        const ZONE_MIN_ZOOM = 9, GRID_MIN_ZOOM = 5, viewLevel = () => level, t = (k) => k;
        const ctx = { toast: (m) => did.push(m) }, wrapLon = (x) => x, clampLat = (x) => x;
        const createTextureZone = () => did.push("one texture");
        const startDraw = (kind) => { zs.draft = { kind, vertices: [] }; };
        const draftPoint = (x, y, snapped) =>
          did.push(zs.draft.kind + (snapped ? " on the grid" : ""));
        """
        + _function_body(map_js, "shortcut")
        + """
        const click = (draft, mod, shift) => {
          did = [];
          zs = { loaded: true, draft };
          lastShortcut = { time: 0 };
          shortcut({ lng: 7, lat: 49 }, { clientX: 1, clientY: 1 }, mod, shift);
          return did.join();
        };
        const keys = [[true, true], [true, false], [false, true]];
        const all = (draft) => keys.map(([m, s]) => click(draft && { ...draft }, m, s));
        const drawn = ["rect", "shape"].flatMap((kind) =>
          [[], [[7, 49]]].map((vertices) => all({ kind, vertices })));
        const nothing = all(null);
        const far = [8, 4].map((zoom) => { level = zoom; return click(null, false, true); });
        process.stdout.write(JSON.stringify([...drawn, nothing, far]));
        """
    )
    corners = ["rect on the grid", "rect", "rect"]
    points = ["shape on the grid", "shape", "shape"]
    nothing_drawn = ["shape on the grid", "one texture", "shape"]
    too_far = ["draw.zoom_in", "map.zoom_for_tiles"]
    assert got == [corners, corners, points, points, nothing_drawn, too_far]
    moved = _function_body(map_js, "onMapMouseMove")
    assert "if (!othersShape() && (oe.ctrlKey || oe.metaKey) && oe.shiftKey) {" in moved


def test_the_snap_shortcut_is_not_taken_for_a_sweep() -> None:
    """Shift with the mouse held sweeps squares; Ctrl (or Cmd) with Shift puts a point on the
    texture grid. The press handler looked only at Shift, so the first point of a shape was
    swallowed whenever the pointer moved four pixels while the two keys were held, and squares
    were swept instead. Only the first: from the second point on a zone is under way and the
    sweep steps aside for it (a user, 2026-09-24)."""
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    start = map_js.index('el.addEventListener("mousedown"')
    press = map_js[start : map_js.index("});", start)]
    assert "if (ev.ctrlKey || ev.metaKey) return;" in press
    assert press.index("ev.ctrlKey") < press.index("sweepPress("), "before the sweep is started"

    # and the end of a sweep no longer wipes a draft it never drew
    end = map_js[map_js.index("function sweepEnd(") :]
    end = end[: end.index("\n  }")]
    assert end.index("if (!started) return;") < end.index("layers.draft.clearLayers();")


def test_a_lone_error_card_takes_the_whole_width() -> None:
    """auto-fill kept an empty column beside a lone card, which then took half the width, small
    between the tiles and the log (a user, 2026-09-25): auto-fit lets it spread."""
    css = (UI / "styles.css").read_text(encoding="utf-8")
    rule = css[css.index(".error-list {") : css.index("}", css.index(".error-list {"))]
    assert "grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));" in rule


# -- the flight plan of step 1 ---------------------------------------

_FP = """
const plan = {
  from: "LSGG", to: "LFMN", points: [{lat: 46.2, lon: 6.1}, {lat: 43.7, lon: 7.2}],
  path: [[[46.2, 6.1], [43.7, 7.2]]], length_km: 299, left_out: 0, radius_km: 15,
  squares: {ends: ["+46+006", "+43+007"], along: ["+45+006", "+44+006", "+44+007"]},
};
const fp = m.newFlightPlan(plan, m.defaultLevels(16, 19));
const ctx = (byHand, extra = {}) => ({byHand: new Set(byHand), groups: m.groupsOf(extra.fp ?? fp),
  levels: (extra.fp ?? fp).levels, stepZl: extra.step ?? 16, maxZl: extra.max ?? 19});
"""


def test_a_flight_plan_starts_at_the_pilots_two_levels() -> None:
    """The ends at step 1's level, the route at ZL14, both within what the source gives (the
    pilot's choices, 2026-09-25)."""
    got = _node_json(
        "flightplan.js",
        "[m.defaultLevels(16, 19), m.defaultLevels(18, 19), m.defaultLevels(16, 13), m.ROUTE_ZL]",
    )
    assert got == [
        {"ends": 16, "along": 14},
        {"ends": 18, "along": 14},
        {"ends": 13, "along": 13},
        14,
    ]


def test_every_square_takes_the_finest_level_its_reasons_ask_for() -> None:
    """One rule, derived and never stored: the first flight plan kept a level in four places and
    most of its faults were those copies disagreeing (review of 2026-09-23)."""
    got = _node_json(
        "flightplan.js",
        "(() => {"
        + _FP
        + """
        const levels = (hand, names, extra) => names.map((n) => m.levelOf(n, ctx(hand, extra)));
        const finer = {...fp, levels: {ends: 17, along: 14}};
        return {
          plain: levels([], ["+46+006", "+45+006", "+47+008"]),
          // chosen by hand on the route: the finer of its two reasons
          both: levels(["+45+006"], ["+45+006"], {step: 17}),
          // step 1's level is the hand-chosen squares' alone
          step: levels(["+47+008"], ["+46+006", "+45+006", "+47+008"], {step: 18}),
          // a source that stops lower caps them, and gives them back afterwards
          capped: levels([], ["+46+006", "+45+006"], {fp: finer, max: 13}),
          back: levels([], ["+46+006", "+45+006"], {fp: finer, max: 19}),
        };
        })()""",
    )
    assert got["plain"] == [16, 14, 16]
    assert got["both"] == [17]
    assert got["step"] == [16, 14, 18]
    assert got["capped"] == [13, 13] and got["back"] == [17, 14]


def test_the_plans_squares_come_ends_first_then_in_the_order_flown() -> None:
    """Up to what one build takes: a plan too long is cut at a square the pilot can name. A
    square a build is working on is left out and named; one already chosen stays where it is."""
    got = _node_json(
        "flightplan.js",
        "(() => {"
        + _FP
        + """
        return {
          all: m.withPlan(["+40+000"], fp, {cap: 500}),
          cut: m.withPlan(["+40+000"], fp, {cap: 4}),
          busy: m.withPlan([], fp, {cap: 500, building: new Set(["+44+006"])}),
          again: m.withPlan(["+44+006"], fp, {cap: 500}).tiles,
        };
        })()""",
    )
    assert got["all"]["tiles"] == ["+40+000", "+46+006", "+43+007", "+45+006", "+44+006", "+44+007"]
    assert got["all"]["cut"] == 0 and got["all"]["skipped"] == []
    assert got["cut"]["tiles"] == ["+40+000", "+46+006", "+43+007", "+45+006"]
    assert got["cut"]["cut"] == 2 and got["cut"]["lastKept"] == "+45+006"
    assert got["busy"]["skipped"] == ["+44+006"] and "+44+006" not in got["busy"]["tiles"]
    assert got["again"][0] == "+44+006"  # where it was


def test_deleting_the_plan_keeps_what_was_chosen_by_hand() -> None:
    """The pilot asked for a way to delete the route and its squares (2026-09-25): the plan's
    squares go, the hand-chosen ones stay, even one that is also on the route."""
    got = _node_json(
        "flightplan.js",
        "(() => {"
        + _FP
        + """
        const tiles = m.withPlan(["+40+000", "+45+006"], fp, {cap: 500}).tiles;
        return m.withoutPlan(tiles, fp, new Set(["+40+000", "+45+006"]));
        })()""",
    )
    assert got == ["+40+000", "+45+006"]


def test_a_square_taken_out_of_the_plan_stays_out() -> None:
    """A chip's cross, a click or a sweep takes a square out of the plan too, or the plan would
    choose it again at the next visit. A square that is not the plan's changes nothing."""
    got = _node_json(
        "flightplan.js",
        "(() => {"
        + _FP
        + """
        const out = m.excluding(fp, ["+44+006", "+40+000"]);
        return {excluded: out.excluded, same: m.excluding(fp, ["+40+000"]) === fp,
                tiles: m.withPlan([], out, {cap: 500}).tiles};
        })()""",
    )
    assert got["excluded"] == ["+44+006"] and got["same"] is True
    assert "+44+006" not in got["tiles"]


def test_the_plan_is_kept_as_its_route_and_the_pilots_choices() -> None:
    """Never its squares: kept whole, a plan read before the corridor came still chose the line's
    squares alone after the update (2026-09-25). Anything this page did not write is dropped,
    the first version's whole answer included."""
    got = _node_json(
        "flightplan.js",
        "(() => {"
        + _FP
        + """
        const saved = m.toSaved(m.excluding(fp, ["+44+006"]));
        const doc = JSON.parse(saved);
        const bad = (change) => m.readSaved(JSON.stringify({...doc, ...change}));
        const route = (change) => bad({route: {...doc.route, ...change}});
        return {
          doc,
          back: m.readSaved(saved),
          wrong: [bad({v: 1}), bad({levels: {ends: 16, along: 42}}), m.readSaved("not json"),
                  bad({excluded: ["Geneva"]}), route({points: [doc.route.points[0]]}),
                  route({radius_km: "wide"}), bad({along: "yes"}),
                  m.readSaved(JSON.stringify({v: 1, plan, levels: fp.levels, excluded: []}))],
          // a plan saved before the route could be left out wants its route
          older: m.readSaved(JSON.stringify((({along, ...rest}) => rest)(doc))).along,
        };
        })()""",
    )
    assert set(got["doc"]) == {"v", "route", "levels", "excluded", "along"}
    assert set(got["doc"]["route"]) == {"from", "to", "points", "radius_km"}
    assert "squares" not in json.dumps(got["doc"]) and "path" not in json.dumps(got["doc"])
    back = got["back"]
    assert back["route"] == got["doc"]["route"] and back["route"]["radius_km"] == 15
    assert back["levels"] == {"ends": 16, "along": 14} and back["excluded"] == ["+44+006"]
    assert got["wrong"] == [None] * 8
    assert back["along"] is True and got["older"] is True


def test_a_kept_plan_comes_back_with_the_squares_of_this_version() -> None:
    """The engine computes the kept route again (POST /api/flightplan): its squares are this
    version's, the levels, the squares taken out and the tick are the pilot's."""
    got = _node_json(
        "flightplan.js",
        "(() => {"
        + _FP
        + """
        const left = {...m.excluding(fp, ["+44+006"]), levels: {ends: 17, along: 13}, along: true};
        const saved = m.readSaved(m.toSaved(left));
        // the next version chooses one more square beside the route
        const along = [...plan.squares.along, "+45+007"];
        const again = {...plan, squares: {...plan.squares, along}};
        const back = m.restoredPlan(again, saved);
        return {groups: Object.fromEntries(m.groupsOf(back)), levels: back.levels,
                off: m.restoredPlan(again, {...saved, along: false}).along};
        })()""",
    )
    assert got["groups"] == {
        "+46+006": "ends",
        "+43+007": "ends",
        "+45+006": "along",
        "+44+007": "along",
        "+45+007": "along",
    }
    assert got["levels"] == {"ends": 17, "along": 13} and got["off"] is False
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    restore = _function_body(app_js, "restoreFlightPlan")
    assert restore.index('flightPlanLoading = "kept";') < restore.index(
        'api("POST", "/api/flightplan", saved.route)'
    )
    assert "restoredPlan(plan, saved)" in restore and "withPlan(state.tiles, saved" not in restore
    # emptied or built meanwhile, the kept plan is forgotten and the answer dropped
    assert "if (pageKept(PLAN_KEY) !== text) return;" in restore
    forget = _function_body(app_js, "forgetFlightPlan")
    assert forget.index("setFlightPlanState(null);") < forget.index("if (!had) return;")


def test_the_flight_plan_box_is_in_step_1_and_nothing_of_the_first_one_is_left() -> None:
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    box = re.search(r'<div class="plan-line" id="flightplan">.*?\n {10}</div>\n', html, re.S)
    assert box is not None
    parts = (
        'id="flightplan-load"',
        'id="flightplan-found" hidden',
        'id="flightplan-ends-zl"',
        'id="flightplan-along-zl"',
        'id="flightplan-delete"',
        'id="flightplan-recenter"',
        'id="flightplan-error"',
    )
    for part in parts:
        assert part in box.group(0), part
    # the levels on the right of their group, the two lists lined up (a user, 2026-09-22)
    assert box.group(0).index('id="flightplan-ends-n"') < box.group(0).index(
        'id="flightplan-ends-zl"'
    )
    code = "\n".join((UI / name).read_text(encoding="utf-8") for name in PAGE_MODULES)
    gone = (
        "FLIGHT_PLAN",
        "route-input",
        "routeCodes",
        "addRouteTiles",
        "tileZl[",
        "zlChosen",
        "normalizeLevels",
        "routePieces",
        "tilesAlong",
        '/api/simbrief"',
    )
    for old in gone:
        assert old not in code + html, old
    assert not (UI / "release.js").exists()
    settings_js = (UI / "settings.js").read_text(encoding="utf-8")
    assert "  box.append(simbriefQuestion(view));" in settings_js  # asked again, always


def test_a_flight_plan_is_read_one_at_a_time_and_its_levels_are_its_own() -> None:
    """A second click started a second request, and the slower one won (review of 2026-09-23).
    Step 1's list is the hand-chosen squares' level; the plan's two lists are its own."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    load = _function_body(app_js, "loadFlightPlan")
    assert load.index("if (flightPlanLoading) return;") < load.index('api("GET"')
    assert '"/api/flightplan/simbrief"' in load  # the engine's own radius, until the box's changes
    assert "load.disabled = Boolean(flightPlanLoading);" in _function_body(
        app_js, "renderFlightPlan"
    )
    step = app_js[app_js.index('$("zl-select").addEventListener("change"') :]
    step = step[: step.index("});")]
    assert "flightPlan" not in step and "tileZl" not in step
    level = _function_body(app_js, "setFlightPlanLevel")
    assert "levels: { ...state.flightPlan.levels, [group]: zl }" in level
    assert "state.planZl" not in level
    replace = _function_body(app_js, "replaceFlightPlan")
    assert "defaultLevels(planZl(), sourceMaxZl())" in replace
    assert "planMap?.routeChanged(true);" in replace  # the map brought to the route


def test_the_map_draws_the_engines_line_and_fits_its_bounds() -> None:
    """What is drawn is what is chosen: the engine's line, cut at the meridian, and its bounds,
    which keep a Pacific crossing in one frame (the first version framed San Francisco to Tokyo
    round the other side of the world, review of 2026-09-23)."""
    map_js = (UI / "map.js").read_text(encoding="utf-8")
    draw = re.search(r"\n  function drawRoute\(\) \{.*?\n  \}\n", map_js, re.S)
    assert draw is not None
    assert "for (const piece of plan.path)" in draw.group(0)
    assert "L.circleMarker([p.lat, p.lon]" in draw.group(0)
    changed = map_js[map_js.index("    routeChanged(fit = false) {") :]
    changed = changed[: changed.index("\n    },")]
    assert "renderLegend();" in changed and "renderGrid();" in changed
    assert "if (fit) this.fitRoute();" in changed
    fit = map_js[map_js.index("    fitRoute() {") :]
    fit = fit[: fit.index("\n    },")]
    assert "const { south, north, west, east } = plan.bounds;" in fit
    # and the box's Recenter brings the map back there once it has moved away (a user, 2026-09-25)
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    recenter = '$("flightplan-recenter").addEventListener("click", () => planMap?.fitRoute());'
    assert recenter in app_js


def test_the_demo_plan_is_the_engines_own() -> None:
    """mock/flightplan.json is what orthostudio.flightplan answers for its points, with the squares
    X-Plane has no scenery for left out: every one it keeps is one the engine counts, and the ones
    it left out are exactly the difference."""
    from orthostudio.flightplan import plan_of

    doc = json.loads((UI / "mock" / "flightplan.json").read_text(encoding="utf-8"))
    whole = plan_of([(p["lat"], p["lon"]) for p in doc["points"]], radius_km=15.0)
    kept = doc["squares"]["ends"] + doc["squares"]["along"]
    every = whole["squares"]["ends"] + whole["squares"]["along"]
    assert set(kept) <= set(every)
    assert len(every) - len(kept) == doc["left_out"] > 0
    assert [n for n in every if n in kept] == kept  # in the engine's order
    assert doc["path"] == whole["path"] and doc["bounds"] == whole["bounds"]
    assert doc["radius_km"] == 15.0


def test_the_route_can_be_left_unchosen() -> None:
    """The pilot asked to be able not to choose the route's squares (2026-09-25): unticked, the plan
    chooses its departure and arrival alone, and the box still counts the route; ticked again, its
    squares come back. Squares chosen by hand stay either way, and the choice is kept."""
    got = _node_json(
        "flightplan.js",
        "(() => {"
        + _FP
        + """
        const off = {...fp, along: false};
        const tiles = m.withPlan(["+40+000"], fp, {cap: 500}).tiles;
        const hand = m.withoutPlan(tiles, fp, new Set(["+40+000", "+44+006"]));
        return {
          ends: m.withPlan([], off, {cap: 500}).tiles,
          groups: [...m.groupsOf(off).keys()],
          counted: m.squaresOf(off, "along"),
          untick: m.withPlan(hand, off, {cap: 500}).tiles,
          kept: m.readSaved(m.toSaved(off)).along,
        };
        })()""",
    )
    assert got["ends"] == ["+46+006", "+43+007"] and got["groups"] == ["+46+006", "+43+007"]
    assert got["counted"] == ["+45+006", "+44+006", "+44+007"]
    assert got["untick"] == ["+40+000", "+44+006", "+46+006", "+43+007"]
    assert got["kept"] is False
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    assert '<input type="checkbox" id="flightplan-along-on" checked>' in html
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert (
        '$("flightplan-along-on").addEventListener("change", (ev) => setFlightPlanAlong(' in app_js
    )
    along = _function_body(app_js, "setFlightPlanAlong")
    assert "chooseFlightPlan({ ...fp, along: on })" in along and "sayTilesInBuild(" in along


# -- the atelier, step 1: where each tile is (2026-10-05) -----------------------------------------


def _step1(script: str) -> Any:
    """Run ``script``, an expression, with the page's modules as ``i`` (i18n) and ``m`` (app), the
    home folder ``/Users/pilot``, and three helpers: ``bs`` (a backslash), ``mac`` (the atelier of
    a Mac's data folder) and ``at(path, atelier, platform)``, ``tileFolder`` of a row at
    ``path``."""
    if NODE is None:
        pytest.skip("node is not installed")
    return _run_node(
        f"""const i = await import("./i18n.js");
        const m = await import("./app.js");
        i.setUserHome("/Users/pilot");
        const bs = String.fromCharCode(92);
        const mac = ["/Users/pilot/.orthostudio/tiles"];
        const at = (path, atelier = mac, platform = "mac") =>
          m.tileFolder({{ path }}, atelier, platform);
        process.stdout.write(JSON.stringify({script}));"""
    )


def test_each_tile_s_folder_is_read_from_the_list_alone() -> None:
    """A user files hundreds of tiles by area, on several disks, and the Library listed them all
    with no way to tell where each was (TinkerNZ, 2026-10-04): each tile's folder comes from the
    list alone, the atelier's own named as such, in the form Settings give it or with its links
    followed, under which a tile built without being installed is listed (a review,
    2026-10-05)."""
    got = _step1(
        """{
          atelier: at("/Users/pilot/.orthostudio/tiles/zOrthoStudio_+43+004"),
          linked: at("/Volumes/X/.orthostudio/tiles/zOrthoStudio_+43+005",
                     m.atelierFolders({ data_dir: {
                       path: "/Users/pilot/.orthostudio/",
                       tiles_real: "/Volumes/X/.orthostudio/tiles",
                     } })),
          folders: m.atelierFolders({ data_dir: { path: "/Users/pilot/.orthostudio/",
                                                  tiles_real: null } }),
          nostatus: m.atelierFolders(null),
          elsewhere: at("/Volumes/Big/Tuiles/Alpes/zOrthoStudio_+45+006"),
          home: at("/Users/pilot/Ortho4XP/Tiles/zOrtho4XP_+44+005"),
          windows: m.tileFolder({ path: ["D:", "OSXP", "tiles", "zOrthoStudio_+45+006"].join(bs) },
                                ["d:/osxp/Tiles"], "win"),
          root: m.tileFolder({ path: ["E:", "zOrthoStudio_+45+006"].join(bs) }, [], "win"),
          linux: m.tileFolder({ path: "/data/OSXP/Tiles/zOrthoStudio_+45+006" },
                              ["/data/OSXP/tiles"], "lin"),
          none: at(""),
        }"""
    )
    assert got["atelier"] == {"key": "atelier", "label": "Workshop"} == got["linked"]
    assert got["folders"] == ["/Users/pilot/.orthostudio/tiles"]
    assert got["nostatus"] is None  # not known yet: no folder is told (a review, 2026-10-05)
    assert got["elsewhere"]["label"] == "/Volumes/Big/Tuiles/Alpes"
    assert got["home"]["label"] == "~/Ortho4XP/Tiles"  # written as its owner knows it
    assert got["windows"]["key"] == "atelier"  # either separator, case aside
    assert got["root"]["label"] == "E:\\"  # a drive's root, not "E:" (its current folder)
    assert got["linux"]["key"] != "atelier"  # Linux tells Tiles from tiles
    assert got["none"] == {"key": "", "label": ""}


def test_the_folder_filter_and_the_note_under_the_search() -> None:
    """The folders of the filter, the atelier first, with how many tiles each holds, an overlay
    row never counted; the folder chosen applied with the search, kept while it is there and
    dropped once it is gone; and the note: how many of all, or that the tiles searched for are in
    other folders, where it said that no tile matched (a review, 2026-10-05)."""
    got = _step1(
        """(() => {
          const rows = [
            { tile: "+43+004", path: "/Users/pilot/.orthostudio/tiles/zOrthoStudio_+43+004" },
            { tile: "+43+004", kind: "overlay",
              path: "/Users/pilot/.orthostudio/tiles/yOrthoStudio_Overlays" },
            { tile: "+43+005", path: "/Users/pilot/.orthostudio/tiles/zOrthoStudio_+43+005" },
            { tile: "+45+006", path: "/Volumes/Big/Tuiles/Alpes/zOrthoStudio_+45+006" },
            { tile: "+44+005", path: "/Users/pilot/Ortho4XP/Tiles/zOrtho4XP_+44+005" },
            { tile: "+45+007", path: "/Volumes/Big/Tuiles/Alpes/zOrthoStudio_+45+007" },
          ];
          const tiles = m.libraryTiles(rows);
          const view = (asked) => {
            const v = m.libraryView(tiles, asked, mac, "mac");
            return { folder: v.folder, rows: v.rows.map((e) => e.tile), note: v.note,
                     folders: v.folders.map((f) => [f.label, f.n]) };
          };
          const alps = "/volumes/big/tuiles/alpes";
          return {
            all: view({}),
            withOverlays: m.libraryFolders(rows, mac, "mac").map((f) => [f.label, f.n]),
            one: m.libraryFolders(rows.slice(0, 3), mac, "mac"),
            alps: view({ folder: alps }),
            both: view({ folder: alps, query: "+45+007" }),
            elsewhere: view({ folder: "atelier", query: "+44" }),
            nowhere: view({ folder: "atelier", query: "+60" }),
            gone: view({ folder: "/volumes/gone" }),
            search: view({ query: " +43 " }),
            unknown: (() => {
              const v = m.libraryView(tiles, { folder: "atelier", query: "+43" }, null, "mac");
              return { folders: v.folders, folder: v.folder, rows: v.rows.map((e) => e.tile),
                       note: v.note, none: m.libraryFolders(rows, null, "mac") };
            })(),
          };
        })()"""
    )
    assert got["all"]["folders"] == [
        ["Workshop", 2],
        ["/Volumes/Big/Tuiles/Alpes", 2],
        ["~/Ortho4XP/Tiles", 1],
    ]
    assert got["withOverlays"] == got["all"]["folders"]  # an overlay row is not a tile
    assert got["one"] == []  # one folder: nothing to filter, the filter stays hidden
    assert got["all"]["note"] is None and len(got["all"]["rows"]) == 5
    assert got["alps"]["rows"] == ["+45+006", "+45+007"]
    assert got["alps"]["folder"] == "/volumes/big/tuiles/alpes"
    assert got["alps"]["note"] == {"text": "2 of 5 tiles.", "warn": False}  # a folder narrows too
    assert got["both"]["rows"] == ["+45+007"]
    assert got["elsewhere"]["rows"] == []
    assert got["elsewhere"]["note"] == {
        "text": "No tile of this folder matches; 1 in other folders.",
        "warn": True,
    }
    assert got["nowhere"]["note"] == {"text": "No tile matches.", "warn": True}
    assert got["gone"]["folder"] == "" and len(got["gone"]["rows"]) == 5  # back to all
    assert got["gone"]["note"] is None
    assert got["search"]["rows"] == ["+43+004", "+43+005"]
    # until the status says where the atelier is, no folder is told: the atelier's own tiles read
    # as their full path, the user's name in it, while a page opened on the Library waited for it
    # (a review, 2026-10-05); the search alone applies
    assert got["unknown"] == {
        "folders": [],
        "folder": "",
        "rows": ["+43+004", "+43+005"],
        "note": {"text": "2 of 5 tiles.", "warn": False},
        "none": [],
    }


def test_the_folder_list_is_made_again_only_when_its_choices_change() -> None:
    """The Library is drawn again every 5 s while sizes are measured, and its folder list was made
    again each time: an open list lost its items under the hand (a review, 2026-10-05). Its
    choices are made again only when they change (a count, a folder, the language), the choice
    shown is written only when it differs, and the filter hides with no folder to choose."""
    if NODE is None:
        pytest.skip("node is not installed")
    got = _run_node(
        """class El {
          constructor(tag) {
            Object.assign(this, { tag, kids: [], attrs: {}, dataset: {}, textContent: "" });
            Object.assign(this, { hidden: false, removed: 0, writes: 0, held: "" });
          }
          get firstChild() { return this.kids[0] || null; }
          removeChild(kid) {
            this.kids.splice(this.kids.indexOf(kid), 1);
            this.removed += 1;
            return kid;
          }
          append(...kids) { this.kids.push(...kids); }
          setAttribute(k, v) { this.attrs[k] = String(v); }
          addEventListener() {}
          get value() { return this.held; }
          set value(v) { this.held = String(v); this.writes += 1; }
        }
        const i = await import("./i18n.js");
        const m = await import("./app.js");
        const wrap = new El("label");
        const select = new El("select");
        const byId = { "library-folder-wrap": wrap, "library-folder": select };
        globalThis.Node = El;
        globalThis.document = {
          documentElement: {},
          getElementById: (id) => byId[id] || null,
          createElement: (tag) => new El(tag),
          createTextNode: (text) => Object.assign(new El("#text"), { textContent: text }),
        };
        const folders = (n) => [
          { key: "atelier", label: "Workshop", n },
          { key: "/volumes/big/alpes", label: "/Volumes/Big/Alpes", n: 1 },
        ];
        const shown = () =>
          select.kids.map((o) => [o.attrs.value, o.kids.map((k) => k.textContent).join("")]);
        m.renderLibraryFolders(folders(2), "");
        const first = { shown: shown(), hidden: wrap.hidden, writes: select.writes };
        const options = [...select.kids];
        for (let k = 0; k < 5; k += 1) m.renderLibraryFolders(folders(2), "");
        const same = select.kids.every((o, k) => o === options[k]);
        const redrawn = { same, removed: select.removed, writes: select.writes };
        m.renderLibraryFolders(folders(2), "atelier");
        m.renderLibraryFolders(folders(2), "atelier");
        const chosen = { value: select.value, writes: select.writes, removed: select.removed };
        m.renderLibraryFolders(folders(3), "atelier");
        const counted = { shown: shown(), removed: select.removed };
        i.setLanguage("fr");
        m.renderLibraryFolders(folders(3), "atelier");
        const french = shown()[0];
        m.renderLibraryFolders([], "");
        process.stdout.write(JSON.stringify({
          first, redrawn, chosen, counted, french, hidden: wrap.hidden,
        }));"""
    )
    assert got["first"] == {
        "shown": [
            ["", "All folders"],
            ["atelier", "Workshop (2)"],
            ["/volumes/big/alpes", "/Volumes/Big/Alpes (1)"],
        ],
        "hidden": False,
        "writes": 0,
    }
    assert got["redrawn"] == {"same": True, "removed": 0, "writes": 0}  # the open list stays
    assert got["chosen"] == {"value": "atelier", "writes": 1, "removed": 0}
    assert got["counted"]["shown"][1] == ["atelier", "Workshop (3)"]
    assert got["counted"]["removed"] == 3  # a tile more: its count changes, the list too
    assert got["french"] == ["", "Tous les dossiers"]
    assert got["hidden"] is True


def test_the_folder_filter_is_wired() -> None:
    """The filter beside the search, hidden with one folder; the folder under each tile only when
    there is more than one; the label and height of the page's other fields (a review,
    2026-10-05)."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    filters = html[html.index('class="library-filters"') : html.index('id="library-search-note"')]
    assert 'id="library-search"' in filters and 'id="library-folder"' in filters
    assert 'id="library-folder-wrap" hidden' in filters and 'data-i18n="library.folder"' in filters
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    body = _function_body(app_js, "renderLibrary")
    for needle in (
        "const atelier = atelierFolders(state.status);",
        "libraryView(rows, { query: state.librarySearch, folder: state.libraryFolder, show: "
        "state.libraryShow }, atelier",
        "state.libraryFolder = view.folder;",
        "renderLibraryFolders(view.folders, view.folder);",
        "note.hidden = !view.note;",
        "for (const e of shown) body.append(...libraryRow(e, view.folders.length > 0));",
    ):
        assert needle in body, needle
    row = _function_body(app_js, "libraryRow")
    assert "const where = showFolder ? tileFolder(e, atelierFolders(state.status)" in row
    assert 'where?.label ? h("span", { class: "tile-where" }, where.label) : null' in row
    assert '$("library-folder").addEventListener("change"' in app_js
    css = (UI / "styles.css").read_text(encoding="utf-8")
    for rule in (
        ".library-folder > span { font-size: var(--fs-2); font-weight: 600; color: var(--fg-2); }",
        ".library-folder select { max-width: 320px; min-width: 0; }",
    ):
        assert rule in css, rule
    tables = _i18n_tables()
    for lang in ("fr", "en"):
        for key in (
            "library.folder",
            "library.folder_all",
            "library.folder_atelier",
            "library.search_none_folder",
        ):
            assert tables[lang][key], (lang, key)
    assert tables["fr"]["library.folder_atelier"] == "Atelier"


# -- the atelier, step 2: a tile moved by hand, found again (2026-10-05) --------------------------


def test_a_tile_moved_by_hand_is_found_again_from_the_library() -> None:
    """A tile whose folder is gone from a disk that is here says *Not found*, with *Find again…*;
    one whose disk is away says *Disk absent*, which plugging the disk in settles. The user shows
    the tile's folder or the one holding it, and the Library and X-Plane follow it."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    row = _function_body(app_js, "libraryRow")
    assert "} else if (byOsxp) {" in row  # not found, or on a disk away: shown where it went
    assert "onclick: () => findLibraryTile(e)" in row and 't("library.find")' in row
    assert 'pill(away ? t("library.disk_absent") : t("library.not_found"), "warn")' in row
    find = _function_body(app_js, "findLibraryTile")
    assert 'chooseFolder(t("library.find_prompt", { tile: e.tile }), was || null)' in find
    assert 'libraryRequest(e, "find")' in find and "{ ...req.body, folder }" in find
    assert "toast(foundMessage(res, e.tile))" in find
    if NODE is None:
        pytest.skip("node is not installed")
    got = _run_node(
        """const i = await import("./i18n.js");
        const m = await import("./app.js");
        i.setUserHome("/Users/pilot");
        const words = (code, context) => m.libraryCardContent({ code, context }).words;
        const to = "/Users/pilot/Tiles/Alps/zOrthoStudio_+43+005";
        process.stdout.write(JSON.stringify({
          here: words("SYS_TILE_NOT_IN_FOLDER", { name: "zOrthoStudio_+43+005" }),
          other: words("SYS_TILE_OTHER_BUILD"),
          cut: words("SYS_TILE_INCOMPLETE"),
          back: words("SYS_TILE_NOT_MISSING"),
          away: m.deleteQuestion({ tile: "+43+005", present: false, disk_absent: true,
                                   installed: true }).body,
          inXplane: words("SYS_TILE_IN_CUSTOM_SCENERY"),
          found: m.foundMessage({ tile: "+43+005", to, overlay_lost: false }, "+43+005"),
          lost: m.foundMessage({ tile: "+43+005", to, overlay_lost: true }, "+43+005"),
        }));"""
    )
    assert got["here"] == [
        "This folder is neither the tile's folder nor one holding it.",
        "Choose the folder zOrthoStudio_+43+005, or the folder it is in. Nothing was changed.",
    ]
    assert got["other"][0].startswith("This folder holds another build")
    assert got["cut"][0].startswith("Files of the tile are missing")
    assert got["back"] == ["This tile is back in its place.", "The list is up to date now."]
    assert got["found"] == "+43+005 found again in ~/Tiles/Alps."
    # Delete on a disk away: its files stay on that disk, and it does not come back
    assert got["away"] == [
        "Its disk is not plugged in: it is removed from X-Plane and from this list, and its files "
        "stay on that disk. Plugging it in again will not bring it back."
    ]
    assert got["inXplane"][0] == "This folder is inside X-Plane's Custom Scenery."
    assert (
        got["lost"]
        == got["found"] + " Its roads and forests are missing: build it again to have them back."
    )
    tables = _i18n_tables()
    for lang in ("fr", "en"):
        for key in (
            "library.not_found",
            "library.not_found_help",
            "library.not_found_help_o4xp",
            "library.disk_absent",
            "library.disk_absent_help",
            "library.find",
            "library.find_help",
            "library.find_prompt",
            "library.found",
            "library.found_no_roads",
            "library.delete_absent",
            "library.delete_absent_xplane",
            "library.err_in_custom_scenery",
            "library.err_in_custom_scenery_remedy",
        ):
            assert tables[lang][key], (lang, key)
    assert tables["fr"]["library.find"] == "Retrouver…"
    assert tables["fr"]["library.disk_absent"] == "Disque absent"
    assert "fermé" in tables["fr"]["library.find_help"]  # X-Plane closed, said before the click


def test_the_mock_finds_a_moved_tile_again_like_the_engine() -> None:
    script = """
    const alps = { folder: "/Volumes/Big/Alps" };
    const out = {
      imported: await call("POST", "/api/library/zOrtho4XP_+44+005/find", alps),
      here: await call("POST", "/api/library/+43+005/find", alps),
      found: await call("POST", "/api/library/+43+004/find", alps),
    };
    const row = (await call("GET", "/api/library")).ok
      .find((e) => e.tile === "+43+004" && e.kind === "ortho");
    out.row = { path: row.path, present: row.present, disk_absent: row.disk_absent };
    process.stdout.write(JSON.stringify(out), () => process.exit(0));
    """
    got = _node_mock(script)
    assert got["imported"] == {"status": 409, "code": "SYS_PACK_IMPORTED"}
    assert got["here"] == {"status": 409, "code": "SYS_TILE_NOT_MISSING"}
    assert got["found"]["ok"]["to"] == "/Volumes/Big/Alps/zOrthoStudio_+43+004"
    assert got["row"] == {
        "path": "/Volumes/Big/Alps/zOrthoStudio_+43+004",
        "present": True,
        "disk_absent": False,
    }


# -- the atelier, step 3: tiles filed elsewhere (2026-10-05) --------------------------------------


def test_the_tiles_picked_are_filed_elsewhere_after_a_question_that_says_what_happens() -> None:
    """The question says, before anything is done, which tiles move (one disk), which are copied
    and read back (their size, the free space), which a copy left whole is taken for, and which
    stay and why; with no room, it files nothing. While tiles are filed, a line says which one of
    how many and how far, with Stop; at the end, how many went where."""
    if NODE is None:
        pytest.skip("node is not installed")
    got = _run_node(
        """const i = await import("./i18n.js");
        const m = await import("./app.js");
        i.setUserHome("/Users/pilot");
        const plan = { folder: "/Users/pilot/Tiles/Alps", copy_bytes: 4.1e9, free_bytes: 480e9,
                       room: true, tiles: [
          { tile: "+46+006", path: "/a/zOrthoStudio_+46+006", how: "move" },
          { tile: "+46+007", path: "/a/zOrthoStudio_+46+007", how: "copy", bytes: 4.1e9 },
          { tile: "+47+006", path: "/a/zOrthoStudio_+47+006", how: "reuse" },
          { tile: "+44+007", path: "/a/zOrthoStudio_+44+007", how: "not_whole" },
          { tile: "+45+006", path: "/b/zOrtho4XP_+45+006", how: "imported" },
          { tile: "+45+007", path: "/c/zOrthoStudio_+45+007", how: "taken" },
        ] };
        const q = m.filingQuestion(plan);
        const full = m.filingQuestion({ ...plan, room: false });
        const copying = { phase: "copy", done: 1.2e9, total: 4.1e9 };
        const filing = { n: 3, i: 2, tile: "+46+007", progress: copying };
        process.stdout.write(JSON.stringify({
          title: q.title, body: q.body, go: q.go.map((r) => r.tile),
          fullGo: full.go.length, fullLast: full.body[full.body.length - 1],
          line: m.filingLine(filing),
          check: m.filingLine({ ...filing,
                                progress: { phase: "check", done: 4.1e9, total: 4.1e9 } }),
          head: m.filingLine({ ...filing, progress: null }),
          all: m.filedMessage(3, 3, "/Users/pilot/Tiles/Alps", false),
          stopped: m.filedMessage(1, 3, "/Users/pilot/Tiles/Alps", true),
          some: m.filedMessage(2, 3, "/Users/pilot/Tiles/Alps", false),
          left: m.filedLeftText("+46+007", "/Users/pilot/OSXP/tiles/zOrthoStudio_+46+007"),
        }));"""
    )
    assert got["title"] == "File 3 tile(s) in ~/Tiles/Alps?"
    assert got["body"] == [
        "1 moved: same disk, at once.",
        "1 copied, then read back: 4.1 GB to copy, 480 GB free on that disk.",
        "1 already copied there, whole: taken without copying again.",
        "Not whole, to build again first: +44+007.",
        "Another folder of the same name is there already: +45+007.",
        "Built by Ortho4XP, to move by hand: +45+006.",
        "What rebuilds them stays in the workshop. X-Plane must stay closed until the end.",
    ]
    assert got["go"] == ["+46+006", "+46+007", "+47+006"]
    assert got["fullGo"] == 0 and got["fullLast"].startswith("Not enough room on that disk")
    assert got["line"] == "Filing +46+007 (2 of 3): copying, 1.2 GB of 4.1 GB"
    assert got["check"].endswith(": reading back, 4.1 GB of 4.1 GB")
    assert got["head"] == "Filing +46+007 (2 of 3)"
    assert got["all"] == "3 tile(s) filed in ~/Tiles/Alps."
    assert got["stopped"].startswith("Stopped: 1 of 3 tile(s) filed in ~/Tiles/Alps")
    assert got["some"].startswith("2 of 3 tile(s) filed")
    # an old folder a file held there: where it is, since nothing lists it any more
    assert got["left"] == (
        "+46+007 is filed, but its old folder could not be removed, likely because of a file "
        "open in another program: ~/OSXP/tiles/zOrthoStudio_+46+007. You can delete it."
    )


def test_the_tiles_picked_are_built_again_as_the_plan_would_build_them() -> None:
    """Rebuilding tiles spread far apart from the Plan was not practical (a user, 2026-10-14):
    the Library's Build again… asks for the builds the Plan's Build would, one per imagery source,
    each tile at its own level, none installed (a tile X-Plane shows is built again in its folder,
    which X-Plane keeps showing; one build per "put back in X-Plane" made two builds of two tiles,
    2026-10-15), zones, colours and settings left to the engine (today's). The question says what
    each tile keeps, the download and the disk from the engine's estimates, how many X-Plane shows,
    and that the disk may run short, without refusing: "we block a user on an uncertainty?" (a
    user, 2026-10-16)."""
    if NODE is None:
        pytest.skip("node is not installed")
    got = _run_node(
        """const m = await import("./app.js");
        const rows = [
          { tile: "+46+007", provider: "BI", zl: 16, installed: true, path: "/a/z1" },
          { tile: "+46+006", provider: "BI", zl: 17, installed: true, path: "/a/z2" },
          { tile: "+45+006", provider: "BI", zl: 16, installed: true, path: "/a/z3" },
          { tile: "+45+006", provider: "BI", zl: 16, installed: false, path: "/b/z3" },
          { tile: "+44+006", provider: "GO2", zl: 18, installed: false, path: "/a/z4" },
          { tile: "+43+006", provider: "BI", zl: 16, installed: false, path: "/a/z5",
            built: { facts: { night_textures: true } } },
        ];
        const reqs = m.rebuildRequests(rows);
        const plan = (mb, need, free) => ({ network: { mb },
                                            disk: { needed_gb: need, free_gb: free } });
        const q = m.rebuildQuestion(reqs, [plan(800, 3, 200), plan(420, 1.5, 200)], 3);
        const short = m.rebuildQuestion(reqs, [plan(800, 3, 8), plan(420, 1.5, 8)]);
        const nodes = [{ role: "vectors", status: "build" },
                       { role: "textures", status: "unknown" }];
        const after = { ...plan(800, 3, 200), tiles: [{ nodes }] };
        const most = m.rebuildQuestion(reqs, [after, plan(420, 1.5, 200)]);
        process.stdout.write(JSON.stringify({ reqs, q, short, most }));"""
    )
    assert got["reqs"] == [
        {
            "tiles": ["+45+006", "+46+006", "+46+007"],
            "provider": "BI",
            "zoom_level": 16,
            "tiles_zl": {"+46+006": 17},
            "install": False,
        },
        {"tiles": ["+44+006"], "provider": "GO2", "zoom_level": 18, "install": False},
        {  # a tile built with night textures keeps them
            "tiles": ["+43+006"],
            "provider": "BI",
            "zoom_level": 16,
            "overrides": {"night_textures": True},
            "install": False,
        },
    ]
    assert got["q"]["title"] == "Build 5 tile(s) again?"
    assert got["q"]["body"] == [
        "Each tile keeps its imagery source, zoom level (at most what its source provides) and "
        "night textures; zones, colours and settings are today's, as in the Plan. What the data "
        "folder already holds is reused.",
        "To download: 1.22 GB. On disk: about 4.5 GB to write, 200 GB free.",
        "3 tile(s) in X-Plane stay in it, updated; the others do not go in.",
    ]
    assert got["q"]["go"] is True
    assert got["short"]["go"] is True
    assert got["short"]["body"][-1].startswith("Space is tight: 4.5 GB to write")
    # after an update that changes a stage, the same words: the figures are what the store says
    # ("up to" did not go, 2026-10-16)
    assert got["most"]["body"][1] == got["q"]["body"][1]


def test_a_refusal_in_the_library_shows_where_it_is_seen() -> None:
    """A refusal of File elsewhere showed under the last row of a list of 16 tiles, out of sight,
    and the pilot could believe nothing had happened (2026-10-06): the error cards stand under the
    Library's buttons, above the table, and every place that adds one brings it into view."""
    html = (UI / "index.html").read_text(encoding="utf-8")
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    errors = html.index('id="library-errors"')
    assert html.index('id="library-pick"') < errors < html.index('class="table-wrap"')
    assert "list.scrollIntoView" in _function_body(app_js, "showLibraryErrors")
    for name in ("fileLibraryTiles", "runFiling", "rebuildLibraryTiles", "runLibraryChange"):
        assert "showLibraryErrors();" in _function_body(app_js, name), name


def test_answers_not_saved_are_said_until_they_are_saved() -> None:
    """A user set the folder of his lidar in Settings, left without Save and built: the tile came
    out with Copernicus alone, and the message given on leaving Settings had gone by in three
    seconds (2026-10-15). For as long as the draft differs from the saved settings, the Settings
    tab carries a dot, step 3 of the Plan says a build uses the settings saved before, and so
    does the Library's Build again question; saving or undoing clears all three."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    html = (UI / "index.html").read_text(encoding="utf-8")
    css = (UI / "styles.css").read_text(encoding="utf-8")
    assert "left_unsaved" not in app_js  # the passing message is gone, the lasting ones replace it
    assert re.search(r'<div class="plan-unsaved" id="plan-unsaved" role="status" hidden>', html)
    assert ".nav-btn.is-unsaved::after" in css
    unsaved = _function_body(app_js, "renderUnsaved")
    assert 'tab.classList.toggle("is-unsaved", dirty)' in unsaved
    assert '$("plan-unsaved").hidden = !dirty' in unsaved
    # drawn wherever the draft or the saved settings change, and on the Plan
    assert "renderUnsaved();" in _function_body(app_js, "renderSettingsStatus")
    assert "renderUnsaved();" in _function_body(app_js, "renderPlanSettings")
    assert "settingsUnsaved()" in _function_body(app_js, "rebuildLibraryTiles")
    tables = _i18n_tables()
    assert all(tables[lang].get("settings.unsaved_build") for lang in tables)
    if NODE is None:
        pytest.skip("node is not installed")
    got = _run_node(
        """const m = await import("./app.js");
        const reqs = [{ tiles: ["+45+006"], provider: "BI", zoom_level: 16, install: false }];
        const plan = { network: { mb: 0 }, disk: { needed_gb: 0.1, free_gb: 200 } };
        const saved = m.rebuildQuestion(reqs, [plan], 0);
        const draft = m.rebuildQuestion(reqs, [plan], 0, true);
        process.stdout.write(JSON.stringify({ saved, draft }));"""
    )
    said = "Settings not saved: the build takes the previous ones."
    assert said not in got["saved"]["body"]
    assert got["draft"]["body"][-1] == said
    assert got["draft"]["go"] is True  # said, not refused: the pilot may mean the saved ones


def test_build_again_is_wired_in_the_library_bar() -> None:
    """The button sits before File elsewhere…, waits for a pick and for no filing, and asks its
    question in a modal dialog of its own; the request to the engine is the Plan's."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    bar = html[html.index('id="library-pick"') : html.index('id="library-filing"')]
    assert bar.index('id="library-rebuild"') < bar.index('id="library-file"')
    assert '<dialog id="library-rebuild-dialog"' in html and 'id="library-rebuild-go"' in html
    assert '$("library-rebuild").addEventListener("click", rebuildLibraryTiles);' in app_js
    pick = _function_body(app_js, "renderLibraryPick")
    assert "rebuild.disabled = !take.file.length || busy || state.rebuilding;" in pick
    flow = _function_body(app_js, "rebuildLibraryTiles")
    assert flow.index('api("POST", "/api/plan", req)') < flow.index("confirmRebuild(question)")
    send = flow.index('api("POST", "/api/jobs", { ...req, queue: true })')
    assert flow.index("confirmRebuild(question)") < send


def test_a_tile_put_back_says_how_far_it_is_in_the_installation_cell() -> None:
    """A tile filed elsewhere, built again, is put back in its folder (the atelier, step 4): the
    Installation cell's tooltip and the tile's line say how far the copy is, from the engine's
    line; no bar of its own (2026-10-05)."""
    if NODE is None:
        pytest.skip("node is not installed")
    got = _run_node(
        """const m = await import("./app.js");
        process.stdout.write(JSON.stringify({
          copy: m.putBackWords("putting back: copy 1200000000 of 4100000000 bytes"),
          check: m.putBackWords("putting back: check 4100000000 of 4100000000 bytes"),
          plain: m.putBackWords(""),
          step: m.ROLE_STEP.put_back,
        }));"""
    )
    assert got["copy"] == "back to its folder: copying, 1.2 GB of 4.1 GB"
    assert got["check"] == "back to its folder: reading back, 4.1 GB of 4.1 GB"
    assert got["plain"] == "back to its folder" and got["step"] == "install"
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert 'case "put_back": {' in _function_body(app_js, "nodeWords")
    tables = _i18n_tables()
    assert (
        tables["fr"]["works.act_put_back_copy"] == "retour à sa place : copie, {done} sur {total}"
    )
    # X-Plane running at the put back: wait and build again, never "install from the Library";
    # a disk away at either end: the tile was not put there (a review, 2026-10-05)
    words = _node_json(
        "i18n.js",
        '(globalThis.document = {documentElement: {}}, ["fr", "en"].map((lang) => '
        '(m.setLanguage(lang), [m.codeText("SYS_PUT_BACK_XP_RUNNING", {tile: "+46+006", '
        'folder: "/Tiles"}), m.codeText("SYS_TILE_DISK_ABSENT", {tile: "+46+006", '
        'folder: "/Tiles/zOrthoStudio_+46+006"})])))',
    )
    (fr_xp, fr_away), (en_xp, en_away) = words
    assert fr_xp[0].startswith("X-Plane est ouvert : la nouvelle version de la tuile +46+006")
    assert "reconstruisez" in fr_xp[1] and "Bibliothèque" not in fr_xp[1]
    assert "build the tile again" in en_xp[1] and "Library" not in en_xp[1]
    assert fr_away[0].endswith("La tuile n'y a pas été mise.")
    assert en_away[0].endswith("The tile was not put there.")


def test_a_tile_x_plane_shows_rebuilt_while_it_runs_says_build_again() -> None:
    """A tile X-Plane shows, rebuilt while it runs, is not rewritten in its place: on the
    owner's Shadow the card said to install from the Library, where only building again helps
    (2026-10-06)."""
    words = _node_json(
        "i18n.js",
        '(globalThis.document = {documentElement: {}}, ["fr", "en"].map((lang) => '
        '(m.setLanguage(lang), m.codeText("SYS_REBUILD_XP_RUNNING", {tile: "+46+006"}))))',
    )
    fr, en = words
    assert fr[0].startswith("X-Plane est ouvert et affiche la tuile +46+006")
    assert "reconstruisez" in fr[1] and "Bibliothèque" not in fr[1]
    assert en[0].startswith("X-Plane is running and shows tile +46+006")
    assert "build the tile again" in en[1] and "Library" not in en[1]


def test_the_pick_boxes_and_the_filing_are_wired() -> None:
    """A box on each tile but those of OrthoStudio XP a build holds (every action of a row on the
    tiles picked, a user's ask, 2026-10-16); "Pick all shown" acts on the rows the search, the
    folder and the "Show" choice leave; nothing else changes a tile while tiles are filed, one at a
    time, or while one of the bar's actions runs."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    for needle in (
        'id="library-pick" hidden',
        'id="library-pick-all"',
        'id="library-file"',
        'id="library-filing" role="status"',
        'id="library-filing-stop"',
        '<dialog id="library-file-dialog"',
        'value="file" id="library-file-go"',
    ):
        assert needle in html, needle
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    row = _function_body(app_js, "libraryRow")
    assert (
        "const busy = libraryBusy.has(key) || Boolean(state.filing) || Boolean(state.bulk);" in row
    )
    assert "if (inBuild) return null;" in _function_body(app_js, "pickBox")
    assert "renderLibraryPick(rows, view.rows);" in _function_body(app_js, "renderLibrary")
    assert (
        "libraryView(rows, { query: state.librarySearch, folder: state.libraryFolder, show: "
        "state.libraryShow }" in _function_body(app_js, "shownLibraryRows")
    )
    assert "shownLibraryRows(libraryTiles(state.library))" in _function_body(app_js, "pickAllShown")
    # a box ticked draws the bar again, not the table: the focus stays on it, and 800 rows are
    # not drawn again at each tick
    pick_one = _function_body(app_js, "pickLibraryTile")
    assert "renderLibraryPick(rows, shownLibraryRows(rows));" in pick_one
    assert "renderLibrary()" not in pick_one
    assert '"button:not(:disabled), input:not(:disabled)"' in (
        _function_body(app_js, "renderLibrary")
    )
    run = _function_body(app_js, "runFiling")
    assert "const timer = setInterval(pollFiling, 1000);" in run
    assert "if (state.filing.stop) break;" in run
    assert (
        'api("POST", `/api/library/${encodeURIComponent(name)}/file`, { path: r.path, folder })'
        in run
    )
    for listener in (
        '$("library-pick-all").addEventListener("change"',
        '$("library-file").addEventListener("click", fileLibraryTiles);',
        '$("library-filing-stop").addEventListener("click", stopFiling);',
    ):
        assert listener in app_js, listener
    pick = _function_body(app_js, "renderLibraryPick")
    assert "file.disabled = !take.file.length || busy || waits;" in pick
    assert (
        'setAttr(file, "title", waits ? t("library.file_wait_build") : t("library.file_help"));'
        in (pick)
    )
    assert "if (res?.left) lefts.push(filedLeftText(r.tile, res.left));" in run
    assert (
        'SYS_TILE_NOT_WHOLE: () => [t("library.err_not_whole"), t("library.err_not_whole_remedy")]'
        in (app_js)
    )
    tables = _i18n_tables()
    for lang in ("fr", "en"):
        for key in (
            "library.file_skip_not_whole",
            "library.file_wait_build",
            "library.filed_left",
            "library.err_not_whole",
            "library.err_not_whole_remedy",
            "library.pick",
            "library.pick_all",
            "library.pick_count",
            "library.file",
            "library.file_help",
            "library.file_title",
            "library.file_kept",
            "library.filing",
            "library.filing_stop",
            "library.filed",
            "library.err_folder_gone",
            "library.err_name_taken",
            "library.err_copy_differs",
        ):
            assert tables[lang][key], (lang, key)
    assert tables["fr"]["library.file"] == "Ranger ailleurs…"
    # it ticks the tiles shown only, and says so (a review, 2026-10-05)
    assert tables["fr"]["library.pick_all"] == "Cocher les tuiles affichées"
    # a build asked during a filing, or a filing during a build: words that say what runs, never
    # "delete the tile" (a review, 2026-10-05)
    assert "rangée ailleurs" in tables["fr"]["plan.busy_deleting"]
    assert "filed elsewhere" in tables["en"]["plan.busy_deleting"]
    for lang in ("fr", "en"):
        busy = tables[lang]["library.err_busy"] + tables[lang]["library.err_busy_remedy"]
        assert "supprimez" not in busy and "delete the tile" not in busy, lang


def test_the_pick_boxes_have_a_narrow_column_before_the_names() -> None:
    """A user asked for the boxes in a narrow column of their own, left of the tile names
    (2026-10-07): the names line up whether a row has a box or not. The box stays on the name's
    line when the folder under the name makes the row two lines high."""
    if NODE is None:
        pytest.skip("node is not installed")
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    table = re.search(r'<table[^>]*id="library-table".*?</thead>', html, re.S)
    assert table is not None
    heads = re.findall(r"<th\b.*?</th>", table.group(0), re.S)
    spans = [re.search(r'colspan="(\d+)"', th) for th in heads]
    columns = sum(int(span.group(1)) if span else 1 for span in spans)
    # its header is the first, named for a screen reader only; the sorted "Tile" comes next
    assert 'class="library-pick-cell"' in heads[0] and "data-sort" not in heads[0]
    assert '<span class="sr-only" data-i18n="library.pick_column">' in heads[0]
    assert 'data-sort="tile"' in heads[1]
    got = _run_node(
        """
class El {
  constructor(tag) {
    Object.assign(this, { tag, attrs: {}, kids: [], dataset: {}, className: "", textContent: "" });
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  addEventListener() {}
  append(...kids) { this.kids.push(...kids); }
}
globalThis.Node = El;
globalThis.document = {
  documentElement: {},
  getElementById: () => null,
  createElement: (tag) => new El(tag),
  createTextNode: (text) => Object.assign(new El("#text"), { textContent: text }),
};
const m = await import("./app.js");
const built = { tile: "+46+006", name: "zOrthoStudio_+46+006", path: "/T/zOrthoStudio_+46+006",
  built_by: "osxp", installed: true, present: true, kind: "ortho", size_bytes: 1e9, zl: 16 };
const imported = { tile: "+44+005", name: "zOrtho4XP_+44+005", path: "/O/zOrtho4XP_+44+005",
  built_by: "ortho4xp", installed: false, present: true, kind: "ortho", size_bytes: 1e9, zl: 16 };
const text = (el) => (el.tag === "#text" ? el.textContent : el.kids.map(text).join(""));
const look = (rows) => {
  const [row, detail] = rows;
  const [pick, tile] = row.kids;
  const box = pick.kids[0] || null;
  const said = box && [box.tag, box.attrs.type, box.className, box.attrs["aria-label"]];
  return {
    cells: row.kids.length,
    pick: [pick.className, said],
    tile: [tile.className, tile.attrs.title, tile.kids[0].className, text(tile.kids[0])],
    where: tile.kids.filter((k) => k.className === "tile-where").map(text),
    span: detail ? Number(detail.kids[0].attrs.colspan) : null,
  };
};
process.stdout.write(JSON.stringify({
  built: look(m.libraryRow(built)),
  folder: look(m.libraryRow(built, true)),
  imported: look(m.libraryRow(imported, true)),
}));
"""
    )
    box = ["input", "checkbox", "tile-pick", "Pick +46+006"]
    name = ["library-tile", "/T/zOrthoStudio_+46+006", "tile-name is-pick", "+46+006"]
    assert got["built"] == {
        "cells": columns,
        "pick": ["library-pick-cell", box],
        "tile": name,
        "where": [],
        "span": columns,  # what it was built with, unfolded, spans the whole table
    }
    # the folder under the name: the box on the name's line, not between the two lines
    top = ["library-pick-cell is-top", box]
    assert got["folder"] == {**got["built"], "pick": top, "where": ["/T"]}
    # a tile Ortho4XP built has its box too: the bar takes it off the list, or out of X-Plane
    # (2026-10-16)
    assert got["imported"] == {
        "cells": columns,
        "pick": ["library-pick-cell is-top", ["input", "checkbox", "tile-pick", "Pick +44+005"]],
        "tile": ["library-tile", "/O/zOrtho4XP_+44+005", "tile-name is-pick", "+44+005"],
        "where": ["/O"],
        "span": None,
    }
    css = (UI / "styles.css").read_text(encoding="utf-8")
    for rule in (
        ".library-table .library-pick-cell { width: 1%; padding-right: 0; }",
        ".library-table td.library-pick-cell.is-top { vertical-align: top; }",
        ".table .tile-pick { margin: 0; vertical-align: middle; }",
        # the name's pills wrap under it in a narrow window, as do the rows that span the table
        ".library-table td.library-tile, .library-table td[colspan] { white-space: normal; }",
    ):
        assert rule in css, rule
    tables = _i18n_tables()
    assert tables["fr"]["library.pick_column"] == "Cocher"
    assert tables["en"]["library.pick_column"] == "Pick"


def test_the_mock_files_tiles_like_the_engine() -> None:
    script = """
    const atelier = "/Users/pilot/.orthostudio/tiles";
    const tiles = [{ name: "zOrthoStudio_+43+005", path: `${atelier}/zOrthoStudio_+43+005` },
                   { name: "zOrtho4XP_+44+005",
                     path: "/Users/pilot/Ortho4XP/Tiles/zOrtho4XP_+44+005" }];
    const folder = "/Volumes/Big/Alps";
    const plan = (await call("POST", "/api/library/file-plan", { tiles, folder })).ok;
    const filed = (await call("POST", "/api/library/zOrthoStudio_+43+005/file",
                              { path: tiles[0].path, folder })).ok;
    const row = (await call("GET", "/api/library")).ok
      .find((e) => e.tile === "+43+005" && e.kind === "ortho");
    process.stdout.write(JSON.stringify({ hows: plan.tiles.map((r) => r.how), room: plan.room,
                                          to: filed.to, path: row.path }), () => process.exit(0));
    """
    got = _node_mock(script)
    assert got["hows"] == ["copy", "imported"] and got["room"] is True
    assert got["to"] == got["path"] == "/Volumes/Big/Alps/zOrthoStudio_+43+005"


def test_three_plans_in_a_row_keep_only_the_last() -> None:
    """A user opened three plan files one after the other and asked whether the first two stayed
    (2026-10-11): each plan replaces the one before as ``replaceFlightPlan`` does, its squares
    going but for those chosen by hand, so only the last plan's squares and the hand-chosen ones
    remain."""
    script = """
      const plan = (from, to, ends, along) => ({ from, to, squares: { ends, along } });
      const plans = [
        plan("LSGG", "LGAV", ["+46+006", "+37+023"], ["+45+007", "+44+008"]),
        plan("ENAT", "ENTC", ["+69+023", "+69+018"], ["+69+020"]),
        plan("EDDM", "LSGG", ["+48+011", "+46+006"], ["+47+009"]),
      ];
      const byHand = new Set(["+44+008", "+43+005"]);
      let tiles = ["+43+005", "+44+008"];
      let fp = null;
      for (const p of plans) {
        if (fp) tiles = m.withoutPlan(tiles, fp, byHand);
        fp = m.newFlightPlan(p, { ends: 16, along: 14 });
        tiles = m.withPlan(tiles, fp, { cap: 500 }).tiles;
      }
      ({ tiles: [...tiles].sort(), kept: fp.plan.from + "-" + fp.plan.to })
    """
    got = _node_json(
        "flightplan.js", "(() => {" + script.replace("({ tiles", "return ({ tiles") + "})()"
    )
    assert got["kept"] == "EDDM-LSGG"
    assert got["tiles"] == sorted(["+43+005", "+44+008", "+48+011", "+46+006", "+47+009"])
    code = (UI / "app.js").read_text(encoding="utf-8")
    replace = code[code.index("function replaceFlightPlan(") :]
    replace = replace[: replace.index("\n}\n")]
    assert "newFlightPlan(plan," in replace and "chooseFlightPlan(fp)" in replace
    chosen = _function_body(code, "chooseFlightPlan")
    assert "withoutPlan(state.tiles, state.flightPlan, state.byHand)" in chosen
    assert "setFlightPlanState(" in chosen, "the plan kept is the new one, not one more"


def test_only_the_pressed_flight_plan_button_says_it_reads() -> None:
    """Opening a file greyed the SimBrief button and wrote « Reading the plan… » on it
    (2026-10-11): both wait, and only the one pressed says what it does."""
    code = (UI / "app.js").read_text(encoding="utf-8")
    render = code[code.index("function renderFlightPlan(") :]
    render = render[: render.index("\n}\n")]
    assert 'flightPlanLoading === "simbrief" ? t("flightplan.loading")' in render
    assert 'flightPlanLoading === "file" ? t("flightplan.opening")' in render
    assert 'flightPlanLoading = "file";' in code and 'flightPlanLoading = "simbrief";' in code


def test_the_outlines_share_paths_and_keep_their_order_where_they_cross() -> None:
    """Thousands of paths slow the map down: zones of the same look share one, and where two zones
    of different looks cross, the first of the list is still drawn last."""
    got = _node_json(
        "geo.js",
        """(() => {
          const sq = (lon, lat, side) =>
            [[lon, lat], [lon + side, lat], [lon + side, lat + side], [lon, lat + side]];
          const apart = [];
          for (let i = 0; i < 3000; i += 1) {
            const polygon = sq((i % 100) * 0.3, Math.floor(i / 100), 0.05);
            apart.push({id: `z${i}`, zl: 17 + (i % 3), polygon});
          }
          const pile = [19, 17, 18, 17]
            .map((zl, i) => ({id: `p${i}`, zl, polygon: sq(6, 46 + i / 100, 0.05)}));
          const big = {id: "big", zl: 17, polygon: sq(-30, 0, 60)};
          const metres = {id: "metres", zl: 17, polygon: sq(500000, 118000, 5000)};
          const groups = (zones) => {
            const ids = new Map(zones.map((z) => [z.polygon, z.id]));
            return m.outlineGroups(zones, (z) => `zl-${z.zl}`)
              .map(({look, polygons}) => [look, polygons.map((p) => ids.get(p))]);
          };
          return {apart: groups(apart).map(([look, ids]) => [look, ids.length]), pile: groups(pile),
            big: groups([...pile, big]).length, metres: groups([metres]), none: groups([])};
        })()""",
    )
    assert sorted(got["apart"]) == [["zl-17", 1000], ["zl-18", 1000], ["zl-19", 1000]]
    assert [ids for _look, ids in got["pile"]] == [["p3"], ["p2"], ["p1"], ["p0"]]
    assert got["big"] == 4 and got["none"] == []
    assert got["metres"] == [["zl-17", ["metres"]]], "a zone off the Earth does not stop the page"


def test_a_path_of_many_polygons_draws_what_leaflet_draws() -> None:
    """The map's own path places only the polygons near the view: at each zoom and after each pan,
    what it draws is what Leaflet draws of the same polygons."""
    if NODE is None:
        pytest.skip("node is not installed")
    got = _run_node(
        """
        const plain = () => ({ style: {}, getContext: () => null });
        const browser = {
          window: { devicePixelRatio: 1, addEventListener() {}, removeEventListener() {} },
          navigator: { userAgent: "", platform: "" },
          document: { documentElement: plain(), createElement: plain, createElementNS: plain },
        };
        for (const [name, value] of Object.entries(browser)) {
          Object.defineProperty(globalThis, name, { value, configurable: true });
        }
        const { createRequire } = await import("node:module");
        const { pathToFileURL } = await import("node:url");
        const L = createRequire(pathToFileURL(process.cwd() + "/"))("./vendor/leaflet/leaflet.js");
        window.L = L;
        const { polygonsPath } = await import("./polygons.js");
        const crs = L.CRS.EPSG3857;
        const size = L.point(900, 700);
        const view = { zoom: 0, origin: null, pan: null };
        const map = {
          getZoom: () => view.zoom,
          getZoomScale: (to, from) => crs.scale(to) / crs.scale(from),
          getPixelOrigin: () => view.origin,
          latLngToLayerPoint: (at) =>
            crs.latLngToPoint(L.latLng(at), view.zoom).round().subtract(view.origin),
        };
        const polygons = [];
        for (let i = 0; i < 900; i += 1) {
          const [lon, lat] = [5 + (i % 30) / 10, 45 + Math.floor(i / 30) / 10];
          const side = i % 7 ? 0.04 : 0.3;
          const shape = [[0, 0], [1, 0], [1.2, 1], [0, 1]];
          const ring = shape.map(([x, y]) => [lon + x * side, lat + y * side]);
          const inner = side / 4;
          const hole = shape.map(([x, y]) => [lon + (x + 1.3) * inner, lat + (y + 1.3) * inner]);
          polygons.push(i % 5 ? [ring] : [ring, hole]);
        }
        const flip = (ring) => ring.map(([lon, lat]) => [lat, lon]);
        const options = { weight: 3, fill: false };
        const ours = polygonsPath(polygons, options);
        const theirs = L.polygon(polygons.map((p) => p.map(flip)), options);
        const line = (part) => part.map(({ x, y }) => `${x} ${y}`)
          .filter((at, i, all) => at !== all[i - 1]).join(","); // a point drawn twice is the same
        const drawn = (layer) => layer._parts.map(line);
        const out = [];
        for (const layer of [ours, theirs]) {
          layer._map = map;
          layer._renderer = { options: { tolerance: 0 }, _updatePoly() {} };
        }
        const places = [[5, 46, 6], [8, 46.5, 6.5], [9.37, 46.5, 6.5], [12, 45.33, 5.62],
          [10, 46.5, 6.5], [17, 45.31, 5.61], [10, 10, 80]];
        for (const [zoom, lat, lon] of places) {
          view.zoom = zoom;
          const middle = crs.latLngToPoint(L.latLng(lat, lon), zoom);
          view.origin = middle.subtract(size.divideBy(2)).round();
          view.pan = L.point(0, 0);
          for (const layer of [ours, theirs]) layer._project();
          for (const pan of [[0, 0], [200, 0], [300, -200], [2500, 900], [0, 0]]) {
            view.pan = L.point(pan);
            const edge = size.multiplyBy(0.1);
            const bounds = L.bounds([view.pan.subtract(edge), view.pan.add(size).add(edge)]);
            for (const layer of [ours, theirs]) {
              layer._renderer._bounds = bounds; // the view and a tenth of it around
              layer._update();
            }
            out.push([zoom, drawn(ours).length, drawn(ours).join("|") === drawn(theirs).join("|")]);
          }
        }
        process.stdout.write(JSON.stringify(out));
        """
    )
    assert all(same for _zoom, _count, same in got), got
    counts = [count for _zoom, count, _same in got]
    assert max(counts) > 900 and min(counts) == 0, "all of them, then none"


def test_the_zones_are_drawn_a_little_after_the_map_stops() -> None:
    """They are drawn once, on the frame asked for, and not at all if the map moves again before."""
    got = _node_json(
        "polygons.js",
        """(() => {
          let drawn = 0;
          let waiting = new Map();
          globalThis.requestAnimationFrame = (f) => waiting.set(waiting.size + 1, f).size;
          globalThis.cancelAnimationFrame = (id) => waiting.delete(id);
          const frame = () => {
            const now = [...waiting.values()];
            waiting = new Map();
            now.forEach((f) => f());
            return drawn;
          };
          const svg = { getEvents: () => ({}), _update() { drawn += 1; } };
          const extend = (own) => class { constructor() { Object.assign(this, svg, own); } };
          globalThis.window = { L: { SVG: { prototype: svg, extend } } };
          const late = m.lateRenderer("zones", 2);
          const fire = (...names) => names.forEach((name) => late.getEvents()[name].call(late));
          fire("moveend");
          const stop = [drawn, frame(), frame(), frame()];
          fire("moveend", "movestart");
          const again = [frame(), frame()];
          fire("moveend", "moveend");
          return {stop, again, twice: [frame(), frame(), frame()]};
        })()""",
    )
    assert got == {"stop": [0, 0, 1, 1], "again": [1, 1], "twice": [1, 2, 2]}


def test_the_map_shows_the_squares_each_zone_takes() -> None:
    """Every square a zone touches takes its level, so the sharp area runs past the outline, and a
    zone under the zones above it may take none: seen only in X-Plane until the map drew them
    (idea 7, 2026-10-11). The page asks the engine (POST /api/zones/cells) once the zones stop
    changing, draws each area under its zone's outline, and the list says how many it takes."""
    code = (UI / "map.js").read_text(encoding="utf-8")

    def body(name: str) -> str:  # a function nested in createPlanMap, two spaces in
        match = re.search(rf"\n  (?:async )?function {name}\(.*?\n  \}}\n", code, re.S)
        assert match is not None, name
        return match.group(0)

    fetch = body("fetchAreas")
    assert 'ctx.api("POST", "/api/zones/cells", { zones, provider: ctx.planProvider() })' in fetch
    assert "if (mine !== zs.areasSeq) return;" in fetch, "only the last answer is drawn"
    assert "scheduleAreas();" in body("renderZones")
    areas = body("renderZoneAreas")
    assert "polygonsPath(shapes" in areas and "polygonsPath(shapes" in body("renderZones")
    assert "renderer: renderers.zoneAreas" in areas and "osxp-zone-area zl-${zl}" in areas
    # a zone that only recolours draws no area: its colours follow the outline (2026-10-11)
    assert "if (!a || !sharpens(z, selectedTiles)) continue;" in areas
    assert "return !Number.isInteger(level) || builtZl(z) > level;" in body("sharpens")
    # a zone counts, sharpens and is warned about at the level it is built at: its source's
    # finest when it asks for more (USGS stops at ZL16, zones.py `_level`)
    assert "Math.min(z.zl, p.max_zl)" in body("builtZl")
    assert "zoneTextureKeys(z.polygon, zl, tile)" in body("zoneKeys")
    assert "builtZl(z) === ctx.tileZl(tile)" in body("addsNothingOn")
    assert "if (builtZl(z) < z.zl) {" in body("zoneItem")
    assert "const p = zoneSource(z.provider);" in body("builtZl")
    item = body("zoneItem")
    assert "const area = sharpens(z, selectedTiles) ? zs.areas.get(z.id) : null;" in item
    assert 't("zones.takes_none")' in item and 't("zones.cells", { n: fmtInt(area.count) })' in item
    css = (UI / "styles.css").read_text(encoding="utf-8")
    assert ".plan-map .osxp-zone-area {" in css
    # the demo answers, and a zone inside the one above it takes none there too
    doc = _mock_json("zones")
    got = _node_mock(
        "const r = await m.mockApi('POST', '/api/zones/cells', {zones: "
        + json.dumps(doc["zones"])
        + ", provider: 'BI'});\nprocess.stdout.write(JSON.stringify(r));"
    )
    assert [z["id"] for z in got["zones"]] == [z["id"] for z in doc["zones"]]


def test_a_refused_number_says_its_field_and_the_values_it_takes() -> None:
    """Typed 50 million triangles, Settings said "Not saved: advanced.limit_tris = 50: Input should
    be less than 50. Set advanced.limit_tris to a value of type less_than in range lt 50.0."
    (2026-10-15). The page now names the field as it shows it, and the values it takes as its
    hint says them. The engine's own refusal and schema, read by the page."""
    from orthostudio.config.models import Settings
    from orthostudio.config.schema import settings_schema
    from orthostudio.config.store import settings_from_dict
    from orthostudio.errors import OsxpError

    doc = Settings().model_dump(mode="json")
    doc["advanced"]["limit_tris"] = 50
    with pytest.raises(OsxpError) as refused:
        settings_from_dict(doc)
    assert refused.value.code == "CFG_VALUE_INVALID"
    context = json.dumps(refused.value.context)
    schema = json.dumps(settings_schema())
    said = _run_node(f"""
    globalThis.document = {{ documentElement: {{}}, getElementById: () => null }};
    const i = await import("./i18n.js");
    const s = await import("./settings.js");
    const schema = {schema};
    const out = {{}};
    for (const lang of ["fr", "en"]) {{
      i.setLanguage(lang);
      out[lang] = [
        s.refusedValueText({context}, schema),
        s.refusedValueText({{ name: "settings", value: "-" }}, schema),
        s.refusedValueText({{ name: "essential.provider", value: "XX" }}, schema),
        s.refusedValueText(null, schema),
      ];
    }}
    process.stdout.write(JSON.stringify(out));
    """)
    assert said["en"] == [
        "Maximum triangles per tile: 50 is not accepted. "
        "From 0 to less than 50 million, 3 million by default.",
        None,
        None,
        None,
    ]
    assert said["fr"][0].startswith("Nombre maximal de triangles par tuile : 50 n'est pas accepté.")
    assert said["fr"][1:] == [None, None, None]
    code = (UI / "app.js").read_text(encoding="utf-8")
    assert "refusedValueText(d.context, state.schema)" in code, "Settings' save says it so"


def test_the_show_choice_finds_missing_files_and_squares_twice() -> None:
    """A user keeping track of the Ortho4XP tiles he replaced with OrthoStudio XP ones asked for
    two filters (2026-10-16): the tiles whose folder is no longer found (a disk not plugged in is
    not one: it comes back by itself), and every tile of a square the list holds more than once.
    Each choice counts over all the tiles, and narrows the rows with the search and the folder."""
    got = _step1(
        """(() => {
          const o4 = "/Users/pilot/Ortho4XP/Tiles/zOrtho4XP_";
          const row = (tile, extra) => ({ tile, path: `${o4}${tile}`,
                                          built_by: "ortho4xp", present: true, ...extra });
          const tiles = m.libraryTiles([
            row("+43+004"),
            { tile: "+43+004", path: "/Users/pilot/.orthostudio/tiles/zOrthoStudio_+43+004",
              built_by: "osxp", present: true },
            row("+44+005", { present: false }),
            row("+45+006", { present: false, disk_absent: true }),
            { tile: "+46+006", path: "/Users/pilot/.orthostudio/tiles/zOrthoStudio_+46+006",
              built_by: "osxp", present: false },
            row("+47+007"),
            { tile: "+47+007", kind: "overlay",
              path: "/Users/pilot/.orthostudio/tiles/yOrthoStudio_Overlays" },
          ]);
          const view = (asked) => {
            const v = m.libraryView(tiles, asked, mac, "mac");
            return { show: v.show, shows: v.shows, note: v.note,
                     rows: v.rows.map((e) => `${e.tile} ${e.built_by}`) };
          };
          return {
            all: view({}),
            missing: view({ show: "missing" }),
            twice: view({ show: "twice" }),
            twiceSearch: view({ show: "twice", query: "+47" }),
            unknown: view({ show: "nonsense" }),
          };
        })()"""
    )
    assert got["all"]["shows"] == [{"key": "missing", "n": 2}, {"key": "twice", "n": 2}]
    assert got["all"]["show"] == "" and len(got["all"]["rows"]) == 6 and got["all"]["note"] is None
    # the files gone, whoever built the tile; the disk not plugged in is left out
    assert got["missing"]["rows"] == ["+44+005 ortho4xp", "+46+006 osxp"]
    assert got["missing"]["note"] == {"text": "2 of 6 tiles.", "warn": False}
    # both rows of the square listed twice; an overlay row is no tile, so +47+007 is once
    assert got["twice"]["rows"] == ["+43+004 ortho4xp", "+43+004 osxp"]
    assert got["twiceSearch"]["rows"] == [] and got["twiceSearch"]["note"]["warn"] is True
    assert got["unknown"]["show"] == "" and len(got["unknown"]["rows"]) == 6


def test_each_button_of_the_bar_takes_the_tiles_picked_it_applies_to() -> None:
    """Every action of a row on the tiles picked (a user's ask, 2026-10-16), by the rules of the
    row's own buttons: Add and Remove from X-Plane leave a tile a build holds; Delete takes only
    the tiles OrthoStudio XP built, and none while a build runs or waits; Remove from the list
    takes the others, their files here or gone; File elsewhere and Build again take only the tiles
    OrthoStudio XP built that are in their place."""
    got = _step1(
        """(() => {
          const t = (tile, by, extra) =>
            ({ tile, built_by: by, present: true, installed: false, ...extra });
          const picked = [
            t("+40+000", "osxp", { installed: true }),
            t("+41+000", "osxp"),
            t("+42+000", "osxp", { present: false }),
            t("+43+000", "osxp", { installed: true }),  // a build holds it
            t("+44+000", "ortho4xp", { installed: true }),
            t("+45+000", "ortho4xp", { installed: true, present: false }),
            t("+46+000", "ortho4xp"),
          ];
          const names = (o) =>
            Object.fromEntries(Object.entries(o).map(([k, v]) => [k, v.map((e) => e.tile)]));
          return {
            free: names(m.bulkTargets(picked, new Set(["+43+000"]), 0)),
            building: names(m.bulkTargets(picked, new Set(["+43+000"]), 1)),
            forgettable: picked.map(m.forgettable),
          };
        })()"""
    )
    free = got["free"]
    assert free["install"] == ["+41+000", "+46+000"]
    # an imported tile whose files are gone keeps its way out of X-Plane
    assert free["uninstall"] == ["+40+000", "+44+000", "+45+000"]
    assert free["delete"] == ["+40+000", "+41+000", "+42+000"]
    assert free["forget"] == ["+44+000", "+45+000", "+46+000"]
    assert free["file"] == ["+40+000", "+41+000"]
    assert got["building"]["delete"] == []  # deleting waits for the builds, as a row's Delete…
    assert got["building"]["install"] == free["install"]
    assert got["forgettable"] == [False, False, False, False, True, True, True]


def test_the_night_s_buttons_take_the_tiles_built_here_by_what_their_build_says() -> None:
    """Add night textures takes the tiles OrthoStudio XP built here without them, Remove those with
    them (what their build or the Library's Night wrote, ``built.facts.night_textures``); never an
    imported tile, one whose files are gone or one a build holds, and none while a build runs or
    waits."""
    got = _step1(
        """(() => {
          const t = (tile, by, extra) =>
            ({ tile, built_by: by, present: true, installed: false, ...extra });
          const lit = { built: { at: 1, facts: { night_textures: true } } };
          const picked = [
            t("+40+000", "osxp"),
            t("+41+000", "osxp", lit),
            t("+42+000", "osxp", { present: false }),
            t("+43+000", "osxp", lit),  // a build holds it
            t("+44+000", "ortho4xp"),
            t("+45+000", "osxp", { built: null }),
          ];
          const names = (o) => ({ night: o.night.map((e) => e.tile),
                                  nightOff: o.nightOff.map((e) => e.tile) });
          return {
            free: names(m.bulkTargets(picked, new Set(["+43+000"]), 0)),
            building: names(m.bulkTargets(picked, new Set(["+43+000"]), 1)),
          };
        })()"""
    )
    assert got["free"] == {"night": ["+40+000", "+45+000"], "nightOff": ["+41+000"]}
    assert got["building"] == {"night": [], "nightOff": []}
    # two tiles at a time, as many as the engine lets in (``night.TILES_AT_ONCE``)
    from orthostudio.pipeline.night import TILES_AT_ONCE

    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert f"const NIGHT_AT_ONCE = {TILES_AT_ONCE};" in app_js
    body = _function_body(app_js, "nightLibraryTiles")
    assert "runOverTiles(go, say, night, NIGHT_AT_ONCE)" in body


def test_find_clouds_takes_the_tiles_picked_the_engine_offers_it_on() -> None:
    """Find clouds (a user's ask, 2026-11-12) takes a tile picked whose Clouds cell says so (the
    engine's ``find``: never searched, nothing of it at work), never one a build holds; a tile
    without a cell (Ortho4XP's, not its own folder) is not taken."""
    got = _step1(
        """(() => {
          const t = (tile, by) =>
            ({ tile, path: `/t/${tile}`, built_by: by, present: true, installed: false });
          const picked = [t("+40+000", "osxp"), t("+41+000", "osxp"), t("+42+000", "osxp"),
                          t("+43+000", "osxp"), t("+44+000", "ortho4xp")];
          const cells = { "/t/+40+000": { find: true, apply: true },
                          "/t/+41+000": { find: false, apply: true, forget: true },
                          "/t/+42+000": { find: false, apply: false, forget: true },
                          "/t/+43+000": { find: true, apply: true, forget: true } };
          const names = (l) => l.map((e) => e.tile);
          const take = m.bulkTargets(picked, new Set(["+43+000"]), 0, cells);
          return {
            take: names(take.clouds),
            apply: names(take.cloudsApply),
            forget: names(take.cloudsForget),
            none: names(m.bulkTargets(picked, new Set(), 0).clouds),
          };
        })()"""
    )
    # Find and apply takes a tile searched whose found clouds wait too; Forget those with clouds
    assert got == {
        "take": ["+40+000"],
        "apply": ["+40+000", "+41+000"],
        "forget": ["+41+000", "+42+000"],
        "none": [],
    }


def test_the_clouds_cell_and_the_searches_line_say_the_searches() -> None:
    """What a search found waits for a look; a search waiting or under way is said in its row and
    on the Library's line, how many wait after it; one that failed says why in its row."""
    got = _step1(
        """(() => {
          const now = { tile: "+43+005", step: "find", phase: "drawing", progress: null };
          const next = { tile: "+43+006", step: "find", phase: "waiting", progress: null };
          const images = { tile: "+43+007", step: "images", phase: null, progress: null,
                           images: 12 };
          const lays = { tile: "+43+008", step: "apply", phase: "laying", progress: 0.5 };
          const failed = { code: "CLOUD_TILE_NOT_READY",
                           context: { tile: "+43+005", state: "not_whole" } };
          return {
            found: m.cloudsWords({ replaced: 1, to_apply: 0, found: 3 }),
            nothing: m.cloudsWords({ found: 0, searched: true }),
            never: m.cloudsWords({ found: 0, searched: false }),
            zero: [{ searched: true, found: 0 }, { searched: false, found: 0 },
                   { searched: true, found: 2 }, { searched: true, found: 0, replaced: 3 },
                   { searched: true, found: 0, to_apply: 1 }].map(m.searchedNone),
            waiting: m.cloudsWords({ found: 0, failed }, next),
            failed: m.cloudsWords({ found: 0, failed }),
            line: m.searchesLine([now, next]),
            many: m.searchesLine([now, images, lays, next]),
            moved: m.moved([now, next, images, lays], [{ ...now, step: "images", images: 30 },
                                                       { ...images, images: 11 }, lays]),
            images: m.searchWords(images),
            reading: m.stepWords({ ...now, phase: "fetching", progress: 0.1, share: 0.62 }),
            drawing: m.stepWords(now),
            lays: m.searchWords(lays),
            alone: m.searchesLine([next]),
            none: m.searchesLine([]),
            keys: ["library.clouds_found", "library.clouds_failed", "library.searches_one",
                   "library.searches_waiting", "library.clouds_find", "library.clouds_find_help",
                   "library.clouds_find_started", "library.clouds_find_left",
                   "library.clouds_find_none", "library.searches_stop",
                   "library.clouds_none_found", "library.act_clouds", "library.clouds_apply",
                   "library.clouds_apply_help", "library.clouds_forget_picked",
                   "library.clouds_forget_picked_help", "library.clouds_forget_n_title",
                   "library.clouds_forgotten_n", "library.apply_title", "library.apply_text",
                   "library.apply_go", "library.apply_started", "library.apply_left",
                   "library.apply_none", "library.applying_images", "library.searches_head",
                   "library.searches_one", "library.step_find", "library.step_images",
                   "library.step_apply", "library.searches_long", "library.forgetting_n",
                   "library.clouds_forgetting"]
              .filter((k) => i.t(k) === k),
          };
        })()"""
    )
    assert len(got["found"]) == 2 and "3" in got["found"][1]
    # a search that found nothing says so: its cell is otherwise the one of a tile never searched
    assert len(got["nothing"]) == 1 and got["never"] == []
    # its cell shows 0 where the clouds found are counted: searched, nothing found nor laid
    assert got["zero"] == [True, False, False, False, False]
    # a search waiting is said, not the failure before it
    assert len(got["waiting"]) == 1 and got["waiting"][0] != got["failed"][0]
    assert len(got["failed"]) == 1
    assert "+43+005" in got["line"] and "1" in got["line"].split("·")[1]
    assert "+43+006" not in got["alone"] and got["alone"] and got["none"] == ""
    # several at work (Find and apply, several searches at once): each with its step, then how
    # many wait (a user, 2026-11-15: "4 tiles at work" said nothing of what each did)
    for tile in ("+43+005", "+43+007", "+43+008"):
        assert tile in got["many"], tile
    assert "+43+006" not in got["many"] and "12" in got["many"] and "50" in got["many"]
    # a search with how far the whole of it is (the engine's share), nothing before it says
    assert got["reading"].endswith("62 %") and not any(c.isdigit() for c in got["drawing"])
    assert "12" in got["images"] and "50" in got["lays"]
    # the cells read again, of the tiles whose work moved on alone (a user, 2026-11-15)
    assert got["moved"] == ["+43+006", "+43+005", "+43+007"]
    assert got["keys"] == []


def test_the_bar_asks_before_it_deletes_or_takes_tiles_off_the_list() -> None:
    """Delete… and Remove from the list… on the tiles picked ask first, in one question: how many,
    the space the files take, how many X-Plane shows, and how many picked the action leaves
    aside."""
    got = _step1(
        """(() => {
          const t = (tile, extra) => ({ tile, installed: false, ...extra });
          return {
            del: m.deleteManyQuestion([t("+40+000", { size_bytes: 2e9, installed: true }),
                                       t("+41+000", { size_bytes: 1e9 })], 1),
            delUnknown: m.deleteManyQuestion([t("+40+000")]),
            delGone: m.deleteManyQuestion([t("+42+000", { present: false })]),
            delMixed: m.deleteManyQuestion([t("+41+000", { size_bytes: 1e9 }),
                                            t("+42+000", { present: false })]),
            forget: m.forgetQuestion([t("+44+000", { installed: true }), t("+45+000"),
                                      t("+46+000", { installed: true })], 2),
            forgetPlain: m.forgetQuestion([t("+44+000")]),
          };
        })()"""
    )
    assert got["del"]["title"] == "Delete 2 tile(s)?" and got["del"]["go"] == "delete"
    assert got["del"]["body"] == [
        "Their files are deleted from this computer (about 3 GB).",
        "1 of them are in X-Plane: they are removed from it.",
        "The imagery already downloaded stays in the data folder, so a later build is faster.",
        "1 other tile(s) picked are left as they are: this action does not apply to them.",
    ]
    assert got["delUnknown"]["body"][0] == "Their files are deleted from this computer."
    # a tile whose files are gone only leaves the list, as a row's Delete… says
    assert (
        got["delGone"]["body"][0] == "1 of them have no files left here: they only leave the list."
    )
    assert got["delMixed"]["body"][:2] == [
        "Their files are deleted from this computer (about 1 GB).",
        "1 of them have no files left here: they only leave the list.",
    ]
    assert got["forget"]["title"] == "Remove 3 tile(s) from the list?"
    assert got["forget"]["body"][1:] == [
        "2 of them are in X-Plane: they are taken out of it first.",
        "2 other tile(s) picked are left as they are: this action does not apply to them.",
    ]
    assert got["forgetPlain"]["body"] == [
        "OrthoStudio XP stops listing them; their files stay where Ortho4XP put them. Importing "
        "your Ortho4XP folder again lists them again."
    ]


def test_a_tile_s_name_ticks_its_box_and_pick_all_s_words_line_up_with_the_names() -> None:
    """A click on a tile's name ticks or unticks its box (a user, 2026-10-16). The name is not a
    label, which the page leaves to its text (isTitleClick): a double-click ticks and unticks, so
    the box stays and the name is selected to copy; a drag selecting text ticks nothing; a tile a
    build holds has no box and a plain name. « Pick all shown »'s words start where the names
    do: its gap is the name cell's left padding."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    row = _function_body(app_js, "libraryRow")
    assert (
        'const tileName = h("span", { class: box ? "tile-name is-pick" : "tile-name", onclick: box'
        " ? (ev) => pickByName(ev, box) : null }, e.tile);" in row
    )
    by_name = _function_body(app_js, "pickByName")
    assert "if (box.disabled || ev.detail > 2) return;" in by_name
    assert 'if (ev.detail === 1 && String(window.getSelection?.() || "")) return;' in by_name
    assert "box.click();" in by_name
    css = (UI / "styles.css").read_text(encoding="utf-8")
    pick_all = ".library-pick-all { display: inline-flex; align-items: center; gap: 8px;"
    assert pick_all + " padding-left: 9px;" in css
    assert ".table th, .table td { padding: 5px 8px;" in css  # the gap is this left padding
    assert ".library-table .tile-name.is-pick { cursor: pointer; }" in css


def test_a_zone_that_takes_no_square_adds_nothing_to_the_sizes() -> None:
    """A zone the zones above it cover whole shows no size in the list and leaves "Extra detail
    for the selected tiles": it was shown "about 45 MB" beside "This zone takes no square" and
    counted in the total (a user's campaign, 2026-10-16). The total is drawn again once the
    engine's squares arrive."""
    map_js = (UI / "map.js").read_text(encoding="utf-8")

    def body(name: str) -> str:  # a function nested in createPlanMap, two spaces in
        match = re.search(rf"\n  (?:async )?function {name}\(.*?\n  \}}\n", map_js, re.S)
        assert match is not None, name
        return match.group(0)

    none = body("takesNone")
    assert "const area = sharpens(z, selectedTiles) ? zs.areas.get(z.id) : null;" in none
    assert "return Boolean(area) && area.count === 0;" in none
    assert "|| takesNone(z, selectedTiles)) continue;" in body("selectionMB")
    assert "if (usableZl(z.zl) && !takesNone(z, selectedTiles)) {" in body("zoneItem")
    fetch = body("fetchAreas")
    assert fetch.index("renderList();") < fetch.index("renderSizes();")


def test_the_bar_s_actions_stand_in_five_groups_with_their_counts() -> None:
    """The box and the count on a line, the actions on the next in five groups: X-Plane's two,
    the tiles' own two, their clouds' three, their night's two, and off the list and Delete…
    apart at the right end; no blue button in the bar. Each button says how many tiles it takes
    and nothing when it takes none, and a group whose buttons are all hidden goes with them."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    bar = html[html.index('id="library-pick"') : html.index('id="library-filing"')]
    assert bar.index('class="library-pick-line"') < bar.index('class="library-acts"')
    assert bar.index('id="library-pick-all"') < bar.index('class="library-acts"')
    groups = bar.split('<div class="library-act')[2:]
    assert ['id="library-add"' in groups[0], 'id="library-remove"' in groups[0]] == [True, True]
    assert 'data-i18n="library.act_xplane"' in groups[0]
    assert 'id="library-act-tiles"' in groups[1] and 'data-i18n="library.act_tiles"' in groups[1]
    assert 'id="library-rebuild"' in groups[1] and 'id="library-file"' in groups[1]
    assert 'id="library-act-clouds"' in groups[2] and 'data-i18n="library.act_clouds"' in groups[2]
    # the clouds' three in a menu (a user's choice, 2026-11-15: as buttons, they sent the end
    # group to a second line), closed as an action starts, by a click elsewhere or Escape
    assert '<details class="library-menu" id="library-clouds-menu">' in groups[2]
    for b in ("find", "apply", "forget"):
        assert f'id="library-clouds-{b}"' in groups[2], b
    # the night's two in a menu too, as the clouds'
    assert 'id="library-act-night"' in groups[3] and 'data-i18n="library.act_night"' in groups[3]
    assert '<details class="library-menu" id="library-night-menu">' in groups[3]
    assert 'id="library-night-add"' in groups[3] and 'id="library-night-remove"' in groups[3]
    assert 'library-act-end" id="library-act-end"' in groups[4]
    assert 'id="library-forget"' in groups[4] and 'id="library-delete-picked"' in groups[4]
    assert "btn-primary" not in bar
    for b in (
        "add",
        "remove",
        "rebuild",
        "file",
        "clouds-find",
        "clouds-apply",
        "clouds-forget",
        "night-add",
        "night-remove",
        "forget",
        "delete-picked",
    ):
        assert f'<span class="library-act-n" id="library-{b}-n"></span></button>' in bar, b
    css = (UI / "styles.css").read_text(encoding="utf-8")
    assert ".library-act-end { margin-left: auto; }" in css
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    pick = _function_body(app_js, "renderLibraryPick")
    assert 'setText($(`${id}-n`), $(id).disabled ? "" : `(${fmtInt(tiles.length)})`);' in pick
    assert '$("library-act-tiles").hidden = !ours;' in pick
    assert '$("library-act-end").hidden = forget.hidden && del.hidden;' in pick
    tables = _i18n_tables()
    assert [tables["fr"][f"library.act_{k}"] for k in ("add", "remove", "tiles")] == [
        "Ajouter",
        "Retirer",
        "Tuiles",
    ]


def test_the_show_menu_and_the_bar_s_actions_are_wired() -> None:
    """The "Show" menu beside the folder's, the bar's buttons in three groups (into X-Plane and
    out of it, then building again and filing, then off the list and Delete… last), the question
    in a modal dialog of its own, and each button's request the row's own."""
    html = (UI / INDEX_FILE).read_text(encoding="utf-8")
    filters = html[html.index('class="library-filters"') : html.index('id="library-search-note"')]
    assert 'id="library-show-wrap" hidden' in filters and 'data-i18n="library.show"' in filters
    assert filters.index('id="library-folder"') < filters.index('id="library-show"')
    bar = html[html.index('id="library-pick"') : html.index('id="library-filing"')]
    order = [
        "library-add",
        "library-remove",
        "library-rebuild",
        "library-file",
        "library-clouds-find",
        "library-clouds-apply",
        "library-clouds-forget",
        "library-forget",
        "library-delete-picked",
    ]
    assert [bar.index(f'id="{b}"') for b in order] == sorted(bar.index(f'id="{b}"') for b in order)
    assert 'class="btn btn-danger" id="library-delete-picked"' in bar
    assert '<dialog id="library-bulk-dialog"' in html and 'value="go" id="library-bulk-go"' in html
    assert 'value="cancel" autofocus id="library-bulk-keep" data-i18n="library.bulk_keep"' in html
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    for listener in (
        '$("library-show").addEventListener("change"',
        '$("library-add").addEventListener("click", () => bulkLibraryAction("install"));',
        '$("library-remove").addEventListener("click", () => bulkLibraryAction("uninstall"));',
        '$("library-delete-picked").addEventListener("click", () => bulkLibraryAction("delete"));',
        '$("library-forget").addEventListener("click", () => bulkLibraryAction("forget"));',
    ):
        assert listener in app_js, listener
    # the bar acts on the tiles picked that are shown; one hidden by a filter is left alone
    assert "const acted = pickedShown(shown);" in _function_body(app_js, "renderLibraryPick")
    assert "bulkTargets(acted, building, activeJobs().length, state.clouds || {})" in (
        _function_body(app_js, "renderLibraryPick")
    )
    for flow_name in (
        "bulkLibraryAction",
        "fileLibraryTiles",
        "rebuildLibraryTiles",
        "findLibraryClouds",
        "forgetPickedClouds",
    ):
        assert "pickedShown(shownLibraryRows(libraryTiles(state.library)))" in (
            _function_body(app_js, flow_name)
        ), flow_name
    flow = _function_body(app_js, "bulkLibraryAction")
    # off the list: out of X-Plane first, then the row's own request
    assert flow.index('libraryRequest(e, "uninstall")') < flow.index("libraryRequest(e, action)")
    assert "confirmBulk(deleteManyQuestion(go, left))" in flow
    assert "confirmBulk(forgetQuestion(go, left))" in flow
    assert "errors.append(libraryErrorCard(err, e));" in flow  # one tile fails, the others go on
    assert "renderLibraryShows(view.shows, view.show, rows.length > 0);" in (
        _function_body(app_js, "renderLibrary")
    )
    tables = _i18n_tables()
    for lang in ("fr", "en"):
        for key in (
            "library.show",
            "library.show_all",
            "library.show_missing",
            "library.show_twice",
            "library.forget_picked",
            "library.bulk_left",
            "library.delete_n_title",
            "library.forgotten_n",
            "library.pick_count_shown",
        ):
            assert tables[lang].get(key), (lang, key)


def test_the_report_shows_what_each_step_wrote_and_downloaded() -> None:
    """A user asked for the gigabytes written and the megabytes downloaded of each step, the real
    ones and not figures worked out before (2026-10-16): the engine counts them as each step runs
    (``written``, ``downloaded`` on the report's nodes), and the final report shows them in two
    columns, their totals beside the size. A report of an earlier version has neither: a dash,
    not a zero it never measured."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    body = _function_body(app_js, "renderReport")
    assert (
        'h("th", null, t("works.report_written")), h("th", null, t("works.report_downloaded"))'
        in body
    )
    assert 'h("td", null, bytes(per[s].written)), h("td", null, bytes(per[s].downloaded))' in body
    assert "node.written !== undefined" in body
    assert 'const bytes = (n) => (!measured ? "—" : n ? fmtBytes(n) : "0");' in body
    assert '[t("works.written_total"), bytes(sum("written"))],' in body
    assert '[t("works.downloaded_total"), bytes(sum("downloaded"))],' in body
    i18n = (UI / "i18n.js").read_text(encoding="utf-8")
    for key, fr, en in (
        ("works.report_written", "Écrit", "Written"),
        ("works.report_downloaded", "Téléchargé", "Downloaded"),
        ("works.written_total", "Écrit sur le disque", "Written to disk"),
    ):
        assert f'"{key}": "{fr}",' in i18n and f'"{key}": "{en}",' in i18n, key
    # the mock report carries them too, as the engine's does
    mock = _function_body(app_js, "mockOutcome")
    assert "written, downloaded };" in mock


def test_the_line_under_the_report_speaks_only_of_tiles_x_plane_does_not_show() -> None:
    """Built again, a tile X-Plane shows stays in it (its folder is the one X-Plane reads), and the
    line under the report said "These tiles are not in X-Plane yet" of fifteen tiles it showed (a
    user, 2026-10-16): it speaks only of the report's folders the Library does not show in X-Plane,
    compared as the Library compares folders."""
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    body = _function_body(app_js, "renderReport")
    assert "libraryTiles(state.library).filter((e) => e.installed)" in body
    assert "!shown.has(folderKey(tile.pack_dir, platform))" in body
    assert "const notInstalled = !job.install && rep.failed === 0 && outside.length" in body


def test_a_zone_as_the_tiles_offers_no_level_above_the_tiles_source() -> None:
    """A new zone "as the tiles" was offered every level up to ZL19 over EOX tiles, which stop at
    ZL14, and the build then refused the zone (2026-10-29): its highest level is the
    tiles' source's, and the level lowered to it names that source."""
    code = (UI / "map.js").read_text(encoding="utf-8")

    def body(name: str) -> str:  # a function nested in createPlanMap, two spaces in
        match = re.search(rf"\n  (?:async )?function {name}\(.*?\n  \}}\n", code, re.S)
        assert match is not None, name
        return match.group(0)

    assert "const p = zoneSource(provider);" in body("maxZlFor")
    assert "const code = provider || ctx.planProvider?.() || null;" in body("zoneSource")
    assert 'const source = provider || ctx.planProvider?.() || "";' in body("clampZl")
    assert "renderToolOptions();" in code.split("planChanged() {", 1)[1][:200]


def test_every_control_of_the_cloud_mode_is_redrawn_as_itself() -> None:
    """The panel is drawn again in place, an element matched to the live one of its kind and
    place unless it has a key: a search's Stop came in as Tick all's button, its handler with it,
    and ticked every cloud (a user, 2026-11-06). Every button of the mode has a key, or a name of
    its own (a cloud's row's, which carries its cloud)."""
    code = (UI / "clouds.js").read_text(encoding="utf-8")
    calls = re.findall(r'h\("button", \{[^}]*\}', code)
    assert calls
    loose = [c for c in calls if "dataset:" not in c and '"aria-label"' not in c]
    assert loose == [], loose


def test_the_step_that_lays_a_tiles_clouds_again_says_so_in_works() -> None:
    """Whatever the step that finishes a tile, its clouds laid again are said from the engine's
    line (``build.clouds_again_message``): an Assembly said "putting the tile together" for the
    12 s they took (a user, 2026-11-07)."""
    from orthostudio.pipeline import build as build_mod

    line = build_mod.clouds_again_message(3, 19)
    job = {"status": "running", "install": False, "tiles": []}
    pack = {"role": "pack", "status": "running", "fraction": 1.0}
    assembly = {"status": "running", "fraction": 1.0, "message": line,
                "nodes": {"+46+006/BI16/pack": pack}}  # fmt: skip
    tile = {"tile": "+46+006", "steps": {"assembly": assembly}}
    got = _node_json("app.js", f"m.tileActivity({json.dumps(job)}, {json.dumps(tile)})")
    assert got == [{"step": "assembly", "words": "laying its clouds: 3 of 19 textures"}]


def test_the_cloud_mode_opened_again_keeps_its_last_answer_until_the_next() -> None:
    # cleared at each opening, the tile's picture and outlines went until its answer came back:
    # a blink at each return to the mode (a user, 2026-11-07); another tile's goes with close
    code = (UI / "clouds.js").read_text(encoding="utf-8")
    opening = code[code.index("  async function open(tile) {") :]
    opening = opening[: opening.index("\n  }\n")]
    assert "answer: null" not in opening
    closing = code[code.index("  function close() {") :]
    assert "answer: null" in closing[: closing.index("\n  }\n")]


def test_build_again_says_the_plans_warnings_the_replaced_clouds_put_back_among_them() -> None:
    # Build again builds with today's colours: the clouds a user replaced came back as
    # photographed, unsaid (a campaign, 2026-11-07); the disk keeps its own line
    if NODE is None:
        pytest.skip("node is not installed")
    got = _run_node(
        """const m = await import("./app.js");
        const reqs = [{ tiles: ["-02-049"], provider: "BI", zoom_level: 16, install: false }];
        const back = { code: "CLOUD_PUT_BACK", severity: "info", context: { tiles: "-02-049" } };
        const warnings = [back, "SYS_DISK_FULL"];
        const plan = { network: { mb: 0 }, disk: { needed_gb: 1, free_gb: 500 }, warnings };
        process.stdout.write(JSON.stringify(m.rebuildQuestion(reqs, [plan]).body));"""
    )
    assert (
        "-02-049: this build makes the photos again, so the clouds you replaced there may show as "
        "photographed until their images are got again in the clouds mode." in got
    )
    assert not any("disk" in line.lower() and "full" in line.lower() for line in got)


def test_a_view_shown_earlier_lets_no_picture_of_the_one_shown_now_go() -> None:
    # After, Before, After quickly: Before's picture, in late, let After's go and the map stayed
    # with no picture until the next change of view (a review, 2026-11-07)
    code = (UI / "clouds.js").read_text(encoding="utf-8")
    assert "const turn = ++cs.groundTurn;" in code and "groundTurn: 0," in code
    assert "if (turn !== cs.groundTurn) return;" in code


def test_the_cloud_mode_frames_the_map_on_its_tile_only_when_another_is_opened() -> None:
    # framed at each return from the Library, a view zoomed in on a cloud went back to the whole
    # tile and the base map was loaded again: the tile blinked (a user, 2026-11-07)
    code = (UI / "clouds.js").read_text(encoding="utf-8")
    opening = code[code.index("  async function open(tile) {") :]
    opening = opening[: opening.index("\n  }\n")]
    assert "const again = cs.tile === tile;" in opening
    assert "if (!again) ctx.planMap.fitTile(tile);" in opening
    assert opening.count("fitTile(") == 1


def test_the_cloud_mode_says_a_picture_of_the_view_shown_is_being_made() -> None:
    # a tick answered at once and its picture came a second later, without a sign (a user,
    # 2026-11-07): the view's sentence over the map says it with a spinner while the engine says
    # its picture is drawn; said in the panel, its line pushed the list down and back (a user)
    code = (UI / "clouds.js").read_text(encoding="utf-8")
    banner = code[code.index("  function renderBanner() {") :]
    banner = banner[: banner.index("\n  }\n")]
    assert 'a?.views?.[k] === "clouds.drawing"' in banner
    assert 'making(k) ? h("span", { class: "spinner"' in banner
    panel = code[code.index("  function renderPanel() {") :]
    assert "clouds.drawing" not in panel[: panel.index("\n  }\n")]  # nothing moves the list


def test_a_change_of_one_cloud_draws_its_outline_and_its_mark_alone_again() -> None:
    # every outline and mark drawn again at each change of one, a click drew 540 shapes twice
    # and the page took 0.65 s before sending it (a user's tile of 200 clouds, 2026-11-07)
    code = (UI / "clouds.js").read_text(encoding="utf-8")

    def body(head: str) -> str:
        part = code[code.index(head) :]
        return part[: part.index("\n  }\n")]

    assert "shapesKey" not in code
    kept = body("  function keep(group, kept, items, make) {")
    assert "if (old?.key === k) continue;" in kept  # the same: left as it is
    assert "group.removeLayer(l)" in kept and "kept.delete(id)" in kept  # changed or gone
    assert "keep(cs.shapes, cs.drawn, items," in body("  function drawShapes(map) {")
    assert "keep(cs.marks, cs.marked, items," in body("  function drawMarks() {")
    # a shape or a pin kept outlives the answer it was drawn from: a click acts on the cloud now
    assert code.count("clickCloud(cloudNow(c.id) || c)") == 2 and "clickCloud(c);" not in code
    assert "forgetShapes()" in body("  function close() {")
    assert "rerender: () => cs.tile && (forgetShapes(), render())" in code  # every word again


def test_a_click_sends_its_request_before_the_panel_is_drawn() -> None:
    # the panel of 200 clouds drawn first held a tick 0.12 to 0.16 s before its request left
    # (a user, 2026-11-07): the spinner is drawn after, on the same frame
    code = (UI / "clouds.js").read_text(encoding="utf-8")
    body = code[code.index("  async function waiting(at, work) {") :]
    body = body[: body.index("\n  }\n")]
    assert body.index("const job = work();") < body.index("render();") < body.index("await job")


def test_a_click_spins_on_what_was_clicked_alone() -> None:
    # a spinner beside the title and another in the cloud's row could not be told apart (a user,
    # 2026-11-07): one spinner, on the cloud's row or the button clicked, until the answer
    code = (UI / "clouds.js").read_text(encoding="utf-8")
    styles = (UI / "styles.css").read_text(encoding="utf-8")
    assert "clouds-sending" not in code + styles and "cs.sending" not in code
    title = code[code.index("  function renderPanel() {") :]
    title = title[: title.index("if (!a) {")]
    assert "spinner" not in title  # nothing turns beside the title
    # every click names what it was clicked on: the engine's answer awaited, its spinner there
    assert re.findall(r"send\([^)]*\)", code) and all(
        call.count(",") >= 3 for call in re.findall(r"send\(\"[A-Z]+\"[^)]*\)", code)
    )
    row = code[code.index("  function row(c) {") :]
    row = row[: row.index("\n  }\n")]
    # the very same spinner from the click to the end of its task: one element, its attributes
    # the same (two spinners came one after the other, a user, 2026-11-07)
    assert "const busy = c.working || cs.pending.has(`cloud-${c.id}`)" in row
    assert (
        row.count('class: "cloud-stop"') == 1 and "disabled" not in row.split("const busy")[1][:400]
    )
    for button in (
        "tick-all",
        "untick-all",
        "apply",
        "discard",
        "quick",
        "fine",
        "restore",
        "forget",
    ):
        assert f'pendingAt("{button}")' in code, button


def test_the_tile_is_read_again_sooner_for_a_few_seconds_after_a_click() -> None:
    # a tick's images were made 0.3 s after it and shown 0.5 s later, at the next reading (a
    # user's tile, 2026-11-07): every 0.2 s for 3 s after a click, then every 0.5 s
    code = (UI / "clouds.js").read_text(encoding="utf-8")
    assert "const SOON_MS = 200;" in code and "const SOON_FOR_MS = 3000;" in code
    assert (
        "cs.soonUntil = performance.now() + SOON_FOR_MS;"
        in code[code.index("  async function waiting(") :][:400]
    )
    assert "setTimeout(refresh, performance.now() < cs.soonUntil ? SOON_MS : POLL_MS)" in code


def test_the_librarys_clouds_heading_turns_until_its_column_is_first_read() -> None:
    # the Library opened, nothing in Clouds, then its buttons came out of nowhere 1.6 s later (a
    # user, 2026-11-07): its heading turns until the column is first read
    html = (UI / "index.html").read_text(encoding="utf-8")
    code = (UI / "app.js").read_text(encoding="utf-8")
    assert 'id="library-clouds-reading"' in html and '<span data-i18n="library.clouds">' in html
    # in the cells' two places, the title over the cloud (a user, 2026-11-08)
    assert '<th scope="col" class="library-clouds"><div><span data-i18n="library.clouds">' in html
    css = (UI / "styles.css").read_text(encoding="utf-8")
    assert ".library-table th.library-clouds > div > :first-child { justify-self: center; }" in css
    assert "  clouds: null," in code
    library = code[code.index("function renderLibrary() {") :]
    assert '$("library-clouds-reading").hidden = state.clouds != null;' in library[:2000]


def test_a_clouds_label_stands_where_its_number_is_over_every_mark() -> None:
    # at the middle of its frame, a long curved cloud's label lay outside it, far from its number
    # (a user, 2026-11-07): where its number is, over the marks, its number gone meanwhile
    code = (UI / "clouds.js").read_text(encoding="utf-8")
    shapes = code[code.index("  function shapesOf(c, drawing) {") :]
    shapes = shapes[: shapes.index("\n  }\n")]
    assert "L.marker(placeOf(c.rings[0])," in shapes and "pane: LABEL_PANE," in shapes
    # over the tooltips too (650), and above them: a cloud's tooltip came over its label (a user,
    # 2026-11-07); the label stands above its number's place, the tooltip under the pointer
    assert 'zIndex: 660, pointerEvents: "none"' in code
    assert 'sticky: true, direction: "bottom", offset: [0, 16]' in code
    css = (UI / "styles.css").read_text(encoding="utf-8")
    pending = css[css.index(".cloud-pending {") :]
    assert "transform: translate(-50%, calc(-100% - 4px));" in pending[: pending.index("}")]
    marks = code[code.index("  function drawMarks() {") :]
    marks = marks[: marks.index("\n  }\n")]
    assert "if (seen && (!c.numbered || c.label)) continue;" in marks
    assert "L.marker(placeOf(c.rings[0])," in marks  # the number at the very same place


def _kept_run(written: str, steps: str, *, answer_ms: int = 0) -> Any:
    """kept.js under node, served with ``written`` in ``#page-kept`` (``"none"``: no such element,
    the page served as plain files), its server answering after ``answer_ms``: ``steps`` use ``m``
    and return a value; with it, what was sent to the server, and when each answer came."""
    script = f"""
    const sent = [], answered = [];
    globalThis.fetch = async (url, init) => {{
      const body = JSON.parse(init.body);
      sent.push([url, init.method, body]);
      await new Promise((r) => setTimeout(r, {answer_ms}));
      answered.push(sent.length);
      return {{}};
    }};
    const written = {json.dumps(written)};
    if (written !== "none") {{
      globalThis.document = {{
        getElementById: (id) => (id === "page-kept" ? {{ textContent: written }} : null),
      }};
    }}
    const m = await import("./kept.js");
    const got = await (async () => {{ {steps} }})();
    await new Promise((r) => setTimeout(r, 4 * {answer_ms} + 20));
    process.stdout.write(JSON.stringify({{ got, sent, answered }}));
    """
    if NODE is None:
        pytest.skip("node is not installed")
    return _run_node(script)


def test_the_page_reads_what_its_server_kept_and_sends_it_each_change() -> None:
    """In the app's frame the browser's storage was forgotten at every launch (2026-11-15): the
    page's server keeps its choices and writes them into the page (api/page_kept.py)."""
    run = _kept_run(
        json.dumps({"osxp.mapAirports": "1"}),
        """
        const before = [m.pageKept("osxp.mapAirports"), m.pageKept("osxp.mapStreet")];
        m.pageKeep("osxp.experts", "open");
        m.pageKeep("osxp.experts", "open");  // the same again: nothing to send
        m.pageKeep("osxp.mapAirports", null);
        m.pageKeep("osxp.mapStreet", null);  // never kept: nothing to forget
        return [...before, m.pageKept("osxp.experts"), m.pageKept("osxp.mapAirports")];
        """,
    )
    assert run["got"] == ["1", None, "open", None]
    assert run["sent"] == [
        ["/api/page-kept", "PUT", {"values": {"osxp.experts": "open"}}],
        ["/api/page-kept", "PUT", {"values": {"osxp.mapAirports": None}}],
    ]


def test_a_page_served_as_plain_files_or_as_the_demo_keeps_its_choices_for_the_visit() -> None:
    """The demo (`?mock=1`) answered with its own flight plan, which then replaced the pilot's
    kept one (a review, 2026-11-15): it neither reads nor writes them."""
    steps = (
        'm.pageKeep("osxp.experts", "open");'
        ' return [m.pageKept("osxp.experts"), m.pageKept("osxp.mapAirports")];'
    )
    for written in ("none", "null"):
        run = _kept_run(written, steps)
        assert run["got"] == ["open", None] and run["sent"] == [], written
    demo = _kept_run(json.dumps({"osxp.mapAirports": "1"}), "m.keepForThisVisit(); " + steps)
    assert demo["got"] == ["open", None] and demo["sent"] == []
    app_js = (UI / "app.js").read_text(encoding="utf-8")
    assert "if (MOCK) keepForThisVisit();" in app_js


def test_the_build_page_keeps_its_choices_through_kept_js_alone() -> None:
    """One place: the language, the theme, the text size and the zoom are the frame's and stay in
    their own modules; every other choice of the page goes through
    kept.js."""
    frames = {"i18n.js", "textsize.js", "theme.js", "zoom.js"}
    for path in sorted(UI.glob("*.js")):
        if path.name not in frames:
            assert "localStorage." not in path.read_text(encoding="utf-8"), path.name


def test_the_theme_button_moves_through_light_dark_and_the_system() -> None:
    """From each theme, on a light and on a dark system, and the button's name in both languages."""
    got = _node_json(
        "theme.js",
        "[m.nextTheme('', false), m.nextTheme('dark', false), m.nextTheme('light', false),"
        " m.nextTheme('', true), m.nextTheme('light', true), m.nextTheme('dark', true)]",
    )
    assert got == ["dark", "light", "", "light", "dark", ""]
    script = """
      const button = { dataset: {} }; const root = { dataset: {} }; const kept = {};
      globalThis.document = { documentElement: root, getElementById: () => button };
      globalThis.localStorage = {
        getItem: (key) => kept[key] ?? null,
        setItem: (key, value) => { kept[key] = value; }, removeItem: (key) => { delete kept[key]; },
      };
      const { applyTheme, storedTheme } = await import("./theme.js");
      const { setLanguage } = await import("./i18n.js");
      const out = [];
      for (const language of ["en", "fr"]) for (const theme of ["dark", "light", ""]) {
        setLanguage(language); applyTheme(theme);
        out.push([root.dataset.theme ?? "", storedTheme(), button.title, button.dataset.i18nTitle]);
      }
      console.log(JSON.stringify(out));
    """
    assert _run_node(script) == [
        ["dark", "dark", "Dark mode", "app.theme_dark"],
        ["light", "light", "Light mode", "app.theme_light"],
        ["", "", "Auto mode", "app.theme_auto"],
        ["dark", "dark", "Mode sombre", "app.theme_dark"],
        ["light", "light", "Mode clair", "app.theme_light"],
        ["", "", "Mode auto", "app.theme_auto"],
    ]
    styles = (UI / "styles.css").read_text(encoding="utf-8")
    assert ":root:not([data-theme]) .icon-theme {" in styles
    assert "\n.icon-theme { --icon:" in styles


def test_the_changes_reach_the_server_one_after_the_other_in_the_order_made() -> None:
    """Two quick clicks end on the second, however late the server answers."""
    run = _kept_run(
        json.dumps({}),
        'm.pageKeep("osxp.mapStreet", "1"); m.pageKeep("osxp.mapStreet", "0"); return null;',
        answer_ms=30,
    )
    assert [s[2]["values"]["osxp.mapStreet"] for s in run["sent"]] == ["1", "0"]
    assert run["answered"] == [1, 2]  # the second sent only once the first was answered


def test_what_the_foot_opens_stays_in_the_window() -> None:
    """Too tall, it scrolls in the room above the foot; too far to the right, it moves left."""
    if NODE is None:
        pytest.skip("node is not installed")
    said = _run_node("""
    const { bindFoot } = await import("./foot.js");
    const heard = {}, box = { right: 0, bottom: 0 }, list = {
      style: {}, getBoundingClientRect: () => box,
    };
    globalThis.window = { innerWidth: 500, addEventListener: (name, f) => { heard[name] = f; } };
    globalThis.document = {
      addEventListener: (name, f) => { heard[name] = f; }, querySelector: () => list,
    };
    bindFoot();
    const at = (right, bottom, name) => {
      Object.assign(box, { right, bottom });
      heard[name]();
      return [list.style.maxHeight, list.style.translate];
    };
    const said = { inside: at(400, 300, "toggle"), wide: at(620, 200, "resize") };
    globalThis.document.querySelector = () => null; // nothing open
    heard.toggle();
    process.stdout.write(JSON.stringify(said));
    """)
    assert said == {"inside": ["292px", "0px"], "wide": ["192px", "-128px"]}
    css = (UI / "styles.css").read_text(encoding="utf-8")
    assert ".status-item .popover { overflow: auto; }" in css


def test_a_wheel_s_event_says_how_far_to_zoom() -> None:
    """Fingers by the way they go, a mouse wheel's notch one level on every system, a pinch as wide
    as it is; never more than one level an event."""
    if NODE is None:
        pytest.skip("node is not installed")
    said = _run_node("""
    const { wheelLevels } = await import("./wheelzoom.js");
    const at = (mac, deltaY, wheelDeltaY = -3 * deltaY, more = {}) => {
      const ev = { deltaMode: 0, deltaY, wheelDeltaY, ctrlKey: false, ...more };
      return Number(wheelLevels(ev, mac).toFixed(3)) + 0;
    };
    const lines = { deltaMode: 1 }, pinch = { ctrlKey: true };
    process.stdout.write(JSON.stringify({
      fingers: [at(true, -18), at(true, 40), at(false, -18, 21), at(true, 0), at(true, -0.02)],
      macNotch: [at(true, -4.000244140625), at(true, 3.9996337890625), at(true, -28.0017)],
      notch: [at(false, -100, 120), at(false, 66.67, -120), at(false, -53, 120)],
      lines: [at(false, -3, 0, lines), at(true, 1, 0, lines)],
      pinch: [at(true, -50 * Math.LN2, 120, pinch), at(false, -50 * Math.LN2, 120, pinch)],
      most: [at(true, -5000), at(false, 500, -601)],
    }));
    """)
    assert said == {
        "fingers": [0.1, -0.222, 0.1, 0, 0],
        "macNotch": [1, -1, 1],
        "notch": [1, -1, 1],
        "lines": [1, -1],
        "pinch": [0.5, 0.5],
        "most": [1, -1],
    }


def test_the_wheel_s_zoom_goes_without_a_stop_and_holds_the_place_under_the_pointer() -> None:
    """One start and one end a gesture, whatever its levels, each frame closer; the place under the
    pointer stays there; a zoom the page sets meanwhile wins; turned off, it leaves the wheel."""
    if NODE is None:
        pytest.skip("node is not installed")
    said = _run_node("""
    const P = (x, y) => ({
      x, y, subtract: (o) => P(x - o.x, y - o.y), divideBy: (n) => P(x / n, y / n),
    });
    let frames = [], now = 0, heard = null;
    globalThis.requestAnimationFrame = (f) => frames.push(f);
    globalThis.cancelAnimationFrame = () => {};
    globalThis.performance = { now: () => now };
    const Handler = function (map) { this.map = map; };
    Handler.extend = (made) => { const C = function () {}; C.prototype = {
      ...made, enable() { this.addHooks(); return this; }, disable() { this.removeHooks(); },
    }; return C; };
    globalThis.window = { L: { Browser: { mac: true }, Handler, DomEvent: {
      on: (_el, _name, f) => { heard = f; }, off: () => { heard = null; }, stop() {} } } };
    const told = []; let zoom = 5, center = P(1, 1), between = null, zoomed = null;
    const map = {
      options: {}, scrollWheelZoom: { disable: () => told.push("leaflet's off") },
      getContainer: () => ({ classList: { toggle: (_name, on) => { between = on; } } }),
      on(names, f) { if (names === "zoom zoomend") zoomed = f; }, off() {}, _stop() {},
      getMinZoom: () => 2, getMaxZoom: () => 7, getZoom: () => zoom, getSize: () => P(800, 600),
      project: (p, z) => P(p.x * 2 ** z, p.y * 2 ** z),
      unproject: (p, z) => P(p.x / 2 ** z, p.y / 2 ** z),
      mouseEventToContainerPoint: () => P(700, 100),
      containerPointToLatLng: (p) =>
        P(center.x + (p.x - 400) / 2 ** zoom, center.y + (p.y - 300) / 2 ** zoom),
      _limitCenter: (c) => c,
      _moveStart: () => told.push("start"), _moveEnd: () => told.push("end"),
      _move: (c, z) => { center = c; zoom = z; zoomed(); },
    };
    const { bindWheelZoom } = await import("./wheelzoom.js");
    bindWheelZoom(map);
    const under = () => { const p = map.containerPointToLatLng(P(700, 100)); return [p.x, p.y]; };
    const roll = (deltaY) => heard({ deltaY, deltaMode: 0, ctrlKey: false });
    const run = (every) => {
      const seen = [];
      while (frames.length) { now += 16; frames.shift()(now); seen.push(zoom); every?.(); }
      return seen;
    };
    const before = under();
    let left = 20; roll(-18);
    const seen = run(() => { if (--left > 0) roll(-9); });
    const after = under(), first = [...told], halfway = between; told.length = 0;
    roll(-9000); roll(-9000); run(); const most = zoom, whole = between;
    roll(90); frames.shift()((now += 16)); zoom = 3; run(); const elsewhere = zoom;
    const kept = map._limitZoom(4.37);
    roll(90); map.scrollWheelZoom.disable();
    const off = Math.hypot(after[0] - before[0], after[1] - before[1]);
    const gone = heard === null, last = told.at(-1);
    process.stdout.write(JSON.stringify({
      first, seen, off, most, elsewhere, kept, gone, last, halfway, whole,
    }));
    """)
    assert said["first"] == ["leaflet's off", "start", "end"]
    seen = said["seen"]
    assert all(b > a for a, b in itertools.pairwise(seen))  # no frame without a move
    assert seen[-1] == pytest.approx(5 + 18 / 180 + 19 * 9 / 180)
    assert said["off"] < 1e-9
    assert (said["most"], said["elsewhere"], said["kept"]) == (7, 3, 4.37)
    assert said["gone"] and said["last"] == "end"
    assert (said["halfway"], said["whole"]) == (True, False)  # the images overlap between levels


def test_both_maps_zoom_with_the_same_wheel() -> None:
    live = UI.parent / "live" / "ui" / "basemap.js"
    assert "bindWheelZoom(m);" in (UI / "map.js").read_text(encoding="utf-8")
    assert "bindWheelZoom(map);" in live.read_text(encoding="utf-8")
