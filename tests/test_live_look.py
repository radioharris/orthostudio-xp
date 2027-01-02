# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The season of the photos (orthostudio.live.look): the colours, given to the encoded blocks as
close as to the pixels; the astronomical seasons, the other way round in the south; X-Plane's date
read from Freeflight.prf; the window's arithmetic equal to the engine's; the settings; and the
streamer building again, from the imagery kept, what was built in another season."""

from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
import subprocess
import time
from concurrent.futures import Future
from dataclasses import asdict
from itertools import pairwise
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from live_helpers import NAMES, FakeDownloader, make_source, make_squares, save_settings, set_up
from orthostudio.live.cache import ChunkCache
from orthostudio.live.gate import read_flight_time
from orthostudio.live.geo import parse_texture_name
from orthostudio.live.imaging import encode_bc1
from orthostudio.live.look import (
    DEFAULT_LOOKS,
    Look,
    apply_look,
    look_at,
    look_blocks,
    sample_photo,
    season_on,
)
from orthostudio.live.region import NEUTRAL_FILE, NEUTRAL_LEVEL
from orthostudio.live.settings import LiveSettings
from orthostudio.live.streamer import Fix, Streamer
from orthostudio.live.texture import downgrade
from orthostudio.textures.bcdecode import decode_blocks

UI = Path(__file__).resolve().parents[1] / "src" / "orthostudio" / "live" / "ui"
NODE = shutil.which("node")


def quiet(_: str) -> None:
    pass


def ground(seed: int = 3, side: int = 256) -> np.ndarray:
    """A photo-like image: fields, forest, water, roofs, in patches."""
    rng = np.random.default_rng(seed)
    colours = np.array(
        [[70, 95, 50], [40, 60, 35], [150, 140, 100], [30, 50, 70], [170, 80, 60], [110, 120, 80]],
        dtype=np.int16,
    )
    patches = rng.integers(0, len(colours), size=(side // 16, side // 16))
    img = colours[np.kron(patches, np.ones((16, 16), dtype=int))]
    img = img + rng.integers(-12, 13, size=img.shape)
    return np.clip(img, 0, 255).astype(np.uint8)


# --- the colours --------------------------------------------------------------------------------


def test_summer_is_the_photo_as_delivered() -> None:
    img = ground()
    assert apply_look(img, DEFAULT_LOOKS["summer"]) is img
    blocks = encode_bc1(img)
    assert look_blocks(blocks, DEFAULT_LOOKS["summer"]) is blocks
    assert look_blocks(blocks, None) is blocks


def test_vegetation_turns_only_what_is_green() -> None:
    img = np.array([[[60, 100, 50], [150, 120, 90], [30, 50, 80], [120, 120, 120]]], np.uint8)
    out = apply_look(img, Look(vegetation=1.0)).astype(int)
    assert out[0, 0, 0] > img[0, 0, 0] + 20  # the green field turns russet: red up
    assert out[0, 0, 1] < img[0, 0, 1]  # and green down
    assert (out[0, 1:] == img[0, 1:]).all()  # a brown field, water, a grey roof: as they were


@pytest.mark.parametrize("season", ["spring", "autumn", "winter"])
def test_the_blocks_take_the_colours_as_the_pixels_would(season: str) -> None:
    """Changing a block's two colours, not its 16 pixels, gives what encoding the changed pixels
    gives, to within the encoding's own error: 3.0 against 2.5 steps on real photos."""
    img = ground(side=512)
    look = DEFAULT_LOOKS[season]
    exact = apply_look(img, look).astype(int)
    by_pixel = decode_blocks(encode_bc1(apply_look(img, look)), 512, 512, "bc1")[..., :3]
    by_block = decode_blocks(look_blocks(encode_bc1(img), look), 512, 512, "bc1")[..., :3]
    err_pixel = np.abs(by_pixel.astype(int) - exact).mean()
    err_block = np.abs(by_block.astype(int) - exact).mean()
    assert err_block < err_pixel + 1.5


