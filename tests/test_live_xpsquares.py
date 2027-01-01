# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Live on X-Plane's own mesh (orthostudio.live.xpsquares): the setting, the meshes' order, a
square made from X-Plane's DSF as its files go into the pack, kept, made again once X-Plane's
scenery changed, a start with no region of Live's, one overlay a square; how much X-Plane's
scenery covers, the map's squares, the notice where no mesh is, a departure prepared, and the
squares made counted in Live's disk space. X-Plane a folder of the test's, its square written as
X-Plane writes its own (``test_live_xpmesh.xplane_square``)."""

from __future__ import annotations

import itertools
import math
import os
import shutil
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from pathlib import Path

import numpy as np
import pytest

from live_helpers import FakeDownloader, MeshHost, make_xplane, put, put_airports, zipped
from orthostudio.live import aoregions, meshstore, overlays, scenery, session, xpsquares
from orthostudio.live import names as live_names
from orthostudio.live.aoregions import lists_dir, regions_dir
from orthostudio.live.cache import ChunkCache
from orthostudio.live.flightplan import FlightPlan
from orthostudio.live.geo import dsf_rel_path, parse_texture_name
from orthostudio.live.names import (
    SquareWaitError,
    holds_square,
    mask_name,
    named_by,
    square_list,
    squares_round,
)
from orthostudio.live.pack import live_root
from orthostudio.live.region import changed_regions, owners
from orthostudio.live.settings import (
    LiveSettings,
    load_settings,
    save_language,
    settings_at_start,
)
from orthostudio.live.streamer import PAUSED, Fix, Streamer
from orthostudio.live.xpmesh import SquareMade
from test_live_xpmesh import TILE, xplane_square

SQ = (TILE.lat, TILE.lon)  # +47+011: X-Plane's square of the tests
BESIDE = (46, 11)  # a square X-Plane and Live's region both have
SEA = (45, 11)  # a square of Live's region X-Plane has no DSF of
NOTE_CHARS = 72
"""A note's most characters where no mesh is, on X-Plane's mesh and on Live's: the plugin's box,
its text at most 560 px wide, shows that many whole in its widest font, with room to spare."""


def quiet(_: str) -> None:
    pass


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Live's folder, Live switched on, X-Plane not running, found where Build finds it (no region
    of AutoOrtho's in it), never that of the machine the tests run on."""
    xplane = make_xplane(tmp_path / "found")
    monkeypatch.setattr(scenery, "find_xplane", lambda explicit=None: xplane)
    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "live.toml").write_text("enabled = true\n")
    monkeypatch.setattr(session, "xplane_running", lambda: False)
    monkeypatch.setattr(scenery, "xplane_running", lambda: False)
    from orthostudio.live import winsearch

    monkeypatch.setattr(winsearch, "keep_out", lambda folder, log=None: None)
    return live_root()


@pytest.fixture(scope="module")
def square() -> bytes:
    return xplane_square().data


def choose(home: Path, mesh: str = "xplane") -> None:
    """The mesh chosen in Live's saved settings, as the window's Save writes it."""
    (home.parent / "live.toml").write_text(f'enabled = true\n[stream]\nmesh = "{mesh}"\n')


def xplane_with(tmp_path: Path, squares: dict) -> Path:
    """An X-Plane folder whose Global Scenery has a DSF on each of ``squares``."""
    xp = make_xplane(tmp_path)
    for sq, data in squares.items():
        put(xp / "Global Scenery" / "X-Plane 12 Global Scenery", sq, data)
    return xp


def live_region(root: Path, *squares) -> Path:
    """Live's own region ``eur`` holding ``squares``, as its download leaves it."""
    return live_region_named(root, "eur", *squares)


def live_region_named(root: Path, region: str, *squares) -> Path:
    """Live's own region ``region`` holding ``squares``, as its download leaves it."""
    eur = meshstore.mesh_dir(root, region)
    (eur / meshstore.TERRAIN_LISTS).mkdir(parents=True)
    for sq in squares:
        put(eur, sq)
        (eur / meshstore.TERRAIN_LISTS / f"{sq[0]:+03d}{sq[1]:+04d}.txt").write_text("")
    names = {f"{sq[0]:+03d}{sq[1]:+04d}": {"mesh": "2026-11-18"} for sq in squares}
    meshstore.write_marker(eur, {"world": "2026-11-18", "squares": names})
    return eur


def stream(pack: Path, tmp: Path, said: list[str]) -> Streamer:
    """A stream on the pack as a start leaves it, its squares made by the test one at a time,
    X-Plane's in a thread of the test's process."""
    st = Streamer(
        pack,
        ChunkCache(tmp / "cache.sqlite"),
        FakeDownloader,
        log=said.append,
        region_lists=lists_dir(live_root()),
    )
    assert st.xplane_mesh is not None
    st.xplane_mesh._pool = ThreadPoolExecutor(1)
    st.names.want({SQ}, {SQ}, (SQ[0] + 0.5, SQ[1] + 0.5))
    return st


def close(st: Streamer) -> None:
    st.close()
    st.cache.close()


# --------------------------------------------------------------------------- the setting


def test_the_mesh_is_live_s_own_until_x_plane_s_is_chosen(home: Path) -> None:
    """The setting read in one place, Live's own meshes (``scenery.own_sources``)."""
    assert LiveSettings().mesh == "live" and scenery.own_sources(home) == []
    choose(home)
    assert load_settings().mesh == "xplane"
    assert scenery.own_sources(home) == [xpsquares.mesh_dir(home)]  # as saved
    (home.parent / "live.toml").write_text('[stream]\nmesh = "everest"\nprovider = "Arc"\n')
    assert load_settings().mesh == "live" and load_settings().provider == "Arc"
    assert scenery.own_sources(home) == []


def saved_mesh(home: Path) -> str | None:
    """The mesh ``live.toml`` names, None where it names none."""
    import tomllib

    return tomllib.loads((home.parent / "live.toml").read_text()).get("stream", {}).get("mesh")


def test_a_start_writes_x_plane_s_mesh_where_no_mesh_is_installed(home: Path) -> None:
    """A fresh install, or a user who never chose: X-Plane's mesh decided at the first start and
    written; the folders of other meshes do not count."""
    other = home.parent / "other-mesh"
    other.mkdir()
    toml = f"enabled = true\n[stream]\nother_meshes = ['{other}']\n"
    (home.parent / "live.toml").write_text(toml)
    assert saved_mesh(home) is None and load_settings().mesh == "live"  # read before: as always
    assert settings_at_start().mesh == "xplane"
    assert saved_mesh(home) == "xplane" and load_settings().mesh == "xplane"
    assert load_settings().other_meshes == [str(other)]  # the rest kept


@pytest.mark.parametrize(
    "where", ["Live's region", "AutoOrtho's in Live", "AutoOrtho's in X-Plane"]
)
def test_a_start_keeps_live_s_meshes_where_a_mesh_is_installed(home: Path, where: str) -> None:
    """A region of Live's, or of AutoOrtho's in Live's folder or in X-Plane's: Live's meshes
    kept."""
    if where == "Live's region":
        live_region(home, SQ)
    elif where == "AutoOrtho's in Live":
        ao = aoregions.mesh_dir(home, "eur")
        (ao / "terrain").mkdir(parents=True)
        (ao / aoregions.MARKER).write_text("{}")
    else:
        (scenery.autoortho_scenery(scenery.find_xplane()) / "z_ao_na" / "terrain").mkdir(
            parents=True
        )
    assert settings_at_start().mesh == "live" and saved_mesh(home) == "live"


