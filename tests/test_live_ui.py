# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The Live window: its settings beside the switch, its stream's states, its API and its page."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
import tomllib
from pathlib import Path
from typing import Any, ClassVar

import pytest
from pydantic import ValidationError

import test_api_fakes as fakes
from live_helpers import make_source, save_settings, set_up
from orthostudio.live import api as api_module
from orthostudio.live import control as control_module
from orthostudio.live import enabled, session, settings_file, sourcetest
from orthostudio.live.control import IDLE, LEAVING, STREAMING, LiveControl
from orthostudio.live.settings import (
    LiveSettings,
    SettingsFileError,
    load_settings,
)
from orthostudio.live.streamer import HELD_FRESH_S, Arrival, Streamer, progress_report
from orthostudio.live.web import UI_DIR, create_live_app
from test_api_fakes import client_for

anyio_backend = fakes.anyio_backend


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    return tmp_path / "home"


# --- settings -----------------------------------------------------------------------------------


def test_the_settings_go_beside_the_switch(home: Path) -> None:
    settings_file().write_text("enabled = true\n")
    assert load_settings() == LiveSettings()
    save_settings(LiveSettings(disk_gb=50, provider="Arc"))
    saved = tomllib.loads(settings_file().read_text())
    assert saved["enabled"] is True  # the switch, as it was
    assert saved["stream"]["disk_gb"] == 50
    assert enabled()
    assert load_settings().disk_gb == 50
    assert load_settings().provider == "Arc"


def test_a_wrong_value_costs_itself_only(home: Path) -> None:
    settings_file().write_text('[stream]\ndisk_gb = -3\nprovider = "Arc"\n')
    got = load_settings()
    assert got.disk_gb == LiveSettings().disk_gb
    assert got.provider == "Arc"


def test_the_test_of_the_8192_px_is_off_until_ticked(home: Path) -> None:
    assert LiveSettings().tint_8192 is False
    assert not control_module.options_for(LiveSettings()).tint_8192
    assert control_module.options_for(LiveSettings(tint_8192=True)).tint_8192


def test_the_mesh_setting_of_before_is_left_aside(home: Path) -> None:
    """The Settings' Mesh New / Old of the Lives that kept an old mesh: left aside as it is read,
    a wrong value of the mesh setting of now (Live's own or X-Plane's), the rest kept, and gone
    from the file at the next save. Live streams onto the host's latest mesh alone."""
    settings_file().write_text('[stream]\nmesh = "old"\nprovider = "Arc"\n')
    assert load_settings().provider == "Arc" and load_settings().mesh == "live"
    save_settings(load_settings())
    assert tomllib.loads(settings_file().read_text())["stream"]["mesh"] == "live"


def test_the_night_lights_normal_until_chosen(home: Path) -> None:
    assert LiveSettings().night and LiveSettings().night_light == "normal"
    assert control_module.options_for(LiveSettings()).night_light == "normal"
    assert control_module.options_for(LiveSettings(night_light="soft")).night_light == "soft"
    settings_file().write_text('[stream]\nnight_light = "blinding"\nprovider = "Arc"\n')
    assert load_settings().night_light == "normal"  # a wrong value costs itself only


def test_one_disk_space_shared_and_the_two_of_before(home: Path) -> None:
    """One space, as AutoOrtho's cache: half for the textures built, half for the downloaded
    imagery. A file from before, with two spaces, keeps as much as it gave: their sum."""
    space = LiveSettings(disk_gb=40)
    assert (space.textures_gb, space.imagery_gb) == (20, 20)
    settings_file().write_text("[stream]\ndisk_budget_gb = 20\ncache_budget_gb = 20\n")
    assert load_settings().disk_gb == 40
    settings_file().write_text("[stream]\ncache_budget_gb = 30\n")  # the other one's default
    assert load_settings().disk_gb == 50
    settings_file().write_text("[stream]\ndisk_budget_gb = -3\ncache_budget_gb = 40\n")
    assert load_settings().disk_gb == 60  # a wrong one counts as its default, 20
    save_settings(load_settings())  # saved once: one space only in the file
    written = tomllib.loads(settings_file().read_text())["stream"]
    assert written["disk_gb"] == 60 and "disk_budget_gb" not in written


def test_the_start_choice_gone(home: Path) -> None:
    """The start modes went once every file had its size from the start: X-Plane waits for the
    8192 px around the aircraft at every start. A file's start mode is left out, the rest kept,
    and it is gone from the file once saved."""
    settings_file().write_text('[stream]\nstart_mode = "normal"\nmax_zoom = 17\n')
    settings = load_settings()
    assert settings.max_zoom == 17 and "start_mode" not in settings.model_dump()
    save_settings(settings)
    assert "start_mode" not in tomllib.loads(settings_file().read_text())["stream"]


def test_an_unknown_source_is_bing(home: Path) -> None:
    """A source of the user's removed from OrthoStudio XP since: Live goes back to Bing Maps."""
    settings_file().write_text('[stream]\nprovider = "Gone"\n')
    assert load_settings().provider == "BI"


def test_a_file_that_does_not_parse_is_left_alone(home: Path) -> None:
    settings_file().write_text("enabled = [broken\n")
    assert load_settings() == LiveSettings()
    with pytest.raises(SettingsFileError):
        save_settings(LiveSettings())
    assert settings_file().read_text() == "enabled = [broken\n"


# --- Live's folder ------------------------------------------------------------------------------