def test_the_blocks_stay_in_four_colour_mode() -> None:
    """A change that swaps a block's two colours in their order is put back: BC1's three-colour
    mode would show black where the block meant its third colour."""
    out = look_blocks(encode_bc1(ground()), Look(temperature=1.0, vegetation=1.0, saturation=-1.0))
    a = np.frombuffer(out, dtype=np.uint8).reshape(-1, 8)
    c0 = a[:, 0].astype(int) | a[:, 1].astype(int) << 8
    c1 = a[:, 2].astype(int) | a[:, 3].astype(int) << 8
    flat = c0 == c1
    assert (c0[~flat] > c1[~flat]).all()
    assert (a[flat, 4:8] == 0).all()


def test_the_look_changes_the_two_colours_and_nothing_else() -> None:
    """On any blocks, their colours in either order: each colour the table's, the indices as they
    were but for the four-colour mode, and the blocks given left untouched."""
    from orthostudio.live.imaging import four_colour
    from orthostudio.live.look import _table_565

    look = Look(temperature=0.5, vegetation=0.4, saturation=-0.3)
    table = _table_565(look.values())
    blocks = np.random.default_rng(6).bytes(8 * 5000)
    want = b"".join(
        int(table[int.from_bytes(blocks[i : i + 2], "little")]).to_bytes(2, "little")
        + int(table[int.from_bytes(blocks[i + 2 : i + 4], "little")]).to_bytes(2, "little")
        + blocks[i + 4 : i + 8]
        for i in range(0, len(blocks), 8)
    )
    given = bytearray(blocks)
    assert look_blocks(given, look) == four_colour(want)
    assert given == blocks
    with pytest.raises(ValueError):
        look_blocks(blocks[:-2], look)


# --- the season of a date -----------------------------------------------------------------------


def day(month: int, dom: int, year: int = 2026) -> int:
    import datetime

    return datetime.date(year, month, dom).timetuple().tm_yday


@pytest.mark.parametrize(
    ("month", "dom", "season"),
    [
        ((3, 19, "winter")),
        ((3, 20, "spring")),
        ((6, 20, "spring")),
        ((6, 21, "summer")),
        ((9, 22, "summer")),
        ((9, 23, "autumn")),
        ((12, 20, "autumn")),
        ((12, 21, "winter")),
        ((1, 1, "winter")),
    ],
)
def test_the_astronomical_seasons(month: int, dom: int, season: str) -> None:
    assert season_on(day(month, dom), 46.5, year=2026) == season


def test_the_seasons_the_other_way_round_south_of_the_equator() -> None:
    assert season_on(day(7, 14), -33.9, year=2026) == "winter"  # Sydney in July
    assert season_on(day(10, 13), -37.8, year=2026) == "spring"
    assert season_on(day(1, 10), -41.3, year=2026) == "summer"


def test_no_season_between_the_tropics() -> None:
    assert season_on(day(12, 25), 18.5, year=2026) == "summer"
    assert season_on(day(7, 1), -10.0, year=2026) == "summer"


def test_the_colours_fade_from_the_tropics_to_the_season() -> None:
    winter = DEFAULT_LOOKS["winter"]
    assert look_at(DEFAULT_LOOKS, "winter", 18.0) == Look()  # Jamaica
    assert look_at(DEFAULT_LOOKS, "winter", 23.5) == Look()  # no jump at the tropic
    assert look_at(DEFAULT_LOOKS, "winter", 30.0) == look_at(DEFAULT_LOOKS, "winter", 60) == winter
    greens = [look_at(DEFAULT_LOOKS, "winter", 23 + i / 100).vegetation for i in range(800)]
    assert greens == sorted(greens) and len(set(greens)) == 9
    assert max(b - a for a, b in pairwise(greens)) < 0.08


