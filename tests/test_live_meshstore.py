# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Live's mesh by square (orthostudio.live.meshstore): the host's entry and lists, a square's files
added any time and replaced at a start, an old region turned into squares once."""

from __future__ import annotations

import errno
import json
import os
import threading
import time
from pathlib import Path

import httpx
import pytest

from live_helpers import MeshHost as Host
from live_helpers import zipped
from orthostudio.live import meshstore
from orthostudio.live.evict import tiles_of
from orthostudio.live.geo import parse_texture_name

URL = "https://host.test"
WORLD = "2026-11-18"
SQ = "+45+005"
DSF = f"Earth nav data/+40+000/{SQ}.dsf"
TEX = "23440_33760_BI16"  # a texture on +45+005 (checked below)


def mesh_zip(dsf: bytes = b"dsf", mask: bytes = b"mask") -> bytes:
    return zipped(
        {
            DSF: dsf,
            f"terrain-lists/{SQ}.txt": f"{TEX}.ter\n{TEX}_sea_overlay.ter\n".encode(),
            f"textures/{TEX[:12]}ZL16.png": mask,
            f"night/{SQ}.png": b"grid",
        }
    )


@pytest.fixture
def host() -> Host:
    h = Host()
    h.world({SQ: {"mesh": mesh_zip(), "overlay": zipped({DSF: b"roads"})}})
    return h


def fetch(root: Path, h: Host, kinds=("mesh", "overlay")) -> list[str]:
    """The kinds of the square put in place now (those kept for the next start apart), as its
    region's marker records them."""
    folder = meshstore.mesh_dir(root, "eur")
    before = meshstore.squares_of(folder).get(SQ, {})
    with h.client() as c:
        top = meshstore.read_host(root, c, URL)
        squares = meshstore.region_list(root, top, "eur", c, URL)
        meshstore.fetch(root, top, "eur", SQ, squares[SQ], kinds, c, URL)
    after = meshstore.squares_of(folder).get(SQ, {})
    return [kind for kind, world in after.items() if before.get(kind) != world]


def test_the_texture_of_the_fixture_lies_on_its_square():
    assert (45, 5) in tiles_of(parse_texture_name(f"{TEX}.ter"))


def test_a_square_comes_whole_its_dsf_last(tmp_path: Path, host: Host, monkeypatch):
    assert fetch(tmp_path, host) == ["mesh", "overlay"]
    folder = meshstore.mesh_dir(tmp_path, "eur")
    assert (folder / DSF).read_bytes() == b"dsf"
    assert (folder / f"textures/{TEX[:12]}ZL16.png").read_bytes() == b"mask"
    assert (tmp_path / "regions" / meshstore.OVERLAYS / DSF).read_bytes() == b"roads"
    assert meshstore.squares_of(folder) == {SQ: {"mesh": WORLD, "overlay": WORLD}}
    assert all(a.startswith("OrthoStudio-XP-Live/") for a in host.agents)  # its version said
    written: list[str] = []
    real = meshstore._write_whole
    monkeypatch.setattr(
        meshstore, "_write_whole", lambda path, data: (written.append(path.name), real(path, data))
    )
    meshstore.unpack(mesh_zip(), tmp_path / "again", over=False)
    assert written[-1] == f"{SQ}.dsf"  # never a DSF before what it names


def test_a_square_there_is_not_asked_again(tmp_path: Path, host: Host):
    fetch(tmp_path, host)
    host.asked.clear()
    assert fetch(tmp_path, host) == []
    assert not any(p.endswith(".zip") for p in host.asked)


def test_soft_banks_later_bring_the_river_masks_alone(tmp_path: Path):
    h = Host()
    rivers = zipped({f"rivers/textures/{TEX[:12]}ZL16.png": b"river"})
    h.world({SQ: {"mesh": mesh_zip(), "rivers": rivers}})
    assert fetch(tmp_path, h, kinds=("mesh",)) == ["mesh"]
    assert fetch(tmp_path, h, kinds=("mesh", "rivers")) == ["rivers"]
    folder = meshstore.mesh_dir(tmp_path, "eur")
    assert (folder / f"rivers/textures/{TEX[:12]}ZL16.png").read_bytes() == b"river"


