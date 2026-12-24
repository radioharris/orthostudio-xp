# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The night lights of OrthoStudio XP's tiles (orthostudio.pipeline.lights): one pack, as X-Plane's
list says, from each square's night file."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from orthostudio.live.geo import dsf_rel_path
from orthostudio.live.lights import OBJECTS
from orthostudio.live.meshstore import STAMP
from orthostudio.live.nightwork import night_files
from orthostudio.live.pack import live_root
from orthostudio.model import LIGHTS_PACK, TileRef
from orthostudio.pipeline import lights
from orthostudio.pipeline.pack import PackManifest, write_manifest

T = TileRef(46, 2)
SYNC_CHOSEN, SYNC_AT_START = lights.sync_chosen, lights.sync_at_start  # conftest replaces them
SYNC_AFTER_XPLANE = lights._sync_after_xplane  # this one too


@pytest.fixture
def xplane(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("orthostudio.live.scenery.xplane_running", lambda: False)
    scenery = tmp_path / "X-Plane 12" / "Custom Scenery"
    pack = scenery / "zOrthoStudio_+46+002"
    pack.mkdir(parents=True)
    write_manifest(pack, T, PackManifest(T.name, "BI", 16, files={"night": 3, "night_lum": 35}))
    (scenery / "scenery_packs.ini").write_text(
        "I\n1000 Version\nSCENERY\n\nSCENERY_PACK Custom Scenery/zOrthoStudio_+46+002/\n"
    )
    folder = night_files(live_root()) / "+46+002"
    folder.mkdir(parents=True)
    (folder / "lights.dsf").write_bytes(b"XPLNEDSF lights")
    (folder / STAMP).write_text("whole")
    return scenery.parent


def live_settings(xplane: Path, **values: str) -> None:
    text = "".join(f"{key} = {value}\n" for key, value in values.items())
    (xplane.parent / "home" / "live.toml").write_text(f"[stream]\n{text}")


def lines(xplane: Path) -> str:
    return (xplane / "Custom Scenery" / "scenery_packs.ini").read_text()


def test_a_tile_with_night_textures_has_its_lights(xplane: Path) -> None:
    assert lights.sync(xplane / "Custom Scenery") == 1
    pack = xplane / "Custom Scenery" / LIGHTS_PACK
    assert (pack / dsf_rel_path(46, 2)).read_bytes() == b"XPLNEDSF lights"
    assert (pack / "objects" / "dos_t0_40.obj").is_file()
    assert f"SCENERY_PACK Custom Scenery/{LIGHTS_PACK}/" in lines(xplane)
    assert lights.sync(xplane / "Custom Scenery") == 1  # as it was


def test_a_tile_out_of_x_plane_takes_its_lights_with_it(xplane: Path) -> None:
    lights.sync(xplane / "Custom Scenery")
    ini = xplane / "Custom Scenery" / "scenery_packs.ini"
    tile = "SCENERY_PACK Custom Scenery/zOrthoStudio_+46+002/"
    ini.write_text(lines(xplane).replace(tile, tile.replace("PACK", "PACK_DISABLED")))
    assert lights.sync(xplane / "Custom Scenery") == 0
    assert not (lights.lights_dir() / dsf_rel_path(46, 2)).exists()
    assert LIGHTS_PACK not in lines(xplane)
    assert not (xplane / "Custom Scenery" / LIGHTS_PACK).exists()


def test_lights_put_out_in_flight_go_once_x_plane_has_quit(
    xplane: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cs, place = xplane / "Custom Scenery", lights.lights_dir() / dsf_rel_path(46, 2)
    lights.sync(cs)
    flying = threading.Event()
    flying.set()
    monkeypatch.setattr("orthostudio.live.scenery.xplane_running", flying.is_set)
    monkeypatch.setattr("orthostudio.live.scenery.WAIT_FOR_XPLANE_S", 0.01)
    monkeypatch.setattr(lights, "_sync_after_xplane", SYNC_AFTER_XPLANE)
    live_settings(xplane, night="false")
    try:
        lights.sync(cs)
        lights.sync(cs)
        waiting = [t for t in threading.enumerate() if t.name == lights.AFTER_XPLANE]
        assert len(waiting) == 1
        assert place.is_file() and (cs / LIGHTS_PACK).exists() and LIGHTS_PACK in lines(xplane)
    finally:
        flying.clear()
    waiting[0].join(10)
    assert not place.exists() and LIGHTS_PACK not in lines(xplane)


def test_lights_made_again_in_flight_come_once_x_plane_has_quit(
    xplane: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cs, place = xplane / "Custom Scenery", lights.lights_dir() / dsf_rel_path(46, 2)
    lights.sync(cs)
    asked = []
    monkeypatch.setattr(lights, "_sync_after_xplane", asked.append)
    monkeypatch.setattr("orthostudio.live.scenery.xplane_running", lambda: True)
    made = night_files(live_root()) / "+46+002" / "lights.dsf"
    made.unlink()
    made.write_bytes(b"XPLNEDSF more lights")
    lights.sync(cs)
    assert place.read_bytes() == b"XPLNEDSF lights" and asked == [cs]
    monkeypatch.setattr("orthostudio.live.scenery.xplane_running", lambda: False)
    lights.sync(cs)
    assert place.read_bytes() == b"XPLNEDSF more lights"


def test_x_plane_started_again_at_once_is_waited_for_too(
    xplane: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cs = xplane / "Custom Scenery"
    lights.sync(cs)
    answers = iter([True, False, True])  # it quits, then runs again before the lights go
    monkeypatch.setattr("orthostudio.live.scenery.xplane_running", lambda: next(answers, False))
    monkeypatch.setattr("orthostudio.live.scenery.WAIT_FOR_XPLANE_S", 0.01)
    monkeypatch.setattr(lights, "_sync_after_xplane", SYNC_AFTER_XPLANE)
    live_settings(xplane, night="false")
    lights.sync(cs)
    until = time.monotonic() + 10
    while LIGHTS_PACK in lines(xplane) and time.monotonic() < until:
        time.sleep(0.01)
    assert LIGHTS_PACK not in lines(xplane)


def test_a_tile_lit_in_flight_gets_its_lights_at_once(
    xplane: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("orthostudio.live.scenery.xplane_running", lambda: True)
    assert lights.sync(xplane / "Custom Scenery") == 1
    assert f"SCENERY_PACK Custom Scenery/{LIGHTS_PACK}/" in lines(xplane)


def test_a_tile_without_night_textures_has_none(xplane: Path) -> None:
    pack = xplane / "Custom Scenery" / "zOrthoStudio_+46+002"
    write_manifest(pack, T, PackManifest(T.name, "BI", 16, files={}))
    assert lights.sync(xplane / "Custom Scenery") == 0
    assert LIGHTS_PACK not in lines(xplane)


def test_live_s_no_puts_the_tiles_lights_out(xplane: Path) -> None:
    lights.sync(xplane / "Custom Scenery")
    live_settings(xplane, night="false")
    assert lights.sync(xplane / "Custom Scenery") == 0
    assert LIGHTS_PACK not in lines(xplane)


def test_a_tile_whose_night_is_put_out_has_no_lights(xplane: Path) -> None:
    """A tile the Library does not know stays dark after Live's night lights are on again."""
    pack = xplane / "Custom Scenery" / "zOrthoStudio_+46+002"
    write_manifest(pack, T, PackManifest(T.name, "BI", 16, files={"night": 3, "night_lum": 0}))
    assert lights.sync(xplane / "Custom Scenery") == 0


def test_a_strength_given_to_the_library_syncs_the_lights(monkeypatch: pytest.MonkeyPatch) -> None:
    from orthostudio.pipeline import night

    synced: list[bool] = []
    monkeypatch.setattr(night, "_library_dirs", lambda: [])
    monkeypatch.setattr(lights, "sync_chosen", lambda: synced.append(True) or 0)
    night.library_strength(0)
    assert synced


def test_a_tile_s_install_never_fails_for_its_lights(
    xplane: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orthostudio.errors import OsxpError
    from orthostudio.live import scenery

    def refused(*_, **__):
        raise OsxpError("XP_LINK_FAILED", context={"link": "x", "reason": "no links here"})

    monkeypatch.setattr(scenery, "install_link", refused)
    assert lights.sync(xplane / "Custom Scenery") == 1  # logged, not raised


def test_a_link_to_another_folder_is_made_again(xplane: Path, tmp_path: Path) -> None:
    from orthostudio.live.filesystem import folder_link
    from orthostudio.pipeline.pack import links_to

    lights.sync(xplane / "Custom Scenery")
    link = xplane / "Custom Scenery" / LIGHTS_PACK
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    link.unlink() if link.is_symlink() else link.rmdir()
    folder_link(elsewhere, link)  # another OrthoStudio XP folder's
    assert lights.sync(xplane / "Custom Scenery") == 1
    assert links_to(link, lights.lights_dir())


def test_a_lights_line_unchecked_stays_unchecked(xplane: Path) -> None:
    lights.sync(xplane / "Custom Scenery")
    ini = xplane / "Custom Scenery" / "scenery_packs.ini"
    line = f"SCENERY_PACK Custom Scenery/{LIGHTS_PACK}/"
    ini.write_text(lines(xplane).replace(line, line.replace("PACK", "PACK_DISABLED", 1)))
    assert lights.sync(xplane / "Custom Scenery") == 1
    assert f"SCENERY_PACK_DISABLED Custom Scenery/{LIGHTS_PACK}/" in lines(xplane)


def test_an_unchecked_line_stays_when_no_tile_is_lit(xplane: Path) -> None:
    lights.sync(xplane / "Custom Scenery")
    ini = xplane / "Custom Scenery" / "scenery_packs.ini"
    ini.write_text(lines(xplane).replace("SCENERY_PACK ", "SCENERY_PACK_DISABLED "))
    before = lines(xplane)
    assert lights.sync(xplane / "Custom Scenery") == 0
    assert lines(xplane) == before


def test_live_s_folder_changed_leaves_the_tiles_their_lights(xplane: Path, tmp_path: Path) -> None:
    lights.sync(xplane / "Custom Scenery")
    before = lines(xplane)
    (tmp_path / "new").mkdir()
    new = f"'{tmp_path / 'new'}'"
    live_settings(xplane, folder=new)
    assert live_root() == tmp_path / "new"
    assert lights.sync(xplane / "Custom Scenery") == 1
    live_settings(xplane, folder=new, night="false")
    assert lights.sync(xplane / "Custom Scenery") == 0
    live_settings(xplane, folder=new)  # night lights on again
    assert lights.sync(xplane / "Custom Scenery") == 1
    pack = xplane / "Custom Scenery" / LIGHTS_PACK
    assert (pack / dsf_rel_path(46, 2)).read_bytes() == b"XPLNEDSF lights"
    assert lines(xplane) == before


def test_a_night_file_made_again_changes_the_lights(xplane: Path) -> None:
    lights.sync(xplane / "Custom Scenery")
    source = night_files(live_root()) / "+46+002" / "lights.dsf"
    source.write_bytes(b"XPLNEDSF other lights")
    assert lights.sync(xplane / "Custom Scenery") == 1
    pack = xplane / "Custom Scenery" / LIGHTS_PACK
    assert (pack / dsf_rel_path(46, 2)).read_bytes() == b"XPLNEDSF other lights"
    (source.parent / STAMP).rename(source.parent / "aside")
    source.rename(source.parent / "lights.aside")  # an incomplete folder changes nothing
    assert lights.sync(xplane / "Custom Scenery") == 1
    (source.parent / "aside").rename(source.parent / STAMP)  # complete, but without lights
    assert lights.sync(xplane / "Custom Scenery") == 0


def test_a_list_that_cannot_be_read_leaves_the_lights(
    xplane: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lights.sync(xplane / "Custom Scenery")

    def held(*_: object) -> None:
        raise PermissionError("held by another program")

    monkeypatch.setattr(lights.SceneryPacks, "load", held)
    assert lights.sync(xplane / "Custom Scenery") == 0  # logged, not raised
    assert (lights.lights_dir() / dsf_rel_path(46, 2)).is_file()


@pytest.mark.parametrize("night", [True, False])
def test_a_tile_whose_disk_is_away_keeps_its_lights_but_for_live_s_no(
    xplane: Path, tmp_path: Path, night: bool
) -> None:
    cs = xplane / "Custom Scenery"
    lights.sync(cs)
    (cs / "zOrthoStudio_+46+002").rename(tmp_path / "away")
    live_settings(xplane, night=str(night).lower())
    assert lights.sync(cs) == night
    assert (lights.lights_dir() / dsf_rel_path(46, 2)).exists() == night


def test_a_tile_whose_disk_is_away_is_given_none(xplane: Path, tmp_path: Path) -> None:
    """A tile that cannot be read may hold no night textures."""
    (xplane / "Custom Scenery" / "zOrthoStudio_+46+002").rename(tmp_path / "away")
    assert lights.sync(xplane / "Custom Scenery") == 0


def test_live_starting_as_the_lights_are_listed_loses_no_line(
    xplane: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orthostudio.live import scenery

    read = lights.SceneryPacks.load

    def slow(path: Path) -> lights.SceneryPacks:
        packs = read(path)
        time.sleep(0.05)  # the other thread reads the same list meanwhile
        return packs

    monkeypatch.setattr(lights.SceneryPacks, "load", slow)
    (tmp_path / "pack").mkdir()
    threads = [
        threading.Thread(
            target=scenery.install_link, args=(xplane, tmp_path / "pack", LIGHTS_PACK)
        ),
        threading.Thread(target=scenery.list_live, args=(xplane, tmp_path / "pack", "above")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert LIGHTS_PACK in lines(xplane)
    assert scenery.LINK_NAME in lines(xplane)


def test_the_app_s_start_syncs_the_lights_on_live_too(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import MagicMock

    from orthostudio.live import control, logfile, pools, settings, web
    from orthostudio.pipeline import night

    synced = threading.Event()
    monkeypatch.setattr(night, "library_strength", lambda noted: noted and synced.set())
    monkeypatch.setattr(lights, "sync_at_start", SYNC_AT_START)
    monkeypatch.setattr(settings, "settings_at_start", lambda: None)
    monkeypatch.setattr(pools, "start_server", lambda: None)
    monkeypatch.setattr(control, "LiveControl", MagicMock())
    monkeypatch.setattr(logfile, "LogFile", MagicMock())
    monkeypatch.setattr(web, "create_live_app", lambda *_, **__: None)
    monkeypatch.setattr(web, "_serve", lambda *_: (None, None))
    web._set_up(1, front=None)
    assert synced.wait(10)


def test_settings_that_cannot_be_read_stop_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OSXP_HOME", str(tmp_path))
    (tmp_path / "config.toml").mkdir()  # reading it raises an OSError on every system
    assert SYNC_CHOSEN() == 0


def test_a_floodlight_lights_the_ground_and_shows_no_point_of_its_own() -> None:
    objects = sorted(OBJECTS.glob("*.obj"))
    assert objects
    for obj in objects:
        kinds = {ln.split()[1] for ln in obj.read_text().splitlines() if "LIGHT_PARAM" in ln}
        assert kinds == {"spot_params_sp_pm"}, obj.name


def test_each_floodlight_object_holds_a_triangle() -> None:
    for obj in OBJECTS.glob("*.obj"):
        lines = [ln.split() for ln in obj.read_text().splitlines()]
        assert ["POINT_COUNTS", "3", "0", "0", "3"] in lines, obj.name
        assert ["TRIS", "0", "3"] in lines, obj.name
