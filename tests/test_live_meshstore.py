# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Live's mesh by square (orthostudio.live.meshstore): the host's entry and lists, a square's files
added any time and replaced at a start, an old region turned into squares once."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path

import httpx
import pytest

from orthostudio.live import meshstore
from orthostudio.live.evict import tiles_of
from orthostudio.live.geo import parse_texture_name

URL = "https://host.example"
WORLD = "2026-11-18"
SQ = "+45+005"
DSF = f"Earth nav data/+40+000/{SQ}.dsf"
TEX = "23440_33760_BI16"  # a texture on +45+005 (checked below)


def zipped(members: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return out.getvalue()


def entry(path: str, data: bytes, since: str = WORLD, unpacked: int = 0) -> dict:
    return {
        "path": path,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "unpacked": unpacked or len(data),
        "since": since,
    }


class Host:
    """A stand-in for the Worker: files by path, a count of requests, a switch to go down."""

    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.down = False
        self.asked: list[str] = []
        self.agents: set[str] = set()

    def client(self) -> httpx.Client:
        def answer(request: httpx.Request) -> httpx.Response:
            self.asked.append(request.url.path)
            self.agents.add(request.headers.get("user-agent", ""))
            if self.down:
                raise httpx.ConnectError("down", request=request)
            data = self.files.get(request.url.path.lstrip("/"))
            return httpx.Response(404) if data is None else httpx.Response(200, content=data)

        return httpx.Client(
            transport=httpx.MockTransport(answer), headers={"User-Agent": meshstore.USER_AGENT}
        )

    def world(self, squares: dict[str, dict[str, bytes]], world: str = WORLD, since=None) -> None:
        """A world of squares {square: {kind: zip bytes}} in region eur, live.json naming it."""
        listed = {}
        for square, kinds in squares.items():
            listed[square] = {}
            for kind, data in kinds.items():
                path = (
                    f"eur/overlay-squares/{square}.zip"
                    if kind == "overlay"
                    else f"eur/{world}/squares/{'rivers/' if kind == 'rivers' else ''}{square}.zip"
                )
                self.files[path] = data
                listed[square][kind] = entry(path, data, (since or {}).get((square, kind), world))
        lst = json.dumps({"format": 3, "region": "eur", "release": world, "squares": listed})
        self.files[f"eur/{world}/squares.json"] = lst.encode()
        top = {
            "format": 3,
            "min_live": "2.6.0",
            "world": world,
            "regions": {"eur": entry(f"eur/{world}/squares.json", lst.encode())},
        }
        self.files[meshstore.ENTRY] = json.dumps(top).encode()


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
    with h.client() as c:
        top = meshstore.read_host(root, c, URL)
        squares = meshstore.region_list(root, top, "eur", c, URL)
        return meshstore.fetch(root, top, "eur", SQ, squares[SQ], kinds, c, URL)


def test_the_texture_of_the_fixture_lies_on_its_square():
    assert (45, 5) in tiles_of(parse_texture_name(f"{TEX}.ter"))


def test_a_square_comes_whole_its_dsf_last(tmp_path: Path, host: Host):
    assert fetch(tmp_path, host) == ["mesh", "overlay"]
    folder = meshstore.mesh_dir(tmp_path, "eur")
    assert (folder / DSF).read_bytes() == b"dsf"
    assert (folder / f"textures/{TEX[:12]}ZL16.png").read_bytes() == b"mask"
    assert (tmp_path / "regions" / meshstore.OVERLAYS / DSF).read_bytes() == b"roads"
    assert meshstore.squares_of(folder) == {SQ: {"mesh": WORLD, "overlay": WORLD}}
    assert all(a.startswith("OrthoStudio-XP-Live/") for a in host.agents)  # its version said
    names = [n for n, _ in meshstore._members(mesh_zip())]
    assert names[-1] == DSF  # never a DSF before what it names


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


def test_a_file_already_there_is_never_written_over_in_flight(tmp_path: Path, host: Host):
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


def test_a_kept_old_mesh_is_set_aside_before_the_first_file_replaced(tmp_path: Path, host: Host):
    fetch(tmp_path, host)
    folder = meshstore.mesh_dir(tmp_path, "eur")
    host.world({SQ: {"mesh": mesh_zip(b"new dsf", b"new mask")}}, world="2026-12-20")
    fetch(tmp_path, host, kinds=("mesh",))
    meshstore.keep_old(tmp_path, "eur", True)
    meshstore.settle(tmp_path, log=lambda _: None)
    kept = tmp_path / "regions" / ".z_osxp_eur.kept"
    assert (kept / DSF).read_bytes() == b"dsf" and (folder / DSF).read_bytes() == b"new dsf"
    assert (kept / f"textures/{TEX[:12]}ZL16.png").read_bytes() == b"mask"
    assert meshstore.squares_of(kept)[SQ]["mesh"] == WORLD  # as it was, never compared again
    assert "keep_old" not in meshstore.read_marker(folder)
    assert "keep_old" not in meshstore.read_marker(kept)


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


def test_a_new_file_windows_refuses_is_tried_again_adding_only(
    tmp_path: Path, host: Host, monkeypatch
):
    """In flight a refused rename leaves the square unrecorded, its DSF never there without what it
    names; the next try adds what is missing."""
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


def test_a_live_too_old_for_the_host(tmp_path: Path, host: Host):
    with host.client() as c:
        top = meshstore.read_host(tmp_path, c, URL)
    assert not top.too_old("2.6.0") and top.too_old("2.5.0") and not top.too_old("2.10.1")


def test_a_full_disk(tmp_path: Path, host: Host, monkeypatch):
    monkeypatch.setattr(meshstore, "SPARE_BYTES", 10**18)
    with pytest.raises(meshstore.HostError, match="full"):
        fetch(tmp_path, host)


def test_a_name_leaving_its_folder_is_refused(tmp_path: Path):
    with pytest.raises(meshstore.HostError, match="leaves"):
        meshstore._place(tmp_path / "r", [("../escaped.txt", b"x")], over=False)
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


def test_an_old_region_turned_into_squares_once(tmp_path: Path):
    folder = old_region(tmp_path, {f"eur/{WORLD}/zips/z_osxp_eur_+45+005.zip": "sha"})
    assert meshstore.convert(folder, log=lambda _: None)
    assert (folder / "terrain-lists" / f"{SQ}.txt").read_text().split() == [
        f"{TEX}.ter",
        f"{TEX}_sea_overlay.ter",
    ]  # 9_9_BI16 lies on no square of the region
    assert not (folder / "terrain-lists" / "z_osxp_eur_+45+005.txt").exists()
    assert meshstore.squares_of(folder) == {SQ: {"mesh": WORLD}}
    assert not meshstore.convert(folder, log=lambda _: None)  # once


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