def test_a_file_already_there_is_never_written_over_by_a_download(tmp_path: Path, host: Host):
    folder = meshstore.mesh_dir(tmp_path, "eur")
    mask = folder / f"textures/{TEX[:12]}ZL16.png"
    mask.parent.mkdir(parents=True)
    mask.write_bytes(b"a neighbour's, the same mask")
    fetch(tmp_path, host)
    assert mask.read_bytes() == b"a neighbour's, the same mask"


def test_a_newer_file_waits_for_the_next_start(tmp_path: Path, host: Host):
    fetch(tmp_path, host)
    folder = meshstore.mesh_dir(tmp_path, "eur")
    newer = "2026-12-20"
    host.world(
        {SQ: {"mesh": mesh_zip(b"new dsf", b"new mask"), "overlay": zipped({DSF: b"roads"})}},
        world=newer,
        since={(SQ, "overlay"): WORLD},
    )
    assert fetch(tmp_path, host) == []  # nothing put in place now; the overlay did not change
    assert (folder / DSF).read_bytes() == b"dsf"  # X-Plane may be reading it
    pending = meshstore.next_file(tmp_path, "eur", SQ, "mesh")
    assert pending.exists() and meshstore.waiting(tmp_path, "eur") == 1
    host.asked.clear()
    assert fetch(tmp_path, host) == []  # kept: never downloaded again
    assert not any(p.endswith(".zip") for p in host.asked)
    meshstore.settle(tmp_path, log=lambda _: None)  # a start with X-Plane not running
    assert (folder / DSF).read_bytes() == b"new dsf"
    assert meshstore.squares_of(folder)[SQ] == {"mesh": newer, "overlay": WORLD}
    assert not pending.exists() and not meshstore.read_marker(folder).get("waiting")


def test_newer_files_put_in_place_are_counted_square_by_square(tmp_path: Path, host: Host):
    """A start with newer files says so for the window (``startwork.NEWER``), its regions by
    folder, and counts the squares put in place, a square's files counted once."""
    from orthostudio.live.startwork import INSTALL, NEWER, StartWork

    def run() -> None:
        with host.client() as c:
            meshstore.Download(tmp_path, "eur", ("mesh", "overlay"), url=URL, client=c).run()

    other = "+46+005"
    roads = zipped({DSF: b"roads"})
    host.world({SQ: {"mesh": mesh_zip(), "overlay": roads}, other: {"mesh": mesh_zip()}})
    run()
    newer = {"mesh": mesh_zip(b"new dsf"), "overlay": zipped({DSF: b"new roads"})}
    host.world({SQ: newer, other: {"mesh": mesh_zip(b"new dsf")}}, world="2026-12-20")
    run()
    assert meshstore.waiting(tmp_path, "eur") == 3  # three files, two squares
    work = StartWork()
    meshstore.settle(tmp_path, log=lambda _: None, work=work)
    said = work.snapshot()
    assert said is not None
    assert (said["why"], said["regions"]) == (NEWER, ["z_osxp_eur"])
    assert (said["step"], said["region"], said["done"], said["total"]) == (
        INSTALL,
        "z_osxp_eur",
        2,
        2,
    )
    assert meshstore.waiting(tmp_path, "eur") == 0


