# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Live on X-Plane's own mesh (orthostudio.live.xpsquares): the setting, the meshes' order, a
square made from X-Plane's DSF as its files go into the pack, kept, made again once X-Plane's
scenery changed, a start with no region of Live's, and one overlay a square. X-Plane a folder of
the test's, its square written as X-Plane writes its own (``test_live_xpmesh.xplane_square``)."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

import pytest

from live_helpers import FakeDownloader, make_xplane, put
from orthostudio.live import meshstore, overlays, scenery, session, xpsquares
from orthostudio.live.aoregions import lists_dir, regions_dir
from orthostudio.live.cache import ChunkCache
from orthostudio.live.control import options_for
from orthostudio.live.geo import dsf_rel_path
from orthostudio.live.names import named_by
from orthostudio.live.pack import live_root
from orthostudio.live.region import changed_regions, owners
from orthostudio.live.settings import LiveSettings, load_settings
from orthostudio.live.streamer import Streamer
from test_live_xpmesh import TILE, xplane_square

SQ = (TILE.lat, TILE.lon)  # +47+011: X-Plane's square of the tests
BESIDE = (46, 11)  # a square X-Plane and Live's region both have
SEA = (45, 11)  # a square of Live's region X-Plane has no DSF of


def quiet(_: str) -> None:
    pass


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Live's folder, Live switched on, X-Plane not running."""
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


def xplane_with(tmp_path: Path, squares: dict) -> Path:
    """An X-Plane folder whose Global Scenery has a DSF on each of ``squares``."""
    xp = make_xplane(tmp_path)
    for sq, data in squares.items():
        put(xp / "Global Scenery" / "X-Plane 12 Global Scenery", sq, data)
    return xp


def live_region(root: Path, *squares) -> Path:
    """Live's own region ``eur`` holding ``squares``, as its download leaves it."""
    eur = meshstore.mesh_dir(root, "eur")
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
    assert LiveSettings().mesh == "live" and session.Options().mesh == "live"
    assert options_for(LiveSettings()).mesh == "live"
    assert options_for(LiveSettings(mesh="xplane")).mesh == "xplane"
    (home.parent / "live.toml").write_text('enabled = true\n[stream]\nmesh = "xplane"\n')
    assert load_settings().mesh == "xplane"
    assert scenery.own_sources(home) == [xpsquares.mesh_dir(home)]  # as saved
    (home.parent / "live.toml").write_text('[stream]\nmesh = "everest"\nprovider = "Arc"\n')
    assert load_settings().mesh == "live" and load_settings().provider == "Arc"
    assert scenery.own_sources(home) == []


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
    assert scenery.base_sources(xp, home, "live") == [eur]
    assert scenery.base_sources(xp, home, "xplane") == [mesh, eur]
    xpsquares.settle(home, xp, quiet, running=False)  # as a start readies it
    sources = scenery.base_sources(xp, home, "xplane")
    held = scenery.live_held(home, tmp_path / "pack", "xplane")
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
    options.mesh = "xplane"
    prepared = session.prepare(options, log=quiet)
    mesh = xpsquares.mesh_dir(home)
    assert prepared.sources == [mesh]
    assert xpsquares.global_scenery_of(mesh) == xp / "Global Scenery" / "X-Plane 12 Global Scenery"


# --------------------------------------------------------------------------- a square made


def test_a_square_is_made_as_its_files_go_in_kept_then_made_again_once_x_plane_changed(
    tmp_path: Path, home: Path, square: bytes
) -> None:
    """X-Plane's square made when Live puts its files into the pack, the square waiting meanwhile
    (a start's too), its textures known once it is; made once, kept for the next flights; made
    again once X-Plane's DSF changed, at a start with X-Plane closed."""
    xp = xplane_with(tmp_path, {SQ: square})
    source = xp / "Global Scenery" / "X-Plane 12 Global Scenery" / dsf_rel_path(*SQ)
    pack = tmp_path / "pack"
    options = session.Options(xplane=xp, pack=pack, no_plugin=True, mesh="xplane")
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
        names._make_batch([SQ])
        assert names.waiting({SQ}) == set() and placed.is_file()
        textures = named_by(mesh, SQ)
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
    xpsquares.settle(home, xp, quiet, running=True)  # X-Plane running: nothing replaced
    assert made_dsf.is_file() and "+47+011" in meshstore.squares_of(mesh)
    lines: list[str] = []
    session.prepare(options, log=lines.append)
    assert any("1 square made again as X-Plane comes" in line for line in lines)
    assert not made_dsf.exists() and not (mesh / "terrain-lists" / "+47+011.txt").exists()
    assert not placed.exists()  # the pack set up again: its DSF of before out
    st = stream(pack, tmp_path, [])
    try:
        st.names._make_batch([SQ])
        st.xplane_mesh.making[SQ].result(timeout=120)
        st.names._make_batch([SQ])
        st.names._make_batch([SQ])
        assert placed.is_file()
        assert meshstore.squares_of(mesh)["+47+011"]["mesh"] == xpsquares.made_from(source)
    finally:
        close(st)


def test_a_square_that_cannot_be_made_is_tried_again_later(tmp_path: Path, home: Path) -> None:
    """X-Plane's DSF unreadable: the square's files fail as any square's whose files could not
    be made, tried again later, the stream going on."""
    xp = xplane_with(tmp_path, {SQ: b"not a DSF"})
    pack = tmp_path / "pack"
    session.prepare(session.Options(xplane=xp, pack=pack, no_plugin=True, mesh="xplane"), log=quiet)
    said: list[str] = []
    st = stream(pack, tmp_path, said)
    try:
        st.names._make_batch([SQ])
        wait([st.xplane_mesh.making[SQ]], timeout=120)
        st.names._make_batch([SQ])
        assert SQ in st.names.failing and SQ not in st.names.done
        assert any("could not all be made" in line for line in said)
        assert "+47+011" not in meshstore.squares_of(xpsquares.mesh_dir(home))
    finally:
        close(st)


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
            def made() -> dict:
                put(mesh, square)
                return {"from": "1 2 3", "seconds": 0.0, "textures": 0, "overlay_error": None}

            return self.threads.submit(made)

        def shutdown(self, wait: bool = True, cancel_futures: bool = False) -> None:
            ended.append(self)
            self.threads.shutdown(wait=wait)

    monkeypatch.setattr(pools, "RenewingPool", Pool)
    meshstore.write_marker(mesh, {"global_scenery": str(tmp_path / "scenery"), "squares": {}})
    said: list[str] = []
    maker = xpsquares.Maker(mesh, 0, lambda square: 0, lambda square: None, said.append)
    for square in (SQ, BESIDE):
        with pytest.raises(SquareWaitError):
            maker.come(square)
        assert len(started) == len(ended) + 1
        wait([maker.making[square]], timeout=30)
        with pytest.raises(SquareWaitError) as waits:  # made: its textures planned next
            maker.come(square)
        assert "planned" in waits.value.why
        assert len(started) == len(ended) and maker._own is None
        maker.come(square)
    assert len(started) == 2
    assert sum("made on this computer" in line for line in said) == 1
    maker.close()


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
