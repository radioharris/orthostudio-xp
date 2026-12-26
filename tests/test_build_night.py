# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The night textures of a tile built: drawn once at full strength, named by its terrain files at
Live's strength, laid by the pack, taken out when built again without them."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import zipfile
from pathlib import Path
from unittest import mock

import httpx
import pytest
from tests.test_live_night import grid_of_streets, texture_at

from orthostudio.dem.xplane import XP12_INPUTS
from orthostudio.errors import OsxpError
from orthostudio.graph import ResolvedInput, RunContext
from orthostudio.graph.store import Store
from orthostudio.imagery.grid import TextureId
from orthostudio.live import meshstore, nightwork, osxpregions
from orthostudio.live import night as live_night
from orthostudio.model import TileRef
from orthostudio.pipeline import night
from orthostudio.pipeline.pack import (
    PackManifest,
    assemble_pack,
    night_listed,
    night_sum,
    pack_dir_name,
    pack_is_intact,
    read_manifest,
    write_manifest,
    write_pack,
)
from orthostudio.textures.ter import (
    LUMINANCE,
    NIGHT_FOLDER,
    TerKind,
    TerParams,
    night_name,
    photo_of,
    ter_center,
    ter_filename,
    ter_text,
    with_night,
)

T = TileRef(43, 7)
TOWN = (43.70, 7.27)


def _texture(lat: float, lon: float) -> TextureId:
    x0, y0 = texture_at(lat, lon)
    return TextureId(til_x=x0, til_y=y0, zl=16, provider="BI")


TOWN_TEX = _texture(*TOWN)
SEA_TEX = _texture(43.20, 7.50)


def _ter(tex: TextureId, kind: TerKind = TerKind.LAND) -> str:
    lat, lon = ter_center(tex)
    return ter_text(tex, kind, lat_med=lat, lon_med=lon, params=TerParams())


def _dsf_dir(root: Path) -> Path:
    """A DSF artefact: the town's and the sea's land, and the town's sea overlay."""
    dsf_dir = root / "dsf"
    (dsf_dir / "terrain").mkdir(parents=True)
    (dsf_dir / f"{T.name}.dsf").write_bytes(b"XPLNEDSF" + b"\0" * 100)
    for tex, kind in ((TOWN_TEX, TerKind.LAND), (SEA_TEX, TerKind.LAND)):
        (dsf_dir / "terrain" / ter_filename(tex, kind)).write_text(_ter(tex, kind), newline="\n")
    sea = ter_filename(TOWN_TEX, TerKind.SEA_OVERLAY)
    (dsf_dir / "terrain" / sea).write_text(_ter(TOWN_TEX, TerKind.SEA_OVERLAY), newline="\n")
    return dsf_dir


def _photo(tex: TextureId) -> str:
    return photo_of(_ter(tex))


def _town():
    return [live_night.Roads.of(grid_of_streets(*TOWN, span=0.03))]