def test_an_update_puts_its_own_newer_files_in_place_as_it_ends_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """An Update ending with Live stopped and X-Plane closed puts its region's newer files in place
    at once, its phase ``installing`` meanwhile with its squares counted, then ``done``; another
    region's newer files, kept from an update that ended with X-Plane open, wait for the next
    start."""
    host, newer, far = Host(), "2026-12-20", "+40-100"

    def run(region: str, may_settle: bool) -> meshstore.Download:
        with host.client() as c:
            download = meshstore.Download(
                tmp_path, region, ("mesh",), url=URL, client=c, may_settle=lambda: may_settle
            )
            download.run()
        return download

    host.world({SQ: {"mesh": mesh_zip()}})
    run("eur", False)
    host.world({SQ: {"mesh": mesh_zip(b"new dsf")}}, world=newer)
    run("eur", False)  # X-Plane open as it ended: kept
    host.world({far: {"mesh": zipped({"x.dsf": b"old"})}}, region="na")
    run("na", False)
    host.world({far: {"mesh": zipped({"x.dsf": b"new"})}}, world=newer, region="na")
    phases: list[str] = []
    real = meshstore.install_newer

    def install_newer(root, region, log, work):
        phases.append(download.snapshot()["phase"])
        real(root, region, log, work)

    monkeypatch.setattr(meshstore, "install_newer", install_newer)
    with host.client() as c:
        download = meshstore.Download(
            tmp_path, "na", ("mesh",), url=URL, client=c, may_settle=lambda: True
        )
        assert download.run().phase == "done"
    assert phases == ["installing"]
    done = download.snapshot()
    assert (done["installed"], done["to_install"]) == (1, 1)  # its own square alone
    assert (meshstore.mesh_dir(tmp_path, "na") / "x.dsf").read_bytes() == b"new"
    assert meshstore.waiting(tmp_path, "eur") == 1  # the other region's, for the next start
    assert (meshstore.mesh_dir(tmp_path, "eur") / DSF).read_bytes() == b"dsf"


def test_a_kept_file_takes_the_world_it_came_from(tmp_path: Path, host: Host):
    """A file kept for the next start is recorded at the world it was downloaded from, whatever
    list the start reads then: a newer world published meanwhile leaves it due."""
    fetch(tmp_path, host)
    host.world({SQ: {"mesh": mesh_zip(b"new dsf")}}, world="2026-12-20")
    fetch(tmp_path, host, kinds=("mesh",))
    host.world({SQ: {"mesh": mesh_zip(b"newest dsf")}}, world="2027-01-20")
    with host.client() as c:
        meshstore.read_host(tmp_path, c, URL)
        meshstore.region_list(tmp_path, meshstore.read_host(tmp_path, c, URL), "eur", c, URL)
    meshstore.settle(tmp_path, log=lambda _: None)
    folder = meshstore.mesh_dir(tmp_path, "eur")
    assert meshstore.squares_of(folder)[SQ]["mesh"] == "2026-12-20"
    assert fetch(tmp_path, host, kinds=("mesh",)) == []  # the newest kept for the next start
    assert meshstore.waiting(tmp_path, "eur") == 1


def test_install_or_update_takes_what_the_disk_lacks_or_has_older(tmp_path: Path, host: Host):
    """A region's Install or Update downloads the squares the disk lacks and those on it whose
    files the list changed since, never one current: one download for both buttons."""
    other = "+46+005"
    host.world({SQ: {"mesh": mesh_zip()}, other: {"mesh": zipped({"x.txt": b"x"})}})
    fetch(tmp_path, host, kinds=("mesh",))  # SQ on the disk, current

    def run() -> meshstore.Progress:
        with host.client() as c:
            return meshstore.Download(tmp_path, "eur", ("mesh",), url=URL, client=c).run()

    assert run().squares == 1  # the other one alone
    assert other in meshstore.squares_of(meshstore.mesh_dir(tmp_path, "eur"))
    assert run().squares == 0
    host.world(
        {SQ: {"mesh": mesh_zip(b"new dsf")}, other: {"mesh": zipped({"x.txt": b"x"})}},
        world="2026-12-20",
        since={(other, "mesh"): WORLD},
    )
    assert run().squares == 1  # SQ's newer mesh, kept for the next start
    assert meshstore.waiting(tmp_path, "eur") == 1


