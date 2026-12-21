# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The Library's Night: night textures given to a tile already built, drawn in its folder as a
build draws them, or taken out, nothing else of it changing (``night.add_night``,
``night.remove_night``), and the route ``POST /api/library/{name}/night``. Temporary folders and
fake X-Planes only."""

from __future__ import annotations

import asyncio
import errno
import os
import threading
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

import test_api_fakes as fakes
from orthostudio.api import app as api_app
from orthostudio.clouds.tasks import Tasks
from orthostudio.errors import OsxpError
from orthostudio.install import Library, default_library_path
from orthostudio.install.library import LibraryEntry
from orthostudio.live import night as live_night
from orthostudio.live import nightwork
from orthostudio.model import TileRef
from orthostudio.pipeline import night
from orthostudio.pipeline.pack import (
    PackManifest,
    night_listed,
    night_sum,
    pack_dir_name,
    pack_is_intact,
    read_manifest,
    write_manifest,
    write_pack,
)
from orthostudio.textures.ter import LUMINANCE, NIGHT_FOLDER, night_name
from test_api_fakes import client_for
from test_build_night import (
    SEA_TEX,
    TOWN_TEX,
    T,
    _dsf_dir,
    _lines,
    _photo,
    _run_night,
    _textures,
    _town,
)
from test_library_find import T as BUILT_T
from test_library_find import _built, _pack
from test_library_find import app as app  # the fixture, as test_library_find has it

anyio_backend = fakes.anyio_backend
home = fakes.home
xplane = fakes.xplane


def _built_pack(root: Path, dsf_dir: Path, **night: Any) -> Path:
    """A tile as a build writes it, without night textures unless ``night`` gives them, and its
    manifest, which says what it was built with."""
    files = write_pack(
        root, T, dsf_dir=dsf_dir, textures_dir=_textures(root), overlay_file=None, **night
    )
    pack = root / pack_dir_name(T)
    listed = {"dsf": T.dsf_relpath.as_posix(), "dsf_size": files.dsf_size, "overlay": ""}
    listed |= {"textures": files.textures, "terrain": files.terrain, "cfg": ""}
    listed |= night_listed(files.night, night.get("night_lum", 0), live_night.DRAWN)
    built = {"version": "2.5.0", "night_textures": True} if files.night else {"version": "2.5.0"}
    write_manifest(pack, T, PackManifest(T.name, "BI", 16, files=listed, built=built))
    return pack


def _add(pack: Path, lum: int = 20) -> int:
    """The Library's Night on ``pack``, the town's roads given for every square."""
    with (
        mock.patch.object(night, "global_roads", lambda gs, t: {(t.lat, t.lon): Path("x.dsf")}),
        mock.patch.object(nightwork, "roads_from", lambda *_: _town()),
        mock.patch.object(night, "grid_of", lambda tile: None),
        mock.patch.object(night, "night_files_of", lambda tile: (Path("/no-night-files"), True)),
        mock.patch.object(night, "luminance", lambda: lum),
    ):
        return night.add_night(pack, global_scenery=None, workers=1)


def _terrain(pack: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted((pack / "terrain").iterdir())}


def test_a_tile_built_without_night_gets_what_its_build_would_have_given_it(
    tmp_path: Path,
) -> None:
    """Drawn in the tile's folder, the same night textures and the same terrain files as a build
    with the box ticked; its manifest says so, keeps its date (the Library's « built on »), and
    the tile stays whole. Nothing is left of the drawing aside."""
    dsf_dir = _dsf_dir(tmp_path / "src")
    pack = _built_pack(tmp_path / "plain", dsf_dir)
    lit = _built_pack(
        tmp_path / "lit", dsf_dir, night_dir=_run_night(tmp_path / "n", dsf_dir), night_lum=20
    )
    built_on = (pack / "orthostudio.toml").stat().st_mtime_ns
    assert _add(pack) == 1
    name = night_name(_photo(TOWN_TEX))
    assert sorted(p.name for p in (pack / NIGHT_FOLDER).iterdir()) == [name]
    assert (pack / NIGHT_FOLDER / name).read_bytes() == (lit / NIGHT_FOLDER / name).read_bytes()
    assert _terrain(pack) == _terrain(lit)
    manifest = read_manifest(pack)
    assert manifest.files["night"] == 1 and manifest.files["night_lum"] == 20
    assert manifest.built["night_textures"] is True  # built again from the Library, it keeps them
    assert (pack / "orthostudio.toml").stat().st_mtime_ns == built_on
    assert pack_is_intact(pack, manifest)
    assert not [p for p in pack.iterdir() if p.name.startswith(night.ASIDE)]


def test_taken_out_the_tile_is_as_it_was_built(tmp_path: Path) -> None:
    """Removed, the night lines go first, then the night textures, and the manifest is the one the
    build wrote, word for word: a later build of the same tile finds it as it left it."""
    pack = _built_pack(tmp_path / "plain", _dsf_dir(tmp_path / "src"))
    manifest, terrain = read_manifest(pack), _terrain(pack)
    _add(pack)
    night.remove_night(pack)
    assert not (pack / NIGHT_FOLDER).exists()
    assert _terrain(pack) == terrain and _lines(pack, TOWN_TEX) == []
    assert read_manifest(pack) == manifest and pack_is_intact(pack, manifest)


def test_a_tile_built_with_night_loses_it_and_gets_it_back(tmp_path: Path) -> None:
    """A tile whose build drew its night: taken out, then given again from the Library, it holds
    the same night textures, at the strength Live has now."""
    dsf_dir = _dsf_dir(tmp_path / "src")
    pack = _built_pack(
        tmp_path / "lit", dsf_dir, night_dir=_run_night(tmp_path / "n", dsf_dir), night_lum=20
    )
    name = night_name(_photo(TOWN_TEX))
    drawn = (pack / NIGHT_FOLDER / name).read_bytes()
    night.remove_night(pack)
    gone = read_manifest(pack)
    assert "night" not in gone.files and "night_textures" not in gone.built
    assert _add(pack, lum=12) == 1
    assert (pack / NIGHT_FOLDER / name).read_bytes() == drawn
    assert _lines(pack, TOWN_TEX)[1] == "LUMINANCE 12"
    assert pack_is_intact(pack, read_manifest(pack))


@pytest.mark.parametrize("made_by", ["this version", "an older one", "3.2.0, drawn again"])
def test_a_night_texture_held_open_is_counted_and_taken_out_at_the_next_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, made_by: str
) -> None:
    """Windows keeps a file X-Plane holds open: Remove stops at it and says it, the terrain files
    name none, and the manifest counts what is left, so the tile stays whole and keeps its night
    flag, and the drawing the files left were made with; the next Remove ends it."""
    dsf_dir = _dsf_dir(tmp_path / "src")
    pack = _built_pack(
        tmp_path / "lit", dsf_dir, night_dir=_run_night(tmp_path / "n", dsf_dir), night_lum=20
    )
    lit = pack / NIGHT_FOLDER / night_name(_photo(TOWN_TEX))
    (pack / NIGHT_FOLDER / "held_LIT.dds").write_bytes(lit.read_bytes())
    manifest = read_manifest(pack)
    manifest.files["night"] = 2
    manifest.files["night_sum"] = night_sum(pack)
    if made_by == "an older one":
        del manifest.files["night_drawn"], manifest.files["night_sum"]
    elif made_by == "3.2.0, drawn again":
        manifest.files["night_sum"] += 1
    write_manifest(pack, T, manifest)
    real = night.sweep_night

    def held(folder: Path, keep: Any) -> int:
        lit.unlink()
        raise PermissionError("held by X-Plane")

    monkeypatch.setattr(night, "sweep_night", held)
    with pytest.raises(OsxpError) as err:
        night.remove_night(pack)
    assert err.value.code == "XP_PACK_CONFLICT" and "try again" in err.value.remedy
    left = read_manifest(pack)
    assert left.files["night"] == 1 and left.files["night_lum"] == 0
    assert ("night_drawn" in left.files) == (made_by == "this version")
    assert "night_sum" not in left.files  # its texture may be gone
    assert left.built["night_textures"] is True and _lines(pack, TOWN_TEX) == []
    assert pack_is_intact(pack, left)
    monkeypatch.setattr(night, "sweep_night", real)
    night.remove_night(pack)
    gone = read_manifest(pack)
    assert "night" not in gone.files and "night_textures" not in gone.built
    assert not (pack / NIGHT_FOLDER).exists() and pack_is_intact(pack, gone)


def test_a_tile_with_no_light_keeps_the_choice_and_no_folder(tmp_path: Path) -> None:
    """The sea and the forest have no light: no ``textures_night``, as a build leaves it, but the
    tile keeps the choice, which Build again and the Library's buttons read."""
    dsf_dir = tmp_path / "src" / "dsf"
    (dsf_dir / "terrain").mkdir(parents=True)
    (dsf_dir / f"{T.name}.dsf").write_bytes(b"XPLNEDSF" + b"\0" * 100)
    full = _dsf_dir(tmp_path / "other")
    sea = next(p for p in (full / "terrain").iterdir() if _photo(SEA_TEX) in p.read_text())
    (dsf_dir / "terrain" / sea.name).write_bytes(sea.read_bytes())
    pack = _built_pack(tmp_path / "sea", dsf_dir)
    assert _add(pack) == 0
    manifest = read_manifest(pack)
    assert not (pack / NIGHT_FOLDER).exists() and "night" not in manifest.files
    assert manifest.built["night_textures"] is True and pack_is_intact(pack, manifest)


def test_live_s_strength_reaches_a_tile_given_its_night_by_the_library(tmp_path: Path) -> None:
    pack = _built_pack(tmp_path / "plain", _dsf_dir(tmp_path / "src"))
    _add(pack)
    assert night.set_strength([pack], 34) == 1
    assert _lines(pack, TOWN_TEX)[1] == "LUMINANCE 34"
    assert read_manifest(pack).files["night_lum"] == 34


@pytest.mark.parametrize("again", [False, True])
def test_a_night_drawn_again_by_3_2_0_has_its_own_scale(tmp_path: Path, again: bool) -> None:
    """Version 3.2.0 gives the textures its strength and may draw them again. It changes nothing
    else that the manifest says of the night."""
    pack = _built_pack(tmp_path / "plain", _dsf_dir(tmp_path / "src"))
    _add(pack, lum=LUMINANCE["strong"])
    if again:
        texture = pack / NIGHT_FOLDER / night_name(_photo(TOWN_TEX))
        texture.write_bytes(texture.read_bytes()[:-1] + b"?")
    manifest = read_manifest(pack)
    manifest.files["night_lum"] = night.FIRST_STRONG
    write_manifest(pack, T, manifest)
    shown = night.FIRST_STRONG if again else LUMINANCE["strong"]
    for _ in range(2):  # the app's starts
        night.set_strength([pack], LUMINANCE["strong"], noted=True)
        assert read_manifest(pack).files["night_lum"] == shown
    night.set_strength([pack], LUMINANCE["soft"])
    shown = round(LUMINANCE["soft"] * shown / LUMINANCE["strong"])
    assert _lines(pack, TOWN_TEX)[1] == f"LUMINANCE {shown}"


def test_a_night_texture_that_cannot_be_read_leaves_the_strength(tmp_path: Path) -> None:
    pack = _built_pack(tmp_path / "plain", _dsf_dir(tmp_path / "src"))
    _add(pack, lum=LUMINANCE["normal"])
    with mock.patch.object(night, "night_sum", side_effect=PermissionError):
        assert night.set_strength([pack], LUMINANCE["strong"], noted=True) == 0
    assert read_manifest(pack).files["night_lum"] == LUMINANCE["normal"]
    night.set_strength([pack], LUMINANCE["strong"], noted=True)
    assert read_manifest(pack).files["night_lum"] == LUMINANCE["strong"]


def test_without_x_plane_s_scenery_of_the_square_nothing_is_written(tmp_path: Path) -> None:
    """Its roads are the lights: without X-Plane's own scenery of the square (no X-Plane folder,
    its disk away, the region not installed), nothing would be lit, and a tile said to have its
    night would show none. Refused before anything is written."""
    pack = _built_pack(tmp_path / "plain", _dsf_dir(tmp_path / "src"))

    def files() -> dict[str, bytes]:
        return {str(p.relative_to(pack)): p.read_bytes() for p in pack.rglob("*") if p.is_file()}

    before, built_on = files(), (pack / "orthostudio.toml").stat().st_mtime_ns
    with pytest.raises(OsxpError) as err:
        night.add_night(pack, global_scenery=None, workers=1)
    assert err.value.code == "DSF_GLOBAL_SCENERY_MISSING"
    assert err.value.context["tile"] == T.name
    assert files() == before and (pack / "orthostudio.toml").stat().st_mtime_ns == built_on
    assert sorted(p.name for p in pack.iterdir()) == sorted(
        p.name for p in pack.iterdir() if not p.name.startswith(night.ASIDE)
    )


def test_x_plane_s_roads_are_its_dsfs_round_the_tile(tmp_path: Path) -> None:
    """The DSF of the tile and of each square round it that X-Plane has, by square, as a build's
    night reads them; none without an X-Plane."""
    gs = tmp_path / "Global Scenery" / "X-Plane 12 Global Scenery"
    for lat, lon in ((43, 7), (44, 8)):
        dsf = gs / "Earth nav data" / "+40+000" / f"+{lat}+00{lon}.dsf"
        dsf.parent.mkdir(parents=True, exist_ok=True)
        dsf.write_bytes(b"XPLNEDSF")
    roads = night.global_roads(gs, T)
    assert sorted(roads) == [(43, 7), (44, 8)]
    assert roads[(44, 8)].name == "+44+008.dsf"
    assert night.global_roads(None, T) == {}


# -- the route ----------------------------------------------------------------------------------


def _ask(c: Any, pack: Path, on: bool = True) -> Any:
    return c.post(f"/api/library/{BUILT_T.name}/night", json={"path": str(pack), "on": on})


@pytest.mark.anyio
async def test_the_route_gives_and_takes_the_night_of_a_tile_built_here(
    app: Any, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application, _mgr = app
    pack = _built(home)
    asked: list[tuple[str, Path]] = []

    def add(path: Path, *, global_scenery: Any, workers: int) -> int:
        assert workers >= 1
        asked.append(("add", Path(path)))
        return 7

    monkeypatch.setattr(api_app, "add_night", add)
    monkeypatch.setattr(api_app, "remove_night", lambda path: asked.append(("remove", Path(path))))
    async with client_for(application) as c:
        given = await _ask(c, pack)
        taken = await _ask(c, pack, on=False)
    assert given.status_code == 200, given.text
    assert given.json() == {"tile": BUILT_T.name, "night": 7}
    assert taken.json() == {"tile": BUILT_T.name, "night": 0}
    assert asked == [("add", pack), ("remove", pack)]


@pytest.mark.anyio
async def test_the_route_refuses_what_it_cannot_change(
    app: Any, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An imported tile, a tile whose folder is gone, and any tile while a build runs: refused,
    nothing drawn."""
    application, mgr = app
    monkeypatch.setattr(api_app, "add_night", lambda *a, **k: pytest.fail("drawn"))
    imported = _pack(tmp_path / "o4xp")
    with Library(default_library_path()) as lib:
        lib.register(BUILT_T, "BI", 16, imported, "ortho4xp", None)
    pack = _built(home)
    async with client_for(application) as c:
        other = await _ask(c, imported)
        monkeypatch.setattr(mgr, "active", lambda: object())
        building = await _ask(c, pack)
        monkeypatch.setattr(mgr, "active", lambda: None)
        pack.rename(pack.with_name("moved"))
        gone = await _ask(c, pack)
    assert other.status_code == 409 and other.json()["error"]["code"] == "SYS_PACK_IMPORTED"
    assert building.json()["error"]["code"] == "SYS_BUSY"
    assert "between builds" in building.json()["error"]["message"]
    assert gone.json()["error"]["code"] == "SYS_TILE_MISSING"


@pytest.mark.anyio
@pytest.mark.usefixtures("xplane")  # a build asked meanwhile needs an X-Plane folder to be refused
async def test_nothing_else_changes_a_tile_while_its_night_is_drawn(
    app: Any, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While one tile's night is drawn: a second night, a change of a tile and a build wait their
    turn, said as the night's; the workshop's look is left for later; the cloud mode sees the tile
    taken."""
    application, _mgr = app
    pack = _built(home)
    started, release = threading.Event(), threading.Event()

    def slow(path: Path, **kwargs: Any) -> int:
        started.set()
        release.wait(10)
        return 1

    monkeypatch.setattr(api_app, "add_night", slow)
    async with client_for(application) as c:
        drawing = asyncio.create_task(_ask(c, pack))
        assert await asyncio.to_thread(started.wait, 10)
        second = await _ask(c, pack, on=False)
        install = await c.post(f"/api/library/{BUILT_T.name}/install", json={"path": str(pack)})
        build = await c.post("/api/jobs", json={"tiles": ["+43+005"]})
        look = (await c.post("/api/library/find-in-workshop")).json()
        filing = (await c.get("/api/library/filing")).json()
        cloud = (await c.get(f"/api/clouds/{BUILT_T.name}")).json()
        release.set()
        r = await drawing
    for busy in (second, install, build):
        assert busy.status_code == 409 and busy.json()["error"]["code"] == "SYS_BUSY", busy.text
        assert "night textures" in busy.json()["error"]["message"]
    assert look == {"skipped": "changing"} and filing == {"progress": None}
    assert cloud["state"] == "night", cloud
    assert r.status_code == 200 and r.json()["night"] == 1


@pytest.mark.anyio
async def test_two_folders_at_a_time_and_never_one_folder_twice(
    app: Any, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two folders' night are drawn at once (``night.TILES_AT_ONCE``), two folders of one tile
    included; a third waits its turn, and a folder already under way is not drawn twice. Once both
    are done, the tiles may change again."""
    application, _mgr = app
    rows = {}
    folders = (("a", "+43+005", "one"), ("b", "+43+005", "two"), ("c", "+43+007", "one"))
    for key, n, where in folders:
        folder = tmp_path / where / f"zOrthoStudio_{n}"
        folder.mkdir(parents=True)
        rows[key] = LibraryEntry(TileRef.parse(n), "ortho", folder, "BI", 16, "osxp", None, 0, 0)
    by_path = {str(e.path): e for e in rows.values()}
    started = {key: threading.Event() for key in rows}
    release = threading.Event()

    def slow(path: Path, **kwargs: Any) -> int:
        started[next(k for k, e in rows.items() if e.path == Path(path))].set()
        release.wait(10)
        return 1

    monkeypatch.setattr(api_app, "library_pack", lambda name, path=None, **kw: by_path[path])
    monkeypatch.setattr(api_app, "add_night", slow)
    monkeypatch.setattr(api_app, "_measure_again", lambda packs: None)

    def ask(c: Any, key: str) -> Any:
        e = rows[key]
        return c.post(f"/api/library/{e.tile.name}/night", json={"path": str(e.path)})

    assert night.TILES_AT_ONCE == 2
    async with client_for(application) as c:
        first = asyncio.create_task(ask(c, "a"))
        assert await asyncio.to_thread(started["a"].wait, 10)
        twice = await ask(c, "a")
        second = asyncio.create_task(ask(c, "b"))  # the same tile, its other folder
        assert await asyncio.to_thread(started["b"].wait, 10)
        third = await ask(c, "c")
        release.set()
        done = [await first, await second]
        after = await ask(c, "c")
    assert twice.status_code == 409 and "changing already" in twice.json()["error"]["message"]
    assert third.status_code == 409 and third.json()["error"]["code"] == "SYS_BUSY", third.text
    assert "night textures" in third.json()["error"]["message"]
    assert [r.status_code for r in done] == [200, 200]
    assert after.status_code == 200, after.text


@pytest.mark.anyio
async def test_a_tile_whose_clouds_are_at_work_keeps_them(
    app: Any, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A search or an Apply of its clouds under way: the tile's night waits, nothing drawn, and
    the tile is free again at once."""
    application, _mgr = app
    pack = _built(home)
    monkeypatch.setattr(api_app, "add_night", lambda *a, **k: pytest.fail("drawn"))
    monkeypatch.setattr(Tasks, "busy", lambda self, tile=None: tile == BUILT_T.name)
    async with client_for(application) as c:
        r = await _ask(c, pack)
        look = (await c.post("/api/library/find-in-workshop")).json()
    assert r.status_code == 409 and r.json()["error"]["code"] == "SYS_BUSY", r.text
    assert "clouds" in r.json()["error"]["message"]
    assert look.get("skipped") != "changing"


def test_what_a_night_cut_short_left_goes_when_the_engine_starts(tmp_path: Path) -> None:
    """The app killed while it drew a tile's night left its drawings aside in the tile's folder,
    counted in its size until its next night: the engine takes them away as it starts, those of a
    program gone and those named before 2.6; those of a program under way stay, this one's too."""
    pack = tmp_path / pack_dir_name(T)
    names = {
        "gone": f"{night.ASIDE}999-a1b2c3d4",
        "older": f"{night.ASIDE}a1b2c3d4",
        "running": f"{night.ASIDE}4242-e5f6g7h8",
        "this": f"{night.ASIDE}{os.getpid()}-i9j0k1l2",
    }
    for name in names.values():
        (pack / name / NIGHT_FOLDER).mkdir(parents=True)
    with mock.patch.object(night, "_pid_alive", lambda pid: pid == 4242):
        night.sweep_cut_short([pack, tmp_path / "away"])
    assert sorted(p.name for p in pack.iterdir()) == sorted([names["running"], names["this"]])


@pytest.mark.anyio
async def test_a_tile_whose_disk_goes_while_its_night_is_drawn_is_said_away(
    app: Any, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its disk let go while its night was drawn: said as before it began, its folder not where
    the Library says; a disk full said as such; never a 500."""
    application, _mgr = app
    pack = _built(home)

    def away(path: Path, **_: Any) -> int:
        Path(path).rename(Path(path).with_name("away"))
        raise FileNotFoundError(errno.ENOENT, "gone", str(path))

    def full(path: Path, **_: Any) -> int:
        raise OSError(errno.ENOSPC, "No space left on device", str(path))

    async with client_for(application) as c:
        monkeypatch.setattr(api_app, "add_night", full)
        no_room = await _ask(c, pack)
        monkeypatch.setattr(api_app, "add_night", away)
        gone = await _ask(c, pack)
    assert no_room.json()["error"]["code"] == "SYS_DISK_FULL", no_room.text
    assert gone.status_code == 409 and gone.json()["error"]["code"] == "SYS_TILE_MISSING", gone.text