def _run_night(tmp_path: Path, dsf_dir: Path, grid: Path | None = None, whole: bool = True) -> Path:
    """The night rule run in this process, the town's roads given for every square."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    inputs = {name: ResolvedInput(name, None, None) for name in XP12_INPUTS}
    inputs["dsf"] = ResolvedInput("dsf", "d", dsf_dir)
    out, scratch = tmp_path / "out", tmp_path / "scratch"
    out.mkdir()
    scratch.mkdir()
    ctx = RunContext(night.TILE_NIGHT, "k", night.NightParams(tile=T.name), inputs, out, scratch)
    with (
        mock.patch.object(nightwork, "roads_from", lambda *_: _town()),
        mock.patch.object(night, "grid_of", lambda tile: grid),
        mock.patch.object(
            night, "night_files_of", lambda tile: (tmp_path / "no-night-files", whole)
        ),
        night.night_job(1),
    ):
        night.TILE_NIGHT.fn(ctx)
    return out


# -- the terrain files --------------------------------------------------------------------------


def test_the_night_lines_come_right_after_the_photo_and_go_again() -> None:
    text = _ter(TOWN_TEX)
    lit_name = night_name(_photo(TOWN_TEX))
    lit = with_night(text, lit_name, 20)
    lines = lit.splitlines()
    at = next(i for i, ln in enumerate(lines) if ln.startswith("BASE_TEX"))
    assert lines[at + 1 : at + 3] == [
        f"LIT_TEX_NOWRAP ../{NIGHT_FOLDER}/{lit_name}",
        "LUMINANCE 20",
    ]
    assert with_night(lit, lit_name, 12).count("LUMINANCE") == 1
    assert with_night(lit, None) == text  # no night texture: the file as it was


# -- the night textures ---------------------------------------------------------------------------


def test_the_town_s_texture_gets_live_s_night_at_full_strength_and_the_dark_ones_none(
    tmp_path: Path,
) -> None:
    """A tile shows the same lights as Live's squares beside it. Live's file only has one more
    level, of 2048 px."""
    out = _run_night(tmp_path, _dsf_dir(tmp_path))
    photo = _photo(TOWN_TEX)
    made = sorted(p.name for p in (out / NIGHT_FOLDER).iterdir())
    assert made == [night_name(photo)]  # the sea's land has no light, the overlay none
    live_pack = tmp_path / "live"
    with mock.patch.object(nightwork, "roads_from", lambda *_: _town()):
        assert nightwork.make_night(live_pack, photo, 0, [], None, 1.0, apart=False)
    ours = (out / NIGHT_FOLDER / night_name(photo)).read_bytes()
    live = (live_pack / NIGHT_FOLDER / night_name(photo)).read_bytes()
    assert [int.from_bytes(data[16:20], "little") for data in (ours, live)] == [1024, 2048]
    assert ours[128:] == live[128 + 2048 * 2048 // 2 :]


def test_the_square_s_grid_dims_the_country(tmp_path: Path) -> None:
    import numpy as np
    from PIL import Image

    grid = tmp_path / f"{T.name}.png"
    Image.fromarray(np.zeros((288, 288), np.uint8)).save(grid)  # a grid without light
    plain = _run_night(tmp_path / "plain", _dsf_dir(tmp_path / "plain"))
    dark = _run_night(tmp_path / "dark", _dsf_dir(tmp_path / "dark"), grid)
    name = night_name(_photo(TOWN_TEX))
    assert (dark / NIGHT_FOLDER / name).read_bytes() != (plain / NIGHT_FOLDER / name).read_bytes()


# -- the grid -----------------------------------------------------------------------------------


def _night_zip(squares: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in squares.items():
            zf.writestr(f"night/{name}", data)
    return buf.getvalue()


def _region(region: str, data: bytes, sha: str | None = None) -> osxpregions.OsxpRegion:
    z = osxpregions.Zip(
        f"{region}/night-zips/night_{region}.zip",
        len(data),
        sha or hashlib.sha256(data).hexdigest(),
        len(data),
    )
    return osxpregions.OsxpRegion(region, "release", (), night=(z,))


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Live's host with one night zip per region, nothing of Live's on the disk; returns what was
    asked of it and the regions' zips to fill."""
    asked: list[str] = []
    zips: dict[str, bytes] = {}

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, content=zips[request.url.path.split("/")[1]])

    monkeypatch.setattr(osxpregions, "shipped_host", lambda: ("https://host.test", "token"))
    monkeypatch.setattr(
        osxpregions, "catalog", lambda *a, **k: {r: _region(r, d) for r, d in zips.items()}
    )
    monkeypatch.setattr(
        osxpregions, "client", lambda token: httpx.Client(transport=httpx.MockTransport(answer))
    )
    monkeypatch.setattr("orthostudio.live.pack.live_root", lambda: tmp_path / "live")
    monkeypatch.setattr(night, "grids_folder", lambda: tmp_path / "grids")
    return asked, zips


def test_the_grid_is_taken_from_live_s_folders(tmp_path: Path, monkeypatch) -> None:
    folder = tmp_path / "region" / "night"
    folder.mkdir(parents=True)
    (folder / "+46+006.png").write_bytes(b"\x89PNG grid")
    monkeypatch.setattr(nightwork, "grid_dirs", lambda regions: [tmp_path / "none", folder])
    monkeypatch.setattr(night, "grids_folder", lambda: tmp_path / "grids")
    assert night.grid_of(TileRef(46, 6)) == folder / "+46+006.png"