def test_a_region_s_download_tries_its_list_again_where_the_host_fails_a_moment(
    tmp_path: Path, host: Host, monkeypatch
):
    """The region's list answering 503 once, as a square's file may: the download tries it again
    after a moment, as its squares' files, then downloads the region."""
    monkeypatch.setattr(meshstore, "RETRY_S", 0.01)
    with host.client() as c:
        meshstore.read_host(tmp_path, c, URL)
    listed = next(p for p in host.files if p.endswith("squares.json"))
    host.answers[f"/{listed}"] = 503

    real = host.client

    def client():
        c = real()
        sent = c.send

        def send(request, **kwargs):
            answer = sent(request, **kwargs)
            if request.url.path == f"/{listed}":
                host.answers.pop(request.url.path, None)  # once
            return answer

        c.send = send
        return c

    with client() as c:
        progress = meshstore.Download(tmp_path, "eur", ("mesh",), url=URL, client=c).run()
    assert progress.phase == "done" and progress.squares == 1
    assert host.asked.count(f"/{listed}") == 2  # the 503, then the list


def slow_client(host: Host, on_zip=lambda n: None):
    """The host's client, each square's file taking 50 ms, with the most asked at once (``most``),
    whether each was asked from a thread a quit does not wait for (``daemon``), and ``on_zip``
    told how many were asked before each."""
    c, lock = host.client(), threading.Lock()
    state = {"now": 0, "most": 0, "asked": 0, "daemon": set()}
    sent = c.send

    def send(request, **kwargs):
        if not request.url.path.endswith(".zip"):
            return sent(request, **kwargs)
        with lock:
            on_zip(state["asked"])
            state["asked"] += 1
            state["now"] += 1
            state["most"] = max(state["most"], state["now"])
            state["daemon"].add(threading.current_thread().daemon)
        try:
            time.sleep(0.05)
            return sent(request, **kwargs)
        finally:
            with lock:
                state["now"] -= 1

    c.send = send
    return c, state


def some_squares(host: Host, n: int = 20) -> list[str]:
    squares = [f"+{45 + i // 100}{i % 100:+04d}" for i in range(n)]
    host.world({sq: {"mesh": zipped({f"{sq}.txt": b"x"})} for sq in squares})
    return squares


def zip_of(host: Host, square: str) -> str:
    return "/" + next(p for p in host.files if square in p and p.endswith(".zip"))


@pytest.mark.parametrize(
    ("line", "widths"),
    [
        (10e6, [4, 8, 16, 8, 8]),  # full at 10 MB/s: 16 did not pay, back to 8 for good
        (None, [4, 8, 16, 32, 64, 64]),  # a fibre: up to the guard
    ],
)
def test_the_squares_at_once_grow_until_the_line_is_full(line, widths) -> None:
    """The squares at once double while the pace grows, and go back to the last number that paid
    once it no longer does, never more than the guard. Each square here 2 MB/s."""
    ramp, now, done, seen = meshstore.Ramp(0.0), 0.0, 0.0, []
    for _ in widths:
        pace = ramp.width * 2e6 if line is None else min(ramp.width * 2e6, line)
        now += meshstore.RAMP_WINDOW_S
        done += pace * meshstore.RAMP_WINDOW_S
        ramp.update(int(done), now)
        seen.append(ramp.width)
    assert seen == widths


def test_a_region_s_squares_come_several_at_once(tmp_path: Path, monkeypatch):
    """A real download, up to eight squares at once: each square recorded, each in a thread a
    quit does not wait for (the app's quit waits control.DOWNLOAD_STOP_S at most)."""
    monkeypatch.setattr(meshstore, "RAMP_START", 8)
    monkeypatch.setattr(meshstore, "RAMP_MOST", 8)
    host = Host()
    squares = some_squares(host, 40)
    c, state = slow_client(host)
    with c:
        progress = meshstore.Download(tmp_path, "eur", ("mesh",), url=URL, client=c).run()
    assert progress.phase == "done" and progress.squares_done == 40
    assert 1 < state["most"] <= 8 and state["daemon"] == {True}
    assert sorted(meshstore.squares_of(meshstore.mesh_dir(tmp_path, "eur"))) == squares


