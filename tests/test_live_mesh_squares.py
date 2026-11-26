# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Live's mesh by square in flight (orthostudio.live.meshfetch, names, region, streamer): a
square downloaded as X-Plane comes, put into the pack by one additive rule, its DSF last; the
start's one count; the reason of the one notice; nothing fetched where another ground wins. A
stand-in for the host, no network (``live_helpers.MeshHost``)."""

from __future__ import annotations

import functools
import itertools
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
    ground_of,
    make_source,
    make_xplane,
    mesh_files,
    put,
    set_up,
    to_redo,
)
from orthostudio.live import meshstore, session
from orthostudio.live.aoregions import lists_dir
from orthostudio.live.cache import ChunkCache
from orthostudio.live.filesystem import folder_link
from orthostudio.live.geo import dsf_rel_path, tile_name
from orthostudio.live.meshfetch import MeshFetcher
from orthostudio.live.names import LINKED, mask_name, squares_round
from orthostudio.live.pack import live_root
from orthostudio.live.region import pack_to_redo, set_water
from orthostudio.live.scenery import Meshes
from orthostudio.live.streamer import STALL_S, Fix, StartSquares, Streamer, notice_text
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
    """A stream over the pack set up from Live's region ``eur`` first, then the regions ``after``
    (``scenery.base_sources``), the squares ``front`` put in front of Live, its fetcher and its
    squares driven by the test, one step at a time, no thread. The host's lists read as a start
    reads them (``session.mesh_host``), unless ``lists`` is False; the pack set up as a start
    with X-Plane running sets it up where ``xplane_open``."""

    def __init__(
        self,
        root: Path,
        tmp: Path,
        host: MeshHost,
        kinds=("mesh",),
        rivers: bool = False,
        after=(),
        covered=(),
        overlay_of=None,
        front=None,
        lists: bool = True,
        xplane_open: bool = False,
    ):
        self.root, self.host, self.said = root, host, []
        self.client = host.client()
        top = meshstore.read_host(root, self.client, MESH_URL)
        if lists:
            meshstore.region_list(root, top, "eur", self.client, MESH_URL)
        self.folder = meshstore.mesh_dir(root, "eur")
        self.pack = tmp / "pack"
        self.sources = [self.folder, *after]
        set_up(self.sources, self.pack, log=quiet, front=front, xplane_running=lambda: xplane_open)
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
            overlay_of=overlay_of,
            region_lists=lists_dir(root),
            covered=covered,
        )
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
    """No region on the disk: the start's window wanted first (then the squares within reach, then
    the route), each square downloaded whole, its files made, its DSF last; the start counts the
    squares whose DSF is not in the pack yet, of those it waits for, as long as their mesh comes:
    a minute with none of it, X-Plane goes on with its own ground there, said once."""
    st = Stream(home, tmp_path, host, lists=False)
    try:
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        assert st.fetcher.target[0] == WEST  # nearest first
        assert EAST in st.fetcher.target and (47, 7) in st.fetcher.target  # within reach
        # X-Plane's own window first, though (45, 3) out of it lies nearer than its corner (44, 7)
        window_12 = squares_round([(45.5, 5.5)], 0, lag=0)
        assert set(st.fetcher.target[:12]) == window_12 and (45, 3) not in window_12
        t0 = time.time()
        window = st.s.squares_left((45.5, 5.5), since=t0, now=t0).left
        st.names.done.update(st.names.target)  # its files made: only the mesh left to wait for
        # its region's list not read yet: every square of it in the window may come
        assert 2 < st.s.squares_left((45.5, 5.5), since=t0, now=t0).left <= window
        st.fetcher.due(WEST, read=True)  # the fetcher's first look reads it
        assert st.s.squares_left((45.5, 5.5), since=t0, now=t0) == StartSquares(2, 0, 2)
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        assert not st.s.plan_behind()
        st.fetch(WEST)
        assert st.s.plan_behind()  # its textures came into the index: a start plans again first
        assert (st.folder / dsf_rel_path(*WEST)).exists() and not st.dsf(WEST).exists()
        assert WEST not in st.names.done  # come: among those to make again
        st.make(WEST)
        assert st.dsf(WEST).read_bytes() == b"XPLNEDSF"  # last, once every file it names is there
        assert st.ter(f"{LAND_W}.ter").exists() and st.ter(f"{EDGE}.ter").exists()
        assert (st.pack / "textures" / "water_transition.png").exists()
        assert st.s.squares_left((45.5, 5.5), since=t0, now=t0) == StartSquares(1, 1, 2)  # EAST
        assert t0 < st.fetcher.came_at(WEST) <= time.time()  # its bytes came
        # EAST's still coming on a slow line, two minutes on: waited for
        st.fetcher._bytes_at[EAST] = t0 + 100
        coming = st.s.squares_left((45.5, 5.5), since=t0, now=t0 + 120)
        assert coming == StartSquares(1, 1, 2)
        given_up = st.s.squares_left((45.5, 5.5), since=t0, now=t0 + 100 + STALL_S)
        assert given_up == StartSquares()  # a minute with none: X-Plane's own ground
        assert st.s.squares_left((45.5, 5.5), since=t0, now=t0 + 100).left == 0  # for that start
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
        due_now(st.fetcher, WEST)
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
    ],
    ids=["404", "cut short", "another fingerprint"],
)
def test_a_square_that_does_not_come_says_why_and_comes_on_a_later_try(
    tmp_path: Path, home: Path, host: MeshHost, monkeypatch, spoil, why
) -> None:
    """A file of its own missing on the host or come whole but damaged: its reason in the one
    notice while X-Plane shows its own ground there, that square alone tried again 10 s later,
    doubled; the start given up on it a minute after it began; the try that succeeds puts it in
    the pack as any other, the notice gone."""
    monkeypatch.setattr(meshstore, "SPARE_BYTES", meshstore.SPARE_BYTES)
    st = Stream(home, tmp_path, host)
    good = dict(host.files)
    try:
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        t0 = time.time()
        spoil(host)
        st.fetch(WEST)
        assert why in st.fetcher.why(WEST)
        assert st.fetcher.failing[WEST].until - time.monotonic() > 9  # 10 s later
        notice = st.s.notice_at(45.5, 5.5)
        assert why in notice["why"] and why in notice_text(notice)
        assert st.s.notice_at(45.5, 5.6) is notice  # the same reason: the same notice
        assert not (st.folder / dsf_rel_path(*WEST)).exists()
        st.names.done.update(st.names.target)
        assert st.fetcher.came_at(WEST) == 0.0  # the bytes of a file that came damaged: no progress
        assert st.s.squares_left((45.5, 5.5), since=t0, now=t0 + STALL_S).left == 0
        host.files.update(good)
        monkeypatch.undo()
        monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
        due_now(st.fetcher, WEST)
        st.fetch(WEST)
        assert WEST not in st.fetcher.failing and st.s.notice_at(45.5, 5.5) is None
        st.make(WEST)
        assert st.dsf(WEST).exists()
    finally:
        st.close()


def due_now(fetcher: MeshFetcher, square) -> None:
    """``square`` waiting alone tried at the next look, as once its time is over."""
    fetcher.failing[square] = fetcher.failing[square]._replace(until=0.0)


class Sim:
    """A fetcher over the squares (45, 0) to (45, n - 1), nearest first, on a clock of its own:
    each request takes a second (a square's file, a region's list, or the host's entry asked
    whether it answers); ``down``: the host answers nothing, its entry neither; ``cut``: every
    square's file cut on the way, the entry not answering for 2 s after; ``fails``: a square
    failing alone, by an HTTP status or "disk" (the disk full); ``na``: the squares of the region
    "na", whose list does not read where ``broken_list``. No host and no disk: the fetcher's rule
    alone (from the reviewers' simulations)."""

    def __init__(self, monkeypatch, n: int):
        import httpx

        self.t = 0.0
        self.down = False
        self.cut = False
        self.cut_at = -10.0
        self.fails: dict = {}
        self.na: set = set()
        self.broken_list = False
        self.asked: list = []  # (when, a square or the entry)
        self.came: dict = {}  # square: when
        self.said: list[str] = []
        sim = self

        def answers(c, url):
            sim.asked.append((sim.t, meshstore.ENTRY))
            sim.t += 1.0
            return not sim.down and sim.t - sim.cut_at > 2

        def region_list(root, host, region, c, url):
            sim.asked.append((sim.t, f"list {region}"))
            sim.t += 1.0
            if region == "na" and sim.broken_list:
                raise meshstore.ListError("the list of region na did not read")
            return {
                tile_name(*square): {"mesh": meshstore.File("p", 1, "x", 1)}
                for square in sim.target
            }

        def fetch(root, host, region, square, listed, kinds, c, url, on_bytes=None):
            at = (int(square[:3]), int(square[3:]))
            sim.asked.append((sim.t, at))
            sim.t += 1.0
            request = httpx.Request("GET", f"{MESH_URL}/{square}")
            how = sim.fails.get(at)
            if sim.down:
                raise httpx.ConnectError("down", request=request)
            if sim.cut:
                sim.cut_at = sim.t
                raise httpx.ReadError("cut", request=request)
            if how == "disk":
                raise meshstore.DiskFullError("the disk is full")
            if how is not None:
                answer = httpx.Response(how, request=request)
                raise httpx.HTTPStatusError("failed", request=request, response=answer)
            sim.came.setdefault(at, sim.t)
            return meshstore.Came(["mesh"], [])

        monkeypatch.setattr(meshstore, "answers", answers)
        monkeypatch.setattr(meshstore, "fetch", fetch)
        monkeypatch.setattr(meshstore, "region_list", region_list)
        monkeypatch.setattr(meshstore, "kept_list", lambda root, host, region: None)

        class Fetcher(MeshFetcher):
            def region_of(self, square):
                return "na" if square in sim.na else "eur"

            def due(self, square, read=False):
                listed = self._listed(square, read)
                return [] if square in sim.came or not listed else ["mesh"]

        lists = {r: meshstore.File(f"{r}.json", 1, "x", 1) for r in ("eur", "na")}
        top = meshstore.Host("w", "0", lists)
        folders = {r: Path("nowhere") / f"z_osxp_{r}" for r in ("eur", "na")}
        self.f = Fetcher(Path("nowhere"), top, folders, None, MESH_URL, ["mesh"], held={})
        self.f.log = self.said.append
        self.f.now = lambda: self.t
        self.target = [(45, i) for i in range(n)]

    def run(self, until: float, target=None) -> None:
        while self.t < until:
            step = self.f._step(self.target if target is None else target)
            self.t += step  # a request moved the clock itself

    def gaps(self, square=None, since: int = 0) -> list[float]:
        times = [t for t, at in self.asked[since:] if square is None or at == square]
        return [b - a for a, b in itertools.pairwise(times)]

    def lines(self, words: str) -> int:
        return sum(words in line for line in self.said)


def test_an_outage_asks_the_host_once_a_pause_and_resumes_nearest_first(monkeypatch) -> None:
    """The host down twenty minutes under 25 squares: the first failure asks the host's entry,
    which does not answer either, so every download waits, 10 s doubled up to a minute, one line
    in the log, the entry alone asked after each wait, never a minute without. The host back, its
    entry's answer ends the outage, and the squares come nearest first, the nearest within a
    minute."""
    sim = Sim(monkeypatch, 25)
    sim.down = True
    sim.run(1200)
    assert sim.lines("the mesh downloads wait") == 1
    assert len(sim.asked) <= 1200 // 60 + 8
    assert max(sim.gaps()) <= 61 and sim.f.failing == {}
    back = sim.t
    sim.down = False
    sim.run(back + 300)
    assert sim.came[(45, 0)] - back <= 62
    assert sorted(sim.came, key=sim.came.get) == sim.target
    assert sim.lines("the server answers again") == 1


@pytest.mark.parametrize("broken", [3, 5, 10])
def test_squares_failing_for_good_leave_every_other_coming(monkeypatch, broken: int) -> None:
    """Squares answering 503 while the host answers (its entry read): each one's failure its own,
    it waits alone; every other square comes, no download ever paused."""
    sim = Sim(monkeypatch, broken + 9)
    sim.fails = {square: 503 for square in sim.target[:broken]}
    sim.run(600)
    assert set(sim.came) == set(sim.target[broken:])
    assert sim.lines("the mesh downloads wait") == 0 and sim.f.outage is None
    assert set(sim.f.failing) == set(sim.target[:broken])


def test_a_region_s_list_that_does_not_read_holds_its_region_as_one_wait(monkeypatch) -> None:
    """Flying near a border, one region's list damaged on the host: that region waits as one, its
    list asked once a wait (10 s doubled up to five minutes), never once a square, each square's
    notice saying why; the other region's squares come."""
    sim = Sim(monkeypatch, 12)
    sim.na = set(sim.target[:6])
    sim.broken_list = True
    sim.run(600)
    assert set(sim.came) == set(sim.target[6:]) and sim.f.outage is None
    assert "list of region na" in sim.f.why(sim.target[0])
    asked = [t for t, what in sim.asked if what == "list na"]
    assert len(asked) <= 7 and min(b - a for a, b in itertools.pairwise(asked)) >= 9


def test_two_broken_squares_while_new_ones_come_pause_nothing(monkeypatch) -> None:
    """A flight: a new square every minute for an hour, two files answering 503 among them: they
    wait alone, every new square comes, and the log never says the downloads wait."""
    sim = Sim(monkeypatch, 62)
    sim.fails = {sim.target[0]: 503, sim.target[1]: 503}
    target = sim.target[:2]
    for square in sim.target[2:]:
        target = [*target, square]
        sim.run(sim.t + 60, target=target)
    assert set(sim.came) == set(sim.target[2:])
    assert sim.lines("the mesh downloads wait") == 0 and sim.lines("answers again") == 0


def test_a_line_that_cuts_every_big_file_waits_longer_each_time(monkeypatch) -> None:
    """A line cutting every square's file while the host's small entry answers a moment later:
    each answer ends a wait but not its doubling, which only a file forgets; so the waits grow to
    a minute, few requests and one line in half an hour, and the first file ends it."""
    sim = Sim(monkeypatch, 6)
    sim.cut = True
    sim.run(1800)
    assert len(sim.asked) <= 100 and sim.lines("the mesh downloads wait") == 1
    assert sim.f.outage is not None and sim.f.outage.pause == 60
    sim.cut = False
    sim.run(sim.t + 120)
    assert set(sim.came) == set(sim.target) and sim.lines("the server answers again") == 1


def test_a_full_disk_then_the_host_down_opens_a_new_wait(monkeypatch) -> None:
    """Our disk's wait over and the host failing after it: another cause, a new wait, said, from
    10 s."""
    sim = Sim(monkeypatch, 3)
    sim.fails = {square: "disk" for square in sim.target}
    sim.run(30)
    sim.fails.clear()
    sim.down = True
    sim.run(sim.t + 60)
    assert sim.lines("could not be reached") == 1 and sim.f.outage.ask


def test_a_full_disk_pauses_every_download_without_asking_the_host(monkeypatch) -> None:
    """The disk full: every download waits, 10 s doubled, one line, the host never asked; room
    again, the squares come."""
    sim = Sim(monkeypatch, 3)
    sim.fails = {square: "disk" for square in sim.target}
    sim.run(200)
    assert sim.lines("the mesh downloads wait") == 1 and sim.f.outage is not None
    assert not any(what == meshstore.ENTRY for _, what in sim.asked)
    sim.fails.clear()
    sim.run(sim.t + 120)
    assert set(sim.came) == set(sim.target) and sim.lines("the disk takes files again") == 1


def test_a_square_s_own_file_failing_waits_alone_up_to_five_minutes(monkeypatch) -> None:
    """The nearest square's file missing on the host (404): it waits alone, 10 s doubled up to
    five minutes, the host never asked, the others coming meanwhile."""
    sim = Sim(monkeypatch, 6)
    sim.fails = {(45, 0): 404}
    sim.run(2000)
    assert set(sim.came) == set(sim.target[1:]) and sim.f.outage is None
    gaps = sim.gaps((45, 0))
    assert gaps[:3] == pytest.approx([10, 20, 40], abs=7) and 299 <= max(gaps) <= 302
    assert not any(what == meshstore.ENTRY for _, what in sim.asked)


@pytest.mark.parametrize(
    ("spoil", "why"),
    [
        (lambda h: setattr(h, "down", True), "could not be reached"),
        (lambda h: setattr(h, "status", 401), "HTTP 401"),
        (lambda h: setattr(h, "status", 503), "HTTP 503"),
    ],
    ids=["down", "key refused", "busy"],
)
def test_the_host_not_answering_its_entry_pauses_every_download(
    tmp_path: Path, home: Path, host: MeshHost, spoil, why
) -> None:
    """The first square failing and the host's entry failing too: every download waits, one line
    in the log, the reason in every square's notice, no square waiting alone."""
    st = Stream(home, tmp_path, host)
    try:
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        spoil(host)
        host.asked.clear()
        assert st.fetcher._step([WEST, EAST]) == 0.0
        assert host.asked[-1] == f"/{meshstore.ENTRY}"  # the host asked once
        assert 9 < st.fetcher._step([WEST, EAST]) <= 10 and st.fetcher.failing == {}
        assert why in st.fetcher.why(EAST) and why in st.s.notice_at(45.5, 5.6)["why"]
        assert sum("the mesh downloads wait" in line for line in st.said) == 1
    finally:
        st.close()


def test_a_file_answering_503_while_the_host_s_entry_answers_waits_alone(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """A square's file answering 503, the host's entry read for real and answering: the failure is
    that square's, which waits alone; no download paused, the next square comes."""
    host.answers[f"/eur/{MESH_WORLD}/squares/{W}.zip"] = 503
    st = Stream(home, tmp_path, host)
    try:
        host.asked.clear()
        assert st.fetcher._step([WEST, EAST]) == 0.0
        assert f"/{meshstore.ENTRY}" in host.asked and st.fetcher.outage is None
        assert "HTTP 503" in st.fetcher.why(WEST)
        st.fetcher._step([WEST, EAST])
        assert host.zips()[-1] == f"/eur/{MESH_WORLD}/squares/{E}.zip"
    finally:
        st.close()


def test_a_full_disk_from_its_check_pauses_every_download(
    tmp_path: Path, home: Path, host: MeshHost, monkeypatch
) -> None:
    """The disk keeping less than its 2 GB free at a square's file (``meshstore._room``): every
    download waits, one line, the host's entry never asked."""
    monkeypatch.setattr(meshstore, "SPARE_BYTES", 10**18)
    st = Stream(home, tmp_path, host)
    try:
        host.asked.clear()
        assert st.fetcher._step([WEST, EAST]) == 0.0
        assert st.fetcher.outage is not None and not st.fetcher.outage.ask
        assert 9 < st.fetcher._step([WEST, EAST]) <= 10 and st.fetcher.failing == {}
        assert f"/{meshstore.ENTRY}" not in host.asked
        assert sum("the mesh downloads wait" in line for line in st.said) == 1
    finally:
        st.close()


def test_one_square_s_damaged_file_holds_back_that_square_alone(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """The nearest square's file damaged while the host serves the others: it waits alone, the
    next square downloaded at once, no download paused, the host not asked; the end of an outage
    leaves it waiting, its file still damaged."""
    path = f"eur/{MESH_WORLD}/squares/{W}.zip"
    host.files[path] = host.files[path][:-1] + b"x"
    st = Stream(home, tmp_path, host)
    try:
        host.asked.clear()
        assert st.fetcher._step([WEST, EAST]) == 0.0
        assert "damaged" in st.fetcher.why(WEST) and st.fetcher.outage is None
        assert f"/{meshstore.ENTRY}" not in host.asked
        assert st.fetcher._step([WEST, EAST]) == 0.0
        assert host.zips()[-1] == f"/eur/{MESH_WORLD}/squares/{E}.zip"
        assert EAST not in st.fetcher.failing and st.fetcher.why(EAST) is None
        st.fetcher._paused("the server could not be reached", ask=True)
        st.fetcher._came()
        assert st.fetcher.outage is None and "damaged" in st.fetcher.why(WEST)
    finally:
        st.close()


def test_the_notice_says_only_a_ground_missing(tmp_path: Path, home: Path) -> None:
    """A square whose DSF came and whose overlay did not: X-Plane shows Live's mesh there, so no
    notice, the overlay tried again all the same."""
    host = MeshHost()
    world(host)
    host.files.pop(f"eur/overlay-squares/{W}.zip")
    st = Stream(home, tmp_path, host, kinds=("mesh", "overlay"))
    try:
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        st.fetch(WEST)
        st.make(WEST)
        assert st.dsf(WEST).exists() and "HTTP 404" in st.fetcher.why(WEST)
        assert st.s.notice_at(45.5, 5.5) is None
    finally:
        st.close()


def test_a_marker_on_a_disk_of_coarse_times_is_read_again(
    tmp_path: Path, home: Path, host: MeshHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A disk keeping times to the second (HFS+) or two (FAT32): the region's marker written
    twice in one second is read again all the same (its size and its number on the disk), and a
    square whose files are all there asks nothing more: the downloads never turn round on it."""
    from orthostudio.live import meshfetch

    real = os.stat

    def coarse(path, *a, **k):
        st = real(path, *a, **k)
        return SimpleNamespace(st_mtime_ns=10**12, st_size=st.st_size, st_ino=st.st_ino)

    monkeypatch.setattr(meshfetch, "os", SimpleNamespace(stat=coarse))
    st = Stream(home, tmp_path, host)
    try:
        assert st.fetcher._one(WEST)
        st.fetcher.due(WEST)  # the marker read at this time
        assert st.fetcher._one(EAST)
        assert st.fetcher.due(EAST) == []  # the marker of this same second read again
        zips = len(host.zips())
        assert [st.fetcher._one(EAST) for _ in range(3)] == [False, False, False]
        assert len(host.zips()) == zips
    finally:
        st.close()


def test_soft_banks_hold_a_square_s_dsf_while_its_list_is_not_read(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """Soft banks on, the region's list not read yet: its river masks may come, so its DSF and
    its rivers' terrain files wait; once the list says it has none, nothing waits."""
    st = Stream(home, tmp_path, host, kinds=("mesh", "rivers"), lists=False)
    try:
        assert st.fetcher.rivers_coming(WEST)
        st.fetcher.due(WEST, read=True)  # the list read: river masks listed for WEST
        assert st.fetcher.rivers_coming(WEST)
    finally:
        st.close()
    bare = MeshHost()
    bare.world({W: mesh_files(WEST, rivers=False), E: mesh_files(EAST, rivers=False)})
    st = Stream(tmp_path / "bare home", tmp_path / "bare", bare, kinds=("mesh", "rivers"))
    try:
        assert not st.fetcher.rivers_coming(WEST)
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


def test_lives_mesh_holds_the_squares_its_list_offers_on_the_disk_or_to_come(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """Live's mesh first (discussion 33, 2026-11-21): a square its list offers is its, on the disk
    or still to come, over AutoOrtho's region and another tool's folder; the pack holds no other
    mesh's DSF there, X-Plane showing what is under Live's pack until its own comes, the start
    waiting for it. A square its list lacks takes AutoOrtho's, then a folder's."""
    from orthostudio.live.region import held_now, owners

    ao = make_source(tmp_path / "ao", tile=WEST, textures=(LAND_W,))
    put(ao, (50, 8))  # a square Live's list lacks
    folder = make_source(tmp_path / "folder", tile=EAST, textures=(SEA_E,))
    put(folder, (50, 8))
    put(folder, (51, 8))
    st = Stream(home, tmp_path, host, after=[ao, folder])
    try:
        owner = owners(st.sources, held_now(st.sources))
        assert [owner[sq] for sq in (WEST, EAST, (50, 8), (51, 8))] == [0, 0, 1, 2]
        assert not st.dsf(WEST).exists() and not st.dsf(EAST).exists()
        assert st.s.region.dsf_of((50, 8)) == ao / dsf_rel_path(50, 8)
        assert st.s.region.dsf_of((51, 8)) == folder / dsf_rel_path(51, 8)
        assert st.fetcher.offers(WEST) and st.fetcher.offers(EAST)
        assert not st.fetcher.offers((50, 8))
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        t0 = time.time()
        st.names.done.update(st.names.target)
        assert st.s.squares_left((45.5, 5.5), since=t0, now=t0).left == 2  # WEST, EAST to come
        st.names.done.clear()
        st.make(EAST)  # not come: nothing laid, nothing failing
        assert EAST in st.names.done and EAST not in st.names.failing
        assert not st.dsf(EAST).exists()
        st.fetch(EAST)
        st.make(EAST)
        assert st.dsf(EAST).read_bytes() == b"XPLNEDSF"  # Live's, not the folder's
    finally:
        st.close()


def test_a_list_read_after_the_pack_was_set_up_moves_a_square_with_x_plane_closed(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """A first start whose list could not be read: AutoOrtho's DSF on a square Live's list offers,
    as the pack was set up. A start reading the list with X-Plane running keeps the pack as it was
    set up (a flight uses the claims its pack was set up with): AutoOrtho's ground there, nothing
    of Live's downloaded nor waited for there, the start not refused. The next start with X-Plane
    closed sets the pack up again: Live's square, its mesh coming in flight."""
    from orthostudio.live.region import start_held

    ao = make_source(tmp_path / "ao", tile=WEST, textures=(LAND_W,))
    theirs = (ao / dsf_rel_path(*WEST)).read_bytes()
    Stream(home, tmp_path, host, after=[ao], lists=False).close()
    st = Stream(home, tmp_path, host, after=[ao], xplane_open=True)  # the list read now
    try:
        assert st.s.region.dsf_of(WEST).read_bytes() == theirs  # what the pack takes there
        held = start_held(st.sources, st.pack, xplane_running=True)
        assert not pack_to_redo(st.sources, st.pack, held=held)  # the start goes on
        assert to_redo(st.sources, st.pack)  # with X-Plane closed: set up again
        assert st.s.region.owner(WEST) == 1 and not st.s.wants_mesh(WEST)
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        t0 = time.time()
        st.names.done.update(st.names.target)
        assert st.s.squares_left((45.5, 5.5), since=t0, now=t0).left == 1  # EAST alone
        st.fetch(WEST)
        assert host.zips() == []
    finally:
        st.close()
    st = Stream(home, tmp_path, host, after=[ao])  # X-Plane closed
    try:
        assert not st.dsf(WEST).exists()
        assert st.s.region.owner(WEST) == 0 and st.s.wants_mesh(WEST)
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        st.fetch(WEST)
        st.make(WEST)
        assert st.dsf(WEST).read_bytes() == b"XPLNEDSF"
    finally:
        st.close()


@pytest.mark.parametrize("xplane_open", [True, False], ids=["X-Plane open", "X-Plane closed"])
def test_a_pack_set_up_before_its_claims_were_recorded_held_its_disk_s_squares_alone(
    tmp_path: Path, home: Path, host: MeshHost, xplane_open: bool
) -> None:
    """A pack set up by a Live that recorded no claims: its regions of Live's own mesh held the
    squares on their disks alone, AutoOrtho's DSF on a square Live's list offers. X-Plane open,
    the flight keeps that pack as it is, AutoOrtho's ground there; closed, the start sets it up
    again, once, Live's square then."""
    from orthostudio.live.region import REGION_MARKER

    ao = make_source(tmp_path / "ao", tile=WEST, textures=(LAND_W,))
    theirs = (ao / dsf_rel_path(*WEST)).read_bytes()
    Stream(home, tmp_path, host, after=[ao], lists=False).close()
    marker = tmp_path / "pack" / REGION_MARKER
    meta = json.loads(marker.read_text())
    del meta["held"]
    marker.write_text(json.dumps(meta))
    st = Stream(home, tmp_path, host, after=[ao], xplane_open=xplane_open)
    try:
        if xplane_open:
            assert st.s.region.owner(WEST) == 1
            assert st.s.region.dsf_of(WEST).read_bytes() == theirs
        else:
            assert st.s.region.owner(WEST) == 0 and not st.dsf(WEST).exists()
            assert not to_redo(st.sources, st.pack)  # set up again once: recorded now
    finally:
        st.close()


def test_the_folders_compared_with_live_s_squares_read_the_pack_s_claims_with_x_plane_open(
    tmp_path: Path, home: Path, host: MeshHost, monkeypatch
) -> None:
    """Another tool's folder whose square Live's list offers since the pack was set up: with
    X-Plane open, the folders' comparison reads the claims the pack was set up with, the folder's
    mesh kept as in the pack; with X-Plane closed, Live's list holds that square, the folder left
    aside (« already »)."""
    from tests.test_live_other_mesh import mesh

    from orthostudio.live import scenery
    from orthostudio.live.pack import default_pack_dir
    from orthostudio.live.scenery import _given_by, read_folders

    live = meshstore.mesh_dir(home, "eur")
    folder = tmp_path / "Alps"
    alps = mesh(folder / "z_ao_alps", squares=(EAST,))
    with host.client() as c:
        top = meshstore.read_host(home, c, MESH_URL)  # no list read yet: Live holds nothing
        set_up([live], default_pack_dir(), log=quiet)
        meshstore.region_list(home, top, "eur", c, MESH_URL)  # read since: EAST offered

    def found(running: bool):
        monkeypatch.setattr(scenery, "xplane_running", lambda: running)
        read = read_folders([folder], [live], scenery.live_held(home, default_pack_dir()))
        return _given_by([folder], read, ()).folders[0].found

    assert found(True).meshes == [alps]
    assert found(False).refused == [("z_ao_alps", "already")]


def test_a_start_with_x_plane_open_goes_on_the_pack_s_claims_when_the_lists_move_a_square(
    tmp_path: Path, monkeypatch
) -> None:
    """Through a whole start (``session.prepare``): the pack set up while Live's list could not be
    read, AutoOrtho's DSF on a square the list offers once read. With X-Plane open the start is
    accepted on the claims the pack was set up with, the pack as it was; with X-Plane closed the
    next start sets it up again, Live's square then."""
    from live_helpers import under_x_plane
    from orthostudio.live import osxpregions, scenery

    pack = tmp_path / "pack"
    pack.mkdir()
    options = under_x_plane(tmp_path, monkeypatch, pack)
    host = MeshHost()
    world(host)
    root = live_root()
    live = meshstore.mesh_dir(root, "eur")
    ao = make_source(tmp_path / "ao", tile=WEST, textures=(LAND_W,))
    theirs = (ao / dsf_rel_path(*WEST)).read_bytes()
    with host.client() as c:
        meshstore.read_host(root, c, MESH_URL)  # its entry, not its list
    set_up([live, ao], pack, log=quiet)
    assert ground_of(pack, WEST).read_bytes() == theirs
    monkeypatch.setattr(osxpregions, "shipped_host", lambda: (MESH_URL, "token"))
    monkeypatch.setattr(meshstore, "client", lambda token="": host.client())
    monkeypatch.setattr(scenery, "default_meshes", lambda xp, other=None: Meshes([live, ao], {}))
    session.prepare(options, log=quiet)  # the list read now: X-Plane open, accepted
    assert ground_of(pack, WEST).read_bytes() == theirs  # as the pack was set up
    monkeypatch.setattr(session, "xplane_running", lambda: False)
    monkeypatch.setattr(scenery, "xplane_running", lambda: False)
    session.prepare(options, log=quiet)
    assert ground_of(pack, WEST) is None  # Live's, still to come


def test_the_command_line_sets_up_a_pack_from_a_region_or_from_the_meshes(
    tmp_path: Path, monkeypatch
) -> None:
    """``setup --source``: the pack set up from that region alone; ``setup --pack`` alone: from the
    meshes a start sets it up from, the folders compared with that pack's own record."""
    from typer.testing import CliRunner

    from orthostudio.live import __main__ as cli
    from orthostudio.live import scenery
    from orthostudio.live.region import sources_of_pack

    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "live.toml").write_text("enabled = true\n")  # Live switched on
    xp = make_xplane(tmp_path)
    ao = make_source(tmp_path / "ao", tile=WEST, textures=(LAND_W,))
    pack = tmp_path / "pack"
    runner = CliRunner()
    args = ["setup", "--xplane", str(xp), "--source", str(ao), "--pack", str(pack)]
    done = runner.invoke(cli.app, args)
    assert done.exit_code == 0, done.output
    assert sources_of_pack(pack) == [ao] and ground_of(pack, WEST) == ao / dsf_rel_path(*WEST)
    asked: list[dict] = []
    real = scenery.other_mesh_found

    def found(*args, **kwargs):
        asked.append(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(scenery, "other_mesh_found", found)
    monkeypatch.setattr(scenery, "default_meshes", lambda xp, other=None: Meshes([ao], {}))
    other = tmp_path / "other pack"
    done = runner.invoke(cli.app, ["setup", "--xplane", str(xp), "--pack", str(other)])
    assert done.exit_code == 0, done.output
    assert asked[0]["pack"] == other and sources_of_pack(other) == [ao]


def test_a_new_world_offering_a_square_another_mesh_gave_sets_the_pack_up_again(
    tmp_path: Path, home: Path
) -> None:
    """A new world on the host offers a square AutoOrtho's region gave the pack: the start with
    X-Plane closed sets the pack up again, Live's mesh there, which comes in flight."""
    host = MeshHost()
    host.world({E: mesh_files(EAST)})
    ao = make_source(tmp_path / "ao", tile=WEST, textures=(LAND_W,))
    st = Stream(home, tmp_path, host, after=[ao])
    assert st.s.region.dsf_of(WEST) == ao / dsf_rel_path(*WEST)
    st.close()
    host.world({W: mesh_files(WEST), E: mesh_files(EAST)}, world="2026-12-20")
    st = Stream(home, tmp_path, host, after=[ao])
    try:
        assert not st.dsf(WEST).exists() and st.s.region.owner(WEST) == 0
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        st.fetch(WEST)
        st.make(WEST)
        assert st.dsf(WEST).read_bytes() == b"XPLNEDSF"
    finally:
        st.close()


def test_a_square_put_in_front_of_live_takes_the_folder_s_mesh(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """Clicked on Live's map, a folder's square wins over Live's mesh: its DSF in the pack,
    nothing of Live's downloaded there, the start waiting for none of it."""
    folder = make_source(tmp_path / "folder", tile=EAST, textures=(SEA_E,))
    st = Stream(home, tmp_path, host, after=[folder], front={EAST: folder})
    try:
        assert st.s.region.dsf_of(EAST) == folder / dsf_rel_path(*EAST)
        assert not st.fetcher.offers(EAST) and st.fetcher.due(EAST, read=True) == []
        st.fetch(EAST)
        assert host.zips() == []
    finally:
        st.close()


def test_a_folder_s_square_is_behind_lives_mesh_coming_or_not(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """The folders are compared with Live's squares, those its list offers included: a mesh whose
    squares Live holds is left aside (« already »), unless one of them is put in front."""
    from tests.test_live_other_mesh import mesh

    from live_helpers import other_meshes

    Stream(home, tmp_path, host).close()  # the host's list read and kept: WEST and EAST offered
    live = meshstore.mesh_dir(home, "eur")  # none of them on the disk
    folder = tmp_path / "Alps"
    alps = mesh(folder / "z_ao_alps", squares=(EAST,))
    behind = other_meshes([folder], [live]).folders[0].found
    assert behind.meshes == [] and behind.refused == [("z_ao_alps", "already")]
    ahead = other_meshes([folder], [live], {EAST})
    assert ahead.folders[0].found.meshes == [alps] and ahead.front == {EAST: alps}


def test_a_pilot_whose_list_was_never_read_flies_autoortho_s_and_the_folders(
    tmp_path: Path, home: Path
) -> None:
    """No list of Live's ever read (offline since the app was installed): Live's mesh holds the
    squares on its disk alone, AutoOrtho's region and the folders the others, as before."""
    from orthostudio.live.region import held_now, owners

    ao = make_source(tmp_path / "ao", tile=WEST, textures=(LAND_W,))
    live = meshstore.mesh_dir(home, "eur")
    put(live, EAST)
    (live / "terrain-lists").mkdir()
    pack = tmp_path / "pack"
    set_up([live, ao], pack, log=quiet)
    assert ground_of(pack, WEST) == ao / dsf_rel_path(*WEST)
    owner = owners([live, ao], held_now([live, ao]))
    assert [owner[sq] for sq in (WEST, EAST)] == [1, 0]


def test_nothing_is_fetched_under_the_pilot_s_own_tile(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """The pilot's own tile gives the ground: nothing downloaded there, nothing laid, the start
    waiting for none of it."""
    st = Stream(home, tmp_path, host, covered=[EAST])
    try:
        assert not st.fetcher.offers(EAST) and st.fetcher.due(EAST, read=True) == []
        st.s.plan(Fix(45.5, 6.5), x_plane_there=False, starting=True)
        st.fetch(EAST)
        assert host.zips() == []
        st.make(EAST)
        assert not st.dsf(EAST).exists()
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


def test_a_set_up_puts_no_dsf_in_from_any_disk(
    tmp_path: Path, home: Path, host: MeshHost, monkeypatch
) -> None:
    """No region's DSF goes in at a set-up, Live's own nor another's, from the same disk or
    another, where a region's 10-degree folder was linked whole until 2026-11-26: each comes in
    with its square's files (``Names.make``), linked one by one into real folders."""
    from tests.test_live_regions import _another_disk

    from orthostudio.live import filesystem

    theirs = make_source(tmp_path / "ao", tile=(46, 2))  # +40+000, where Live holds WEST and EAST
    put(theirs, EAST)
    sea = make_source(tmp_path / "sea", tile=(-60, -40))  # where Live holds none
    Stream(home, tmp_path / "first", host).close()  # the host's list kept
    live = meshstore.mesh_dir(home, "eur")
    _another_disk(monkeypatch, (theirs, sea))
    pack = tmp_path / "pack"
    set_up([live, theirs, sea], pack, log=quiet)
    nav = pack / "Earth nav data"
    assert not filesystem.is_folder_link(nav) and list(nav.iterdir()) == []
    assert ground_of(pack, (46, 2)) == theirs / dsf_rel_path(46, 2)
    assert ground_of(pack, (-60, -40)) == sea / dsf_rel_path(-60, -40)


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
    assert not to_redo(sources, st.pack)  # squares only added
    said: list[str] = []
    set_up(sources, st.pack, log=said.append)
    assert not any("setting up" in line for line in said)
    with host.client() as c:
        top = meshstore.read_host(home, c, MESH_URL)
        listed = meshstore.region_list(home, top, "eur", c, MESH_URL)
        meshstore.fetch(home, top, "eur", E, listed[E], ["mesh"], c, MESH_URL)
    assert not to_redo(sources, st.pack)
    host.world(
        {W: mesh_files(WEST, dsf=b"newer"), E: mesh_files(EAST)},
        world="2026-12-20",
        since={(E, "mesh"): MESH_WORLD},
    )
    with host.client() as c:
        top = meshstore.read_host(home, c, MESH_URL)
        listed = meshstore.region_list(home, top, "eur", c, MESH_URL)
        meshstore.fetch(home, top, "eur", W, listed[W], ["mesh"], c, MESH_URL)
        assert not to_redo(sources, st.pack)  # kept for the next start: nothing changed
    meshstore.settle(home, log=quiet)  # that start, X-Plane not running
    assert to_redo(sources, st.pack)
    set_up(sources, st.pack, log=said.append)
    assert any("changed since the pack was set up" in line for line in said)
    assert not to_redo(sources, st.pack)
    assert to_redo([], st.pack)  # the region gone: set up again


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
    """Placed in Live's overlay pack with the square's ground, whatever mesh gives it, by the rule
    of a start: Live's store first, then AutoOrtho's; never where the pilot's own tile gives the
    ground, nor with the overlays switched off, nor where none has one."""
    store = meshstore.regions_dir(home) / meshstore.OVERLAYS
    put(store, WEST, b"roads")
    xp = make_xplane(tmp_path)
    autoortho = xp / "Custom Scenery" / "yAutoOrtho_Overlays"
    put(autoortho, WEST, b"AutoOrtho's roads")
    put(autoortho, (50, 8), b"AutoOrtho's roads")
    prepared = SimpleNamespace(xplane=xp, covered={EAST: "theirs"}, sources=[], other_overlays=[])
    of = session._overlay_of(prepared, session.Options(overlays="auto"))
    assert of(WEST) == (store / dsf_rel_path(*WEST), session.overlay_dir() / dsf_rel_path(*WEST))
    assert of((50, 8)) == (
        autoortho / dsf_rel_path(50, 8),
        session.overlay_dir() / dsf_rel_path(50, 8),
    )
    put(store, EAST, b"roads")
    assert of(EAST) is None  # the pilot's own tile
    assert of((51, 8)) is None  # none has one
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


def test_late_counts_the_textures_a_held_dsf_of_live_s_mesh_names(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """« Late » counts a texture of Live's own mesh only where a DSF X-Plane holds names it, by
    that square's list: one on the square's edge named by the square beside it alone, come after
    the start, put 2 to 4 textures in « Late » a second at LFPG (2026-11-26); none on a square
    whose mesh has not come, X-Plane's own ground there."""
    from orthostudio.live.evict import tiles_of
    from orthostudio.live.geo import parse_texture_name

    st = Stream(home, tmp_path, host)
    try:
        held = {WEST, EAST}
        st.fetch(WEST)
        assert st.s.shows(f"{LAND_W}.dds", held) and st.s.shows(f"{EDGE}.dds", held)
        beside = "23440_33776_BI16.dds"  # on WEST, its DSF not naming it
        assert tiles_of(parse_texture_name(beside)) == {WEST}
        assert not st.s.shows(beside, held)
        assert not st.s.shows(f"{SEA_E}.dds", held)  # EAST not come
        st.fetch(EAST)
        assert st.s.shows(f"{SEA_E}.dds", held)
        assert not st.s.shows(f"{SEA_E}.dds", {WEST})  # X-Plane holding WEST alone
    finally:
        st.close()


def test_a_square_of_live_s_mesh_loses_its_dsf_before_its_files(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """Taken away out of reach, a square of Live's own mesh has its DSF taken out first, alone:
    never a DSF in the pack without the files it names, which X-Plane would read after a jump in
    flight back there (2026-11-26); where that fails (Windows refusing a file held open), its
    files stay, tried again later; made again, its DSF comes back last."""
    from orthostudio.live import names as names_module

    st = Stream(home, tmp_path, host)
    try:
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        st.fetch(WEST)
        st.make(WEST)
        land = st.ter(f"{LAND_W}.ter")
        assert st.dsf(WEST).exists() and land.exists()
        st.names.done.add(WEST)
        real = st.names._run_ops
        calls: list[list] = []

        def refused(ops):
            calls.append(ops)
            return {"errors": [(ops[0][1], "PermissionError: held open")], "dropped": 0}

        st.names._run_ops = refused
        with pytest.raises(names_module.SquareError):
            st.names.take_away(WEST)
        assert calls == [[("drop", str(st.dsf(WEST)))]]  # the DSF first, alone
        assert land.exists()  # its files kept with it
        st.names._run_ops = real
        assert st.names.take_away(WEST) > 0
        assert not st.dsf(WEST).exists() and not land.exists()
        st.make(WEST)
        assert st.dsf(WEST).exists() and land.exists()
    finally:
        st.close()


def test_a_jump_x_plane_did_not_wait_for_says_where_it_shows_its_own_ground(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """A jump in flight (X-Plane's map, a plugin placing the aircraft): no error in X-Plane,
    but the log says on which squares of its window Live's mesh was not in the pack yet, where
    X-Plane shows its own ground until it loads them again (2026-11-26); nothing at a start."""
    st = Stream(home, tmp_path, host)
    try:
        st.s.plan(Fix(48.5, 2.5))  # flying there: no jump at the first position
        assert not any("jumped" in line for line in st.said)
        st.s.plan(Fix(45.5, 5.5))  # placed over WEST and EAST at once
        said = [line for line in st.said if "jumped" in line]
        assert len(said) == 1 and "on 2 squares (+45+005 +45+006)" in said[0]
        assert "its own ground" in said[0]
    finally:
        st.close()