def test_a_grid_live_has_not_is_downloaded_once_with_its_region_s(host) -> None:
    asked, zips = host
    zips["eur"] = _night_zip({"+46+006.png": b"\x89PNG six", "+46+007.png": b"\x89PNG seven"})
    assert night.grid_of(TileRef(46, 6)).read_bytes() == b"\x89PNG six"
    assert night.grid_of(TileRef(46, 7)).read_bytes() == b"\x89PNG seven"  # already here
    assert night.grid_of(TileRef(47, 6)) is None  # its region's had none: not asked again
    assert asked == ["/eur/night-zips/night_eur.zip"]


def test_another_data_folder_asks_for_its_region_s_grids_again(host, tmp_path, monkeypatch) -> None:
    asked, zips = host
    zips["eur"] = _night_zip({"+46+006.png": b"\x89PNG six"})
    assert night.grid_of(TileRef(46, 6)) is not None
    monkeypatch.setattr(night, "grids_folder", lambda: tmp_path / "other")
    assert night.grid_of(TileRef(46, 6)) == tmp_path / "other" / "+46+006.png"
    assert len(asked) == 2


def test_the_grid_comes_from_osxp_s_own_region_of_the_square(host) -> None:
    """Cairo's grid comes from OrthoStudio XP's own region of the square, Africa."""
    asked, zips = host
    zips["afr"] = _night_zip({"+30+031.png": b"\x89PNG cairo"})
    assert night.grid_of(TileRef(30, 31)).read_bytes() == b"\x89PNG cairo"
    assert asked == ["/afr/night-zips/night_afr.zip"]


def test_a_square_of_open_sea_has_no_grid_and_asks_nothing(host) -> None:
    asked, _zips = host
    assert night.grid_of(TileRef(40, -40)) is None
    assert asked == []


def test_a_damaged_download_stops_the_tile_and_is_tried_again(host, monkeypatch) -> None:
    asked, zips = host
    zips["eur"] = _night_zip({"+46+006.png": b"x"})
    damaged = {"eur": _region("eur", zips["eur"], sha="0" * 64)}
    with (
        mock.patch.object(osxpregions, "catalog", lambda *a, **k: damaged),
        pytest.raises(OsxpError) as err,
    ):
        night.grid_of(TileRef(46, 6))
    assert err.value.code == "TEX_NIGHT_GRIDS_FAILED"
    assert night.grid_of(TileRef(46, 6)) is not None  # not taken for done: asked again
    assert len(asked) == 2


def test_a_build_without_live_s_address_stops_rather_than_drawing_without_the_grid(
    host, monkeypatch
) -> None:
    monkeypatch.setattr(osxpregions, "shipped_host", lambda: ("", ""))
    with pytest.raises(OsxpError) as err:
        night.grid_of(TileRef(46, 6))
    assert err.value.code == "TEX_NIGHT_GRIDS_FAILED"


# -- the pack and the strength ------------------------------------------------------------------


def _textures(root: Path) -> Path:
    tex_dir = root / "tex"
    (tex_dir / "textures").mkdir(parents=True)
    for tex in (TOWN_TEX, SEA_TEX):
        (tex_dir / "textures" / _photo(tex)).write_bytes(b"DDS " + b"\1" * 64)
    return tex_dir


def _lines(pack: Path, tex: TextureId) -> list[str]:
    text = (pack / "terrain" / ter_filename(tex, TerKind.LAND)).read_text()
    return [ln for ln in text.splitlines() if ln.startswith(("LIT_TEX", "LUMINANCE"))]


def _manifest(pack: Path, files, drawn: int | None = live_night.DRAWN) -> PackManifest:
    files_doc = {"dsf": T.dsf_relpath.as_posix(), "dsf_size": files.dsf_size, "overlay": ""}
    files_doc |= {"textures": files.textures, "terrain": files.terrain, "cfg": ""}
    files_doc |= {"night": 1, "night_lum": 20}
    if drawn is not None:
        files_doc["night_drawn"] = drawn
    manifest = PackManifest(tile=T.name, provider="BI", zl=16, files=files_doc)
    write_manifest(pack, T, manifest)
    return manifest