def test_the_fade_south_of_the_equator_is_the_opposite_season_s() -> None:
    for lat in (24, 26, 28, 40):
        assert look_at(DEFAULT_LOOKS, "summer", -lat) == look_at(DEFAULT_LOOKS, "winter", lat)
        assert look_at(DEFAULT_LOOKS, "winter", -lat) == Look()


def test_the_fade_starts_from_the_pilot_s_own_summer() -> None:
    looks = {**DEFAULT_LOOKS, "summer": Look(brightness=0.2)}
    assert look_at(looks, "winter", 0) == look_at(looks, "winter", -50) == Look(brightness=0.2)
    middle = look_at(looks, "winter", 26.72)
    assert middle == Look(brightness=0.1, saturation=-0.075, vegetation=0.3)


def test_x_planes_date_from_its_preferences(tmp_path: Path) -> None:
    prefs = tmp_path / "Freeflight.prf"
    prefs.write_text(
        'I\n1100 Version\n_last_start {"runway_start":{"airport_id":"LGMK","runway":"16"}}\n'
        '_time {"local_time":{"day_of_year":259,"latitude":37.4351,"longitude":25.34,'
        '"time_in_24_hours":11.02}}\n'
    )
    assert read_flight_time(prefs) == (260, pytest.approx(37.4351))  # X-Plane counts from 0
    prefs.write_text('_time {"other":{"day_of_year":0}}\n')
    assert read_flight_time(prefs) == (1, None)
    prefs.write_text("_time not json\n")
    assert read_flight_time(prefs) is None
    assert read_flight_time(tmp_path / "none.prf") is None