def test_a_square_failing_or_a_stop_starts_no_other_and_the_next_goes_on(tmp_path: Path):
    """A square whose file is missing fails the download: the squares not started never start,
    those under way end theirs. Its Stop the same: cancelled, and the next download takes only
    what did not come."""
    host = Host()
    squares = some_squares(host)
    host.answers[zip_of(host, squares[0])] = 404
    c, state = slow_client(host)
    with c:
        progress = meshstore.Download(tmp_path, "eur", ("mesh",), url=URL, client=c).run()
    assert progress.phase == "failed" and state["asked"] < 20
    host.answers.clear()
    download = meshstore.Download(tmp_path, "eur", ("mesh",), url=URL, client=None)
    c, state = slow_client(host, on_zip=lambda n: n == 6 and download.cancel())
    download.client = c
    with c:
        progress = download.run()
    assert progress.phase == "cancelled" and state["asked"] < 20
    came = len(meshstore.squares_of(meshstore.mesh_dir(tmp_path, "eur")))
    with host.client() as c:
        progress = meshstore.Download(tmp_path, "eur", ("mesh",), url=URL, client=c).run()
    assert progress.phase == "done" and progress.squares == 20 - came


def test_a_stop_on_the_last_squares_and_a_failure_beside_a_retry_are_said_at_once(
    tmp_path: Path,
):
    """The Stop with no square left to start, one under way waiting to try again (the host
    answering 503): cancelled at once, never « done » with a square short. A square missing while
    another waits to try again: failed at once, in the missing one's words."""
    host = Host()
    squares = some_squares(host, 2)
    host.answers[zip_of(host, squares[1])] = 503
    download = meshstore.Download(tmp_path, "eur", ("mesh",), url=URL, client=None)
    c, _ = slow_client(host, on_zip=lambda n: n == 1 and download.cancel())
    download.client = c
    t0 = time.monotonic()
    with c:
        progress = download.run()
    assert progress.phase == "cancelled" and progress.squares_done < 2
    assert time.monotonic() - t0 < meshstore.RETRY_S / 2
    host.answers[zip_of(host, squares[0])] = 404
    again = tmp_path / "again"  # both squares to download
    c, _ = slow_client(host)
    t0 = time.monotonic()
    with c:
        progress = meshstore.Download(again, "eur", ("mesh",), url=URL, client=c).run()
    assert progress.phase == "failed" and progress.error == "the server answered HTTP 404"
    assert time.monotonic() - t0 < meshstore.RETRY_S / 2


def test_a_file_put_in_place_whose_delete_was_refused_is_never_put_in_place_again(
    tmp_path: Path, host: Host
):
    """A file put in place at a start whose delete Windows refused (another program holding it):
    its marker waits for it no more, so the next start deletes it, never laying it again over
    what came since."""
    fetch(tmp_path, host)
    folder = meshstore.mesh_dir(tmp_path, "eur")
    host.world({SQ: {"mesh": mesh_zip(b"new dsf")}}, world="2026-12-20")
    fetch(tmp_path, host, kinds=("mesh",))
    pending = meshstore.next_file(tmp_path, "eur", SQ, "mesh")
    left = pending.read_bytes()
    meshstore.settle(tmp_path, log=lambda _: None)
    pending.write_bytes(left)  # its delete refused
    (folder / DSF).write_bytes(b"newer dsf")  # what came since
    meshstore.settle(tmp_path, log=lambda _: None)
    assert (folder / DSF).read_bytes() == b"newer dsf" and not pending.exists()


def test_a_file_windows_will_not_replace_waits_whole_for_the_next_start(
    tmp_path: Path, host: Host, monkeypatch
):
    """Windows refusing a rename (another program holding the file) stops the region's files
    where they are: the square's file kept, its marker unchanged; the next start finishes it."""
    fetch(tmp_path, host)
    folder = meshstore.mesh_dir(tmp_path, "eur")
    host.world({SQ: {"mesh": mesh_zip(b"new dsf", b"new mask")}}, world="2026-12-20")
    fetch(tmp_path, host, kinds=("mesh",))

    def held(src, dst):
        raise PermissionError(13, "The process cannot access the file")

    monkeypatch.setattr(meshstore, "replace", held)
    said = []
    meshstore.settle(tmp_path, log=said.append)
    assert "wait for the next start" in said[-1]
    assert (folder / DSF).read_bytes() == b"dsf"
    assert meshstore.squares_of(folder)[SQ]["mesh"] == WORLD and meshstore.waiting(tmp_path, "eur")
    monkeypatch.undo()
    meshstore.settle(tmp_path, log=lambda _: None)
    assert (folder / DSF).read_bytes() == b"new dsf"
    assert meshstore.squares_of(folder)[SQ]["mesh"] == "2026-12-20"