def test_the_pack_lays_the_night_textures_and_built_again_without_takes_them_out(
    tmp_path: Path,
) -> None:
    dsf_dir, tex_dir = _dsf_dir(tmp_path), _textures(tmp_path)
    night_dir = _run_night(tmp_path, dsf_dir)
    out = tmp_path / "tiles"
    pack = out / pack_dir_name(T)
    files = write_pack(
        out, T, dsf_dir=dsf_dir, textures_dir=tex_dir, overlay_file=None,
        night_dir=night_dir, night_lum=20,
    )  # fmt: skip
    lit = night_name(_photo(TOWN_TEX))
    assert files.night == 1
    assert sorted(p.name for p in (pack / NIGHT_FOLDER).iterdir()) == [lit]
    assert _lines(pack, TOWN_TEX) == [f"LIT_TEX_NOWRAP ../{NIGHT_FOLDER}/{lit}", "LUMINANCE 20"]
    assert _lines(pack, SEA_TEX) == []  # no light there: no night texture named
    sea = (pack / "terrain" / ter_filename(TOWN_TEX, TerKind.SEA_OVERLAY)).read_text()
    assert "LIT_TEX" not in sea
    off = write_pack(
        out, T, dsf_dir=dsf_dir, textures_dir=tex_dir, overlay_file=None,
        night_dir=night_dir, night_lum=0,
    )  # fmt: skip
    assert off.night == 1 and _lines(pack, TOWN_TEX) == []  # Live's lights off: files kept
    gone = write_pack(out, T, dsf_dir=dsf_dir, textures_dir=tex_dir, overlay_file=None)
    assert gone.night == 0 and not (pack / NIGHT_FOLDER).exists()
    assert _lines(pack, TOWN_TEX) == []


def test_a_pack_missing_a_night_texture_is_not_intact(tmp_path: Path) -> None:
    dsf_dir, tex_dir = _dsf_dir(tmp_path), _textures(tmp_path)
    out = tmp_path / "tiles"
    files = write_pack(
        out, T, dsf_dir=dsf_dir, textures_dir=tex_dir, overlay_file=None,
        night_dir=_run_night(tmp_path, dsf_dir), night_lum=20,
    )  # fmt: skip
    pack = out / pack_dir_name(T)
    manifest = _manifest(pack, files)
    assert pack_is_intact(pack, manifest)
    (pack / NIGHT_FOLDER / night_name(_photo(TOWN_TEX))).unlink()
    assert not pack_is_intact(pack, manifest)


def test_live_s_strength_rewrites_the_tiles_with_night_alone(tmp_path: Path) -> None:
    dsf_dir, tex_dir = _dsf_dir(tmp_path), _textures(tmp_path)
    night_dir = _run_night(tmp_path, dsf_dir)
    files = write_pack(
        tmp_path / "a", T, dsf_dir=dsf_dir, textures_dir=tex_dir, overlay_file=None,
        night_dir=night_dir, night_lum=20,
    )  # fmt: skip
    write_pack(tmp_path / "b", T, dsf_dir=dsf_dir, textures_dir=tex_dir, overlay_file=None)
    lit_pack, plain = tmp_path / "a" / pack_dir_name(T), tmp_path / "b" / pack_dir_name(T)
    _manifest(lit_pack, files)
    built_on = (lit_pack / "orthostudio.toml").stat().st_mtime_ns
    before = {p.name: p.read_bytes() for p in (plain / "terrain").iterdir()}
    assert night.set_strength([lit_pack, plain], 12) == 1
    assert _lines(lit_pack, TOWN_TEX)[1] == "LUMINANCE 12"
    assert read_manifest(lit_pack).files["night_lum"] == 12  # a later build tells them apart
    assert (lit_pack / "orthostudio.toml").stat().st_mtime_ns == built_on  # the Library's date
    assert {p.name: p.read_bytes() for p in (plain / "terrain").iterdir()} == before
    assert night.set_strength([lit_pack, plain], 12) == 0  # already so
    named = [p for p in (lit_pack / "terrain").iterdir() if b"LUMINANCE 12" in p.read_bytes()]
    ter = named[0]  # changed, its manifest not saying so
    ter.write_bytes(ter.read_bytes().replace(b"LUMINANCE 12", b"LUMINANCE 60"))
    assert night.set_strength([lit_pack], 12, noted=True) == 0  # the app's start reads none
    assert night.set_strength([lit_pack], 12) == 1
    assert _lines(lit_pack, TOWN_TEX)[1] == "LUMINANCE 12"
    assert night.set_strength([lit_pack], 0) == 1 and _lines(lit_pack, TOWN_TEX) == []
    assert night.set_strength([lit_pack], 34) == 1
    assert _lines(lit_pack, TOWN_TEX)[1] == "LUMINANCE 34"