def test_no_mesh_decided_while_the_meshes_cannot_be_seen(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Live's folder on a disk unplugged, or X-Plane not found: nothing decided, the mesh left out
    by every save but the pilot's choice, decided at a start that sees them, on the X-Plane a
    stream is given."""
    from orthostudio.errors import OsxpError

    toml = home.parent / "live.toml"
    toml.write_text(f'enabled = true\n[stream]\nfolder = "{(tmp_path / "unplugged").as_posix()}"\n')
    assert settings_at_start().mesh == "live" and saved_mesh(home) is None
    assert save_language("fr").language == "fr" and saved_mesh(home) is None
    toml.write_text("enabled = true\n")

    def found(explicit: Path | None = None) -> Path:
        if explicit is None:
            raise OsxpError("XP_DIR_NOT_FOUND", context={"path": "(detected)"})
        return explicit

    monkeypatch.setattr(scenery, "find_xplane", found)
    assert settings_at_start().mesh == "live" and saved_mesh(home) is None
    assert save_language("fr").language == "fr" and saved_mesh(home) is None
    given = make_xplane(tmp_path / "given")
    (scenery.autoortho_scenery(given) / "z_ao_na" / "terrain").mkdir(parents=True)
    assert settings_at_start(given).mesh == "live" and saved_mesh(home) == "live"


@pytest.mark.anyio
async def test_the_page_s_save_writes_no_mesh_it_did_not_change(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the mesh cannot be decided, a zoom chosen on Live's screen and the Settings' Save, its
    answers sent with the mesh it shows, write no mesh; a mesh the pilot changed is written."""
    from orthostudio.errors import OsxpError
    from orthostudio.live import control
    from orthostudio.live.web import create_live_app
    from test_api_fakes import client_for

    def missing(explicit: Path | None = None) -> Path:
        raise OsxpError("XP_DIR_NOT_FOUND", context={"path": "(detected)"})

    monkeypatch.setattr(scenery, "find_xplane", missing)
    answers = {"disk_gb": 60, "own_tiles": "first", "mesh": load_settings().mesh}  # « live »
    live = control.LiveControl(
        checks=lambda: {"xplane": None}, echo=quiet, lists=lambda r: (None, {})
    )
    async with client_for(create_live_app(live)) as client:
        zoom = await client.put(
            "/api/live/settings", json={"max_zoom": 17, "max_zoom_airports": 18}
        )
        assert zoom.is_success and saved_mesh(home) is None
        saved = await client.put("/api/live/settings", json=answers)
        assert saved.is_success and saved_mesh(home) is None
        assert load_settings().max_zoom == 17 and load_settings().disk_gb == 60
        chosen = await client.put("/api/live/settings", json={**answers, "mesh": "xplane"})
        assert chosen.is_success and saved_mesh(home) == "xplane"


def test_a_mesh_once_written_never_changes_by_itself(home: Path) -> None:
    """A mesh the file names is never changed by a start, nor by a region installed after the
    decision; one this version does not know (2.5's « new », a typo) is decided as none was."""
    settings_at_start()
    assert saved_mesh(home) == "xplane"
    live_region(home, SQ)
    assert settings_at_start().mesh == "xplane" and saved_mesh(home) == "xplane"
    assert save_language("fr").mesh == "xplane" and saved_mesh(home) == "xplane"
    (home.parent / "live.toml").write_text('[stream]\nmesh = "live"\n')
    settings_at_start()
    assert (home.parent / "live.toml").read_text() == '[stream]\nmesh = "live"\n'  # nothing written
    for wrong in ("new", "everest"):
        (home.parent / "live.toml").write_text(f'[stream]\nmesh = "{wrong}"\n')
        assert settings_at_start().mesh == "live" and saved_mesh(home) == "live"  # the region's


def test_any_first_save_decides_the_mesh(home: Path) -> None:
    """A save before Live's start (the frame's language) writes the mesh decided, not a default."""
    assert save_language("fr").mesh == "xplane" and saved_mesh(home) == "xplane"


def test_the_window_shows_the_mesh_its_start_decided(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window's set-up writes the mesh before its control reads the settings."""
    from orthostudio.live import control, logfile, pools, web

    seen: list[str] = []

    class Window:
        def __init__(self, **_: object) -> None:
            seen.append(load_settings().mesh)

        def keep_region_lists_aside(self) -> None:
            pass

    class Log:
        path, open = None, False

        def __init__(self, *_: object, **__: object) -> None:
            pass

        def echo(self, _: str) -> None:
            pass

    live_region(home, SQ)
    monkeypatch.setattr(pools, "start_server", lambda: None)
    monkeypatch.setattr(control, "LiveControl", Window)
    monkeypatch.setattr(logfile, "LogFile", Log)
    monkeypatch.setattr(logfile, "log_path", lambda: home / "LogLive.txt")
    monkeypatch.setattr(logfile, "archive_folder", lambda: home)
    monkeypatch.setattr(web, "create_live_app", lambda *_, **__: None)
    monkeypatch.setattr(web, "_serve", lambda *_: (None, None))
    web._set_up(1, front=None)
    assert seen == ["live"] and saved_mesh(home) == "live"


# --------------------------------------------------------------------------- which mesh


def test_x_plane_s_mesh_comes_first_and_live_s_regions_fill_what_it_lacks(
    tmp_path: Path, home: Path
) -> None:
    """X-Plane's own mesh first, holding every square X-Plane has a DSF of before any is made;
    Live's region gives the squares X-Plane has none of; a square put in front of Live, another
    tool's mesh, wins still."""
    xp = xplane_with(tmp_path, {SQ: b"XPLNEDSF", BESIDE: b"XPLNEDSF"})
    eur = live_region(home, BESIDE, SEA)
    mesh = xpsquares.mesh_dir(home)
    assert scenery.base_sources(xp, home) == [eur]
    choose(home)
    assert scenery.base_sources(xp, home) == [mesh, eur]
    pack = tmp_path / "pack"
    # as a start readies it
    xpsquares.settle(home, xp, quiet, running=False, soft_banks=False, pack=pack)
    sources = scenery.base_sources(xp, home)
    held = scenery.live_held(home, pack)
    assert held[str(mesh)] == {SQ, BESIDE} and held[str(eur)] == {BESIDE, SEA}
    own = owners(sources, held)
    assert (own[SQ], own[BESIDE], own[SEA]) == (0, 0, 1)
    other = tmp_path / "other"
    put(other, BESIDE)
    assert owners([*sources, other], held, {BESIDE: other})[BESIDE] == 2


def test_a_start_on_x_plane_s_mesh_needs_no_region_of_live_s(
    tmp_path: Path, home: Path, square: bytes
) -> None:
    """No region of Live's on the disk: refused on Live's own mesh, as always; on X-Plane's, the
    start goes on, its folder ready (X-Plane's Global Scenery named), its squares made in flight."""
    xp = xplane_with(tmp_path, {SQ: square})
    options = session.Options(xplane=xp, pack=tmp_path / "pack", no_plugin=True)
    with pytest.raises(session.RefusedError, match="no mesh yet"):
        session.prepare(options, log=quiet)
    choose(home)
    prepared = session.prepare(options, log=quiet)
    mesh = xpsquares.mesh_dir(home)
    assert prepared.sources == [mesh]
    assert xpsquares.global_scenery_of(mesh) == xp / "Global Scenery" / "X-Plane 12 Global Scenery"


def test_a_switch_to_x_plane_s_mesh_waits_for_x_plane_to_close(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """X-Plane's mesh chosen after a flight on Live's: with X-Plane open, the start is refused, the
    pack left as X-Plane reads it, for X-Plane's mesh holds squares Live's region gave; with
    X-Plane closed, the pack is set up again from X-Plane's mesh first."""
    from orthostudio.live.region import sources_of_pack

    xp = xplane_with(tmp_path, {SQ: b"XPLNEDSF", BESIDE: b"XPLNEDSF"})
    eur = live_region(home, BESIDE, SEA)
    pack = tmp_path / "pack"
    options = session.Options(xplane=xp, pack=pack, no_plugin=True)
    assert session.prepare(options, log=quiet).sources == [eur]
    choose(home)

    def running(now: bool) -> None:
        for module in (session, scenery):
            monkeypatch.setattr(module, "xplane_running", lambda: now)

    running(True)
    with pytest.raises(session.RefusedError, match="must be set up again"):
        session.prepare(options, log=quiet)
    assert sources_of_pack(pack) == [eur]
    running(False)
    assert session.prepare(options, log=quiet).sources == [xpsquares.mesh_dir(home), eur]
    assert sources_of_pack(pack) == [xpsquares.mesh_dir(home), eur]


# --------------------------------------------------------------------------- what X-Plane has


def test_x_plane_s_squares_are_its_global_scenery_s_and_its_demo_areas(tmp_path: Path) -> None:
    xp = xplane_with(tmp_path, {SQ: b"XPLNEDSF"})
    put(xp / "Global Scenery" / "X-Plane 12 Demo Areas", (21, -158))
    scenery = xp / "Global Scenery" / "X-Plane 12 Global Scenery"
    assert xpsquares.scenery_squares(scenery) == {SQ, (21, -158)}


def test_x_plane_s_scenery_covers_all_part_or_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """« all » once every continent is installed in X-Plane, its scenery holding more than half the
    squares Live's mesh has there; « part » with some squares only, more than half of Europe or
    Hawaii's demo area alone; « none » without any. Read again once :data:`xpsquares.COVER_S` has
    passed."""
    from orthostudio.live import meshmap

    land = meshmap.squares_of(set(meshmap.REGION_NAMES))
    europe = [tuple(sq) for sq in land["eur"]]
    has: set = set(europe[: len(europe) // 2 + 1]) | {(21, -158)}  # most of Europe, Hawaii's demo
    monkeypatch.setattr(xpsquares, "scenery_squares", lambda scenery: frozenset(has))
    xp = tmp_path / "X-Plane 12"

    def cover() -> str:
        monkeypatch.setattr(xpsquares, "_cover", (0.0, "", ""))
        return xpsquares.scenery_cover(xp)

    assert cover() == "part"
    has.clear()
    for squares in land.values():  # more than half of every continent: all
        has.update(tuple(sq) for sq in squares[: len(squares) // 2 + 1])
    assert xpsquares.scenery_cover(xp) == "part"  # as read a moment ago
    assert cover() == "all"
    has.difference_update(europe)
    has.update(europe[: len(europe) // 2])  # half of Europe, no more: part
    assert cover() == "part"
    has.clear()
    assert cover() == "none"
    has.add((21, -158))
    assert cover() == "part"


def test_the_window_s_checks_say_how_much_x_plane_s_scenery_covers(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orthostudio.live import control

    def none(explicit: object) -> Path:
        raise session.RefusedError("no X-Plane 12 found")

    monkeypatch.setattr(xpsquares, "_cover", (0.0, "", ""))
    monkeypatch.setattr(control.session, "xplane_dir", none)
    assert control.gather_checks()["xplane_scenery"] is None
    xp = xplane_with(tmp_path, {SQ: b"XPLNEDSF"})
    monkeypatch.setattr(control.session, "xplane_dir", lambda explicit: xp)
    assert control.gather_checks()["xplane_scenery"] == "part"
    assert control.region_id(xpsquares.MESH) == "xplane"  # the checks' « Mesh: X-Plane »


def test_the_map_shades_x_plane_s_scenery_and_where_no_mesh_is(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On X-Plane's own mesh, the map shades the squares X-Plane's scenery covers, and those of
    Live's land no mesh Live streams onto gives: neither X-Plane, nor a region of Live's, nor
    AutoOrtho's; nothing on Live's own mesh. While Live streams, the mesh its start took, whatever
    the setting says since."""
    import anyio

    import test_api_fakes as fakes
    from orthostudio.live import meshmap
    from orthostudio.live.control import STREAMING, LiveControl
    from orthostudio.live.web import create_live_app

    xp = xplane_with(tmp_path, {SQ: b"XPLNEDSF", BESIDE: b"XPLNEDSF"})
    ao = xp / "Custom Scenery" / "z_autoortho" / "scenery" / "z_ao_eur"
    (ao / "terrain").mkdir(parents=True)
    put(ao, (44, 11))  # AutoOrtho's region gives it: not missing
    control = LiveControl(lists=lambda root: (None, {}))

    async def asked() -> dict:
        async with fakes.client_for(create_live_app(control)) as client:
            return (await client.get("/api/live/map/xplane")).json()

    monkeypatch.setattr(session, "xplane_or_none", lambda: xp)
    assert anyio.run(asked) == {"covered": [], "missing": []}  # Live's own mesh
    choose(home)
    live_region(home, SEA)  # Live's region gives it: not missing
    shaded = anyio.run(asked)
    assert shaded["covered"] == [[46, 11], [47, 11]]
    land = sum(len(squares) for squares in meshmap.squares_of(set(meshmap.REGION_NAMES)).values())
    assert [43, 11] in shaded["missing"] and len(shaded["missing"]) == land - 4
    assert [45, 11] not in shaded["missing"] and [44, 11] not in shaded["missing"]

    class Streaming:  # a stream started on Live's own mesh
        on_xplane_mesh = False

    control.streamer, control._state = Streaming(), STREAMING
    assert control.mesh() == "live" and anyio.run(asked) == {"covered": [], "missing": []}
    Streaming.on_xplane_mesh = True
    choose(home, "live")  # saved since: taken at the next start
    assert control.mesh() == "xplane" and anyio.run(asked)["covered"] == [[46, 11], [47, 11]]
    control._state = "idle"
    assert control.mesh() == "live"


# --------------------------------------------------------------------------- a square made


def made(st: Streamer, square: tuple[int, int] = SQ) -> None:
    """``square`` made and its files placed, as a flight's thread of the squares does it, a plan
    of the stream's between (``Streamer.plans``)."""
    st.names._make_batch([square])
    st.xplane_mesh.making[square].result(timeout=120)
    st.names._make_batch([square])
    st.plan(Fix(square[0] + 0.5, square[1] + 0.5), x_plane_there=False)
    st.names._make_batch([square])
    assert square in st.names.done


def made_in(mesh: Path, square: tuple[int, int]) -> tuple[str, SquareMade]:
    """``square`` made in X-Plane's mesh's folder ``mesh`` as a maker's process returns it: its
    DSF and its terrain list there."""
    put(mesh, square)
    square_list(mesh, square).parent.mkdir(parents=True, exist_ok=True)
    square_list(mesh, square).write_text("", encoding="ascii")
    return "1 2 3", SquareMade(mesh, mesh, None, {"total_s": 0.0, "textures": 0})


class MadeAtOnce:
    """The processes making squares, each square of ``mesh`` made at once (:func:`made_in`)."""

    def __init__(self, mesh: Path):
        self.mesh = mesh

    def submit(self, fn: object, square: tuple[int, int], *args: object):
        future: Future = Future()
        future.set_result(made_in(self.mesh, square))
        return future

    def shutdown(self, wait: bool = True, cancel_futures: bool = False) -> None:
        pass


def maker_at_once(tmp_path: Path, plans: list[int]) -> xpsquares.Maker:
    """X-Plane's mesh's maker in ``tmp_path``, its squares made at once, ``plans`` the stream's,
    begun and done (``Streamer.plans``)."""
    mesh = tmp_path / xpsquares.MESH
    meshstore.write_marker(mesh, {"global_scenery": str(tmp_path / "scenery"), "squares": {}})
    return xpsquares.Maker(
        mesh,
        0,
        lambda square: 0,
        lambda square: None,
        quiet,
        plans=lambda: tuple(plans),
        pool=MadeAtOnce(mesh),
    )


def test_a_square_is_made_as_its_files_go_in_kept_then_made_again_once_x_plane_changed(
    tmp_path: Path, home: Path, square: bytes
) -> None:
    """X-Plane's square made when Live puts its files into the pack, the square waiting meanwhile
    (a start's too), its textures known once it is, its files placed once a plan begun since has
    queued them; made once, kept for the next flights; made again once X-Plane's DSF changed, at a
    start with X-Plane closed."""
    xp = xplane_with(tmp_path, {SQ: square})
    source = xp / "Global Scenery" / "X-Plane 12 Global Scenery" / dsf_rel_path(*SQ)
    pack = tmp_path / "pack"
    choose(home)
    options = session.Options(xplane=xp, pack=pack, no_plugin=True)
    session.prepare(options, log=quiet)
    mesh = xpsquares.mesh_dir(home)
    made_dsf, placed = mesh / dsf_rel_path(*SQ), pack / dsf_rel_path(*SQ)
    said: list[str] = []
    st = stream(pack, tmp_path, said)
    try:
        names, maker = st.names, st.xplane_mesh
        assert not st.index.by_tile.get(SQ)  # nothing known of it before it is made
        names._make_batch([SQ])
        assert names.waiting({SQ}) == {SQ}  # what a start waits for
        assert names.failing[SQ][3] == "its ground being made from X-Plane's"
        assert not placed.exists()
        maker.making[SQ].result(timeout=120)
        names._make_batch([SQ])  # made: its textures planned before its files count as made
        assert names.waiting({SQ}) == {SQ} and names.failing[SQ][3] == "its textures being planned"
        assert not placed.exists() and made_dsf.is_file()
        assert (xpsquares.overlays_of(mesh) / dsf_rel_path(*SQ)).is_file()  # its roads, cut too
        names._make_batch([SQ])  # no plan since: it waits still, a start with it
        assert names.waiting({SQ}) == {SQ} and not placed.exists()
        begun = st.plans()[0]
        queued = st.plan(Fix(SQ[0] + 0.5, SQ[1] + 0.5), x_plane_there=False, starting=True)
        assert st.plans() == (begun + 1, begun + 1)
        names._make_batch([SQ])
        assert names.waiting({SQ}) == set() and placed.is_file()
        textures = named_by(mesh, SQ)
        assert textures & set(queued)  # its textures queued before its files went in
        centred = {e.name for e in st.index.by_tile.get(SQ)}  # worked out again since
        assert centred and centred <= textures
        for name in textures:  # its terrain files, every one its DSF names
            assert (pack / "terrain" / name.replace(".dds", ".ter")).is_file()
        record = meshstore.squares_of(mesh)["+47+011"]["mesh"]
        assert record == xpsquares.made_from(source) and record.startswith(f"{xpsquares.ENGINE} ")
        assert any("square +47+011 made in" in line for line in said)
    finally:
        close(st)
    assert not changed_regions([mesh], pack)  # a square made adds: the pack kept

    session.prepare(options, log=quiet)  # the next flight: kept, not made again
    was = made_dsf.stat().st_mtime_ns
    st = stream(pack, tmp_path, [])
    try:
        centred = {e.name for e in st.index.by_tile.get(SQ)}  # read from its list at the start
        assert centred and centred <= named_by(mesh, SQ)
        st.names._make_batch([SQ])
        assert SQ in st.names.done and not st.xplane_mesh.making
        assert made_dsf.stat().st_mtime_ns == was
    finally:
        close(st)

    at = source.stat().st_mtime_ns + 10**9  # X-Plane's scenery updated
    os.utime(source, ns=(at, at))
    # X-Plane running: nothing replaced
    xpsquares.settle(home, xp, quiet, running=True, soft_banks=False, pack=pack)
    assert made_dsf.is_file() and "+47+011" in meshstore.squares_of(mesh)
    lines: list[str] = []
    session.prepare(options, log=lines.append)
    assert any("1 square made again as X-Plane comes" in line for line in lines)
    assert not made_dsf.exists() and not (mesh / "terrain-lists" / "+47+011.txt").exists()
    assert not placed.exists()  # the pack set up again: its DSF of before out
    st = stream(pack, tmp_path, [])
    try:
        made(st)
        assert placed.is_file()
        assert meshstore.squares_of(mesh)["+47+011"]["mesh"] == xpsquares.made_from(source)
    finally:
        close(st)


def wait_for(test, timeout: float = 30.0) -> bool:
    end = time.time() + timeout
    while not test() and time.time() < end:
        time.sleep(0.02)
    return test()


def masks_host(monkeypatch: pytest.MonkeyPatch, squares: dict) -> MeshHost:
    """The host offering ``squares`` ({square: {kind: zip}}), Live's own address and client its."""
    host = MeshHost()
    host.world(squares)
    monkeypatch.setattr(
        "orthostudio.live.osxpregions.shipped_host", lambda: ("https://host.test", "")
    )
    monkeypatch.setattr(meshstore, "client", lambda token="": host.client())
    return host


def test_a_square_s_night_file_is_downloaded_and_its_layers_read(
    home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A square's night file, put in its folder with its stamp, where the night's drawing reads
    its layers."""
    from live_helpers import MESH_WORLD
    from orthostudio.live import night
    from orthostudio.live.nightwork import NightFiles
    from test_live_night import texture_at, write_layer

    layer = tmp_path / "lots.layer"
    write_layer(layer, np.full((16, 16), 255, np.uint8))
    host = masks_host(
        monkeypatch,
        {"+47+011": {"night": zipped({"+47+011.png": b"grid", "lots.layer": layer.read_bytes()})}},
    )
    monkeypatch.setattr(NightFiles, "WORKERS", 1)
    files = NightFiles(home, quiet)
    folder = files.folder_of(SQ)
    try:
        files.ask(SQ)
        assert wait_for(lambda: meshstore.folder_state(folder)[0] and not files.coming(SQ))
        assert SQ in files.came()  # put in place, said once
        assert SQ not in files.came()
    finally:
        files.close()
    assert "/eur/night-squares/+47+011.zip" in host.zips()
    assert meshstore.folder_state(folder) == (True, f"night={MESH_WORLD}")
    assert (folder / "+47+011.png").read_bytes() == b"grid"
    x, y = texture_at(47.5, 11.5, 12)
    got = night.read_layers(files.folder, x, y, 12, 32)
    assert got["lots"].max() == 1.0


def test_a_square_s_new_files_that_cannot_be_put_in_place(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A square's new files that cannot replace its folder: the folder of before stays and the
    download raises; the same square put in place meanwhile by another download: that one stays,
    nothing is left aside."""
    from live_helpers import MESH_WORLD
    from orthostudio.live.nightwork import NightFiles

    masks_host(monkeypatch, {"+47+011": {"night": zipped({"+47+011.png": b"grid"})}})
    files = NightFiles(home, quiet)
    folder = files.folder_of(SQ)
    folder.mkdir(parents=True)
    (folder / meshstore.STAMP).write_text("night=2000-01-01")  # a night file of before
    real = meshstore.replace

    def refused(src, dst):
        if Path(dst) == folder and Path(src).suffix == ".part":
            raise PermissionError("in use")
        real(src, dst)

    def raced(src, dst):
        if Path(dst) == folder and Path(src).suffix == ".part":
            shutil.copytree(src, folder)  # another download's, whole
            raise OSError("not empty")
        real(src, dst)

    try:
        monkeypatch.setattr(meshstore, "replace", refused)
        with pytest.raises(PermissionError):
            files.fetch(SQ)
        assert meshstore.folder_state(folder) == (True, "night=2000-01-01")
        assert SQ not in files.came()

        monkeypatch.setattr(meshstore, "replace", raced)
        files.fetch(SQ)
        assert meshstore.folder_state(folder) == (True, f"night={MESH_WORLD}")
        assert SQ in files.came()
        assert not list(folder.parent.glob(f".{folder.name}.*"))
    finally:
        files.close()


def test_a_download_s_leftovers_are_swept_once_old(home: Path) -> None:
    """What a download cut short left aside goes at the next start once old, not before: another
    download may still be using it."""
    from orthostudio.live.nightwork import LEFT_ASIDE_S, NightFiles, night_files

    old, recent = night_files(home) / ".+47+011.a.part", night_files(home) / ".+47+011.b.old"
    for left in (old, recent):
        left.mkdir(parents=True)
    then = time.time() - LEFT_ASIDE_S - 60
    os.utime(old, (then, then))
    NightFiles(home, quiet).close()
    assert not old.exists()
    assert recent.exists()


def test_a_square_s_masks_are_downloaded_ahead_whole_or_not_at_all(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A square's masks asked, then its neighbours': its host file downloaded aside
    and put in place whole with their stamp; a square the host offers none, an empty stamp; one
    taken off the disk, asked again; a region's list that does not read, or lists that know no such
    file, its masks left as they are; a file missing: nothing left, not asked again this session;
    the host down, even at a first start with no copy of its lists: none asked for RETRY_S, then
    asked again."""
    from live_helpers import MESH_WORLD

    mesh = xpsquares.mesh_dir(home)
    water = {"xplane-water": zipped({"textures/1_2_ZL16.png": b"water"})}
    live = {"sea": zipped({"textures/1_2_ZL16.png": b"sea"})}  # Live's own mesh's: not taken
    host = masks_host(monkeypatch, {"+47+011": water | live, "+47+012": water, "+46+010": live})
    monkeypatch.setattr(xpsquares.Masks, "WORKERS", 1)
    folder, empty = xpsquares.masks_of(mesh, SQ), xpsquares.masks_of(mesh, (46, 10))
    masks = xpsquares.Masks(mesh, home, quiet)
    try:
        masks.ask(SQ)
        masks.ask((47, 12))  # asked after it, before its other neighbours
        assert wait_for(lambda: meshstore.folder_state(empty)[0])  # a neighbour, after them
        assert host.zips() == [  # in the order asked, as names asks, nearest first
            "/eur/xplane-water/+47+011.zip",
            "/eur/xplane-water/+47+012.zip",
        ]
        assert meshstore.folder_state(folder) == (True, f"xplane-water={MESH_WORLD}")
        assert (folder / "textures" / "1_2_ZL16.png").read_bytes() == b"water"
        assert meshstore.folder_state(empty) == (True, None)  # offered none
        assert not masks.coming(SQ)
        shutil.rmtree(folder)  # taken off the disk with its square (Maker.drop)
        masks.forget(SQ)
        masks.ask(SQ)
        assert wait_for(lambda: meshstore.folder_state(folder)[0])  # asked again
    finally:
        masks.close()

    shutil.rmtree(meshstore._kept(home))  # no list kept, the region's does not read
    unread = f"/eur/{MESH_WORLD}/squares.json"
    host.answers[unread] = 404
    masks = xpsquares.Masks(mesh, home, quiet)
    try:
        masks.ask(SQ)
        assert wait_for(lambda: unread in host.asked and not masks.coming(SQ))
        assert meshstore.folder_state(folder)[1] == f"xplane-water={MESH_WORLD}"  # kept
    finally:
        masks.close()
    del host.answers[unread]

    with monkeypatch.context() as older:
        masks_host(older, {"+47+011": live})  # a host without them yet
        masks = xpsquares.Masks(mesh, home, quiet)
        try:
            masks.fetch(SQ)
        finally:
            masks.close()
        assert meshstore.folder_state(folder)[1] == f"xplane-water={MESH_WORLD}"  # kept

    shutil.rmtree(mesh / xpsquares.MASKS)
    missing = "/eur/xplane-water/+47+011.zip"
    host.answers[missing] = 404
    before = host.asked.count(missing)
    masks = xpsquares.Masks(mesh, home, quiet)
    try:
        masks.ask(SQ)
        assert wait_for(lambda: host.asked.count(missing) > before and not masks.coming(SQ))
        masks.ask(SQ)  # not asked again this session
        time.sleep(0.2)
        assert host.asked.count(missing) == before + 1
        assert not folder.exists()
        # its neighbours' may still be coming
        assert not list(folder.parent.glob(f".{folder.name}.*"))
    finally:
        masks.close()

    del host.answers[missing]
    host.down = True
    shutil.rmtree(meshstore._kept(home))  # a first start: no copy of the host's lists kept
    monkeypatch.setattr(xpsquares.Masks, "RETRY_S", 0.5)
    masks = xpsquares.Masks(mesh, home, quiet)
    try:
        asked = len(host.asked)
        masks.ask(SQ)
        assert wait_for(lambda: len(host.asked) > asked and not masks.coming(SQ))  # RETRY_S
        assert masks.coming(SQ, patient=True)  # they may still come
        host.down = False
        assert wait_for(lambda: meshstore.folder_state(folder)[0])  # asked again after it
    finally:
        masks.close()


def test_a_square_is_made_again_once_its_masks_came_never_for_them_missing(
    tmp_path: Path, home: Path, square: bytes
) -> None:
    """At a start with X-Plane closed, a square made without masks is made again once its masks
    came, its masks kept for it; one made with them is kept while they are the same, or missing
    (never made again for that: a silent host changes nothing), and made again once the host
    offers it none, or where another version of the engine made it with them. Without soft banks,
    made again plain, every masks folder taken away; with them, the folders of squares with no
    record and a download cut short taken away."""
    xp = xplane_with(tmp_path, {SQ: square})
    source = xp / "Global Scenery" / "X-Plane 12 Global Scenery" / dsf_rel_path(*SQ)
    mesh = xpsquares.mesh_dir(home)
    folder = xpsquares.masks_of(mesh, SQ)

    def kept(soft_banks: bool, record: str) -> bool:
        meshstore.write_marker(mesh, {"squares": {"+47+011": {"mesh": record}}})
        xpsquares._settle(mesh, xp, quiet, False, soft_banks, tmp_path / "pack")
        return "+47+011" in meshstore.squares_of(mesh)

    def masks_with(stamp: str) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / meshstore.STAMP).write_text(stamp)

    plain = xpsquares.made_from(source)
    soft = xpsquares.made_from(source, "sea=2026-11-18")
    assert kept(True, plain)  # none on the disk yet
    masks_with("sea=2026-11-18")
    assert not kept(True, plain) and folder.is_dir()  # they came: made again, kept for it
    assert kept(True, soft)  # the same
    older = soft.replace(f"{xpsquares.MASKED_ENGINE} ", f"{xpsquares.MASKED_ENGINE - 1} ", 1)
    assert not kept(True, older) and folder.is_dir()
    shutil.rmtree(folder)
    assert kept(True, soft)  # missing: kept as made
    masks_with("")
    assert not kept(True, soft)  # the host offers none now: made again plain
    orphan = xpsquares.masks_of(mesh, (10, 10))
    orphan.mkdir(parents=True)
    aside = mesh / xpsquares.MASKS / ".+47+011.part"
    aside.mkdir()
    masks_with("sea=2026-11-18")
    assert kept(True, soft)
    assert folder.is_dir() and not orphan.exists() and not aside.exists()
    assert not kept(False, soft) and not list((mesh / xpsquares.MASKS).iterdir())


def test_a_start_makes_x_plane_s_airport_list_for_the_airports_textures(
    tmp_path: Path, home: Path, square: bytes
) -> None:
    """A pilot who never opened Build has no airport list. The start makes it, and a square made
    with it has textures at the airports' zoom."""
    xp = xplane_with(tmp_path, {SQ: square})
    source = xp / "Global Scenery" / "X-Plane 12 Global Scenery" / dsf_rel_path(*SQ)
    put_airports(xp, ("LOWI", SQ[0] + 0.5, SQ[1] + 0.5))
    assert xpsquares.kept_airport_list() is None
    choose(home)
    pack = tmp_path / "pack"
    xpsquares.settle(home, xp, quiet, running=True, soft_banks=False, pack=pack)
    airports = xpsquares.kept_airport_list()
    assert airports is not None

    def zooms(name: str, airports: Path | None) -> set[int]:
        made = xpsquares.make(TILE, source, tmp_path / name, None, airports)
        names = made.terrain_list.read_text(encoding="ascii").split()
        return {tex.zoom for n in names if (tex := parse_texture_name(n)) is not None}

    assert zooms("with", airports) == {16, 18}
    assert zooms("without", None) == {16}


def test_a_square_made_without_the_airport_list_is_made_again_once(
    tmp_path: Path, home: Path, square: bytes
) -> None:
    """A square made without X-Plane's airport list is made again at a start with X-Plane closed,
    once the list can be made. A square made with it stays, even with no airport in it."""
    xp = xplane_with(tmp_path, {SQ: square})
    source = xp / "Global Scenery" / "X-Plane 12 Global Scenery" / dsf_rel_path(*SQ)
    mesh = xpsquares.mesh_dir(home)
    plain = {"mesh": xpsquares.made_from(source)}

    def kept(record: dict, textures: str, running: bool = False) -> bool:
        meshstore.write_marker(mesh, {"squares": {"+47+011": record}})
        listed = mesh / meshstore.TERRAIN_LISTS / "+47+011.txt"
        listed.parent.mkdir(parents=True, exist_ok=True)
        listed.write_text(textures, encoding="ascii")
        xpsquares._settle(mesh, xp, quiet, running, False, tmp_path / "pack")
        return "+47+011" in meshstore.squares_of(mesh)

    far, near = "22912_34784_BI16.ter\n", "91648_139136_BI18.ter\n"
    assert kept(plain, far)  # no airport file in X-Plane: nothing better to make
    from orthostudio.airports import default_index_path

    default_index_path().write_bytes(b"not a list")
    assert xpsquares.airport_list(xp, quiet) is None and kept(plain, far)
    put_airports(xp, ("LOWI", SQ[0] + 0.5, SQ[1] + 0.5))
    assert kept(plain, far, running=True)  # X-Plane may be reading it
    assert not kept(plain, far)
    assert kept(plain, far + near)  # an older record, made with the list
    assert kept({**plain, xpsquares.AIRPORTS: "yes"}, far)


def test_a_square_made_again_with_its_airports_does_not_set_the_pack_up_again(
    tmp_path: Path, home: Path, square: bytes
) -> None:
    """A square made without the airport list goes to free space, then is made again with it in
    flight. The pack stays as it is: Live can start again while X-Plane runs."""
    xp = xplane_with(tmp_path, {SQ: square})
    choose(home)
    options = session.Options(xplane=xp, pack=tmp_path / "pack", no_plugin=True)
    mesh = xpsquares.mesh_dir(home)

    def fly() -> dict:
        session.prepare(options, log=quiet)
        st = stream(options.pack, tmp_path, [])
        try:
            made(st)
        finally:
            close(st)
        return meshstore.squares_of(mesh)["+47+011"]

    assert xpsquares.AIRPORTS not in fly()
    session.prepare(options, log=quiet)  # the pack's fingerprint has the square now
    (options.pack / dsf_rel_path(*SQ)).unlink()
    xpsquares.drop_files(mesh, SQ)
    put_airports(xp, ("LOWI", SQ[0] + 0.5, SQ[1] + 0.5))
    assert xpsquares.AIRPORTS in fly()
    assert not changed_regions([mesh], options.pack)


def test_a_square_s_record_says_it_was_made_with_the_airport_list(
    tmp_path: Path, home: Path
) -> None:
    for airports in (None, tmp_path / "airports.sqlite"):
        maker = maker_at_once(tmp_path, [0, 0])
        maker.airports = airports
        made = SquareMade(
            dsf=tmp_path, terrain_list=tmp_path, overlay=None, overlay_error="",
            stats={"total_s": 0.0, "textures": 0},
        )  # fmt: skip
        maker._record(SQ, ("1 2 3", made))
        record = meshstore.squares_of(maker.mesh)["+47+011"]
        assert (xpsquares.AIRPORTS in record) == (airports is not None)
        assert record["mesh"] == "1 2 3"


def test_a_square_waits_for_its_masks_until_the_limit(
    tmp_path: Path, home: Path, square: bytes
) -> None:
    """A square waits for the masks being downloaded until ``wait_until``. Past it, the square is
    made at once without them."""
    from orthostudio.install.xplane import global_scenery_dir

    xp = xplane_with(tmp_path, {SQ: square})
    mesh = xpsquares.mesh_dir(home)
    meshstore.write_marker(mesh, {"global_scenery": str(global_scenery_dir(xp)), "squares": {}})

    class Coming:
        def __init__(self) -> None:
            self.asked: list = []

        def ask(self, sq) -> None:
            self.asked.append(sq)

        def coming(self, sq, patient=False) -> bool:
            return patient or not silent[0]

        def close(self) -> None:
            pass

    until, early, silent = [time.time() + 60], [False], [False]
    with ThreadPoolExecutor(1) as pool:
        maker = xpsquares.Maker(
            mesh, 0, lambda sq: 0, lambda sq: None, quiet, plans=lambda: (0, 0),
            pool=pool, masks=Coming(), wait_until=lambda: until[0], early=lambda sq: early[0],
        )  # fmt: skip
        with pytest.raises(SquareWaitError) as waited:
            maker.come(SQ)
        assert waited.value.why == "its masks being downloaded" and SQ not in maker.making
        assert maker.masks.asked == [SQ]
        # past the limit and the host silent, but nobody needs this square yet
        until[0], early[0], silent[0] = time.time() - 1, True, True
        with pytest.raises(SquareWaitError) as waited:
            maker.come(SQ)
        assert waited.value.why == "its masks being downloaded" and SQ not in maker.making
        early[0] = False
        with pytest.raises(SquareWaitError):
            maker.come(SQ)
        assert SQ in maker.making
        fingerprint, _made = maker.making[SQ].result(timeout=120)
        assert xpsquares.record_stamp({"mesh": fingerprint}) is None  # without them


@pytest.mark.parametrize(
    ("stamp", "banks"),
    [(None, "without masks"), ("sea=1", "without masks"), ("", "no masks offered")],
)
def test_the_log_says_which_squares_were_made_without_their_masks(
    tmp_path: Path, home: Path, stamp: str | None, banks: str
) -> None:
    """A square is said to be without masks when they are missing or came too late. When the host
    has none for it, the log says that instead."""
    mesh = xpsquares.mesh_dir(home)
    if stamp is not None:
        folder = xpsquares.masks_of(mesh, SQ)
        folder.mkdir(parents=True)
        (folder / meshstore.STAMP).write_text(stamp)
    said: list[str] = []
    masks = xpsquares.Masks(mesh, home, quiet)
    maker = xpsquares.Maker(
        mesh, 0, lambda sq: 0, lambda sq: None, said.append, plans=lambda: (0, 0), masks=masks
    )
    try:
        maker._record(SQ, made_in(mesh, SQ))
    finally:
        masks.close()
    assert said[0].endswith(f"+47+011 made in 0.0 s, 0 textures, {banks}")
    assert any("made without their masks" in line for line in said) == (banks == "without masks")


def test_soft_banks_on_x_plane_s_mesh_through_masks_downloaded_as_it_flies(
    tmp_path: Path, home: Path, square: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With soft banks and the host down, a square keeps X-Plane's shores, left so at the next
    start; the host back, its masks downloaded as X-Plane flies over it, it is made again with
    them at the next start with X-Plane closed: its record saying them, each mask linked beside
    it, its masks counted with it, its terrain files naming their water photos, the pack's own
    copy placed again; nothing changed, kept; soft banks off, made again, its masks gone."""
    xp = xplane_with(tmp_path, {SQ: square})
    source = xp / "Global Scenery" / "X-Plane 12 Global Scenery" / dsf_rel_path(*SQ)
    pack = tmp_path / "pack"
    mesh = xpsquares.mesh_dir(home)
    choose(home)

    def start(soft_banks: bool, fly: bool = True) -> list[str]:
        lines: list[str] = []
        options = session.Options(xplane=xp, pack=pack, no_plugin=True, rivers_fade=soft_banks)
        session.prepare(options, log=lines.append)
        if fly:
            st = stream(pack, tmp_path, lines)
            try:
                if SQ in st.xplane_mesh.made:  # its files placed, its masks asked
                    st.names._make_batch([SQ])
                else:
                    made(st)
                if soft_banks and st.xplane_mesh.masks is not None:
                    masks = st.xplane_mesh.masks
                    assert wait_for(lambda: not masks.coming(SQ))
            finally:
                close(st)
        return lines

    said = start(False)
    assert "Soft banks: off" in said and not any("without masks" in line for line in said)
    plain = xpsquares.made_from(source)
    names = square_list(mesh, SQ).read_text().split()
    pngs = [mask_name(n.removesuffix(".ter") + ".dds") for n in names]
    host = masks_host(
        monkeypatch,
        {"+47+011": {"xplane-water": zipped({f"textures/{png}": b"mask" for png in pngs})}},
    )
    folder = xpsquares.masks_of(mesh, SQ)
    host.down = True
    said = start(True)
    assert "Soft banks: on" in said
    assert "X-Plane's mesh: squares on the disk made without masks: +47+011" in said
    assert meshstore.squares_of(mesh)["+47+011"]["mesh"] == plain  # X-Plane's shores
    assert not folder.exists()
    host.down = False
    assert not any("made again" in line for line in start(True))  # downloaded as it flies
    assert meshstore.folder_state(folder)[0]
    before = (pack / dsf_rel_path(*SQ)).read_bytes()

    said = start(True)
    assert any("1 square made again" in line for line in said)
    assert any("+47+011 made in" in line and line.endswith(", soft banks") for line in said)
    assert not any("without masks" in line for line in said)
    soft = meshstore.squares_of(mesh)["+47+011"]["mesh"]
    assert soft == xpsquares.made_from(source, meshstore.folder_state(folder)[1]) != plain
    assert (pack / dsf_rel_path(*SQ)).read_bytes() == (mesh / dsf_rel_path(*SQ)).read_bytes()
    assert (mesh / dsf_rel_path(*SQ)).read_bytes() != before
    sea = [n for n in square_list(mesh, SQ).read_text().split() if n.endswith("_sea_overlay.ter")]
    assert sea
    for name in sea:
        png = mask_name(name.removesuffix("_sea_overlay.ter") + ".dds")
        assert (mesh / "textures" / png).samefile(folder / "textures" / png)
        assert "_water.dds" in (pack / "terrain" / name).read_text(encoding="ascii")
    files = sum(p.stat().st_size for p in xpsquares._files(mesh, SQ) if p.exists())
    got = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
    assert xpsquares.on_disk(mesh)[SQ][0] == files + got  # its masks counted with it

    assert not any("made again" in line for line in start(True, fly=False))  # nothing changed
    assert any("1 square made again" in line for line in start(False, fly=False))
    assert not (mesh / xpsquares.MASKS).exists() or not list((mesh / xpsquares.MASKS).iterdir())
    assert not list((mesh / "textures").glob("*_ZL*.png"))  # no square names them any more


def test_a_square_whose_pack_copy_cannot_go_keeps_its_record(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A square to make again whose copy in the pack cannot be taken out (a file in use) keeps its
    record and its files, said: found again at the next start, never left as the old copy."""
    xp = xplane_with(tmp_path, {SQ: b"XPLNEDSF"})
    choose(home)
    mesh = xpsquares.mesh_dir(home)
    xpsquares.settle(home, xp, quiet, running=False, soft_banks=False, pack=tmp_path / "pack")
    meshstore.write_marker(
        mesh, {**meshstore.read_marker(mesh), "squares": {"+47+011": {"mesh": "old"}}}
    )
    monkeypatch.setattr(xpsquares, "_out_of", lambda pack, tile: False)
    lines: list[str] = []
    xpsquares.settle(
        home, xp, lines.append, running=False, soft_banks=False, pack=tmp_path / "pack"
    )
    assert meshstore.squares_of(mesh)["+47+011"] == {"mesh": "old"}
    assert any("+47+011 kept as it is" in line for line in lines)
    assert not any("made again" in line for line in lines)


def test_a_square_that_cannot_be_made_is_tried_again_later(tmp_path: Path, home: Path) -> None:
    """X-Plane's DSF unreadable: the square's files fail as any square's whose files could not
    be made, tried again later, the stream going on; failing at each try, made again in between,
    it waits twice as long each time, said once."""
    from orthostudio.live.names import FAIL_RETRY_S

    xp = xplane_with(tmp_path, {SQ: b"not a DSF"})
    pack = tmp_path / "pack"
    choose(home)
    session.prepare(session.Options(xplane=xp, pack=pack, no_plugin=True), log=quiet)
    said: list[str] = []
    st = stream(pack, tmp_path, said)
    try:
        names, waits = st.names, []
        for _ in range(4):
            names._make_batch([SQ])  # made again: the square waits a second meanwhile
            assert names.failing[SQ][3] == "its ground being made from X-Plane's"
            wait([st.xplane_mesh.making[SQ]], timeout=120)
            names._make_batch([SQ])
            waits.append(names.failing[SQ][1] - time.monotonic())
            assert SQ not in names.done
        assert waits == pytest.approx([FAIL_RETRY_S * 2**k for k in range(4)], abs=1.0)
        assert sum("could not all be made" in line for line in said) == 1
        assert "+47+011" not in meshstore.squares_of(xpsquares.mesh_dir(home))
    finally:
        close(st)


def test_a_square_failing_in_the_maker_s_processes_fails_alone(
    tmp_path: Path, square: bytes
) -> None:
    """The maker's own processes, a real pool: X-Plane's archive of one square unreadable, its
    coded error comes back from its process, that square alone failing with it; the other square,
    made beside it meanwhile, is made."""
    from orthostudio.dsf.xp12 import SEVENZIP_MAGIC
    from orthostudio.live.names import SquareError, SquareWaitError

    xp = xplane_with(tmp_path, {SQ: square, BESIDE: SEVENZIP_MAGIC + b"cut short"})
    mesh = tmp_path / xpsquares.MESH
    scenery = xp / "Global Scenery" / "X-Plane 12 Global Scenery"
    meshstore.write_marker(mesh, {"global_scenery": str(scenery), "squares": {}})
    maker = xpsquares.Maker(
        mesh, 0, lambda square: 0, lambda square: None, quiet, plans=lambda: (0, 0)
    )
    try:
        for each in (BESIDE, SQ):
            with pytest.raises(SquareWaitError):
                maker.come(each)
        wait(list(maker.making.values()), timeout=120)
        with pytest.raises(SquareError, match=r"OsxpError: \[DSF_SOURCE_DECOMPRESS_FAILED\]"):
            maker.come(BESIDE)
        with pytest.raises(SquareWaitError) as waits:  # made: its textures planned next
            maker.come(SQ)
        assert "planned" in waits.value.why
        assert maker.made == {SQ}
    finally:
        maker.close()


def test_the_processes_making_squares_end_once_none_is_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The processes that make the squares are started for them and end once none is left to
    make, nothing of theirs kept between the squares of a flight; the next square starts others,
    said once."""
    from orthostudio.live import pools
    from orthostudio.live.names import SquareWaitError

    mesh = tmp_path / xpsquares.MESH
    started, ended = [], []

    class Pool:
        def __init__(self, make: object, log: object) -> None:
            self.threads = ThreadPoolExecutor(1)
            started.append(self)

        def submit(self, fn: object, square: tuple[int, int], *args: object):
            return self.threads.submit(made_in, mesh, square)

        def shutdown(self, wait: bool = True, cancel_futures: bool = False) -> None:
            ended.append(self)
            self.threads.shutdown(wait=wait)

    monkeypatch.setattr(pools, "RenewingPool", Pool)
    meshstore.write_marker(mesh, {"global_scenery": str(tmp_path / "scenery"), "squares": {}})
    said: list[str] = []
    plans = [0, 0]
    maker = xpsquares.Maker(
        mesh, 0, lambda square: 0, lambda square: None, said.append, plans=lambda: tuple(plans)
    )
    for square in (SQ, BESIDE):
        with pytest.raises(SquareWaitError):
            maker.come(square)
        assert len(started) == len(ended) + 1
        wait([maker.making[square]], timeout=30)
        with pytest.raises(SquareWaitError) as waits:  # made: its textures planned next
            maker.come(square)
        assert "planned" in waits.value.why
        assert len(started) == len(ended) and maker._own is None
        plans[0] = plans[1] = plans[0] + 1
        maker.come(square)
    assert len(started) == 2
    assert sum("made on this computer" in line for line in said) == 1
    maker.close()


def test_a_square_made_waits_for_a_plan_begun_after_it(tmp_path: Path) -> None:
    """A square made goes into the pack once a plan of the stream begun after it was recorded is
    done (``Streamer.plans``), that plan having queued its textures: not after a plan under way as
    it was recorded, which may have missed them, so that a start never ends with its textures
    unplanned."""
    plans = [1, 0]  # a plan under way
    maker = maker_at_once(tmp_path, plans)
    with pytest.raises(SquareWaitError):
        maker.come(SQ)  # being made
    for done, begun in ((0, 1), (1, 1), (1, 2)):  # recorded as plan 1 was under way
        plans[:] = [begun, done]
        with pytest.raises(SquareWaitError) as waits:
            maker.come(SQ)
        assert waits.value.why == "its textures being planned"
    plans[:] = [2, 2]  # plan 2, begun after it was recorded, done
    maker.come(SQ)
    maker.come(SQ)  # placed again later: no wait
    maker.close()


def test_a_square_made_whose_terrain_list_is_gone_is_made_again(tmp_path: Path) -> None:
    """A square made whose terrain list is gone (taken away by hand) is made again before its
    files go into the pack: never its DSF there with its textures unknown, the terrain files it
    names not made."""
    plans = [1, 1]
    maker = maker_at_once(tmp_path, plans)
    for _ in range(2):  # being made, then its textures being planned
        with pytest.raises(SquareWaitError):
            maker.come(SQ)
    plans[:] = [2, 2]
    maker.come(SQ)
    square_list(maker.mesh, SQ).unlink()
    with pytest.raises(SquareWaitError) as waits:
        maker.come(SQ)
    assert waits.value.why == "its ground being made from X-Plane's"
    with pytest.raises(SquareWaitError):
        maker.come(SQ)  # made again: its textures being planned
    plans[:] = [3, 3]
    maker.come(SQ)
    assert square_list(maker.mesh, SQ).is_file()
    maker.close()


def test_a_square_whose_terrain_list_cannot_be_read_waits_for_it(
    tmp_path: Path, home: Path, square: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """X-Plane's square made, its terrain list refused as it joins the regions' textures (e.g.
    a program holding the new file a moment): its files wait, said once, the list read again;
    never its DSF in the pack naming terrain files not there, which made X-Plane set Live's whole
    pack aside for the rest of a user's flight (2026-12-10)."""
    xp = xplane_with(tmp_path, {SQ: square})
    pack = tmp_path / "pack"
    choose(home)
    session.prepare(session.Options(xplane=xp, pack=pack, no_plugin=True), log=quiet)
    placed = pack / dsf_rel_path(*SQ)
    said: list[str] = []
    st = stream(pack, tmp_path, said)
    try:
        names, here = st.names, Fix(SQ[0] + 0.5, SQ[1] + 0.5)
        assert not st.index.by_tile.get(SQ)  # known before it is made: none, kept
        names._make_batch([SQ])
        st.xplane_mesh.making[SQ].result(timeout=120)
        real = live_names.square_list
        monkeypatch.setattr(
            live_names, "square_list", lambda source, sq: real(source, sq).with_suffix(".held")
        )
        for _ in range(2):  # made, its list refused at each try, plans between
            names._make_batch([SQ])
            assert names.failing[SQ][3] == "its terrain list being read"
            st.plan(here, x_plane_there=False, starting=True)
        assert not placed.exists()
        assert sum("terrain list of +47+011 could not be read" in line for line in said) == 1
        monkeypatch.setattr(live_names, "square_list", real)
        names._make_batch([SQ])  # read: its textures planned before its files go in
        assert names.failing[SQ][3] == "its textures being planned" and not placed.exists()
        st.plan(here, x_plane_there=False, starting=True)
        names._make_batch([SQ])
        assert placed.is_file()  # every terrain file it names there (names.run_ops)
    finally:
        close(st)


def test_a_departure_prepared_makes_its_squares(tmp_path: Path, home: Path, square: bytes) -> None:
    """Preload plans a start before X-Plane loads it (``streamer.follow``'s
    ``expect``): X-Plane's window round it wanted, its squares of X-Plane's mesh made then, the
    start waiting for them, as any start's."""
    xp = xplane_with(tmp_path, {SQ: square})
    pack = tmp_path / "pack"
    choose(home)
    session.prepare(session.Options(xplane=xp, pack=pack, no_plugin=True), log=quiet)
    st = Streamer(
        pack,
        ChunkCache(tmp_path / "cache.sqlite"),
        FakeDownloader,
        log=quiet,
        region_lists=lists_dir(live_root()),
    )
    st.xplane_mesh._pool = ThreadPoolExecutor(1)
    try:
        st.plan(Fix(SQ[0] + 0.5, SQ[1] + 0.5), x_plane_there=False, starting=True)
        assert SQ in st.names.target and st.squares_left((SQ[0] + 0.5, SQ[1] + 0.5)) > 0
        made(st)
        assert (pack / dsf_rel_path(*SQ)).is_file() and st.index.by_tile.get(SQ)
    finally:
        close(st)


def test_where_no_mesh_is_the_notice_names_x_plane_s_installer_and_live_s_region(
    tmp_path: Path, home: Path, square: bytes
) -> None:
    """On X-Plane's own mesh, a square neither X-Plane's scenery nor a region of Live's has: the
    notice says no mesh is there and names both ways to one, the log and the plugin in the same
    short line, whole in the plugin's box for every region in both languages, as Live's mesh's
    note is; none over a square X-Plane has."""
    from orthostudio.live.meshmap import REGION_NAMES
    from orthostudio.live.streamer import notice_text, plugin_note

    xp = xplane_with(tmp_path, {SQ: square})
    pack = tmp_path / "pack"
    choose(home)
    session.prepare(session.Options(xplane=xp, pack=pack, no_plugin=True), log=quiet)
    st = stream(pack, tmp_path, [])
    try:
        assert st.notice_at(SQ[0] + 0.5, SQ[1] + 0.5) is None  # X-Plane's, made as it comes
        notice = st.notice_at(SEA[0] + 0.5, SEA[1] + 0.5)
    finally:
        close(st)
    assert notice is not None and (notice["region"], notice["installed"]) == ("eur", False)
    assert notice["xplane"] is True
    assert notice_text(notice) == "no mesh here: add Europe (X-Plane or Live)"
    assert plugin_note(notice, "en") == f"Live: {notice_text(notice)}"  # one text
    assert plugin_note(notice, "fr") == "Live : pas de mesh ici, ajoutez Europe (X-Plane ou Live)"
    for region, xplane, language in itertools.product(REGION_NAMES, (True, False), ("en", "fr")):
        note = plugin_note({**notice, "region": region, "xplane": xplane}, language)
        assert len(note) <= NOTE_CHARS, note
    installed = {**notice, "installed": True}  # installed since the start: as on Live's mesh
    assert notice_text(installed) == notice_text({**installed, "xplane": False})
    assert plugin_note(installed, "fr") == plugin_note({**installed, "xplane": False}, "fr")


# --------------------------------------------------------------------------- the disk


def test_the_squares_made_count_in_live_s_disk_and_go_once_out_of_reach(
    tmp_path: Path, home: Path, square: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The squares made count in Live's disk space with the textures. Over it, a square X-Plane
    may hold, or the pack holds, stays; one X-Plane holds open (Windows) stays whole; out of
    reach, it goes, its record kept so that the pack is not set up again, and comes back as
    X-Plane does: made again, its files placed, its textures known."""
    xp = xplane_with(tmp_path, {SQ: square})
    pack = tmp_path / "pack"
    choose(home)
    session.prepare(session.Options(xplane=xp, pack=pack, no_plugin=True), log=quiet)
    mesh = xpsquares.mesh_dir(home)
    files = [
        mesh / dsf_rel_path(*SQ),
        mesh / "terrain-lists" / "+47+011.txt",
        xpsquares.overlays_of(mesh) / dsf_rel_path(*SQ),
    ]
    said: list[str] = []
    st = stream(pack, tmp_path, said)
    try:
        names, maker = st.names, st.xplane_mesh
        made(st)
        size = sum(f.stat().st_size for f in files)
        assert maker.kept()[SQ][0] == size
        counted = st.disk_used()
        assert counted >= size and st.snapshot()["disk_bytes"] == counted
        st.disk_budget, st.cache_budget = 1, 0  # no room
        st._points["aircraft"] = (SQ[0] + 0.5, SQ[1] + 0.5)
        st.evict()
        assert all(f.is_file() for f in files)  # in X-Plane's window, in the pack
        st._points["aircraft"] = (40.5, 2.5)  # far away: X-Plane's window there
        st.evict()
        assert all(f.is_file() for f in files)  # the pack holds it still
        names.want({(40, 2)}, {(40, 2)}, (40.5, 2.5))
        names.take_ground(SQ)
        names.take_away(SQ)
        with names._cond:
            names.done.discard(SQ)
            names.present.discard(SQ)
        assert not holds_square(names.pack_dir, SQ, names.held())
        st._points["aircraft"] = (SQ[0] + 0.5, SQ[1] - 0.5)  # X-Plane's window reaches it
        st.evict()
        assert all(f.is_file() for f in files)
        st._points["aircraft"] = (40.5, 2.5)
        real = Path.unlink

        def held_open(path: Path, missing_ok: bool = False) -> None:
            if path == files[0]:
                raise PermissionError(13, "in use by another process", str(path))
            real(path, missing_ok)

        monkeypatch.setattr(Path, "unlink", held_open)
        st.evict()
        assert all(f.is_file() for f in files)  # X-Plane holds its DSF open: whole
        monkeypatch.setattr(Path, "unlink", real)
        st.evict()
        assert not any(f.exists() for f in files) and SQ not in maker.kept()
        assert st.disk_used() == counted - size
        assert any("1 square of X-Plane's mesh taken off the disk" in line for line in said)
        assert "+47+011" in meshstore.squares_of(mesh)  # its record: the pack kept as it is
        assert not changed_regions([mesh], pack)
        names.want({SQ}, {SQ}, (SQ[0] + 0.5, SQ[1] + 0.5))  # X-Plane back there
        made(st)
        assert all(f.is_file() for f in files) and (pack / dsf_rel_path(*SQ)).is_file()
        assert {e.name for e in st.index.by_tile.get(SQ)} <= named_by(mesh, SQ)
        assert maker.kept()[SQ][0] == size
    finally:
        close(st)
    assert not changed_regions([mesh], pack)


def test_squares_made_before_count_and_go_on_live_s_own_mesh_too(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Back on Live's own mesh, the squares an earlier flight on X-Plane's made count in Live's
    disk space as they did, Live stopped and flying alike, and leave by eviction once out of
    reach, their records kept; the stream's squares read once for the candidates, again for each
    square taken off."""
    from orthostudio.live import control

    mesh = xpsquares.mesh_dir(home)
    files = []
    for sq in (SQ, BESIDE):
        files += [put(mesh, sq, b"x" * 1000), put(xpsquares.overlays_of(mesh), sq, b"y" * 500)]
        (mesh / "terrain-lists").mkdir(parents=True, exist_ok=True)
        files.append(mesh / "terrain-lists" / f"{sq[0]:+03d}{sq[1]:+04d}.txt")
        files[-1].write_bytes(b"a\n")
    names = {"+47+011": {"mesh": "1 2 3"}, "+46+011": {"mesh": "1 2 3"}}
    meshstore.write_marker(mesh, {"global_scenery": "X", "squares": names})
    live_region(home, BESIDE, SEA)
    pack = tmp_path / "pack"
    session.prepare(session.Options(xplane=make_xplane(tmp_path), pack=pack, no_plugin=True), quiet)
    stopped = control._textures_bytes(pack)
    said: list[str] = []
    st = Streamer(
        pack,
        ChunkCache(tmp_path / "cache.sqlite"),
        FakeDownloader,
        log=said.append,
        region_lists=lists_dir(live_root()),
    )
    try:
        assert not st.on_xplane_mesh
        assert st.disk_used() == stopped == 2 * 1502
        st.disk_budget, st.cache_budget = 1, 0  # no room
        st._points["aircraft"] = (40.5, 2.5)  # far from both
        asked, held = [], st.names.held
        monkeypatch.setattr(st.names, "held", lambda: asked.append(1) or held())
        st.evict()
        assert not any(f.exists() for f in files) and st.disk_used() == 0
        assert len(asked) == 1 + 2
        assert any("2 squares of X-Plane's mesh taken off the disk" in line for line in said)
        assert meshstore.squares_of(mesh) == names
    finally:
        close(st)
    assert control._textures_bytes(pack) == 0


def test_deleting_the_textures_deletes_the_squares_made_but_those_the_pack_holds(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deleting Live's built textures takes the squares made off the disk too, counted with them
    Live stopped; not those the pack holds, which X-Plane reads at its next start."""
    from orthostudio.live import control

    mesh = xpsquares.mesh_dir(home)
    pack = tmp_path / "pack"
    for sq in (SQ, BESIDE):
        put(mesh, sq, b"x" * 1000)
        put(xpsquares.overlays_of(mesh), sq, b"y" * 500)
        (mesh / "terrain-lists").mkdir(parents=True, exist_ok=True)
        (mesh / "terrain-lists" / f"{sq[0]:+03d}{sq[1]:+04d}.txt").write_bytes(b"a\n")
    names = {"+47+011": {"mesh": "1 2 3"}, "+46+011": {"mesh": "1 2 3"}}
    meshstore.write_marker(mesh, {"global_scenery": "X", "squares": names})
    put(pack, SQ)  # the pack holds +47+011
    assert xpsquares.disk_bytes(home) == 2 * 1502
    assert control._textures_bytes(pack) == 2 * 1502  # no texture built
    session.forget_textures(pack, quiet)
    assert (mesh / dsf_rel_path(*SQ)).is_file() and not (mesh / dsf_rel_path(*BESIDE)).exists()
    assert not (xpsquares.overlays_of(mesh) / dsf_rel_path(*BESIDE)).exists()
    assert meshstore.squares_of(mesh) == names  # their records: the pack not set up again
    assert xpsquares.disk_bytes(home) == 1502


# --------------------------------------------------------------------------- the overlays


def test_one_overlay_a_square_x_plane_s_mesh_s_first(tmp_path: Path, home: Path) -> None:
    """The roads, forests and buildings of a square of X-Plane's mesh are its own, cut as it is
    made, not Live's downloaded ones of the same square; Live's where X-Plane's mesh has none; and
    X-Plane's left out where Live streams onto its own mesh."""
    xp = make_xplane(tmp_path)
    mesh, eur = xpsquares.mesh_dir(home), meshstore.mesh_dir(home, "eur")
    mine = put(xpsquares.overlays_of(mesh), SQ, b"X-Plane's, cut here")
    store = regions_dir(home) / meshstore.OVERLAYS
    put(store, SQ, b"Live's, downloaded")
    only_live = put(store, SEA, b"Live's")
    folders = overlays.overlay_folders(xp, [mesh, eur], home)
    assert folders[:2] == [xpsquares.overlays_of(mesh), store]
    assert overlays.overlay_source(SQ, folders) == mine
    assert overlays.overlay_source(SEA, folders) == only_live
    assert overlays.overlay_folders(xp, [eur], home)[0] == store
    pack = tmp_path / "pack"
    put(pack, SQ)
    put(pack, SEA)
    out = tmp_path / "overlay pack"
    assert overlays.build(xp, pack, out, [mesh, eur], home, {}, log=quiet) == 2
    placed = {p.name: p.read_bytes() for p in (out / "Earth nav data").rglob("*.dsf")}
    assert placed == {"+47+011.dsf": b"X-Plane's, cut here", "+45+011.dsf": b"Live's"}


def test_a_held_start_makes_its_squares_on_more_cores(monkeypatch: pytest.MonkeyPatch) -> None:
    """At a start X-Plane is held for, every core but two make squares, six at most, one for
    each 3 GB of memory, MAKERS at least."""
    from orthostudio.live import machine

    for cores, ram, expected in ((8, 16.0, 5), (14, 48.0, 6), (4, 8.0, 2), (8, 6.0, 2)):
        monkeypatch.setattr(machine, "machine", lambda c=cores, r=ram: (c, r))
        assert xpsquares.start_makers() == expected


def test_a_square_s_bytes_are_read_once_until_its_list_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The disk the squares take, asked every few seconds while a start makes them, reads each
    square's files and masks once, again only once its terrain list changed."""
    mesh = tmp_path / "mesh"
    (mesh / meshstore.TERRAIN_LISTS).mkdir(parents=True)
    listed = mesh / meshstore.TERRAIN_LISTS / "+46+002.txt"
    listed.write_text("")
    read: list = []
    monkeypatch.setattr(xpsquares, "_SIZES", {})
    monkeypatch.setattr(xpsquares, "_size", lambda m, sq: read.append(sq) or 100)
    assert xpsquares.on_disk(mesh)[(46, 2)][0] == 100
    assert xpsquares.on_disk(mesh)[(46, 2)][0] == 100
    assert len(read) == 1
    later = time.time() + 5
    os.utime(listed, (later, later))  # made again, or used
    xpsquares.on_disk(mesh)
    assert len(read) == 2


def test_a_start_counts_a_square_s_ground_until_its_textures_are_planned(tmp_path: Path) -> None:
    """A square of X-Plane's mesh counts as preparing its ground until its textures are known:
    made, its terrain list read and a plan begun after that done; never until its files are."""
    plans = {"done": 3}
    maker = xpsquares.Maker(
        tmp_path / "mesh",
        0,
        lambda square: 0 if square != (10, 10) else None,
        lambda square: None,
        lambda text: None,
        plans=lambda: (5, plans["done"]),
    )
    maker.scenery = tmp_path  # X-Plane's own there
    here, east, north, other = (46, 2), (46, 3), (47, 2), (10, 10)
    maker.made = {here, east, north}
    maker.unjoined = {east}
    maker.just_made = {north: 4}  # planned once a plan begun after 4 is done
    assert maker.grounds_left([here, east, north, (48, 2), other]) == 3
    plans["done"] = 5
    assert maker.grounds_left([here, east, north, (48, 2), other]) == 2  # north known now


def test_a_square_waits_for_its_turn(tmp_path: Path) -> None:
    """A square waits for its turn when ``at_once`` squares are already in progress."""
    limit = [xpsquares.MAKERS]
    maker = xpsquares.Maker(
        tmp_path / "mesh",
        0,
        lambda square: 0,
        lambda square: None,
        lambda text: None,
        plans=lambda: (0, 0),
        at_once=lambda square: limit[0],
    )
    maker.scenery = tmp_path
    maker.making = {(40, i): Future() for i in range(xpsquares.MAKERS)}
    maker._submit = lambda square: Future()
    for allowed, why in ((2, "waiting for its turn"), (3, "being made from X-Plane's")):
        limit[0] = allowed
        with pytest.raises(live_names.SquareWaitError) as caught:
            maker.come((41, 0))
        assert caught.value.why == f"its ground {why}"


def test_the_squares_made_at_once_in_flight_at_a_start_and_at_a_jump(
    tmp_path: Path, home: Path
) -> None:
    """Check how many squares may be in progress in flight, at a start and at a jump."""
    choose(home)
    pack = tmp_path / "pack"
    session.prepare(
        session.Options(xplane=xplane_with(tmp_path, {}), pack=pack, no_plugin=True), log=quiet
    )
    st = stream(pack, tmp_path, [])
    try:
        maker, near, far = st.xplane_mesh, (46, 2), (44, 2)
        assert maker.at_once(near) == maker.at_once(far) == xpsquares.MAKERS
        st.starting = True
        assert maker.at_once(near) == maker.at_once(far) == math.inf
        st.jumping, st._points["start"] = True, (46.5, 2.5)
        assert maker.at_once(near) == math.inf and maker.at_once(far) == 0
        # a square still being made after a minute holds X-Plane at a jump too
        st.names.failing[near] = [time.monotonic() - 100, 0.0, 0, "its ground being made"]
        assert near in st.names.waiting(st.start_window(), patient=True)
        assert st.squares_left((46.5, 2.5)) == len(st.start_window())
        st.masks_until = 1234.5
        st.arrived()
        assert maker.at_once(near) == maker.at_once(far) == xpsquares.MAKERS
        assert maker.wait_until() == 1234.5  # the squares further out still wait for their masks
    finally:
        close(st)


def test_the_top_of_descent_is_made_early_only_when_live_is_at_rest(
    tmp_path: Path, home: Path
) -> None:
    """In cruise on the plan, the squares of a jump to the top of descent are made one at a time,
    once Live has finished everything else and X-Plane loads nothing. Those made are kept."""
    choose(home)
    pack = tmp_path / "pack"
    session.prepare(
        session.Options(xplane=xplane_with(tmp_path, {}), pack=pack, no_plugin=True), log=quiet
    )
    st = stream(pack, tmp_path, [])
    cruise = Fix(46.5, 2.5, gs_ms=230.0, trk_deg=0.0)
    off_route = Fix(46.5, 2.8, gs_ms=230.0, trk_deg=0.0)  # 23 km beside it
    descent = squares_round([(55.5 - 18.52 / 111.32, 2.5)], 0, lag=0)

    def early(fix: Fix = cruise) -> set:
        st.plan(fix, x_plane_there=False)
        near = squares_round([(fix.lat, fix.lon)], live_names.RING)
        assert near <= st.names.target and descent <= st.names.keep
        assert len(st.names.target - near) <= 1 and st.names.target - near <= descent
        return st.names.target - near

    try:
        st.plan(cruise, x_plane_there=False)
        assert not st.names.keep & descent  # no plan yet
        st.flight_plan = FlightPlan(
            "A-B", [(45.0, 2.5), (55.5, 2.5), (57.0, 2.5)], "1", ["A", "TOD", "B"]
        )
        st.jump_can = {"ok": True, "why": None}
        assert not early()  # the squares round the aircraft come first
        st.names.done |= squares_round([(46.5, 2.5), (46.5, 2.8)], live_names.RING)
        first = early()
        assert first and early() == first
        assert all(map(st.xplane_mesh.early, descent)) and not st.xplane_mesh.early((46, 2))
        st.names.failing[next(iter(first))] = [0.0, 0.0, 1, "the disk is full"]
        second = early()
        assert second and second != first  # the failed one is tried again after the others
        st.names.done |= descent - first
        assert early() == first

        assert not early(off_route)
        st.jump_can = {"ok": False, "why": "low"}
        assert not early()
        st.jump_can = {"ok": True, "why": None}
        st.jump = {"state": "holding"}
        assert not early()
        st.jump = {}
        st.load_until = time.monotonic() + 60  # X-Plane has just loaded scenery
        assert not early()
        st.load_until, st._load_since = 0.0, time.monotonic() - 600  # it is still loading
        assert not early()
        st._load_since = None
        st.in_flight["far.dds"] = (50.0, 1)  # a texture is being built, even one not needed yet
        assert not early()
        st.in_flight.clear()
        assert early() == first
        st.names.done |= descent
        assert not early()

        st.standby = PAUSED
        st._want((cruise.lat, cruise.lon))
        assert not st.names.target and not st.names.keep & descent
        st.standby = None
        st.plan(Fix(46.5, 2.5, gs_ms=230.0, trk_deg=180.0), x_plane_there=False)
        assert not st.names.keep & descent  # flown the other way, so the plan is another flight's
    finally:
        close(st)