def test_a_kept_file_that_does_not_unpack_never_stops_the_start(tmp_path: Path, host: Host):
    """A file kept for the next start cut short or damaged (a power cut, a failing disk): the start
    says it, deletes it and goes on with the other regions; its square keeps its file, which the
    region's Update downloads again."""
    fetch(tmp_path, host)
    folder = meshstore.mesh_dir(tmp_path, "eur")
    host.world({SQ: {"mesh": mesh_zip(b"new dsf")}}, world="2026-12-20")
    fetch(tmp_path, host, kinds=("mesh",))
    pending = meshstore.next_file(tmp_path, "eur", SQ, "mesh")
    pending.write_bytes(b"not a zip")
    other = meshstore.next_file(tmp_path, "usa", "+40-075", "mesh")
    other.parent.mkdir(parents=True)
    other.write_bytes(b"neither")
    said: list[str] = []
    meshstore.settle(tmp_path, log=said.append)
    assert any("does not unpack" in line for line in said)
    assert not pending.exists() and not other.exists()
    assert (folder / DSF).read_bytes() == b"dsf"
    assert meshstore.squares_of(folder)[SQ]["mesh"] == WORLD
    assert not meshstore.read_marker(folder).get("waiting")
    assert fetch(tmp_path, host, kinds=("mesh",)) == []  # downloaded again, kept for a start
    meshstore.settle(tmp_path, log=lambda _: None)
    assert (folder / DSF).read_bytes() == b"new dsf"


def test_a_new_file_windows_refuses_is_tried_again_adding_only(
    tmp_path: Path, host: Host, monkeypatch
):
    """A refused rename in a region's download leaves the square unrecorded, its DSF never there
    without what it names; the next try adds what is missing."""
    real = meshstore.replace

    def held_dsf(src, dst):
        if str(dst).endswith(".dsf"):
            raise PermissionError(13, "The process cannot access the file")
        real(src, dst)

    monkeypatch.setattr(meshstore, "replace", held_dsf)
    with pytest.raises(PermissionError):
        fetch(tmp_path, host, kinds=("mesh",))
    folder = meshstore.mesh_dir(tmp_path, "eur")
    assert not (folder / DSF).exists() and meshstore.squares_of(folder) == {}
    assert (folder / f"textures/{TEX[:12]}ZL16.png").exists()
    monkeypatch.undo()
    assert fetch(tmp_path, host, kinds=("mesh",)) == ["mesh"]
    assert (folder / DSF).read_bytes() == b"dsf"


def test_a_start_takes_away_the_masks_no_square_names(tmp_path: Path, host: Host):
    fetch(tmp_path, host)
    folder = meshstore.mesh_dir(tmp_path, "eur")
    orphan = folder / "textures" / "1_2_ZL16.png"
    orphan.write_bytes(b"of a texture gone")
    assert meshstore.prune(folder) == 1
    assert not orphan.exists() and (folder / f"textures/{TEX[:12]}ZL16.png").exists()
    orphan.write_bytes(b"again")
    (folder / meshstore.TERRAIN_LISTS / "+47+012.txt").mkdir()  # a list that cannot be read
    assert meshstore.prune(folder) == 0 and orphan.exists()  # nothing taken then


def test_a_folder_without_masks_has_none_of_its_lists_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    folder = tmp_path / "z_xplane_mesh"
    (folder / meshstore.TERRAIN_LISTS).mkdir(parents=True)
    (folder / meshstore.TERRAIN_LISTS / "+47+011.txt").write_text("1_2_BI16_sea_overlay.ter\n")
    (folder / "textures").mkdir()
    (folder / "textures" / "water_transition.png").write_bytes(b"png")
    read = []
    monkeypatch.setattr(meshstore, "masks_of", lambda name: read.append(name) or ())
    assert meshstore.prune(folder) == 0 and read == []