def test_a_tile_drawn_before_keeps_its_own_scale(tmp_path: Path) -> None:
    """Its manifest names no drawing, so Live's strengths are in proportion to its own."""
    dsf_dir, tex_dir = _dsf_dir(tmp_path), _textures(tmp_path)
    files = write_pack(
        tmp_path, T, dsf_dir=dsf_dir, textures_dir=tex_dir, overlay_file=None,
        night_dir=_run_night(tmp_path, dsf_dir), night_lum=20,
    )  # fmt: skip
    pack = tmp_path / pack_dir_name(T)
    _manifest(pack, files, drawn=None)
    for lum in LUMINANCE.values():
        night.set_strength([pack], lum)
        shown = round(lum * 34 / LUMINANCE["strong"])
        assert _lines(pack, TOWN_TEX)[1] == f"LUMINANCE {shown}"


def test_the_two_scales_share_no_strength() -> None:
    """So a tile already at one of today's strengths has today's textures."""
    oldest = {round(lum * night.FIRST_STRONG / LUMINANCE["strong"]) for lum in LUMINANCE.values()}
    assert not oldest & set(LUMINANCE.values())


def test_a_build_notes_the_checksum_of_its_night(tmp_path: Path) -> None:
    dsf_dir = _dsf_dir(tmp_path)
    paths = {
        "dsf": dsf_dir,
        "textures": _textures(tmp_path),
        "night": _run_night(tmp_path, dsf_dir),
    }
    inputs = {k: ResolvedInput(k, "d" * 64, path, k[0] * 64) for k, path in paths.items()}
    with Store(tmp_path / "store", fsync=False) as store:
        manifest, files = assemble_pack(
            store, tmp_path, T, provider="BI", zl=16, night_lum=20,
            overlay=ResolvedInput("overlay", None, None), **inputs,
        )  # fmt: skip
    summed = night_sum(files.pack_dir)
    assert summed is not None and manifest.files["night_sum"] == summed


def test_the_manifest_names_the_night_s_drawing() -> None:
    assert night_listed(0, 20, 2) == {}
    assert night_listed(3, 20, 2) == {"night": 3, "night_lum": 20, "night_drawn": 2}
    assert night_listed(3, 0, None) == {"night": 3, "night_lum": 0}  # drawn before it was noted


def test_the_strength_is_live_s_setting() -> None:
    from orthostudio.live.settings import LiveSettings

    for light, lum in LUMINANCE.items():
        assert night.luminance(LiveSettings(night=True, night_light=light)) == lum
        assert night.luminance(LiveSettings(night=False, night_light=light)) == 0


# -- the night files -----------------------------------------------------------------------------


