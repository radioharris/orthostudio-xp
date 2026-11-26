# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Live's mesh by square in flight (orthostudio.live.meshfetch, names, region, streamer): a
square downloaded as X-Plane comes, put into the pack by one additive rule, its DSF last; the
start's one count; the reason of the one notice; nothing fetched where another ground wins. A
stand-in for the host, no network (``live_helpers.MeshHost``)."""

from __future__ import annotations

import functools
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from live_helpers import (
    EAST,
    EDGE,
    LAND_W,
    MESH_URL,
    MESH_WORLD,
    SEA_E,
    WEST,
    FakeDownloader,
    MeshHost,
    make_source,
    make_xplane,
    mesh_files,
    put,
)
from orthostudio.live import meshstore, session
from orthostudio.live.aoregions import lists_dir
from orthostudio.live.cache import ChunkCache
from orthostudio.live.filesystem import folder_link
from orthostudio.live.geo import dsf_rel_path, tile_name
from orthostudio.live.meshfetch import MeshFetcher
from orthostudio.live.names import GIVE_UP_S, LINKED, mask_name
from orthostudio.live.pack import live_root
from orthostudio.live.region import pack_to_redo, set_water, setup_region
from orthostudio.live.streamer import Fix, Streamer, notice_text
from orthostudio.live.waterphoto import water_name

W, E = tile_name(*WEST), tile_name(*EAST)


def quiet(_: str) -> None:
    pass


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    return live_root()


def world(host: MeshHost, **files) -> None:
    """The two squares' files on the host, each as ``mesh_files`` makes them."""
    host.world({W: mesh_files(WEST, **files), E: mesh_files(EAST, **files)})


class Stream:
    """A stream over the pack set up from ``sources`` (Live's region ``eur`` last), its fetcher
    and its squares driven by the test, one step at a time, no thread."""

    def __init__(
        self,
        root: Path,
        tmp: Path,
        host: MeshHost,
        kinds=("mesh",),
        rivers: bool = False,
        before=(),
        covered=(),
        overlay_of=None,
    ):
        self.root, self.host, self.said = root, host, []
        self.client = host.client()
        top = meshstore.read_host(root, self.client, MESH_URL)
        self.folder = meshstore.mesh_dir(root, "eur")
        self.pack = tmp / "pack"
        setup_region([*before, self.folder], self.pack, log=quiet)
        set_water(self.pack, rivers, log=quiet)
        factory = functools.partial(
            MeshFetcher,
            root,
            top,
            {"eur": self.folder},
            self.client,
            MESH_URL,
            kinds,
            log=self.said.append,
        )
        self.s = Streamer(
            self.pack,
            ChunkCache(tmp / "c.sqlite"),
            FakeDownloader,
            log=self.said.append,
            mesh_fetcher=factory,
            region_lists=lists_dir(root),
            covered=covered,
        )
        if overlay_of is not None:
            self.s.overlay_of = overlay_of
        self.fetcher = self.s.fetcher
        self.names = self.s.names

    def fetch(self, square) -> None:
        self.fetcher._one(square)

    def make(self, *squares) -> None:
        """The squares made as the names thread makes them, those that came again too."""
        self.names._make_batch(list(squares))

    def dsf(self, square) -> Path:
        return self.pack / dsf_rel_path(*square)

    def ter(self, name: str) -> Path:
        return self.pack / "terrain" / name

    def close(self) -> None:
        self.s.cache.close()
        self.client.close()


@pytest.fixture
def host() -> MeshHost:
    h = MeshHost()
    world(h)
    return h