@pytest.mark.parametrize(
    "spoil",
    [
        lambda d: d[: len(d) // 2],  # cut short
        lambda d: d[:-1] + b"x",  # another fingerprint
    ],
)
def test_a_damaged_file_writes_nothing(tmp_path: Path, host: Host, spoil):
    path = f"eur/{WORLD}/squares/{SQ}.zip"
    host.files[path] = spoil(host.files[path])
    with pytest.raises(meshstore.HostError, match="damaged"):
        fetch(tmp_path, host)
    folder = meshstore.mesh_dir(tmp_path, "eur")
    assert not (folder / DSF).exists() and meshstore.squares_of(folder) == {}


def test_a_missing_file_and_a_host_down(tmp_path: Path, host: Host):
    del host.files[f"eur/{WORLD}/squares/{SQ}.zip"]
    with pytest.raises(httpx.HTTPStatusError):
        fetch(tmp_path, host)
    host.down = True
    with pytest.raises(httpx.ConnectError):
        fetch(tmp_path, host)  # the entry and the list kept stand in; the file cannot come


def test_the_entry_kept_stands_in_and_says_why_without_one(tmp_path: Path, host: Host):
    with host.client() as c:
        first = meshstore.read_host(tmp_path, c, URL)
    host.down = True
    with host.client() as c:
        assert meshstore.read_host(tmp_path, c, URL) == first
        with pytest.raises(meshstore.HostError, match="could not be reached"):
            meshstore.read_host(tmp_path / "other", c, URL)


def test_the_entry_s_min_live_is_read_first_and_new_fields_left_aside(tmp_path: Path, host: Host):
    """A field a newer host adds, in the entry or a list, never refuses them (nor hides the
    « too old » behind the copy kept); ``min_live`` is read before anything else, so that a Live
    too old for an entry it cannot read says so all the same."""
    top = json.loads(host.files[meshstore.ENTRY])
    top["regions"]["eur"]["signed"] = "a field of a later format"
    host.files[meshstore.ENTRY] = json.dumps(top).encode()
    with host.client() as c:
        read = meshstore.read_host(tmp_path, c, URL)
        assert read.lists["eur"].path.endswith("squares.json") and not read.too_old()
        assert "+45+005" in meshstore.region_list(tmp_path, read, "eur", c, URL)
    top["min_live"] = "99.0.0"
    top["regions"] = "a shape of a later format"
    host.files[meshstore.ENTRY] = json.dumps(top).encode()
    with host.client() as c:
        read = meshstore.read_host(tmp_path, c, URL)
    assert read.too_old() and read.lists == {}
    assert read.too_old("98.9.9") and not read.too_old("99.0.0") and not read.too_old("99.10.1")


@pytest.mark.parametrize("code", [errno.ENOSPC, errno.EACCES, errno.EROFS, errno.EIO])
def test_our_disk_refusing_is_never_waited_out(code: int):
    """Full, read-only, without rights or failing: our side, neither the host failing a moment
    (waited out) nor the file's own: a region's download stops at once."""
    assert meshstore.failure(OSError(code, os.strerror(code))) is None


def test_a_full_disk(tmp_path: Path, host: Host, monkeypatch):
    monkeypatch.setattr(meshstore, "SPARE_BYTES", 10**18)
    with pytest.raises(meshstore.HostError, match="full"):
        fetch(tmp_path, host)


def test_a_name_leaving_its_folder_is_refused(tmp_path: Path):
    with pytest.raises(meshstore.HostError, match="leaves"):
        meshstore.unpack(zipped({"../escaped.txt": b"x"}), tmp_path / "r", over=False)
    assert not (tmp_path / "escaped.txt").exists()


def old_region(root: Path, zips: dict) -> Path:
    """A region as a released Live installed it from zips of 28 squares."""
    folder = meshstore.mesh_dir(root, "eur")
    (folder / "Earth nav data" / "+40+000").mkdir(parents=True)
    (folder / DSF).write_bytes(b"dsf")
    (folder / "terrain-lists").mkdir()
    (folder / "terrain-lists" / "z_osxp_eur_+45+005.txt").write_text(
        f"{TEX}.ter\n{TEX}_sea_overlay.ter\n9_9_BI16.ter\n"
    )
    (folder / meshstore.MARKER).write_text(json.dumps({"id": "eur", "zips": zips}))
    return folder


def test_an_old_region_turned_into_squares_once(tmp_path: Path, host: Host):
    """A region a released Live installed from zips: nothing comes into it until a start with
    X-Plane not running reads it by square, once, at the world of its zips."""
    folder = old_region(tmp_path, {f"eur/{WORLD}/zips/z_osxp_eur_+45+005.zip": "sha"})
    with pytest.raises(meshstore.HostError, match="next start"):
        fetch(tmp_path, host)
    assert meshstore.convert(folder, log=lambda _: None)
    assert (folder / "terrain-lists" / f"{SQ}.txt").read_text().split() == [
        f"{TEX}.ter",
        f"{TEX}_sea_overlay.ter",
    ]  # 9_9_BI16 lies on no square of the region
    assert not (folder / "terrain-lists" / "z_osxp_eur_+45+005.txt").exists()
    assert meshstore.squares_of(folder) == {SQ: {"mesh": WORLD}}
    assert not meshstore.convert(folder, log=lambda _: None)  # once


def test_a_region_converted_says_nothing_at_the_next_start(tmp_path: Path):
    """The window's line of a conversion (``startwork.UPDATE``) said once: a region of today says
    nothing (the start that converts it: ``test_live_mesh_squares``)."""
    from orthostudio.live.startwork import StartWork

    old_region(tmp_path, {f"eur/{WORLD}/zips/z_osxp_eur_+45+005.zip": "sha"})
    meshstore.settle(tmp_path, log=lambda _: None)
    work = StartWork()
    meshstore.settle(tmp_path, log=lambda _: None, work=work)
    assert work.snapshot() is None


def test_a_region_laid_by_hand_is_of_the_oldest_world(tmp_path: Path):
    folder = old_region(tmp_path, {"eur/zips/z_osxp_eur_+45+005.zip": "sha"})
    meshstore.convert(folder, log=lambda _: None)
    assert meshstore.squares_of(folder) == {SQ: {"mesh": meshstore.OLDEST}}
    listed = {"mesh": meshstore.File("p", 1, "s", 1, WORLD)}
    assert meshstore.due(meshstore.squares_of(folder)[SQ], listed, ["mesh"]) == ["mesh"]


def test_a_conversion_cut_halfway_is_finished_next_time(tmp_path: Path, monkeypatch):
    folder = old_region(tmp_path, {f"eur/{WORLD}/zips/z_osxp_eur_+45+005.zip": "sha"})
    calls = []

    def cut(*a, **k):
        calls.append(1)
        raise OSError("power cut")

    monkeypatch.setattr(meshstore, "write_marker", cut)
    with pytest.raises(OSError):
        meshstore.convert(folder, log=lambda _: None)
    assert (folder / "terrain-lists" / f"{SQ}.txt").exists()  # written before the marker
    assert (folder / "terrain-lists" / "z_osxp_eur_+45+005.txt").exists()
    monkeypatch.undo()
    assert meshstore.convert(folder, log=lambda _: None)
    assert meshstore.squares_of(folder) == {SQ: {"mesh": WORLD}}
    assert sorted(p.name for p in (folder / "terrain-lists").iterdir()) == [f"{SQ}.txt"]


def test_due_compares_one_way():
    listed = {
        "mesh": meshstore.File("p", 1, "s", 1, "2026-11-18"),
        "rivers": meshstore.File("p", 1, "s", 1, "2026-12-20"),
    }
    on_disk = {"mesh": "2026-12-20", "rivers": "2026-11-18"}
    assert meshstore.due(on_disk, listed, ["mesh", "rivers", "overlay"]) == ["rivers"]
    assert meshstore.due({}, listed, ["mesh"]) == ["mesh"]