def test_a_tile_is_drawn_from_its_square_s_night_file(tmp_path: Path) -> None:
    """With no road, its car parks alone light it; without the file, nothing does."""
    import numpy as np
    from PIL import Image
    from tests.test_live_night import write_layer

    from orthostudio.live.dds import read_top
    from orthostudio.live.region import NIGHT_TOP

    files = tmp_path / ".night"
    square = files / T.name
    square.mkdir(parents=True)
    Image.fromarray(np.full((288, 288), 200, np.uint8)).save(square / f"{T.name}.png")
    write_layer(square / "lots.layer", np.full((64, 64), 255, np.uint8))
    (square / meshstore.STAMP).write_text("night=2026-01-01")
    drawn = {}
    for given in (files, tmp_path / "none"):
        work = tmp_path / f"work-{given == files}"
        work.mkdir()
        with (
            mock.patch.object(nightwork, "roads_from", lambda *_: []),
            mock.patch.object(night, "grid_of", lambda tile: None),
        ):
            drawn[given == files] = night.draw_night(T, [_photo(TOWN_TEX)], {}, given, work, 1)
    assert drawn == {True: [night_name(_photo(TOWN_TEX))], False: []}
    made = tmp_path / "work-True" / NIGHT_FOLDER / night_name(_photo(TOWN_TEX))
    assert read_top(made) == NIGHT_TOP


def test_no_night_is_drawn_without_the_textures_library(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tile stops with what to do, not with an internal error."""
    from orthostudio.live import imaging

    monkeypatch.setattr(imaging, "check_levels", mock.Mock(side_effect=RuntimeError("build it")))
    with pytest.raises(OsxpError, match="cannot be drawn: build it") as stopped:
        night.draw_night(T, [_photo(TOWN_TEX)], {}, tmp_path, tmp_path, 1)
    assert stopped.value.code == "SYS_TOOL_MISSING"


def test_a_square_s_night_file_comes_as_live_s_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Downloaded into Live's folder of night files, which Live reads too; none without a host."""
    from live_helpers import MeshHost, zipped
    from orthostudio.live import meshstore

    host = MeshHost()
    host.world({T.name: {"night": zipped({f"{T.name}.png": b"grid"})}})
    monkeypatch.setattr("orthostudio.live.pack.live_root", lambda: tmp_path)
    monkeypatch.setattr(meshstore, "client", lambda token="": host.client())
    monkeypatch.setattr(osxpregions, "shipped_host", lambda: ("https://host.test", ""))
    folder, whole = night.night_files_of(T)
    assert folder == nightwork.night_files(tmp_path) and whole
    assert (folder / T.name / f"{T.name}.png").read_bytes() == b"grid"
    monkeypatch.setattr(osxpregions, "shipped_host", lambda: ("", ""))
    other = TileRef(44, 7)
    folder, whole = night.night_files_of(other)
    assert whole and nightwork.file_grid(folder, (44, 7)) == (False, None)


def test_build_and_live_have_the_same_drawing_version() -> None:
    """A new drawing is made again by both."""
    assert night.TILE_NIGHT.version == live_night.DRAWN


def test_a_night_drawn_without_its_file_is_drawn_again_at_the_next_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dsf_dir = _dsf_dir(tmp_path)
    without = _run_night(tmp_path / "without", dsf_dir, whole=False)
    whole = _run_night(tmp_path / "whole", dsf_dir)
    with Store(tmp_path / "store", fsync=False) as store:
        for key, tile, drawn in (("a", T, without), ("b", T, whole), ("c", TileRef(1, 1), without)):
            with store.begin(night.TILE_NIGHT.name, key * 64, "dir") as build:
                shutil.copytree(drawn, build.out, dirs_exist_ok=True)
                recipe = json.dumps({"params": {"tile": tile.name}})
                build.commit(version=1, recipe=recipe, inputs=[])
        night.forget_without_file(store, [T])
        assert [store.has(key * 64) for key in "abc"] == [False, True, True]


def test_a_night_file_refused_is_logged_without_the_host_s_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The host's answer is said, never its address."""
    url = "https://secret-host.test/x.zip"
    answer = httpx.Response(403, request=httpx.Request("GET", url))

    def fetch(self, square):
        answer.raise_for_status()  # its message names the address

    monkeypatch.setattr("orthostudio.live.pack.live_root", lambda: tmp_path)
    monkeypatch.setattr(nightwork.NightFiles, "fetch", fetch)
    monkeypatch.setattr(osxpregions, "shipped_host", lambda: ("https://secret-host.test", ""))
    with caplog.at_level("INFO"):
        assert night.night_files_of(T)[1] is False
    said = " ".join(r.getMessage() for r in caplog.records)
    assert "not downloaded" in said
    assert "secret-host" not in said
