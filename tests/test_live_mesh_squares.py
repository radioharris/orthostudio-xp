# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Live's mesh by square (orthostudio.live.meshstore, names, region, streamer): squares a region's
download brought before the flight, put into the pack by one additive rule, its DSF last; which
mesh holds a square; the notice where no region on the disk has the square below. A stand-in for
the host, no network (``live_helpers.MeshHost``)."""

from __future__ import annotations

import json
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
from orthostudio.live.geo import dsf_rel_path, tile_name
from orthostudio.live.pack import live_root
from orthostudio.live.region import pack_to_redo, set_water
from orthostudio.live.scenery import Meshes
from orthostudio.live.streamer import Fix, Streamer, notice_text, plugin_note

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


def download(root: Path, host: MeshHost, *squares, kinds=("mesh",)) -> None:
    """The ``squares`` of Live's region ``eur`` downloaded into it, as its Install does
    (``meshstore.fetch``), before the start that sets the pack up from it."""
    with host.client() as c:
        top = meshstore.read_host(root, c, MESH_URL)
        listed = meshstore.region_list(root, top, "eur", c, MESH_URL)
        for square in squares:
            name = tile_name(*square)
            meshstore.fetch(root, top, "eur", name, listed[name], kinds, c, MESH_URL)


class Stream:
    """A stream over the pack set up from Live's region ``eur`` first, then the regions ``after``
    (``scenery.base_sources``), the squares ``front`` put in front of Live, its squares made by
    the test, one step at a time, no thread. The host's lists read as the window reads them
    (``control.mesh_lists``); the pack set up as a start with X-Plane running sets it up where
    ``xplane_open``."""

    def __init__(
        self,
        root: Path,
        tmp: Path,
        host: MeshHost,
        rivers: bool = False,
        after=(),
        covered=(),
        overlay_of=None,
        front=None,
        xplane_open: bool = False,
        installed_here=lambda region, square: False,
    ):
        self.root, self.host, self.said = root, host, []
        self.client = host.client()
        top = meshstore.read_host(root, self.client, MESH_URL)
        meshstore.region_list(root, top, "eur", self.client, MESH_URL)
        self.folder = meshstore.mesh_dir(root, "eur")
        self.pack = tmp / "pack"
        self.sources = [self.folder, *after]
        set_up(self.sources, self.pack, log=quiet, front=front, xplane_running=lambda: xplane_open)
        set_water(self.pack, rivers, log=quiet)
        self.s = Streamer(
            self.pack,
            ChunkCache(tmp / "c.sqlite"),
            FakeDownloader,
            log=self.said.append,
            overlay_of=overlay_of,
            region_lists=lists_dir(root),
            covered=covered,
            installed_here=installed_here,
        )
        self.names = self.s.names

    def make(self, *squares) -> None:
        """The squares made as the names thread makes them."""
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


def test_the_notice_says_which_region_to_install(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """Over a square no region on the disk has, the region of Live's mesh that has it, to
    install, in the window and in X-Plane's panel; a region installed since Live started is
    used from its next start; nothing over the region's own squares, nor over the open sea."""
    st = Stream(home, tmp_path, host)  # nothing downloaded
    try:
        notice = st.s.notice_at(45.5, 5.5)
        assert notice["region"] == "eur" and not notice["installed"]
        assert notice_text(notice) == "no mesh here: install Europe in the Live window"
        assert "installez Europe" in plugin_note(notice, "fr")
        assert st.s.notice_at(45.5, 5.6) is notice  # the same square: the same notice
        assert st.s.notice_at(40.0, -40.0) is None and st.s.notice_at(None, None) is None
    finally:
        st.close()
    # one square of the region downloaded since the start: installed over it alone; over a
    # square the region still lacks, install it (session._installed_here)
    st = Stream(home, tmp_path / "since", host, installed_here=session._installed_here)
    try:
        download(home, host, WEST)  # while Live runs
        notice = st.s.notice_at(WEST[0] + 0.5, WEST[1] + 0.5)
        assert notice["installed"]
        assert notice_text(notice) == (
            "Europe is installed: used from Live's next start with X-Plane closed"
        )
        assert not st.s.notice_at(EAST[0] + 0.5, EAST[1] + 0.5)["installed"]
    finally:
        st.close()
    download(home, host, WEST, EAST)
    st = Stream(home, tmp_path / "flown", host)
    try:
        assert st.s.notice_at(45.5, 5.5) is None  # the region's own squares
    finally:
        st.close()