def test_a_start_with_no_region_downloads_its_squares_and_waits_for_them(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """No region on the disk: the start's window wanted (two squares round it, then the route),
    each square downloaded whole, its files made, its DSF last; the start counts the squares whose
    DSF is not in the pack yet, a minute from the start at most, said once."""
    st = Stream(home, tmp_path, host)
    try:
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        assert st.fetcher.target[0] == WEST  # nearest first
        assert EAST in st.fetcher.target and (47, 7) in st.fetcher.target  # two squares round
        t0 = time.time()
        window = st.s.squares_left((45.5, 5.5), since=t0, now=t0)
        st.names.done.update(st.names.target)  # its files made: only the mesh left to wait for
        # its region's list not read yet: every square of it in the window may come
        assert 2 < st.s.squares_left((45.5, 5.5), since=t0, now=t0) <= window
        st.fetcher.due(WEST, read=True)  # the fetcher's first look reads it
        assert st.s.squares_left((45.5, 5.5), since=t0, now=t0) == 2  # WEST, EAST
        st.fetch(WEST)
        assert (st.folder / dsf_rel_path(*WEST)).exists() and not st.dsf(WEST).exists()
        assert WEST not in st.names.done  # come: among those to make again
        st.make(WEST)
        assert st.dsf(WEST).read_bytes() == b"XPLNEDSF"  # last, once every file it names is there
        assert st.ter(f"{LAND_W}.ter").exists() and st.ter(f"{EDGE}.ter").exists()
        assert (st.pack / "textures" / "water_transition.png").exists()
        assert st.s.squares_left((45.5, 5.5), since=t0, now=t0) == 1  # EAST still coming
        assert st.s.squares_left((45.5, 5.5), since=t0, now=t0 + GIVE_UP_S) == 0  # given up
        assert st.s.squares_left((45.5, 5.5), since=t0, now=t0 + GIVE_UP_S + 1) == 0
        gave_up = [line for line in st.said if "goes on with its own ground" in line]
        assert len(gave_up) == 1  # said once
        assert all(a.startswith("OrthoStudio-XP-Live/") for a in host.agents)
    finally:
        st.close()


def test_a_late_square_beside_a_prepared_one_only_adds(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """WEST made before EAST came: EAST's arrival makes EAST only; the texture on their edge gets
    the terrain file EAST's DSF names that WEST's did not, nothing of WEST's written again."""
    st = Stream(home, tmp_path, host)
    try:
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        st.fetch(WEST)
        st.make(WEST, EAST)  # EAST not come yet: nothing of it, no DSF
        assert st.dsf(WEST).exists() and not st.dsf(EAST).exists()
        assert not st.ter(f"{EDGE}_water_overlay.ter").exists()  # only EAST names it
        before = {p.name: p.stat().st_mtime_ns for p in (st.pack / "terrain").iterdir()}
        before_dsf = os.stat(st.dsf(WEST)).st_mtime_ns
        st.fetch(EAST)
        assert EAST not in st.names.done and WEST in st.names.done  # the neighbour not remade
        st.make(EAST)
        assert st.ter(f"{EDGE}_water_overlay.ter").exists()  # the shared texture's missing file
        assert st.ter(f"{SEA_E}_sea_overlay.ter").exists() and st.dsf(EAST).exists()
        for name, stamp in before.items():  # never written again
            assert (st.pack / "terrain" / name).stat().st_mtime_ns == stamp
        assert os.stat(st.dsf(WEST)).st_mtime_ns == before_dsf
    finally:
        st.close()


def test_files_coming_while_their_square_is_made_make_it_again(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """An arrival while its square is being made: the square is made once more, never left done
    without what came (its DSF)."""
    st = Stream(home, tmp_path, host)
    try:
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        made = st.names.make

        def make_while_it_comes(square):
            out = made(square)
            if square == WEST and not st.dsf(WEST).exists():
                st.fetch(WEST)  # its mesh comes as its files were being made
            return out

        st.names.make = make_while_it_comes
        st.make(WEST)
        assert WEST not in st.names.done and WEST in st.names.again
        st.make(WEST)
        assert WEST in st.names.done and st.dsf(WEST).exists()
    finally:
        st.close()


def test_soft_banks_wait_for_the_river_masks(tmp_path: Path, home: Path, host: MeshHost) -> None:
    """With soft banks, a square's rivers' terrain files and its DSF only once its river masks are
    on the disk; its other files meanwhile. A square whose list has no river file waits for none."""
    rivers = f"eur/{MESH_WORLD}/squares/rivers/{W}.zip"
    kept = host.files.pop(rivers)
    st = Stream(home, tmp_path, host, kinds=("mesh", "rivers"), rivers=True)
    try:
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        st.fetch(WEST)  # its mesh came, its river masks did not (404)
        assert "HTTP 404" in st.fetcher.why(WEST)
        assert st.fetcher.rivers_coming(WEST)
        st.make(WEST)
        assert st.ter(f"{LAND_W}.ter").exists()
        assert not st.ter(f"{LAND_W}_water_overlay.ter").exists() and not st.dsf(WEST).exists()
        host.files[rivers] = kept
        st.fetcher.failing[WEST][0] = 0.0  # its next try now
        st.fetch(WEST)
        assert not st.fetcher.rivers_coming(WEST) and WEST not in st.names.done
        st.make(WEST)
        water = st.ter(f"{LAND_W}_water_overlay.ter").read_text()
        assert water_name(f"{LAND_W}.dds") in water  # faded at its banks: its water photo
        assert (st.pack / "textures" / mask_name(f"{LAND_W}.dds")).exists()
        assert st.dsf(WEST).exists()
    finally:
        st.close()
    host2 = MeshHost()
    host2.world({W: mesh_files(WEST, rivers=False), E: mesh_files(EAST)})
    st = Stream(home, tmp_path / "again", host2, kinds=("mesh", "rivers"), rivers=True)
    try:
        st.fetch(WEST)
        assert not st.fetcher.rivers_coming(WEST)  # none listed: none to wait for
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        st.make(WEST)
        assert st.dsf(WEST).exists()
    finally:
        st.close()


def test_overlays_and_soft_banks_turned_on_later_come_alone(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """A square downloaded with its mesh alone, then the overlays and soft banks chosen: only its
    overlay and its river masks come, its overlay going into Live's overlay pack with its ground;
    a square with no overlay file asks for none."""
    st = Stream(home, tmp_path, host)
    st.fetch(WEST)
    st.close()
    overlays = tmp_path / "overlays"
    store = meshstore.regions_dir(home) / meshstore.OVERLAYS

    def overlay_of(square):
        src = store / dsf_rel_path(*square)
        return (src, overlays / dsf_rel_path(*square)) if src.is_file() else None

    host.asked.clear()
    st = Stream(
        home,
        tmp_path / "later",
        host,
        kinds=("mesh", "overlay", "rivers"),
        rivers=True,
        overlay_of=overlay_of,
    )
    try:
        assert st.fetcher.due(WEST, read=True) == ["overlay", "rivers"]
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        st.fetch(WEST)
        assert sorted(p.rsplit("/", 2)[-2] for p in host.zips()) == ["overlay-squares", "rivers"]
        st.make(WEST)
        assert (overlays / dsf_rel_path(*WEST)).read_bytes() == b"roads " + W.encode()
        assert st.dsf(WEST).exists()
    finally:
        st.close()
    none = MeshHost()
    none.world({W: mesh_files(WEST, overlay=False), E: mesh_files(EAST)})
    st = Stream(home, tmp_path / "none", none, kinds=("mesh", "overlay"), overlay_of=overlay_of)
    try:
        st.fetch(EAST)
        none.asked.clear()
        st.fetch(WEST)  # its mesh there already from the first stream: nothing more listed
        assert none.zips() == [] and st.fetcher.due(WEST) == []
    finally:
        st.close()


@pytest.mark.parametrize(
    ("spoil", "why"),
    [
        (lambda h: setattr(h, "down", True), "could not be reached"),
        (lambda h: h.files.pop(f"eur/{MESH_WORLD}/squares/{W}.zip"), "HTTP 404"),
        (
            lambda h: h.files.update(
                {
                    f"eur/{MESH_WORLD}/squares/{W}.zip": h.files[
                        f"eur/{MESH_WORLD}/squares/{W}.zip"
                    ][:50]
                }
            ),
            "damaged",
        ),
        (
            lambda h: h.files.update(
                {
                    f"eur/{MESH_WORLD}/squares/{W}.zip": h.files[
                        f"eur/{MESH_WORLD}/squares/{W}.zip"
                    ][:-1]
                    + b"x"
                }
            ),
            "damaged",
        ),
        (lambda h: setattr(meshstore, "SPARE_BYTES", 10**18), "disk is full"),
    ],
    ids=["host down", "404", "cut short", "another fingerprint", "disk full"],
)
def test_a_square_that_does_not_come_says_why_and_comes_on_a_later_try(
    tmp_path: Path, home: Path, host: MeshHost, monkeypatch, spoil, why
) -> None:
    """Its reason in the one notice while X-Plane shows its own ground there, tried again 10 s
    later, doubled; the start given up on it a minute after it began; the try that succeeds puts
    it in the pack as any other, the notice gone."""
    monkeypatch.setattr(meshstore, "SPARE_BYTES", meshstore.SPARE_BYTES)
    st = Stream(home, tmp_path, host)
    good = dict(host.files)
    try:
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        t0 = time.time()
        spoil(host)
        st.fetch(WEST)
        assert why in st.fetcher.why(WEST)
        assert st.fetcher.failing[WEST][0] - time.monotonic() > 9  # 10 s later
        notice = st.s.notice_at(45.5, 5.5)
        assert why in notice["why"] and why in notice_text(notice)
        assert st.s.notice_at(45.5, 5.6) is notice  # the same reason: the same notice
        assert not (st.folder / dsf_rel_path(*WEST)).exists()
        st.names.done.update(st.names.target)
        assert st.s.squares_left((45.5, 5.5), since=t0, now=t0 + GIVE_UP_S) == 0
        host.files.update(good)
        host.down = False
        monkeypatch.undo()
        monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
        st.fetcher.failing[WEST][0] = 0.0
        st.fetch(WEST)
        assert WEST not in st.fetcher.failing and st.s.notice_at(45.5, 5.5) is None
        st.make(WEST)
        assert st.dsf(WEST).exists()
    finally:
        st.close()


def test_the_open_sea_has_no_notice_nor_download(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    st = Stream(home, tmp_path, host)
    try:
        assert st.s.notice_at(40.0, -40.0) is None and st.s.notice_at(None, None) is None
        assert not st.fetcher.offers((40, -40)) and st.fetcher.due((40, -40), read=True) == []
    finally:
        st.close()


def test_nothing_is_fetched_where_another_ground_wins(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """The pilot's own tile, another region (AutoOrtho's, another tool's mesh: Live's own come
    after every other), a square put in front of Live: nothing downloaded there, nothing of
    Live's laid there, the start waiting for none of them."""
    theirs = make_source(tmp_path / "ao", tile=WEST, textures=(LAND_W,))
    st = Stream(home, tmp_path, host, before=[theirs], covered=[EAST])
    try:
        assert not st.fetcher.offers(WEST) and not st.fetcher.offers(EAST)
        assert st.fetcher.due(WEST, read=True) == [] and st.fetcher.due(EAST, read=True) == []
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        st.fetch(WEST)
        st.fetch(EAST)
        assert host.zips() == []
        t0 = time.time()
        st.names.done.update(st.names.target)
        assert st.s.squares_left((45.5, 5.5), since=t0, now=t0) == 0
        st.make(WEST)
        assert st.dsf(WEST).read_bytes() == (theirs / dsf_rel_path(*WEST)).read_bytes()
        assert not st.dsf(EAST).exists()  # the pilot's own tile gives it
    finally:
        st.close()


def test_a_dsf_is_never_written_through_another_mesh_s_folder(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """The pack's 10-degree folder a link to another mesh's (a start that could not make it a
    real one): the square's DSF is not put in, its reason in the notice; nothing written there."""
    other = tmp_path / "other" / "Earth nav data" / "+40+000"
    other.mkdir(parents=True)
    st = Stream(home, tmp_path, host)
    try:
        tens = st.pack / "Earth nav data" / "+40+000"
        if tens.exists():
            tens.rmdir()
        folder_link(other, tens)
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        st.fetch(WEST)
        st.make(WEST)
        assert list(other.iterdir()) == []
        assert LINKED in st.names.failing[WEST][3]
        assert LINKED in st.s.notice_at(45.5, 5.5)["why"]
    finally:
        st.close()


def test_a_start_keeps_real_folders_where_lives_mesh_may_come(tmp_path: Path, monkeypatch) -> None:
    """From another disk a region's 10-degree folder is linked whole only where Live's own mesh
    (its map) brings no square it lacks; else a real folder, the region's files linked one by one,
    where a square of Live's may go in flight. Live's own regions never placed by a set-up."""
    from tests.test_live_regions import _another_disk

    from orthostudio.live import filesystem

    theirs = make_source(tmp_path / "ao", tile=(46, 2))  # +40+000: Live's map has squares it lacks
    put(theirs, (10, 10))  # +10+010, a whole block of Live's map but one square: kept real too
    ours = tmp_path / "live" / "regions" / "z_osxp_eur"
    put(ours, WEST)
    (ours / "terrain-lists").mkdir()
    _another_disk(monkeypatch, (theirs,))
    pack = tmp_path / "pack"
    setup_region([theirs, ours], pack, log=quiet)
    nav = pack / "Earth nav data"
    assert not filesystem.is_folder_link(nav / "+40+000")
    assert (nav / "+40+000" / "+46+002.dsf").exists()
    assert not (nav / dsf_rel_path(*WEST).split("/", 1)[1]).exists()  # Live's: by its square
    sea = make_source(tmp_path / "sea", tile=(-60, -40))  # the open sea: Live's map has none
    _another_disk(monkeypatch, (theirs, sea))
    setup_region([sea, theirs, ours], tmp_path / "pack2", log=quiet)
    assert filesystem.is_folder_link(tmp_path / "pack2" / "Earth nav data" / "-60-040")


def test_squares_added_merge_in_and_a_square_replaced_sets_the_pack_up_again(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """Live's region judged by its marker, never its folders' times: squares come (a flight
    before), the pack merged into at the next start; a square put in place again at a start sets
    it up again; the region gone too."""
    st = Stream(home, tmp_path, host)
    st.fetch(WEST)
    st.close()
    sources = [st.folder]
    assert not pack_to_redo(sources, st.pack)  # squares only added
    said: list[str] = []
    setup_region(sources, st.pack, log=said.append)
    assert not any("setting up" in line for line in said)
    with host.client() as c:
        top = meshstore.read_host(home, c, MESH_URL)
        listed = meshstore.region_list(home, top, "eur", c, MESH_URL)
        meshstore.fetch(home, top, "eur", E, listed[E], ["mesh"], c, MESH_URL)
    assert not pack_to_redo(sources, st.pack)
    host.world(
        {W: mesh_files(WEST, dsf=b"newer"), E: mesh_files(EAST)},
        world="2026-12-20",
        since={(E, "mesh"): MESH_WORLD},
    )
    with host.client() as c:
        top = meshstore.read_host(home, c, MESH_URL)
        listed = meshstore.region_list(home, top, "eur", c, MESH_URL)
        meshstore.fetch(home, top, "eur", W, listed[W], ["mesh"], c, MESH_URL)
        assert not pack_to_redo(sources, st.pack)  # kept for the next start: nothing changed
    meshstore.settle(home, log=quiet)  # that start, X-Plane not running
    assert pack_to_redo(sources, st.pack)
    setup_region(sources, st.pack, log=said.append)
    assert any("changed since the pack was set up" in line for line in said)
    assert not pack_to_redo(sources, st.pack)
    assert pack_to_redo([], st.pack)  # the region gone: set up again


def test_a_released_region_is_turned_into_squares_once_and_not_downloaded_again(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """A region a released Live installed from zips of 28 squares (the 11-18 world): read by
    square at the next start with X-Plane not running, then current: nothing downloaded; before
    that, nothing comes into it."""
    folder = meshstore.mesh_dir(home, "eur")
    put(folder, WEST)
    (folder / "terrain-lists").mkdir()
    (folder / "terrain-lists" / "z_osxp_eur_+40+000.txt").write_text(f"{LAND_W}.ter\n{EDGE}.ter\n")
    (folder / meshstore.MARKER).write_text(
        json.dumps({"id": "eur", "zips": {f"eur/{MESH_WORLD}/zips/z_osxp_eur_+40+000.zip": "s"}})
    )
    with host.client() as c:
        top = meshstore.read_host(home, c, MESH_URL)
        listed = meshstore.region_list(home, top, "eur", c, MESH_URL)
        with pytest.raises(meshstore.HostError, match="next start"):
            meshstore.fetch(home, top, "eur", W, listed[W], ["mesh"], c, MESH_URL)
    meshstore.settle(home, log=quiet)
    assert meshstore.squares_of(folder) == {W: {"mesh": MESH_WORLD}}
    st = Stream(home, tmp_path, host)
    try:
        host.asked.clear()
        assert st.fetcher.due(WEST, read=True) == []
        st.fetch(WEST)
        assert host.zips() == []
    finally:
        st.close()


def test_a_region_of_an_older_world_is_replaced_with_x_plane_closed(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """A square of an older world on the disk: its new file kept in flight, X-Plane reading the
    one there; put in place only at a start with X-Plane not running (session.prepare)."""
    st = Stream(home, tmp_path, host)
    st.fetch(WEST)
    st.close()
    host.world({W: mesh_files(WEST, dsf=b"newer"), E: mesh_files(EAST)}, world="2026-12-20")
    st = Stream(home, tmp_path / "b", host)
    try:
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        st.fetch(WEST)
        assert (st.folder / dsf_rel_path(*WEST)).read_bytes() == b"XPLNEDSF"
        assert meshstore.waiting(home, "eur") == 1 and WEST not in st.fetcher.failing
        assert st.fetcher.due(WEST) == []  # kept: not asked again
    finally:
        st.close()
    meshstore.settle(home, log=quiet)
    assert (meshstore.mesh_dir(home, "eur") / dsf_rel_path(*WEST)).read_bytes() == b"newer"


def test_a_live_older_than_the_host_asks_downloads_nothing(
    tmp_path: Path, home: Path, monkeypatch
) -> None:
    """``min_live`` above this Live: said plainly, no mesh downloaded, what is on the disk flies;
    the host's regions not taken as sources."""
    from orthostudio.live import osxpregions
    from orthostudio.live.scenery import osxp_sources

    h = MeshHost()
    h.world({W: mesh_files(WEST)}, min_live="99.0.0")
    monkeypatch.setattr(osxpregions, "shipped_host", lambda: (MESH_URL, "token"))
    monkeypatch.setattr(meshstore, "client", lambda token="": h.client())
    said: list[str] = []
    top, why = session.mesh_host(said.append)
    assert top is None and why == meshstore.TOO_OLD and said == [meshstore.TOO_OLD]
    assert osxp_sources(home) == []
    h.world({W: mesh_files(WEST)})
    top, why = session.mesh_host(said.append)
    assert top is not None and why == ""
    assert osxp_sources(home) == [meshstore.mesh_dir(home, "eur")]
    h.down = True
    top, _ = session.mesh_host(said.append)  # the copy kept stands in
    assert top is not None


def test_the_overlay_of_a_square_in_flight_follows_the_start_s_rule(
    tmp_path: Path, home: Path
) -> None:
    """Placed in Live's overlay pack with the square's ground, by the rule of a start: never where
    the pilot's own tile gives the ground, nor with the overlays switched off, nor where Live's
    store has none."""
    store = meshstore.regions_dir(home) / meshstore.OVERLAYS
    put(store, WEST, b"roads")
    xp = make_xplane(tmp_path)
    prepared = SimpleNamespace(xplane=xp, covered={EAST: "theirs"})
    of = session._overlay_of(prepared, session.Options(overlays="auto"))
    assert of(WEST) == (store / dsf_rel_path(*WEST), session.overlay_dir() / dsf_rel_path(*WEST))
    put(store, EAST, b"roads")
    assert of(EAST) is None  # the pilot's own tile
    assert of((50, 8)) is None  # none in the store
    assert session._overlay_of(prepared, session.Options(overlays="off"))(WEST) is None


def test_a_released_region_not_read_by_square_yet_flies_as_it_is(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """A start with X-Plane running cannot read a released Live's region by square: its squares
    fly as the pack has them, nothing asked for them, no notice, the start waiting for none."""
    folder = meshstore.mesh_dir(home, "eur")
    put(folder, WEST)
    (folder / "terrain-lists").mkdir()
    (folder / "terrain-lists" / "z_osxp_eur_+40+000.txt").write_text(f"{LAND_W}.ter\n")
    (folder / meshstore.MARKER).write_text(json.dumps({"id": "eur", "zips": {}}))
    st = Stream(home, tmp_path, host)
    try:
        assert not st.fetcher.offers(WEST) and st.fetcher.due(WEST, read=True) == []
        st.fetch(WEST)
        assert host.zips() == [] and st.s.notice_at(45.5, 5.5) is None
    finally:
        st.close()


def test_soft_banks_chosen_later_put_lives_squares_in_again_with_their_masks(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """Squares flown with even rivers and lakes, then soft banks chosen: at the next start with
    X-Plane not running their terrain files and their DSFs leave the pack (a rewrite, never under
    X-Plane), and each comes back once its river masks are on the disk, never its DSF naming a
    terrain file not there."""
    st = Stream(home, tmp_path, host)
    st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
    st.fetch(WEST)
    st.make(WEST)
    assert st.dsf(WEST).exists()
    st.close()
    said: list[str] = []
    set_water(st.pack, True, log=said.append, xplane_running=lambda: True)
    assert st.dsf(WEST).exists()  # X-Plane may be reading it: at the next start
    set_water(st.pack, True, log=said.append)
    assert not st.dsf(WEST).exists() and not st.ter(f"{LAND_W}.ter").exists()
    st = Stream(home, tmp_path, host, kinds=("mesh", "rivers"), rivers=True)  # that start
    try:
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        assert st.fetcher.rivers_coming(WEST)
        st.make(WEST)
        assert st.ter(f"{LAND_W}.ter").exists() and not st.dsf(WEST).exists()
        st.fetch(WEST)  # its river masks alone
        st.make(WEST)
        assert st.ter(f"{LAND_W}_water_overlay.ter").exists() and st.dsf(WEST).exists()
    finally:
        st.close()
