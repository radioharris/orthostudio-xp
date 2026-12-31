# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Endpoints of the API: status, providers,
settings, airports, validation, security guards, plan offline, library on a temporary home
and a copied ``Custom Scenery``. ``httpx.ASGITransport``: no server, no network, no Ortho4XP."""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path

import pytest
from tests.test_live_covered import dsf, put_dsf

import test_api_fakes as fakes
from orthostudio.api.app import API_LEVEL, MAX_BODY_BYTES, create_app
from orthostudio.api.jobs import JobManager
from orthostudio.clouds import opencv
from orthostudio.codemark import code_mark
from orthostudio.net.fetch import FetchRequest, FetchResult
from orthostudio.pipeline.build import BuildEnv
from test_api_fakes import FakeBuild, FakeIndex, client_for

anyio_backend = fakes.anyio_backend
home = fakes.home
xplane = fakes.xplane


@pytest.fixture
def app(home: Path):  # type: ignore[no-untyped-def]
    mgr = JobManager(jobs_dir=home / "jobs", build=FakeBuild(), env_factory=lambda specs: None)
    application = create_app(
        env_factory=BuildEnv.create,
        jobs=mgr,
        airports=FakeIndex(),
        settings_path=home / "config.toml",
    )
    yield application
    mgr.close()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("halves", "left_out"), [(True, []), (False, ["expert.clouds_half_processor"])]
)
async def test_the_status_names_the_settings_this_computer_cannot_follow(  # type: ignore[no-untyped-def]
    app, xplane: Path, monkeypatch: pytest.MonkeyPatch, halves: bool, left_out: list[str]
) -> None:
    """The clouds' half of the processor, left out where OpenCV takes no limit (the Mac)."""
    monkeypatch.setattr(opencv, "HALVES", halves)
    async with client_for(app) as c:
        assert (await c.get("/api/status")).json()["settings_not_here"] == left_out


@pytest.mark.anyio
async def test_status_providers_and_language(app, home: Path, xplane: Path) -> None:  # type: ignore[no-untyped-def]
    async with client_for(app) as c:
        r = await c.get("/api/status", headers={"Accept-Language": "fr-FR,fr;q=0.9"})
        assert r.status_code == 200, r.text
        doc = r.json()
        assert doc["version"] and doc["home"] == str(home) and doc["language"] == "fr"
        # the page writes what lies under it with "~", so no name of a user is in a picture
        assert doc["user_home"] == str(Path.home())
        xp_status = doc["xplane"]
        assert xp_status["path"] == str(xplane) and xp_status["detected"] is True
        # the other X-Plane 12 of the machine, for the page to name them
        assert xp_status["running"] is False and isinstance(xp_status["others"], list)
        assert doc["library_count"] == 0
        # the sizes are measured apart (GET /api/sizes): on Windows they held the status up
        assert "store_bytes" not in doc and "chunks_bytes" not in doc
        sizes = (await c.get("/api/sizes")).json()
        assert sizes == {"store_bytes": 0, "shared_bytes": 0, "chunks_bytes": 0}
        names = {c["name"] for c in doc["doctor"]}
        assert {"python", "encoder", "xplane", "disk"} <= names
        assert doc["active_job"] is None
        assert doc["api_level"] == API_LEVEL  # the page asks for a restart below its own level
        from orthostudio.api.serve import package_root

        # which installation serves, and the code it started with: another one launched, or this
        # one after its files changed, takes its place (serve.take_over)
        engine = {"root": str(package_root()), "pid": os.getpid(), "code": code_mark()}
        assert doc["engine"] == engine
        r = await c.get("/api/status")
        assert r.json()["language"] == "en"
        r = await c.get("/api/providers")
        rows = {p["code"]: p for p in r.json()}
        assert rows["BI"]["max_zl"] == 19 and rows["BI"]["alive"] is None
        assert "attribution" in rows["BI"] and "terms_url" in rows["BI"]


@pytest.mark.anyio
async def test_a_first_run_keeps_x_planes_overlays_with_x_world(  # type: ignore[no-untyped-def]
    app, home: Path, xplane: Path
) -> None:
    """A first run with simHeaven X-World installed keeps the default answer, X-Plane's roads,
    forests and buildings, and writes no settings file."""
    (xplane / "Custom Scenery" / "simHeaven_X-WORLD-Pro_Europe-09-scenery").mkdir()
    async with client_for(app) as c:
        doc = (await c.get("/api/settings")).json()
    assert doc["essential"]["overlays"] == "xplane"
    assert not (home / "config.toml").is_file()


@pytest.mark.anyio
async def test_settings_round_trip_and_schema(app, home: Path, xplane: Path) -> None:  # type: ignore[no-untyped-def]
    async with client_for(app) as c:
        r = await c.get("/api/settings")
        s = r.json()
        assert s["essential"]["provider"] == "BI" and s["essential"]["zoom_level"] == 16
        s["essential"]["zoom_level"] = 17
        s["essential"]["xplane_dir"] = str(xplane)
        r = await c.put("/api/settings", json=s)
        assert r.status_code == 200, r.text
        assert r.json()["essential"]["zoom_level"] == 17
        assert (home / "config.toml").is_file()
        r = await c.get("/api/settings")
        assert r.json()["essential"]["zoom_level"] == 17
        r = await c.put("/api/settings", json=s)  # second save keeps a .bak
        assert (home / "config.toml.bak").is_file()
        s["essential"]["zoom_level"] = 99
        r = await c.put("/api/settings", json=s)
        assert r.status_code == 422 and r.json()["error"]["code"].startswith("CFG_")
        s["essential"]["zoom_level"] = 16
        s["essential"]["xplane_dir"] = str(home / "not-xplane")
        r = await c.put("/api/settings", json=s)
        err = r.json()["error"]
        assert r.status_code == 422 and err["code"] == "XP_DIR_NOT_FOUND"
        assert err["action"] == "settings" and err["context"]["why"] == "missing"
        # a folder that exists says what it lacks (a user asked how X-Plane is recognised)
        (home / "not-xplane" / "Resources").mkdir(parents=True)
        err = (await c.put("/api/settings", json=s)).json()["error"]
        assert err["context"] == {"path": str((home / "not-xplane").resolve()), "why": "not_xplane",
                                  "lacks": "Custom Scenery"}  # fmt: skip
        assert err["message"].endswith("it holds no Custom Scenery.")
        # a folder saved before is not checked again: its disk may only be unplugged
        s["essential"]["xplane_dir"] = str(xplane)
        assert (await c.put("/api/settings", json=s)).status_code == 200
        shutil.rmtree(xplane / "Resources")
        s["essential"]["zoom_level"] = 17
        r = await c.put("/api/settings", json=s)
        assert r.status_code == 200 and r.json()["essential"]["zoom_level"] == 17
        r = await c.get("/api/settings/schema")
        schema = r.json()
        assert "properties" in schema and "essential" in str(schema)


@pytest.mark.anyio
async def test_airports_with_a_fake_index(app) -> None:  # type: ignore[no-untyped-def]
    async with client_for(app) as c:
        r = await c.get("/api/airports", params={"q": "lfm"})
        assert [a["icao"] for a in r.json()] == ["LFML", "LFMN"]
        r = await c.get("/api/airports", params={"q": "nice", "limit": 1})
        assert r.json()[0]["name"].startswith("Nice") and r.json()[0]["lat"] == 43.6584
        assert (await c.get("/api/airports", params={"q": ""})).json() == []
        r = await c.get("/api/airports/lfml")
        assert r.status_code == 200 and r.json()["icao"] == "LFML"
        r = await c.get("/api/airports/ZZZZ")
        assert r.status_code == 404 and r.json()["error"]["code"] == "CFG_LATLON_INVALID"


@pytest.mark.anyio
async def test_airports_without_an_index(home: Path) -> None:
    mgr = JobManager(jobs_dir=home / "jobs", build=FakeBuild(), env_factory=None)
    app = create_app(env_factory=None, jobs=mgr, airports=None, settings_path=home / "c.toml")
    async with client_for(app) as c:
        r = await c.get("/api/airports", params={"q": "LFML"})
        # no X-Plane on this home: the real index cannot be built (422) or is absent (503)
        assert r.status_code in (422, 503)
        assert r.json()["error"]["code"] in ("XP_DIR_NOT_FOUND", "SYS_RESOURCE_MISSING")
    mgr.close()


@pytest.mark.anyio
async def test_validation_errors_carry_codes(app, xplane: Path) -> None:  # type: ignore[no-untyped-def]
    async with client_for(app) as c:
        r = await c.post("/api/plan", json={"tiles": ["+430+005"], "zoom_level": 14})
        assert r.status_code == 422, r.text
        err = r.json()["error"]
        assert err["code"] == "CFG_LATLON_INVALID" and err["remedy"] and err["action"] == "settings"
        r = await c.post(
            "/api/plan", json={"tiles": ["+43+005"], "zoom_level": 14, "provider": "NOPE"}
        )
        assert r.status_code == 422 and r.json()["error"]["code"] == "CFG_PROVIDER_UNKNOWN"
        r = await c.post("/api/plan", json={"tiles": ["+43+005"], "zoom_level": 14, "bogus": 1})
        assert r.status_code == 422 and r.json()["error"]["code"] == "CFG_VALUE_INVALID"
        r = await c.post("/api/plan", json={"tiles": ["+43+005"], "zoom_level": 25})
        assert r.status_code == 422 and r.json()["error"]["code"] == "CFG_VALUE_INVALID"
        r = await c.post("/api/plan", json={"zoom_level": 14})
        assert r.status_code == 422 and r.json()["error"]["code"] == "CFG_LATLON_INVALID"
        r = await c.post(
            "/api/plan",
            json={"tiles": ["+43+005"], "zoom_level": 14, "overrides": {"nope": 1}},
        )
        assert r.status_code == 422 and r.json()["error"]["code"] == "CFG_VALUE_INVALID"
        r = await c.post(
            "/api/plan", json={"tiles": ["+43+005"], "zoom_level": 14, "xplane_dir": "/nowhere"}
        )
        assert r.status_code == 422 and r.json()["error"]["code"] == "XP_DIR_NOT_FOUND"
        r = await c.post("/api/jobs", json={"tiles": ["+43+005"], "zoom_level": 14, "install": True,
                                            "xplane_dir": str(xplane)})  # fmt: skip
        assert r.status_code == 201  # install with a valid X-Plane folder is accepted