def test_lives_mesh_holds_the_squares_on_its_disk_before_autoortho_s_and_the_folders(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """Live's mesh first on the squares its region has on the disk, over AutoOrtho's region and
    another tool's folder. A square its list offers and its disk lacks takes AutoOrtho's DSF, then
    a folder's, and so does a square its list lacks. A square downloaded is taken at the next
    start: Live's DSF there, not the folder's."""
    from orthostudio.live.region import held_now, owners

    ao = make_source(tmp_path / "ao", tile=WEST, textures=(LAND_W,))
    put(ao, (50, 8))  # a square Live's list lacks
    folder = make_source(tmp_path / "folder", tile=EAST, textures=(SEA_E,))
    put(folder, (50, 8))
    put(folder, (51, 8))
    theirs = (folder / dsf_rel_path(*EAST)).read_bytes()
    st = Stream(home, tmp_path, host, after=[ao, folder])  # nothing downloaded
    try:
        owner = owners(st.sources, held_now(st.sources))
        assert [owner[sq] for sq in (WEST, EAST, (50, 8), (51, 8))] == [1, 2, 1, 2]
        assert st.s.region.dsf_of(WEST) == ao / dsf_rel_path(*WEST)
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        st.make(EAST)
        assert st.dsf(EAST).read_bytes() == theirs  # the folder's
    finally:
        st.close()
    download(home, host, EAST)
    st = Stream(home, tmp_path, host, after=[ao, folder])  # the next start
    try:
        assert st.s.region.owner(EAST) == 0 and st.s.region.owner(WEST) == 1
        assert not st.dsf(EAST).exists()  # the pack set up again: the folder's DSF out
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        st.make(EAST)
        assert st.dsf(EAST).read_bytes() == b"XPLNEDSF"  # Live's, not the folder's
    finally:
        st.close()


def test_a_region_downloaded_after_the_pack_was_set_up_moves_a_square_with_x_plane_closed(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """A first start, nothing of Live's region on the disk: AutoOrtho's DSF on a square Live's list
    offers. The region downloaded since is a mesh a start did not have: with X-Plane running, the
    start is refused (the meshes changed, as for any other: X-Plane may be reading those of before);
    the next start with X-Plane closed sets the pack up again: Live's square."""
    from orthostudio.live.region import start_held
    from orthostudio.live.scenery import osxp_sources

    ao = make_source(tmp_path / "ao", tile=WEST, textures=(LAND_W,))
    assert osxp_sources(home) == []  # a start has AutoOrtho's alone
    pack = tmp_path / "pack"  # the one Stream sets up below
    set_up([ao], pack, log=quiet)
    download(home, host, WEST)
    sources = [*osxp_sources(home), ao]  # what a start takes now
    assert sources[0] == meshstore.mesh_dir(home, "eur")
    held = start_held(sources, pack, xplane_running=True)
    assert pack_to_redo(sources, pack, held=held)  # X-Plane open: refused (session.refuse_redo)
    st = Stream(home, tmp_path, host, after=[ao])  # X-Plane closed
    try:
        assert not st.dsf(WEST).exists() and st.s.region.owner(WEST) == 0
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        st.make(WEST)
        assert st.dsf(WEST).read_bytes() == b"XPLNEDSF"
    finally:
        st.close()


@pytest.mark.parametrize("xplane_open", [True, False], ids=["X-Plane open", "X-Plane closed"])
def test_a_pack_set_up_before_its_claims_were_recorded_held_its_disk_s_squares_alone(
    tmp_path: Path, home: Path, host: MeshHost, xplane_open: bool
) -> None:
    """A pack set up by a Live that recorded no claims: its regions of Live's own mesh hold the
    squares on their disks alone, AutoOrtho's DSF on a square Live's list offers and its disk
    lacks, X-Plane open or closed; closed, the start records the claims, the pack not set up
    again."""
    from orthostudio.live.region import REGION_MARKER, pack_held

    ao = make_source(tmp_path / "ao", tile=WEST, textures=(LAND_W,))
    theirs = (ao / dsf_rel_path(*WEST)).read_bytes()
    Stream(home, tmp_path, host, after=[ao]).close()
    marker = tmp_path / "pack" / REGION_MARKER
    meta = json.loads(marker.read_text())
    del meta["held"]
    marker.write_text(json.dumps(meta))
    st = Stream(home, tmp_path, host, after=[ao], xplane_open=xplane_open)
    try:
        assert st.s.region.owner(WEST) == 1
        assert st.s.region.dsf_of(WEST).read_bytes() == theirs
        if not xplane_open:
            assert pack_held(st.pack) == {str(st.folder): frozenset()}  # recorded now
            assert not to_redo(st.sources, st.pack)
    finally:
        st.close()


def test_the_folders_compared_with_live_s_squares_read_the_pack_s_claims_with_x_plane_open(
    tmp_path: Path, home: Path, host: MeshHost, monkeypatch
) -> None:
    """Another tool's folder on a square Live's region downloaded since the pack was set up: with
    X-Plane open, the folders' comparison reads the claims the pack was set up with, the folder's
    mesh kept as in the pack; with X-Plane closed, Live's region holds that square, the folder left
    aside ("already")."""
    from tests.test_live_other_mesh import mesh

    from orthostudio.live import scenery
    from orthostudio.live.pack import default_pack_dir
    from orthostudio.live.scenery import _given_by, read_folders

    live = meshstore.mesh_dir(home, "eur")
    folder = tmp_path / "Alps"
    alps = mesh(folder / "z_ao_alps", squares=(EAST,))
    download(home, host, WEST)
    set_up([live], default_pack_dir(), log=quiet)  # Live's region holding WEST alone
    download(home, host, EAST)  # since

    def found(running: bool):
        monkeypatch.setattr(scenery, "xplane_running", lambda: running)
        read = read_folders([folder], [live], scenery.live_held(home, default_pack_dir()))
        return _given_by([folder], read, ()).folders[0].found

    assert found(True).meshes == [alps]
    assert found(False).refused == [("z_ao_alps", "already")]


def test_a_start_with_x_plane_open_goes_on_the_pack_s_claims_when_a_download_moves_a_square(
    tmp_path: Path, monkeypatch
) -> None:
    """Through a whole start (``session.prepare``): the pack set up while Live's region held EAST
    alone, AutoOrtho's DSF on WEST, then WEST downloaded. With X-Plane open the start is accepted
    on the claims the pack was set up with, the pack as it was; with X-Plane closed the next start
    sets it up again, Live's square then."""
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
    download(root, host, EAST)
    set_up([live, ao], pack, log=quiet)
    assert ground_of(pack, WEST).read_bytes() == theirs
    download(root, host, WEST)  # since
    monkeypatch.setattr(osxpregions, "shipped_host", lambda: (MESH_URL, "token"))
    monkeypatch.setattr(meshstore, "client", lambda token="": host.client())
    monkeypatch.setattr(
        scenery, "default_meshes", lambda xp, other=None, mesh=None: Meshes([live, ao], {})
    )
    session.prepare(options, log=quiet)  # X-Plane open: accepted
    assert ground_of(pack, WEST).read_bytes() == theirs  # as the pack was set up
    monkeypatch.setattr(session, "xplane_running", lambda: False)
    monkeypatch.setattr(scenery, "xplane_running", lambda: False)
    session.prepare(options, log=quiet)
    assert ground_of(pack, WEST).read_bytes() == b"XPLNEDSF"  # Live's: set up again


def test_a_start_after_the_update_says_it_converts_the_region_and_counts_each_step(
    tmp_path: Path, monkeypatch
) -> None:
    """Through a whole start (``session.prepare``) after the update, X-Plane closed: a region a
    released Live installed from zips is converted, the pack set up from it again. The window says
    the conversion alone, naming the region, never a region installed or updated for the set-up
    that follows it, and counts each step to its end; then the start's next steps."""
    from live_helpers import under_x_plane
    from orthostudio.live import osxpregions, scenery
    from orthostudio.live.startwork import StartWork

    class Seen(StartWork):
        def __init__(self) -> None:
            super().__init__()
            self.causes: list = []
            self.steps: list = []

        def said(self, why: str, regions: list[str]) -> None:
            self.causes.append((why, regions))
            super().said(why, regions)

        def begin(self, step: str, region: str, total: int) -> None:
            self.steps.append([step, region, 0, total])
            super().begin(step, region, total)

        def advance(self) -> None:
            super().advance()
            self.steps[-1][2] = self.done

    pack = tmp_path / "pack"
    pack.mkdir()
    options = under_x_plane(tmp_path, monkeypatch, pack)
    host = MeshHost()
    world(host)
    root = live_root()
    live = meshstore.mesh_dir(root, "eur")
    download(root, host, WEST, EAST)
    # as a released Live left it, and its pack: one list for the piece of 28 squares, a marker of
    # zips
    lists = live / meshstore.TERRAIN_LISTS
    names = [n for f in sorted(lists.glob("*.txt")) for n in f.read_text().split()]
    for f in lists.glob("*.txt"):
        f.unlink()
    (lists / "z_osxp_eur_+40+000.txt").write_text("\n".join(names) + "\n")
    zips = {f"eur/{MESH_WORLD}/zips/z_osxp_eur_+40+000.zip": "sha"}
    meshstore.write_marker(live, {"id": "eur", "zips": zips})
    set_up([live], pack, log=quiet)
    monkeypatch.setattr(osxpregions, "shipped_host", lambda: (MESH_URL, "token"))
    monkeypatch.setattr(meshstore, "client", lambda token="": host.client())
    monkeypatch.setattr(
        scenery, "default_meshes", lambda xp, other=None, mesh=None: Meshes([live], {})
    )
    monkeypatch.setattr(session, "xplane_running", lambda: False)
    monkeypatch.setattr(scenery, "xplane_running", lambda: False)
    options.work = work = Seen()
    session.prepare(options, log=quiet)
    assert work.causes == [("update", ["z_osxp_eur"])]
    assert [step[:2] for step in work.steps] == [
        ["convert", "z_osxp_eur"],
        ["list", "z_osxp_eur"],
        ["setup", ""],
    ]
    assert work.steps[0][3] == 2  # its two squares
    assert all(done == total for _, _, done, total in work.steps)
    assert work.snapshot() is None  # done: the window says the start's next steps
    assert meshstore.squares_of(live).keys() == {W, E}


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
    # set up again: refused while X-Plane runs (session.refuse_redo, as a start), and else
    # nothing set aside left behind once the command ends
    monkeypatch.setattr(session, "xplane_running", lambda: True)
    (pack / ".terrain-old-1").mkdir()  # what a start that stopped set aside
    refused = runner.invoke(cli.app, [*args, "--force"])
    assert refused.exit_code == 1 and "must be set up again" in refused.output
    assert not (pack / ".terrain-old-1").exists()  # removed all the same
    monkeypatch.setattr(session, "xplane_running", lambda: False)
    (pack / "terrain" / f"{LAND_W}.ter").write_text("made in a flight")
    done = runner.invoke(cli.app, [*args, "--force"])
    assert done.exit_code == 0, done.output
    assert not list(pack.glob(".terrain-old-*")) and not any((pack / "terrain").iterdir())
    asked: list[dict] = []
    real = scenery.other_mesh_found

    def found(*args, **kwargs):
        asked.append(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(scenery, "other_mesh_found", found)
    monkeypatch.setattr(
        scenery, "default_meshes", lambda xp, other=None, mesh=None: Meshes([ao], {})
    )
    other = tmp_path / "other pack"
    done = runner.invoke(cli.app, ["setup", "--xplane", str(xp), "--pack", str(other)])
    assert done.exit_code == 0, done.output
    assert asked[0]["pack"] == other and sources_of_pack(other) == [ao]


def test_a_new_world_offering_a_square_another_mesh_gave_moves_it_once_downloaded(
    tmp_path: Path, home: Path
) -> None:
    """A new world on the host offers a square AutoOrtho's region gave the pack: its list alone
    moves nothing, AutoOrtho's DSF kept there, the pack not set up again; the square downloaded,
    the next start with X-Plane closed sets the pack up again, Live's mesh there."""
    host = MeshHost()
    host.world({E: mesh_files(EAST)})
    ao = make_source(tmp_path / "ao", tile=WEST, textures=(LAND_W,))
    theirs = (ao / dsf_rel_path(*WEST)).read_bytes()
    Stream(home, tmp_path, host, after=[ao]).close()
    host.world({W: mesh_files(WEST), E: mesh_files(EAST)}, world="2026-12-20")
    st = Stream(home, tmp_path, host, after=[ao])  # the new world's list read
    try:
        assert st.s.region.owner(WEST) == 1 and not to_redo(st.sources, st.pack)
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        st.make(WEST)
        assert st.dsf(WEST).read_bytes() == theirs
    finally:
        st.close()
    download(home, host, WEST)
    st = Stream(home, tmp_path, host, after=[ao])
    try:
        assert not st.dsf(WEST).exists() and st.s.region.owner(WEST) == 0
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
        st.make(WEST)
        assert st.dsf(WEST).read_bytes() == b"XPLNEDSF"
    finally:
        st.close()


def test_a_square_put_in_front_of_live_takes_the_folder_s_mesh(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """Clicked on Live's map, a folder's square wins over Live's mesh, downloaded or not: its DSF
    in the pack."""
    folder = make_source(tmp_path / "folder", tile=EAST, textures=(SEA_E,))
    download(home, host, EAST)
    st = Stream(home, tmp_path, host, after=[folder], front={EAST: folder})
    try:
        assert st.s.region.dsf_of(EAST) == folder / dsf_rel_path(*EAST)
    finally:
        st.close()


def test_a_folder_s_square_is_behind_lives_mesh_once_its_region_has_it(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """The folders are compared with the squares Live's region has on the disk, never those its
    list offers alone: a mesh whose squares Live has is left aside ("already"), unless one of
    them is put in front."""
    from tests.test_live_other_mesh import mesh

    from live_helpers import other_meshes

    Stream(home, tmp_path, host).close()  # the host's list read and kept: WEST and EAST offered
    live = meshstore.mesh_dir(home, "eur")  # none of them on the disk
    folder = tmp_path / "Alps"
    alps = mesh(folder / "z_ao_alps", squares=(EAST,))
    assert other_meshes([folder], [live]).folders[0].found.meshes == [alps]
    download(home, host, EAST)
    behind = other_meshes([folder], [live]).folders[0].found
    assert behind.meshes == [] and behind.refused == [("z_ao_alps", "already")]
    ahead = other_meshes([folder], [live], {EAST})
    assert ahead.folders[0].found.meshes == [alps] and ahead.front == {EAST: alps}


def test_squares_added_merge_in_and_a_square_replaced_sets_the_pack_up_again(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """Live's region judged by its marker, never its folders' times: squares come (a region's
    download), the pack merged into at the next start; a square put in place again at a start sets
    it up again; the region gone too."""
    st = Stream(home, tmp_path, host)
    st.close()
    download(home, host, WEST)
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
    """``min_live`` above this Live: the window's lists of regions (``control.mesh_lists``) are
    none, so nothing is downloaded, and what is on the disk flies. Live's own mesh a start takes is
    the regions on the disk alone, never the host's regions, whatever the host says."""
    from orthostudio.live import osxpregions
    from orthostudio.live.control import mesh_lists
    from orthostudio.live.scenery import osxp_sources

    h = MeshHost()
    h.world({W: mesh_files(WEST)}, min_live="99.0.0")
    monkeypatch.setattr(osxpregions, "shipped_host", lambda: (MESH_URL, "token"))
    monkeypatch.setattr(meshstore, "client", lambda token="": h.client())
    top, lists = mesh_lists(home)
    assert top.too_old() and lists == {}
    assert osxp_sources(home) == []
    h.world({W: mesh_files(WEST)})
    top, lists = mesh_lists(home)
    assert not top.too_old() and W in lists["eur"]
    assert osxp_sources(home) == []  # the host's regions: none on the disk
    h.down = True
    top, lists = mesh_lists(home)  # the copies kept stand in
    assert not top.too_old() and W in lists["eur"]
    h.down = False
    download(home, h, WEST)
    h.world({W: mesh_files(WEST)}, min_live="99.0.0")
    top, lists = mesh_lists(home)
    assert top.too_old() and lists == {}
    assert osxp_sources(home) == [meshstore.mesh_dir(home, "eur")]  # what is on the disk flies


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
    prepared = SimpleNamespace(
        xplane=xp,
        covered={EAST: "theirs"},
        drawn={(49, 8)},
        sources=[],
        other_overlays=[],
        chosen_overlays=[],
    )
    of = session._overlay_of(prepared, session.Options(overlays="auto"))
    assert of(WEST) == (store / dsf_rel_path(*WEST), session.overlay_dir() / dsf_rel_path(*WEST))
    assert of((50, 8)) == (
        autoortho / dsf_rel_path(50, 8),
        session.overlay_dir() / dsf_rel_path(50, 8),
    )
    put(store, EAST, b"roads")
    assert of(EAST) is None  # the pilot's own tile
    put(store, (49, 8), b"roads")
    assert of((49, 8)) is None  # another pack draws them
    assert of((51, 8)) is None  # none has one
    assert session._overlay_of(prepared, session.Options(overlays="off"))(WEST) is None


def test_late_counts_the_textures_a_held_dsf_of_live_s_mesh_names(
    tmp_path: Path, home: Path, host: MeshHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Late counts a texture of Live's own mesh only where a DSF X-Plane holds names it, by that
    square's list, never one named by the square beside it alone; none on a square whose mesh is
    not on the disk, nor while its list cannot be read, read again next time."""
    from orthostudio.live.evict import tiles_of
    from orthostudio.live.geo import parse_texture_name

    held = {WEST, EAST}
    download(home, host, WEST)
    st = Stream(home, tmp_path, host)
    try:
        read = Path.read_text

        def read_held(self: Path, *args, **kw) -> str:
            if self.parent.name == "terrain-lists":
                raise PermissionError(13, "held by another program", str(self))
            return read(self, *args, **kw)

        monkeypatch.setattr(Path, "read_text", read_held)
        assert not st.s.shows(f"{LAND_W}.dds", held)
        monkeypatch.undo()
        assert st.s.shows(f"{LAND_W}.dds", held) and st.s.shows(f"{EDGE}.dds", held)
        beside = "23440_33776_BI16.dds"  # on WEST, its DSF not naming it
        assert tiles_of(parse_texture_name(beside)) == {WEST}
        assert not st.s.shows(beside, held)
        assert not st.s.shows(f"{SEA_E}.dds", held)  # EAST not on the disk
    finally:
        st.close()
    download(home, host, EAST)
    st = Stream(home, tmp_path / "next", host)
    try:
        assert st.s.shows(f"{SEA_E}.dds", held)
        assert not st.s.shows(f"{SEA_E}.dds", {WEST})  # X-Plane holding WEST alone
    finally:
        st.close()


def test_a_square_of_live_s_mesh_loses_its_dsf_before_its_files(
    tmp_path: Path, home: Path, host: MeshHost
) -> None:
    """Taken away out of reach, a square of Live's own mesh has its DSF taken out first, alone:
    never a DSF in the pack without the files it names; where that fails (a file held open on
    Windows), its files stay, tried again later; made again, its DSF comes back last."""
    from orthostudio.live import names as names_module

    download(home, host, WEST)
    st = Stream(home, tmp_path, host)
    try:
        st.s.plan(Fix(45.5, 5.5), x_plane_there=False, starting=True)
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
    """A jump in flight (X-Plane's map, a plugin placing the aircraft): the log says on which
    squares of its window Live's mesh was not in the pack yet; nothing at a start."""
    download(home, host, WEST, EAST)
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