def test_live_keeps_its_folder_when_osxp_data_moves(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OrthoStudio XP's data folder moved to a disk for tests: Live's pack stays where it is
    (a user, 2026-09-27)."""
    from orthostudio.live.pack import default_cache_path, default_pack_dir, live_root

    monkeypatch.setenv("OSXP_DATA_DIR", str(tmp_path / "external"))
    assert live_root() == home / "live"
    assert default_pack_dir() == home / "live" / "pack"
    save_settings(LiveSettings(folder=str(tmp_path / "chosen")))
    assert live_root() == tmp_path / "chosen"
    assert default_cache_path() == tmp_path / "chosen" / "chunks.sqlite"


def test_a_folder_that_cannot_hold_the_pack(tmp_path: Path) -> None:
    from orthostudio.live.pack import FolderError, check_folder

    with pytest.raises(FolderError, match="not a full path"):
        check_folder(Path("live"))
    with pytest.raises(FolderError, match="plugged in"):
        check_folder(tmp_path / "unplugged" / "live")  # never made on the computer's own disk
    (tmp_path / "a-file").write_text("")
    with pytest.raises(FolderError, match="a file"):
        check_folder(tmp_path / "a-file")
    scenery = tmp_path / "X-Plane 12" / "Custom Scenery"
    scenery.mkdir(parents=True)
    with pytest.raises(FolderError, match="Custom Scenery"):
        check_folder(scenery / "live", custom_scenery=scenery)
    assert not (tmp_path / "live").exists()
    assert check_folder(tmp_path / "live", create=True) == tmp_path / "live"  # APFS here
    assert (tmp_path / "live").is_dir()
    assert list((tmp_path / "live").iterdir()) == []  # the probe cleaned up


def test_a_start_refused_beside_another_program_streaming_ortho(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """XPME or AutoOrtho running: one program only may stream ortho to X-Plane."""
    from live_helpers import make_xplane

    monkeypatch.setattr(session, "xplane_running", lambda: False)
    xp = make_xplane(tmp_path)
    for others, said in (
        (["XPME"], "XPME is running: quit it first"),
        (["XPME", "AutoOrtho"], "XPME and AutoOrtho are running: quit them first"),
        (["another streamer"], "Another streamer is running: quit it first"),  # never named
    ):
        monkeypatch.setattr(session, "ortho_streamers", lambda _xp, others=others: others)
        with pytest.raises(session.RefusedError, match=said):
            session.prepare(session.Options(xplane=xp), log=lambda _: None)
    assert not (xp / "Custom Scenery" / "z_osxp_live").exists()  # nothing installed


def test_a_start_refused_without_the_levels_library(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No texture can be built without it: the start says what to do, before installing
    anything."""
    from live_helpers import make_xplane
    from orthostudio.live import imaging

    def missing() -> None:
        raise RuntimeError("Live's levels library is missing: install OrthoStudio XP again")

    monkeypatch.setattr(session, "xplane_running", lambda: False)
    monkeypatch.setattr(imaging, "check_levels", missing)
    xp = make_xplane(tmp_path)
    with pytest.raises(session.RefusedError, match="levels library is missing"):
        session.prepare(session.Options(xplane=xp), log=lambda _: None)
    assert not (xp / "Custom Scenery" / "z_osxp_live").exists()  # nothing installed


def test_a_start_refused_while_the_folder_is_not_there(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from live_helpers import make_xplane

    monkeypatch.setattr(session, "xplane_running", lambda: False)
    save_settings(LiveSettings(folder=str(tmp_path / "unplugged" / "live")))
    xp = make_xplane(tmp_path)
    with pytest.raises(session.RefusedError, match=r"Live's folder: .*plugged in"):
        session.prepare(session.Options(xplane=xp), log=lambda _: None)
    assert not (xp / "Custom Scenery" / "z_osxp_live").exists()  # nothing installed


# --- the stream's states ------------------------------------------------------------------------


def checks(**changed: Any):
    base = {
        "supported": True,
        "xplane": "/X-Plane 12",
        "xplane_problem": None,
        "xplane_running": False,
        "mesh": "/mesh",
        "mesh_found": True,
        "region_ready": True,
        "autoortho_mounted": False,
        "ortho_streamers": [],
        "installed": False,
        "plugin": "ready",
        "folder": "/Live",
        "folder_default": "/Live",
        "folder_problem": None,
        "textures_bytes": 2_500_000_000,
        "imagery_bytes": 900_000_000,
    }
    base.update(changed)
    return lambda: dict(base)


REPORT = {
    "data": "none",
    "aircraft": None,
    "camera_km": None,
    "start": None,
    "mbs": 0.0,
    "streamer": {},
}


class FakeStream:
    """The session's steps, without X-Plane: prepare, follow until stopped, finish."""

    def __init__(
        self, *, refuse: str | None = None, crash: str | None = None, report: dict = REPORT
    ) -> None:
        self.refuse, self.crash, self.report = refuse, crash, report
        self.options: session.Options | None = None
        self.finished: list[Path] = []
        self.gave_up: bool | None = None
        self.done: list[str] = []  # deleted, launched

    def prepare(self, options: session.Options, log) -> session.Prepared:
        self.options = options
        if self.refuse:
            raise session.RefusedError(self.refuse)
        log("prepared")
        return session.Prepared(Path("/X-Plane 12"), Path("/pack"), None, None)

    def follow(
        self,
        prepared,
        options,
        log,
        *,
        should_stop,
        report,
        stop_hint,
        language,
        attach,
        departure=lambda: None,
        jump=lambda: None,
        standby=lambda: None,
    ) -> None:
        self.language = language
        self.departure = departure  # what the window asks to prepare, taken by the loop
        self.jump = jump  # the window's jump, taken by the loop
        self.standby = standby  # the window's Pause or Resume, taken by the loop
        report(self.report)
        if self.crash:
            raise RuntimeError(self.crash)
        while not should_stop():
            time.sleep(0.01)

    def finish(self, xplane: Path, log, *, hint: str, give_up) -> bool:
        self.finished.append(xplane)
        if control_module.xplane_running():
            while not give_up():
                time.sleep(0.01)
            self.gave_up = True
            return False
        return True


def control_for(stream: FakeStream, **changed: Any) -> LiveControl:
    return LiveControl(
        resolve=lambda text: {"LFMN": (43.6584, 7.2159)}.get(text) or _unknown(text),
        simbrief=lambda user: (fakes_plan("LFMN-LFPG"), ""),
        prepare=stream.prepare,
        follow=stream.follow,
        finish=stream.finish,
        uninstall=lambda xplane, log: log("uninstalled"),
        forget_textures=lambda pack, log: stream.done.append("textures"),
        forget_imagery=lambda log: stream.done.append("imagery"),
        launch=lambda xplane: stream.done.append(f"launched {xplane}"),
        checks=checks(**changed),
        settings=lambda: LiveSettings(disk_gb=66),
        echo=lambda _: None,
        lists=lambda root: (None, {}),  # never the host from a test
    )


def _unknown(text: str):
    raise ValueError(f"X-Plane knows no airport {text}")


def fakes_plan(name: str):
    from orthostudio.live.flightplan import FlightPlan

    return FlightPlan(name, [(43.6584, 7.2159), (49.0097, 2.5479)])


def wait_for(predicate, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


def test_start_stream_stop(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    stream = FakeStream()
    c = control_for(stream)
    assert c.start()
    assert not c.start()  # one stream at a time
    wait_for(lambda: c.state == STREAMING)
    status = c.status()
    assert status["stream"] == REPORT
    assert status["api"] == control_module.API
    assert stream.options is not None
    assert not stream.options.fresh  # the window never starts from scratch: its trash deletes first
    assert stream.options.disk_budget_gb == 33  # the window's, halved
    assert stream.options.cache_budget_gb == 33
    assert stream.options.camera_reach_km == 0.0  # sharp that much farther for external views
    assert status["log_file"] is None  # no LogLive.txt for this window
    assert status["platform"] in ("mac", "win", "lin")
    assert status["user_home"] == str(Path.home())
    c.log_file = Path("/X-Plane 12/LogLive.txt")
    assert c.status()["log_file"] == str(Path("/X-Plane 12/LogLive.txt"))
    c.stop()
    assert c.wait_idle(5)
    assert stream.finished == [Path("/X-Plane 12")]  # the pack comes out
    assert c.status()["stream"] is None
    assert "prepared" in [line["text"] for line in c.log_after(0)["lines"]]
    assert c.start()  # and again
    c.stop()
    assert c.wait_idle(5)


def test_a_stop_while_preparing_gives_the_plugins_port_back(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orthostudio.live.gate import Gate

    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    stream = FakeStream()
    c = control_for(stream)
    gates: list[Gate] = []

    def prepare(options: session.Options, log) -> session.Prepared:
        gate = Gate(home, None, port=0)  # Live's real gate, on a free port
        gates.append(gate)
        c.stop()  # Stop pressed while the start is being prepared
        return session.Prepared(Path("/X-Plane 12"), Path("/pack"), gate, None)

    c._prepare = prepare
    assert c.start()
    assert c.wait_idle(5)
    assert gates[0].sock.fileno() == -1  # closed: the next Start can take the port


def test_refused_before_anything_is_installed(home: Path) -> None:
    stream = FakeStream(refuse="AutoOrtho is mounted: quit it first")
    c = control_for(stream)
    assert c.start()
    assert c.wait_idle(5)
    assert c.status()["error"] == "AutoOrtho is mounted: quit it first"
    assert stream.finished == []  # nothing was installed, nothing to take out


def test_a_streamer_that_stops_on_an_error(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    stream = FakeStream(crash="dictionary changed size during iteration")
    c = control_for(stream)
    assert c.start()
    assert c.wait_idle(5)
    assert c.status()["error"] == "RuntimeError: dictionary changed size during iteration"
    text = "\n".join(line["text"] for line in c.log_after(0)["lines"])
    assert "the streamer stopped:" in text and "Traceback" in text
    assert stream.finished  # installed: taken out all the same


def test_stopped_while_xplane_runs(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """X-Plane reads the pack: the stream waits for it to quit, unless left installed."""
    monkeypatch.setattr(control_module, "xplane_running", lambda: True)
    stream = FakeStream()
    c = control_for(stream, xplane_running=True, installed=True)
    assert c.start()
    wait_for(lambda: c.state == STREAMING)
    c.stop()
    wait_for(lambda: c.state == LEAVING)
    c.leave()
    assert c.wait_idle(5)
    assert stream.gave_up
    assert any("stays installed" in line["text"] for line in c.log_after(0)["lines"])


def test_busy_while_a_stream_is_on_its_way(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """What keeps the app's Live from going once its page is closed (orthostudio.live.web)."""
    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    c = control_for(FakeStream())
    assert not c.busy()
    assert c.start()
    assert c.busy()
    c.stop()
    assert c.wait_idle(5) and not c.busy()


def test_the_app_s_update_asks_live_to_quit(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Windows installer asks Live to go before it replaces or removes the files
    (tools/package/stop_running.pas): at once while no stream feeds a running X-Plane, the pack
    coming out; while one does, not unless forced, and then without waiting for X-Plane, which
    flies on over what is built, the pack staying installed."""
    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    c = control_for(FakeStream())
    assert c.quit() and c.leaving_for == "quit"  # nothing streams
    stream = FakeStream()
    c = control_for(stream)
    assert c.start()
    wait_for(lambda: c.state == STREAMING)
    assert c.quit()  # X-Plane does not run
    assert c.wait_idle(5) and stream.finished == [Path("/X-Plane 12")] and not stream.gave_up

    monkeypatch.setattr(control_module, "xplane_running", lambda: True)
    stream = FakeStream()
    c = control_for(stream, xplane_running=True, installed=True)
    assert c.start()
    wait_for(lambda: c.state == STREAMING)
    assert not c.quit()  # X-Plane flies with it
    assert c.state == STREAMING and c.leaving_for is None
    assert c.quit(force=True) and c.leaving_for == "quit"
    assert c.wait_idle(5) and stream.gave_up  # the pack stays installed


def test_a_pack_left_installed_comes_out_once_xplane_has_quit(home: Path) -> None:
    c = control_for(FakeStream(), xplane_running=True, installed=True)
    assert not c.uninstall()  # X-Plane reads it
    c = control_for(FakeStream(), xplane_running=False, installed=True)
    assert c.uninstall()
    assert c.log_after(0)["lines"][-1]["text"] == "uninstalled"


def test_delete_only_while_nothing_streams(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    stream = FakeStream()
    c = control_for(stream)
    c.delete(textures=True, imagery=False)
    c.delete(textures=False, imagery=True)
    assert stream.done == ["textures", "imagery"]
    assert c.state == IDLE
    assert c.start()
    wait_for(lambda: c.state == STREAMING)
    with pytest.raises(session.RefusedError, match="stop it first"):
        c.delete(textures=True, imagery=True)
    c.stop()
    assert c.wait_idle(5)
    assert stream.done == ["textures", "imagery"]


def test_xplane_starts_only_once_live_is_ready(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    stream = FakeStream()
    c = control_for(stream)
    with pytest.raises(session.RefusedError, match="not ready"):
        c.launch_xplane()  # the pack and the plugin are not in X-Plane yet
    assert c.start()
    wait_for(lambda: c.state == STREAMING)
    c.launch_xplane()
    assert stream.done == [f"launched {Path('/X-Plane 12')}"]
    c.stop()
    assert c.wait_idle(5)
    running = control_for(FakeStream(), xplane_running=True)
    running._state = STREAMING
    with pytest.raises(session.RefusedError, match="running already"):
        running.launch_xplane()

    c.stop()
    assert c.wait_idle(5)


def test_the_window_reads_the_regions_into_their_lists_as_it_opens(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In the background, X-Plane or not; what goes wrong there is said, and a start lists what
    is left."""
    asked: list[Any] = []

    def no_xplane(explicit: Path | None) -> Path:
        raise session.RefusedError("no X-Plane here")

    monkeypatch.setattr(session, "xplane_dir", no_xplane)
    monkeypatch.setattr(session, "keep_region_lists", lambda xp, log: asked.append(xp))
    LiveControl(checks=checks(), echo=lambda _: None).keep_region_lists_aside().join(5)
    assert asked == [None]

    def broken(xp: Path | None, log: Any) -> None:
        raise OSError("the disk went away")

    monkeypatch.setattr(session, "keep_region_lists", broken)
    lines: list[str] = []
    LiveControl(checks=checks(), echo=lines.append).keep_region_lists_aside().join(5)
    assert lines == ["the regions could not be read into their lists: the disk went away"]


def test_the_log_after_a_line(home: Path) -> None:
    c = control_for(FakeStream())
    c.log("one\ntwo")
    c.log("three")
    got = c.log_after(1)
    assert [line["text"] for line in got["lines"]] == ["two", "three"]
    assert got["seq"] == 3


# --- what the streamer reports ------------------------------------------------------------------


def test_the_status_line_and_the_window_read_the_same_figures(tmp_path: Path) -> None:
    from orthostudio.live.cache import ChunkCache
    from orthostudio.live.evict import texture_bytes

    names = ("23296_33152_BI16",)
    pack = tmp_path / "pack"
    set_up(make_source(tmp_path, tile=(45, 6), textures=names), pack, log=lambda _: None)
    cache = ChunkCache(tmp_path / "c.sqlite")
    try:
        s = Streamer(pack, cache, lambda on_piece: None, log=lambda _: None)
        s.built = {f"{names[0]}.dds": 0}
        s.done[0] = 1
        snap = s.snapshot()
        assert snap["first_level"] == -1  # 8192 px, one zoom above the mesh's
        assert snap["built"] == [0, 1, 0, 0, 0, 0]
        assert snap["disk_bytes"] == texture_bytes(0)
        assert "late 0 | queue empty," in s.status()
        assert "built 4096 px: 1 |" in s.status()
        arrival = Arrival(45.5, 6.5, "LFLL runway 17R", "click", time.time() - 12)
        arrival.told_wait = time.time()  # Live told X-Plane to wait, just now
        values = {"lat": 45.7, "lon": 5.1, "alt_m": 250.0, "gs_ms": 0.0, "trk_deg": 275.5}
        now = time.time()
        report = progress_report(s, values, arrival, now, last_packet=now - 60, mbs=15.5)
        assert report["aircraft"]["hdg"] == 275.5  # no heading said: the track
        values["hdg_deg"] = 90.0  # a drone's aircraft: no speed, its track left behind
        report = progress_report(s, values, arrival, now, last_packet=now - 60, mbs=15.5)
        assert report["aircraft"]["hdg"] == 90.0  # the map points it as X-Plane does
        json.dumps(report)  # what the page gets
        assert report["data"] == "stale"  # X-Plane stopped sending: it loads the flight
        assert report["start"]["held"] and report["start"]["name"] == "LFLL runway 17R"
        later = now + HELD_FRESH_S  # no more asks: X-Plane went, or quit
        assert not progress_report(s, values, arrival, later, now - 60, 15.5)["start"]["held"]
        assert report["start"]["seconds"] == pytest.approx(12, abs=1)
        assert report["aircraft"]["alt_ft"] == pytest.approx(820, abs=1)
        assert report["streamer"] == s.snapshot()
    finally:
        cache.close()


# --- the API ------------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_the_page_s_status_is_its_sign_of_life_and_front_shows_it(home: Path) -> None:
    """Each status the page asks for (every second) says it is open (``seen``: in the browser,
    the app's Live goes a while after the last); ``front`` shows the page wherever it is (in the
    browser: opened again)."""
    seen, fronts = [], []
    c = control_for(FakeStream())
    app = create_live_app(c, seen=lambda: seen.append(1), front=lambda: fronts.append(1))
    async with client_for(app) as client:
        assert (await client.get("/api/live/status")).status_code == 200
        assert (await client.get("/api/live/status")).status_code == 200
        assert (await client.post("/api/live/front", json={})).status_code == 200
        assert (await client.post("/api/live/presence")).status_code == 200  # the welcome page
    assert len(seen) == 3 and fronts == [1]
    welcome = (UI_DIR / "welcome.js").read_text(encoding="utf-8")
    assert 'fetch("api/live/presence", { method: "POST" })' in welcome


@pytest.mark.anyio
async def test_the_installer_s_quit(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """What the Windows installer sends (stop_running.pas): ``{}``, then ``{"force": true}`` once
    the user said to go on while X-Plane flies with Live."""
    monkeypatch.setattr(control_module, "xplane_running", lambda: True)
    stream = FakeStream()
    c = control_for(stream, xplane_running=True, installed=True)
    async with client_for(create_live_app(c)) as client:
        assert c.start()
        wait_for(lambda: c.state == STREAMING)
        assert (await client.post("/api/live/quit", json={})).status_code == 409
        assert c.state == STREAMING
        assert (await client.post("/api/live/quit", json={"force": True})).status_code == 202
        assert c.wait_idle(5) and c.leaving_for == "quit" and stream.gave_up


@pytest.mark.anyio
async def test_the_page_and_its_api(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    settings_file().write_text("enabled = true\n")
    c = control_for(FakeStream())
    c._settings = load_settings  # the file, through the API
    async with client_for(create_live_app(c)) as client:
        page = await client.get("/")
        assert page.status_code == 200 and "live/live.js" in page.text
        for path in ("/live/live.js", "/live/strings.js", "/live/live.css", "/static/styles.css"):
            assert (await client.get(path)).status_code == 200, path
        # OrthoStudio XP's find bar, text size and settings search, loaded by the page as they are
        for name in ("find.js", "zoom.js", "i18n.js", "settings.js"):
            assert (await client.get(f"/static/{name}")).status_code == 200, name
        assert 'id="settings-search"' in page.text and 'id="find-bar"' in page.text
        # two screens, as OrthoStudio XP's; the imagery source on Live's, before Start
        html = page.text
        assert 'id="screen-live"' in html and 'id="screen-settings"' in html
        assert html.index('id="set-provider"') < html.index('id="start-btn"')
        assert html.index('id="set-provider"') < html.index('id="screen-settings"')
        status = (await client.get("/api/live/status")).json()
        assert status["state"] == IDLE and status["checks"]["plugin"] == "ready"
        assert (await client.post("/api/live/start")).status_code == 202
        assert (await client.post("/api/live/start", json={})).status_code == 409
        wait_for(lambda: c.state == STREAMING)
        assert (await client.post("/api/live/stop")).status_code == 202
        assert c.wait_idle(5)

        saved = await client.put("/api/live/settings", json={"disk_gb": 60})
        assert saved.status_code == 200 and saved.json()["disk_gb"] == 60
        assert tomllib.loads(settings_file().read_text())["enabled"] is True
        wrong = await client.put("/api/live/settings", json={"disk_gb": 0})
        assert wrong.status_code == 422 and wrong.json()["detail"].startswith("disk_gb: ")
        assert load_settings().disk_gb == 60
        relative = await client.put("/api/live/settings", json={"folder": "Live"})
        said = relative.json()["detail"]  # the validator's own words, no field name nor prefix
        assert relative.status_code == 422 and said.startswith("A full path is needed, such as ")
        empty = await client.put("/api/live/settings", json={"mesh": "folder", "mesh_folder": ""})
        assert empty.status_code == 422
        assert empty.json()["detail"] == "Another tool's mesh chosen: choose its folder"
        away = await client.put("/api/live/settings", json={"folder": str(home / "no" / "disk")})
        assert away.status_code == 422 and "plugged in" in away.json()["detail"]
        chosen = await client.put("/api/live/settings", json={"folder": str(home / "Live")})
        assert chosen.status_code == 200 and chosen.json()["folder"] == str(home / "Live")
        assert load_settings().disk_gb == 60  # the rest as it was
        # the setting own_tiles moves Live's line once, the rest of the settings never
        moved: list[str] = []
        monkeypatch.setattr(api_module, "move_live", lambda xp, own_tiles: moved.append(own_tiles))
        monkeypatch.setattr(session, "xplane_dir", lambda _: home)
        assert (await client.put("/api/live/settings", json={"own_tiles": "under"})).is_success
        assert (await client.put("/api/live/settings", json={"own_tiles": "under"})).is_success
        assert (await client.put("/api/live/settings", json={"disk_gb": 70})).is_success
        assert moved == ["under"]
        # the night lights' strength goes to the tiles built with theirs, at once
        from orthostudio.pipeline import night as build_night
        from orthostudio.textures.ter import LUMINANCE

        given: list[int] = []
        monkeypatch.setattr(build_night, "library_strength", lambda lum: given.append(lum) or 2)
        assert (await client.put("/api/live/settings", json={"night_light": "soft"})).is_success
        assert (await client.put("/api/live/settings", json={"night_light": "soft"})).is_success
        assert (await client.put("/api/live/settings", json={"night": False})).is_success
        assert (await client.put("/api/live/settings", json={"night_light": "strong"})).is_success
        assert (await client.put("/api/live/settings", json={"disk_gb": 80})).is_success
        assert given == [LUMINANCE["soft"], 0]  # Live's soft, then its lights off


@pytest.mark.anyio
async def test_the_buttons_of_the_page(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Delete, Start X-Plane, the sources' list, the folder's dialog and the Finder."""
    import orthostudio.fsutil as fsutil

    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    asked, shown = [], []

    def dialog(prompt: str, start: Path | None) -> Path:
        asked.append(prompt)
        return tmp_path

    monkeypatch.setattr(fsutil, "choose_folder", dialog)
    monkeypatch.setattr(fsutil, "reveal_in_file_manager", shown.append)
    stream = FakeStream()
    c = control_for(stream)
    async with client_for(create_live_app(c)) as client:
        deleted = await client.post("/api/live/delete", json={"textures": True, "imagery": True})
        assert deleted.status_code == 200 and stream.done == ["textures", "imagery"]
        early = await client.post("/api/live/launch-xplane")
        assert early.status_code == 409 and "not ready" in early.json()["detail"]
        sources = (await client.get("/api/live/providers")).json()
        assert sources[0]["code"] == "BI" and any(p["extent"] == "Spain" for p in sources)
        chosen = await client.post("/api/live/choose-folder", json={"prompt": "Live's folder"})
        assert chosen.json() == {"path": str(tmp_path)} and asked == ["Live's folder"]
        revealed = await client.post("/api/live/reveal", json={"path": str(tmp_path)})
        assert revealed.status_code == 200 and shown == [tmp_path]
        gone = await client.post("/api/live/reveal", json={"path": str(tmp_path / "gone")})
        assert gone.status_code == 404


@pytest.mark.anyio
async def test_a_source_is_tested_while_live_is_stopped(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = []

    def tried(p, at):
        asked.append((p.code, at))
        return {"answer": "fast"}

    monkeypatch.setattr(sourcetest, "try_source", tried)
    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    c = control_for(FakeStream())
    source = {"code": "Arc", "at": [43.66, 7.21]}
    async with client_for(create_live_app(c)) as client:

        async def test(body: dict) -> Any:
            return await client.post("/api/live/sources/test", json=body)

        assert (await test(source)).json() == {"answer": "fast"}
        assert (await test({"code": "BI"})).status_code == 200
        assert (await test({"code": "GONE"})).status_code == 404
        assert c.start()
        wait_for(lambda: c.state == STREAMING)
        assert (await test(source)).status_code == 409
        c.stop()
        assert c.wait_idle(5)
    assert asked == [("Arc", (43.66, 7.21)), ("BI", None)]


def test_a_departure_prepared_before_x_plane_loads_it(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window's "Preload" starts Live when it is idle, tells it once while it streams, and says
    when X-Plane does not know the airport."""
    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    stream = FakeStream()
    c = control_for(stream)
    assert c.prepare_departure("  ") == ("empty", "no departure given")
    assert c.prepare_departure("lfxx")[0] == "unknown"
    assert c.prepare_departure(" lfmn ") == (43.6584, 7.2159)  # idle: Live starts, building there
    wait_for(lambda: c.state == STREAMING)
    assert stream.options.start == "LFMN"
    assert c.prepare_departure("LFMN") == (43.6584, 7.2159)  # streaming: the loop takes it, once
    assert stream.departure() == (43.6584, 7.2159, "LFMN")
    assert stream.departure() is None
    c.stop()
    assert c.wait_idle(5.0)


def test_a_jump_asked_while_streaming_is_taken_once(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window's jump (orthostudio.live.jump): refused while Live does not stream or for a
    kind it does not know; handed to the loop once while it streams."""
    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    stream = FakeStream()
    c = control_for(stream)
    assert c.ask_jump("tod")[0] == "busy"  # idle
    assert c.start()
    wait_for(lambda: c.state == STREAMING)
    assert c.ask_jump("warp")[0] == "unknown"
    assert c.ask_jump("minutes", 16) is True
    assert stream.jump() == ("minutes", 16)
    assert stream.jump() is None
    c.stop()
    assert c.wait_idle(5.0)


def test_a_pause_asked_while_streaming_is_taken_once(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window's Pause and Resume (Streamer.begin_standby): refused while Live does not stream;
    handed to the loop once while it streams, which says how it goes in its report."""
    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    stream = FakeStream()
    c = control_for(stream)
    assert c.ask_standby(True)[0] == "busy"  # idle
    assert c.start()
    wait_for(lambda: c.state == STREAMING)
    assert c.ask_standby(True) is True
    assert stream.standby() is True
    assert stream.standby() is None
    assert c.ask_standby(False) is True
    assert stream.standby() is False
    c.stop()
    assert c.wait_idle(5.0)


@pytest.mark.anyio
async def test_the_window_pauses_live(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    stream = FakeStream()
    c = control_for(stream)
    async with client_for(create_live_app(c)) as client:
        idle = await client.post("/api/live/standby", json={"on": True})
        assert idle.status_code == 409 and "not streaming" in idle.json()["detail"]
        assert c.start()
        wait_for(lambda: c.state == STREAMING)
        asked = await client.post("/api/live/standby", json={"on": True})
        assert asked.status_code == 202 and asked.json() == {"state": STREAMING}
        assert stream.standby() is True
        assert (await client.post("/api/live/standby", json={})).status_code == 422
        c.stop()
        assert c.wait_idle(5)


def test_the_departure_offered_is_the_last_simbrief_plan_s(home: Path) -> None:
    """Asked of simbrief.com only with a SimBrief name in Live's settings, at most every
    SUGGEST_S."""
    asked: list[str] = []

    def simbrief(user: str):
        asked.append(user)
        return fakes_plan("LFMN-LFPG"), ""

    c = control_for(FakeStream())
    c._simbrief = simbrief
    assert c.departure_suggestion() == {}  # no SimBrief name: nothing asked
    c._settings = lambda: LiveSettings(disk_gb=66, simbrief_user="pilot")
    plan = {
        "icao": "LFMN", "plan": "LFMN-LFPG", "briefing": "LFMN-LFPG",
        "coordinates": [43.6584, 7.2159],
    }  # fmt: skip
    assert c.departure_suggestion() == plan
    assert c.departure_suggestion() == plan
    assert c.departure_suggestion(fresh=True) == plan  # the window looking for a new plan...
    assert asked == ["pilot"]
    c._suggested = (c._suggested[0] - control_module.FRESH_S, *c._suggested[1:])
    assert c.departure_suggestion() == plan  # ... asked again after FRESH_S, not SUGGEST_S
    assert asked == ["pilot"]
    assert c.departure_suggestion(fresh=True) == plan
    assert asked == ["pilot", "pilot"]
    # the plan line's button: at once, though asked a moment ago, but not more than every NOW_S
    assert c.departure_suggestion(now=True) == plan
    assert asked == ["pilot", "pilot"]
    c._suggested = (c._suggested[0] - control_module.NOW_S, *c._suggested[1:])
    assert c.departure_suggestion(now=True) == plan
    assert asked == ["pilot", "pilot", "pilot"]


def test_a_new_simbrief_plan_is_another_briefing(home: Path) -> None:
    """The same route planned again is another plan: the window offers it (its briefing)."""
    from orthostudio.live.flightplan import FlightPlan

    briefings = iter(["101", "102"])

    def simbrief(user: str):
        return FlightPlan("LFBO-LFMN", [(43.6, 1.4), (43.7, 7.2)], next(briefings)), ""

    c = control_for(FakeStream())
    c._simbrief = simbrief
    c._settings = lambda: LiveSettings(disk_gb=66, simbrief_user="pilot")
    assert c.departure_suggestion()["briefing"] == "101"
    c._suggested = (c._suggested[0] - control_module.FRESH_S, *c._suggested[1:])
    assert c.departure_suggestion(fresh=True) == {
        "icao": "LFBO", "plan": "LFBO-LFMN", "briefing": "102", "coordinates": [43.6, 1.4],
    }  # fmt: skip


@pytest.mark.anyio
async def test_the_window_is_told_where_the_last_plan_starts(home: Path) -> None:
    c = control_for(FakeStream())
    c._simbrief = lambda user: (fakes_plan("LFMN-LFPG"), "")
    c._settings = lambda: LiveSettings(disk_gb=66, simbrief_user="pilot")
    async with client_for(create_live_app(c)) as client:
        got = (await client.get("/api/live/departure")).json()
    assert got["icao"] == "LFMN" and got["coordinates"] == [43.6584, 7.2159]


def test_the_map_opens_on_the_departure_in_the_box() -> None:
    """Whichever comes first, the plan or the map; never over an aircraft on the map, nor once the
    view has moved."""
    js = (UI_DIR / "live.js").read_text(encoding="utf-8")
    suggest = js[js.index("async function suggestDeparture(") :]
    suggest = suggest[: suggest.index("\n}\n")]
    filled = suggest[suggest.index("if (view.fill) {") :]
    assert "liveMap?.openAt(departurePlan.coordinates);" in filled[: filled.index("}")]
    start = js[js.index("async function startMap() {") :]
    assert start.index("createLiveMap(") < start.index(
        "liveMap.openAt(departurePlan?.coordinates);"
    )
    livemap = (UI_DIR / "livemap.js").read_text(encoding="utf-8")
    open_at = livemap[livemap.index("    openAt(at) {") :]
    open_at = open_at[: open_at.index("\n    },\n")]
    assert "if (!at || plane || !asOpened) return;" in open_at
    assert "map.setView(at, START_ZOOM, { animate: false });" in open_at  # not the zoom kept
    assert 'map.once("movestart", () => { asOpened = false; });' in livemap


def test_the_zoom_kept_from_last_time_is_not_taken_to_another_place() -> None:
    """A flight starting on a map not moved since it opened: at START_ZOOM; once the map has moved,
    a closer zoom stays. A departure prepared: always at START_ZOOM."""
    js = (UI_DIR / "livemap.js").read_text(encoding="utf-8")
    flight = js[js.index("        if (!plane) {\n") :]
    flight = flight[: flight.index("        } else {\n")]
    zoomed = "if (follow && (asOpened || map.getZoom() < START_ZOOM)) map.setView(at, START_ZOOM,"
    assert flight.index(zoomed) < flight.index("asOpened = false;")  # read before it is cleared
    prepared = js[js.index("    showDeparture(at) {") :]
    prepared = prepared[: prepared.index("\n    },\n")]
    assert "map.setView(at, START_ZOOM, { animate: false });" in prepared
    assert "getZoom()" not in prepared  # whatever the zoom was


@pytest.mark.anyio
async def test_the_window_prepares_a_departure(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    stream = FakeStream()
    c = control_for(stream)
    async with client_for(create_live_app(c)) as client:
        assert (await client.get("/api/live/departure")).json() == {}
        unknown = await client.post("/api/live/prepare", json={"departure": "LFXX"})
        assert unknown.status_code == 404 and "LFXX" in unknown.json()["detail"]
        ok = await client.post("/api/live/prepare", json={"departure": "LFMN"})
        assert ok.status_code == 202
        assert ok.json()["at"] == [43.6584, 7.2159]  # the window's map brought there
    wait_for(lambda: c.state == STREAMING)
    assert stream.options.start == "LFMN"
    c.stop()
    assert c.wait_idle(5.0)


@pytest.mark.anyio
async def test_other_websites_cannot_start_a_stream(home: Path) -> None:
    """OrthoStudio XP's own guard: no other Host, no other website, JSON only."""
    c = control_for(FakeStream())
    async with client_for(create_live_app(c)) as client:
        cross = await client.post("/api/live/start", headers={"Sec-Fetch-Site": "cross-site"})
        assert cross.status_code == 403
        form = await client.post(
            "/api/live/start",
            content="fresh=true",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert form.status_code == 415
        rebound = await client.get("/api/live/status", headers={"Host": "evil.example"})
        assert rebound.status_code == 400
    assert c.state == IDLE


# --- the page -----------------------------------------------------------------------------------

NODE = shutil.which("node")


def _strings() -> dict[str, dict[str, str]]:
    """The page's words, by language: key, then text."""
    script = (
        f"import {{ STRINGS }} from {json.dumps((UI_DIR / 'strings.js').as_uri())};"
        "console.log(JSON.stringify({en: STRINGS.en, fr: STRINGS.fr}));"
    )
    out = subprocess.run(
        [NODE or "node", "--input-type=module", "-e", script],
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(out.stdout)


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_live_and_build_say_the_same_of_simheaven() -> None:
    """Live and Build say the same of simHeaven X-World: the notes of their questions on roads,
    forests and buildings are the same, word for word."""
    from orthostudio.ui import ui_dir

    script = (
        "globalThis.document = { documentElement: {} };"
        f"const osxp = await import({json.dumps((ui_dir() / 'i18n.js').as_uri())});"
        "console.log(JSON.stringify(osxp.STRINGS));"
    )
    out = subprocess.run(
        [NODE or "node", "--input-type=module", "-e", script],
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    build, live = json.loads(out.stdout), _strings()
    for lang in ("en", "fr"):
        assert "simHeaven X-World" in build[lang]["settings.q.overlays_xplane_note"]
        assert live[lang]["overlays.auto_note"] == build[lang]["settings.q.overlays_xplane_note"]
        assert live[lang]["overlays.off_note"] == build[lang]["settings.q.overlays_none_note"]


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_foot_of_the_page_is_osxp_s_text_size_and_zoom() -> None:
    """The user asked for the foot of OrthoStudio XP's page in Live's (2026-10-03): its text size
    (static/textsize.js), in a browser too, and its zoom (static/zoom.js) in Live's own window,
    bound as OrthoStudio XP binds them, written again when the language changes, in its words."""
    from orthostudio.ui import ui_dir

    def foot(html: str) -> str:
        return html[html.index('<footer class="statusbar') : html.index("</footer>")]

    bar = foot((UI_DIR / "index.html").read_text())
    osxp_bar = foot((ui_dir() / "index.html").read_text())
    for part in (
        'id="text-size"',
        'class="status-text-mark"',
        'id="status-zoom"',
        'data-zoom="out"',
        'data-zoom="level"',
        'data-zoom="in"',
    ):
        assert part in bar and part in osxp_bar, part
    assert bar.index('id="text-size"') < bar.index('id="status-zoom"')  # as in OrthoStudio XP's
    js = (UI_DIR / "live.js").read_text()
    assert 'import("../static/textsize.js")' in js
    assert 'import("../static/theme.js")' in js
    assert 'id="theme-btn"' in (UI_DIR / "index.html").read_text()
    assert "theme.applyTheme(theme.storedTheme());" in js
    assert "themeTools?.applyTheme(themeTools.themeAsked())" in js
    assert "textSize.applyTextSize(textSize.savedTextSize());" in js
    assert 'textSizeRefresh = textSize.bindTextSize($("text-size"));' in js
    assert 'zoomRefresh = zoom.bindZoom(toast, $("status-zoom"));' in js
    change = js[js.index('$("lang-select").addEventListener("change"') :]
    change = change[: change.index("\n  });")]
    assert "languageChanged();" in change  # what the page says again, the frame's choice too
    again = js[js.index("function languageChanged() {") :]
    again = again[: again.index("\n}")]
    assert "zoomRefresh?.();" in again and "textSizeRefresh?.();" in again
    # its words are OrthoStudio XP's, in both languages
    keys = [
        "app.text_size",
        "app.theme_auto",
        "app.theme_dark",
        "app.theme_light",
        "app.zoom_out",
        "app.zoom_out_mac",
        "app.zoom_level",
        "app.zoom_level_mac",
        "app.zoom_in",
        "app.zoom_in_mac",
    ]
    script = (
        "globalThis.document = { documentElement: {} };"
        f"const live = await import({json.dumps((UI_DIR / 'strings.js').as_uri())});"
        f"const osxp = await import({json.dumps((ui_dir() / 'i18n.js').as_uri())});"
        f"const keys = {json.dumps(keys)}; const out = {{}};"
        "for (const lang of ['en', 'fr']) { live.setLanguage(lang); osxp.setLanguage(lang);"
        " out[lang] = keys.map((k) => [live.t(k), osxp.t(k)]); }"
        "console.log(JSON.stringify(out));"
    )
    out = subprocess.run(
        [NODE or "node", "--input-type=module", "-e", script],
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    for lang, pairs in json.loads(out.stdout).items():
        for key, (live_text, osxp_text) in zip(keys, pairs, strict=True):
            assert live_text == osxp_text, (lang, key)


def test_the_decal_list_follows_a_change_of_language() -> None:
    # it was filled only with the settings: its none and Live's choice stayed in the language before
    js = (UI_DIR / "live.js").read_text()
    again = js[js.index("function languageChanged() {") :]
    again = again[: again.index("\n}")]
    assert 'fillDecal(decalList, $("set-decal").value)' in again  # the choice on screen kept
    fill = js[js.index("function fillDecal(") :]
    fill = fill[: fill.index("\n}")]
    assert "JSON.stringify([language(), decals])" in fill  # drawn again in the new language


def test_the_settings_read_the_most_needed_first() -> None:
    """Live's Settings, down the first column then the second: what Live cannot fly without,
    then what a flight shows, then comforts; the ground's grain and shine side by side, groups
    with a heading rather than fieldsets (WebKit draws a fieldset laid out as a column with its
    title on its border), their lists on one line, every card searched alike."""
    import re

    html = (UI_DIR / "index.html").read_text()
    cards = re.findall(r'<(?:fieldset|div) class="question" id="(q-[a-z-]+)"', html)
    assert cards == [
        "q-xplane",
        "q-regions",
        "q-disk",
        "q-folder",
        "q-overlays",
        "q-own-tiles",
        "q-season",
        "q-night",
        "q-rivers",
        "q-decal",
        "q-roughness",
        "q-plan",
        "q-home",
        "q-updates",
    ]
    pair = html[html.index('<div class="question-pair">') :]
    pair = pair[: pair.index("\n      </div>\n      </div>\n")]
    assert re.findall(r'id="(q-[a-z-]+)"', pair) == ["q-decal", "q-roughness"]
    assert "<fieldset" not in pair and pair.count('role="group"') == 2
    js = (UI_DIR / "live.js").read_text()
    assert 'querySelectorAll("#settings-form .question:not(.is-absent)")' in js  # drawSearch
    css = (UI_DIR / "live.css").read_text(encoding="utf-8")
    assert ".question-pair > .question > select { margin-top: auto; }" in css  # on one line


OWN_CARDS = ["mesh", "others"]  # by subject only, filled from the regions' card
SUBJECTS = {
    "mesh": ["mesh", "overlays", "own-tiles", "others"],
    "season": ["season", "night"],
    "ground": ["rivers", "decal", "roughness"],
    "computer": ["xplane", "folder", "disk", "plan", "home", "updates"],
}


def _cards() -> list[str]:
    html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    return re.findall(r'<(?:fieldset|div) class="question" id="q-([a-z-]+)"', html)


def test_every_subject_has_its_name_in_the_list_and_above_its_cards() -> None:
    html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    for start in ('class="subject-link[^"]*"', '<section class="subject"'):
        assert re.findall(start + r' data-subject="(\w+)"', html) == list(SUBJECTS)
    for name in SUBJECTS:
        assert html.count(f'data-i18n="subject.{name}"') == 2
    by_subject = [card for cards in SUBJECTS.values() for card in cards]
    assert sorted([*by_subject, "regions"]) == sorted(_cards() + OWN_CARDS)


def _subject_words(lang: str, answers: dict[str, Any], given: dict[str, Any]) -> dict[str, str]:
    script = (
        f"const live = await import({json.dumps((UI_DIR / 'live.js').as_uri())});"
        f"const words = await import({json.dumps((UI_DIR / 'strings.js').as_uri())});"
        f"words.setLanguage({json.dumps(lang)});"
        f"const said = live.subjectWords({json.dumps(answers)}, {json.dumps(given)});"
        "console.log(JSON.stringify(said));"
    )
    return _in_node(script)


def _in_node(script: str) -> Any:
    command = [str(NODE), "--input-type=module", "-e", script]
    out = subprocess.run(command, capture_output=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


ANSWERS = {
    "mesh": "xplane",
    "overlays": "auto",
    "season": "auto",
    "night": True,
    "night_light": "normal",
    "rivers_fade": True,
    "disk_gb": 1500,
}


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_list_says_what_each_subject_is_set_to() -> None:
    assert _subject_words("en", ANSWERS, {"xplane": "/X", "softBanks": True}) == {
        "mesh": "X-Plane's mesh, with roads and buildings",
        "season": "Season of the flight, normal lights",
        "ground": "Soft banks",
        "computer": "X-Plane 12 detected, 1,500 GB for Live",
    }
    changed = {**ANSWERS, "mesh": "folder", "overlays": "off", "season": "winter", "night": False}
    assert _subject_words(
        "fr", {**changed, "disk_gb": 0}, {"xplane": None, "softBanks": False}
    ) == {
        "mesh": "Mesh d'un autre outil, sans routes ni bâtiments",
        "season": "Hiver, sans lumières de nuit",
        "ground": "Eau à transparence égale",  # soft banks change nothing on this mesh
        "computer": "X-Plane 12 introuvable",  # the space typed is empty
    }


PAGE = """
class Box {
  constructor(kind, id) {
    Object.assign(this, { kind, id, kids: [], parent: null, hidden: false, dataset: {} });
    const names = new Set();
    this.classList = {
      add: (name) => names.add(name),
      remove: (name) => names.delete(name),
      contains: (name) => names.has(name),
      toggle: (name, on) => names[on ? "add" : "delete"](name),
    };
    this.marked = false;
  }
  get children() { return this.kids; }
  append(...boxes) {
    for (const box of boxes) {
      if (box.parent) box.parent.kids = box.parent.kids.filter((other) => other !== box);
      box.parent = this;
      this.kids.push(box);
    }
  }
  closest(which) {
    return this.kind === which ? this : this.parent?.closest(which) ?? null;
  }
  inside(which) {
    return this.kids.flatMap((box) => [...(box.kind === which ? [box] : []), ...box.inside(which)]);
  }
  querySelector() { return this.inside(".question").find((card) => !card.hidden) ?? null; }
  setAttribute() { this.marked = true; }
  removeAttribute() { this.marked = false; }
  scrollIntoView() {}
  getBoundingClientRect() { return { top }; }
}
let top = 200;
const byId = {};
const make = (kind, id) => (byId[id] = new Box(kind, id));
const form = make("form", "settings-form");
const old = new Box(".settings-questions");
form.append(make("", "settings-subjects"), old);
byId["settings-subjects"].append(make("", "subject-list"), make("", "subject-pane"));
for (const name of SUBJECT_NAMES) {
  for (const [kind, parent] of [["link", "subject-list"], [".subject", "subject-pane"]]) {
    const box = new Box(kind);
    box.dataset.subject = name;
    byId[parent].append(box);
  }
}
// cards of the layout by subject only: the mesh's choice and the other meshes, in the regions' card
// until then
for (const name of ["mesh", "others"]) {
  const card = make(".question", `q-${name}`);
  byId["subject-pane"].kids.find((box) => box.dataset.subject === "mesh").append(card);
  card.hidden = true;
  card.classList.add("is-absent");
}
let mesh = "xplane";
const meshChosen = () => mesh;
const pair = new Box(".question-pair");
for (const name of CARDS) {
  const paired = name === "decal" || name === "roughness";
  if (paired && !pair.parent) old.append(pair);
  (paired ? pair : old).append(make(".question", `q-${name}`));
}
byId["q-regions"].append(make("", "regions-legend"));
byId["regions-legend"].append(make("", "regions-head"));
for (const id of ["mesh-choice", "regions-body", "others-block"]) {
  byId["q-regions"].append(make("", id));
}
const ids = (box) => box.kids.map((kid) => kid.id);
const holders = ["q-mesh", "regions-legend", "q-regions", "q-others"];
const parts = () => holders.map((id) => ids(byId[id]));
const saved = { mesh: "xplane" };
const regionsSummary = () => null;
for (const id of ["regions-help", "regions-own", "regions-spare", "others-lead"]) make("", id);
const pills = ["xplane", "live", "folder"].map((value) => {
  const pill = { hidden: true };
  return { value, pill, closest: () => ({ querySelector: () => pill }) };
});
// the mesh marked as used, and what is said above the regions
const marks = () => [
  pills.filter(({ pill }) => !pill.hidden).map(({ value }) => value),
  ...["regions-own", "regions-spare", "regions-help"].map((id) => !byId[id].hidden),
];
make("", "settings-search").value = "";
make("", "settings-search-note");
make("", "settings-layout");
make("", "disk-now");
let space = ""; // whether the disk space in use is before or after its field
const field = { before() { space = "before"; }, after() { space = "after"; } };
make("", "set-disk").closest = () => field;
make("", "page-kept").textContent = "null";
const $ = (id) => byId[id];
const shots = ["even", "soft"].map((name) => ({
  src: `live/images/rivers-${name}.jpg`,
  getAttribute() { return this.src; },
}));
// a text with a short version, one without, and one hidden by subject
const STRINGS = { en: { "a.short_note": "" } };
const said = ["a.note", "a.title", "a.restart"].map((i18n) => ({ dataset: { i18n } }));
const words = () => said.map((one) => (one.hidden ? null : one.dataset.i18n));
const shownCards = [];
const showScreen = (_screen, card) => shownCards.push(card);
const document = {
  createElement: () => ({ addEventListener(_name, clicked) { this.click = clicked; } }),
  querySelector: () => old,
  querySelectorAll: (which) => {
    if (which === ".choice-shot") return shots;
    if (which === 'input[name="mesh"]') return pills;
    if (which.includes(".restart")) return said.slice(2);
    if (which.includes("data-i18n")) return said;
    if (which.endsWith(".question:not(.is-absent)")) {
      return form.inside(".question").filter((card) => !card.classList.contains("is-absent"));
    }
    return form.inside(".subject");
  },
};
const pictures = () => shots.map((shot) => shot.src.split("/").pop());
let last = null; // before the first status
const drawRivers = () => {};
// the season's preview, where Live keeps no photo
let seasonPhoto = false;
const paintSeason = () => {};
class Image {
  addEventListener(_name, loaded) { this.loaded = loaded; }
  set src(address) { this.address = address; this.loaded(); }
}
const searching = {
  searchWords: (text) => text.split(" ").filter(Boolean),
  matchesSearch: (text, words) => words.every((word) => text.includes(word)),
};
const shownText = (card) => card.id;
const t = (key) => key;
const getComputedStyle = () => ({ scrollMarginTop: "56px" });
const setTimeout = () => {};
const findTools = null;
const kept = {};
const keptTools = { pageKeep: (key, value) => { kept[key] = value; }, keepPlace, showPlace };
const window = { scrollBy(_x, by) { top -= by; } };
const opened = [];
const folds = {
  regions: { searched() {}, open() { opened.push("regions"); }, draw() {} },
};
const search = (text) => { byId["settings-search"].value = text; drawSearch(); };
// the cards a reader sees, in their order, and the subject marked in the list
const seen = () => {
  const shown = (box) => !box || (!box.hidden && shown(box.parent));
  const links = byId["settings-subjects"].hidden ? [] : byId["subject-list"].kids;
  return [
    form.inside(".question").filter(shown).map((card) => card.id.slice(2)),
    links.filter((link) => link.marked).map((link) => link.dataset.subject),
  ];
};
const out = {};
"""


def _on_the_page(steps: str) -> dict[str, Any]:
    """Run the page's own functions on fake cards."""
    js = (UI_DIR / "live.js").read_text(encoding="utf-8")

    def between(start: str, end: str) -> str:
        return js[js.index(start) : js.index(end, js.index(start))]

    code = between("function drawSearch(", "async function bindSearch(")
    code += between("const LAYOUT_KEY", "export function subjectWords(")
    code += between("function showQuestion(", "function tellLanguage(")
    code += between("function setAbsent(", "/** What X-Plane's own scenery lacks")
    code += between("function goToMesh(", "/** What the flight's card shows")
    code += between("function drawRegionsTitle(", "/** OrthoStudio XP's regions: each")
    code += between("function drawMeshUsed(", "/** What follows the mesh chosen")
    code += between("let seasonExample = null;", "function loadSeasonPhoto(")
    kept = (UI_DIR.parents[1] / "ui" / "kept.js").read_text(encoding="utf-8")
    code += kept[kept.index("const places") :].replace("export ", "")
    given = (
        f"const SUBJECT_NAMES = {json.dumps(list(SUBJECTS))}; const CARDS = {json.dumps(_cards())};"
    )
    return _in_node(f"{given}\n{PAGE}\n{code}\n{steps}\nconsole.log(JSON.stringify(out));")


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_one_subject_is_shown_at_a_time() -> None:
    """The first subject, a subject chosen, a search, and a button that points at a card."""
    got = _on_the_page("""
      showKeptLayout(); out.before = seen();
      chooseFirstSubject(null); out.missing = seen();
      chooseFirstSubject("/X-Plane 12"); out.later = seen();
      chooseSubject("ground"); out.chosen = seen();
      search("o"); out.search = seen();
      search("nowhere"); out.nothing = seen();
      search("night"); chooseSubject("computer");
      out.ended = [...seen(), byId["settings-search"].value];
      search("night"); showQuestion("regions"); out.pointed = [...seen(), opened];
    """)
    found = [card for cards in SUBJECTS.values() for card in cards if "o" in card]
    assert got == {
        "before": [SUBJECTS["mesh"], ["mesh"]],
        "missing": [SUBJECTS["computer"], ["computer"]],
        "later": [
            SUBJECTS["computer"],
            ["computer"],
        ],  # X-Plane found since: the reader is not moved
        "chosen": [SUBJECTS["ground"], ["ground"]],
        "search": [found, []],
        "nothing": [[], []],
        "ended": [SUBJECTS["computer"], ["computer"], ""],
        "pointed": [SUBJECTS["mesh"], ["mesh"], ["regions"]],
    }


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_a_subject_comes_back_where_it_was_left() -> None:
    """``top`` is where the cards start on the screen, 56 right under the top bar."""
    got = _on_the_page("""
      showKeptLayout(); chooseFirstSubject("/X-Plane 12");
      const go = (name, inList = true) => { chooseSubject(name, inList); return top; };
      out.unscrolled = go("ground");
      top = -300; out.first_visit = go("season");
      top = -90; out.back = go("ground");
      out.back_again = go("season");
      out.same = go("season");
      out.top_kept = [go("ground"), go("season")];
      top = -500; search("night"); out.after_search = go("ground");
      top = -500; out.pointed_at = go("season", false);
    """)
    assert got == {
        "unscrolled": 200,
        "first_visit": 56,
        "back": -300,
        "back_again": -90,
        "same": 56,
        "top_kept": [-300, 56],
        "after_search": 56,
        "pointed_at": 56,
    }


def test_only_notes_are_shortened_by_subject() -> None:
    """The page's real texts with other words by subject: a title or an answer must keep its name.
    The regions' list is the exception, because its title says whose mesh it is."""
    html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    strings = (UI_DIR / "strings.js").read_text(encoding="utf-8")
    shown = set(re.findall(r'data-i18n="([^"]+)"', html))
    shortened = {key for key in shown if f'"{key.replace(".", ".short_", 1)}"' in strings}
    assert shortened == {
        "disk.help",
        "folder.help",
        "folder.moved",
        "other_mesh.help",
        "overlays.help",
        "own_tiles.first_note",
        "own_tiles.help",
        "own_tiles.under_note",
        "plan.help",
        "plan.privacy",
        "regions.title",
        "rivers.new_mesh",  # names the card that holds the regions
        "rivers.soft_note",
        "season.help",
        "updates.help",
        "xplane.help",
    }


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_old_layout_keeps_its_own_pictures() -> None:
    """By subject, the water's edge has large pictures, the season an example photo while Live keeps
    none, and some texts shorter words. The old layout has none of them."""
    got = _on_the_page("""
      showKeptLayout(); out.by_subject = [pictures(), seasonPhoto.address, words(), space];
      changeLayout(); out.old = [pictures(), seasonPhoto, words(), space];
      seasonPhoto = "a photo kept";
      changeLayout(); out.flown = seasonPhoto;
      changeLayout(); out.flown_old = seasonPhoto;
    """)
    large = ["rivers-even-large.jpg", "rivers-soft-large.jpg"]
    assert got == {
        "by_subject": [
            large,
            "static/images/ground-example.jpg",
            ["a.short_note", "a.title", None],
            "after",
        ],
        "old": [
            ["rivers-even.jpg", "rivers-soft.jpg"],
            False,
            ["a.note", "a.title", "a.restart"],
            "before",
        ],
        "flown": "a photo kept",
        "flown_old": "a photo kept",
    }
    for name in large:
        assert (UI_DIR / "images" / name).is_file()
    css = (UI_DIR / "live.css").read_text(encoding="utf-8")
    added = re.sub(
        r"/\*.*?\*/|@media[^{]*{", "", css[css.index("/* Settings by subject") :], flags=re.S
    )
    rules = [rule.strip() for rule in re.findall(r"([^{}]+){", added)]
    assert rules and all(re.match(r"\.subject\b", rule) for rule in rules)


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_old_layout_shows_every_card_in_its_old_place() -> None:
    """The cards go back where index.html has them, however often the layout changes, and the layout
    chosen is kept."""
    got = _on_the_page("""
      const order = () => old.kids.map((box) => box.id ?? box.kids.map((card) => card.id));
      out.places = [order()]; out.parts = [parts()];
      showKeptLayout(); out.by_subject = order(); out.parts.push(parts());
      const button = () => byId["settings-layout"].dataset.i18n;
      changeLayout(); out.places.push(order()); out.old = [...seen(), button()];
      out.parts.push(parts());
      byId["settings-search"].value = "night"; chooseFirstSubject(null); out.first_status = seen();
      search("night"); out.search = seen();
      showQuestion("regions"); out.pointed = [...seen(), byId["settings-search"].value];
      search("e"); out.kept_search = [byId["q-regions"].hidden]; showQuestion("regions");
      out.kept_search.push(byId["settings-search"].value); search("");
      out.kept = { ...kept };
      changeLayout(); out.back = [...seen(), button(), kept[LAYOUT_KEY]];
      changeLayout(); out.places.push(order());
      changeLayout();
      byId["page-kept"].textContent = JSON.stringify({ [LAYOUT_KEY]: "old" }); showKeptLayout();
      out.places.push(order()); out.next = seen();
    """)
    assert got["places"][0] and all(places == got["places"][0] for places in got["places"])
    assert got["by_subject"] == ["q-regions"]  # what it holds is in other cards
    in_one = [
        [],
        ["regions-head"],
        ["regions-legend", "mesh-choice", "regions-body", "others-block"],
        [],
    ]
    by_subject = [
        ["mesh-choice", "regions-head", "regions-body"],
        [],
        ["regions-legend"],
        ["others-block"],
    ]
    assert got["parts"] == [in_one, by_subject, in_one]
    assert got["old"] == [_cards(), [], "settings.layout_new"]
    assert got["first_status"] == [_cards(), []]  # the first status does not run the search
    assert got["search"] == [["night"], []]
    assert got["pointed"] == [_cards(), [], ""]  # left out by the search, so the search ends
    assert got["kept_search"] == [False, "e"]  # already found by the search, which stays
    assert got["kept"] == {"osxp.live.settings-layout": "old"}
    assert got["back"] == [SUBJECTS["computer"], ["computer"], "settings.layout_old", None]
    assert got["next"] == [_cards(), []]


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_a_mesh_missing_points_at_its_card() -> None:
    got = _on_the_page("""
      const go = (card) => {
        const button = goToMesh(card);
        button.click();
        return button.textContent;
      };
      showKeptLayout(); out.by_subject = [go(), go("mesh"), go("others")];
      changeLayout(); out.old = [go(), go("mesh"), go("others")];
      out.shown = shownCards;
    """)
    assert got == {
        "by_subject": ["regions.go", "mesh.go", "mesh.go"],
        "old": ["regions.go"] * 3,
        "shown": ["regions", "mesh", "others", "regions", "regions", "regions"],
    }


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_mesh_used_and_the_regions_title_follow_the_layout() -> None:
    got = _on_the_page("""
      last = { regions: { ours: [{ id: "eur" }] } };
      showKeptLayout(); out.by_subject = marks();
      changeLayout(); out.old = marks();
      drawMeshUsed(); drawRegionsTitle(last.regions); out.drawn_again = marks();
      changeLayout(); out.back = marks();
      mesh = "live"; drawRegionsTitle(last.regions); out.live = marks();
      mesh = "folder"; drawRegionsTitle({ ours: [] }); out.none_installed = marks();
    """)
    assert got["by_subject"] == got["back"] == [["xplane"], False, True, False]
    assert got["old"] == got["drawn_again"] == [[], True, False, True]
    assert got["live"] == [["xplane"], True, False, True]
    assert got["none_installed"] == [["xplane"], False, True, False]


def test_what_the_layouts_move_is_in_the_page() -> None:
    html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    js = (UI_DIR / "live.js").read_text(encoding="utf-8")
    parts = js[js.index("const PARTS = [") : js.index("function showSettingsLayout(")]
    ids = set(re.findall(r'"([a-z-]+)"', parts)) | {"others-lead", "regions-own", "regions-spare"}
    assert len(ids) == 11 and [name for name in ids if html.count(f'id="{name}"') != 1] == []


def test_the_page_starts_on_the_layout_kept() -> None:
    """The layout is there before the address opens a card, and the button changes it. A raised
    space is said beside Save only when its field is in a subject not shown."""
    js = (UI_DIR / "live.js").read_text(encoding="utf-8")
    boot = js[js.index("function boot() {") :]
    assert boot.index("showKeptLayout();") < boot.rindex("showScreen(route.name")
    assert '$("settings-layout").addEventListener("click", changeLayout);' in boot
    save = js[js.index("async function saveSettings(") :]
    assert 'if ($("disk-raised").closest(".subject")?.hidden)' in save[: save.index("\n}")]


def test_the_list_has_a_word_for_every_answer() -> None:
    from typing import get_args

    words = _strings()
    fields = LiveSettings.model_fields
    keys = [f"now.mesh_{mesh}" for mesh in get_args(fields["mesh"].annotation)]
    keys += [f"now.overlays_{answer}" for answer in get_args(fields["overlays"].annotation)]
    keys += [f"now.night_{light}" for light in (*get_args(fields["night_light"].annotation), "off")]
    keys += [f"season.{s}" for s in get_args(fields["season"].annotation) if s != "auto"]
    for lang in ("en", "fr"):
        assert [key for key in keys if key not in words[lang]] == []


def test_the_recommended_answers_are_marked() -> None:
    """Mark one answer of each question, and the first value of the ground's shine."""
    html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    marked = re.findall(
        r'data-i18n="([\w.]+)">[^<]*</span> '
        r'<span class="choice-tag" data-i18n="settings.recommended"',
        html,
    )
    assert marked == [
        "mesh.xplane",
        "overlays.auto",
        "own_tiles.first",
        "night.normal",
        "rivers.even",
    ]
    assert html.count('data-i18n="settings.recommended"') == len(marked)
    js = (UI_DIR / "live.js").read_text(encoding="utf-8")
    assert 'i === 0 ? `${value} · ${t("settings.recommended")}`' in js


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_ground_s_grain_says_its_choices_short() -> None:
    """Short enough for half a column, in both languages."""
    words = _strings()
    for lang in ("en", "fr"):
        assert words[lang]["decal.default"] == "{name} (Live)"


def test_the_settings_form_follows_the_settings_saved_outside_it() -> None:
    """Settings saved outside the form (Live's screen, the mesh Live decided, another window) show
    in it, its answers changed without Save kept over them; a status asked before one of the
    page's saves answered is older than that answer, not followed."""
    js = (UI_DIR / "live.js").read_text()
    follow = js[js.index("function follow(") : js.index("async function putSettings(")]
    assert "const edits = changedAnswers();" in follow
    assert "fillSettings({ ...settings, ...edits });" in follow
    assert js.count("follow(await putSettings(") == 2  # Live's screen: the source, the zooms
    assert js.count('api("settings", { method: "PUT"') == 1  # putSettings, the one save
    poll = js[js.index("async function poll(") : js.index("function ask(")]
    assert poll.index("const sent = settingsSent;") < poll.index('await api("status")')
    assert "sent === settingsSent" in poll and "follow(status.settings)" in poll


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_mesh_x_plane_s_recommended_live_s_or_another_tool_s() -> None:
    """In « The mesh, by region », above its folded list: X-Plane's mesh first, recommended, then
    Live's, then another tool's, side by side each in its box, a note under each; under them, on
    X-Plane's mesh alone, what X-Plane's scenery lacks on this computer; the regions' list in a
    line."""
    from test_live_front import _said_in_both_languages

    html = (UI_DIR / "index.html").read_text()
    choice = html[html.index('id="mesh-choice"') : html.index('id="regions-body"')]
    assert '<div class="choices choices-side choices-boxed">' in choice
    for key in ("choice", "live", "live_note", "xplane", "xplane_note"):
        assert f'data-i18n="mesh.{key}"' in choice, key
    assert choice.index('value="xplane"') < choice.index('value="live"')
    assert choice.index('value="live"') < choice.index('id="mesh-scenery"')
    assert 'data-i18n="mesh.xplane">X-Plane</span>' in choice
    words = _strings()
    assert [words["en"]["mesh.xplane"], words["en"]["mesh.live"]] == [
        "X-Plane",
        "Live",
    ]
    assert [words["fr"]["mesh.xplane"], words["fr"]["mesh.live"]] == [
        "X-Plane",
        "Live",
    ]
    # each choice in a few words, as short as the three boxes on one line need
    kinds = ("xplane", "live", "folder")
    notes = [words[lang][f"mesh.{key}_note"] for key in kinds for lang in ("en", "fr")]
    assert notes == [
        "No download.",
        "Rien à télécharger.",
        "Finer: 30\u00a0m.\nDownload by region.",  # a line each, the number and its unit together
        "Plus fin : 30\u00a0m.\nPar région.",
        "A mesh already on your computer.",
        "Un mesh déjà sur votre ordinateur.",
    ]
    assert (words["en"]["regions.help"], words["fr"]["regions.help"]) == (
        "Install the regions you fly over before flying.",
        "Installez avant de voler les régions que vous survolerez.",
    )
    js = (UI_DIR / "live.js").read_text()
    assert 'const mesh = settings.mesh || "live";' in js  # fillSettings
    assert "input.checked = input.value === mesh;" in js
    assert "mesh: meshChosen()," in js  # formSettings: saved with the rest, at Save
    assert (
        "return document.querySelector('input[name=\"mesh\"]:checked')?.value || saved?.mesh "
        '|| "live";' in js
    )  # meshChosen: the form's, else as saved
    draw = js[js.index("function drawMesh(") :]
    draw = draw[: draw.index("\n}")]
    assert "sceneryText({ cover: status.checks?.xplane_scenery, mesh: status.mesh })" in draw
    cases = [
        {"cover": "all", "mesh": "xplane"},
        {"cover": "part", "mesh": "xplane"},
        {"cover": "part", "mesh": "live"},
        {"cover": "none", "mesh": "xplane"},
        {"cover": None, "mesh": "live"},
    ]
    said = _said_in_both_languages("sceneryText", cases)
    assert said["en"] == [
        "",  # every continent: nothing to say
        "X-Plane's own scenery is installed for some continents only: the map shows in red where "
        "there is no mesh.",
        "",  # on Live's mesh, nothing of X-Plane's scenery
        "X-Plane's own scenery is not installed: add it with X-Plane's installer, or choose Live's "
        "mesh.",
        "",  # X-Plane not found
    ]
    assert said["fr"][:3] == [
        "",
        "La scène d'X-Plane n'est installée que pour certains continents : la carte montre en "
        "rouge où il n'y a pas de mesh.",
        "",
    ]


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_where_no_mesh_is_the_notice_and_the_start_name_both_remedies() -> None:
    """On X-Plane's own mesh, where neither X-Plane's scenery nor a region of Live's is: the
    flight's notice says why and names X-Plane's installer and Live's region; a start X-Plane
    loads there says the same under its title; installed since Live started, as on Live's mesh."""
    from test_live_front import _said_in_both_languages

    notice = {"id": 1, "region": "asi", "installed": False, "xplane": True}
    said = _said_in_both_languages(
        "noticeText", [notice, {**notice, "installed": True}, {**notice, "xplane": False}]
    )
    assert said["en"] == [
        "No mesh here: X-Plane's scenery is not installed here. Add it with X-Plane's installer "
        "(Add or remove scenery), or install Asia.",
        "No mesh here yet: Asia is installed, and used from Live's next start with X-Plane closed.",
        "No mesh here: X-Plane shows its own scenery. Install Asia, or choose another tool's mesh "
        "in Settings.",
    ]
    assert said["fr"][0] == (
        "Pas de mesh ici : la scène d'X-Plane n'est pas installée ici. Ajoutez-la avec "
        "l'installeur d'X-Plane (Add or remove scenery), ou installez Asie."
    )
    start = {"name": "VHHH", "ready": False, "held": True}
    statuses = [
        {
            "state": "streaming",
            "checks": {},
            "stream": {"data": "stale", "start": start, "notice": notice},
        },
        {
            "state": "streaming",
            "checks": {},
            "stream": {"data": "stale", "start": start, "notice": None},
        },
    ]
    heads = _said_in_both_languages("headline", statuses)
    assert heads["en"][0] == [
        "X-Plane waits for the ortho around VHHH",
        said["en"][0],
        "running",
    ]
    assert heads["fr"][0][1] == said["fr"][0]
    assert heads["en"][1][1].startswith("X-Plane stays on its loading screen")


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_page_says_everything_in_both_languages() -> None:
    keys = _strings()
    assert set(keys["en"]) == set(keys["fr"])
    js = (UI_DIR / "live.js").read_text()
    html = (UI_DIR / "index.html").read_text()
    used = set(re.findall(r'\bt\("([\w.]+)"', js))
    used |= set(re.findall(r'data-i18n(?:-title|-placeholder|-aria-label)?="([\w.]+)"', html))
    assert used, "no key found"
    assert used <= set(keys["en"]), sorted(used - set(keys["en"]))


def _views(statuses: list[dict]) -> dict:
    """live.js flightView and buildView of each status, in English and in French, their spaces
    plain (French numbers are grouped by a narrow no-break space)."""
    script = (
        f"import {{ flightView, buildView }} from {json.dumps((UI_DIR / 'live.js').as_uri())};"
        f"import {{ setLanguage }} from {json.dumps((UI_DIR / 'strings.js').as_uri())};"
        f"const statuses = {json.dumps(statuses)}; const out = {{}};"
        "for (const lang of ['en', 'fr']) { setLanguage(lang);"
        " out[lang] = statuses.map((s) => ({ flight: flightView(s), build: buildView(s) })); }"
        "console.log(JSON.stringify(out));"
    )
    out = subprocess.run(
        [NODE or "node", "--input-type=module", "-e", script],
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(re.sub(r"\\u00a0|\\u202f|\u00a0|\u202f", " ", out.stdout))


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_start_s_line_says_the_squares_once_every_texture_is_built() -> None:
    """The line under the start's bar says what the plugin's loading window says (live_gate.c's
    show()), from the same count: the squares whose files are being made once no texture is left
    (sq=)."""
    starts = [
        {"left": 0, "squares": 36, "seconds": 12},
        {"left": 0, "squares": 1, "seconds": 14},
        {"left": 3, "building": 0, "squares": 36, "seconds": 2},  # textures left: they first
        {"left": 7, "building": 7, "night": 7, "squares": 0, "seconds": 17},
        {"left": 0, "seconds": 3},  # a count of before: no squares
    ]
    script = (
        f"import {{ holdText }} from {json.dumps((UI_DIR / 'live.js').as_uri())};"
        f"import {{ setLanguage }} from {json.dumps((UI_DIR / 'strings.js').as_uri())};"
        f"const starts = {json.dumps(starts)}; const out = {{}};"
        "for (const lang of ['en', 'fr']) { setLanguage(lang);"
        " out[lang] = starts.map((s) => holdText(s, 5.2)); }"
        "console.log(JSON.stringify(out));"
    )
    out = subprocess.run(
        [NODE or "node", "--input-type=module", "-e", script],
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    said = json.loads(out.stdout)
    assert said["fr"] == [
        "Préparation du sol : 36 carrés · 12 s",
        "Préparation du sol : 1 carré · 14 s",
        "3 textures à construire · 5,2 Mo/s · 2 s",
        "7 textures de nuit à construire · 17 s",
        "0 textures à construire · 5,2 Mo/s · 3 s",
    ]
    assert said["en"][:2] == [
        "Preparing the ground: 36 squares · 12 s",
        "Preparing the ground: 1 square · 14 s",
    ]


def _streaming(**streamer: object) -> dict:
    """A status while Live runs: an aircraft flying, everything the two cards show."""
    return {
        "state": "streaming",
        "checks": {"xplane_running": True, "imagery_bytes": 2_000_000_000},
        "settings": {"disk_gb": 40},
        "stream": {
            "data": "fresh",
            "aircraft": {"lat": 44.2181, "lon": 1.7052, "alt_ft": 8820.4, "gs_kt": 231.2},
            "camera_km": 2.34,
            "start": {"name": "LFBO", "ready": True, "held": False},
            "mbs": 0.14,
            "notice": None,
            "streamer": {
                "first_level": -1,  # 8192 px, then 4096 to 256 px
                "queued": [0, 1, 0, 0, 0, 6],
                "urgent": 0,
                "building": 24,  # 12 their photos coming, 8 waiting for an encoder, 4 encoded
                "ready": 8,
                "encoding": 4,
                "pieces_awaited": 12,
                "built": [2, 260, 291, 524, 1182, 7332],
                "downloaded": 104530,
                "downloaded_bytes": 1_553_000_000,
                "from_cache": 947,
                "failed": 3,
                "disk_bytes": 2_600_000_000,
                "at_8192": 5,
                "flight_plan": {"name": "LFBO-LFPG", "following": True},
                "screen": {"width": 3024, "fov": 65, "km_4096": 13.2},
                **streamer,
            },
        },
    }


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_flight_and_the_textures_show_every_figure() -> None:
    """The two cards show every figure: X-Plane's state, the aircraft's three figures, how far
    X-Plane's image is sharp, the plan followed, the camera, the start; a texture's steps (to
    download by size, downloading with the pieces awaited and what was received, its hover the
    cache and the failures, to encode and being encoded, ready), those built by size, the rate,
    the disk and its 8192 px textures."""
    views = _views([_streaming()])
    assert views["fr"][0] == {
        "flight": {
            "state": ["X-Plane envoie sa position", "ok"],
            "figures": [
                {"value": "8 820 ft", "label": "Altitude"},
                {"value": "231 kt", "label": "Vitesse sol"},
                {"value": "44,218 · 1,705", "label": "Position"},
            ],
            "rows": [
                ["Net jusqu'à", "13 km (image de 3 024 px, champ de 65°)"],
                ["Plan de vol", "LFBO-LFPG (SimBrief), suivi"],
                ["Caméra", "à 2,3 km de l'avion"],
                ["Départ", "LFBO"],
                ["Saison", "Date du vol dans X-Plane"],
            ],
        },
        "build": {
            "state": ["En construction", "running"],
            "rate": ["Débit", "0,1 Mo/s"],
            "figures": [
                {  # a texture's steps
                    "value": "7",
                    "label": "à télécharger",
                    "more": "1 \u00d7 4096 px · 6 \u00d7 256 px",  # the multiplication sign
                },
                {
                    "value": "12",
                    "label": "en téléchargement",
                    "more": "12 morceaux attendus · 1,55 Go reçus",
                    "hover": "104 530 morceaux, 947 du cache",  # too long for the box's line
                    "problem": "3 en échec",
                },
                {"value": "8", "label": "à encoder", "more": "4 en cours d'encodage"},
                {"value": "9 591", "label": "prêtes depuis le début", "more": None},
            ],
            "sizes": [
                "8192 px · 2",
                "4096 px · 260",
                "2048 px · 291",
                "1024 px · 524",
                "512 px · 1 182",
                "256 px · 7 332",
            ],
            "disk": {
                "text": "4,6 Go sur 40 Go · 5 textures en 8192 px",
                "share": 0.115,
                "warn": False,
            },
        },
    }
    en = views["en"][0]
    assert en["flight"]["state"] == ["X-Plane sends its position", "ok"]
    assert [f["value"] for f in en["flight"]["figures"]] == ["8,820 ft", "231 kt", "44.218 · 1.705"]
    assert en["flight"]["rows"][0] == ["Sharp up to", "13 km (3,024 px image, 65° field of view)"]
    assert en["build"]["rate"] == ["Rate", "0.1 MB/s"]
    assert en["build"]["figures"][0]["label"] == "to download"
    assert en["build"]["figures"][1]["more"] == "12 pieces awaited · 1.55 GB received"
    assert en["build"]["disk"]["text"] == "4.6 GB of 40 GB · 5 textures at 8192 px"


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_flight_and_the_textures_say_their_state() -> None:
    """X-Plane's state when Live is stopped and before it sends its position; the textures' state:
    downloads all failing, late (but not while the start is built: the state above says so), being
    built, all built, nothing to build; the disk's bar warns past 90 %."""
    stopped = {"state": "idle", "checks": {"xplane_running": False}}
    running = {"state": "idle", "checks": {"xplane_running": True}}
    waiting = _streaming(
        queued=[0] * 6, building=0, ready=0, encoding=0, pieces_awaited=0, built=[0] * 6, failed=0
    )
    waiting["stream"].update(data="none", aircraft=None, camera_km=None, start=None)
    waiting["stream"]["streamer"].update(flight_plan=None, screen=None, at_8192=0)
    failing = _streaming(downloaded=0, downloaded_bytes=0, from_cache=0, failed=40, failing=True)
    late = _streaming(urgent=3)
    closed = _streaming(urgent=3)  # X-Plane closed, the departure ready: nothing urgent
    closed["checks"]["xplane_running"] = False
    holding = _streaming(urgent=1200)
    holding["stream"]["start"] = {"name": "LFBO", "ready": False, "held": True}
    done = _streaming(queued=[0] * 6, building=0, pieces_awaited=0)
    full = _streaming(disk_bytes=34_500_000_000)
    views = _views([stopped, running, waiting, failing, late, holding, done, full, closed])["fr"]
    assert [v["flight"]["state"] for v in views[:3]] == [
        ["X-Plane n'est pas lancé", ""],
        ["X-Plane est lancé", ""],
        ["Pas encore de position d'X-Plane", ""],
    ]
    season = [["Saison", "Date du vol dans X-Plane"]]
    for nothing_yet in (views[0]["flight"], views[2]["flight"]):
        assert nothing_yet["figures"] == [] and nothing_yet["rows"] == season
    assert views[0]["build"] is None and views[1]["build"] is None
    assert [v["build"]["state"] for v in views[2:7]] == [
        ["Rien à construire", ""],
        ["Téléchargements en échec", "fail"],
        ["En retard : 3 urgentes", "warn"],
        ["En construction", "running"],
        ["Tout est construit", "ok"],
    ]
    assert views[2]["build"]["sizes"] == []
    assert views[2]["build"]["figures"][2]["more"] is None  # nothing being encoded
    assert views[3]["build"]["figures"][1]["more"] == "12 morceaux attendus · 0 Mo reçus"
    assert views[3]["build"]["figures"][1]["problem"] == "40 en échec"
    assert views[4]["build"]["figures"][0]["label"] == "à télécharger"
    assert views[8]["build"]["state"] == ["En construction", "running"]
    assert views[7]["build"]["disk"] == {
        "text": "36,5 Go sur 40 Go · 5 textures en 8192 px",
        "share": 0.9125,
        "warn": True,
    }


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_a_start_says_what_it_does_the_textures_set_to_a_new_zoom_included() -> None:
    """While Live starts: why it sets the pack up, once, naming the regions (the regions converted
    after the update, a region's newer mesh installed, regions installed or updated, the meshes
    changed), with how far its step is;
    else the night textures compressed on Windows (the status's nights), the textures set to the
    size of a new zoom (its relayout), else the pack put in X-Plane."""
    starting = {"state": "starting", "checks": {}, "relayout": False, "start_work": None}

    def work(why: str, regions: list[str], step: str = "", region: str = "", done=0, total=0):
        return {
            **starting,
            "start_work": {
                "why": why,
                "regions": regions,
                "step": step,
                "region": region,
                "done": done,
                "total": total,
            },
        }

    statuses = [
        work("update", ["eur"], "convert", "eur", 3100, 9400),
        work("update", ["eur", "na", "asi"], "list", "na", 12, 1500),
        work("newer", ["eur"], "install", "eur", 1200, 2574),
        work("region", ["eur"], "setup", "", 5000, 6400),
        work("region", ["eur", "Alps-mesh"]),
        work("meshes", []),
        {**starting, "nights": True},
        {**starting, "relayout": True},
        starting,
    ]
    script = (
        f"import {{ headline, workText }} from {json.dumps((UI_DIR / 'live.js').as_uri())};"
        f"import {{ setLanguage }} from {json.dumps((UI_DIR / 'strings.js').as_uri())};"
        f"const all = {json.dumps(statuses)}; setLanguage('fr');"
        "console.log(JSON.stringify(all.map((s) => [headline(s)[1],"
        " s.start_work && s.start_work.total ? workText(s.start_work) : null])));"
    )
    out = subprocess.run(
        [NODE or "node", "--input-type=module", "-e", script],
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    assert json.loads(out.stdout.replace("\u202f", " ").replace("\u00a0", " ")) == [
        [
            "Conversion de la région Europe au nouveau format, une seule fois.",
            "Europe : 3 100 carrés sur 9 400",
        ],
        [
            "Conversion des régions Europe, Amérique du Nord et Asie au nouveau format, une seule "
            "fois.",
            "Amérique du Nord : lecture, 12 carrés sur 1 500",
        ],
        [
            "Installation du mesh plus récent de la région Europe, une seule fois.",
            "Europe : installation, 1 200 carrés sur 2 574",
        ],
        [
            "Mise en place de la région Europe, une seule fois.",
            "Textures du pack : 5 000 sur 6 400",
        ],
        ["Mise en place des régions Europe et Alps-mesh, une seule fois.", None],
        ["Les maillages ont changé : mise en place du pack, une seule fois.", None],
        [
            "Compression des textures de nuit pour qu'elles prennent moins de place, une seule "
            "fois : une vingtaine de secondes, ou plus.",
            None,
        ],
        [
            "Mise des textures au nouveau zoom, une seule fois : quelques secondes, rien à "
            "télécharger.",
            None,
        ],
        ["Installation du pack et du plugin dans X-Plane.", None],
    ]


def test_the_status_says_the_start_s_work_while_it_starts() -> None:
    """The status's start_work: the start under way's (``session.Options.work``), its regions by
    id as the window names them, once each (Live's Europe and AutoOrtho's); none once the start
    is over."""
    go_on = threading.Event()

    def prepare(options: session.Options, log) -> session.Prepared:
        options.work.said("update", ["z_osxp_eur", "z_ao_eur", "z_osxp_na"])
        options.work.begin("convert", "z_osxp_na", 10)
        options.work.advance()
        go_on.wait(5)
        raise session.RefusedError("stopped here")

    c = LiveControl(
        prepare=prepare,
        checks=checks(),
        settings=lambda: LiveSettings(disk_gb=66),
        echo=lambda _: None,
        lists=lambda root: (None, {}),  # never the host from a test
    )
    assert c.status()["start_work"] is None
    assert c.start()
    wait_for(lambda: c.status()["start_work"] is not None)
    assert c.status()["start_work"] == {
        "why": "update",
        "regions": ["eur", "na"],
        "step": "convert",
        "region": "na",
        "done": 1,
        "total": 10,
    }
    go_on.set()
    wait_for(lambda: c.status()["state"] == IDLE)
    assert c.status()["start_work"] is None


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_window_says_what_goes_wrong_with_the_source() -> None:
    """While Live runs: a source whose server refuses this computer (403, access denied) is said
    under the source, in OrthoStudio XP's words for its map, with what to do, the textures' label
    saying their downloads are refused; the chosen source answering nothing at all is said too,
    with what to do, and downloads failing. With Bing as the backup, its photos meanwhile are said
    instead, the textures' label saying where they come from. Nothing is said otherwise, or once
    Live stops."""
    statuses = [
        _streaming(refused_by=["Esri World Imagery"]),
        _streaming(unanswered="Esri World Imagery", failing=True),
        _streaming(refused_by=["Esri World Imagery"], backing="Bing Maps"),
        _streaming(unanswered="Esri World Imagery", backing="Bing Maps"),
        _streaming(unanswered="Esri World Imagery", refused_by=["Bing Maps"], failing=True),
        _streaming(),
    ]
    stopped = {"state": "idle", "checks": {"xplane_running": False}}
    script = (
        f"import {{ sourceView, buildView }} from {json.dumps((UI_DIR / 'live.js').as_uri())};"
        f"import {{ setLanguage }} from {json.dumps((UI_DIR / 'strings.js').as_uri())};"
        f"const all = {json.dumps(statuses)}; const stopped = {json.dumps(stopped)};"
        " const out = {};"
        "for (const lang of ['en', 'fr']) { setLanguage(lang);"
        " out[lang] = [...all.map((s) => [sourceView(s).text, buildView(s).state]),"
        " [sourceView(stopped).text, buildView(stopped)]]; }"
        " out.notes = all.map((s) => sourceView(s).note);"
        "console.log(JSON.stringify(out));"
    )
    out = subprocess.run(
        [NODE or "node", "--input-type=module", "-e", script],
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    said = json.loads(out.stdout)
    # the backup giving the photos: a note under the source, not an error
    assert said["notes"] == [False, False, True, True, False, False]
    assert said["en"] == [
        [
            "Esri World Imagery refuses your connection (access denied): stop Live and choose "
            "another source meanwhile.",
            ["Downloads refused", "fail"],
        ],
        [
            "Esri World Imagery does not answer: if your internet connection works, stop Live "
            "and choose another source.",
            ["Downloads failing", "fail"],
        ],
        [
            "Esri World Imagery refuses your connection (access denied): the photos come from "
            "Bing Maps meanwhile; Live goes back to Esri World Imagery as soon as it answers.",
            ["Photos from Bing Maps", "warn"],
        ],
        [
            "Esri World Imagery does not answer: the photos come from Bing Maps meanwhile; Live "
            "goes back to Esri World Imagery as soon as it answers.",
            ["Photos from Bing Maps", "warn"],
        ],
        [
            "Bing Maps refuses your connection (access denied): stop Live and choose another "
            "source meanwhile. Esri World Imagery does not answer: if your internet connection "
            "works, stop Live and choose another source.",
            ["Downloads refused", "fail"],
        ],
        ["", ["Building", "running"]],
        ["", None],
    ]
    assert said["fr"][:4] == [
        [
            "Esri World Imagery refuse votre connexion (accès refusé) : arrêtez Live et "
            "choisissez une autre source en attendant.",
            ["Téléchargements refusés", "fail"],
        ],
        [
            "Esri World Imagery ne répond pas : si votre connexion internet fonctionne, arrêtez "
            "Live et choisissez une autre source.",
            ["Téléchargements en échec", "fail"],
        ],
        [
            "Esri World Imagery refuse votre connexion (accès refusé) : les photos viennent de "
            "Bing Maps en attendant ; Live revient sur Esri World Imagery dès qu'il répond.",
            ["Photos de Bing Maps", "warn"],
        ],
        [
            "Esri World Imagery ne répond pas : les photos viennent de Bing Maps en attendant ; "
            "Live revient sur Esri World Imagery dès qu'il répond.",
            ["Photos de Bing Maps", "warn"],
        ],
    ]
    html = (UI_DIR / "index.html").read_text()
    source = html[html.index('id="set-provider"') : html.index('id="source-error"')]
    assert 'class="error-inline" id="source-trouble" role="alert" hidden' in source


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_departure_box_and_a_new_simbrief_plan() -> None:
    """The first plan fills an empty box; a newer one (another briefing) is offered, never put in
    the box unasked; a plan comes into a box the pilot typed in only when asked."""
    script = (
        f"import {{ departureView }} from {json.dumps((UI_DIR / 'live.js').as_uri())};"
        "const a = { icao: 'LFMN', plan: 'LFMN-LFPG', briefing: '101' };"
        "const b = { icao: 'LFBO', plan: 'LFBO-LFMN', briefing: '102' };"
        "console.log(JSON.stringify(["
        " departureView(null, a, ''),"  # the window opens: the box filled
        " departureView(a, a, 'LFMN'),"  # the same plan: nothing to say
        " departureView(a, b, 'LFMN'),"  # a new plan: offered
        " departureView(a, b, 'LSGG'),"  # the pilot typed another: offered all the same
        " departureView(null, a, 'LSGG'),"  # typed before the plan came: offered, not put in
        " departureView(a, {}, 'LFMN'),"  # no plan (no name, simbrief.com silent): as it is
        "]));"
    )
    out = subprocess.run(
        [NODE or "node", "--input-type=module", "-e", script],
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    a = {"icao": "LFMN", "plan": "LFMN-LFPG", "briefing": "101"}
    b = {"icao": "LFBO", "plan": "LFBO-LFMN", "briefing": "102"}
    assert json.loads(out.stdout) == [
        {"fill": "LFMN", "shown": a, "offer": None},
        {"fill": None, "shown": a, "offer": None},
        {"fill": None, "shown": a, "offer": b},
        {"fill": None, "shown": a, "offer": b},
        {"fill": None, "shown": None, "offer": a},
        {"fill": None, "shown": a, "offer": None},
    ]


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_a_click_on_a_field_title_is_left_to_its_text() -> None:
    """As OrthoStudio XP does it: a title can be selected; a label around its own box keeps it."""
    script = (
        f"import {{ isTitleClick }} from {json.dumps((UI_DIR / 'live.js').as_uri())};"
        "const field = {};"
        "const title = { control: field, contains: () => false };"
        "const around = { control: field, contains: () => true };"
        "const on = (label) => ({ closest: () => label });"
        "console.log(JSON.stringify([isTitleClick(on(title)), isTitleClick(on(around)),"
        " isTitleClick(on(null)), isTitleClick(null)]));"
    )
    out = subprocess.run(
        [NODE or "node", "--input-type=module", "-e", script],
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    assert json.loads(out.stdout) == [True, False, False, False]
    js = (UI_DIR / "live.js").read_text()
    handler = r"addEventListener\(\"click\",[^}]*isTitleClick\(ev\.target\)[^}]*\}, true\)"
    assert re.search(handler, js)  # in the capture phase, before any other listener


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_settings_search_reads_what_a_question_shows() -> None:
    """OrthoStudio XP's search (its settings.js), on the text a question shows: what is hidden
    (the start's four choices with the package's zooms) is left out, a list's choices and the full
    words of a shortened text are in."""
    osxp = UI_DIR.parent.parent / "ui" / "settings.js"
    script = (
        f"import {{ shownText }} from {json.dumps((UI_DIR / 'live.js').as_uri())};"
        f"import {{ searchWords, matchesSearch }} from {json.dumps(osxp.as_uri())};"
        "const text = (v) => ({ nodeType: 3, nodeValue: v });"
        "const el = (kids, hidden = false) => ({ nodeType: 1, hidden, childNodes: kids });"
        "const box = el([text('Zoom'), el([el([text('ZL17: sharper up close')])]),"
        " el([text('Full resolution')], true), text('Espace disque')]);"
        "const note = (i18n, hidden) => ({ ...el([], hidden), dataset: { i18n } });"
        "box.childNodes.push(note('overlays.short_help', false), note('folder.short_help', true));"
        "const seen = shownText(box);"
        "console.log(JSON.stringify(['sharper', 'resolution', 'disques', 'ESPACE zoom',"
        " 'forests', 'NTFS']"
        ".map((q) => matchesSearch(seen, searchWords(q)))));"
    )
    out = subprocess.run(
        [NODE or "node", "--input-type=module", "-e", script],
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    assert json.loads(out.stdout) == [True, False, True, True, True, False]


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_address_names_the_screen() -> None:
    """#settings opens the settings, #settings/regions with the regions in view; anything else,
    Live's screen."""
    script = (
        f"import {{ screenFromHash }} from {json.dumps((UI_DIR / 'live.js').as_uri())};"
        "console.log(JSON.stringify(['', '#live', '#settings', '#settings/regions', '#live/x',"
        " '#nope', '#settings/a b'].map(screenFromHash)));"
    )
    out = subprocess.run(
        [NODE or "node", "--input-type=module", "-e", script],
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    live = {"name": "live", "question": None}
    assert json.loads(out.stdout) == [
        live,
        live,
        {"name": "settings", "question": None},
        {"name": "settings", "question": "regions"},
        live,
        live,
        live,
    ]


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_a_square_is_named_as_osxp_names_it() -> None:
    script = (
        f"import {{ tileName }} from {json.dumps((UI_DIR / 'live.js').as_uri())};"
        "console.log(JSON.stringify([tileName(46, 6), tileName(-33, -70), tileName(5, 150)]));"
    )
    out = subprocess.run(
        [NODE or "node", "--input-type=module", "-e", script],
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    assert json.loads(out.stdout) == ["+46+006", "-33-070", "+05+150"]


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_page_warns_of_zl17_and_zl19_on_a_small_computer() -> None:
    """Below the 32 GB they want (orthostudio.live.machine), whichever of the two is chosen."""
    script = (
        f"import {{ shortOfMemory }} from {json.dumps((UI_DIR / 'live.js').as_uri())};"
        "const small = { cores: 8, ram_gb: 16, sharp_ram_gb: 32 };"
        "const large = { cores: 14, ram_gb: 48, sharp_ram_gb: 32 };"
        "console.log(JSON.stringify([shortOfMemory(small, 16, 18), shortOfMemory(small, 17, 18),"
        " shortOfMemory(small, 16, 19), shortOfMemory(large, 17, 19), shortOfMemory(null, 17, 19),"
        " shortOfMemory({ ...small, ram_gb: 32 }, 17, 19)]));"
    )
    out = subprocess.run(
        [NODE or "node", "--input-type=module", "-e", script],
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    assert json.loads(out.stdout) == [False, True, True, False, False, False]


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_file_manager_s_name() -> None:
    """Show buttons (Live's folder, LogLive.txt) name the file manager of this computer."""
    script = (
        f"import {{ revealLabel }} from {json.dumps((UI_DIR / 'live.js').as_uri())};"
        "console.log(JSON.stringify(['mac', 'win', 'lin'].map(revealLabel)));"
    )
    out = subprocess.run(
        [NODE or "node", "--input-type=module", "-e", script],
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    assert json.loads(out.stdout) == ["Show in Finder", "Show in File Explorer", "Open the folder"]


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_page_parses() -> None:
    for name in ("live.js", "strings.js"):
        subprocess.run([NODE or "node", "--check", str(UI_DIR / name)], check=True)


def test_the_page_uses_osxp_parts_and_no_outside_script() -> None:
    html = (UI_DIR / "index.html").read_text()
    # the map's Leaflet is OrthoStudio XP's vendored copy, served from the engine like the rest
    assert re.findall(r"<script[^>]*src=\"([^\"]+)\"", html) == [
        "static/vendor/leaflet/leaflet.js",
        "live/live.js",
    ]
    assert 'href="static/styles.css"' in html  # OrthoStudio XP's own style sheet
    assert "http" not in re.sub(r"<!--.*?-->", "", html, flags=re.S).replace("http-equiv", "")


def test_the_map_and_the_column_are_as_wide_as_builds() -> None:
    """One rule gives the map and the column their widths on Build's Plan and on Live's screen,
    and Live's map takes the height of the Plan's."""
    shared = (UI_DIR.parents[1] / "ui" / "styles.css").read_text()
    assert shared.count("\n.plan-flow {\n  display: grid;") == 1
    live = (UI_DIR / "live.css").read_text()
    assert "\n.live-map {" not in live  # no size of its own
    html = (UI_DIR / "index.html").read_text()
    assert '<div class="plan-map live-map" id="live-map"></div>' in html
    # the title and tools belong to the map's side, so they stay with it as the page scrolls
    side = html[html.index('class="map-col"') : html.index('class="plan-steps"')]
    assert "live-map-head" in side
    assert 'y(".map-wrap") - y(".map-col")' in (UI_DIR / "live.js").read_text()


def test_the_flight_and_the_textures_are_osxp_parts() -> None:
    """Their heads are OrthoStudio XP's job head (a title and what stands beside it on one
    baseline, its title-gap under them), their sizes a row of its .chips, and their own rules
    place them with its tokens only."""
    html = (UI_DIR / "index.html").read_text()
    assert 'class="job-head" id="build-head"' in html
    assert 'class="chips" id="build-sizes"' in html
    assert 'class="help" id="build-idle"' in html  # OrthoStudio XP's text beside a title
    js = (UI_DIR / "live.js").read_text()
    assert 'figure.className = "live-figure"' in js
    css = (UI_DIR / "live.css").read_text()
    box = re.search(r"\n\.live-figure \{([^}]*)\}", css)
    assert box and "border: 1px solid var(--line)" in box.group(1)  # each figure in a box
    rules = css[css.index(".live .job-head.is-alone") : css.index(".popover .live-checks")]
    spacing = re.findall(r"(?:margin[\w-]*|gap|padding[\w-]*):\s*([^;]+);", rules)
    assert spacing
    for value in spacing:
        assert all(part == "0" or part.startswith("var(--") for part in value.split()), value


def test_threads_are_not_left_behind(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    before = {t.name for t in threading.enumerate()}
    c = control_for(FakeStream())
    assert c.start()
    wait_for(lambda: c.state == STREAMING)
    c.stop()
    assert c.wait_idle(5)
    assert "live-stream" not in {t.name for t in threading.enumerate()} - before


# --- OrthoStudio XP's regions -------------------------------------------------------------------


class FakeDownload:
    """A region's download that runs until it is stopped (``meshstore.Download``'s face)."""

    def __init__(
        self,
        root: Path,
        region: str,
        kinds,
        *,
        url: str = "",
        token: str = "",
        log=print,
        may_settle=None,
        client=None,
    ) -> None:
        self.region_id = region
        self.kinds = tuple(kinds)
        self.may_settle = may_settle
        self.stopped = threading.Event()
        self.phase = "downloading"

    def run(self) -> None:
        while not self.stopped.wait(0.01):
            pass
        self.phase = "cancelled"

    def cancel(self) -> None:
        self.stopped.set()

    def snapshot(self) -> dict:
        return {"region": self.region_id, "phase": self.phase, "done_bytes": 5, "total_bytes": 10}


SQ_EUR, SQ_NA = "+45+005", "+40-100"


def file_of(path: str, size: int, since: str = "2026-11-18", unpacked: int = 0):
    from orthostudio.live.meshstore import File

    return File(path, size, "a" * 64, unpacked or size + 7, since)


def mesh_world(regions: dict | None = None):
    """Live's own mesh as the host lists it: Europe, one square (mesh 10 bytes, overlay 3, river
    masks 4), and North America, one square (mesh 20, river masks 5): (entry, lists)."""
    from orthostudio import __version__
    from orthostudio.live.meshstore import Host

    lists = regions or {
        "eur": {
            SQ_EUR: {
                "mesh": file_of("eur/2026-11-18/squares/+45+005.zip", 10),
                "overlay": file_of("eur/overlay-squares/+45+005.zip", 3, unpacked=3),
                "rivers": file_of("eur/2026-11-18/squares/rivers/+45+005.zip", 4, unpacked=6),
            }
        },
        "na": {
            SQ_NA: {
                "mesh": file_of("na/2026-11-18/squares/+40-100.zip", 20, unpacked=34),
                "rivers": file_of("na/2026-11-18/squares/rivers/+40-100.zip", 5, unpacked=7),
            }
        },
    }
    host = Host(
        "2026-11-18", __version__, {r: file_of(f"{r}/2026-11-18/squares.json", 1) for r in lists}
    )
    return host, lists


def regions_control(xp: Path, download=FakeDownload, **settings: Any) -> LiveControl:
    host, lists = mesh_world()
    return LiveControl(
        checks=checks(xplane=str(xp)),
        settings=lambda: LiveSettings(**settings),
        echo=lambda _: None,
        lists=lambda root: (host, lists),
        download=download,
    )


def put_region(region_id: str, square: str, kinds: dict[str, str]) -> Path:
    """A region of Live's own mesh on the disk, one square whose files came from the worlds
    ``kinds`` gives ({"mesh": "2026-11-18"}), its terrain list there."""
    from orthostudio.live import aoregions, osxpregions
    from orthostudio.live.pack import live_root

    folder = osxpregions.regions_dir(live_root()) / f"z_osxp_{region_id}"
    (folder / "terrain-lists").mkdir(parents=True)
    (folder / "terrain-lists" / f"{square}.txt").write_text("1_2_BI16.ter\n")
    marker = {"world": "2026-11-18", "squares": {square: kinds}, "size": 9}
    (folder / aoregions.MARKER).write_text(json.dumps(marker))
    return folder


def ready(c: LiveControl) -> None:
    c.regions(fetch=True)
    wait_for(lambda: c._lists is not None)


def listed(c: LiveControl) -> dict:
    return {r["id"]: r for r in c.regions()["list"]}


def test_the_regions_the_page_lists(home: Path, tmp_path: Path, monkeypatch) -> None:
    """Each region of the host's entry with what its Install or Update downloads and its squares on
    the disk; the download queued, the region not deleted while it runs."""
    from orthostudio.live import osxpregions
    from orthostudio.live.pack import live_root

    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    c = regions_control(tmp_path / "X-Plane 12")
    assert c.status()["regions"]["list"] == []  # the status never asks the host itself
    ready(c)
    assert listed(c)["eur"] == {
        "id": "eur",
        "installed": False,
        "download": 13,  # its mesh and its overlay; its river masks with soft banks only
        "update": 0,  # nothing of it on the disk: an install
        "rivers_bytes": 0,
        "unread": False,
        "waiting": False,
        "queued": None,
        "failed": None,
    }
    c.download_region("eur")
    assert c._download.kinds == ("mesh", "overlay")
    assert c.regions()["progress"]["phase"] == "downloading"
    with pytest.raises(session.RefusedError, match="being downloaded"):
        c.remove_region("eur")
    c.cancel_download()
    wait_for(lambda: c.regions()["progress"]["phase"] == "cancelled")
    # on the disk, its mesh of an older world: its download takes it again
    put_region("eur", SQ_EUR, {"mesh": "2026-10-01", "overlay": "2026-11-18"})
    row = listed(c)["eur"]
    assert row["installed"] and row["download"] == 10
    assert c.regions()["ours"] == [
        {
            "id": "eur",
            "squares": 1,
            "size": 20,  # its mesh and overlay unpacked, as the list says
            "elsewhere": False,
            "folder": str(osxpregions.regions_dir(live_root()).resolve()),
        }
    ]
    (osxpregions.regions_dir(live_root()) / ".next" / "eur").mkdir(parents=True)
    (osxpregions.regions_dir(live_root()) / ".next" / "eur" / f"{SQ_EUR}-mesh.zip").write_bytes(b"")
    assert listed(c)["eur"]["waiting"]
    with pytest.raises(session.RefusedError):
        c.download_region("atlantis")


def test_a_region_on_the_disk_downloads_what_it_lacks(home: Path, tmp_path: Path) -> None:
    """A region with squares on the disk: its download takes every square it lacks, and
    those the list changed since, in one figure. A Live too old for the host is told so, and
    downloads nothing."""
    from orthostudio.live.meshstore import Host

    host, lists = mesh_world()
    lists["eur"]["+46+005"] = {"mesh": file_of("eur/2026-11-18/squares/+46+005.zip", 8)}
    c = LiveControl(
        checks=checks(xplane=str(tmp_path / "X-Plane 12")),
        settings=lambda: LiveSettings(overlays="off"),
        echo=lambda _: None,
        lists=lambda root: (host, lists),
        download=FakeDownload,
    )
    put_region("eur", SQ_EUR, {"mesh": "2026-11-18"})
    ready(c)
    row = listed(c)["eur"]
    assert row["download"] == 8
    lists["eur"][SQ_EUR]["mesh"] = file_of("eur/2026-12-20/squares/+45+005.zip", 11, "2026-12-20")
    c._rows.clear()
    assert listed(c)["eur"]["download"] == 8 + 11
    c.download_region("eur")
    c.cancel_download()
    wait_for(lambda: not c.downloading())
    old = Host(host.world, "99.0.0", host.lists)
    c._host = old
    assert c.regions()["too_old"]
    with pytest.raises(session.RefusedError, match="no longer reads the server's mesh"):
        c.download_region("eur")


def test_no_region_downloaded_into_a_folder_whose_disk_is_gone(
    home: Path, tmp_path: Path, monkeypatch
) -> None:
    """Live's folder on a disk unplugged: refused in the words of Live's start, nothing made on the
    computer's own disk."""
    gone = tmp_path / "unplugged" / "live"
    monkeypatch.setattr(control_module, "live_root", lambda: gone)
    c = regions_control(tmp_path / "X-Plane 12")
    ready(c)
    with pytest.raises(session.RefusedError, match="is not there: is its disk plugged in"):
        c.download_region("eur")
    assert not gone.parent.exists() and c.regions()["progress"] is None


def test_a_region_deleted_by_the_rule_of_a_deletion(
    home: Path, tmp_path: Path, monkeypatch
) -> None:
    """Delete on a region of Live's own mesh: refused while Live streams and while X-Plane
    runs, which reads its roads, in one wording each; then its squares, its overlays and its files
    kept for the next start deleted, the region listed with nothing on the disk, downloaded again
    at a click; a region not on the disk refused. Its download stopped, then the region deleted:
    the line saying it stopped goes with it."""
    from orthostudio.live import osxpregions
    from orthostudio.live.pack import live_root

    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    monkeypatch.setattr(osxpregions, "_delete_aside", osxpregions._delete)
    c = regions_control(tmp_path / "X-Plane 12")
    mine = put_region("eur", SQ_EUR, {"mesh": "2026-11-18", "overlay": "2026-11-18"})
    overlays = osxpregions.overlay_pack(live_root()) / "Earth nav data" / "+40+000"
    overlays.mkdir(parents=True)
    (overlays / "+45+005.dsf").write_bytes(b"roads")
    waiting = osxpregions.regions_dir(live_root()) / ".next" / "eur"
    waiting.mkdir(parents=True)
    (waiting / f"{SQ_EUR}-mesh.zip").write_bytes(b"")
    ready(c)
    c._state = STREAMING
    with pytest.raises(session.RefusedError, match="streaming"):
        c.remove_region("eur")
    c._state = IDLE
    monkeypatch.setattr(control_module, "xplane_running", lambda: True)
    with pytest.raises(session.RefusedError, match="X-Plane is running and reads this"):
        c.remove_region("eur")
    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    assert mine.exists()
    c.remove_region("eur")
    assert not mine.exists() and not (overlays / "+45+005.dsf").exists() and not waiting.exists()
    row = listed(c)["eur"]
    assert not row["installed"] and not row["waiting"] and row["download"] == 13
    with pytest.raises(session.RefusedError, match="not on the disk"):
        c.remove_region("eur")
    c.download_region("eur")  # its squares come again, as they would in flight
    assert c.regions()["progress"]["region"] == "eur"
    c.cancel_download()
    wait_for(lambda: not c.downloading())
    assert c.regions()["progress"]["phase"] == "cancelled"
    put_region("eur", SQ_EUR, {"mesh": "2026-11-18"})  # what it downloaded before its Stop
    c.remove_region("eur")
    assert c.regions()["progress"] is None


@pytest.mark.anyio
async def test_the_regions_api(home: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(control_module, "xplane_running", lambda: True)
    c = regions_control(tmp_path / "X-Plane 12")
    async with client_for(create_live_app(c)) as client:
        await client.get("/api/live/regions")
        wait_for(lambda: c.regions()["list"])
        got = (await client.get("/api/live/regions")).json()
        assert [r["id"] for r in got["list"]] == ["eur", "na"]
        started = await client.post("/api/live/regions/eur/download")
        assert started.status_code == 202 and started.json()["progress"]["region"] == "eur"
        queued_na = await client.post("/api/live/regions/na/download")  # queued
        assert queued_na.status_code == 202 and queued_na.json()["list"][1]["queued"] == 1
        assert (await client.delete("/api/live/regions/na/queued")).status_code == 200
        assert (await client.post("/api/live/regions/atlantis/download")).status_code == 409
        await client.post("/api/live/regions/cancel")
        wait_for(lambda: c.regions()["progress"]["phase"] == "cancelled")
        assert (await client.delete("/api/live/regions/eur")).status_code == 409  # not there
        put_region("eur", SQ_EUR, {"mesh": "2026-11-18"})
        refused = await client.delete("/api/live/regions/eur")
        assert refused.status_code == 409 and "X-Plane is running" in refused.json()["detail"]
        monkeypatch.setattr(control_module, "xplane_running", lambda: False)
        done = await client.delete("/api/live/regions/eur")
        assert done.status_code == 200 and not done.json()["list"][0]["installed"]


class GatedDownload(FakeDownload):
    """A download that ends as its region's gate opens: done, or failed with the error set for its
    region; each one that ran recorded."""

    made: ClassVar[list] = []
    gates: ClassVar[dict[str, threading.Event]] = {}
    errors: ClassVar[dict[str, str]] = {}

    def run(self) -> None:
        GatedDownload.made.append(self.region_id)
        gate = GatedDownload.gates.setdefault(self.region_id, threading.Event())
        while not gate.wait(0.01):
            if self.stopped.is_set():
                self.phase = "cancelled"
                return
        self.error = GatedDownload.errors.get(self.region_id, "")
        self.phase = "failed" if self.error else "done"

    def snapshot(self) -> dict:
        return {**super().snapshot(), "error": getattr(self, "error", "")}


def open_gate(region_id: str) -> None:
    GatedDownload.gates.setdefault(region_id, threading.Event()).set()


def queue_control(xp: Path) -> LiveControl:
    """Europe, North and South America and Africa to download, each ending as its gate opens, the
    host's entry read."""
    GatedDownload.made, GatedDownload.gates, GatedDownload.errors = [], {}, {}
    host, lists = mesh_world(
        {
            r: {SQ_EUR: {"mesh": file_of(f"{r}/2026-11-18/squares/+45+005.zip", 10)}}
            for r in ("eur", "na", "sa", "afr")
        }
    )
    c = LiveControl(
        checks=checks(xplane=str(xp)),
        settings=lambda: LiveSettings(),
        echo=lambda _: None,
        lists=lambda root: (host, lists),
        download=GatedDownload,
    )
    ready(c)
    return c


def queued(c: LiveControl) -> dict[str, int | None]:
    return {r["id"]: r["queued"] for r in c.regions()["list"]}


def test_a_click_while_a_download_runs_is_queued(home: Path, tmp_path: Path) -> None:
    """A region's download clicked while another runs is queued. Each starts as the one
    before ends, done or failed, in the order clicked; one queued or under way is not queued twice;
    one that failed says why on its row, until it is clicked again."""
    c = queue_control(tmp_path / "X-Plane 12")
    put_region("sa", SQ_EUR, {"mesh": "2026-10-01"})  # on the disk, of an older world
    c.download_region("eur")
    c.download_region("sa")
    c.download_region("na")
    c.download_region("sa")  # queued already: nothing more
    c.download_region("eur")  # under way: nothing more
    assert queued(c) == {"eur": None, "na": 2, "sa": 1, "afr": None}
    assert c.downloading() and c.regions()["progress"]["region"] == "eur"
    GatedDownload.errors["sa"] = "the disk is full"
    open_gate("eur")
    wait_for(lambda: c._download.region_id == "sa")
    open_gate("sa")  # it fails: the queue goes on
    wait_for(lambda: c._download.region_id == "na")
    failed = {r["id"]: r["failed"] for r in c.regions()["list"]}
    assert failed == {"eur": None, "na": None, "sa": "the disk is full", "afr": None}
    open_gate("na")
    wait_for(lambda: not c.downloading())
    assert GatedDownload.made == ["eur", "sa", "na"]
    GatedDownload.errors.clear()
    c.download_region("sa")  # clicked again: its failure said no more
    assert {r["id"]: r["failed"] for r in c.regions()["list"]}["sa"] is None
    wait_for(lambda: not c.downloading())


def test_a_turn_refused_says_why_and_the_queue_goes_on(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The checks of a click are made again at its turn: North America gone from the host's
    entry while it waited is refused, said on its row, and Africa downloads all the same. A
    region's failure goes with the region deleted."""
    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    c = queue_control(tmp_path / "X-Plane 12")
    put_region("na", SQ_EUR, {"mesh": "2026-11-18"})
    for region_id in ("eur", "na", "afr"):
        c.download_region(region_id)
    del c._lists["na"]  # the host's entry read again, without it
    open_gate("eur")
    wait_for(lambda: GatedDownload.made[-1] == "afr")
    failed = {r["id"]: r["failed"] for r in c.regions()["list"]}
    assert failed["na"] == "no region 'na' in the list of Live's mesh"
    assert GatedDownload.made == ["eur", "afr"]
    open_gate("afr")
    wait_for(lambda: not c.downloading())
    c.remove_region("na")
    assert "na" not in c._failed


def test_stop_empties_the_queue_and_a_region_comes_out_of_it_alone(
    home: Path, tmp_path: Path
) -> None:
    """The window's Stop stops the download under way and empties the queue. A region's own button
    takes it alone out of the queue, nothing done for one not in it (its turn may have just come).
    A region queued is not deleted: its turn would download it again."""
    c = queue_control(tmp_path / "X-Plane 12")
    c.download_region("eur")
    c.download_region("na")
    c.download_region("sa")
    with pytest.raises(session.RefusedError, match="take it out of the queue first"):
        c.remove_region("na")
    c.unqueue_region("na")
    c.unqueue_region("na")  # not queued any more: nothing done
    c.unqueue_region("eur")  # under way: its Stop stops it
    assert queued(c) == {"eur": None, "na": None, "sa": 1, "afr": None}
    open_gate("eur")
    wait_for(lambda: c._download.region_id == "sa")
    c.download_region("na")
    c.cancel_download()
    assert queued(c) == {"eur": None, "na": None, "sa": None, "afr": None}
    wait_for(lambda: not c.downloading())
    assert GatedDownload.made == ["eur", "sa"]
    assert c.regions()["progress"]["phase"] == "cancelled"


def test_closing_live_stops_its_downloads_and_waits_for_them(home: Path, tmp_path: Path) -> None:
    """Live closed, as every end of the process closes it: the download under way stops as the
    window's Stop stops it and the queue empties, the call answering at once; the process's end
    waits for the download to be out (``wait_idle``)."""
    c = queue_control(tmp_path / "X-Plane 12")
    c.download_region("eur")
    c.download_region("sa")
    c.close()
    assert queued(c) == {"eur": None, "na": None, "sa": None, "afr": None}
    assert c.wait_idle(5)
    assert GatedDownload.made == ["eur"]
    assert c.regions()["progress"]["phase"] == "cancelled"


class DeafDownload(GatedDownload):
    """A download that hears no stop: it ends only as its gate opens."""

    def run(self) -> None:
        GatedDownload.gates.setdefault(self.region_id, threading.Event()).wait(10)
        self.phase = "done"


def test_the_process_end_waits_for_a_download_a_bounded_time(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A download that does not stop is waited for :data:`DOWNLOAD_STOP_S` at most: the process
    ends all the same. A holder set under the lock and started just after is waited for, never
    joined before its start (which raised)."""
    monkeypatch.setattr(control_module, "DOWNLOAD_STOP_S", 0.3)
    c = queue_control(tmp_path / "X-Plane 12")
    c._download_of = DeafDownload
    c.download_region("eur")
    c.close()
    began = time.monotonic()
    assert not c.wait_idle()
    assert time.monotonic() - began < 8  # of the download's 10 s
    open_gate("eur")
    wait_for(lambda: not c.downloading())
    later = threading.Thread(target=lambda: None)
    with c._lock:
        c._download_thread = later  # its start comes a moment after
    threading.Timer(0.05, later.start).start()
    c.wait_idle()  # waited for its start, then for it: no RuntimeError


def test_a_stop_as_a_turn_starts_starts_nothing(home: Path, tmp_path: Path) -> None:
    c = queue_control(tmp_path / "X-Plane 12")
    c.download_region("eur")
    c.download_region("na")
    making = c._download_of

    def made_as_stop_comes(root, region, kinds, **given):
        if region == "na":
            c.cancel_download()  # Stop clicked while North America's download was being made
        return making(root, region, kinds, **given)

    c._download_of = made_as_stop_comes
    open_gate("eur")
    wait_for(lambda: not c.downloading())
    assert GatedDownload.made == ["eur"]
    assert c.regions()["progress"]["region"] == "eur"


def test_a_click_during_a_deletion_starts_once_it_is_done(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deletion holds the downloads' place: a click meanwhile is queued, and starts as the
    deletion gives the place back."""
    from orthostudio.live import osxpregions

    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    c = queue_control(tmp_path / "X-Plane 12")
    put_region("na", SQ_EUR, {"mesh": "2026-11-18"})
    removing = osxpregions.remove

    def remove(*args, **kwargs):
        c.download_region("eur")
        assert GatedDownload.made == []
        return removing(*args, **kwargs)

    monkeypatch.setattr(osxpregions, "remove", remove)
    c.remove_region("na")
    assert c.downloading() and c._download.region_id == "eur"
    c.cancel_download()
    wait_for(lambda: not c.downloading())


def test_a_download_goes_on_while_live_starts_and_flies(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A region's download only adds files, its replacements waiting for a start with X-Plane not
    running: Start is not held for it, nor the window's checks; it may put them in place itself
    only with Live stopped and X-Plane not running."""
    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    c = regions_control(tmp_path / "X-Plane 12")
    ready(c)
    c.download_region("eur")
    assert c.downloading() and c.busy()  # the app keeps Live's process for it
    assert c._download.may_settle()  # Live stopped, X-Plane not running
    monkeypatch.setattr(control_module, "xplane_running", lambda: True)
    assert not c._download.may_settle()  # X-Plane may be reading what it would replace
    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    c._state = STREAMING
    assert not c._download.may_settle()
    c._state = IDLE
    c.cancel_download()
    wait_for(lambda: not c.downloading())


def test_the_regions_sizes_follow_the_rivers_setting(home: Path) -> None:
    """Even: a region's river masks are not counted, and the Settings' question says what soft
    banks would download for the squares on the disk (rivers_bytes). Soft banks: counted, a
    square on the disk without them downloading them alone."""
    chosen: dict = {"overlays": "off"}
    host, lists = mesh_world()
    c = LiveControl(
        checks=checks(),
        settings=lambda: LiveSettings(**chosen),
        echo=lambda _: None,
        lists=lambda root: (host, lists),
        download=FakeDownload,
    )
    put_region("eur", SQ_EUR, {"mesh": "2026-11-18"})
    ready(c)
    eur, na = listed(c)["eur"], listed(c)["na"]
    assert (eur["download"], eur["rivers_bytes"]) == (0, 4)
    assert (na["download"], na["rivers_bytes"]) == (20, 0)  # not on the disk
    chosen["rivers_fade"] = True
    eur, na = listed(c)["eur"], listed(c)["na"]
    assert (eur["download"], eur["rivers_bytes"]) == (4, 4)
    assert na["download"] == 25
    c.download_region("eur")
    assert c._download.kinds == ("mesh", "rivers")
    c.cancel_download()


def test_a_region_whole_with_squares_made_again_is_an_update(home: Path) -> None:
    """A region on the disk whose files are all there, some from a world before the host's: its
    download is an update (``update`` all of ``download``); short of a file too, only part of it,
    and the window says Install."""
    host, lists = mesh_world()
    c = LiveControl(
        checks=checks(),
        settings=lambda: LiveSettings(overlays="off"),
        echo=lambda _: None,
        lists=lambda root: (host, lists),
        download=FakeDownload,
    )
    put_region("eur", SQ_EUR, {"mesh": "2026-11-01"})  # the world of before
    ready(c)
    eur = listed(c)["eur"]
    assert (eur["download"], eur["update"]) == (10, 10)
    c2 = LiveControl(
        checks=checks(),
        settings=lambda: LiveSettings(),  # its overlay wanted too, not on the disk
        echo=lambda _: None,
        lists=lambda root: (host, lists),
        download=FakeDownload,
    )
    ready(c2)
    eur = listed(c2)["eur"]
    assert (eur["download"], eur["update"]) == (13, 10)


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_delete_and_the_other_meshes_help_in_plain_words() -> None:
    """A region's Delete, clicked once, says X-Plane shows its own scenery there until the region
    is installed again; Other meshes' help names its All in front button, and no tool."""
    keys = ["regions.confirm_remove", "other_mesh.help", "other_mesh.all_front"]
    script = (
        "globalThis.document = { documentElement: {} };"
        f"const s = await import({json.dumps((UI_DIR / 'strings.js').as_uri())});"
        f"const keys = {json.dumps(keys)}; const out = {{}};"
        "for (const lang of ['en', 'fr']) { s.setLanguage(lang);"
        " const values = { name: s.t('region.eur') };"
        " out[lang] = Object.fromEntries(keys.map((k) => [k, s.t(k, values)])); }"
        "console.log(JSON.stringify(out));"
    )
    out = subprocess.run(
        [NODE or "node", "--input-type=module", "-e", script],
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    said = json.loads(out.stdout)
    en, fr = said["en"], said["fr"]
    assert en["regions.confirm_remove"] == (  # in the words of its button, Install
        "Click Sure? to delete Europe: X-Plane shows its own scenery there until you install it "
        "again."
    )
    assert fr["regions.confirm_remove"] == (
        "Cliquez sur Sûr ? pour supprimer Europe : X-Plane y affichera sa propre scène jusqu'à ce "
        "que vous l'installiez à nouveau."
    )
    for words in (en, fr):  # the button in the page's own words; no tool named
        assert words["other_mesh.all_front"] in words["other_mesh.help"]
        assert (
            "AutoOrtho" not in words["other_mesh.help"] and "XPME" not in words["other_mesh.help"]
        )


def _folds(regions: list, others: list, kept: list, seen: list | None = None) -> dict:
    """live.js regionsSummary and othersSummary, in English then in French, foldOpen on each
    [kept text, needs] of ``kept``, its words read by foldKept, and foldSeen on each [kept text,
    needs] of ``seen``."""
    script = (
        f"const live = await import({json.dumps((UI_DIR / 'live.js').as_uri())});"
        f"const {{ setLanguage }} = await import({json.dumps((UI_DIR / 'strings.js').as_uri())});"
        f"const regions = {json.dumps(regions)}; const others = {json.dumps(others)};"
        f"const kept = {json.dumps(kept)}; const seen = {json.dumps(seen or [])}; const out = {{}};"
        "for (const lang of ['en', 'fr']) { setLanguage(lang); out[lang] = {"
        " regions: regions.map(live.regionsSummary), others: others.map(live.othersSummary) }; }"
        "out.open = kept.map(([text, needs]) => live.foldOpen(live.foldKept(text), needs));"
        "out.seen = seen.map(([text, needs]) => live.foldSeen(live.foldKept(text), needs));"
        "console.log(JSON.stringify(out));"
    )
    out = subprocess.run(
        [NODE or "node", "--input-type=module", "-e", script],
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(out.stdout)


def fr_updates(said: dict) -> str:
    return said["fr"]["regions"][-1]["badges"][1]["text"]


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_two_long_lists_fold_and_open_by_themselves() -> None:
    """The regions and other meshes fold away under their titles, a summary beside each: how
    many regions have squares on the disk; the folders and their squares in front of Live. Folded by
    default; open by themselves while something needs the pilot, said in a word each: a download
    running, stopped or failed, the list not come or too new for this Live; a folder not there or
    with no mesh, a pack left aside the pilot may have meant; the badge in the warning's colour
    for a problem. A button refused is none: said under the field, the list open since it holds
    the buttons. A list opened or folded by the pilot stays as left, unless something needs the
    pilot that did not then; what needed the pilot then is cut, once every word is known (the
    host's list come), to what still does, so that a need gone then back opens it again."""
    six = [{"id": i} for i in ("eur", "na", "sa", "afr", "asi", "aus_pac")]
    listed = [{"id": r["id"], "installed": True, "waiting": False, "download": 1e9} for r in six]
    ready = [{"id": "eur", "installed": True, "waiting": True}]
    regions = [
        {"ours": six, "list": listed, "progress": None, "error": None},
        # the disk's word, the host's list not come: what needs the pilot not all known
        {"ours": six[:1], "list": ready, "progress": None, "error": None},
        {"ours": [], "list": [], "progress": None, "error": None},
        {"ours": six[:2], "list": [], "progress": None, "error": "timed out"},
        {"ours": [], "list": [], "progress": None, "error": None, "too_old": True},
        {"ours": [], "list": [], "progress": {"region": "afr", "phase": "downloading"}},
        {
            "ours": [],
            "list": [{"id": "afr", "installed": False, "failed": "no room"}],
            "progress": {"region": "afr", "phase": "failed"},
        },
        # its bar no longer running, as its row reads it (downloadRunning): nothing to say
        {"ours": six, "list": listed, "progress": {"region": "afr", "phase": "waiting"}},
        {"ours": six, "list": listed, "progress": {"region": "afr", "phase": "cancelled"}},
        # two regions whole with squares made again on the server: an update each, said and opened
        {
            "ours": six[:2],
            "list": [
                {"id": "eur", "installed": True, "download": 5e8, "update": 5e8},
                {"id": "na", "installed": True, "download": 3e8, "update": 3e8},
            ],
            "progress": None,
            "error": None,
        },
    ]
    there = {"unused": None, "refused": [], "front": []}
    alps = {**there, "folder": "/Alps", "front": ["+45+006"]}
    gone = {**there, "folder": "/Gone", "unused": "gone"}
    tile = [{"name": "zOrtho4XP_+45+006", "why": "photos"}]  # a pack the pilot may have meant
    photos = {**there, "folder": "/O4XP", "refused": tile}
    already = {**there, "folder": "/Pyr", "refused": [{"name": "z_ao_pyr", "why": "already"}]}
    others = [None, {"folders": [alps]}, {"folders": [alps, gone]}, {"folders": [photos, already]}]
    seen = json.dumps({"open": False, "seen": ["failed:eur"]})
    kept = [
        [None, []],  # folded by default
        [None, ["failed:eur"]],  # open by itself
        [seen, ["failed:eur"]],  # folded by the pilot while it waited: kept folded
        [seen, ["failed:eur", "gone:/Gone"]],  # a new problem opens it
        [seen, []],
        [json.dumps({"open": True, "seen": []}), []],  # opened by the pilot: kept open
        ["0", ["none"]],  # words of no such choice: as by default
        ["{", []],
    ]
    folded = json.dumps({"open": False, "seen": ["failed:eur", "failed:afr"]})
    cut = [
        [folded, ["failed:eur", "failed:afr"]],  # nothing went: the same choice
        [folded, ["failed:eur"]],  # Africa's went on: its failure no longer seen
        [folded, []],
        [None, ["failed:eur"]],  # never chosen
    ]
    said = _folds(regions, others, kept, cut)
    en = said["en"]
    six_on = [{"text": "6 on the disk", "kind": None}]
    none = [{"text": "None on the disk", "kind": None}]
    none_warn = [{"text": "None on the disk", "kind": "warn"}]
    assert en["regions"] == [
        {"badges": six_on, "needs": [], "known": True},
        {"badges": [{"text": "1 on the disk", "kind": None}], "needs": [], "known": False},
        {"badges": none, "needs": [], "known": False},
        {"badges": [{"text": "2 on the disk", "kind": "warn"}], "needs": ["list"], "known": False},
        {"badges": none_warn, "needs": ["list"], "known": False},
        {"badges": none, "needs": ["download:afr"], "known": False},
        {"badges": none_warn, "needs": ["failed:afr"], "known": False},
        {"badges": six_on, "needs": [], "known": True},
        {"badges": six_on, "needs": ["cancelled:afr"], "known": True},
        {
            "badges": [
                {"text": "2 on the disk", "kind": None},
                {"text": "2 updates", "kind": "warn"},
            ],
            "needs": ["update:eur", "update:na"],
            "known": True,
        },
    ]
    assert fr_updates(said) == "2 mises à jour"
    assert en["others"] == [  # every word known at each status: `known` left to its default
        {"badges": [], "needs": []},
        {"badges": [{"text": "1 folder · 1 in front", "kind": None}], "needs": []},
        {
            "badges": [{"text": "2 folders · 1 in front", "kind": "warn"}],
            "needs": ["gone:/Gone"],
        },
        {
            "badges": [{"text": "2 folders · 0 in front", "kind": None}],
            "needs": ["refused:/O4XP"],
        },
    ]
    fr = said["fr"]
    assert [fr["regions"][i]["badges"][0]["text"] for i in range(3)] == [
        "6 sur le disque",
        "1 sur le disque",
        "Aucune sur le disque",
    ]
    assert fr["others"][1]["badges"][0]["text"] == "1 dossier · 1 devant"
    assert fr["others"][2]["badges"][0]["text"] == "2 dossiers · 1 devant"
    assert said["open"] == [False, True, False, True, False, True, True, False]
    assert said["seen"] == [
        {"open": False, "seen": ["failed:eur", "failed:afr"]},
        {"open": False, "seen": ["failed:eur"]},
        {"open": False, "seen": []},
        None,
    ]


def test_the_two_long_lists_fold_under_their_titles() -> None:
    """Each list's title line holds its badges and the legend's chevron, a real button saying
    whether it is open, folded in the page as it comes and named « show » until legend.js names
    it (applyStatic, in the page's language); the regions' body holds their list, the
    one of other meshes its folders, each folding on its own. One mesh of Live's, the host's
    latest: the one choice is X-Plane's or Live's, above the folded list. The other meshes'
    title as plain to see as the card's."""
    html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    lists = (("regions", "regions", "regions-ours"), ("others", "other_mesh", "other-meshes"))
    for name, words, inside in lists:
        head = html.index(f'id="{name}-head"')
        button = html.index(
            f'<button type="button" class="legend-fold is-closed" id="{name}-fold" '
            f'aria-expanded="false" aria-controls="{name}-body"'
        )
        assert head < html.index(f'id="{name}-badges"') < button
        show = f'data-i18n-title="{words}.fold_show" data-i18n-aria-label="{words}.fold_show"'
        assert show in html[button : html.index("</button>", button)]  # named before legend.js
        body = html.index(f'<div class="fold-body is-folded" id="{name}-body"')
        assert button < body < html.index(f'id="{inside}"')
    body = html.index('<div class="fold-body is-folded" id="regions-body"')
    others = html.index('<div class="sub-question" id="others-block">', body)
    between = html[body:others]
    assert "regions.ours_source" in between
    assert between.count("<div") == between.count("</div>"), "the regions' body closed before"
    assert others < html.index('id="others-head"')
    assert re.findall(r'name="mesh" value="(\w+)"', html) == ["xplane", "live", "folder"]
    assert html.index('id="regions-head"') < html.index('name="mesh"') < body
    title = '<span id="regions-own" data-i18n="regions.title">The mesh, by region</span>'
    assert title in html  # applyStatic writes the title's words alone, not over its chevron
    css = (UI_DIR / "live.css").read_text(encoding="utf-8")
    assert ".fold-body.is-folded { display: none; }" in css  # hidden, still searched (shownText)
    # under the floated title whatever follows the folded body
    assert ".question > .fold-body.is-folded ~ * { clear: both; }" in css
    title = "#others-head .sub-question-title { font-size: var(--fs-title-2); color: var(--fg); }"
    assert title in css  # the title of the other meshes as plain to see as the card's


def test_choosing_the_mesh_opens_or_folds_the_regions() -> None:
    """Live's mesh shown opens the list of regions, which it needs; X-Plane's folds it: one rule
    (showMesh) for a click on the mesh, the page opening, Undo and a save elsewhere, acting only as
    the mesh shown changes and marking no new need seen, which still opens the list."""
    js = (UI_DIR / "live.js").read_text(encoding="utf-8")
    start = js.index("function showMesh(")
    show = js[start : js.index("\n}\n", start)]
    assert 'folds.regions?.choose(mesh === "live", false);' in show
    fill = js[js.index("function fillSettings(") :]
    assert "meshChanged();" in fill[: fill.index("\n}\n")]  # the form filled
    assert "drawMeshUsed();" in fill[: fill.index("\n}\n")]  # the mesh saved, marked
    changed = js[js.index("function meshChanged(") :]
    changed = changed[: changed.index("\n}\n")]
    for call in ("showMesh(meshChosen());", "drawMeshFolder();", "drawRivers(last);"):
        assert call in changed  # all that follows the mesh chosen
    assert 'input.addEventListener("change", meshChanged);' in js  # a mesh clicked


def _page(call: str, cases: list) -> list:
    """live.js ``call`` on each case's arguments, in English."""
    script = (
        f"const live = await import({json.dumps((UI_DIR / 'live.js').as_uri())});"
        f"const cases = {json.dumps(cases)};"
        f"console.log(JSON.stringify(cases.map((args) => live.{call}(...args))));"
    )
    out = subprocess.run(
        [NODE or "node", "--input-type=module", "-e", script],
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(out.stdout)


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_a_region_s_row() -> None:
    """A region's row: Install while it is not on the disk, Download while it lacks something,
    Update while it has every file and some from a world before (``update`` all of ``download``),
    its state saying how much is left, or that its soft banks alone are missing; no button once
    the whole region is there and current. Queued: no download offered, its Delete greyed with
    why, its place and its Cancel on its line, before any failure. The download stays offered
    while another download runs, Delete greyed then; the running one's Stop says it empties the
    queue, and where no download shows one, the first queued row has it. A failure is the region's
    own word, never the download's. Sizes under a gigabyte in megabytes; newer files waiting for
    Live's next start: « Update ready » alone on its line, no « Up to date » beside it."""
    eur = {"region": "eur", "phase": "downloading"}
    na = {"id": "na", "download": 1e9}
    mine = {"id": "na", "squares": 3, "size": 1e9}

    def args(region_id, mine, r, progress, running=True) -> list:
        # Live stopped, X-Plane closed, Live's folder fit, regions queued
        return [region_id, mine, r, progress, running, True, False, False, True]

    cases = [
        args("na", mine, {**na, "queued": 1, "failed": "x"}, eur),
        args("sa", None, {"id": "sa", "download": 5e9, "queued": 2}, eur),
        args("na", mine, {**na, "failed": "x"}, eur),
        args("eur", {"id": "eur"}, {"id": "eur", "download": 1e9}, eur),
        args(
            "eur", {"id": "eur"}, {"id": "eur", "download": 1e9}, {**eur, "phase": "failed"}, False
        ),
        args("na", mine, {**na, "queued": 1}, None, False),  # behind a deletion or the night grids
        args("na", mine, {**na, "download": 0}, None, False),
        args("na", mine, na, None, False),
        args("afr", None, {"id": "afr", "download": 1e9}, None, False),
        args("na", mine, {**na, "update": 1e9}, None, False),  # whole, some squares made again
        args("na", mine, {**na, "update": 4e8}, None, False),  # short of squares too
        args("na", {**mine, "squares": 50, "size": 4e8}, {**na, "download": 3e8}, None, False),
        args("na", mine, {**na, "download": 0, "waiting": True}, None, False),
        args("afr", None, {"id": "afr", "download": 5e8}, None, False),
        args("na", mine, {**na, "download": 3e5}, None, False),  # a few kilobytes left
        args("na", mine, {**na, "rivers_bytes": 1e9}, None, False),
        args("na", mine, {**na, "rivers_bytes": 4e8}, None, False),  # squares lacking too
    ]
    rows = [
        {
            "acts": [b["act"] for b in row["buttons"]],
            "greyed": [bool(b.get("disabled")) for b in row["buttons"]],
            "why": [bool(b.get("title")) for b in row["buttons"]],
            "state": row["state"],
            "size": row["size"],
            "labels": [b["label"] for b in row["buttons"]],
            "line": row["line"]
            and {
                "progress": bool(row["line"].get("progress")),
                "button": (row["line"].get("button") or {}).get("act"),
                "warn": bool(row["line"].get("warn")),
                "text": row["line"].get("text"),
            },
        }
        for row in _page("regionRow", cases)
    ]
    queued_line = {
        "progress": False,
        "button": "unqueue",
        "warn": False,
        "text": "Waiting: next in line",
    }
    assert rows[0] == {
        "acts": ["arm"],
        "greyed": [True],
        "why": [True],
        "state": rows[0]["state"],
        "size": "3 squares on the disk, 1.00 GB",
        "labels": ["Delete"],
        "line": queued_line,
    }
    assert rows[1]["acts"] == [] and rows[1]["state"] == ""
    assert rows[1]["line"] == {**queued_line, "text": "Waiting: 2 ahead of it"}
    assert rows[2]["acts"] == ["download", "arm"] and rows[2]["greyed"] == [False, True]
    assert rows[2]["line"]["warn"] and not rows[2]["line"]["button"]  # its failure
    assert rows[3]["acts"] == ["cancel"] and rows[3]["why"] == [True]
    assert rows[3]["line"]["progress"]
    assert rows[4]["line"] is None  # a failed download says nothing by itself
    assert rows[5]["acts"] == ["cancel", "arm"] and rows[5]["why"] == [True, True]
    assert rows[6]["acts"] == ["arm"] and rows[6]["greyed"] == [False]
    assert rows[6]["state"] == "Up to date"
    assert rows[7]["acts"] == ["download", "arm"] and rows[7]["labels"][0] == "Download"
    assert rows[7]["state"] == "1.00 GB left for the whole region"
    assert rows[8]["acts"] == ["download"] and rows[8]["state"] == ""
    assert rows[8]["labels"] == ["Install"]  # a region not on the disk
    assert rows[9]["labels"][0] == "Update" and rows[9]["state"] == "Update: 1.00 GB"
    assert rows[10]["labels"][0] == "Download"
    assert rows[11]["size"] == "50 squares on the disk, 400 MB"
    assert rows[11]["state"] == "300 MB left for the whole region"
    assert rows[12]["state"] == ""
    assert (
        rows[12]["line"]["text"] == "Update ready: in place at Live's next start, X-Plane closed."
    )
    assert rows[13]["size"] == "500 MB"
    assert rows[14]["state"] == "< 1 MB left for the whole region"
    assert rows[15]["labels"][0] == "Download"
    assert rows[15]["state"] == "Soft banks missing: 1.00 GB"
    assert rows[16]["state"] == "1.00 GB left for the whole region"


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_saving_soft_banks_offers_the_masks_the_regions_lack() -> None:
    """At each save that uses them, until « Not now ». The size is the whole download, and the
    question says so where a region is short of more than its masks."""
    settings = [
        [{"mesh": "live", "rivers_fade": True}],
        [{"mesh": "folder", "rivers_fade": True}],
        [{"mesh": "live", "rivers_fade": False}],
        [{"mesh": "xplane", "rivers_fade": True}],
        [None],
    ]
    assert _page("regionBanks", settings) == [True, True, False, False, False]

    eur = {"id": "eur", "download": 3e9, "rivers_bytes": 3e9}
    na = {"id": "na", "download": 9e9, "rivers_bytes": 1e9}
    whole = {"id": "sa", "download": 0, "rivers_bytes": 0}
    absent = {"id": "afr", "download": 5e9, "rivers_bytes": 0}
    running = {"region": "eur", "phase": "downloading"}
    cases = [
        [{"list": [eur, na, whole, absent], "progress": None}],
        [{"list": [eur, whole, absent], "progress": None}],
        [{"list": [eur, {**na, "queued": 1}], "progress": running}],
        [{"list": [whole, absent], "progress": None}],
        [None],
    ]
    nothing = {"ids": [], "size": 0, "more": False}
    got = _page("banksMissing", cases)
    both = {"ids": ["eur", "na"], "size": 12e9, "more": True}
    banks_alone = {"ids": ["eur"], "size": 3e9, "more": False}
    assert got == [both, banks_alone, nothing, nothing, nothing]

    js = (UI_DIR / "live.js").read_text(encoding="utf-8")
    assert "if (regionBanks(saved) && !banksLater) offerBanks();" in js
    assert "if (!regionBanks(before)) banksLater = false;" in js


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_a_newer_mesh_is_offered_on_live_s_screen() -> None:
    """The window's top offers the regions on the disk whose Update is to click, in the regions'
    order, their sizes summed, its button queuing them (``ids``), greyed while Live runs and saying
    why, why the last try stopped beside it; else the update downloading, its progress once its
    size is known, another region due before it, then its newer files put in place, counted; else
    updates queued behind another download; else the newer files waiting for Live's next start.
    Nothing for an Install, a region not on the disk, a released Live's, nor where Live's folder is
    unfit."""
    eur = {"id": "eur", "download": 2e9, "update": 2e9}
    na = {"id": "na", "download": 1e9, "update": 1e9}
    mine = [{"id": "eur"}, {"id": "na"}]
    running = {
        "region": "eur",
        "phase": "downloading",
        "done_bytes": 5e8,
        "total_bytes": 2e9,
        "squares_done": 40,
        "squares": 120,
    }

    def status(ours, listed, progress=None, folder_problem=None, state="idle"):
        regions = {"ours": ours, "list": listed, "progress": progress}
        return [{"state": state, "regions": regions, "checks": {"folder_problem": folder_problem}}]

    cases = [
        status(mine, [eur]),
        status(mine, [na, eur]),  # the regions' order, whatever the list's
        status(mine, [{**eur, "update": 5e8}]),  # squares lacking too: an Install
        status([], [eur]),  # not on the disk
        status(mine, [{**eur, "queued": 1}]),
        status(mine, [{**eur, "unread": True}]),
        status(mine, [eur], folder_problem="no room"),
        status(mine, [eur], running),
        status(mine, [eur, na], running),  # another region due first
        status(mine, [{"id": "eur", "download": 0, "update": 0, "waiting": True}]),
        status(mine, [{"id": "eur", "download": 0, "update": 0}]),  # up to date
        [{"checks": {}}],  # the regions not read yet
        status(mine, [eur], {**running, "phase": "starting", "total_bytes": 0}),
        status(mine, [eur], {**running, "phase": "cancelled"}),  # its Stop: offered again
        status(mine, [{**eur, "failed": "the disk is full"}], {**running, "phase": "failed"}),
        status(mine, [{**eur, "queued": 1}], {**running, "region": "afr"}),  # behind an Install
        status(mine, [eur], state="streaming"),  # in flight: greyed, saying why
        status(  # downloaded, its newer files put in place
            mine,
            [{"id": "eur", "download": 0, "update": 0, "waiting": True}],
            {**running, "phase": "installing", "installed": 1200, "to_install": 2574},
        ),
    ]
    views = _page("meshUpdateView", cases)
    assert views[0] == {
        "text": "A newer mesh is ready: Europe, 2.00 GB to download.",
        "ids": ["eur"],
        "off": False,
    }
    assert views[1] == {
        "text": "A newer mesh is ready: Europe and North America, 3.00 GB to download.",
        "ids": ["eur", "na"],
        "off": False,
    }
    assert views[2:4] == [None] * 2 and views[5:7] == [None] * 2
    queued = {"text": "The newer mesh waits its turn: Europe.", "ids": [], "off": False}
    assert views[4] == queued
    assert views[7] == {
        "text": "Downloading the newer mesh: Europe, 500 MB of 2.00 GB downloaded,"
        " 40 of 120 squares.",
        "ids": [],
        "off": False,
    }
    assert views[8]["ids"] == ["na"]
    assert views[9] == {
        "text": "The newer mesh is downloaded: Europe, in place at Live's next start,"
        " X-Plane closed.",
        "ids": [],
        "off": False,
    }
    assert views[10] is None and views[11] is None
    assert views[12]["text"] == "Downloading the newer mesh: Europe…"
    assert views[13] == views[0]
    assert views[14] == {
        "text": "A newer mesh is ready: Europe, 2.00 GB to download."
        " Stopped: the disk is full. Click Update to go on from there.",
        "ids": ["eur"],
        "off": False,
    }
    assert views[15] == queued
    assert views[16] == {
        "text": "A newer mesh is ready: Europe, 2.00 GB to download."
        " Update once Live is stopped: in flight, the download would slow the photos.",
        "ids": ["eur"],
        "off": True,
    }
    assert views[17] == {
        "text": "Installing the newer mesh: Europe, 1,200 of 2,574 squares.",
        "ids": [],
        "off": False,
    }


def test_the_window_puts_back_a_region_a_power_cut_left_aside(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A region renamed aside for its update, the computer stopped before the update took its
    place: the window, as it opens, puts it back, before it reads the regions into their lists."""
    from orthostudio.live import aoregions, osxpregions
    from orthostudio.live.pack import live_root

    monkeypatch.setattr(session, "keep_region_lists", lambda xp, log: None)
    aside = osxpregions.regions_dir(live_root()) / ".z_osxp_eur.old"
    aside.mkdir(parents=True)
    (aside / aoregions.MARKER).write_text("{}")
    lines: list[str] = []
    LiveControl(checks=checks(), echo=lines.append).keep_region_lists_aside().join(5)
    assert (osxpregions.mesh_dir(live_root(), "eur") / aoregions.MARKER).exists()
    assert not aside.exists() and any("put back" in line for line in lines)


def test_the_overlays_setting(home: Path) -> None:
    assert LiveSettings().overlays == "auto"
    save_settings(LiveSettings(overlays="off"))
    assert load_settings().overlays == "off"
    assert control_module.options_for(load_settings()).overlays == "off"
    settings_file().write_text('[stream]\noverlays = "everywhere"\n')
    assert load_settings().overlays == "auto"


def test_the_plugin_speaks_the_window_s_language(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    stream = FakeStream()
    c = LiveControl(
        prepare=stream.prepare,
        follow=stream.follow,
        finish=stream.finish,
        checks=checks(),
        echo=lambda _: None,
        lists=lambda root: (None, {}),
    )
    assert c.language == "en"
    assert c.start()
    wait_for(lambda: c.state == STREAMING)
    c.set_language("fr")  # the window's selector, while it streams
    assert stream.language() == "fr"  # the plugin's next answer says it
    assert load_settings().language == "fr"  # kept for the next starts
    assert control_module.options_for(load_settings()).language == "fr"
    with pytest.raises(ValueError):
        c.set_language("de")
    c.stop()
    assert c.wait_idle(5)


def test_the_disk_space_is_raised_to_the_floor_of_its_zooms(home: Path) -> None:
    """20 GB by default; never under 10 GB at 16/18 nor 20 GB with 8192 px textures (16/19, 17/19):
    a smaller space is raised rather than refused, as a 20-minute flight at 17/19 took 11.7 GB of
    textures given 4 (2026-10-12); nought or less stays wrong."""
    assert LiveSettings().disk_gb == 20
    assert LiveSettings(disk_gb=4).disk_gb == 10
    assert LiveSettings(disk_gb=12, max_zoom=17, max_zoom_airports=19).disk_gb == 20
    assert LiveSettings(disk_gb=12, max_zoom=16, max_zoom_airports=19).disk_gb == 20
    assert LiveSettings(disk_gb=12).disk_gb == 12
    with pytest.raises(ValidationError):
        LiveSettings(disk_gb=0)


def test_the_buttons_draw_osxp_s_own_icons() -> None:
    """OrthoStudio XP's sheet sizes its icons (.icon) and no longer a button's svg: in the Mac
    app's WebKit the bin and Quit's sign, left as svg, came out 0 px wide (2026-11-09)."""
    html = (UI_DIR / "index.html").read_text()
    assert 'class="icon icon-bin"' in html
    assert 'class="icon icon-quit"' in html


def test_a_start_ends_the_line_of_an_install_over(home: Path, monkeypatch) -> None:
    """An install over stays in the regions' answer until Live starts: that start uses it, and the
    page's line of one failed or stopped goes with it (the campaign of 2026-11-18 still read a
    finished install's line in flight). An install still running stays."""
    monkeypatch.setattr(control_module, "xplane_running", lambda: False)
    stream = FakeStream()
    c = control_for(stream)

    class Over:
        region = None

        def snapshot(self) -> dict:
            return {"region": "eur", "phase": "done"}

    c._download = Over()
    assert c.regions()["progress"]["phase"] == "done"
    assert c.start()
    assert c.regions()["progress"] is None
    wait_for(lambda: c.state == STREAMING)
    c.stop()
    assert c.wait_idle(5)


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_zooms_offer_16_16_airports_as_the_rest() -> None:
    """16/16 among the zooms, between the lighter 15/17 and the package's 16/18, said in both
    languages."""
    js = (UI_DIR / "live.js").read_text(encoding="utf-8")
    choices = js[
        js.index("const ZOOM_CHOICES = [") : js.index("];", js.index("const ZOOM_CHOICES"))
    ]
    assert re.findall(r"\[(\d+), (\d+), ", choices) == [
        ("15", "17"),
        ("16", "16"),
        ("16", "18"),
        ("16", "19"),
        ("17", "19"),
    ]
    words = _strings()
    assert words["en"]["zoom.choice_even"] == "16/16 · airports as the rest"
    assert words["fr"]["zoom.choice_even"] == "16/16 · aéroports comme le reste"
    assert (
        "16/16" in words["en"]["zoom.choices_help"] and "16/16" in words["fr"]["zoom.choices_help"]
    )


def _jump_page(statuses: list[dict]) -> dict:
    """live.js jumpView and headline of each status, in English and in French, and the list's
    words for each point of the last status's (jumpPointLabel); their spaces plain."""
    live = json.dumps((UI_DIR / "live.js").as_uri())
    script = (
        f"import {{ jumpView, jumpPointLabel, headline }} from {live};"
        f"import {{ setLanguage }} from {json.dumps((UI_DIR / 'strings.js').as_uri())};"
        f"const statuses = {json.dumps(statuses)}; const out = {{}};"
        "for (const lang of ['en', 'fr']) { setLanguage(lang);"
        " out[lang] = statuses.map((s) => ({ view: jumpView(s), title: headline(s)[0] })); }"
        "out.labels = statuses.at(-1).stream.streamer.jump.points.map(jumpPointLabel);"
        "console.log(JSON.stringify(out));"
    )
    out = subprocess.run(
        [NODE or "node", "--input-type=module", "-e", script],
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(re.sub(r"\\u00a0|\\u202f|\u00a0|\u202f", " ", out.stdout))


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_flight_says_the_season_of_the_photos() -> None:
    """The one the stream builds in; else the one chosen, or the flight's date in X-Plane."""
    streamed = {**_streaming(season="autumn"), "settings": {"season": "winter", "disk_gb": 40}}
    chosen = {"state": "idle", "checks": {}, "settings": {"season": "winter"}}
    by_date = {"state": "idle", "checks": {}, "settings": {"season": "auto"}}
    views = _views([streamed, chosen, by_date])
    assert [v["flight"]["rows"][-1] for v in views["en"]] == [
        ["Season", "Autumn"],
        ["Season", "Winter"],
        ["Season", "Date of the flight in X-Plane"],
    ]
    assert [v["flight"]["rows"][-1][1] for v in views["fr"]] == [
        "Automne",
        "Hiver",
        "Date du vol dans X-Plane",
    ]


def test_the_state_stands_over_the_cards_in_its_colour() -> None:
    """Out of its card, level with the map's title, one colour a state; it stays in view."""
    html = (UI_DIR / "index.html").read_text()
    column = html[html.index('<div class="plan-steps">') :]
    assert column.index('id="state-head"') < column.index('<section class="plan-step')
    js, css = (UI_DIR / "live.js").read_text(), (UI_DIR / "live.css").read_text()
    assert "`live-state-head is-${dot}`" in js
    for dot, colour in {
        "done": "ok",
        "running": "accent",
        "waiting": "warn",
        "failed": "fail",
    }.items():
        rule = re.search(rf"\n\.live-state-head\.is-{dot} \{{([^}}]*)\}}", css)
        assert rule and f"color: var(--{colour});" in rule.group(1), dot
        assert f"background: var(--{colour}-soft);" in rule.group(1), dot
    assert re.search(r"\n  \.live-state-head \{[^}]*position: sticky;", css)


def test_each_message_stands_under_the_line_it_is_about() -> None:
    html = (UI_DIR / "index.html").read_text()
    lines = re.split(r'(?=<div class="plan-line">)', html[: html.index('class="actions live-')])
    under = {
        "set-provider": ["provider-note", "source-trouble", "source-error"],
        "set-zooms": ["zoom-memory", "zoom-quality", "zoom-disk"],
        "departure": ["departure-plan", "departure-help", "departure-update", "departure-error"],
    }
    for control, messages in under.items():
        line = next(part for part in lines if f'id="{control}"' in part)
        for message in messages:
            assert line.index(f'id="{control}"') < line.index(f'id="{message}"'), message


def test_the_checks_and_the_log_open_from_the_foot() -> None:
    """One at a time, over the page, the count of the checks always in sight."""
    html = (UI_DIR / "index.html").read_text()
    foot = html[html.index('<footer class="statusbar') : html.index("</footer>")]
    assert foot.count('name="foot"') == 2
    for part in ("checks-count", "checks", "log-file", "log"):
        assert html.count(f'id="{part}"') == 1 and f'id="{part}"' in foot, part
    words = _strings()
    for lang in ("en", "fr"):
        assert all("{n}" in words[lang][f"checks.{kind}"] for kind in ("done", "warn", "failed"))
    js = (UI_DIR / "live.js").read_text()
    # closed as Build's checks are (static/foot.js), and by a change of screen
    assert 'import("../static/foot.js")' in js and "foot.bindFoot();" in js
    assert "function showScreen(name, question = null) {\n  footTools?.closeFoot();" in js


def test_a_refusal_stays_while_it_holds() -> None:
    """Read every second, the status leaves it there, beside the reason Live stopped for; the next
    button or a new situation takes it away."""
    html = (UI_DIR / "index.html").read_text()
    assert html.count('id="refused" role="alert" hidden') == 1
    js = (UI_DIR / "live.js").read_text()
    act = js[js.index("async function act(path, body) {") :]
    act = act[: act.index("\n}\n")]
    order = ("refusal = null;", "await api(path", 'await api("status")', "refusal = { text, when:")
    assert 'if (shownScreen !== "live") toast(text);' in act  # the settings have no line for it
    assert sorted(order, key=act.index) == list(order)
    assert "if (refusal && refusal.when !== situation(status)) refusal = null;" in js


def test_the_foot_names_x_plane_s_folder_as_build_s() -> None:
    """First in the bar, its home written "~" and its end kept when it is long, by Build's rule."""
    from orthostudio.ui import ui_dir

    html, js = ((UI_DIR / name).read_text() for name in ("index.html", "live.js"))
    foot = html[html.index('<footer class="statusbar') : html.index("</footer>")]
    assert foot.index('id="foot-xplane"') < foot.index('id="checks-count"')
    assert "osxpWords.shortPath(path)" in js
    assert "shortPath(x.path)" in (ui_dir() / "app.js").read_text()
    assert "osxpWords.setUserHome(status.user_home);" in js
    assert all("foot.no_xplane" in words for words in _strings().values())


def test_the_page_says_it_is_checking_until_live_answers() -> None:
    """The page shows a state and a disabled Start Live while it waits for the first status."""
    html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    title = html[html.index('id="state-title"') : html.index("</h1>")]
    lead = html[html.index('id="state-lead"') :].split("</p>")[0]
    button = html[html.index('id="start-btn"') :].split(">")[0]
    assert title == 'id="state-title" data-i18n="state.checking">Checking…'
    assert 'data-i18n="state.checking_lead"' in lead
    assert button.endswith(" disabled")
    for words in _strings().values():
        assert words["state.checking"] and words["state.checking_lead"]


def test_the_next_step_s_button_is_blue() -> None:
    """Start Live at rest, then Start X-Plane as soon as it can be pressed; never both."""
    html, js = ((UI_DIR / name).read_text() for name in ("index.html", "live.js"))
    assert 'class="btn btn-primary" id="start-btn"' in html
    assert 'class="btn" id="xplane-btn"' in html
    assert '$("xplane-btn").disabled = !canLaunch;' in js
    assert '$("xplane-btn").classList.toggle("btn-primary", canLaunch);' in js


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_jump_s_block() -> None:
    """The window's jump (orthostudio.live.jump): its buttons as Live says which jumps can be
    made (``open``, X-Plane's menu's too); why not in words, and how the last jump goes; X-Plane
    held still for it said as a jump, not a start."""
    points = [  # the plan's points ahead, its TOD a marker
        {"index": 3, "ident": "LUMAV", "min": 9, "marker": False},
        {"index": 4, "ident": "TOD", "min": 15, "marker": True},
    ]
    every = ["tod", "point", "minutes"]
    statuses = [
        {"state": "idle", "checks": {}},
        _streaming(jump={"state": "idle", "can": None, "points": points, "open": []}),
        _streaming(
            jump={
                "state": "idle",
                "can": {"ok": True, "why": None},
                "points": points,
                "open": every,
            }
        ),
        _streaming(
            jump={
                "state": "idle",
                "can": {"ok": False, "why": "low"},
                "points": [],
                "open": [],
                "tod_why": "off-plan",
                "plan_why": "off-plan",
            }
        ),
        _streaming(
            jump={
                "state": "holding",
                "to": "TOD",
                "can": {"ok": True},
                "points": points,
                "open": [],
            }
        ),
        _streaming(
            jump={
                "state": "refused",
                "code": "ground",
                "to": "LSGG",
                "ground_ft": 13123,
                "can": {"ok": True},
                "points": points[:1],
                "open": ["point", "minutes"],
                "tod_why": "no-tod",
            }
        ),
    ]
    done = {
        "state": "done",
        "to": "TOD -10 NM",
        "can": {"ok": True},
        "points": points,
        "open": every,
    }
    statuses += [
        _streaming(jump={**done, "direct_to": "TRL", "fms": "ok"}),
        _streaming(jump={**done, "direct_to": "TRL", "fms": "stopped"}),
        _streaming(jump={**done, "direct_to": "TRL"}),  # the plugin's word not in yet, or none
    ]
    listed = [  # the list's points: their minutes, TOD a marker, one too slow to count
        {"index": 3, "ident": "DDM", "min": 4, "marker": False},
        {"index": 4, "ident": "TOD", "min": 22, "marker": True},
        {"index": 5, "ident": "TRL", "min": None, "marker": False},
    ]
    statuses.append(_streaming(jump={**done, "points": listed}))
    statuses[4]["stream"]["data"] = "stale"  # X-Plane held still
    statuses[4]["stream"]["start"] = {"name": "TOD", "jump": True, "held": True, "ready": False}
    page = _jump_page(statuses)
    en, fr = page["en"], page["fr"]
    assert en[0]["view"] is None  # Live not running: no block
    assert en[1]["view"]["why"].startswith("Jumps are made in flight.")
    assert en[2]["view"] == {
        "open": every,
        "why": "",
        "todWhy": "",
        "planWhy": "",
        "points": points,
        "said": "",
        "refused": False,
    }
    assert en[3]["view"]["why"] == "Below 10,000 ft: jumps are made higher, far from the ground."
    assert fr[3]["view"]["why"] == "Sous 10 000 ft : les sauts se font plus haut, loin du sol."
    assert en[3]["view"]["planWhy"] == (
        "Your SimBrief plan is not this flight's: it is far from the aircraft (over 54 NM), or"
        " flown the other way."
    )
    assert en[3]["view"]["todWhy"] == en[3]["view"]["planWhy"]
    assert en[5]["view"]["planWhy"] == ""  # a plan of this flight, its top of descent behind
    assert en[4]["view"]["said"] == "Jumping to TOD: X-Plane waits while the ground there is built."
    assert (en[4]["title"], fr[4]["title"]) == ("Jumping to TOD", "Saut vers TOD")
    assert en[5]["view"]["refused"] is True
    assert en[5]["view"]["todWhy"] == "No top of descent ahead in your plan."
    assert en[5]["view"]["said"] == (
        "No jump to LSGG: the ground there reaches 13,123 ft, too close below the aircraft."
    )
    assert fr[5]["view"]["said"] == (
        "Pas de saut vers LSGG : le sol y monte à 13 123 ft, trop près sous l'avion."
    )
    sharpens = " The ground sharpens within 15 to 45 s, as X-Plane reads its textures again."
    assert en[6]["view"]["said"] == (
        "The aircraft is at TOD -10 NM, and Live made the DIRECT TO TRL in its FMS." + sharpens
    )
    assert en[7]["view"]["said"].startswith(
        "The aircraft is at TOD -10 NM. Live could not make the DIRECT TO TRL in its FMS"
    )
    assert en[8]["view"]["said"] == (
        "The aircraft is at TOD -10 NM. Make a DIRECT TO TRL in your FMS." + sharpens
    )
    assert fr[6]["view"]["said"].startswith("L'avion est à TOD -10 NM, et Live a fait le DIRECT TO")
    assert page["labels"] == ["DDM · 4 min", "— TOD · 22 min —", "TRL"]


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_another_tool_s_mesh_chosen_and_refused_blocks_the_start_with_its_folder() -> None:
    """Another tool's mesh chosen but not there, holding no mesh, or without its folder: the start
    is blocked with words naming its folder, Live's own regions installed or not; a usable one,
    a square without mesh in flight never offers to choose another tool's mesh."""
    from test_live_front import _said_in_both_languages

    def chosen(unused):
        return {"folder": "/Volumes/T7/XPME", "squares": 0, "overlays": [], "unused": unused}

    statuses = [
        {"state": "idle", "checks": checks(chosen_mesh=chosen("gone"))()},
        {"state": "idle", "checks": checks(chosen_mesh=chosen("no_mesh"), mesh_found=False)()},
        {"state": "idle", "checks": checks(chosen_mesh=chosen("unnamed"))()},
        {
            "state": "streaming",
            "checks": checks(chosen_mesh=chosen(None))(),
            "stream": {
                "data": "stale",
                "start": {"held": True, "name": "FAOR"},
                "notice": {"region": "afr"},
            },
        },
    ]
    heads = _said_in_both_languages("headline", statuses)
    assert heads["en"][0] == [
        "Not ready",
        "The mesh chosen in Settings is not there (/Volumes/T7/XPME): is its disk unplugged?",
        "failed",
    ]
    assert heads["fr"][0][1].startswith("Le mesh choisi dans les Réglages est introuvable")
    assert heads["en"][1][1].startswith("No mesh Live can use in the folder chosen in Settings")
    assert heads["en"][2][1].startswith("Another tool's mesh is chosen in Settings without")
    assert heads["en"][3][1] == "No mesh here: X-Plane shows its own scenery. Install Africa."


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_pause_in_the_window() -> None:
    """Live's pause (Streamer.begin_standby): « Pause Live » while Live follows the aircraft, greyed
    otherwise; « Resume Live » once asked, whatever its phase; what is left to finish, then
    paused, in the state, or waiting where X-Plane has no scenery of its own round the aircraft;
    the textures' card says it is paused."""
    from test_live_front import _said_in_both_languages

    def standing_by(state: str | None, can: bool = True, left: int = 0):
        status = _streaming(standby={"state": state, "can": can, "left": left})
        status["stream"]["start"] = None
        return status

    statuses = [
        {"state": "idle", "checks": {}},
        standing_by(None),
        standing_by(None, can=False),
        standing_by("finishing", left=37),
        standing_by("finishing", left=1),
        standing_by("paused"),
        standing_by("finishing"),  # before the first count
        standing_by("waiting"),
    ]
    for state, can in ((None, False), (None, True), ("paused", False)):
        gone = standing_by(state, can=can)
        gone["checks"]["xplane_running"] = False
        statuses.append(gone)
    views = _said_in_both_languages("standbyView", statuses)
    en, fr = views["en"], views["fr"]
    assert en[0] is None  # Live not running: no button
    assert en[1] == {"on": False, "label": "Pause Live", "disabled": False}
    assert en[2]["disabled"] is True  # at a start, in a jump, X-Plane silent
    assert en[3] == {"on": True, "label": "Resume Live", "disabled": False}
    assert en[7] == en[3]  # waiting: Resume all the same
    assert (fr[1]["label"], fr[3]["label"]) == ("Mettre Live en pause", "Reprendre Live")
    assert en[8] is None  # X-Plane still to start: its button stands there
    assert (en[9], en[10]) == (en[1], en[3])  # never taken away where it can be pressed
    heads = _said_in_both_languages("headline", statuses)
    assert heads["en"][1][0] == "Following the aircraft"
    assert heads["en"][3][0] == "Pausing: 37 textures to finish"
    assert heads["fr"][3][0] == "Mise en pause : 37 textures à finir"
    assert heads["en"][4][0] == "Pausing: 1 texture to finish"
    assert heads["en"][5] == [
        "Live paused",
        "Nothing is downloaded or built. X-Plane shows its own scenery where it loads new ground. "
        "Resume when you are back, then Jump ahead brings Live's photos at once.",
        "waiting",
    ]
    assert heads["fr"][5][0] == "Live en pause"
    assert "Reprenez à votre retour, puis Sauter en avant" in heads["fr"][5][1]
    assert (heads["en"][6][0], heads["fr"][6][0]) == ("Pausing…", "Mise en pause…")
    assert heads["en"][7] == [
        "Pause waiting",
        "Around the aircraft, X-Plane's own scenery is not installed: Live lays its own there so "
        "that the flight does not stop, and pauses once X-Plane has its own all around.",
        "running",
    ]
    assert heads["fr"][7][0] == "Pause en attente"
    assert "pour que l'avion ne s'arrête pas" in heads["fr"][7][1]
    builds = _views(statuses[5:6])
    assert builds["en"][0]["build"]["state"] == ["Paused", ""]
    assert builds["fr"][0]["build"]["state"] == ["En pause", ""]
    words = _strings()
    assert words["en"]["jump.why.standby"] == "Pause asked: Resume Live first."
    assert words["fr"]["jump.why.standby"] == "Pause demandée : Reprendre Live d'abord."


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_every_refusal_of_a_jump_has_its_words() -> None:
    """Each code Live refuses a jump with (orthostudio.live.jump, and the stream's own) is worded
    in both languages."""
    source = (Path(api_module.__file__).parent / "jump.py").read_text(encoding="utf-8")
    codes = set(re.findall(r'JumpRefusedError\("([\w-]+)"\)', source))
    codes |= set(re.findall(r'return "([\w-]+)"', source))
    codes |= {"plugin", "no-data", "ground", "off"}  # the stream's (streamer.run)
    assert {"beyond", "behind", "low", "network", "ground-start", "standby"} <= codes
    words = _strings()
    for lang in ("en", "fr"):
        assert not [c for c in sorted(codes) if f"jump.why.{c}" not in words[lang]], lang


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_another_tool_s_mesh_chosen_with_its_folder() -> None:
    """The third choice of the mesh: its folder's row under the choices, typed or chosen, saved
    with the rest at Save; under it what Live takes there, the engine's facts, no tool named."""
    from test_live_front import _said_in_both_languages

    html = (UI_DIR / "index.html").read_text()
    row = html.index('id="mesh-folder-row"')
    assert html.index('name="mesh" value="folder"') < row < html.index('id="mesh-folder-said"')
    assert 'id="mesh-folder-choose"' in html[row : html.index("</div>", row)]
    js = (UI_DIR / "live.js").read_text()
    assert 'mesh_folder: $("set-mesh-folder").value.trim(),' in js  # formSettings
    assert '$("set-mesh-folder").value = settings.mesh_folder || "";' in js  # fillSettings
    for words in _strings().values():
        for key in ("mesh.folder", "mesh.folder_note", "mesh.folder_gone", "mesh.folder_no_mesh"):
            assert "AutoOrtho" not in words[key] and "XPME" not in words[key], key
    one = {"unused": None, "squares": 2554, "overlays": []}
    cases = [
        {**one, "overlays": ["XPME_Overlays"]},
        {**one, "squares": 1},
        {**one, "unused": "gone"},
        {**one, "unused": "no_mesh"},
    ]
    said = _said_in_both_languages("chosenText", cases)
    assert said["en"] == [
        "2554 squares. Roads, forests and buildings: XPME_Overlays.",
        "1 square. No roads, forests or buildings in this folder: Live's where its regions are "
        "installed.",
        "This folder is not there: is its disk unplugged? Live does not start without it.",
        "No mesh Live can use in this folder: choose the one that holds its packs, or check its "
        "files.",
    ]
    assert said["fr"][0] == "2554 carrés. Routes, forêts et bâtiments : XPME_Overlays."


_SOURCE_TEST = f"""
  const m = await import({json.dumps((UI_DIR / "sourcetest.js").as_uri())});
  const s = await import({json.dumps((UI_DIR / "strings.js").as_uri())});
  s.setLanguage("en"); const label = (p) => p.name;
"""


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_rows_and_what_is_said_above_them() -> None:
    got = _in_node(
        _SOURCE_TEST
        + """
      const P = [
        { code: "BI", name: "Bing" }, { code: "A", name: "Esri" }, { code: "E", name: "EOX" },
        { code: "M", name: "Mine", custom: true, extent: "x" },
        { code: "SP", name: "PNOA", extent: "Spain" }, { code: "JP", name: "GSI", extent: "Japan" },
      ];
      const slow = { answer: "slow", ms: 200, mb_s: 1 }, fast = { answer: "fast", ms: 20, mb_s: 9 };
      const silent = { answer: "silent" }, refused = { answer: "refused" };
      const show = (chosen, results) => {
        const { top, countries } = m.testRows(P, chosen, new Map(Object.entries(results)));
        const codes = (rows) => rows.map((row) => row.p.code).join(" ");
        return [codes(top), codes(countries), m.testNote(top, label)];
      };
      console.log(JSON.stringify([
        show("BI", { BI: slow, A: fast }),
        show("BI", { BI: slow, A: fast, E: silent, M: refused }),
        show("BI", { BI: silent }),
        show("BI", { BI: silent, A: slow, E: fast }),
        show("SP", { BI: fast, SP: refused }),
        show("BI", { BI: silent, A: silent, E: silent, M: silent }),
      ]));
    """
    )

    def said(text: str, warning: bool) -> dict[str, Any]:
        return {"text": text, "warning": warning}

    choose = "Click a source to choose it."
    nothing = "Bing does not answer from your connection."
    assert got == [
        ["A BI E M", "SP JP", said(choose, False)],
        ["A BI M E", "SP JP", said(f"The fastest for you first. {choose}", False)],
        ["BI A E M", "SP JP", said(f"{nothing} Test the others.", True)],
        ["E A BI M", "SP JP", said(f"{nothing} Take EOX instead.", True)],
        ["BI SP A E M", "JP", said("PNOA refuses your connection. Take Bing instead.", True)],
        ["BI A E M", "SP JP", said("No source answers. Check your internet connection.", True)],
    ]


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_sources_are_tested_in_turn_until_live_starts() -> None:
    got = _in_node(
        _SOURCE_TEST
        + """
      class Box {
        constructor() {
          Object.assign(this, { dataset: {}, kids: [], on: {}, attrs: {} });
          this.classList = { toggle() {} };
        }
        append(...kids) { this.kids.push(...kids); }
        replaceChildren(...kids) { this.kids = kids; }
        setAttribute(name, value) { this.attrs[name] = value; }
        addEventListener(kind, run) { this.on[kind] = run; }
        querySelector() { return null; }
        close() { this.open = false; }
      }
      const byId = {}, $ = (id) => (byId[id] ??= new Box());
      globalThis.document = { createElement: () => new Box(), getElementById: $ };
      const asked = [], answers = [];
      const turn = () => new Promise((done) => setTimeout(done));
      const card = m.createSourceTest({
        api: (path, { body }) => {
          asked.push(body.code); return new Promise((done) => answers.push(done));
        },
        ask: (dialog) => { dialog.open = true; }, choose() {}, chosen: () => "A", label,
        number: String, place: () => null, providers: () => [
          { code: "A", name: "a" }, { code: "B", name: "b" }, { code: "C", name: "c" }],
      });
      const line = () => ($("source-test-line").hidden ? null
        : $("source-test-said").kids.map((el) => el.textContent ?? el));
      const out = [];
      card.update(true);
      $("source-test-btn").on.click();
      out.push([...asked], line());
      answers.shift()({ answer: "slow", ms: 20, mb_s: 1.5 }); await turn();
      out.push(line());
      $("source-list-btn").on.click();
      $("source-test-all").on.click();
      $("source-test-all").on.click();
      answers.shift()({ answer: "silent" }); await turn();
      out.push([...asked], line());
      card.update(false);
      answers.shift()({ answer: "fast", ms: 20, mb_s: 9 }); await turn();
      out.push([...asked], line(), $("source-test").open, $("source-test-btn").disabled);
      card.update(true);
      out.push(line(), $("source-test-btn").disabled);
      $("source-list-btn").on.click();
      $("source-test-all").on.click();
      card.update(false);
      card.update(true);
      $("source-test-all").on.click();
      while (answers.length) { answers.shift()({ answer: "silent" }); await turn(); }
      out.push(asked.slice(3));
      console.log(JSON.stringify(out));
    """
    )
    figures = "20 ms \u00b7 1.5 MB/s"
    assert got == [
        ["A"],
        ["Testing\u2026"],
        ["Slow", figures],
        ["A", "A", "B"],
        ["a does not answer from your connection. Test the others."],
        ["A", "A", "B"],
        None,
        False,
        True,
        None,
        False,
        ["A", "B", "C"],  # each once, though Live started and stopped meanwhile
    ]