def _no_xplane_on_this_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    from orthostudio.pipeline import build

    monkeypatch.delenv("OSXP_XPLANE_DIR", raising=False)
    monkeypatch.setattr("orthostudio.install.xplane.detect_xplane", lambda: None)
    monkeypatch.setattr(build, "detect_xplane", lambda: None)


def _bare_xplane(root: Path) -> Path:
    """An X-Plane 12 folder without its Global Scenery."""
    (root / "Resources").mkdir(parents=True)
    (root / "Custom Scenery").mkdir()
    return root


@pytest.mark.anyio
async def test_a_plan_without_x_plane_says_what_is_missing(
    app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    """A user on a Windows virtual machine, X-Plane on the Mac around it, read "Global Scenery is
    not installed in <not detected>": no X-Plane folder is XP_DIR_NOT_FOUND in plain words, a
    saved folder gone is named, a folder without its Global Scenery is
    XP_GLOBAL_SCENERY_NOT_FOUND."""
    _no_xplane_on_this_machine(monkeypatch)
    body = {"tiles": ["+43+005"], "zoom_level": 14}
    async with client_for(app) as c:
        for path, extra in (("/api/plan", {}), ("/api/jobs", {"install": False}),
                            ("/api/jobs", {"install": True})):  # fmt: skip
            r = await c.post(path, json={**body, **extra})
            assert r.status_code == 422, r.text
            err = r.json()["error"]
            assert err["code"] == "XP_DIR_NOT_FOUND" and err["action"] == "settings", err
            assert err["message"] == (
                "X-Plane 12 was not found on this computer. OrthoStudio XP takes the relief, "
                "roads, forests and buildings from it, and adds the tiles to it."
            )
            assert err["remedy"] == "Choose the X-Plane 12 folder in Settings."

        xp = _bare_xplane(tmp_path / "X-Plane 12")
        s = (await c.get("/api/settings")).json()
        s["essential"]["xplane_dir"] = str(xp)
        assert (await c.put("/api/settings", json=s)).status_code == 200
        r = await c.post("/api/plan", json=body)
        err = r.json()["error"]
        assert r.status_code == 422 and err["code"] == "XP_GLOBAL_SCENERY_NOT_FOUND", err
        assert err["context"]["path"] == str(xp.resolve()) and err["action"] == "settings"
        assert "<not detected>" not in err["message"] + err["remedy"]

        xp.rename(tmp_path / "unplugged")
        r = await c.post("/api/plan", json=body)
        err = r.json()["error"]
        assert r.status_code == 422 and err["code"] == "XP_DIR_NOT_FOUND"
        assert err["message"].startswith(
            f"The X-Plane 12 folder saved in Settings, {xp.resolve()}, was not found."
        )


@pytest.mark.anyio
async def test_the_airport_search_tries_again_once_x_plane_is_chosen(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without X-Plane the airport index cannot be built; it was never tried again, so the ICAO
    search stayed unavailable after the user chose the X-Plane folder in Settings."""
    import orthostudio.api.app as app_module
    from orthostudio.errors import OsxpError

    _no_xplane_on_this_machine(monkeypatch)
    monkeypatch.delenv("OSXP_API_NO_AIRPORTS", raising=False)
    calls: list[Path | None] = []

    def index(xplane_dir: Path | None) -> FakeIndex:
        calls.append(xplane_dir)
        if xplane_dir is None:
            raise OsxpError("XP_DIR_NOT_FOUND", context={"path": "(none)"})
        return FakeIndex()

    monkeypatch.setattr(app_module, "default_airport_index", index)
    mgr = JobManager(jobs_dir=home / "jobs", build=FakeBuild(), env_factory=None)
    app = create_app(env_factory=None, jobs=mgr, airports=None, settings_path=home / "c.toml")
    try:
        async with client_for(app) as c:
            assert (await c.get("/api/airports", params={"q": "LFML"})).status_code == 422
            assert (await c.get("/api/airports", params={"q": "LFML"})).status_code == 503
            s = (await c.get("/api/settings")).json()
            s["essential"]["zoom_level"] = 17  # another answer: nothing to try again
            assert (await c.put("/api/settings", json=s)).status_code == 200
            assert (await c.get("/api/airports", params={"q": "LFML"})).status_code == 503
            assert calls == [None]

            xp = _bare_xplane(tmp_path / "X-Plane 12")
            s["essential"]["xplane_dir"] = str(xp)
            assert (await c.put("/api/settings", json=s)).status_code == 200
            r = await c.get("/api/airports", params={"q": "LFML"})
            assert r.status_code == 200 and [a["icao"] for a in r.json()] == ["LFML"]
            assert calls == [None, xp.resolve()]
    finally:
        mgr.close()


@pytest.mark.anyio
async def test_security_guards(app) -> None:  # type: ignore[no-untyped-def]
    async with client_for(app) as c:
        r = await c.get("/api/status", headers={"Host": "evil.example"})
        assert r.status_code == 400 and r.json()["error"]["code"] == "SYS_FORBIDDEN_HOST"
        r = await c.get("/api/providers", headers={"Host": "localhost:8641"})
        assert r.status_code == 200
        big = b'{"tiles": ["' + b"x" * (MAX_BODY_BYTES + 1) + b'"]}'
        r = await c.post("/api/plan", content=big, headers={"content-type": "application/json"})
        assert r.status_code == 413
        many = [f"+{lat:02d}+{lon:03d}" for lat in range(10, 80) for lon in range(5, 13)][:501]
        r = await c.post("/api/plan", json={"tiles": many})
        assert r.status_code == 422  # more than MAX_TILES, 500
        r = await c.get("/")
        assert r.status_code == 503 and r.json()["error"]["code"] == "SYS_RESOURCE_MISSING"
        assert "access-control-allow-origin" not in r.headers


@pytest.mark.anyio
async def test_other_websites_cannot_use_the_api(home: Path, tmp_path: Path) -> None:
    """Review finding: ``<img src="http://127.0.0.1:8641/api/map/BI/19/...">`` on any website made
    OrthoStudio XP fetch map tiles, the guard checking ``Host`` only. A browser says where a request
    comes from (``Sec-Fetch-Site``); a client that does not say (curl, the CLI) is not refused."""
    fetched: list[str] = []

    async def upstream(request: FetchRequest) -> FetchResult:
        fetched.append(request.url)
        return FetchResult(request.key, 404, b"", {}, 0.0, 1, False, None)  # no imagery: 204

    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<!doctype html>")
    (ui / "app.js").write_text("// page")
    mgr = JobManager(jobs_dir=home / "jobs", build=FakeBuild(), env_factory=None)
    app = create_app(env_factory=None, jobs=mgr, ui_dir=ui, settings_path=home / "config.toml",
                     map_fetch=upstream)  # fmt: skip
    zones = {"format": "osxp-zones-1", "zones": []}
    try:
        async with client_for(app) as c:
            for site in ("cross-site", "same-site", ""):
                refused = [
                    await c.get("/api/map/BI/3/4/2", headers={"Sec-Fetch-Site": site}),
                    await c.get("/api/zones", headers={"Sec-Fetch-Site": site}),
                    await c.put("/api/zones", json=zones, headers={"Sec-Fetch-Site": site}),
                    await c.post("/api/plan", json={"tiles": ["+43+005"]},
                                 headers={"Sec-Fetch-Site": site}),
                ]  # fmt: skip
                for r in refused:
                    assert r.status_code == 403, (site, r.request.url, r.text)
                    err = r.json()["error"]
                    assert err["code"] == "SYS_FORBIDDEN_ORIGIN" and err["remedy"], err
            assert fetched == [] and not (home / "zones.json").exists()
            # the page itself is not the API: a link from another website still opens it
            assert (await c.get("/", headers={"Sec-Fetch-Site": "cross-site"})).status_code == 200
            r = await c.get("/static/app.js", headers={"Sec-Fetch-Site": "cross-site"})
            assert r.status_code == 200
            # the page (same-origin), a typed URL (none) and a client without the header
            for y, headers in enumerate(
                ({"Sec-Fetch-Site": "same-origin"}, {"Sec-Fetch-Site": "none"}, {})
            ):
                r = await c.get(f"/api/map/BI/3/4/{y}", headers=headers)
                assert r.status_code == 204, (headers, r.text)
                assert (await c.get("/api/zones", headers=headers)).status_code == 200
            assert len(fetched) == 3
            r = await c.put("/api/zones", json=zones, headers={"Sec-Fetch-Site": "same-origin"})
            assert r.status_code == 200, r.text
    finally:
        mgr.close()


@pytest.mark.anyio
async def test_plan_offline_two_lines(app, home: Path, xplane: Path) -> None:  # type: ignore[no-untyped-def]
    async with client_for(app) as c:
        body = {"tiles": ["+43+005"], "provider": "BI", "zoom_level": 14,
                "overrides": {"masks_width": "200"}}  # fmt: skip
        r = await c.post("/api/plan", json=body)
        assert r.status_code == 200, r.text
        doc = r.json()
        net, comp, disk = doc["network"], doc["compute"], doc["disk"]
        assert net["probed"] is False and net["mbps_measured"] is None
        assert net["requests"] > 0 and net["mb"] > 0 and net["req_per_s"] == 400.0
        assert net["seconds_high"] == pytest.approx(net["seconds_low"] * 1.5, abs=0.11)
        assert comp["textures"] > 0 and comp["seconds"] > 0 and comp["workers"] >= 1
        assert comp["cached"] == 0  # images taken as they are: none, nothing built yet
        assert disk["free_gb"] > 0 and disk["dds_gb"] > 0 and isinstance(disk["ok"], bool)
        (tile,) = doc["tiles"]
        assert tile["tile"] == "+43+005" and tile["zl"] == 14 and not tile["textures"]["exact"]
        assert tile["textures"]["prepare"] == tile["textures"]["total"] == comp["textures"]
        assert doc["specs"] == [{"tile": "+43+005", "provider": "BI", "zl": 14}]
        assert doc["estimate"]["probe"] is None and isinstance(doc["warnings"], list)
        # an airport area through the fake index
        r = await c.post(
            "/api/plan", json={"airport": {"icao": "LFML", "radius_km": 0}, "zoom_level": 14}
        )
        assert r.status_code == 200 and r.json()["specs"][0]["tile"] == "+43+005"
        r = await c.post("/api/plan", json={"airport": {"icao": "ZZZZ"}, "zoom_level": 14})
        assert r.status_code == 422 and r.json()["error"]["code"] == "CFG_LATLON_INVALID"


@pytest.mark.anyio
async def test_a_plan_says_clouds_may_come_back(app, home: Path, xplane: Path) -> None:  # type: ignore[no-untyped-def]
    """The Plan said nothing, and the clouds a user had replaced came back as photographed after a
    build with other colours (a campaign, 2026-11-07): a tile whose list lays clouds again and
    whose images the build makes another way, or not known before it runs, is said."""
    from orthostudio.clouds import cloudlist
    from orthostudio.home import default_tiles_root
    from orthostudio.model import TileRef, pack_dir_name
    from orthostudio.pipeline.pack import ArtefactEntry, PackManifest, write_manifest

    tile = TileRef.parse("+43+005")
    pack = default_tiles_root() / pack_dir_name(tile)
    pack.mkdir(parents=True)
    files = {"dsf": tile.dsf_relpath.as_posix(), "dsf_size": 0, "textures": 1, "terrain": 0}
    entries = {"textures": ArtefactEntry("built-before", "d", "r@1")}
    write_manifest(pack, tile, PackManifest(tile.name, "BI", 14, entries, files))

    async def warned() -> list[dict]:
        r = await c.post("/api/plan", json={"tiles": [tile.name], "zoom_level": 14})
        assert r.status_code == 200, r.text
        return [w for w in r.json()["warnings"] if isinstance(w, dict)]

    async with client_for(app) as c:
        assert await warned() == []  # no clouds replaced: nothing to say
        name = "5952_8384_BI14"
        with cloudlist.update(tile) as cl:
            cl.laid = [
                {
                    "id": "c1",
                    "source": "EOX",
                    "match": [[1, 1, 1], [0, 0, 0]],
                    "rings": [[43.4, 5.1, 43.4, 5.2, 43.5, 5.2, 43.4, 5.1]],
                    "parts": {name: [14, "p" * 64]},
                    "plain": {name: "q" * 40},
                }
            ]
        said = await warned()
    assert said == [{"code": "CLOUD_PUT_BACK", "severity": "info", "context": {"tiles": "+43+005"}}]


@pytest.mark.anyio
async def test_a_square_of_open_sea_is_left_out_and_said(app, home: Path, xplane: Path) -> None:  # type: ignore[no-untyped-def]
    """A user picked +33+012 off Libya's coast: open sea, which X-Plane has no scenery for, and
    the Plan told him to install a region X-Plane does not have (2026-10-23). A square with no
    land on the map of the world and no X-Plane file is left out of the plan and of the build,
    said as an info line; open sea alone is refused with the same words. A square of land
    without its file still stops the build, as before: its region is to install."""
    sea, land = "+42+005", "+43+005"  # the Gulf of Lion, Marseille (the fake X-Plane has it)
    async with client_for(app) as c:
        r = await c.post("/api/plan", json={"tiles": [land, sea], "zoom_level": 14})
        assert r.status_code == 200, r.text
        doc = r.json()
        assert doc["specs"] == [{"tile": land, "provider": "BI", "zl": 14}]
        (said,) = [w for w in doc["warnings"] if isinstance(w, dict)]
        assert said == {"code": "SYS_TILES_OPEN_SEA", "severity": "info", "context": {"tiles": sea}}
        for route in ("/api/plan", "/api/jobs"):
            r = await c.post(route, json={"tiles": [sea], "zoom_level": 14})
            assert r.status_code == 422, (route, r.text)
            err = r.json()["error"]
            assert err["code"] == "SYS_TILES_OPEN_SEA" and err["context"]["tiles"] == sea
        r = await c.post("/api/plan", json={"tiles": ["+44+005"], "zoom_level": 14})
        assert r.json()["error"]["code"] != "SYS_TILES_OPEN_SEA"  # land: its region is missing


def _ortho4xp_folder(root: Path) -> Path:
    ortho4xp_dir = root / "Ortho4XP"
    (ortho4xp_dir / "Ortho4XP.py").parent.mkdir(parents=True)
    (ortho4xp_dir / "Ortho4XP.py").write_text("# Ortho4XP\n")
    pack = ortho4xp_dir / "Tiles" / "zOrtho4XP_+43+005"
    dsf = pack / "Earth nav data" / "+40+000" / "+43+005.dsf"
    dsf.parent.mkdir(parents=True)
    dsf.write_bytes(b"XPLNEDSF")
    (pack / "Ortho4XP_+43+005.cfg").write_text("default_website=BI\ndefault_zl=16\n")
    return ortho4xp_dir


@pytest.mark.anyio
async def test_a_folder_of_ortho4xp_tiles_is_imported_without_ortho4xp(
    app, home: Path, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    """Tiles kept away from Ortho4XP's folder, on another disk, came back SYS_WORKING_DIR_INVALID
    "is not an Ortho4XP installation" (a user's M:\\XPTilesZL14, 2026-09-22)."""
    tiles = _ortho4xp_folder(tmp_path) / "Tiles"  # holds zOrtho4XP_+43+005, no Ortho4XP.py
    async with client_for(app) as c:
        r = await c.post("/api/library/import-ortho4xp", json={"folder": str(tiles)})
        assert r.status_code == 200, r.text
        (row,) = r.json()["entries"]
        assert row["tile"] == "+43+005" and row["built_by"] == "ortho4xp"
        empty = tmp_path / "empty"
        empty.mkdir()
        r = await c.post("/api/library/import-ortho4xp", json={"folder": str(empty)})
        assert r.status_code == 422 and r.json()["error"]["code"] == "SYS_WORKING_DIR_INVALID"
        assert "holds neither Ortho4XP nor any scenery pack" in r.json()["error"]["message"]


@pytest.mark.anyio
async def test_the_tiles_x_plane_takes_from_the_users_own_scenery(  # type: ignore[no-untyped-def]
    app, xplane: Path
) -> None:
    """The Plan's map frames them wherever Live's own line is. None without a list of packs."""
    async with client_for(app) as c:
        assert (await c.get("/api/xplane/ground")).json() == []
        packs = xplane / "Custom Scenery"
        for pack, square in (("Photo Lyon", (45, 4)), ("zOrtho4XP_+45+005", (45, 5))):
            put_dsf(packs / pack, square, dsf({"sim/west": str(square[1])}))
        put_dsf(packs / "LFLL Lyon", (45, 5), dsf({"sim/overlay": "1"}))
        (packs / "scenery_packs.ini").write_text(
            "I\n1000 Version\nSCENERY\n\n"
            "SCENERY_PACK Custom Scenery/z_osxp_live/\n"
            "SCENERY_PACK Custom Scenery/LFLL Lyon/\n"
            "SCENERY_PACK Custom Scenery/Photo Lyon/\n"
            "SCENERY_PACK Custom Scenery/zOrtho4XP_+45+005/\n"
        )
        assert (await c.get("/api/xplane/ground")).json() == [
            {"tile": "+45+004", "pack": "Photo Lyon", "kind": "other"},
            {"tile": "+45+005", "pack": "zOrtho4XP_+45+005", "kind": "ortho4xp"},
        ]


@pytest.mark.anyio
async def test_library_import_install_uninstall(
    app, home: Path, xplane: Path, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    ortho4xp_dir = _ortho4xp_folder(tmp_path)
    cs = xplane / "Custom Scenery"
    real = Path.home() / "X-Plane 12" / "Custom Scenery" / "zOrtho4XP_+43+005"
    real_before = os.readlink(real) if real.is_symlink() else None  # the user may fly it
    async with client_for(app) as c:
        assert (await c.get("/api/library")).json() == []
        nope = {"folder": str(tmp_path / "nope")}
        r = await c.post("/api/library/import-ortho4xp", json=nope)
        assert r.status_code == 422 and r.json()["error"]["code"] == "SYS_WORKING_DIR_INVALID"
        r = await c.post("/api/library/import-ortho4xp", json={"folder": str(ortho4xp_dir)})
        assert r.status_code == 200, r.text
        (row,) = r.json()["entries"]
        assert row["tile"] == "+43+005" and row["built_by"] == "ortho4xp" and row["zl"] == 16
        # and where it looked, for a page to say when it found nothing: Ortho4XP's Tiles, and the
        # folder itself, where tiles of OrthoStudio XP moved by hand are looked for too
        assert r.json()["searched"] == [
            str(ortho4xp_dir.resolve() / "Tiles"),
            str(ortho4xp_dir.resolve()),
        ]
        r = await c.get("/api/library")
        (row,) = r.json()
        assert row["name"] == "zOrtho4XP_+43+005" and row["installed"] is False
        assert (await c.get("/api/status")).json()["library_count"] == 1
        r = await c.post("/api/library/+43+005/install", json={"xplane_dir": str(xplane)})
        assert r.status_code == 200, r.text
        target = cs / "zOrtho4XP_+43+005"
        assert target.is_symlink() and (target / "Earth nav data").is_dir()
        ini = (cs / "scenery_packs.ini").read_text()
        assert "SCENERY_PACK Custom Scenery/zOrtho4XP_+43+005/" in ini
        assert ini.index("zOrtho4XP_+43+005") < ini.index("z_autoortho")
        assert (cs / "scenery_packs.ini.bak").is_file()
        r = await c.get("/api/library")
        assert r.json()[0]["installed"] is True
        r = await c.post(
            "/api/library/zOrtho4XP_+43+005/uninstall", json={"xplane_dir": str(xplane)}
        )
        assert r.status_code == 200 and r.json()["removed"] is True
        assert not target.exists() and not target.is_symlink()
        assert "zOrtho4XP_+43+005" not in (cs / "scenery_packs.ini").read_text()
        r = await c.post("/api/library/+44+005/install", json={"xplane_dir": str(xplane)})
        assert r.status_code == 422 and r.json()["error"]["code"] == "SYS_WORKING_DIR_INVALID"
        r = await c.post("/api/library/what/install")
        assert r.status_code == 422 and r.json()["error"]["code"] == "CFG_LATLON_INVALID"
    # the real X-Plane folder of this machine was never touched: everything happened in tmp
    assert (os.readlink(real) if real.is_symlink() else None) == real_before


def _files(root: Path) -> dict[str, bytes | None]:
    """Every file and folder under ``root``, with the bytes of the files."""
    return {
        p.relative_to(root).as_posix(): (p.read_bytes() if p.is_file() else None)
        for p in sorted(root.rglob("*"))
    }


@pytest.mark.anyio
async def test_library_forget_takes_an_imported_tile_off_the_list_and_nothing_else(
    app, home: Path, xplane: Path, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    """A user who imported his Ortho4XP tiles had no way back (2026-09-21): Remove from the list
    forgets the rows of the import, and every file stays where Ortho4XP put it. Refused while
    X-Plane shows the tile, and for a tile OrthoStudio XP built, whose way out is Delete."""
    from orthostudio.install import Library, default_library_path
    from orthostudio.model import TileRef

    ortho4xp_dir = _ortho4xp_folder(tmp_path)
    overlay = ortho4xp_dir / "yOrtho4XP_Overlays" / "Earth nav data" / "+40+000" / "+43+005.dsf"
    overlay.parent.mkdir(parents=True)
    overlay.write_bytes(b"XPLNEDSF overlay")
    imported = ortho4xp_dir / "Tiles" / "zOrtho4XP_+43+005"
    osxp_pack = _osxp_pack(home, "+43+005")  # the same tile, built
    with Library(default_library_path()) as lib:
        lib.register(TileRef(43, 5), "BI", 16, osxp_pack, "osxp", {})
    files = _files(ortho4xp_dir)
    rows = lambda doc: sorted((r["kind"], r["built_by"]) for r in doc)  # noqa: E731
    async with client_for(app) as c:
        r = await c.post("/api/library/import-ortho4xp", json={"folder": str(ortho4xp_dir)})
        assert r.status_code == 200, r.text
        listed = rows((await c.get("/api/library")).json())
        assert listed == [("ortho", "ortho4xp"), ("ortho", "osxp"), ("overlay", "ortho4xp")]
        one = {"path": str(imported)}
        assert (await c.post("/api/library/zOrtho4XP_+43+005/install", json=one)).is_success

        # in X-Plane: taken off the list, the Library could no longer take it out
        r = await c.post("/api/library/zOrtho4XP_+43+005/forget", json=one)
        assert r.status_code == 409 and r.json()["error"]["code"] == "SYS_PACK_IN_XPLANE"
        assert r.json()["error"]["remedy"]
        assert rows((await c.get("/api/library")).json()) == listed
        assert (await c.post("/api/library/zOrtho4XP_+43+005/uninstall", json=one)).is_success

        # a tile OrthoStudio XP built goes with Delete
        r = await c.post("/api/library/+43+005/forget", json={"path": str(osxp_pack)})
        assert r.status_code == 409 and r.json()["error"]["code"] == "SYS_PACK_NOT_IMPORTED"
        assert osxp_pack.is_dir()

        r = await c.post("/api/library/zOrtho4XP_+43+005/forget", json=one)
        assert r.status_code == 200, r.text
        assert r.json() == {"tile": "+43+005", "forgotten": 2, "path": str(imported)}
        assert rows((await c.get("/api/library")).json()) == [("ortho", "osxp")]
        r = await c.post("/api/library/zOrtho4XP_+43+005/forget", json=one)
        assert r.status_code == 422 and r.json()["error"]["code"] == "SYS_WORKING_DIR_INVALID"

        # nothing on the disk changed, and importing the folder again lists the tile again
        assert _files(ortho4xp_dir) == files and osxp_pack.is_dir()
        r = await c.post("/api/library/import-ortho4xp", json={"folder": str(ortho4xp_dir)})
        assert rows((await c.get("/api/library")).json()) == listed


@pytest.mark.anyio
async def test_library_forget_keeps_the_overlay_of_a_tile_imported_twice(
    app, home: Path, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    """The same tile imported from two Ortho4XP folders: the overlay rows go with the last pack."""
    first = _ortho4xp_folder(tmp_path / "a")
    second = _ortho4xp_folder(tmp_path / "b")
    for folder in (first, second):
        dsf = folder / "yOrtho4XP_Overlays" / "Earth nav data" / "+40+000" / "+43+005.dsf"
        dsf.parent.mkdir(parents=True)
        dsf.write_bytes(b"XPLNEDSF overlay")
    async with client_for(app) as c:
        for folder in (first, second):
            r = await c.post("/api/library/import-ortho4xp", json={"folder": str(folder)})
            assert r.status_code == 200, r.text
        pack = str(first / "Tiles" / "zOrtho4XP_+43+005")
        r = await c.post("/api/library/zOrtho4XP_+43+005/forget", json={"path": pack})
        assert r.status_code == 200 and r.json()["forgotten"] == 1
        left = [(e["kind"], e["path"]) for e in (await c.get("/api/library")).json()]
        assert sorted(left) == [
            ("ortho", str(second / "Tiles" / "zOrtho4XP_+43+005")),
            ("overlay", str(first / "yOrtho4XP_Overlays")),
            ("overlay", str(second / "yOrtho4XP_Overlays")),
        ]
        pack = str(second / "Tiles" / "zOrtho4XP_+43+005")
        r = await c.post("/api/library/zOrtho4XP_+43+005/forget", json={"path": pack})
        assert r.status_code == 200 and r.json()["forgotten"] == 3
        assert (await c.get("/api/library")).json() == []


@pytest.mark.anyio
async def test_the_page_can_ask_which_tiles_have_patches(app, home: Path, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """``GET /api/patches``: the saved folder of patches (else ``$OSXP_HOME/patches``), or the one
    Settings shows before it is saved (``dir``, empty for the default). A user took "Patches:
    none" in a report for his patch not being found, when it was for another square
    (2026-09-21): the Plan and Settings now name them before anything is built."""
    sbcf = home / "patches" / "-20-050" / "-20-044" / "SBCF.patch.osm"
    sbcf.parent.mkdir(parents=True)
    sbcf.write_text("<osm/>", encoding="utf-8")
    mine = tmp_path / "mine" / "+46+006" / "a.patch.osm"
    mine.parent.mkdir(parents=True)
    mine.write_text("<osm/>", encoding="utf-8")
    async with client_for(app) as c:
        r = await c.get("/api/patches")
        assert r.status_code == 200, r.text
        assert r.json() == {"dir": str(home / "patches"), "exists": True,
                            "tiles": {"-20-044": ["SBCF.patch.osm"]}}  # fmt: skip
        # the folder Settings shows, not saved yet; empty is the default folder
        r = await c.get("/api/patches", params={"dir": str(tmp_path / "mine")})
        assert r.json()["tiles"] == {"+46+006": ["a.patch.osm"]}
        default = (await c.get("/api/patches", params={"dir": ""})).json()
        assert default["dir"] == str(home / "patches")
        r = await c.get("/api/patches", params={"dir": str(tmp_path / "nowhere")})
        assert r.json() == {"dir": str(tmp_path / "nowhere"), "exists": False, "tiles": {}}
        # once saved, the setting is the folder asked about
        doc = (await c.get("/api/settings")).json()
        doc["expert"]["patches_dir"] = str(tmp_path / "mine")
        assert (await c.put("/api/settings", json=doc)).status_code == 200
        assert (await c.get("/api/patches")).json()["tiles"] == {"+46+006": ["a.patch.osm"]}


# -- delete, sizes, counts ---------------------------------------------------------------------


def _osxp_pack(home: Path, tile: str, out: Path | None = None) -> Path:
    """A pack of ``tile`` as ``osxp build`` writes it in ``out`` (the home's output folder by
    default), with its overlay DSF in the overlay pack beside it (no store behind it:
    ``test_delete.py`` has one)."""
    from orthostudio.model import TileRef
    from orthostudio.pipeline.pack import OVERLAY_PACK, PackManifest, write_pack

    t = TileRef.parse(tile)
    out = out or home / "tiles"
    src = home.parent / "src" / out.name / tile
    (src / "dsf" / "terrain").mkdir(parents=True)
    (src / "dsf" / f"{tile}.dsf").write_bytes(b"XPLNEDSF" + b"\0" * 100)
    (src / "dsf" / "terrain" / "a.ter").write_text("A\n800\nTERRAIN\n")
    (src / "tex" / "textures").mkdir(parents=True)
    (src / "tex" / "textures" / "a.dds").write_bytes(b"DDS " + b"\1" * 64)
    (src / "overlay.dsf").write_bytes(b"XPLNEDSF overlay")
    files = write_pack(out, t, dsf_dir=src / "dsf", textures_dir=src / "tex",
                       overlay_file=src / "overlay.dsf")  # fmt: skip
    listed = {
        "dsf": t.dsf_relpath.as_posix(),
        "dsf_size": 108,
        "textures": 1,
        "terrain": 1,
        "overlay": f"../{OVERLAY_PACK}/{t.dsf_relpath.as_posix()}",
        "cfg": "",
    }
    manifest = PackManifest(tile, "BI", 16, {}, listed)
    (files.pack_dir / "orthostudio.toml").write_text(manifest.to_toml())
    return files.pack_dir


@pytest.mark.anyio
async def test_library_delete_an_installed_tile(app, home: Path, xplane: Path) -> None:  # type: ignore[no-untyped-def]
    from orthostudio.clean import disk_bytes
    from orthostudio.install import default_library_path
    from orthostudio.model import TileRef
    from orthostudio.pipeline.pack import install_receipt

    cs = xplane / "Custom Scenery"
    pack = _osxp_pack(home, "+43+005")
    install_receipt(pack, cs, tile=TileRef(43, 5), library_path=default_library_path())
    async with client_for(app) as c:
        rows = {r["kind"]: r for r in (await c.get("/api/library")).json()}
        assert rows["ortho"]["present"] is True and rows["ortho"]["installed"] is True
        assert rows["ortho"]["size_bytes"] == disk_bytes([pack]) > 0
        assert rows["overlay"]["present"] is True and rows["overlay"]["size_bytes"] is None
        assert (await c.get("/api/status")).json()["library_count"] == 1  # one tile, two rows

        r = await c.post("/api/library/+43+005/delete", json={"xplane_dir": str(xplane)})

        assert r.status_code == 200, r.text
        doc = r.json()
        assert doc["freed_bytes"] > 0
        assert doc == {"format": "osxp-delete-1", "name": "zOrthoStudio_+43+005", "tile": "+43+005",
                       "removed_from_xplane": True, "pack_deleted": True,
                       "freed_bytes": doc["freed_bytes"], "custom_scenery": str(cs),
                       "warning": None}  # fmt: skip
        assert not os.path.lexists(cs / pack.name) and not pack.exists()
        assert "zOrthoStudio_+43+005" not in (cs / "scenery_packs.ini").read_text()
        assert (await c.get("/api/library")).json() == []
        assert (await c.get("/api/status")).json()["library_count"] == 0
        r = await c.post("/api/library/+43+005/delete")
        assert r.status_code == 422 and r.json()["error"]["code"] == "SYS_WORKING_DIR_INVALID"


@pytest.mark.anyio
async def test_library_delete_keeps_the_tiles_list_of_clouds(app, home: Path) -> None:  # type: ignore[no-untyped-def]
    # built again from the atelier, a deleted tile gets back all the rest: its clouds too (a
    # user, 2026-11-07); its list and the previews stay
    from orthostudio.clouds import cloudlist
    from orthostudio.clouds.tile import previews_dir
    from orthostudio.install import Library, default_library_path
    from orthostudio.model import TileRef

    t = TileRef(43, 5)
    pack = _osxp_pack(home, "+43+005")
    with Library(default_library_path()) as lib:
        lib.register(t, "BI", 16, pack, "osxp", {})
    with cloudlist.update(t) as cl:
        cl.add("drawn", [[43.1, 5.1, 43.1, 5.2, 43.2, 5.2, 43.1, 5.1]])
    previews_dir(t).mkdir(parents=True)
    (previews_dir(t) / "a.png").write_bytes(b"png")
    async with client_for(app) as c:
        r = await c.post("/api/library/+43+005/delete")
        assert r.status_code == 200, r.text
    assert not pack.exists()
    assert len(cloudlist.load(t).clouds) == 1 and (previews_dir(t) / "a.png").exists()


@pytest.mark.anyio
async def test_library_delete_refuses_what_osxp_did_not_build_and_waits_for_builds(
    home: Path, xplane: Path, tmp_path: Path
) -> None:
    from orthostudio.install import Library, default_library_path
    from orthostudio.model import TileRef
    from test_api_fakes import make_spec

    mgr = JobManager(jobs_dir=home / "jobs", build=FakeBuild(delay_s=0.2), env_factory=None)
    app = create_app(env_factory=None, jobs=mgr, airports=FakeIndex(),
                     settings_path=home / "config.toml")  # fmt: skip
    ortho4xp_dir = _ortho4xp_folder(tmp_path)
    imported_pack = ortho4xp_dir / "Tiles" / "zOrtho4XP_+43+005"
    osxp_pack = _osxp_pack(home, "+43+005")  # the same tile, built
    mine = home / "tiles" / "zOrthoStudio_+45+005"  # a folder of the user's, no orthostudio.toml
    mine.mkdir(parents=True)
    (mine / "notes.txt").write_text("mine")
    try:
        async with client_for(app) as c:
            assert (
                await c.post("/api/library/import-ortho4xp", json={"folder": str(ortho4xp_dir)})
            ).status_code == 200
            with Library(default_library_path()) as lib:
                lib.register(TileRef(43, 5), "BI", 16, osxp_pack, "osxp", {})
                lib.register(TileRef(45, 5), "BI", 16, mine, "osxp", {})
            assert (await c.get("/api/status")).json()["library_count"] == 2  # +43+005 counts once

            r = await c.post("/api/library/+43+005/delete", json={"path": str(imported_pack)})
            assert r.status_code == 409, r.text
            err = r.json()["error"]
            assert err["code"] == "SYS_PACK_NOT_OSXP" and "Uninstall" in err["remedy"]
            assert err["message"] and imported_pack.is_dir()
            r = await c.post("/api/library/zOrthoStudio_+45+005/delete")
            assert r.status_code == 409 and r.json()["error"]["code"] == "SYS_PACK_NOT_OSXP"
            assert (mine / "notes.txt").read_text() == "mine"
            for name, body, code in (
                ("+43+005", {"path": str(tmp_path / "elsewhere")}, "SYS_WORKING_DIR_INVALID"),
                ("+44+005", {}, "SYS_WORKING_DIR_INVALID"),
                ("what", {}, "CFG_LATLON_INVALID"),
                ("+43+005", {"bogus": 1}, "CFG_VALUE_INVALID"),
            ):
                r = await c.post(f"/api/library/{name}/delete", json=body)
                assert r.status_code == 422 and r.json()["error"]["code"] == code, (name, r.text)

            job = mgr.start([make_spec("+46+006", home=home)])
            r = await c.post("/api/library/+43+005/delete", json={"path": str(osxp_pack)})
            assert r.status_code == 409 and r.json()["error"]["code"] == "SYS_BUSY"
            assert r.json()["error"]["remedy"] and osxp_pack.is_dir()
            mgr.cancel(job.id)
            assert job.wait(30)

            r = await c.post("/api/library/+43+005/delete", json={"path": str(osxp_pack)})
            assert r.status_code == 200, r.text
            assert r.json()["pack_deleted"] is True and not osxp_pack.exists()
            rows = (await c.get("/api/library")).json()
            assert {(row["tile"], row["built_by"]) for row in rows} == {
                ("+43+005", "ortho4xp"), ("+45+005", "osxp")
            }  # fmt: skip
            assert imported_pack.is_dir()
    finally:
        mgr.close()


@pytest.mark.anyio
async def test_library_delete_without_xplane_and_of_a_folder_already_gone(
    app, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    from orthostudio.install import Library, default_library_path, packs
    from orthostudio.model import TileRef

    monkeypatch.delenv("OSXP_XPLANE_DIR", raising=False)
    # no X-Plane on this machine
    monkeypatch.setattr("orthostudio.install.xplane.detect_xplane", lambda: None)
    monkeypatch.setattr(packs, "xplane_running", lambda: False)
    pack = _osxp_pack(home, "+43+005")
    gone = home / "tiles" / "zOrthoStudio_+44+005"
    with Library(default_library_path()) as lib:
        lib.register(TileRef(43, 5), "BI", 16, pack, "osxp", {})
        lib.register(TileRef(44, 5), "BI", 16, gone, "osxp", {})
    async with client_for(app) as c:
        rows = {r["tile"]: r for r in (await c.get("/api/library")).json()}
        assert rows["+44+005"]["present"] is False and rows["+44+005"]["size_bytes"] is None
        assert rows["+43+005"]["installed"] is False

        r = await c.post("/api/library/+43+005/delete")

        assert r.status_code == 200, r.text
        doc = r.json()
        assert doc["custom_scenery"] is None and doc["removed_from_xplane"] is False
        assert doc["pack_deleted"] is True and not pack.exists()

        r = await c.post("/api/library/+44+005/delete")

        assert r.status_code == 200, r.text
        assert r.json()["pack_deleted"] is False
        assert (await c.get("/api/library")).json() == []


@pytest.mark.anyio
async def test_sizes_count_a_hard_linked_store_file_once(app, home: Path, xplane: Path) -> None:  # type: ignore[no-untyped-def]
    """``store_bytes`` said 50.3 GB for a store ``du`` measured at 24 GB: the index adds a DDS up
    once per artefact that hard-links it (``texture.dds`` and ``tile.textures``). Read from the
    index since 0.1.19, the tiles' textures folders left out (``Store.disk_bytes``)."""
    from orthostudio.graph import Store, artifact_key

    with Store(home / "store", fsync=False) as store:
        key, recipe = artifact_key("texture.dds", 1, {"n": 1}, {})
        with store.begin("texture.dds", key, "file") as b:
            b.out.write_bytes(b"D" * 5000)
            b.commit(version=1, recipe=recipe, inputs=[])
        key2, recipe2 = artifact_key("tile.textures", 1, {"n": 2}, {})
        with store.begin("tile.textures", key2, "dir") as b:
            (b.out / "textures").mkdir()
            os.link(store.path(key), b.out / "textures" / "a.dds")
            b.commit(version=1, recipe=recipe2, inputs=[])
    (home / "chunks").mkdir()
    (home / "chunks" / "1_2.chunks").write_bytes(b"j" * 300)
    async with client_for(app) as c:
        doc = (await c.get("/api/sizes")).json()
    assert doc["store_bytes"] == 5000 and doc["chunks_bytes"] == 300


def test_the_library_remembers_its_tiles_facts_and_waits_for_none(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A user's Plan and Library waited minutes at each start of the app, on a hard disk, for
    every file of every tile to be measured, a size column's figures (2026-09-28). What the list
    shows of a tile's files (its size, its colours, what it was built with) is remembered, and the
    list reads nothing of the tile for it until the tile is registered again (a build): even the
    stamps of 40 tiles took 2.5 s on a cold hard disk, and their manifests 4.3 s. They are checked
    in the background, and a tile changed outside the app shows its new facts at the next list. A
    size that takes long is measured in the background, the list answering at once with it
    pending, and its colours and what it was built with read from its manifest meanwhile."""
    import threading
    import time
    from dataclasses import replace

    from orthostudio.api import app as appmod
    from orthostudio.clean import disk_bytes
    from orthostudio.install import default_library_path
    from orthostudio.install.library import Library
    from orthostudio.model import TileRef
    from orthostudio.pipeline.pack import read_manifest

    pack = _osxp_pack(home, "+43+005")
    bright = {"brightness": 0.5, "contrast": 0.0, "saturation": 0.25}
    dark = {"brightness": -0.5, "contrast": 0.0, "saturation": 0.0}

    def write_manifest(photo: dict[str, float]) -> None:  # the last file a build writes
        m = replace(read_manifest(pack), photo=photo, built={"version": "0.1.19"})
        (pack / "orthostudio.toml").write_text(m.to_toml())

    def register() -> None:  # what a build does once it has written the tile
        with Library(default_library_path()) as lib:
            lib.register(TileRef(43, 5), "BI", 16, pack, "osxp")

    write_manifest(bright)
    register()
    here = threading.current_thread().name
    measured: list[Path] = []
    stamped: list[str] = []
    read: list[tuple[str, list[Path]]] = []
    measure, stamp = appmod._pack_bytes, appmod._pack_stamp
    photos_of, built_of = appmod._pack_photos, appmod._pack_built

    def photos(packs: list[Path], *store):  # type: ignore[no-untyped-def]
        read.append((threading.current_thread().name, list(packs)))
        return photos_of(packs, *store)

    def built(packs: list[Path]):  # type: ignore[no-untyped-def]
        read.append((threading.current_thread().name, list(packs)))
        return built_of(packs)

    monkeypatch.setattr(appmod, "_pack_bytes", lambda p, r: measured.append(p) or measure(p, r))
    monkeypatch.setattr(
        appmod, "_pack_stamp", lambda p: stamped.append(threading.current_thread().name) or stamp(p)
    )
    monkeypatch.setattr(appmod, "_pack_photos", photos)
    monkeypatch.setattr(appmod, "_pack_built", built)

    def settled() -> None:
        deadline = time.monotonic() + 10
        while appmod._PACK_SIZES_MEASURING and time.monotonic() < deadline:
            time.sleep(0.01)

    def ortho() -> dict:
        return next(r for r in appmod._library_rows(None) if r["kind"] == "ortho")

    first = ortho()
    assert first["size_bytes"] == disk_bytes([pack]) > 0 and first["size_pending"] is False
    assert first["photo"] == bright and first["built"]["facts"] == {"version": "0.1.19"}
    stamped.clear()
    read.clear()
    again = ortho()
    assert (again["size_bytes"], again["photo"], again["built"]) == (
        first["size_bytes"], bright, first["built"]
    )  # fmt: skip
    assert len(measured) == 1, "remembered"
    assert here not in stamped, "the list read nothing of the tile"
    assert all(not packs for name, packs in read if name == here), "not even its manifest"
    settled()

    (pack / "textures" / "b.dds").write_bytes(b"DDS " + b"\2" * 1000)  # changed outside the app
    write_manifest(dark)
    changed = ortho()
    assert (changed["size_bytes"], changed["photo"]) == (first["size_bytes"], bright)
    settled()  # the check in the background saw it
    after = ortho()
    assert after["size_bytes"] == disk_bytes([pack]) and after["photo"] == dark
    assert len(measured) == 2
    settled()

    (pack / "terrain" / "b.ter").write_text("A\n")
    register()
    assert ortho()["size_bytes"] == disk_bytes([pack]) and len(measured) == 3, "built again"
    settled()

    monkeypatch.setattr(appmod, "PACK_SIZES_BUDGET_S", 0.0)  # a hard disk: nothing in time
    (pack / "terrain" / "c.ter").write_text("A\n")
    write_manifest(bright)
    register()
    pending = ortho()
    assert pending["size_pending"] is True and pending["size_bytes"] is None
    assert pending["photo"] == bright, "the colours are never missing"
    assert pending["built"]["facts"] == {"version": "0.1.19"}
    settled()
    done = ortho()
    assert done["size_pending"] is False and done["size_bytes"] == disk_bytes([pack])
    assert done["photo"] == bright and len(measured) == 4


def test_the_status_bar_reads_the_stores_size_from_its_index(tmp_path: Path) -> None:
    """Measuring the store's folders read every file of it at each start of the app, a minute or
    two on a user's hard disk (2026-09-28): the index knows each artefact's size, and a tile's
    textures folder, which hard-links the textures counted already, is left out."""
    import os as _os

    from orthostudio.api.app import _store_bytes
    from orthostudio.graph import Store, artifact_key

    root = tmp_path / "store"
    with Store(root, fsync=False) as store:
        key, recipe = artifact_key("texture.dds", 1, {"n": 1}, {})
        with store.begin("texture.dds", key, "file") as b:
            b.out.write_bytes(b"D" * 1000)
            b.commit(version=1, recipe=recipe, inputs=[])
        dds = store.path(key)
        key2, recipe2 = artifact_key("tile.textures", 1, {"n": 2}, {})
        with store.begin("tile.textures", key2, "dir") as b:
            (b.out / "textures").mkdir()
            _os.link(dds, b.out / "textures" / "a.dds")
            (b.out / "a.ter").write_text("A" * 10)
            b.commit(version=1, recipe=recipe2, inputs=[])
        assert store.total_size() == 2010  # the linked texture twice
    assert _store_bytes(root) == 1000


def test_library_reads_the_colours_of_a_pack_whose_manifest_predates_them(home: Path) -> None:
    """A user installed a tile with bright colours and the page called it plain (2026-09-18):
    that pack was built before the manifest recorded them, so the textures artefact it names is
    asked instead. A pack older still, or whose artefact has left the store, says nothing."""
    from orthostudio.api.app import _pack_photos
    from orthostudio.graph import Store, artifact_key
    from orthostudio.home import default_store_root
    from orthostudio.pipeline.pack import ArtefactEntry, PackManifest

    bright, keys = {"photo_brightness": 0.5, "photo_contrast": 0.5, "photo_saturation": 0.5}, {}
    with Store(default_store_root(), fsync=False) as store:
        for name, params in (("bright", bright), ("before", {"tile": "+43+005"})):
            key, recipe = artifact_key("tile_textures", 1, params, {})
            with store.begin("tile_textures", key, "file") as b:
                b.out.write_bytes(b"DDS " + name.encode())
                b.commit(version=1, recipe=recipe, inputs=[])
            keys[name] = ArtefactEntry(key, store.digest_of(key), "tile_textures")
    gone = ArtefactEntry("ab" * 32, "cd" * 32, "tile_textures")

    def pack(name: str, entry: ArtefactEntry | None, photo: dict[str, float] | None = None) -> Path:
        folder = home / "tiles" / name
        folder.mkdir(parents=True)
        artefacts = {} if entry is None else {"textures": entry}
        m = PackManifest("+43+005", "BI", 16, artefacts, {}, photo or {})
        (folder / "orthostudio.toml").write_text(m.to_toml())
        return folder

    recorded = pack("recorded", keys["bright"], {"brightness": -0.06, "saturation": -0.3})
    older = pack("older", keys["bright"])
    plain = pack("plain", keys["before"])
    lost = pack("lost", gone)
    naked = pack("naked", None)
    empty = home / "tiles" / "empty"
    empty.mkdir()

    photos = _pack_photos([recorded, older, plain, lost, naked, empty])

    # what the manifest says wins; the artefact answers for the packs built before it did
    assert photos[recorded] == {"brightness": -0.06, "saturation": -0.3}
    assert photos[older] == {"brightness": 0.5, "contrast": 0.5, "saturation": 0.5}
    assert photos[plain] is None and photos[lost] is None
    assert photos[naked] is None and photos[empty] is None


@pytest.mark.anyio
async def test_the_map_asks_for_the_airports_of_a_rectangle(app) -> None:  # type: ignore[no-untyped-def]
    """A user asked for an OSM background to tell whether a square holds the airport he wants
    (2026-09-19): the map draws the airports of the index instead, which costs no request outside
    the machine and shows over the aerial imagery."""
    async with client_for(app) as c:
        box = {"west": 4.0, "south": 43.0, "east": 6.0, "north": 44.0}
        r = await c.get("/api/airports/in", params=box)
        assert r.status_code == 200
        assert [a["icao"] for a in r.json()] == ["LFML"]  # Nice is outside the rectangle
        assert r.json()[0]["lat"] == 43.4367

        empty = await c.get("/api/airports/in", params={**box, "north": 43.1})
        assert empty.status_code == 200 and empty.json() == []


@pytest.mark.anyio
async def test_library_marks_installed_only_the_linked_pack(
    app, home: Path, xplane: Path, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    """A tile imported from Ortho4XP and the same tile built by OrthoStudio XP: only the pack whose
    link is in Custom Scenery counts as installed."""
    from orthostudio.install import default_library_path
    from orthostudio.model import TileRef
    from orthostudio.pipeline.pack import install_receipt

    ortho4xp_dir = _ortho4xp_folder(tmp_path)
    pack = _osxp_pack(home, "+43+005")
    async with client_for(app) as c:
        r = await c.post("/api/library/import-ortho4xp", json={"folder": str(ortho4xp_dir)})
        assert r.status_code == 200, r.text
        cs = xplane / "Custom Scenery"
        install_receipt(pack, cs, tile=TileRef(43, 5), library_path=default_library_path())
        rows = (await c.get("/api/library")).json()
    ortho = {r["built_by"]: r["installed"] for r in rows if r["kind"] == "ortho"}
    assert ortho == {"osxp": True, "ortho4xp": False}
    assert [r["installed"] for r in rows if r["kind"] == "overlay"] == [True]


@pytest.mark.anyio
async def test_no_build_starts_while_a_tile_is_deleted(
    app, xplane: Path, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    """The store clean that ends a delete could take an artefact a new build is about to reuse:
    a build asked for meanwhile is refused (409 SYS_BUSY), and a second delete waits its turn."""
    import asyncio
    import threading
    from types import SimpleNamespace

    from orthostudio.api import app as app_module
    from orthostudio.model import TileRef

    started = threading.Event()
    release = threading.Event()
    deleted: list[str] = []

    def pack_to_delete(name: str, **_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(path=Path("/packs") / name, tile=TileRef.parse(name))

    def delete_receipt(pack_dir: Path, **_kwargs: object) -> dict[str, object]:
        deleted.append(pack_dir.name)
        started.set()
        assert release.wait(10)
        return {"format": "osxp-delete-1", "name": pack_dir.name}

    monkeypatch.setattr(app_module, "pack_to_delete", pack_to_delete)
    monkeypatch.setattr(app_module, "delete_receipt", delete_receipt)
    async with client_for(app) as c:
        first = asyncio.ensure_future(c.post("/api/library/+43+005/delete"))
        assert await asyncio.to_thread(started.wait, 10)
        r = await c.post("/api/jobs", json={"tiles": ["+43+005"], "zoom_level": 14})
        assert r.status_code == 409 and r.json()["error"]["code"] == "SYS_BUSY", r.text
        second = asyncio.ensure_future(c.post("/api/library/+44+005/delete"))
        await asyncio.sleep(0.2)
        assert deleted == ["+43+005"]  # the second delete waits for the first
        release.set()
        assert (await first).status_code == 200 and (await second).status_code == 200
        assert deleted == ["+43+005", "+44+005"]
        r = await c.post("/api/jobs", json={"tiles": ["+43+005"], "zoom_level": 14})
        assert r.status_code == 201, r.text


@pytest.mark.anyio
async def test_install_and_uninstall_act_on_the_row_clicked(
    app, home: Path, xplane: Path, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    """Review finding 7: with a tile imported from Ortho4XP and the same tile built by OrthoStudio
    XP, the buttons of either row acted on the newest one. The page sends the row's ``path`` now;
    without it (the first page, scripts) the newest row still answers. Both can be in X-Plane at
    once, under their own names: the built one is listed above, so it is the one drawn."""
    from orthostudio.install import Library, default_library_path
    from orthostudio.model import TileRef

    cs = xplane / "Custom Scenery"
    ortho4xp_dir = _ortho4xp_folder(tmp_path)
    imported_pack = ortho4xp_dir / "Tiles" / "zOrtho4XP_+43+005"
    osxp_pack = _osxp_pack(home, "+43+005")
    async with client_for(app) as c:
        assert (
            await c.post("/api/library/import-ortho4xp", json={"folder": str(ortho4xp_dir)})
        ).is_success
        with Library(default_library_path()) as lib:  # the osxp build: the newest row
            lib.register(TileRef(43, 5), "BI", 16, osxp_pack, "osxp", {})

        body = {"xplane_dir": str(xplane), "path": str(osxp_pack)}
        r = await c.post("/api/library/+43+005/install", json=body)
        assert r.status_code == 200, r.text
        assert os.path.realpath(cs / "zOrthoStudio_+43+005") == os.path.realpath(osxp_pack)
        rows = (await c.get("/api/library")).json()
        installed = {row["built_by"]: row["installed"] for row in rows if row["kind"] == "ortho"}
        assert installed == {"osxp": True, "ortho4xp": False}

        # the Ortho4XP row's Uninstall must not take the OrthoStudio XP pack out of X-Plane
        ini = (cs / "scenery_packs.ini").read_bytes()
        body = {"xplane_dir": str(xplane), "path": str(imported_pack)}
        r = await c.post("/api/library/zOrtho4XP_+43+005/uninstall", json=body)
        assert r.status_code == 200 and r.json()["removed"] is False, r.text
        assert os.path.islink(cs / "zOrthoStudio_+43+005")
        assert (cs / "scenery_packs.ini").read_bytes() == ini

        for route in ("install", "uninstall"):
            body = {"xplane_dir": str(xplane), "path": str(tmp_path / "elsewhere")}
            r = await c.post(f"/api/library/+43+005/{route}", json=body)
            assert r.status_code == 422, r.text
            assert r.json()["error"]["code"] == "SYS_WORKING_DIR_INVALID"

        body = {"xplane_dir": str(xplane), "path": str(osxp_pack)}
        r = await c.post("/api/library/zOrthoStudio_+43+005/uninstall", json=body)
        assert r.status_code == 200 and r.json()["removed"] is True, r.text
        assert not os.path.lexists(cs / "zOrthoStudio_+43+005")

        body = {"xplane_dir": str(xplane), "path": str(imported_pack)}
        r = await c.post("/api/library/+43+005/install", json=body)
        assert r.status_code == 200, r.text
        assert os.path.realpath(cs / "zOrtho4XP_+43+005") == os.path.realpath(imported_pack)

        # both in X-Plane: the tile OrthoStudio XP built is listed above the imported one
        from orthostudio.install import SceneryPacks

        body = {"xplane_dir": str(xplane), "path": str(osxp_pack)}
        r = await c.post("/api/library/+43+005/install", json=body)
        assert r.status_code == 200, r.text
        names = SceneryPacks.load(cs / "scenery_packs.ini").names()
        assert names.index("zOrthoStudio_+43+005") < names.index("zOrtho4XP_+43+005")


@pytest.mark.anyio
async def test_a_tile_in_a_build_keeps_its_pack_where_it_is(
    home: Path, xplane: Path, tmp_path: Path
) -> None:
    """While its tile is in a build, running or queued, a pack OrthoStudio XP built is neither
    added to X-Plane nor taken out of it (409 ``SYS_TILE_IN_BUILD``): the end of the build decides.
    The pack of another tile, and the one Ortho4XP built of the same tile, stay free."""
    from orthostudio.install import Library, default_library_path
    from orthostudio.model import TileRef
    from orthostudio.pipeline.pack import install_receipt
    from test_api_fakes import make_spec

    mgr = JobManager(jobs_dir=home / "jobs", build=FakeBuild(delay_s=0.2), env_factory=None)
    app = create_app(env_factory=None, jobs=mgr, airports=FakeIndex(),
                     settings_path=home / "config.toml")  # fmt: skip
    cs = xplane / "Custom Scenery"
    ortho4xp_dir = _ortho4xp_folder(tmp_path)
    imported_pack = ortho4xp_dir / "Tiles" / "zOrtho4XP_+43+005"
    building = _osxp_pack(home, "+43+005")
    install_receipt(building, cs, tile=TileRef(43, 5), library_path=default_library_path())
    other = _osxp_pack(home, "+44+005")
    try:
        async with client_for(app) as c:
            r = await c.post("/api/library/import-ortho4xp", json={"folder": str(ortho4xp_dir)})
            assert r.status_code == 200, r.text
            with Library(default_library_path()) as lib:
                lib.register(TileRef(44, 5), "BI", 16, other, "osxp", {})
            job = mgr.start([make_spec("+45+005", home=home)])
            waiting = mgr.start([make_spec("+43+005", home=home)], queue=True)
            for route in ("uninstall", "install"):
                body = {"xplane_dir": str(xplane), "path": str(building)}
                r = await c.post(f"/api/library/zOrthoStudio_+43+005/{route}", json=body)
                assert r.status_code == 409, r.text
                err = r.json()["error"]
                assert err["code"] == "SYS_TILE_IN_BUILD" and err["remedy"]
                assert err["context"] == {"tiles": ["+43+005"], "jobs": [waiting.id]}
            assert os.path.realpath(cs / building.name) == os.path.realpath(building)
            r = await c.post("/api/library/+44+005/install", json={"xplane_dir": str(xplane)})
            assert r.status_code == 200, r.text
            body = {"xplane_dir": str(xplane), "path": str(imported_pack)}
            r = await c.post("/api/library/+43+005/install", json=body)
            assert r.status_code == 200, r.text
            mgr.cancel_all()
            assert job.wait(30) and waiting.wait(30)
            body = {"xplane_dir": str(xplane), "path": str(building)}
            r = await c.post("/api/library/zOrthoStudio_+43+005/uninstall", json=body)
            assert r.status_code == 200 and r.json()["removed"] is True, r.text
    finally:
        mgr.close()


@pytest.mark.anyio
async def test_uninstall_of_a_row_leaves_the_pack_another_row_built_in_custom_scenery(
    app, home: Path, xplane: Path
) -> None:  # type: ignore[no-untyped-def]
    """The same tile built twice by OrthoStudio XP, once straight into Custom Scenery (A, installed
    as it is) and once into the output folder (B): the Uninstall of B took A for B's copy and
    deleted it (``uninstall_receipt`` removes a real folder holding orthostudio.toml)."""
    from orthostudio.install import Library, default_library_path
    from orthostudio.model import TileRef
    from orthostudio.pipeline.pack import install_receipt

    cs = xplane / "Custom Scenery"
    a = _osxp_pack(home, "+43+005", out=cs)
    install_receipt(a, cs, tile=TileRef(43, 5), library_path=default_library_path())
    b = _osxp_pack(home, "+43+005")
    with Library(default_library_path()) as lib:
        lib.register(TileRef(43, 5), "BI", 16, b, "osxp", {})
    async with client_for(app) as c:
        body = {"xplane_dir": str(xplane), "path": str(b)}
        r = await c.post("/api/library/+43+005/uninstall", json=body)
    assert r.status_code == 409, r.text
    err = r.json()["error"]
    assert err["code"] == "XP_PACK_CONFLICT" and "Nothing was changed" in err["message"]
    assert (a / "orthostudio.toml").is_file() and "zOrthoStudio_+43+005" in (
        cs / "scenery_packs.ini"
    ).read_text()


@pytest.mark.anyio
async def test_a_delete_whose_cache_cannot_be_freed_answers_200_with_a_warning(
    app, home: Path, xplane: Path, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    """Review finding 5b: the tile is gone once its rows are forgotten; a store clean failing
    after that is the receipt's ``warning`` (null otherwise), not an error card."""
    import orthostudio.clean
    from orthostudio.install import Library, default_library_path
    from orthostudio.model import TileRef

    def locked(*_args: object, **_kwargs: object) -> None:
        raise OSError("database is locked")

    monkeypatch.setattr(orthostudio.clean, "clean_after_delete", locked)
    pack = _osxp_pack(home, "+43+005")
    with Library(default_library_path()) as lib:
        lib.register(TileRef(43, 5), "BI", 16, pack, "osxp", {"dsf": "0" * 64})
    async with client_for(app) as c:
        r = await c.post("/api/library/+43+005/delete", json={"xplane_dir": str(xplane)})
        assert r.status_code == 200, r.text
        doc = r.json()
        assert doc["pack_deleted"] is True and not pack.exists() and doc["freed_bytes"] > 0
        assert (
            doc["warning"].startswith("The tile is deleted, but") and "osxp clean" in doc["warning"]
        )
        assert (await c.get("/api/library")).json() == []


@pytest.mark.anyio
async def test_a_form_of_another_website_cannot_post_to_the_api(
    app, xplane: Path, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    """Review finding 8 (v8): a <form method=POST> of another website, in a browser that sends
    no Sec-Fetch-Site, reached the delete route (no path: the newest osxp build). A form cannot
    send JSON; the page always does, or sends no body at all."""
    from types import SimpleNamespace

    from orthostudio.api import app as app_module
    from orthostudio.model import TileRef

    reached: list[str] = []

    def pack_to_delete(name: str, **_kwargs: object) -> SimpleNamespace:
        reached.append(name)
        return SimpleNamespace(path=Path("/packs") / name, tile=TileRef.parse(name))

    def delete_receipt(pack_dir: Path, **_kwargs: object) -> dict[str, object]:
        return {"format": "osxp-delete-1", "name": pack_dir.name, "warning": None}

    monkeypatch.setattr(app_module, "pack_to_delete", pack_to_delete)
    monkeypatch.setattr(app_module, "delete_receipt", delete_receipt)
    async with client_for(app) as c:
        for media in ("application/x-www-form-urlencoded", "multipart/form-data; boundary=x",
                      "text/plain", ""):  # fmt: skip
            r = await c.post(
                "/api/library/+43+005/delete", content=b"", headers={"content-type": media}
            )
            assert r.status_code == 415, (media, r.text)
            err = r.json()["error"]
            assert err["code"] == "SYS_BAD_CONTENT_TYPE" and "JSON" in err["message"], media
            assert err["remedy"]
        r = await c.put("/api/zones", content=b"zones", headers={"content-type": "text/plain"})
        assert r.status_code == 415
        assert reached == []

        r = await c.post("/api/library/+43+005/delete", content=b"{}",
                         headers={"content-type": "application/json; charset=utf-8"})  # fmt: skip
        assert r.status_code == 200, r.text
        r = await c.post("/api/library/+44+005/delete")  # no body, no Content-Type: the page's way
        assert r.status_code == 200, r.text
        assert reached == ["+43+005", "+44+005"]
        r = await c.get("/api/status", headers={"content-type": "text/plain"})
        assert r.status_code == 200  # a GET carries no body to guard


# -- serve wiring ------------------------------------------------------------------------------


def test_serve_check_starts_the_real_server_and_stops_it(home: Path) -> None:
    """``osxp serve --check`` is what CI runs: it must bind, answer, and leave nothing behind."""
    import socket
    import threading
    import time

    from orthostudio.api import serve as serve_mod

    with socket.socket() as probe:
        probe.bind((serve_mod.HOST, 0))
        port = probe.getsockname()[1]
    before = threading.active_count()

    status = serve_mod.check(port=port, timeout_s=30.0)

    assert status["page_status"] == 200
    assert status["version"]
    assert isinstance(status["doctor"], list) and status["doctor"]
    with socket.socket() as freed:  # the port is free again
        freed.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        freed.bind((serve_mod.HOST, port))
    for _ in range(100):
        if threading.active_count() <= before:
            break
        time.sleep(0.05)
    assert threading.active_count() <= before


def test_serve_refuses_a_busy_port(home: Path) -> None:
    import socket

    from orthostudio.api import serve as serve_mod
    from orthostudio.errors import OsxpError

    with socket.socket() as busy:
        busy.bind((serve_mod.HOST, 0))
        busy.listen(1)
        port = busy.getsockname()[1]
        with pytest.raises(OsxpError) as exc:
            serve_mod.check(port=port, timeout_s=2.0)
    assert "in use" in exc.value.message


@pytest.mark.anyio
async def test_library_installed_is_read_against_the_given_xplane(
    app, home: Path, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    """``GET /api/library?xplane_dir=`` answers about that install, not the detected one."""
    from orthostudio.install import Library, default_library_path
    from orthostudio.model import TileRef

    pack = tmp_path / "tiles" / "zOrthoStudio_+43+005"
    pack.mkdir(parents=True)
    with Library(default_library_path()) as lib:
        lib.register(TileRef(43, 5), kind="ortho", path=pack, provider="BI", zl=14, built_by="osxp")

    other = tmp_path / "other-xplane"
    (other / "Custom Scenery").mkdir(parents=True)
    (other / "Resources").mkdir()

    async with client_for(app) as c:
        rows = (await c.get("/api/library", params={"xplane_dir": str(other)})).json()
        assert [r["installed"] for r in rows] == [False]
        (other / "Custom Scenery" / pack.name).symlink_to(pack, target_is_directory=True)
        rows = (await c.get("/api/library", params={"xplane_dir": str(other)})).json()
        assert [r["installed"] for r in rows] == [True]


@pytest.mark.anyio
async def test_the_page_files_are_revalidated_on_every_load(tmp_path: Path) -> None:
    """An old ``geo.js`` cached next to a new ``map.js`` stopped the page after an update: the
    page's files carry ``Cache-Control: no-cache`` (``guard.PAGE_CACHE_CONTROL``)."""
    from orthostudio.api.app import create_app
    from orthostudio.api.guard import PAGE_CACHE_CONTROL
    from orthostudio.api.jobs import JobManager
    from orthostudio.ui import ui_dir

    manager = JobManager(jobs_dir=tmp_path / "jobs", build=fakes.FakeBuild(), env_factory=None)
    app = create_app(
        env_factory=None, jobs=manager, settings_path=tmp_path / "config.toml", ui_dir=ui_dir()
    )
    try:
        async with client_for(app) as c:
            for path in ("/", "/static/app.js", "/static/geo.js", "/static/map.js"):
                r = await c.get(path)
                assert r.status_code == 200, path
                assert r.headers["cache-control"] == PAGE_CACHE_CONTROL, path
    finally:
        manager.close()


@pytest.mark.anyio
async def test_the_page_files_keep_their_type_whatever_the_system_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Python asks Windows' registry the type of a file, and a program may have written
    ``text/plain`` there for ``.js``: browsers refused the page's modules, and users saw the menu
    alone, in every browser (2026-09-22). The page's own kinds of file keep their type."""
    import starlette.responses

    from orthostudio.ui import ui_dir

    # what such a registry answers, for every file
    monkeypatch.setattr(starlette.responses, "guess_type", lambda *_a, **_k: ("text/plain", None))
    manager = JobManager(jobs_dir=tmp_path / "jobs", build=fakes.FakeBuild(), env_factory=None)
    app = create_app(
        env_factory=None, jobs=manager, settings_path=tmp_path / "config.toml", ui_dir=ui_dir()
    )
    try:
        async with client_for(app) as c:
            for path, wanted in (
                ("/static/app.js", "text/javascript"),
                ("/static/vendor/leaflet/leaflet.js", "text/javascript"),
                ("/static/styles.css", "text/css"),
                ("/static/mock/status.json", "application/json"),
            ):
                r = await c.get(path)
                assert r.status_code == 200, path
                assert r.headers["content-type"].split(";")[0] == wanted, path
    finally:
        manager.close()


@pytest.mark.anyio
async def test_the_status_measures_no_folder(
    app,  # type: ignore[no-untyped-def]
    home: Path,
    xplane: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The sizes are ``GET /api/sizes``: on Windows their walk opens each file of the store, and
    users saw the menu alone while the page waited for the status (2026-09-22)."""
    import orthostudio.api.app as app_module

    def walk(*_args: object, **_kwargs: object) -> int:
        raise AssertionError("the status measured a folder")

    monkeypatch.setattr(app_module, "disk_bytes", walk)
    async with client_for(app) as c:
        r = await c.get("/api/status")
    assert r.status_code == 200, r.text


@pytest.mark.anyio
async def test_pages_asking_the_sizes_together_share_one_measure(
    app,  # type: ignore[no-untyped-def]
    home: Path,
    xplane: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A measure can take long on Windows: a page opened meanwhile, or reloaded, waits for the
    one under way rather than starting another walk of the same folders."""
    import time

    import orthostudio.api.app as app_module

    measures: list[int] = []

    def slow() -> dict[str, int]:
        measures.append(1)
        time.sleep(0.2)
        return {"store_bytes": 1, "chunks_bytes": 2}

    monkeypatch.setattr(app_module, "_sizes", slow)
    async with client_for(app) as c:
        first, second = await asyncio.gather(c.get("/api/sizes"), c.get("/api/sizes"))
        assert first.json() == second.json() == {"store_bytes": 1, "chunks_bytes": 2}
        assert len(measures) == 1
        await c.get("/api/sizes")  # the measure over, the next one measures again
    assert len(measures) == 2


@pytest.mark.anyio
async def test_the_page_is_told_when_a_newer_version_is_out(
    app,  # type: ignore[no-untyped-def]
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /api/update: the answer is kept in the home. When Settings turn the check off, GitHub is
    asked only when the pilot clicks the version."""
    from orthostudio import __version__, update

    asked: list[int] = []

    def fetch() -> str:
        asked.append(1)
        return "999.0.0"

    monkeypatch.setattr(update, "latest_release", fetch)
    # check() takes latest_release as a default argument, bound when the module was read
    real_check = update.check
    monkeypatch.setattr(
        update,
        "check",
        lambda current, *, path, may_ask: real_check(
            current, path=path, may_ask=may_ask, fetch=fetch
        ),
    )
    real_ask = update.ask
    monkeypatch.setattr(update, "ask", lambda path, **_: real_ask(path, fetch=fetch))
    async with client_for(app) as c:
        r = await c.get("/api/update")
        assert r.status_code == 200, r.text
        assert r.json() == {
            "current": __version__,
            "latest": "999.0.0",
            "url": "https://github.com/radioharris/orthostudio-xp/releases/tag/v999.0.0",
            "available": True,
            # an engine osxp serve did not start, from a checkout: the link alone
            "installable": False,
            "last_try": None,
            "later": False,
            "ask": True,
        }
        assert (home / update.CACHE_NAME).is_file()
        # Not now, kept in the home for every page of the app: hidden until a newer one is out
        assert (await c.post("/api/update/later", json={"version": "999.0.0"})).status_code == 200
        assert (await c.get("/api/update")).json()["later"] is True
        assert update.later(home / update.CACHE_NAME) == "999.0.0"

        # said no in Settings: the answer is "nothing", and GitHub is not asked
        asked.clear()
        (home / update.CACHE_NAME).unlink()
        settings = (await c.get("/api/settings")).json()
        settings["expert"]["check_updates"] = False
        assert (await c.put("/api/settings", json=settings)).status_code == 200
        off = (await c.get("/api/update")).json()
        assert off["available"] is False and off["url"] is None and off["ask"] is False
        assert asked == [] and not (home / update.CACHE_NAME).exists()

        # a click on the version asks all the same
        assert (await c.post("/api/update/check")).json() == {"answered": True}
        assert len(asked) == 1
        after = (await c.get("/api/update")).json()
        assert after["latest"] == "999.0.0" and after["ask"] is False and len(asked) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("how", ["no apt.dat", "a disk error"])
async def test_the_plan_answers_without_x_planes_airport_list(
    home: Path, xplane: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """The Plan asks X-Plane's airport list for the airports a build makes sharper, and only when
    the settings make them sharper. A list that cannot be had leaves them uncounted: an X-Plane
    without its apt.dat (the fake one here has none), or an error while the list is made, which
    no word caught and which took the whole Plan down (found before 1.1.0, 2026-10-15)."""
    import orthostudio.api.app as app_module

    monkeypatch.delenv("OSXP_API_NO_AIRPORTS", raising=False)
    real = app_module.default_airport_index
    asked: list[Path | None] = []

    def index(xplane_dir: Path | None) -> object:
        asked.append(xplane_dir)
        if how == "a disk error":
            raise OSError(28, "No space left on device")
        return real(xplane_dir)  # raises XP_GLOBAL_SCENERY_NOT_FOUND: no apt.dat

    monkeypatch.setattr(app_module, "default_airport_index", index)
    mgr = JobManager(jobs_dir=home / "jobs", build=FakeBuild(), env_factory=lambda specs: None)
    app = create_app(env_factory=BuildEnv.create, jobs=mgr, airports=None,
                     settings_path=home / "config.toml")  # fmt: skip
    body = {"tiles": ["+43+005"], "provider": "BI", "zoom_level": 14}
    try:
        async with client_for(app) as c:
            s = (await c.get("/api/settings")).json()
            s["essential"]["airports"]["mode"] = "off"
            assert (await c.put("/api/settings", json=s)).status_code == 200
            r = await c.post("/api/plan", json=body)
            assert r.status_code == 200, r.text
            assert asked == [], "airports not made sharper: the list is not asked"
            s["essential"]["airports"]["mode"] = "icao"
            assert (await c.put("/api/settings", json=s)).status_code == 200
            r = await c.post("/api/plan", json=body)
            assert r.status_code == 200, r.text
            assert len(asked) == 1 and r.json()["tiles"][0]["textures"]["airports"] == 0
            assert (await c.post("/api/plan", json=body)).status_code == 200
    finally:
        mgr.close()
