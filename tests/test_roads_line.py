# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Check that ``pack.put_roads_back`` puts the line of the tiles' roads back in X-Plane's list when
it was deleted, and never touches it otherwise. Uses a fake X-Plane in a temporary folder."""

from __future__ import annotations

import os
import shutil
import threading
from pathlib import Path

import pytest

from orthostudio.install.scenery_packs import SceneryPackEntry, SceneryPacks
from orthostudio.live import scenery
from orthostudio.live.scenery import chosen_custom_scenery
from orthostudio.model import OVERLAY_PACK, TileRef, pack_dir_name
from orthostudio.pipeline import lights, night, pack
from orthostudio.pipeline.pack import (
    install_receipt,
    leave_overlay,
    links_to,
    overlay_states,
    put_chosen_roads_back,
    put_roads_back,
)
from test_uninstall import T1, T2, _pack, xplane, xplane_closed  # noqa: F401

SYNC_AT_START = lights.sync_at_start  # conftest replaces it
SECOND = f"{OVERLAY_PACK}_2"
T3 = TileRef(45, 5)


@pytest.fixture
def cs(tmp_path: Path, xplane: Path, monkeypatch: pytest.MonkeyPatch) -> Path:  # noqa: F811
    """Custom Scenery with two tiles of one folder in it."""
    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(scenery, "xplane_running", lambda: False)
    folder = xplane / "Custom Scenery"
    for tile in (T1, T2):
        _install(tmp_path, folder, tile)
    return folder


def _install(root: Path, cs: Path, tile: TileRef) -> Path:
    root.mkdir(exist_ok=True)
    folder = _pack(root, tile)
    install_receipt(folder, cs, tile=tile, library_path=root / "library.sqlite")
    return folder


def _ini(cs: Path) -> Path:
    return cs / "scenery_packs.ini"


def _drop_line(cs: Path, name: str = OVERLAY_PACK) -> None:
    packs = SceneryPacks.load(_ini(cs))
    assert packs.remove(name)
    packs.save(_ini(cs))


def _drop_link(cs: Path, name: str = OVERLAY_PACK) -> None:
    link = cs / name
    link.unlink() if link.is_symlink() else os.rmdir(link)  # a junction on Windows


def _names(cs: Path) -> list[str]:
    return SceneryPacks.load(_ini(cs)).names()


def _left_as_it_is(cs: Path) -> bool:
    before = (_ini(cs).read_bytes(), sorted(os.listdir(cs)))
    put_roads_back(cs)
    return (_ini(cs).read_bytes(), sorted(os.listdir(cs))) == before


@pytest.mark.parametrize("gone", ["line", "link", "both"])
def test_roads_that_are_gone_come_back_above_the_tiles(cs: Path, gone: str) -> None:
    listed = _names(cs)
    if gone != "link":
        _drop_line(cs)
    if gone != "line":
        _drop_link(cs)
    put_roads_back(cs)
    assert _names(cs) == listed
    assert {s.state for s in overlay_states(cs).values()} == {"own"}
    assert _left_as_it_is(cs)


def test_a_line_that_was_moved_stays_where_it_is(cs: Path) -> None:
    packs = SceneryPacks.load(_ini(cs))
    line = packs.find(OVERLAY_PACK)
    assert line is not None
    packs.body.remove(line)
    packs.body.append(line)
    packs.save(_ini(cs))
    assert _left_as_it_is(cs)


def test_an_unchecked_line_stays_unchecked(cs: Path) -> None:
    packs = SceneryPacks.load(_ini(cs))
    assert packs.disable(OVERLAY_PACK)
    packs.save(_ini(cs))
    assert _left_as_it_is(cs)
    _drop_link(cs)
    before = _ini(cs).read_bytes()
    put_roads_back(cs)  # its link comes back, its line as it was
    assert (cs / OVERLAY_PACK).is_dir() and _ini(cs).read_bytes() == before


def test_a_tile_out_of_the_list_gets_nothing(cs: Path) -> None:
    for tile in (T1, T2):
        _drop_line(cs, pack_dir_name(tile))
    _drop_line(cs)
    assert _left_as_it_is(cs)


def test_roads_left_to_another_pack_are_not_taken_back(cs: Path) -> None:
    for tile in (T1, T2):
        assert leave_overlay(Path(os.path.realpath(cs / pack_dir_name(tile))), tile)
    _drop_line(cs)
    assert _left_as_it_is(cs)


@pytest.mark.parametrize("checked", [True, False])
@pytest.mark.parametrize(
    "name", ["yAutoOrtho_Overlays", "yOrtho4XP_Overlays_Alps", f"{OVERLAY_PACK} - Copy"]
)
def test_roads_another_pack_draws_are_not_drawn_twice(
    cs: Path, tmp_path: Path, name: str, checked: bool
) -> None:
    """One line draws the roads of every tile of a folder, so one square drawn by another pack keeps
    the whole folder out. The roads come back once the other pack is unchecked."""
    dsf = cs / name / T1.dsf_relpath
    dsf.parent.mkdir(parents=True)
    dsf.write_bytes(b"XPLNEDSF")
    _drop_line(cs)
    packs = SceneryPacks.load(_ini(cs))
    packs.body.insert(1, SceneryPackEntry(f"Custom Scenery/{name}/"))
    if not checked:
        packs.disable(pack_dir_name(T1))
    packs.save(_ini(cs))
    assert _left_as_it_is(cs)
    _install(tmp_path / "other", cs, T3)
    _drop_line(cs, SECOND)
    put_roads_back(cs)
    assert SECOND in _names(cs) and OVERLAY_PACK not in _names(cs)
    packs = SceneryPacks.load(_ini(cs))
    assert packs.disable(name)
    packs.save(_ini(cs))
    put_roads_back(cs)
    assert OVERLAY_PACK in _names(cs)


def test_an_airport_named_overlay_does_not_keep_the_roads_out(cs: Path) -> None:
    airport = cs / "LFLJ_Overlay"
    dsf = airport / T1.dsf_relpath
    dsf.parent.mkdir(parents=True)
    dsf.write_bytes(b"XPLNEDSF")
    (airport / "Earth nav data" / "apt.dat").write_text("I\n")
    _drop_line(cs)
    packs = SceneryPacks.load(_ini(cs))
    packs.body.insert(0, SceneryPackEntry("Custom Scenery/LFLJ_Overlay/"))
    packs.save(_ini(cs))
    put_roads_back(cs)
    assert OVERLAY_PACK in _names(cs)
    assert {s.state for s in overlay_states(cs).values()} == {"own"}


@pytest.mark.parametrize("checked", [True, False])
def test_a_link_renamed_by_hand_is_enough(cs: Path, checked: bool) -> None:
    (cs / OVERLAY_PACK).rename(cs / "My roads")
    packs = SceneryPacks.load(_ini(cs))
    line = packs.find(OVERLAY_PACK)
    assert line is not None
    packs.body[packs.body.index(line)] = SceneryPackEntry("Custom Scenery/My roads/", checked)
    packs.save(_ini(cs))
    assert _left_as_it_is(cs)


@pytest.mark.parametrize("checked", [True, False])
def test_a_folder_copied_by_hand_in_place_of_the_link_is_enough(
    cs: Path, tmp_path: Path, checked: bool
) -> None:
    _drop_link(cs)
    shutil.copytree(tmp_path / "tiles" / OVERLAY_PACK, cs / OVERLAY_PACK)
    if not checked:
        packs = SceneryPacks.load(_ini(cs))
        assert packs.disable(OVERLAY_PACK)
        packs.save(_ini(cs))
    assert _left_as_it_is(cs)


def test_a_line_that_cannot_be_read_leaves_the_list_as_it_is(
    cs: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _drop_line(cs)
    bad = b"SCENERY_PACK Custom Scenery/bad\0name/\n"
    _ini(cs).write_bytes(_ini(cs).read_bytes() + bad)
    assert _left_as_it_is(cs)
    assert "stay as they were" in caplog.text


def test_another_pack_on_an_unplugged_disk_keeps_the_roads_out(
    cs: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _drop_line(cs)
    packs = SceneryPacks.load(_ini(cs))
    packs.body.insert(1, SceneryPackEntry(f"{tmp_path / 'unplugged' / 'yOrtho4XP_Overlays'}/"))
    packs.save(_ini(cs))
    with caplog.at_level("INFO"):
        assert _left_as_it_is(cs)
    assert "because of yOrtho4XP_Overlays" in caplog.text


def test_nothing_changes_while_x_plane_runs(cs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _drop_line(cs)
    monkeypatch.setattr(scenery, "xplane_running", lambda: True)
    assert _left_as_it_is(cs)
    monkeypatch.setattr(scenery, "xplane_running", lambda: False)
    put_roads_back(cs)
    assert OVERLAY_PACK in _names(cs)


def test_x_plane_started_during_the_look_stops_it(
    cs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _drop_line(cs)
    running = threading.Event()
    look = pack._line_with_same_squares

    def x_plane_starts(overlays: Path, custom_scenery: Path) -> str | None:
        running.set()
        return look(overlays, custom_scenery)

    monkeypatch.setattr(scenery, "xplane_running", running.is_set)
    monkeypatch.setattr(pack, "_line_with_same_squares", x_plane_starts)
    assert _left_as_it_is(cs)


def test_a_disk_away_is_waited_for(cs: Path, tmp_path: Path) -> None:
    _drop_line(cs)
    tiles = tmp_path / "tiles"
    tiles.rename(tmp_path / "away")
    assert _left_as_it_is(cs)
    (tmp_path / "away").rename(tiles)
    put_roads_back(cs)
    assert OVERLAY_PACK in _names(cs)


def test_the_tiles_of_two_folders_each_have_their_roads(cs: Path, tmp_path: Path) -> None:
    other = _install(tmp_path / "other", cs, T3)
    assert links_to(cs / SECOND, other.parent / OVERLAY_PACK)
    listed = _names(cs)
    for name in (OVERLAY_PACK, SECOND):
        _drop_line(cs, name)
    _drop_link(cs, SECOND)
    put_roads_back(cs)
    assert sorted(_names(cs)) == sorted(listed)
    assert links_to(cs / SECOND, other.parent / OVERLAY_PACK)
    assert {t: s.state for t, s in overlay_states(cs).items()} == dict.fromkeys(
        (T1.name, T2.name, T3.name), "own"
    )


def test_tiles_built_without_roads_get_no_line(cs: Path, tmp_path: Path) -> None:
    for tile in (T1, T2):
        (tmp_path / "tiles" / OVERLAY_PACK / tile.dsf_relpath).unlink()
    _drop_line(cs)
    assert _left_as_it_is(cs)


def test_a_list_that_cannot_be_written_stops_nothing(
    cs: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _drop_line(cs)

    def refused(*_: object, **__: object) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr(SceneryPacks, "save", refused)
    put_roads_back(cs)
    assert "read-only" in caplog.text


def test_the_app_puts_them_back_as_it_starts_without_waiting(
    cs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listed = _names(cs)
    _drop_line(cs)
    (cs.parent / "Resources").mkdir()  # so that the folder is taken for X-Plane's
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    (home / "config.toml").write_text(f"[essential]\nxplane_dir = '{cs.parent}'\n")
    disk, done = threading.Event(), threading.Event()
    look = pack._line_with_same_squares

    def slow(overlays: Path, custom_scenery: Path) -> str | None:
        assert disk.wait(10)
        return look(overlays, custom_scenery)

    monkeypatch.setattr(pack, "_line_with_same_squares", slow)
    monkeypatch.setattr(pack, "put_chosen_roads_back", put_chosen_roads_back)
    monkeypatch.setattr(night, "library_strength", lambda noted: done.set())
    SYNC_AT_START()
    assert OVERLAY_PACK not in _names(cs)
    disk.set()
    assert done.wait(10)
    assert _names(cs) == listed


def test_without_an_x_plane_there_is_nothing_to_do(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OSXP_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text("[essential]\nxplane_dir = '/no-x-plane'\n")
    assert chosen_custom_scenery() is None
    put_chosen_roads_back()  # raises nothing