# --- the window ---------------------------------------------------------------------------------


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_window_computes_what_the_engine_encodes() -> None:
    rng = np.random.default_rng(7)
    pixels = [*rng.integers(0, 256, size=(400, 3)).tolist(), [60, 100, 50], [0, 0, 0], [255] * 3]
    looks = [*DEFAULT_LOOKS.values(), Look(0.5, -0.5, 1.0, 1.0, -1.0), Look(-0.5, 0.5, -1, -1, 1)]
    payload = json.dumps(
        {
            "pixels": pixels,
            "looks": [asdict(lk) for lk in looks],
        }
    )
    script = (
        "import('./look.js').then(m => { const d = " + payload + ";"
        "process.stdout.write(JSON.stringify({defaults: m.DEFAULT_LOOKS, out: d.looks.map(l => {"
        "const f = m.pixelInLook(l); return d.pixels.map(p => f(...p)); })})); })"
    )
    out = subprocess.run(
        [NODE or "node", "--input-type=module", "-e", script],
        cwd=UI,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    got = json.loads(out.stdout)
    for look, theirs in zip(looks, got["out"], strict=True):
        ours = apply_look(np.array([pixels], dtype=np.uint8), look)[0].astype(int)
        assert np.abs(ours - np.array(theirs)).max() <= 1, look
    for season, look in DEFAULT_LOOKS.items():
        assert got["defaults"][season] == pytest.approx(asdict(look))


def test_the_settings_keep_each_season(monkeypatch, tmp_path: Path) -> None:
    from orthostudio.live import settings as live_settings

    monkeypatch.setattr(live_settings, "settings_file", lambda: tmp_path / "live.toml")
    s = LiveSettings()
    assert s.season == "auto"
    assert s.seasons.looks() == DEFAULT_LOOKS
    winter = {**s.seasons.winter.model_dump(), "vegetation": 0.55}
    changed = LiveSettings.model_validate(
        {
            **s.model_dump(),
            "season": "winter",
            "seasons": {**s.seasons.model_dump(), "winter": winter},
        }
    )
    save_settings(changed)
    back = live_settings.load_settings()
    assert back.season == "winter"
    assert back.seasons.winter.vegetation == 0.55
    assert back.seasons.autumn == s.seasons.autumn
    with pytest.raises(ValueError):
        LiveSettings.model_validate({**s.model_dump(), "season": "monsoon"})
    with pytest.raises(ValueError):
        LiveSettings.model_validate({"seasons": {"winter": {"saturation": 3.0}}})


def test_the_preview_shows_a_place_live_keeps(tmp_path: Path) -> None:
    path = tmp_path / "chunks.sqlite"
    cache = ChunkCache(path)
    buf = io.BytesIO()
    Image.new("RGB", (256, 256), (70, 95, 50)).save(buf, "JPEG")
    cache.put_many(
        "BI", [((16, 34000 + i, 23000 + j), 1, buf.getvalue()) for i in range(3) for j in range(2)]
    )
    cache.close()
    body = sample_photo(path, "BI", 0)
    with Image.open(io.BytesIO(body)) as image:
        assert image.size == (512, 512)
    assert sample_photo(path, "BI", 5) is not None  # any index: one of the places kept
    assert sample_photo(path, "EOX", 0) is None  # nothing kept of that source
    db = sqlite3.connect(path)
    db.execute("DELETE FROM chunks")
    db.commit()
    db.close()
    assert sample_photo(path, "BI", 0) is None
    assert sample_photo(tmp_path / "missing.sqlite", "BI", 0) is None


@pytest.mark.parametrize("status", [1, 2])  # photos in no whole square, then the sea alone
def test_the_preview_asks_only_short_queries(tmp_path: Path, monkeypatch, status) -> None:
    """Live cannot write to its cache during a query of the preview."""
    path = tmp_path / "chunks.sqlite"
    cache = ChunkCache(path)
    cache.put_many("BI", [((16, 2 * i, 0), status, b"") for i in range(40_000)])
    cache.close()
    queries: list[int] = []

    class Counted(sqlite3.Connection):
        def execute(self, *args):
            queries.append(0)
            return super().execute(*args)

    def step() -> int:
        queries[-1] += 1
        return 0

    connect = sqlite3.connect

    def counting(*args, **kwargs):
        db = connect(*args, factory=Counted, **kwargs)
        db.set_progress_handler(step, 1000)
        return db

    monkeypatch.setattr(sqlite3, "connect", counting)
    assert sample_photo(path, "BI", 3) is None
    assert queries and max(queries) <= 10  # reading every row takes over 100


def test_the_preview_finds_a_photo_past_the_sea(tmp_path: Path) -> None:
    path = tmp_path / "chunks.sqlite"
    cache = ChunkCache(path)
    buf = io.BytesIO()
    Image.new("RGB", (256, 256), (70, 95, 50)).save(buf, "JPEG")
    land = {(2, 900), (2, 901), (3, 900), (3, 901)}
    cache.put_many(
        "BI",
        [
            ((16, x, y), 1, buf.getvalue()) if (x, y) in land else ((16, x, y), 2, None)
            for x in range(6)
            for y in range(1000)
        ],
    )
    cache.close()
    assert all(sample_photo(path, "BI", index) for index in range(5))


# --- the streamer -------------------------------------------------------------------------------


def region(root: Path) -> Path:
    pack = root / "pack"
    source = make_source(root, tile=(45, 6), textures=NAMES)
    set_up(source, pack, log=quiet)
    make_squares(pack)
    return pack


def streamer(
    pack: Path,
    cache: ChunkCache,
    season: str,
    logs: list[str] | None = None,
    north: str | None = None,
) -> Streamer:
    return Streamer(
        pack,
        cache,
        FakeDownloader,
        workers=2,
        reach_km=0.0,
        log=(logs.append if logs is not None else quiet),
        season=season,
        north=north,
    )


def build(s: Streamer, name: str) -> None:
    lat, lon = parse_texture_name(name).center
    s.plan(Fix(lat, lon), x_plane_there=False, starting=True)
    s.start()
    deadline = time.time() + 120
    while s.level_of(name) != 0 and time.time() < deadline:
        s.plan(Fix(lat, lon), x_plane_there=False, starting=True)
        time.sleep(0.1)
    s.close()
    assert s.level_of(name) == 0


def finish(s: Streamer, name: str, look: Look | None = None) -> None:
    """A build of ``name`` at 4096 px ends."""
    done: Future = Future()
    done.set_result(None)
    s._finished(done, name, 0, look=look)


def top_colour(path: Path) -> tuple[int, int, int]:
    """The 4096 px level's first block's first colour."""
    data = path.read_bytes()
    c0 = int.from_bytes(data[128:130], "little")
    return (c0 >> 11) & 31, (c0 >> 5) & 63, c0 & 31


def test_a_new_season_builds_again(tmp_path: Path) -> None:
    """Built in summer, then a start in autumn: the texture counts as not built, built again in
    autumn's colours, its far levels from the imagery kept and its 4096 px photos downloaded again
    (UNCACHED_FROM: they are not kept); the record says which season."""
    pack = region(tmp_path)
    cache = ChunkCache(tmp_path / "c.sqlite")
    name = f"{NAMES[0]}.dds"
    s = streamer(pack, cache, "summer")
    build(s, name)
    summer = top_colour(pack / "textures" / name)
    meta = json.loads((pack / "_live" / "ortho.json").read_text())
    assert meta["look"] == [0.0] * 5 and meta["season"] == "summer"

    logs: list[str] = []
    s = streamer(pack, cache, "autumn", logs)
    assert s.level_of(name) == NEUTRAL_LEVEL and s.other_look[name] == Look()
    assert any("another season" in line for line in logs)
    build(s, name)
    assert {z for z, _, _ in s.downloader.asked} == {16}  # the 4096 px level's photos alone
    assert top_colour(pack / "textures" / name) != summer
    meta = json.loads((pack / "_live" / "ortho.json").read_text())
    assert meta["season"] == "autumn" and meta["look"] == list(DEFAULT_LOOKS["autumn"].values())
    assert meta["textures"][name] == 0
    assert all(name not in names for _, names in meta["other_looks"])
    cache.close()


def test_a_sharper_build_in_a_new_season_changes_every_level(tmp_path: Path) -> None:
    """Its smaller levels are not kept: they are in the other season's colours."""
    pack = region(tmp_path)
    cache = ChunkCache(tmp_path / "c.sqlite")
    name = f"{NAMES[0]}.dds"
    path = pack / "textures" / name
    build(streamer(pack, cache, "summer"), name)
    summer = path.read_bytes()
    s = streamer(pack, cache, "winter")
    build(s, name)
    assert path.read_bytes() != summer
    downgrade(path, 2, pack / NEUTRAL_FILE)
    s.built[name] = 2
    s.save(closed=True)

    s = streamer(pack, cache, "summer")
    assert s.built[name] == 2 and s.other_look[name] == DEFAULT_LOOKS["winter"]
    build(s, name)
    assert path.read_bytes() == summer
    cache.close()


def test_a_season_s_textures_are_kept_and_used_again_when_it_comes_back(tmp_path: Path) -> None:
    """Winter textures, a start in summer, one built again there, then winter again: only that one
    is to build again."""
    pack = region(tmp_path)
    cache = ChunkCache(tmp_path / "c.sqlite")
    again, far = f"{NAMES[0]}.dds", f"{NAMES[1]}.dds"
    logs: list[str] = []
    s = streamer(pack, cache, "winter", logs)
    s.built.update({again: 0, far: 2})
    s.seen[far] = 5.0
    used = s.disk_used()
    assert not s.choose_season("winter", "test")  # the same look: nothing changes
    assert s.choose_season("summer", "X-Plane's date")
    assert s.season == "summer" and s.look_of(far) == Look()
    assert s.built == {again: 0, far: 2} and s.stale == {}
    assert s.level_of(again) == s.level_of(far) == NEUTRAL_LEVEL  # neither shown as built
    assert s.disk_used() == used  # on the disk, so counted
    assert s.drop_stale() == 0
    assert "2 textures built in another season kept" in logs[-1]

    finish(s, again)
    assert s.level_of(again) == 0 and set(s.other_look) == {far}
    assert s.choose_season("winter", "X-Plane's date")
    assert s.level_of(far) == 2 and s.seen[far] == 5.0
    assert s.other_look == {again: Look()}
    assert "1 built in this one before used again" in logs[-1]
    cache.close()


def test_the_record_says_which_season_each_texture_is_in(tmp_path: Path) -> None:
    pack = region(tmp_path)
    cache = ChunkCache(tmp_path / "c.sqlite")
    old, new, too = f"{NAMES[0]}.dds", f"{NAMES[1]}.dds", NEW_YORK
    for name in (old, new, too):  # written well before the record
        path = pack / "textures" / name
        path.unlink(missing_ok=True)
        path.write_bytes(b"built")
        os.utime(path, (1e9, 1e9))
    s = streamer(pack, cache, "winter")
    s.built[old] = 0
    s.choose_season("summer", "test")
    s.built.update({new: 1, too: 1})
    s.save()
    s = streamer(pack, cache, "summer")
    assert s.built == {old: 0, new: 1, too: 1} and s.other_look == {old: DEFAULT_LOOKS["winter"]}
    s = streamer(pack, cache, "winter")  # chosen in the settings since
    assert s.level_of(old) == 0 and s.other_look == {new: Look(), too: Look()}

    # saved since by an older Live, which may have built it again: its colours are unknown
    path = pack / "_live" / "ortho.json"
    meta = json.loads(path.read_text()) | {"updated": "2026-01-01T00:00:00+0000"}
    path.write_text(json.dumps(meta))
    s = streamer(pack, cache, "winter")
    assert s.level_of(old) == NEUTRAL_LEVEL and s.other_look == {
        old: None,
        new: Look(),
        too: Look(),
    }
    s.save()
    assert streamer(pack, cache, "winter").other_look == {old: None, new: Look(), too: Look()}
    cache.close()


def test_a_texture_rebuilt_just_before_a_crash_is_not_taken_for_the_old_one(tmp_path: Path) -> None:
    """Winter textures, one rebuilt in summer, then a crash before the record was saved: back in
    winter, that one is built again and the other is used as it is."""
    pack = region(tmp_path)
    cache = ChunkCache(tmp_path / "c.sqlite")
    rebuilt, kept = f"{NAMES[0]}.dds", f"{NAMES[1]}.dds"
    s = streamer(pack, cache, "winter")
    an_hour_ago = time.time() - 3600
    for name in (rebuilt, kept):
        path = pack / "textures" / name
        path.unlink(missing_ok=True)
        path.write_bytes(b"winter")
        os.utime(path, (an_hour_ago, an_hour_ago))
        s.built[name] = 0
    s.save(closed=True)

    s = streamer(pack, cache, "winter")
    s.start()  # no longer a record of a Live that closed
    s.stop.set()
    s._thread.join()
    s.choose_season("summer", "test")
    (pack / "textures" / rebuilt).write_bytes(b"summer")  # and no save: the crash

    logs: list[str] = []
    s = streamer(pack, cache, "winter", logs)
    assert s.level_of(rebuilt) == NEUTRAL_LEVEL and s.other_look == {rebuilt: None}
    assert s.level_of(kept) == 0
    assert any("Live did not close properly" in line for line in logs)

    # closed as it should be: the files' dates are not looked at
    s.other_look.clear()
    s.save(closed=True)
    os.utime(pack / "textures" / kept)
    assert streamer(pack, cache, "winter").other_look == {}
    cache.close()


def test_a_texture_being_rebuilt_as_the_record_is_saved_has_unknown_colours(tmp_path: Path) -> None:
    """Its file may be written already, its label not changed yet."""
    pack = region(tmp_path)
    cache = ChunkCache(tmp_path / "c.sqlite")
    name = f"{NAMES[0]}.dds"
    os.utime(pack / "textures" / name, (1e9, 1e9))  # older than the record: not taken for a crash
    s = streamer(pack, cache, "winter")
    s.built[name] = 0
    s.choose_season("summer", "test")
    s.in_flight[name] = (0.0, 0)
    s.save()
    assert s.other_look == {name: DEFAULT_LOOKS["winter"]}
    assert streamer(pack, cache, "winter").other_look == {name: None}
    cache.close()


def test_a_pack_set_up_again_keeps_the_other_seasons_textures(tmp_path: Path) -> None:
    from orthostudio.live.region import _to_squares

    pack = region(tmp_path)
    cache = ChunkCache(tmp_path / "c.sqlite")
    name = f"{NAMES[0]}.dds"
    s = streamer(pack, cache, "winter")
    path = pack / "textures" / name
    path.unlink(missing_ok=True)
    path.write_bytes(b"winter")
    s.built[name] = 0
    s.choose_season("summer", "test")
    s.save()
    _to_squares(pack, quiet)
    assert path.read_bytes() == b"winter"
    cache.close()


def test_the_disk_budget_removes_the_other_seasons_textures_first(tmp_path: Path) -> None:
    """Even the most recently used; never one within 300 km of the aircraft."""
    pack = region(tmp_path)
    cache = ChunkCache(tmp_path / "c.sqlite")
    old, new = f"{NAMES[0]}.dds", f"{NAMES[1]}.dds"
    logs: list[str] = []
    s = streamer(pack, cache, "winter", logs)
    build(s, old)
    s = streamer(pack, cache, "summer", logs)
    s.built, s.other_look = {old: 0, new: 0}, {old: DEFAULT_LOOKS["winter"]}
    s.seen.update({old: 2.0, new: 1.0})
    s.cache_budget = 0
    s.disk_budget = int(s.disk_used() * 0.9)
    lat, lon = parse_texture_name(old).center
    s.last_fix = Fix(lat, lon)
    assert s.evict() == 0
    s.last_fix = Fix(lat + 5, lon)
    assert s.evict() == 1
    assert s.built == {new: 0} and s.other_look == {}
    path = pack / "textures" / old
    assert not path.exists() or s.names.leads_to_neutral(old)
    assert any("1 textures made coarser (1 of another season)" in line for line in logs)
    cache.close()


def test_a_texture_encoded_in_the_season_before_is_not_counted_as_built(tmp_path: Path) -> None:
    pack = region(tmp_path)
    cache = ChunkCache(tmp_path / "c.sqlite")
    s = streamer(pack, cache, "summer")
    name = f"{NAMES[0]}.dds"
    summer = s.look_of(name)
    s.choose_season("autumn", "test")  # while it was being encoded
    s.in_flight[name] = (0.0, 0)
    finish(s, name, look=summer)
    assert s.level_of(name) == NEUTRAL_LEVEL and s.other_look == {name: summer}
    assert name not in s.in_flight
    finish(s, name, look=s.look_of(name))
    assert s.level_of(name) == 0 and s.other_look == {}
    cache.close()


def test_stale_textures_are_made_neutral_again(tmp_path: Path) -> None:
    """Not one the planner wants: its new file is on its way."""
    pack = region(tmp_path)
    cache = ChunkCache(tmp_path / "c.sqlite")
    name, wanted = f"{NAMES[0]}.dds", f"{NAMES[1]}.dds"
    s = streamer(pack, cache, "summer")
    build(s, name)
    s._make_stale({name: 0, wanted: 0})
    s.queue[wanted] = (0.0, 0)
    assert s.drop_stale() == 1
    assert s.stale == {wanted: 0}
    path = pack / "textures" / name
    assert not path.exists() or s.names.leads_to_neutral(name)
    cache.close()


JAMAICA, FLORIDA, NEW_YORK = "29376_19040_BI16.dds", "27936_18176_BI16.dds", "24624_19296_BI16.dds"


def test_each_texture_is_in_the_season_of_its_own_latitude(tmp_path: Path) -> None:
    """In December: wherever the flight starts, no texture right for its place is built again."""
    lats = [parse_texture_name(n).center[0] for n in (JAMAICA, FLORIDA, NEW_YORK)]
    assert lats == [pytest.approx(18, abs=1), pytest.approx(26, abs=1), pytest.approx(40.7, abs=1)]
    pack = region(tmp_path)
    cache = ChunkCache(tmp_path / "c.sqlite")
    s = streamer(pack, cache, "winter", north="winter")
    assert s.look_of(JAMAICA) == Look() and s.look_of(NEW_YORK) == DEFAULT_LOOKS["winter"]
    assert 0 < s.look_of(FLORIDA).vegetation < DEFAULT_LOOKS["winter"].vegetation
    for name in (JAMAICA, FLORIDA, NEW_YORK):
        finish(s, name, look=s.look_of(name))
    assert s.other_look == {}
    assert not s.choose_season("summer", "a start in Jamaica", north="winter")
    assert s.other_look == {}
    s.last_fix = Fix(18.0, -76.8)
    assert s.season_here() == "summer"
    s.last_fix = Fix(40.7, -74.0)
    assert s.season_here() == "winter"

    s.save(closed=True)  # and at the next start
    back = streamer(pack, cache, "summer", north="winter")
    assert set(back.built) == {JAMAICA, FLORIDA, NEW_YORK} and back.other_look == {}

    # in July only Jamaica's is right still, and each is found again in December
    assert s.choose_season("summer", "July", north="summer")
    assert set(s.other_look) == {FLORIDA, NEW_YORK}
    s.save(closed=True)
    back = streamer(pack, cache, "winter", north="winter")
    assert back.other_look == {} and back.level_of(NEW_YORK) == 0
    cache.close()


def test_the_log_says_a_start_s_season_when_no_colours_change(tmp_path: Path) -> None:
    """From Havana to a start in California the same week: the log said summer to the end, the
    textures rightly winter's (2026-12-31). Asked again for the same start, it says it once."""
    pack = region(tmp_path)
    cache = ChunkCache(tmp_path / "c.sqlite")
    logs: list[str] = []
    s = streamer(pack, cache, "summer", logs, north="winter")
    logs.clear()
    for _ in range(3):
        assert not s.choose_season("winter", "X-Plane's date, 31 Dec, at 33.7°", north="winter")
    assert logs == [
        "season winter (X-Plane's date, 31 Dec, at 33.7°): "
        "the colours of each place stay as they were"
    ]
    assert not s.choose_season("summer", "X-Plane's date, 31 Dec, at 23.0°", north="winter")
    assert len(logs) == 2 and logs[-1].startswith("season summer (")
    cache.close()


def test_a_season_chosen_in_the_settings_is_everywhere(tmp_path: Path) -> None:
    pack = region(tmp_path)
    cache = ChunkCache(tmp_path / "c.sqlite")
    s = streamer(pack, cache, "winter", north="winter")
    s.built = dict.fromkeys((JAMAICA, FLORIDA, NEW_YORK), 0)
    s.save(closed=True)
    s = streamer(pack, cache, "winter")
    assert s.look_of(JAMAICA) == DEFAULT_LOOKS["winter"]
    assert set(s.other_look) == {JAMAICA, FLORIDA}
    s.last_fix = Fix(18.0, -76.8)
    assert s.season_here() == "winter"
    cache.close()


def test_the_flight_s_date_gives_the_northern_season(tmp_path: Path) -> None:
    from orthostudio.live.session import _season_for

    season_for = _season_for(tmp_path)
    assert season_for(-17.6, day(12, 30))[::2] == ("summer", "winter")  # Tahiti
    assert season_for(-34.0, day(7, 14))[::2] == ("winter", "summer")  # Sydney
    assert season_for(45.0, day(10, 13))[::2] == ("autumn", "autumn")
