# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The Live window's map: OrthoStudio XP's base map and airports served beside Live's page, the
textures built in a view (each one, or one-degree squares when the view is wide), the regions
installed, the SimBrief route on the button only; its legend, OrthoStudio XP's; the page's
scripts."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import test_api_fakes as fakes
from live_helpers import set_up
from orthostudio.live import mapdata
from orthostudio.live.control import LiveControl
from orthostudio.live.evict import texture_bytes
from orthostudio.live.flightplan import FlightPlan
from orthostudio.live.web import UI_DIR, create_live_app
from orthostudio.net.fetch import FetchRequest, FetchResult
from orthostudio.ui import ui_dir
from test_api_fakes import client_for

anyio_backend = fakes.anyio_backend
NODE = shutil.which("node")


def texture_at(lat: float, lon: float, zoom: int) -> str:
    """The name of the texture holding (lat, lon) at ``zoom``: its first piece, 16 to a side."""
    n = 2**zoom
    x = int((lon + 180) / 360 * n) // 16 * 16
    y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n) // 16 * 16
    return f"{y}_{x}_BI{zoom}.dds"  # as the pack's record names it


LYON = [texture_at(45.76, 4.84, 16), texture_at(45.76, 4.97, 16), texture_at(45.90, 4.84, 16)]
GENEVA = texture_at(46.24, 6.11, 18)
FAR = texture_at(44.0, 2.0, 16)  # 256 px, as every texture within 300 km of a flight
BUILT = {LYON[0]: 0, LYON[1]: -1, LYON[2]: 2, GENEVA: 0, FAR: 4}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OSXP_API_NO_AIRPORTS", "1")
    (tmp_path / "home").mkdir()
    return tmp_path / "home"


def write_pack(pack: Path) -> None:
    """The record of a pack where these were built: one at 8192 px (its level -1)."""
    (pack / "_live").mkdir(parents=True)
    (pack / "_live" / "ortho.json").write_text(json.dumps({"textures": BUILT}))


def test_the_textures_built_in_a_view(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pack = tmp_path / "pack"
    write_pack(pack)
    near = mapdata.built_in(pack, 4.5, 45.3, 6.5, 46.5)  # a small view: each texture
    # by the zoom of its photos, the sharpest first: Geneva's ZL18 at 4096 px (ZL18 photos)
    # before Lyon's ZL16 at 8192 px (ZL17), then 4096 (ZL16), then 1024 px (ZL14)
    assert [row[4] for row in near["textures"]] == [18, 17, 16, 14]
    assert near["squares"] == [] and near["more"] is False
    south, west, north, east, _ = near["textures"][0]
    assert south < north and west < east
    # a wide view: every texture where it is too, the blurry ones included: grouped by square,
    # they greyed whole squares of sea round an island (Malta, 2026-10-19)
    wide = mapdata.built_in(pack, -10.0, 35.0, 20.0, 55.0)
    assert [row[4] for row in wide["textures"]] == [18, 17, 16, 14, 12]
    assert wide["squares"] == [] and wide["more"] is False
    # beyond the most one answer holds, the blurriest go to the squares of their middles
    monkeypatch.setattr(mapdata, "MAX_TEXTURES", 3)
    capped = mapdata.built_in(pack, -10.0, 35.0, 20.0, 55.0)
    assert [row[4] for row in capped["textures"]] == [18, 17, 16] and capped["more"] is True
    assert sorted(capped["squares"]) == [[43, 1, 1, 12], [45, 4, 1, 14]]
    monkeypatch.undo()
    assert mapdata.built_in(pack, 100.0, 10.0, 101.0, 11.0)["textures"] == []
    # where the user's own tile is, X-Plane shows it: Live's textures there are left out
    theirs = mapdata.built_in(pack, 4.5, 45.3, 6.5, 46.5, covered={(46, 6)})
    assert [row[4] for row in theirs["textures"]] == [17, 16, 14]  # Geneva's ZL18 left out
    assert mapdata.built_in(tmp_path / "nothing", 4.5, 45.3, 6.5, 46.5)["textures"] == []


def test_a_texture_over_the_edge_of_the_users_tile() -> None:
    """Cut at the tile's edge: only its part beside the tile is drawn, zoomed out too; the tile's
    square never gets the grey of the blurry ones (a user, 2026-09-27)."""
    theirs = {(46, 6)}
    west_edge = (46.2, 5.95, 46.26, 6.04, 16, "w")  # over the tile's western edge
    corner = (46.95, 5.95, 47.05, 6.05, 16, "c")  # over its north-western corner
    inside = (46.3, 6.3, 46.36, 6.39, 16, "i")
    assert mapdata.outside(west_edge, theirs) == [(46.2, 5.95, 46.26, 6.0, 16, "w")]
    assert [part[:4] for part in mapdata.outside(corner, theirs)] == [
        (46.95, 5.95, 47.0, 6.0),
        (47.0, 5.95, 47.05, 6.0),
        (47.0, 6.0, 47.05, 6.05),
    ]
    assert mapdata.outside(inside, theirs) == []
    coarse = [(46.5, 6.98, 46.52, 7.01, 12, "e"), (46.4, 6.98, 46.42, 7.01, 12, "f")]
    wide = mapdata.built_in(Path("unused"), 3.0, 44.0, 9.0, 48.0, rows=coarse, covered=theirs)
    assert [row[1] for row in wide["textures"]] == [7.0, 7.0]  # their parts east of the tile only


def test_the_regions_installed_and_a_route(tmp_path: Path) -> None:
    """The map shades the squares a region has on the disk, as its marker holds them; every square
    of a region a released Live installed whole, not read by square yet."""
    from orthostudio.live import meshstore

    eur = meshstore.mesh_dir(tmp_path, "eur")
    meshstore.write_marker(eur, {"world": "w", "squares": {"+45+005": {"mesh": "w"}}})
    assert mapdata.regions_installed(tmp_path, {"eur"}) == {"eur": [[45, 5]]}  # Lyon's square
    meshstore.write_marker(eur, {"id": "eur", "zips": {}})
    squares = mapdata.regions_installed(tmp_path, {"eur"})
    assert list(squares) == ["eur"] and len(squares["eur"]) == 1986
    assert mapdata.regions_installed(tmp_path, set()) == {}
    long = [(45.0 + i / 1000, 5.0) for i in range(2001)]
    drawn = mapdata.route_points(long)
    assert len(drawn) == mapdata.ROUTE_POINTS
    assert drawn[0] == [45.0, 5.0] and drawn[-1] == [47.0, 5.0]  # its ends kept


@pytest.mark.anyio
async def test_the_map_s_api(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from live_helpers import make_xplane, put_airports, save_settings
    from orthostudio.live import flightplan, session
    from orthostudio.live.pack import default_pack_dir
    from orthostudio.live.settings import LiveSettings

    write_pack(default_pack_dir())
    tiles: list[str] = []

    async def fetch(request: FetchRequest) -> FetchResult:  # never the network in a test
        tiles.append(request.url)
        return FetchResult(request.key, 404, b"", {}, 0.0, 1, False, None)  # no imagery there

    # no X-Plane here: the regions AutoOrtho installed on this machine are not the test's
    control = LiveControl(
        echo=lambda _: None, lists=lambda root: (None, {}), checks=lambda: {"xplane": None}
    )
    async with client_for(create_live_app(control, map_fetch=fetch)) as client:
        got = await client.get("/api/live/map/built?west=4.5&south=45.3&east=6.5&north=46.5")
        assert len(got.json()["textures"]) == 4
        # the tooltip's facts: the texture under a point, the airport's ZL18 before the ZL16
        at = (await client.get("/api/live/map/texture?lat=46.24&lon=6.11")).json()["textures"]
        assert [t["zoom"] for t in at] == [18]
        assert at[0]["px"] == 4096 and at[0]["photos_zoom"] == 18 and at[0]["bytes"] > 10**7
        assert (await client.get("/api/live/map/regions")).json() == {}  # none installed
        assert (await client.get("/api/live/map/own")).json() == []  # no X-Plane: no own tile
        # the SimBrief route: only on the button, and only with a name in Live's settings
        assert (await client.post("/api/live/map/route")).status_code == 409
        save_settings(LiveSettings(simbrief_user="pilot"))
        asked = []

        def last_plan(user: str):
            asked.append(user)
            return FlightPlan("LFLL-LSGG", [(45.72, 5.08), (46.24, 6.11)]), ""

        monkeypatch.setattr(flightplan, "last_plan", last_plan)
        route = (await client.post("/api/live/map/route")).json()
        assert route == {"name": "LFLL-LSGG", "points": [[45.72, 5.08], [46.24, 6.11]]}
        assert asked == ["pilot"]
        # OrthoStudio XP's base map, served beside Live's page
        tile = await client.get("/api/map/BI/6/33/22")
        assert tile.status_code == 204 and tiles  # asked upstream, "no imagery" passed on
        # airports: from X-Plane's own file, once X-Plane is found
        found: list[Path | None] = [None]
        monkeypatch.setattr(session, "xplane_or_none", lambda: found[0])
        view = "/api/airports/in?west=5&south=45&east=6&north=46"
        assert (await client.get(view)).status_code == 404
        found[0] = make_xplane(tmp_path)
        put_airports(found[0], ("LFLL", 45.72, 5.08))
        assert [a["icao"] for a in (await client.get(view)).json()] == ["LFLL"]
        page = (await client.get("/")).text
        assert "static/vendor/leaflet/leaflet.js" in page and 'id="live-map"' in page


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_map_s_scripts_parse() -> None:
    for name in ("basemap.js", "livemap.js", "live.js"):
        subprocess.run([NODE or "node", "--check", str(UI_DIR / name)], check=True)


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_map_s_photos_come_before_the_first_status() -> None:
    js = (UI_DIR / "livemap.js").read_text(encoding="utf-8")
    source = js[js.index("  function showSource(") : js.index("  async function drawBuilt(")]
    script = f"""
const all = [{{ code: "BI" }}, {{ code: "Arc" }}];
const run = async (settings, statusFirst) => {{
  let providerCode = "";
  const shown = [];
  const base = {{ setProvider: (p) => shown.push(p.code) }};
  const api = async (path) => {{
    if (path === "providers") return all;
    if (!settings) throw new Error("no answer");
    return settings;
  }};
  {source}
  const first = showFirstSource();
  if (statusFirst) showSource(all, statusFirst);
  await first;
  showSource(all, "none of them");
  if (!statusFirst) showSource(all, settings?.provider);
  return shown;
}};
const main = async () => ({{
  settings_first: await run({{ provider: "Arc" }}),
  status_first: await run({{ provider: "Arc" }}, "BI"),
  settings_failed: await run(null),
  no_source_named: await run({{}}),
}});
main().then((got) => console.log(JSON.stringify(got)));
"""
    out = subprocess.run(
        [NODE or "node", "-e", script], capture_output=True, encoding="utf-8", check=True
    )
    # the settings, read as the map opens, never replace the source a status gave
    assert json.loads(out.stdout) == {
        "settings_first": ["Arc"],
        "status_first": ["BI"],
        "settings_failed": ["BI"],
        "no_source_named": ["BI"],
    }
    assert "  showFirstSource();\n" in js
    update = js[js.index("    update(status) {") :]
    assert "showSource(status.providers, status.settings?.provider);" in update


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_a_view_kept_that_no_map_has_is_left_out() -> None:
    kept = ["[47.45, -122.31, 9.5]", None, "", "null", "[91, 0, 5]", "[0, 181, 5]", "[0, 0, 40]"]
    kept += ["[0, 0]", '["1", 2, 5]', "{}"]
    # its imports are the page's (static/), which node does not find: the function alone
    js = (UI_DIR / "livemap.js").read_text(encoding="utf-8")
    view = js[js.index("export function viewKept(") :]
    view = view[: view.index("\n}\n") + 3].removeprefix("export ")
    said = f"{json.dumps(kept)}.map((x) => viewKept(x) ?? null)"
    script = f"{view}console.log(JSON.stringify({said}))"
    out = subprocess.run(
        [NODE or "node", "-e", script], capture_output=True, encoding="utf-8", check=True
    )
    assert json.loads(out.stdout) == [{"center": [47.45, -122.31], "zoom": 9.5}, *[None] * 9]


def test_the_map_opens_where_it_was_left() -> None:
    """Its view kept as it moves, less often while an aircraft moves it, and opened on again."""
    js = (UI_DIR / "livemap.js").read_text(encoding="utf-8")
    assert "createBaseMap(el, viewKept(pageKept(VIEW_KEY)));" in js
    keep = js[js.index("  function keepView() {") :]
    keep = keep[: keep.index("\n  }\n")]
    # a view only resized is not saved: rounded at each opening, it would drift
    assert keep.index("if (asOpened) return;") < keep.index("pageKeep(VIEW_KEY,")
    assert "setTimeout(keepView, plane ? VIEW_FLYING_MS : VIEW_AFTER_MS)" in js


def test_the_map_s_view_is_saved_as_the_app_closes() -> None:
    """At once, not after its delay: the window hidden or closed."""
    js = (UI_DIR / "livemap.js").read_text(encoding="utf-8")
    assert 'if (document.visibilityState === "hidden") keepView();' in js
    assert 'window.addEventListener("pagehide", keepView);' in js


def test_the_map_s_legend_is_osxp_s_laid_on_the_map() -> None:
    """Live's map has the legend of OrthoStudio XP's Plan map, laid on it, folded away or open, by
    the same module (static/legend.js) and the same style sheet: how sharp the textures are, then
    under "Show" a box for each layer Live draws, never the Plan's street map; the legend folded,
    its "Show" folded and each box kept for the viewer under Live's own keys."""
    html = (UI_DIR / "index.html").read_text()
    wrap = html[html.index('<div class="map-wrap">') :]
    wrap = wrap[: wrap.index('id="map-error"')]
    assert '<div class="map-legend" id="map-legend"></div>' in wrap
    # why the route is not there is said on the map too, as Build's map says its notices
    assert wrap.endswith('<p class="map-notice" ')
    css = (UI_DIR / "live.css").read_text()
    js = (UI_DIR / "livemap.js").read_text()
    assert (
        "import { drawLegend, groupHead, legendList, legendOpen, legendRow, legendToggle } from "
        '"../static/legend.js";' in js
    )
    assert "key: LEGEND_KEY," in js and "legendOpen(LEGEND_SHOW_KEY)" in js  # kept by legend.js
    assert 'const LEGEND_KEY = "osxp.live.mapLegend";' in js
    assert 'const LEGEND_SHOW_KEY = "osxp.live.mapLegendShow";' in js
    # the sharpness lines fold on their own, as "Show" does
    assert 'const LEGEND_SHARP_KEY = "osxp.live.mapLegendSharp";' in js
    assert "legendOpen(LEGEND_SHARP_KEY)" in js
    assert 'const SHOWN_KEY = "osxp.live.mapShown.";' in js
    toggles = js[js.index("  function layerToggles() {") :]
    toggles = toggles[: toggles.index("\n  }\n")]
    for layer in (
        "regions",
        "xplane",
        "xplane-missing",
        "own-osxp",
        "own-ortho4xp",
        "own-other",
        "own-mesh",
        "other-behind",
        "other-front",
        "route",
        "borders",
        "airports",
    ):
        assert f'toggle("{layer}", ' in toggles, layer
    assert "street" not in toggles
    live_js = (UI_DIR / "live.js").read_text()
    assert 'legend: $("map-legend")' in live_js
    # its clicks its own, not the map's under it (a square flipped); Build's legend unchanged
    assert ".live .map-wrap .map-legend { pointer-events: auto; }" in css
    osxp_css = (ui_dir() / "styles.css").read_text()
    plan_map = osxp_css[osxp_css.index("\n.plan-map {") :].split("}")[0]
    assert "z-index: 0;" in plan_map, "under its legend"
    build_legend = osxp_css[osxp_css.index("\n.map-legend {") :].split("}")[0]
    assert "pointer-events: none;" in build_legend


def test_on_x_plane_s_mesh_the_map_shades_its_scenery_and_where_no_mesh_is() -> None:
    """On X-Plane's own mesh (the running stream's, else as saved: the status's ``mesh``), the map
    shades the squares X-Plane's scenery covers and those with no mesh at all (GET map/xplane), as
    it shades Live's regions: zoomed out, each with a box under "Show" and its mark, the lines only
    when the map has such squares; drawn again as the mesh, the regions on the disk or the folders
    of other meshes change; on Live's own mesh, nothing of it."""
    js = (UI_DIR / "livemap.js").read_text()
    draw = js[js.index("  async function drawXplane() {") :]
    draw = draw[: draw.index("\n  }\n")]
    assert 'await api("map/xplane")' in draw and "renderLegend();" in draw
    toggles = js[js.index("  function layerToggles() {") :]
    toggles = toggles[: toggles.index("\n  }\n")]
    assert 'if (xplaneHas.covered) lines.push(toggle("xplane", "legend-xplane", ' in toggles
    assert (
        'if (xplaneHas.missing) lines.push(toggle("xplane-missing", "legend-xplane-missing", '
        in (toggles)
    )
    update = js[js.index("    update(status) {") :]
    assert 'const others = (status.settings?.other_meshes || []).join("|");' in update
    # drawn again when the chosen mesh's folder or its squares change too
    assert "const xplaneNow = `${status.mesh}|${regionsNow}|${others}|${chosen}`;" in update
    assert "status.settings?.mesh_folder" in update and "chosen_mesh?.squares" in update
    show = js[js.index("  function showRegions() {") :]
    show = show[: show.index("\n  }\n")]
    assert '["xplane", xplane], ["xplane-missing", missing]' in show and "REGIONS_MAX_ZOOM" in show
    css = (UI_DIR / "live.css").read_text()
    assert ".legend-xplane {" in css and ".legend-xplane-missing {" in css


def test_a_double_click_zooms_in_alone() -> None:
    """A double-click on a square of another tool's mesh zooms in, the square as it was: a click
    on one flips it after a wait, which a double-click cancels, both its clicks, which Leaflet
    sends as clicks too; a triple click's third click, after the double-click, flips nothing
    either. Once the first flipped it and the zoom put it in front."""
    js = (UI_DIR / "livemap.js").read_text()
    assert "const DOUBLE_CLICK_MS = 300;" in js
    click = js[js.index('  map.on("click", (ev) => {') :]
    click = click[: click.index('  map.on("dblclick", () => {')]
    assert "setTimeout(" in click and "DOUBLE_CLICK_MS" in click and "waiting.add(click)" in click
    assert click.index("setTimeout(") < click.index("onOther(square)")
    double = js[js.index('  map.on("dblclick", () => {') :]
    double = double[: double.index("\n  });\n")]
    assert "for (const click of waiting) clearTimeout(click);" in double
    # the second click waits too, and goes with the double-click; the third is left out
    assert "ev.originalEvent?.detail > 2) return;" in click
    assert click.index("detail > 2") < click.index("setTimeout(")


class FakeStreamer:
    """What the map reads of a running streamer: its textures built, versioned, and their facts."""

    def __init__(self) -> None:
        self.version, self.built = 1, dict(BUILT)
        self.copied = 0

    def facts_now(self):
        return dict(self.built), set(), {}

    def top_of(self, name: str) -> int:
        return -1 if name == LYON[1] else 0  # its file 8192 px, the others 4096

    def built_now(self, known: int = -1):
        if known == self.version:
            return self.version, None
        self.copied += 1
        return self.version, dict(self.built)


def test_the_map_reads_the_running_streamer(home: Path) -> None:
    control = LiveControl(
        echo=lambda _: None, lists=lambda root: (None, {}), checks=lambda: {"xplane": None}
    )
    streamer = FakeStreamer()
    control._attach(streamer)  # as session.follow does once the streamer runs
    view = (4.5, 45.3, 6.5, 46.5)
    got = control.built_in(*view)
    assert got["version"] == 1 and len(got["textures"]) == 4  # nothing on the disk: its memory
    under = control.textures_at(45.74, 4.95)  # the texture at 8192 px, from its memory
    assert [(t["px"], t["photos_zoom"]) for t in under] == [(8192, 17)]
    assert under[0]["bytes"] == texture_bytes(-1, -1)
    assert control.built_in(*view, known=1) == {"version": 1, "same": True}  # nothing new
    assert streamer.copied == 1  # "same" copies nothing
    streamer.built[LYON[2]], streamer.version = 0, 2  # one more built sharper
    got = control.built_in(*view, known=1)
    assert got["version"] == 2 and [r[4] for r in got["textures"]] == [18, 17, 16, 16]
    control._attach(None)  # stopped: the record on the disk again
    assert "version" not in control.built_in(*view)


def test_requests_arriving_together_share_the_same_checks(home: Path) -> None:
    made, together = [], threading.Barrier(4)

    def checks() -> dict:
        made.append(1)
        time.sleep(0.2)  # long enough for the other requests to arrive
        return {"xplane": None}

    control = LiveControl(echo=lambda _: None, lists=lambda root: (None, {}), checks=checks)

    def ask(request: Callable[[], object]) -> object:
        together.wait(10)
        return request()

    requests = [control.checks, control.own_tiles, control.other_squares, control.checks]
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(ask, requests))
    assert len(made) == 1 and answers == [{"xplane": None}, [], [], {"xplane": None}]
    control.checks(fresh=True)
    assert len(made) == 2  # fresh always makes them again


def test_a_change_during_the_checks_is_seen_by_the_next_status(home: Path) -> None:
    made = []

    def checks() -> dict:
        made.append(1)
        if len(made) < 3:
            control.checks_changed()  # a change while they are made
        return {"xplane": None, "made": len(made)}

    control = LiveControl(echo=lambda _: None, lists=lambda root: (None, {}), checks=checks)
    assert [control.checks()["made"] for _ in range(4)] == [1, 2, 3, 3]
    control.checks_changed()
    assert control.checks()["made"] == 4


def test_the_streamer_counts_its_changes(tmp_path: Path) -> None:
    from live_helpers import NAMES, FakeDownloader, make_source
    from orthostudio.live.cache import ChunkCache
    from orthostudio.live.streamer import Streamer

    pack = tmp_path / "pack"
    set_up(make_source(tmp_path, textures=NAMES), pack, log=lambda _: None)
    s = Streamer(
        pack,
        ChunkCache(tmp_path / "c.sqlite"),
        FakeDownloader,
        log=lambda _: None,
    )
    try:
        version, built = s.built_now()
        assert built == {}
        assert s.built_now(version) == (version, None)

        class Done:
            def result(self):
                return None

        s._finished(Done(), f"{NAMES[0]}.dds", 0)  # a texture built
        after, built = s.built_now(version)
        assert after == version + 1 and built == {f"{NAMES[0]}.dds": 0}
    finally:
        s.cache.close()
