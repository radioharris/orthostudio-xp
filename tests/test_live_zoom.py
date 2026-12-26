# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The zoom set, as AutoOrtho's max_zoom and max_zoom_near_airports: each texture's file at the size
of its zoom from the start (1024 px two zooms below the mesh's, 8192 px one above), an 8192 px file
built from a far level holding its copy above it, a new zoom laying the pack out again without
losing what was built, where the 8192 px level gets its photos, and its copy when they are late."""

from __future__ import annotations

import json
import math
import random
import time
from pathlib import Path

import pytest

from live_helpers import (
    NAMES,
    FakeDownloader,
    Image,
    disk_clones,
    make_source,
    make_squares,
    make_xplane,
    set_up,
    square_of,
    unbuilt,
)
from orthostudio.live import dds, session, streamer
from orthostudio.live.cache import ChunkCache
from orthostudio.live.evict import texture_bytes
from orthostudio.live.filesystem import folder_link
from orthostudio.live.geo import bearing_deg, parse_texture_name
from orthostudio.live.region import (
    LAYOUT_FIXED,
    LAYOUT_GROWING,
    NEUTRAL_LEVEL,
    REGION_MARKER,
    Zooms,
    ensure_neutral,
    needs_relayout,
    neutral_file,
    region_layout,
    region_zooms,
    relayout,
    set_zooms,
)
from orthostudio.live.streamer import Fix, Streamer
from orthostudio.live.texture import (
    copy_up,
    double_bc1,
    downgrade,
    needs_copy,
    parent_keys,
    piece_keys,
    write_sparse,
)

AIRPORT = "93184_132608_BI18"  # a ZL18 texture inside NAMES[0]: the mesh's airports
# ZL16 textures in a row eastwards from NAMES[0], one every 6.8 km (45.4° N)
ROW = tuple(f"23296_{33152 + 16 * k}_BI16" for k in range(12))


def quiet(_: str) -> None:
    pass


def live_names_for(pack: Path):
    from live_helpers import live_names

    return live_names(pack)


def side_of(path: Path) -> int:
    """The width a DDS file's header gives."""
    return int.from_bytes(path.read_bytes()[16:20], "little")


def region(root: Path, zooms: Zooms | None = None, textures=(*NAMES, AIRPORT)) -> Path:
    """A pack set up, the files of its squares made as round the aircraft."""
    pack = root / "pack"
    source = make_source(root, tile=(45, 6), textures=textures)
    set_up(source, pack, log=quiet, zooms=zooms)
    make_squares(pack)
    return pack


def levels_from(top: int, file_top: int) -> list[bytes]:
    """Levels ``top`` down, each byte its level's number (+10, so that no level reads as 0)."""
    layout = dds.level_layout(file_top)
    return [bytes([10 + file_top + k]) * n for k, (_, n) in enumerate(layout)][top - file_top :]


def level_bytes(path: Path, level: int, file_top: int) -> bytes:
    offset, length = dds.level_layout(file_top)[level - file_top]
    return path.read_bytes()[offset : offset + length]


def record(pack: Path, textures: dict[str, int], **more) -> None:
    """What the streamer saves: the textures built, to which level (and, before, those grown)."""
    meta = {"textures": textures, "seen": {}, **more}
    (pack / "_live" / "ortho.json").write_text(json.dumps(meta))


def recorded(pack: Path) -> dict:
    return json.loads((pack / "_live" / "ortho.json").read_text())


def sharp_file(pack: Path, name: str) -> Path:
    """A texture built from its 8192 px level, in its 8192 px file."""
    path = pack / "textures" / name
    base = ensure_neutral(pack, -1)
    write_sparse(path, -1, levels_from(-1, -1), base=base, file_top=-1)
    return path


def as_layout(pack: Path, zooms: Zooms, layout: int | None) -> None:
    """The pack's marker as an older Live wrote it (``layout`` None: no layout at all)."""
    marker = pack / REGION_MARKER
    meta = json.loads(marker.read_text())
    meta["zooms"] = {"max_zoom": zooms.max_zoom, "max_zoom_airports": zooms.max_zoom_airports}
    if layout is None:
        meta.pop("layout", None)
    else:
        meta["layout"] = layout
    marker.write_text(json.dumps(meta))


# --- the copy of a level, twice as wide ---------------------------------------------------------


def pixel_indices(blob: bytes, side: int) -> list[list[tuple[int, int, int]]]:
    """Every pixel of a BC1 level as (its block's two colours, its index): what it shows."""
    n = side // 4
    out = [[(0, 0, 0)] * side for _ in range(side)]
    for by in range(n):
        for bx in range(n):
            at = 8 * (by * n + bx)
            c0 = int.from_bytes(blob[at : at + 2], "little")
            c1 = int.from_bytes(blob[at + 2 : at + 4], "little")
            bits = int.from_bytes(blob[at + 4 : at + 8], "little")
            for y in range(4):
                for x in range(4):
                    out[4 * by + y][4 * bx + x] = (c0, c1, (bits >> (2 * (4 * y + x))) & 3)
    return out


def test_the_copy_is_the_level_doubled() -> None:
    """Each pixel of the copy shows what the level's pixel under it shows: its block's colours
    and index, nothing decoded or encoded again."""
    rng = random.Random(7)
    side = 16
    blob = bytes(rng.randrange(256) for _ in range((side // 4) ** 2 * 8))
    copy = double_bc1(blob, side)
    assert len(copy) == 4 * len(blob)
    small, big = pixel_indices(blob, side), pixel_indices(copy, 2 * side)
    for y in range(2 * side):
        for x in range(2 * side):
            assert big[y][x] == small[y // 2][x // 2]


def test_an_8192_file_built_from_a_far_level_holds_its_copy(tmp_path: Path) -> None:
    """X-Plane counts a file's levels from its top: it reads the far levels of an 8192 px file (at
    72 km, at load) before their photos come, and finds there the copy of the level below. Nearer,
    the photos are there first: no copy, each would take four times the disk of its level."""
    assert [needs_copy(level, -1) for level in range(-1, 5)] == [False] * 4 + [True] * 2
    assert not needs_copy(4, 0)  # a 4096 px file: X-Plane reads each level where it is built
    pack = region(tmp_path, Zooms(17, 18))
    neutral = ensure_neutral(pack, -1)
    path = pack / "textures" / f"{NAMES[0]}.dds"
    write_sparse(path, 3, levels_from(3, -1), base=neutral, file_top=-1, copy_above=True)
    assert side_of(path) == 8192
    assert level_bytes(path, 2, -1) == double_bc1(levels_from(3, -1)[0], 512)
    for level in (-1, 0, 1):  # above the copy: the neutral colour, never read that early
        assert level_bytes(path, level, -1) == unbuilt(level_bytes(neutral, level, -1), tmp_path)
    for level in (3, 4):
        assert level_bytes(path, level, -1) == levels_from(level, -1)[0]

    near = pack / "textures" / f"{NAMES[1]}.dds"
    write_sparse(near, 0, levels_from(0, -1), base=neutral, file_top=-1)
    assert level_bytes(near, -1, -1) == unbuilt(level_bytes(neutral, -1, -1), tmp_path)
    copy_up(near, neutral, -1)  # its photos late: the 4096 px level copied up, nothing else
    assert level_bytes(near, -1, -1) == double_bc1(levels_from(0, -1)[0], 4096)
    for level in range(5):
        assert level_bytes(near, level, -1) == levels_from(level, -1)[0]


# --- the pack's layout --------------------------------------------------------------------------


def test_the_pack_laid_out_for_the_zoom(tmp_path: Path) -> None:
    """Away from airports ZL14: 1024 px files; around them ZL19: 8192 px ones, from the start."""
    pack = region(tmp_path, Zooms(max_zoom=14, max_zoom_airports=19))
    textures = pack / "textures"
    assert side_of(textures / f"{NAMES[0]}.dds") == 1024
    assert side_of(textures / f"{AIRPORT}.dds") == 8192
    assert (textures / f"{AIRPORT}.dds").stat().st_size == dds.file_size(8192)
    assert (pack / neutral_file(2)).exists() and (pack / neutral_file(-1)).exists()
    assert region_layout(pack) == (Zooms(14, 19), LAYOUT_FIXED)
    assert not needs_relayout(pack, Zooms(14, 19))
    assert needs_relayout(pack, Zooms(16, 19))


def test_every_pair_of_zooms_the_window_offers(tmp_path: Path) -> None:
    """Each zoom sizes its own textures, whatever the other is, both in a new pack and when an
    existing one changes."""
    side = {(16, 15): 2048, (16, 16): 4096, (16, 17): 8192}
    side |= {(18, 15): 512, (18, 16): 1024, (18, 17): 2048, (18, 18): 4096, (18, 19): 8192}
    changed = region(tmp_path / "changed", Zooms(16, 18))
    for ground in (15, 16, 17):
        for airports in range(ground, 20):
            zooms = Zooms(ground, airports)
            relayout(changed, zooms, log=quiet)
            for pack in (region(tmp_path / f"{ground}-{airports}", zooms), changed):
                assert region_zooms(pack) == zooms and not needs_relayout(pack, zooms)
                sides = [side_of(pack / "textures" / f"{name}.dds") for name in (NAMES[0], AIRPORT)]
                assert sides == [side[16, ground], side[18, airports]], zooms


def test_the_mesh_zooms_are_the_pack_as_it_was(tmp_path: Path) -> None:
    """A pack set up before zooms could be set: 4096 px everywhere, the same as ZL16 and ZL18."""
    pack = region(tmp_path)
    assert side_of(pack / "textures" / f"{NAMES[0]}.dds") == 4096
    assert not needs_relayout(pack, Zooms(16, 18))
    assert relayout(pack, Zooms(16, 18), log=quiet) == 0
    assert region_zooms(pack) == Zooms(16, 18)


def test_a_new_zoom_keeps_what_is_built(tmp_path: Path) -> None:
    pack = region(tmp_path)
    built = pack / "textures" / f"{NAMES[0]}.dds"
    write_sparse(built, 0, levels_from(0, 0), base=pack / neutral_file(0))
    record(pack, {built.name: 0})
    lines: list[str] = []

    # down to ZL14: a 1024 px file, its levels from 2 down the very ones built, nothing downloaded
    assert relayout(pack, Zooms(14, 18), log=lines.append) == 2  # the two ZL16 textures
    assert side_of(built) == 1024
    for level in range(2, 5):
        assert level_bytes(built, level, 2) == levels_from(level, 0)[0]
    assert recorded(pack)["textures"] == {built.name: 2}
    other = pack / "textures" / f"{NAMES[1]}.dds"
    assert other.read_bytes() == (pack / neutral_file(2)).read_bytes()  # still neutral
    assert side_of(pack / "textures" / f"{AIRPORT}.dds") == 4096  # airports untouched
    assert any("ZL16 textures: 2 to 1024 px" in line for line in lines)

    # up to ZL17: 8192 px, its levels kept, the sharper ones neutral
    assert relayout(pack, Zooms(17, 18), log=quiet) == 2
    assert side_of(built) == 8192
    assert level_bytes(built, 2, -1) == levels_from(2, 0)[0]
    neutral = pack / neutral_file(-1)
    for level in (-1, 0, 1):
        assert level_bytes(built, level, -1) == unbuilt(level_bytes(neutral, level, -1), tmp_path)
    assert other.read_bytes() == neutral.read_bytes()
    assert recorded(pack)["textures"] == {built.name: 2}
    assert not needs_relayout(pack, Zooms(17, 18))


def test_a_new_zoom_shared_by_several_processes_lays_out_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The textures shared between processes (the start's encoders, the user's « c'est long » of
    2026-10-10): every file and every level as one process alone lays them out, small chunks so
    that several processes have some."""
    from orthostudio.live import region as region_module

    monkeypatch.setattr(region_module, "RELAYOUT_CHUNK", 1)
    files = {}
    for workers in (1, 3):
        pack = region(tmp_path / str(workers))
        built = pack / "textures" / f"{NAMES[0]}.dds"
        write_sparse(built, 0, levels_from(0, 0), base=pack / neutral_file(0))
        record(pack, {built.name: 0})
        lines: list[str] = []
        assert relayout(pack, Zooms(17, 19), log=lines.append, workers=workers) == 3
        assert recorded(pack)["textures"] == {built.name: 0}
        assert region_zooms(pack) == Zooms(17, 19)
        files[workers] = {
            p.name: p.read_bytes() for p in (pack / "textures").iterdir() if p.suffix == ".dds"
        }
        assert any("by 3 processes" in line for line in lines) == (workers == 3)
    assert files[1] == files[3]
    assert side_of(tmp_path / "3" / "pack" / "textures" / f"{NAMES[0]}.dds") == 8192


def _all_squares(names) -> list[tuple[int, int]]:
    from orthostudio.live.evict import tiles_of

    return sorted(
        {
            square
            for entries in names.by_tile.values()
            for entry in entries
            for square in tiles_of(parse_texture_name(entry[0]))
        }
    )


def test_a_new_zoom_touches_no_texture_at_the_start(tmp_path: Path) -> None:
    """A new zoom in an instant, whatever the pilot has flown (the user: « si j'ai 100000 textures
    ... il va appliquer aux 100000 », 2026-10-10): no texture written, the squares made before no
    longer readable by X-Plane (made again as it comes), the levels recorded those the files
    hold."""
    from orthostudio.live.region import remove_aside

    pack = region(tmp_path)
    built = pack / "textures" / f"{NAMES[0]}.dds"
    write_sparse(built, 0, levels_from(0, 0), base=pack / neutral_file(0))
    record(pack, {built.name: 0})
    make_squares(pack)
    before = {p.name: p.read_bytes() for p in (pack / "textures").iterdir()}
    assert any((pack / "terrain").iterdir())
    lines: list[str] = []
    set_zooms(pack, Zooms(17, 19), lines.append)
    assert {p.name: p.read_bytes() for p in (pack / "textures").iterdir()} == before
    assert not any((pack / "terrain").iterdir())  # X-Plane reads none of them at its old size
    assert recorded(pack)["textures"] == {built.name: 0}
    assert region_layout(pack) == (Zooms(17, 19), LAYOUT_FIXED)
    assert not needs_relayout(pack, Zooms(17, 19))
    assert any("as its square's files are made" in line for line in lines)
    remove_aside(pack)  # the thread's work, done here
    assert not list(pack.glob(".terrain-old-*"))
    # down again: an 8192 px level recorded stays while the file holds it, until its square
    record(pack, {built.name: -1})
    set_zooms(pack, Zooms(16, 18), quiet)
    assert recorded(pack)["textures"] == {built.name: -1}


def test_a_zoom_set_back_before_a_square_is_made_again_builds_nothing_again(
    tmp_path: Path,
) -> None:
    """17/19, 16/18, then 17/19 again before the aircraft came near a texture: its 8192 px level,
    still in its file, is neither forgotten nor built again (29 textures downloaded and built a
    second time at a start round Toulouse, 2026-10-10); set to 4096 px only once its square is
    made at 16/18, its level recorded then. The map shows what X-Plane will show meanwhile."""
    from orthostudio.live.mapdata import rows_of
    from orthostudio.live.region import file_tops

    pack = region(tmp_path, Zooms(17, 19))
    path = sharp_file(pack, f"{NAMES[0]}.dds")
    record(pack, {path.name: -1})

    def made(zooms: Zooms) -> dict[str, int]:
        set_zooms(pack, zooms, quiet)
        names = live_names_for(pack)
        refitted: dict[str, int] = {}
        names.level_of = {path.name: recorded(pack)["textures"][path.name]}.get
        names.refit = refitted.__setitem__
        names.building = lambda _: False
        for each in _all_squares(names):
            names.make(each)
        return refitted

    set_zooms(pack, Zooms(16, 18), quiet)  # a start at 16/18, gone before the aircraft came
    assert recorded(pack)["textures"] == {path.name: -1} and side_of(path) == 8192
    [(*_, photos, _)] = rows_of(recorded(pack)["textures"], file_tops(pack))
    assert photos == 16  # X-Plane will show its 4096 px level, no sharper
    assert made(Zooms(17, 19)) == {}  # back at 17/19: nothing to set, nothing to build
    assert side_of(path) == 8192 and level_bytes(path, -1, -1) == levels_from(-1, -1)[0]
    assert made(Zooms(16, 18)) == {path.name: 0}  # its square made at 16/18: 4096 px now
    assert side_of(path) == 4096


def test_a_square_made_after_a_new_zoom_has_its_textures_at_its_size_first(
    tmp_path: Path,
) -> None:
    """Each texture set to the new zoom's size as its square is made, its levels kept, nothing
    downloaded; its terrain files only then, so that X-Plane never reads one at its old size; a
    texture being built at its old size makes the square wait, a moment."""
    from orthostudio.live.names import SquareWaitError
    from orthostudio.live.texture import resize

    pack = region(tmp_path)
    built = pack / "textures" / f"{NAMES[0]}.dds"
    write_sparse(built, 0, levels_from(0, 0), base=pack / neutral_file(0))
    record(pack, {built.name: 0})
    make_squares(pack)
    set_zooms(pack, Zooms(17, 19), quiet)
    names = live_names_for(pack)
    levels = {built.name: 0}
    refitted: dict[str, int] = {}
    names.level_of = levels.get
    names.refit = refitted.__setitem__
    square = square_of(NAMES[0])
    # being built: the square waits, nothing of it readable yet
    names.building = lambda name: name == built.name
    with pytest.raises(SquareWaitError):
        names.make(square)
    assert not any((pack / "terrain").iterdir())
    assert side_of(built) == 4096  # the builder's, not touched
    # built: the square is made
    resize(built, 0, 0, -1, ensure_neutral(pack, -1))
    names.building = lambda name: False
    for each in _all_squares(names):
        names.make(each)
    assert side_of(built) == 8192
    assert level_bytes(built, 0, -1) == levels_from(0, 0)[0]
    neutral = pack / neutral_file(-1)
    for name in NAMES[1:]:
        assert (pack / "textures" / f"{name}.dds").read_bytes() == neutral.read_bytes()
    assert side_of(pack / "textures" / f"{AIRPORT}.dds") == 8192  # ZL19 round airports
    assert any((pack / "terrain").iterdir())
    # one not being built is set by the square's making, its level said to the builder
    write_sparse(built, 0, levels_from(0, 0), base=pack / neutral_file(0))  # back to 4096 px
    names.make(square)
    assert side_of(built) == 8192 and refitted == {built.name: 0}


def test_a_square_waits_for_a_texture_the_builder_took_not_for_one_queued(
    tmp_path: Path,
) -> None:
    """A texture only queued is set to the new zoom's size with its square at once; one the
    builder took makes its square wait until it is written. Waiting for the queued ones too held
    a start's square past GIVE_UP_S and X-Plane went on without it (three starts, 2026-10-10)."""
    s = row_streamer(tmp_path)
    assert s.names is not None
    name = f"{ROW[0]}.dds"
    s.queue[name] = (1.0, -1)
    assert not s.names.building(name)
    s.in_flight[name] = s.queue.pop(name)
    assert s.names.building(name)


def test_a_texture_is_set_to_a_new_zoom_even_before_its_neutral_texture_is_made(
    tmp_path: Path,
) -> None:
    """A built texture set to a size no texture had yet: its neutral texture made first. Its
    absence made the setting fail without a word, and the square readable with the texture at
    its old size (found by the test of several processes, 2026-10-10)."""
    pack = region(tmp_path)
    built = pack / "textures" / f"{NAMES[0]}.dds"
    write_sparse(built, 0, levels_from(0, 0), base=pack / neutral_file(0))
    record(pack, {built.name: 0})
    make_squares(pack)
    set_zooms(pack, Zooms(17, 19), quiet)
    from orthostudio.live.names import run_ops

    (pack / neutral_file(-1)).unlink(missing_ok=True)
    # the texture alone, as a process given a share of a square's textures may have it
    result = run_ops(str(pack), [("fit", -1, str(built), 0)])
    assert result["fitted"] == {built.name: 0} and not result["errors"]
    assert side_of(built) == 8192
    assert level_bytes(built, 0, -1) == levels_from(0, 0)[0]


def test_a_texture_not_yet_at_the_zoom_s_size_is_made_coarser_or_copied_up_as_it_is(
    tmp_path: Path,
) -> None:
    """Made coarser for the disk, or its 8192 px level copied up, a texture a new zoom has not
    reached yet is read at the size its header gives, and written at the zoom's."""
    pack = region(tmp_path)
    path = pack / "textures" / f"{NAMES[0]}.dds"
    write_sparse(path, 0, levels_from(0, 0), base=pack / neutral_file(0))  # 4096 px
    downgrade(path, 2, ensure_neutral(pack, -1), file_top=-1)  # the zoom's 8192 px file
    assert side_of(path) == 8192
    assert level_bytes(path, 2, -1) == levels_from(2, 0)[0]
    write_sparse(path, 0, levels_from(0, 0), base=pack / neutral_file(0))
    copy_up(path, ensure_neutral(pack, -1), -1)
    assert side_of(path) == 8192
    assert level_bytes(path, 0, -1) == levels_from(0, 0)[0]


def test_an_8192_texture_keeps_its_size_while_its_zoom_goes_that_far(tmp_path: Path) -> None:
    pack = region(tmp_path, Zooms(17, 18))
    path = sharp_file(pack, f"{NAMES[0]}.dds")
    record(pack, {path.name: -1})
    assert not needs_relayout(pack, Zooms(17, 18))
    assert needs_relayout(pack, Zooms(17, 19))  # the airports' textures: 8192 px too now

    # back to ZL16: 4096 px, its levels from 0 down the ones built at 8192 px
    assert relayout(pack, Zooms(16, 18), log=quiet) == 2
    assert side_of(path) == 4096
    for level in range(5):
        assert level_bytes(path, level, 0) == levels_from(level, -1)[0]
    assert recorded(pack)["textures"] == {path.name: 0}


def test_a_pack_whose_textures_grew(tmp_path: Path) -> None:
    """A pack of ZL17 from when textures started at 4096 px and grew to 8192 px in flight: laid
    out once more, every file at 8192 px, its levels kept; the grown ones as they are."""
    pack = region(tmp_path, Zooms(16, 18))
    grown = sharp_file(pack, f"{NAMES[0]}.dds")
    built = pack / "textures" / f"{NAMES[1]}.dds"
    write_sparse(built, 0, levels_from(0, 0), base=pack / neutral_file(0))
    record(pack, {grown.name: -1, built.name: 0}, grown=[grown.name])
    as_layout(pack, Zooms(17, 18), LAYOUT_GROWING)
    before = grown.read_bytes()

    assert needs_relayout(pack, Zooms(17, 18))
    assert relayout(pack, Zooms(17, 18), log=quiet) == 1
    assert grown.read_bytes() == before
    assert side_of(built) == 8192
    assert level_bytes(built, -1, -1) == unbuilt(
        level_bytes(pack / neutral_file(-1), -1, -1), tmp_path
    )
    assert level_bytes(built, 0, -1) == levels_from(0, 0)[0]
    assert side_of(pack / "textures" / f"{AIRPORT}.dds") == 4096  # ZL18: the mesh's own
    assert "grown" not in recorded(pack)
    assert region_layout(pack) == (Zooms(17, 18), LAYOUT_FIXED)


def test_a_pack_of_8192_px_files_without_copies(tmp_path: Path) -> None:
    """The first layout: 8192 px files from the start, but none with the copy: each file built from
    a far level gets it, the others are left as they are."""
    pack = region(tmp_path, Zooms(17, 18))
    far, near = (pack / "textures" / f"{name}.dds" for name in NAMES)
    neutral = ensure_neutral(pack, -1)
    write_sparse(far, 3, levels_from(3, -1), base=neutral, file_top=-1)  # as the first layout
    write_sparse(near, 1, levels_from(1, -1), base=neutral, file_top=-1)
    record(pack, {far.name: 3, near.name: 1})
    as_layout(pack, Zooms(17, 18), None)
    before = near.read_bytes()

    assert region_layout(pack) == (Zooms(17, 18), 1)
    assert relayout(pack, Zooms(17, 18), log=quiet) == 1
    assert level_bytes(far, 2, -1) == double_bc1(levels_from(3, -1)[0], 512)
    assert near.read_bytes() == before
    assert recorded(pack)["textures"] == {far.name: 3, near.name: 1}


def test_an_8192_texture_on_the_disk_and_made_coarser(tmp_path: Path) -> None:
    """Its disk, the copy counted; made coarser, it keeps its size, the copy above what it keeps.
    Counted in the disk's steps (evict.ALLOC_BLOCK): equal give or take two of them."""
    from orthostudio.live.evict import ALLOC_BLOCK

    def about(a: int, b: int) -> bool:
        return abs(a - b) <= 2 * ALLOC_BLOCK

    assert about(texture_bytes(-1, -1), 4096 + sum(n for _, n in dds.level_layout(-1)))
    assert texture_bytes(-1, -1) > 4 * texture_bytes(0) - 1_000_000
    assert about(texture_bytes(0, -1), texture_bytes(0))  # no copy: its photos come first
    assert about(texture_bytes(3, -1), texture_bytes(3) + dds.level_layout(2)[0][1])
    assert about(texture_bytes(4, -1), texture_bytes(4) + dds.level_layout(3)[0][1])
    assert texture_bytes(4, 0) == texture_bytes(4)
    pack = region(tmp_path, Zooms(17, 18))
    path = sharp_file(pack, f"{NAMES[0]}.dds")
    neutral = pack / neutral_file(-1)
    downgrade(path, 4, neutral, file_top=-1)
    assert side_of(path) == 8192
    assert level_bytes(path, 4, -1) == levels_from(4, -1)[0]
    assert level_bytes(path, 3, -1) == double_bc1(levels_from(4, -1)[0], 256)
    assert level_bytes(path, 0, -1) == unbuilt(level_bytes(neutral, 0, -1), tmp_path)
    downgrade(path, NEUTRAL_LEVEL, neutral, file_top=-1)
    assert path.read_bytes() == neutral.read_bytes()


def test_no_new_zoom_under_a_running_xplane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """X-Plane keeps a texture at the size it first read: the pack is laid out again only once it
    has quit, a zoom below the mesh's or above alike."""
    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    xp = make_xplane(tmp_path)
    pack = region(tmp_path, Zooms(16, 18))
    folder_link(pack, xp / "Custom Scenery" / "z_osxp_live")  # as Live links it here
    monkeypatch.setattr(session, "xplane_running", lambda: True)
    monkeypatch.setattr(session, "is_installed", lambda *a: True)
    options = session.Options(
        xplane=xp, pack=pack, source=tmp_path / "z_ao_test", max_zoom=14, no_plugin=True
    )
    for zoom in (14, 17):
        options.max_zoom = zoom
        with pytest.raises(session.RefusedError, match="zoom changed and X-Plane is running"):
            session.prepare(options, log=quiet)
        assert side_of(pack / "textures" / f"{NAMES[0]}.dds") == 4096  # untouched

    options.max_zoom = 16  # the zoom it has: it may run
    session.prepare(options, log=quiet)
    assert region_layout(pack) == (Zooms(16, 18), LAYOUT_FIXED)


def test_no_new_night_size_under_a_running_xplane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pack with night textures of the old size is refused while X-Plane runs, and made again once
    it has quit."""
    from orthostudio.live.region import NIGHT_SMALLER, night_smaller, set_night

    monkeypatch.setenv("OSXP_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    xp = make_xplane(tmp_path)
    pack = region(tmp_path, Zooms(16, 18))
    folder_link(pack, xp / "Custom Scenery" / "z_osxp_live")
    set_night(pack, True, quiet)
    (pack / NIGHT_SMALLER).write_bytes(b"black")
    running = [True]
    monkeypatch.setattr(session, "xplane_running", lambda: running[0])
    monkeypatch.setattr(session, "is_installed", lambda *a: True)
    options = session.Options(
        xplane=xp, pack=pack, source=tmp_path / "z_ao_test", max_zoom=16, no_plugin=True
    )
    options.night = True
    with pytest.raises(session.RefusedError, match="new size and X-Plane is running"):
        session.prepare(options, log=quiet)
    assert night_smaller(pack)
    running[0] = False
    session.prepare(options, log=quiet)
    assert not night_smaller(pack)


# --- where the 8192 px level gets its photos ------------------------------------------------------


def row_streamer(tmp_path: Path, reach_km: float = 20.0, **kw) -> Streamer:
    pack = region(tmp_path, Zooms(17, 18), textures=ROW)
    cache = ChunkCache(tmp_path / "c.sqlite")
    return Streamer(
        pack,
        cache,
        FakeDownloader,
        max_zoom=17,
        max_zoom_airports=18,
        reach_km=reach_km,
        log=quiet,
        **kw,
    )


def at(k: int, **kw) -> Fix:
    lat, lon = parse_texture_name(f"{ROW[k]}.dds").center
    return Fix(lat, lon, **kw)


def sharp(jobs: dict) -> list[int]:
    """Which textures of the row are to get their 8192 px photos."""
    return [k for k, name in enumerate(ROW) if jobs.get(f"{name}.dds", (0, 0))[1] == -1]


def test_what_a_start_waits_for(tmp_path: Path) -> None:
    """At a start: the 8192 px within 15.1 km, the rings' 13.6 with the flight's margin (a start
    without it from 2026-10-20 to 2026-11-11), which X-Plane waits for (urgency <= 0); farther,
    each level of these 8192 px files where X-Plane reads it, a ring before a 4096 px file's,
    widened by the camera's reach even in the cockpit."""
    s = row_streamer(tmp_path)
    jobs = s.plan(at(0), x_plane_there=False, starting=True)
    assert sharp(jobs) == [0, 1, 2]  # 0, 6.8 and 13.57 km, within 15.1; 20.4 km beyond
    for k in (0, 1, 2):
        assert jobs[f"{ROW[k]}.dds"][0] <= 0
    # 4096 px out to 40.8 km, 2048 px from 47.6 km
    assert [jobs[f"{name}.dds"][1] for name in ROW[3:8]] == [0, 0, 0, 0, 1]
    s.cache.close()


def test_a_start_plans_x_plane_s_4096_px_ring_with_the_margin(tmp_path: Path) -> None:
    """X-Plane's 4096 px ring lies within a few hundred metres of 14 km, past the rings' 13.6: a
    texture 13.9 km from a start near LAX was read at 4096 px before Live built it, black at night,
    in every flight (2026-11-11). A start plans it with the flight's margin, and waits for it."""
    s = row_streamer(tmp_path)
    lat, lon = parse_texture_name(f"{ROW[0]}.dds").center
    west = lon - 0.4 / (111.195 * math.cos(math.radians(lat)))  # the third one 13.97 km away
    jobs = s.plan(Fix(lat, west), x_plane_there=False, starting=True)
    assert sharp(jobs) == [0, 1, 2]
    assert jobs[f"{ROW[2]}.dds"][0] <= 0  # X-Plane waits for it
    s.cache.close()


def test_a_start_builds_x_plane_s_4096_px_ring_at_the_default_zooms(tmp_path: Path) -> None:
    """The default zooms (16/18) and no camera reach: a texture 13.97 km from a start gets its
    4096 px level, and X-Plane waits for it, as near LAX (2026-11-11); the aircraft standing, the
    same (the rings' margin always, 2026-11-12)."""
    pack = region(tmp_path, Zooms(16, 18), textures=ROW)
    cache = ChunkCache(tmp_path / "c.sqlite")
    s = Streamer(
        pack,
        cache,
        FakeDownloader,
        max_zoom=16,
        max_zoom_airports=18,
        reach_km=0.0,
        log=quiet,
    )
    lat, lon = parse_texture_name(f"{ROW[0]}.dds").center
    west = lon - 0.4 / (111.195 * math.cos(math.radians(lat)))  # the third one 13.97 km away
    urgency, level = s.plan(Fix(lat, west), x_plane_there=False, starting=True)[f"{ROW[2]}.dds"]
    assert (level, urgency <= 0) == (0, True)
    standing = s.plan(Fix(lat, west, gs_ms=0.0), x_plane_there=False)
    assert standing[f"{ROW[2]}.dds"][1] == 0
    cache.close()


def test_the_levels_x_plane_reads_now_come_first(tmp_path: Path) -> None:
    """A texture built at 256 px that the aircraft flies over: its 4096 px in the end, not due
    yet, but the level X-Plane reads now (its 1024 px) built first, urgent. Once the levels read
    now are there, the sharpest waits for its ring again."""
    pack = region(tmp_path, Zooms(16, 18), textures=ROW)
    cache = ChunkCache(tmp_path / "c.sqlite")
    s = Streamer(
        pack, cache, FakeDownloader, max_zoom=16, max_zoom_airports=18, reach_km=0.0, log=quiet
    )
    far = f"{ROW[4]}.dds"  # 27.2 km east
    lat, lon = parse_texture_name(f"{ROW[0]}.dds").center
    tlat, tlon = parse_texture_name(far).center
    fix = Fix(lat, lon, gs_ms=250.0, trk_deg=bearing_deg(lat, lon, tlat, tlon))
    s.built[far] = 4  # its 256 px level
    urgency, level = s.plan(fix)[far]
    assert (level, urgency <= 0) == (2, True)  # its 1024 px, read now
    s.built[far] = 2
    urgency, level = s.plan(fix)[far]
    assert (level, urgency > 0) == (0, True)  # its 4096 px, read at 15.1 km
    cache.close()


def test_in_flight_all_around_and_ahead(tmp_path: Path) -> None:
    """In flight: within 15 km of the path ahead, the aircraft and the camera, whatever the way it
    flies, nothing guessed of where it turns; urgent once X-Plane reads them (13.6 km). The path is
    two minutes long: in a turn, five minutes swept 38 km of it all around the aircraft. Their
    4096 px levels built: before, those X-Plane reads now come first, one step at a time
    (test_the_levels_x_plane_reads_now_come_first), the 8192 px after."""
    s = row_streamer(tmp_path)
    nothing = s.plan(at(0, gs_ms=150.0, trk_deg=90.0), x_plane_there=False)
    assert nothing[f"{ROW[3]}.dds"][1] == 0  # its 4096 px, read now with the reach
    assert nothing[f"{ROW[3]}.dds"][0] <= 0
    for name in ROW:
        s.built[f"{name}.dds"] = 0
    east = s.plan(at(0, gs_ms=150.0, trk_deg=90.0), x_plane_there=False)
    assert sharp(east) == list(range(5))  # the path: 13.5 km ahead, 15.1 km around its end
    assert east[f"{ROW[1]}.dds"][0] <= 0  # 6.8 km: X-Plane reads it now
    assert east[f"{ROW[2]}.dds"][0] <= 0  # 13.57 km: within 13.6, read now too
    assert east[f"{ROW[3]}.dds"][0] > 0  # 20.4 km: not yet
    west = s.plan(at(0, gs_ms=150.0, trk_deg=270.0), x_plane_there=False)
    assert sharp(west) == [0, 1, 2]  # behind: those around the aircraft still
    s.cache.close()


def test_a_plan_keeps_its_clock_for_every_texture(tmp_path: Path) -> None:
    """A texture farther on, whose level read now is worked out in the plan, leaves the plan's
    clock to the textures after it: the time each was last needed (kept for the disk's budget),
    and a texture built without some pieces made again once its wait is over."""
    import time as clock

    s = row_streamer(tmp_path)
    for name in ROW:
        s.built[f"{name}.dds"] = 0
    patched = f"{ROW[1]}.dds"
    s.patchy[patched] = (clock.time() - 1.0, 1, True)  # its wait over
    before = clock.time()
    jobs = s.plan(at(0, gs_ms=150.0, trk_deg=90.0), x_plane_there=False)
    assert s.seen and min(s.seen.values()) >= before - 1.0  # times, never a level
    assert patched in jobs  # built again, as sharp
    s.cache.close()


def test_the_8192_px_in_three_dimensions(tmp_path: Path) -> None:
    """X-Plane measures from the aircraft in three dimensions: up to 4.0 km from the ground (the
    screen, shown_8192_m) the height adds little to a texture's 13.6 km, higher no 8192 px level
    gets its photos (test_no_8192_px_photos_where_the_screen_cannot_show_them); a camera down low
    changes nothing."""
    s = row_streamer(tmp_path)
    for name in ROW:  # their 4096 px built: the 8192 px is the next step
        s.built[f"{name}.dds"] = 0
    north = {"gs_ms": 200.0, "trk_deg": 0.0}  # the row is east: only its distance counts
    assert sharp(s.plan(at(0, **north), x_plane_there=False)) == [0, 1, 2]
    low = at(0, agl_m=3_900.0, **north)  # 12,800 ft: 14.1 km in three dimensions
    assert sharp(s.plan(low, x_plane_there=False)) == [0, 1, 2]
    assert sharp(s.plan(at(0, agl_m=5_000.0, **north), x_plane_there=False)) == []  # 16,400 ft
    assert sharp(s.plan(at(0, agl_m=10_700.0, **north), x_plane_there=False)) == []  # FL350
    low_camera = at(0, agl_m=10_700.0, **north)  # X-Plane takes nothing more for a camera
    low_camera.cam_lat, low_camera.cam_lon = at(5).lat, at(5).lon
    low_camera.cam_agl_m = 300.0
    assert sharp(s.plan(low_camera, x_plane_there=False)) == []
    s.cache.close()


def test_a_fast_descent_gets_its_8192_px_photos_where_it_will_be_low(tmp_path: Path) -> None:
    """Descending, a texture gets its 8192 px photos where the aircraft will be near enough its
    ground for the screen to show them as it passes it (4.0 km here), by its vertical speed over
    the time it takes to get there; the ground it flies over still higher keeps the copy. Their
    urgency is from now."""
    s = row_streamer(tmp_path)
    for name in ROW:
        s.built[f"{name}.dds"] = 0
    # 19,700 ft from the ground at 3,900 ft a minute, 150 m/s along the row: it passes the
    # textures 6.8 km apart 45 s apart, and is 18 km on at the path's end, 11,800 ft up
    plan = s.plan(at(0, agl_m=6_000.0, vs_ms=-20.0, gs_ms=150.0, trk_deg=90.0), x_plane_there=False)
    assert sharp(plan) == [3, 4]  # 3,600 m when passed; 4,200 at the third, 5,100 at the second
    assert plan[f"{ROW[3]}.dds"][0] > 0  # 21 km from the aircraft now: not urgent
    level = s.plan(at(0, agl_m=6_000.0, gs_ms=150.0, trk_deg=90.0), x_plane_there=False)
    assert sharp(level) == []  # level up there: none
    s.cache.close()


def test_no_8192_px_photos_where_the_screen_cannot_show_them(tmp_path: Path) -> None:
    """Where the aircraft passes higher from the ground than the screen shows an 8192 px level
    from (4.0 km here) it gets no photos. Those X-Plane is about to read get the copy of their
    4096 px level, never the neutral colour; at a start, where X-Plane gives no height, their
    photos; not for a camera down low, X-Plane taking the levels for the aircraft."""
    s = row_streamer(tmp_path)
    for k in (0, 1, 2):
        s.built[f"{ROW[k]}.dds"] = 0
    west = {"gs_ms": 150.0, "trk_deg": 270.0}  # away from the row: only its distance counts
    assert sharp(s.plan(at(0, agl_m=3_000.0, **west), x_plane_there=False)) == [0, 1, 2]
    s.to_copy.clear()
    assert sharp(s.plan(at(0, agl_m=9_144.0, **west), x_plane_there=False)) == []  # FL300
    assert s.to_copy == {f"{ROW[0]}.dds", f"{ROW[1]}.dds"}  # 9.1 and 11.4 km: X-Plane reads them
    assert sharp(s.plan(at(0, agl_m=4_500.0, **west), x_plane_there=False)) == []  # 14,800 ft
    low_camera = at(0, agl_m=9_144.0, **west)
    low_camera.cam_lat, low_camera.cam_lon = at(4).lat, at(4).lon
    low_camera.cam_agl_m = 300.0
    assert sharp(s.plan(low_camera, x_plane_there=False)) == []  # the aircraft's height counts
    start = s.plan(at(0, agl_m=9_144.0), x_plane_there=False, starting=True)
    assert sharp(start) == [0, 1]  # a start: within 15.1 km in three dimensions
    s.cache.close()


def test_the_screen_shows_the_8192_px_level_this_near() -> None:
    """The 8192 px level shows until a pixel of the screen covers two of its pixels: 4.0 km from
    the eye for ZL17 photos in the Alps on the reference image, a quarter as far for ZL19 ones,
    nearer northwards, farther on a sharper image."""
    from orthostudio.live.rings import shown_8192_m

    alps = shown_8192_m(16, 45.3, 1.0)
    assert alps == pytest.approx(4_003, abs=5)  # 13,100 ft
    assert shown_8192_m(18, 45.3, 1.0) == pytest.approx(alps / 4)  # round airports: 3,300 ft
    assert shown_8192_m(16, 60.0, 1.0) == pytest.approx(2_846, abs=5)  # Norway: 9,300 ft
    assert shown_8192_m(16, 0.0, 1.0) == pytest.approx(5_692, abs=5)  # the equator: 18,700 ft
    assert shown_8192_m(16, 45.3, 3840 / 2704) == pytest.approx(5_685, abs=5)  # a 4K image


def test_a_narrower_view_gets_the_8192_px_photos_higher(tmp_path: Path) -> None:
    """Zoomed in, the screen shows the 8192 px level from farther: 16,400 ft from the ground gets
    no photos at 65 degrees, all of them in reach at 33.5."""
    s = row_streamer(tmp_path)
    for name in ROW:
        s.built[f"{name}.dds"] = 0
    high = at(0, agl_m=5_000.0, gs_ms=150.0, trk_deg=270.0)
    assert sharp(s.plan(high, x_plane_there=False)) == []
    s.set_screen(2704, 33.5)  # 8.5 km from the eye, the rings 2.1 times wider
    assert sharp(s.plan(high, x_plane_there=False)) == [0, 1, 2, 3, 4]
    s.cache.close()


def test_the_height_is_over_the_highest_ground_round(tmp_path: Path) -> None:
    """The aircraft's height where it passes is over the ground's highest point round there (as a
    minimum safe altitude, Ground), not over the ground under it now: 5,700 m over a valley but
    3,700 m over the summits round it, the 8192 px photos come; the ground under it while the
    summits are not known."""
    s = row_streamer(tmp_path)
    for k in (0, 1, 2):
        s.built[f"{ROW[k]}.dds"] = 0
    west = {"gs_ms": 150.0, "trk_deg": 270.0}
    valley = at(0, alt_m=6_200.0, agl_m=5_700.0, **west)
    assert sharp(s.plan(valley, x_plane_there=False)) == []

    s.ground = _Ground(2_500.0)
    assert sharp(s.plan(valley, x_plane_there=False)) == [0, 1, 2]
    s.cache.close()


# ZL18 textures in a row eastwards from AIRPORT, one every 1.7 km: an airport's
AIRPORT_ROW = tuple(f"93184_{132608 + 16 * k}_BI18" for k in range(12))


class _Ground:
    """The ground at ``height_m`` everywhere, None: not known."""

    def __init__(self, height_m: float | None) -> None:
        self.height_m = height_m

    def highest_m(self, lat: float, lon: float) -> float | None:
        return self.height_m


def airport_level(
    tmp_path: Path, ground_m: float | None, west_km: float = 0.0, airports: int = 18, **fix
) -> int:
    """The level planned for AIRPORT_ROW[0] at 16/``airports``, from ``west_km`` west of it
    heading east at 200 m/s, every texture of the row built at 512 px."""
    where = tmp_path / str(len(list(tmp_path.iterdir())))  # a pack for each call
    pack = region(where, Zooms(16, airports), textures=AIRPORT_ROW)
    cache = ChunkCache(pack.parent / "c.sqlite")
    s = Streamer(pack, cache, FakeDownloader, max_zoom=16, max_zoom_airports=airports, log=quiet)
    s.ground = _Ground(ground_m)
    for name in AIRPORT_ROW:
        s.built[f"{name}.dds"] = 3
    lat, lon = parse_texture_name(f"{AIRPORT_ROW[0]}.dds").center
    lon -= west_km / (111.32 * math.cos(math.radians(lat)))
    jobs = s.plan(Fix(lat, lon, gs_ms=200.0, trk_deg=90.0, **fix), x_plane_there=False)
    s.cache.close()
    return jobs[f"{AIRPORT_ROW[0]}.dds"][1]


def test_an_airport_s_textures_are_counted_from_the_height_above_them(tmp_path: Path) -> None:
    """X-Plane reads a texture's levels at the aircraft's distance in three dimensions: an
    airport's are counted so, above their own ground (Streamer.airport_km). Right over one
    in cruise, 1024 px, as X-Plane reads it, not 4096; at 1,000 m, 4096; 500 m over an altiport
    at 2,000 m, 4096; its ground not known yet, 4096 as along the ground."""
    cruise = {"alt_m": 10_700.0, "agl_m": 10_700.0}
    assert airport_level(tmp_path, 0.0, **cruise) == 2
    assert airport_level(tmp_path, 0.0, alt_m=1_000.0, agl_m=1_000.0) == 0
    assert airport_level(tmp_path, 2_000.0, alt_m=2_500.0, agl_m=500.0) == 0
    assert airport_level(tmp_path, None, **cruise) == 0


def test_an_airport_ahead_is_counted_at_the_height_the_descent_brings(tmp_path: Path) -> None:
    """Where the aircraft will pass: 20 km out at 4,000 m, 2048 px; descending at 10 m/s, 3,000 m
    over it 100 s later, 4096 px from now on."""
    level = {"alt_m": 4_000.0, "agl_m": 4_000.0, "west_km": 20.0}
    assert airport_level(tmp_path, 0.0, **level) == 1
    assert airport_level(tmp_path, 0.0, vs_ms=-10.0, **level) == 0


def test_an_airport_s_8192_px_level_waits_for_its_ground_from_high_up(tmp_path: Path) -> None:
    """At 16/19, right over an airport in cruise: its ground known, 2048 px (an 8192 px file reads
    each level a ring earlier); not known yet, its 4096 px level along the ground, and its 8192 px
    one by the aircraft's height above the ground under it (height_passing), as before: not from
    up there."""
    cruise = {"alt_m": 10_700.0, "agl_m": 10_700.0, "airports": 19}
    assert airport_level(tmp_path, 0.0, **cruise) == 1
    assert airport_level(tmp_path, None, **cruise) == 0


def test_the_route_says_where_its_nearest_point_lies() -> None:
    """Route.nearest: the distance, how far along the route, and where, for the height the
    aircraft will have there (Streamer.height_passing)."""
    from orthostudio.live.route import Route

    d, along, lat, lon = Route(["a", "b"], [(45.0, 7.0), (45.0, 8.0)]).nearest(45.1, 7.5)
    assert d == pytest.approx(11.1, abs=0.1)
    assert along == pytest.approx(39.3, abs=0.2)
    assert (lat, lon) == pytest.approx((45.0, 7.5), abs=1e-6)


def test_the_rings_grow_with_xplanes_image() -> None:
    """Probe flight 2: X-Plane reads each level farther on a wider image and with a narrower field
    of view, as the ground a pixel covers shrinks; never nearer than measured, whatever the
    image."""
    from orthostudio.live.rings import MAX_SCALE, screen_scale

    assert screen_scale(2704, 65.0) == pytest.approx(1.0)  # where the rings were measured
    assert screen_scale(3840, 65.0) == pytest.approx(3840 / 2704)  # a 4K image: about 17 km
    assert screen_scale(2704, 33.5) == pytest.approx(2.117, abs=0.01)  # zoomed in: 20.5 km measured
    assert screen_scale(1579, 65.0) == 1.0  # a small window reads nearer: the rings as measured
    assert screen_scale(2704, 5.0) == MAX_SCALE
    assert screen_scale(None, None) == screen_scale(2704, 0.0) == 1.0  # not said


def test_a_wider_image_reads_sharper_farther(tmp_path: Path) -> None:
    s = row_streamer(tmp_path, reach_km=0.0)
    fix = at(0)
    assert s.plan(fix, x_plane_there=False)[f"{ROW[4]}.dds"][1] == 1  # 27 km: 2048 px
    s.set_screen(2704, 33.5)  # zoomed in: X-Plane reads the top level up to 25 km
    assert s.plan(fix, x_plane_there=False)[f"{ROW[3]}.dds"][1] == -1
    assert s.snapshot()["screen"] == {
        "width": 2704,
        "fov": 33.5,
        "scale": pytest.approx(2.117, abs=0.01),
        "km_4096": pytest.approx(28.8, abs=0.2),
    }
    s.save()  # remembered for the next start, before X-Plane says it again
    again = Streamer(s.pack_dir, s.cache, FakeDownloader, max_zoom=17, log=quiet)
    assert again.scale == pytest.approx(s.scale)
    told = Streamer(s.pack_dir, s.cache, FakeDownloader, max_zoom=17, log=quiet, screen=(3024, 65))
    assert told.scale == pytest.approx(s.scale)  # what X-Plane said, before what its settings give
    s.cache.close()


def test_a_first_start_takes_x_plane_s_image_from_its_settings(tmp_path: Path) -> None:
    s = row_streamer(tmp_path, screen=(3024, 65))
    assert s.scale == pytest.approx(3024 / 2704)
    s.save()  # not what X-Plane said: read from its settings again at the next start
    again = Streamer(s.pack_dir, s.cache, FakeDownloader, max_zoom=17, log=quiet, screen=(3840, 65))
    assert again.scale == pytest.approx(3840 / 2704)
    s.cache.close()


def test_late_8192_px_photos_get_the_copy_first(tmp_path: Path) -> None:
    """In flight, an 8192 px level still without its photos as X-Plane is about to read it (14 km)
    is marked for the copy of its 4096 px level; not at a start (X-Plane waits for the photos),
    nor where the copy is already, nor farther."""
    s = row_streamer(tmp_path)
    for k in (1, 2):
        s.built[f"{ROW[k]}.dds"] = 0
    s.plan(at(0), x_plane_there=False, starting=True)
    assert s.to_copy == set()
    s.plan(at(0, gs_ms=150.0, trk_deg=270.0), x_plane_there=False)
    assert s.to_copy == {f"{ROW[1]}.dds", f"{ROW[2]}.dds"}  # 6.8 and 13.57 km; 20.4 is not late
    s.to_copy.clear()
    s.copied_up |= {f"{ROW[1]}.dds", f"{ROW[2]}.dds"}
    s.plan(at(0, gs_ms=150.0, trk_deg=270.0), x_plane_there=False)
    assert s.to_copy == set()
    s.cache.close()


def block_names() -> tuple[list[str], str]:
    """An airport's block of ZL18 textures, 4 x 4 near 46.1° N 5.5° E (each 1.7 km across), and
    one more ZL18 texture 8.5 km east of its first, two columns away: another airfield's."""
    y0, x0 = 93136, 135040  # the first one's centre: 46.11° N, 5.46° E
    block = [f"{y0 + 16 * r}_{x0 + 16 * c}_BI18" for r in range(4) for c in range(4)]
    return block, f"{y0 + 16}_{x0 + 16 * 6}_BI18"


def test_a_start_waits_for_the_airport_s_whole_block(tmp_path: Path) -> None:
    """At a start, every ZL18 texture of the airport's block gets its 4096 px level before X-Plane
    goes on (urgency <= 0), those farther than X-Plane reads it from the start too: a camera
    taken over the airport finds them built. Another airfield's, not touching the block, does not;
    nor the block's far corner once X-Plane flies (2026-10-20, LSGG)."""
    block, other = block_names()
    pack = region(tmp_path, textures=(*block, other))
    cache = ChunkCache(tmp_path / "c.sqlite")
    s = Streamer(pack, cache, FakeDownloader, log=quiet)
    start = Fix(*parse_texture_name(f"{block[5]}.dds").center)  # the block's second row and column
    corner = f"{block[15]}.dds"  # 4.8 km from the start: X-Plane reads its 2048 px level there
    jobs = s.plan(start, x_plane_there=False, starting=True)
    for name in block:
        assert jobs[f"{name}.dds"][1] == 0 and jobs[f"{name}.dds"][0] <= 0, name
    assert jobs[f"{other}.dds"][1] > 0
    standing = s.plan(Fix(start.lat, start.lon), x_plane_there=False)
    assert standing[corner][1] == 1
    cache.close()


class NoInternet:
    """A downloader that never answers."""

    downloaded = bytes = failed = 0

    def __init__(self, on_piece) -> None:
        pass

    def submit(self, key, priority) -> None:
        pass

    def close(self) -> None:
        pass


@pytest.mark.skipif(Image is None, reason="needs numpy, Pillow and ispc_texcomp")
def test_the_builder_copies_up_while_the_photos_do_not_come(tmp_path: Path) -> None:
    """No internet: the 8192 px level of a texture X-Plane is about to read gets the copy of its
    4096 px level, the ortho as at ZL16, never the neutral colour; its photos stay awaited."""
    pack = region(tmp_path, Zooms(17, 18), textures=ROW)
    name = f"{ROW[1]}.dds"
    path = pack / "textures" / name
    write_sparse(path, 0, levels_from(0, -1), base=ensure_neutral(pack, -1), file_top=-1)
    cache = ChunkCache(tmp_path / "c.sqlite")
    s = Streamer(pack, cache, NoInternet, max_zoom=17, workers=2, log=quiet)
    s.built[name] = 0
    s.plan(at(0, gs_ms=150.0, trk_deg=270.0), x_plane_there=False)
    s.start()
    deadline = time.time() + 60
    while name not in s.copied_up and time.time() < deadline:
        time.sleep(0.1)
    s.close()
    cache.close()
    assert name in s.copied_up and s.built[name] == 0
    assert level_bytes(path, -1, -1) == double_bc1(levels_from(0, -1)[0], 4096)
    assert level_bytes(path, 0, -1) == levels_from(0, -1)[0]


def test_a_sharper_build_writes_only_its_new_levels(tmp_path: Path) -> None:
    """Built to 4096 px, then to 8192: the 8192 px level written, those below kept as the file had
    them, built from their own photos, not written again; a build no sharper writes them all. A
    far level's copy above is written with it, over the one the file had. On a disk that clones
    nothing (NTFS, ext4) the file is written whole anyway: its coarser levels are the new
    build's (tests/test_live_filesystem.py)."""
    pack = region(tmp_path, Zooms(17, 18), textures=ROW)
    clones = disk_clones(tmp_path)
    neutral = ensure_neutral(pack, -1)
    path = pack / "textures" / f"{ROW[0]}.dds"
    write_sparse(path, 0, levels_from(0, -1), base=neutral, file_top=-1)
    new = [bytes([200 + k]) * len(b) for k, b in enumerate(levels_from(-1, -1))]
    write_sparse(path, -1, new, base=neutral, file_top=-1, keep_from=0)
    assert level_bytes(path, -1, -1) == new[0]
    assert level_bytes(path, 0, -1) == (levels_from(0, -1)[0] if clones else new[1])
    assert level_bytes(path, 4, -1) == (levels_from(4, -1)[0] if clones else new[5])
    write_sparse(path, -1, new, base=neutral, file_top=-1, keep_from=-1)  # no sharper: all
    assert level_bytes(path, 0, -1) == new[1]

    far = pack / "textures" / f"{ROW[1]}.dds"
    write_sparse(far, 4, levels_from(4, -1), base=neutral, file_top=-1, copy_above=True)
    new3 = [bytes([150 + k]) * len(b) for k, b in enumerate(levels_from(3, -1))]
    write_sparse(far, 3, new3, base=neutral, file_top=-1, copy_above=True, keep_from=4)
    assert level_bytes(far, 3, -1) == new3[0]
    assert level_bytes(far, 2, -1) == double_bc1(new3[0], dds.size_of(3))  # its copy
    assert level_bytes(far, 4, -1) == (levels_from(4, -1)[0] if clones else new3[1])  # kept
    assert level_bytes(far, 1, -1) == unbuilt(level_bytes(neutral, 1, -1), tmp_path)


def test_a_copy_up_writes_only_the_copy(tmp_path: Path) -> None:
    pack = region(tmp_path, Zooms(17, 18), textures=ROW)
    neutral = ensure_neutral(pack, -1)
    path = pack / "textures" / f"{ROW[0]}.dds"
    write_sparse(path, 0, levels_from(0, -1), base=neutral, file_top=-1)
    before = path.read_bytes()
    copy_up(path, neutral, -1)
    offset = dds.level_layout(-1)[1][0]
    assert path.read_bytes()[offset:] == before[offset:]
    assert level_bytes(path, -1, -1) == double_bc1(levels_from(0, -1)[0], 4096)


@pytest.mark.skipif(Image is None, reason="needs numpy, Pillow and ispc_texcomp")
@pytest.mark.parametrize(
    ("max_zoom", "level", "kept"), [(17, -1, False), (16, 0, False), (14, 2, True)]
)
def test_the_photos_of_the_sharp_levels_are_not_kept(
    tmp_path: Path, max_zoom: int, level: int, kept: bool
) -> None:
    """The photos of a texture built to 4096 px or sharper stay out of the imagery cache: the
    texture holds them. Those of coarser levels are kept, for the next flights."""
    pack = region(tmp_path, Zooms(max_zoom, 18))
    cache = ChunkCache(tmp_path / "c.sqlite")
    s = Streamer(
        pack,
        cache,
        FakeDownloader,
        max_zoom=max_zoom,
        max_zoom_airports=18,
        workers=2,
        reach_km=0.0,
        log=quiet,
    )
    name = f"{NAMES[0]}.dds"
    lat, lon = parse_texture_name(name).center
    # in flight, with the rings' margin (a start has it too since 2026-11-11; without it, a ZL18
    # texture near the airport gets its 2048 px level from the same ZL17 photos, which it keeps)
    s.plan(Fix(lat, lon, gs_ms=150.0, trk_deg=90.0), x_plane_there=False)
    s.start()
    deadline = time.time() + 120
    while s.built.get(name) != level and time.time() < deadline:
        time.sleep(0.1)
    s.close()
    keys = piece_keys(parse_texture_name(name), level)
    held = cache.get_many(s.provider, keys)
    cache.close()
    assert s.built[name] == level
    assert len(held) == (len(keys) if kept else 0)


@pytest.mark.skipif(Image is None, reason="needs numpy, Pillow and ispc_texcomp")
@pytest.mark.parametrize("lack", ["failed", "backup", "stuck"])
@pytest.mark.parametrize(("max_zoom", "level"), [(17, -1), (16, 0)])
def test_a_sharp_texture_lacking_a_photo_asks_for_that_one_alone_again(
    tmp_path: Path, monkeypatch, max_zoom: int, level: int, lack: str
) -> None:
    """A texture of 4096 or 8192 px built without one of its photos (failed, the backup's in its
    place, or given up): the others are kept in the cache, once, and only the one lacking is asked
    for at each build after. Every other photo was downloaded again each time, 255 or 1,023."""
    from orthostudio.live import streamer as st
    from orthostudio.live.downloader import BACKUP, FAILED, IMAGE

    monkeypatch.setattr(st, "PATCH_RETRY_S", 0.0)
    monkeypatch.setattr(st, "STUCK_S", 0.5 if lack == "stuck" else 600.0)
    name = f"{NAMES[0]}.dds"
    tex = parse_texture_name(name)
    keys = piece_keys(tex, level)
    bad = keys[5]
    # what the piece lacking gets, ask after ask, before its photo comes
    answers = {"failed": [FAILED, FAILED], "backup": [BACKUP, FAILED], "stuck": [None]}[lack]
    lacking_builds = len(answers)
    made = []

    class Lacking(FakeDownloader):
        def submit(self, key, priority):
            self.asked.append(key)
            status = answers.pop(0) if key == bad and answers else IMAGE
            if status is not None:  # else the test sends it later
                self.on_piece(key, status, None if status == FAILED else self.body)

    def factory(on_piece):
        made.append(Lacking(on_piece))
        return made[-1]

    cache = ChunkCache(tmp_path / "c.sqlite")
    written: list = []  # the pieces put in the cache, in order
    put_many = cache.put_many

    def put(provider, rows):
        rows = list(rows)
        put_many(provider, rows)
        written.extend(key for key, _, _ in rows)

    monkeypatch.setattr(cache, "put_many", put)
    s = Streamer(
        region(tmp_path, Zooms(max_zoom, 18)),
        cache,
        factory,
        max_zoom=max_zoom,
        max_zoom_airports=18,
        workers=2,
        reach_km=0.0,
        log=quiet,
    )
    fix = Fix(*tex.center, gs_ms=150.0, trk_deg=90.0)

    def wait(test) -> None:
        deadline = time.time() + 60
        while not test():
            assert time.time() < deadline
            time.sleep(0.05)

    others = set(keys) - {bad}
    try:
        s.plan(fix, x_plane_there=False)
        s.start()
        for tries in range(1, lacking_builds + 1):
            wait(lambda tries=tries: s.patchy.get(name, (0.0, 0))[1] == tries)
            assert s.built[name] == level
            wait(lambda: others <= set(written))
            if lack == "stuck":  # it comes late, for no texture any more: kept for the next build
                made[0].on_piece(bad, IMAGE, made[0].body)
                wait(lambda: bad in written)
            s.plan(fix, x_plane_there=False)
        wait(lambda: name not in s.patchy)
    finally:
        s.close()
        cache.close()
    assert s.built[name] == level
    assert {key: made[0].asked.count(key) for key in others} == dict.fromkeys(others, 1)
    assert made[0].asked.count(bad) == (1 if lack == "stuck" else 3)
    assert all(written.count(key) == 1 for key in others)  # read again, never written again
    assert bad not in written or lack == "stuck"  # whole at last: that photo is in the texture


@pytest.mark.skipif(Image is None, reason="needs numpy, Pillow and ispc_texcomp")
@pytest.mark.parametrize("awaited", ["piece", "parents", "nothing failed"])
def test_live_stopped_keeps_the_photos_of_a_sharp_texture_lacking_one(
    tmp_path: Path, monkeypatch, awaited: str
) -> None:
    """Live stopped while a 4096 px texture lacking a photo still awaits another piece, or the
    zoom below's: its good photos are kept in the cache. One lacking none so far keeps none, as
    ever."""
    from orthostudio.live import streamer as st
    from orthostudio.live.downloader import FAILED, IMAGE

    monkeypatch.setattr(st, "STUCK_S", 600.0)
    name = f"{NAMES[0]}.dds"
    tex = parse_texture_name(name)
    keys = piece_keys(tex, 0)
    failed = set() if awaited == "nothing failed" else {keys[5]}
    never = set(parent_keys(keys[5])) if awaited == "parents" else {keys[9]}
    made = []

    class Silent(FakeDownloader):
        def submit(self, key, priority):
            self.asked.append(key)
            if key in failed:
                self.on_piece(key, FAILED, None)
            elif key not in never:
                self.on_piece(key, IMAGE, self.body)

    def factory(on_piece):
        made.append(Silent(on_piece))
        return made[-1]

    cache = ChunkCache(tmp_path / "c.sqlite")
    s = Streamer(
        region(tmp_path, Zooms(16, 18)), cache, factory, workers=2, reach_km=0.0, log=quiet
    )
    try:
        s.plan(Fix(*tex.center, gs_ms=150.0, trk_deg=90.0), x_plane_there=False)
        s.start()
        deadline = time.time() + 60
        # every answer that comes taken, only the pieces that never come awaited
        while not (made and never & set(made[0].asked) and 0 < s.pieces_pending <= len(never)):
            assert time.time() < deadline
            time.sleep(0.05)
    finally:
        s.close()
    held = cache.get_many(s.provider, keys)
    cache.close()
    assert name not in s.built
    assert set(held) == (set(keys) - failed - never if failed else set())


def test_live_holds_back_while_x_plane_loads_scenery(tmp_path: Path) -> None:
    """In flight, X-Plane's scenery load flag up: Live works only on what X-Plane reads, and
    YIELD_AFTER_S after; for YIELD_MAX_S of a load at most; never at a start, where X-Plane waits
    for what Live builds."""
    from orthostudio.live import streamer as st

    s = row_streamer(tmp_path)
    s.x_plane_loads(True, now=100.0)
    assert s.load_until == 0.0  # not flying: a start, X-Plane waits on its loading screen
    s.flying = True
    s.x_plane_loads(True, now=100.0)
    assert s.load_until == 100.0 + st.YIELD_AFTER_S
    lines = []
    s.log = lines.append
    s.x_plane_loads(True, now=100.0 + st.YIELD_MAX_S + 1)  # a load this long: no more paused
    s.x_plane_loads(True, now=100.0 + st.YIELD_MAX_S + 2)
    assert s.load_until == 100.0 + st.YIELD_AFTER_S
    s.x_plane_loads(False, now=100.0 + st.YIELD_MAX_S + 10)
    took = st.YIELD_MAX_S + 10
    assert lines == [  # the load's length, and what Live paused of it (Norway, 2026-09-30)
        f"  X-Plane still loads scenery {st.YIELD_MAX_S:.0f} s on: Live works again until its "
        "window moves",
        f"  X-Plane loaded scenery in {took:.0f} s: Live worked only on what X-Plane reads, "
        f"at most {st.YIELD_MAX_S:.0f} s from each move of its window",
    ]
    s.x_plane_loads(True, now=500.0)  # a new load: paused again
    assert s.load_until == 500.0 + st.YIELD_AFTER_S
    s.x_plane_loads(False, now=507.0)
    assert lines[-1] == (
        "  X-Plane loaded scenery in 7 s: Live worked only on what X-Plane reads, meanwhile"
    )
    s.cache.close()


def test_no_square_goes_while_x_plane_says_nothing(tmp_path: Path) -> None:
    """While X-Plane sends nothing, Live's aircraft still the old one: no square's files go until
    X-Plane flies again; building goes on, a start's X-Plane waiting for it as silent."""
    s = row_streamer(tmp_path)
    assert s.names.x_plane_may_load == s.x_plane_may_load  # what the squares' thread asks
    s.flying = True  # its position fresh, no start pending
    assert not s.x_plane_may_load()
    s.flying = False  # silent, or a start
    assert s.x_plane_may_load() and not s.only_urgent() and s.may_encode(5.0, 0)
    s.cache.close()


def test_a_test_flight_freezes_live_once_the_aircraft_flies(tmp_path: Path, monkeypatch) -> None:
    """fly.py --freeze-in-flight (2026-10-01): Live builds nothing once the aircraft flies, not
    even what X-Plane shows; a start's textures still built, X-Plane waiting for them."""
    from orthostudio.live import streamer as st

    monkeypatch.setattr(st, "FROZEN_IN_FLIGHT", True)
    s = row_streamer(tmp_path)
    assert not s.frozen() and s.may_encode(-1.0, 0)  # a start
    s.flying = True
    assert s.frozen() and not s.may_encode(-1.0, 0) and s.holds(-1.0)
    s.flying = False  # X-Plane gone, or a new start
    assert not s.frozen()
    s.cache.close()


def test_live_stops_while_x_plane_s_workers_are_all_busy(tmp_path: Path) -> None:
    """X-Plane's background workers all but one running on average over POOL_WINDOW readings, in
    flight: Live stops all but what X-Plane shows, downloads included, until two and a half of
    them are idle on average again, POOL_HOLD_S at least after (a hot Mac, 2026-10-01: with Live
    at work they were all busy 61 % of a flight, its tiles minutes late)."""
    from orthostudio.live import streamer as st

    s = row_streamer(tmp_path)
    lines: list[str] = []
    s.log = lines.append
    for t in range(st.POOL_WINDOW + 2):
        s.x_plane_pool((7, 7), now=float(t))
    assert not s.x_plane_busy()  # not flying: a start, X-Plane waits for what Live builds
    s.flying = True
    t = 100.0
    for running in (7, 6, 5, 6, 6):  # 6 of 7 on average over five readings
        assert not s.x_plane_busy()
        s.x_plane_pool((running, 7), now=t)
        t += 1
    assert s.x_plane_busy()
    assert lines == ["  X-Plane's background workers all busy: Live stops but what it shows"]
    assert s.holds(50.0) and not s.holds(-1.0)  # its downloads: what X-Plane reads, or soon
    assert s.may_encode(-1.0, 0) and not s.may_encode(50.0, 2)
    for _ in range(5):  # room again at once: X-Plane left POOL_HOLD_S at least to catch up
        s.x_plane_pool((3, 7), now=t)
        t += 1
    assert s.x_plane_busy()
    while s.x_plane_busy() and t < 130:
        s.x_plane_pool((3, 7), now=t)
        t += 1
    assert lines[-1] == (
        f"  X-Plane's background workers free again: Live works again after {st.POOL_HOLD_S:.0f} s"
    )
    for _ in range(st.POOL_WINDOW):
        s.x_plane_pool(None, now=t)  # not readable: never stopped
        t += 1
    assert not s.x_plane_busy() and not s.holds(50.0)
    s.cache.close()


def test_a_move_of_x_plane_s_window_pauses_live_again(tmp_path: Path) -> None:
    """X-Plane's flag up 519 s over three columns: Live back at work after 120 s, the second
    column's last tile came after 237 s (Norway, 2026-09-30). Each move of its window while the
    flag stays up pauses Live again, YIELD_MAX_S from there."""
    from orthostudio.live import streamer as st

    s = row_streamer(tmp_path)
    s.log = lambda _: None
    s.flying = True
    kt480 = 480 * 0.514444
    s.follow_window(Fix(60.415, 12.5, gs_ms=kt480, trk_deg=270.0), now=0.0)  # taken
    s.x_plane_loads(True, now=0.0)
    s.x_plane_loads(True, now=st.YIELD_MAX_S + 1)  # past the pause: Live works again
    assert s.load_until == st.YIELD_AFTER_S  # paused from the flag's start only
    s.follow_window(Fix(60.415, 12.36, gs_ms=kt480, trk_deg=270.0), now=150.0)  # not yet 12.35
    assert s.load_until < 150.0
    s.follow_window(Fix(60.415, 12.34, gs_ms=kt480, trk_deg=270.0), now=160.0)  # moved west
    assert s.load_until == 160.0 + st.YIELD_AFTER_S
    s.x_plane_loads(True, now=161.0)  # the flag still up: paused, counted from the move
    assert s.load_until == 161.0 + st.YIELD_AFTER_S
    s.x_plane_loads(True, now=160.0 + st.YIELD_MAX_S + 1)
    assert s.load_until == 161.0 + st.YIELD_AFTER_S  # its pause over too
    s.x_plane_loads(False, now=300.0)
    s.follow_window(Fix(60.415, 11.34, gs_ms=kt480, trk_deg=270.0), now=400.0)  # no load up
    assert s.load_until == 161.0 + st.YIELD_AFTER_S  # the flag will say when X-Plane loads
    s.cache.close()


def test_only_what_x_plane_reads_is_encoded_while_it_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While X-Plane loads scenery, what it reads already is encoded; the rest waits for the
    whole load."""
    from orthostudio.live import streamer as st

    s = row_streamer(tmp_path)
    s.flying = True
    s.log = lambda _: None
    monkeypatch.setattr(st.time, "monotonic", lambda: 1000.0)
    s.x_plane_loads(True, now=1000.0 - st.YIELD_MAX_S / 2)
    s.x_plane_loads(True, now=1000.0)  # past the 30 s Live once held back: still paused
    assert s.only_urgent() and s.may_encode(-1.0, 0) and not s.holds(-1.0)
    assert not s.may_encode(50.0, 0) and s.holds(50.0)  # beyond PAUSE_AHEAD_KM
    s.x_plane_loads(False, now=1000.0)
    monkeypatch.setattr(st.time, "monotonic", lambda: 1000.0 + st.YIELD_AFTER_S + 1)
    assert not s.only_urgent() and s.may_encode(5.0, 0)
    s.cache.close()


def test_one_build_at_a_time_per_texture(tmp_path: Path) -> None:
    """Its file is the last build's: a sharper one waits for the one on its way."""
    s = row_streamer(tmp_path)
    name = f"{ROW[0]}.dds"
    s.queue = {name: (0.0, 2)}
    assert [n for n, _, _ in s.take_batch()] == [name]
    s.queue = {name: (-1.0, -1)}
    assert s.take_batch() == []
    s.in_flight.clear()
    assert [(n, lv) for n, lv, _ in s.take_batch()] == [(name, -1)]
    s.cache.close()


def test_the_window_hears_of_a_source_refusing_this_computer(tmp_path: Path) -> None:
    """The sources whose server refuses this computer (Downloader.refusing) go to the window with
    the streamer's figures; a downloader that cannot tell, none."""
    s = row_streamer(tmp_path)

    class Denied:
        def refusing(self):
            return ["Esri World Imagery"]

    assert s.snapshot()["refused_by"] == []
    s.downloader = Denied()
    assert s.snapshot()["refused_by"] == ["Esri World Imagery"]
    s.cache.close()


def test_an_8192_px_texture_made_coarser_keeps_its_size(tmp_path: Path) -> None:
    """Beyond the disk budget, far away: as any texture, its levels kept from 256 px down, the
    copy above them, in its 8192 px file still: X-Plane may have read its size."""
    s = row_streamer(tmp_path, disk_budget=1, cache_budget=0)  # no imagery room to borrow
    name = f"{ROW[0]}.dds"
    path = sharp_file(s.pack_dir, name)
    s.built[name] = -1
    assert s.snapshot()["at_8192"] == 1
    assert s.snapshot()["disk_bytes"] == texture_bytes(-1, -1)
    assert s.evict() == 1
    assert side_of(path) == 8192
    assert level_bytes(path, 4, -1) == levels_from(4, -1)[0]
    assert s.built[name] == 4
    assert s.snapshot()["disk_bytes"] == texture_bytes(4, -1)
    s.save()
    assert "grown" not in recorded(s.pack_dir)
    s.cache.close()


@pytest.mark.skipif(Image is None, reason="needs numpy, Pillow and ispc_texcomp")
@pytest.mark.parametrize(
    ("texture", "max_zoom", "max_zoom_airports", "level", "side"),
    [
        (NAMES[0], 17, 18, -1, 8192),
        (NAMES[0], 16, 18, 0, 4096),
        (NAMES[0], 14, 18, 2, 1024),
        (AIRPORT, 16, 17, 1, 2048),
        (AIRPORT, 17, 17, 1, 2048),
    ],
)
def test_the_streamer_builds_to_the_file_size(
    tmp_path: Path, texture: str, max_zoom: int, max_zoom_airports: int, level: int, side: int
) -> None:
    pack = region(tmp_path, Zooms(max_zoom, max_zoom_airports))
    cache = ChunkCache(tmp_path / "c.sqlite")
    s = Streamer(
        pack,
        cache,
        FakeDownloader,
        max_zoom=max_zoom,
        max_zoom_airports=max_zoom_airports,
        workers=2,
        reach_km=0.0,
        log=quiet,
    )
    name = f"{texture}.dds"
    lat, lon = parse_texture_name(name).center
    jobs = s.plan(Fix(lat, lon), x_plane_there=False, starting=True)
    assert jobs[name][1] == level  # the sharpest level X-Plane reads there
    s.start()
    deadline = time.time() + 120
    while s.built.get(name) != level and time.time() < deadline:
        time.sleep(0.1)
    s.close()
    cache.close()
    assert s.built[name] == level
    path = pack / "textures" / name
    assert side_of(path) == side
    assert path.stat().st_size == dds.file_size(side)


def test_speed_and_track_from_positions_while_the_aircraft_moves() -> None:
    """While the aircraft moves, its speed and track come from its last two positions, whatever
    X-Plane says; X-Plane's stay for an aircraft standing still between them, the first position
    and a jump."""
    from orthostudio.live.streamer import motion_from_positions

    before = Fix(43.637, 2.40)
    fix = Fix(43.637, 2.40 + 0.6172 / 80.47, trk_deg=275.5)  # 617 m east in 2 s, X-Plane says 0 kt
    motion_from_positions(before, 100.0, fix, 102.0)
    assert fix.gs_ms == pytest.approx(308.6, rel=0.01)
    assert fix.trk_deg == pytest.approx(90.0, abs=0.5)
    stuck = Fix(43.637, 2.40 + 0.6172 / 80.47, gs_ms=250.0, trk_deg=333.0)  # X-Plane's of before
    motion_from_positions(before, 100.0, stuck, 102.0)
    assert stuck.gs_ms == pytest.approx(308.6, rel=0.01)
    assert stuck.trk_deg == pytest.approx(90.0, abs=0.5)
    paused = Fix(43.637, 2.40, gs_ms=250.0, trk_deg=88.0)  # not moved: X-Plane's stay
    motion_from_positions(before, 100.0, paused, 102.0)
    assert (paused.gs_ms, paused.trk_deg) == (250.0, 88.0)
    parked = Fix(43.637, 2.40001)  # a metre: taxiing, or nothing
    motion_from_positions(before, 100.0, parked, 102.0)
    assert parked.gs_ms == 0.0
    jumped = Fix(45.0, 5.0)  # hundreds of km in 2 s: a jump, not a flight
    motion_from_positions(before, 100.0, jumped, 102.0)
    assert jumped.gs_ms == 0.0
    motion_from_positions(None, 0.0, jumped, 102.0)  # the first position: nothing to go by
    assert jumped.gs_ms == 0.0
    # no new packet since: the motion worked out before, never X-Plane's frozen values
    again = Fix(fix.lat, fix.lon, gs_ms=250.0, trk_deg=333.0, vs_ms=-19.4)
    motion_from_positions(fix, 102.0, again, 102.0)
    assert (again.gs_ms, again.trk_deg, again.vs_ms) == (fix.gs_ms, fix.trk_deg, fix.vs_ms)


def test_the_vertical_speed_comes_from_the_heights() -> None:
    """The vertical speed is taken from the last two heights, whatever X-Plane says: level,
    descending, and never from a jump."""
    from orthostudio.live.streamer import motion_from_positions

    before = Fix(44.4, 7.25, alt_m=10_668.0, gs_ms=252.0)
    level = Fix(44.4045, 7.25, alt_m=10_668.0, gs_ms=252.0, vs_ms=-19.4)
    motion_from_positions(before, 100.0, level, 102.0)
    assert level.vs_ms == 0.0
    descending = Fix(44.4045, 7.25, alt_m=10_668.0 - 40.0, gs_ms=252.0)  # 3,937 ft a minute
    motion_from_positions(before, 100.0, descending, 102.0)
    assert descending.vs_ms == pytest.approx(-20.0)
    dropped = Fix(44.4045, 7.25, alt_m=3_000.0, gs_ms=252.0)  # set lower by hand: a jump
    motion_from_positions(before, 100.0, dropped, 102.0)
    assert dropped.vs_ms == 0.0


def test_a_start_knows_when_it_sets_the_textures_to_a_new_zoom(tmp_path: Path) -> None:
    """What the window says while Live starts (status relayout): due once the zoom differs from
    the pack's layout, no longer once laid out; never for a pack not set up yet."""
    pack = region(tmp_path, Zooms(16, 18))
    same = session.Options(pack=pack, max_zoom=16, max_zoom_airports=18)
    lower = session.Options(pack=pack, max_zoom=14, max_zoom_airports=16)
    assert not session.relayout_due(same)
    assert session.relayout_due(lower)
    relayout(pack, Zooms(14, 16), quiet)
    assert not session.relayout_due(lower) and session.relayout_due(same)
    assert not session.relayout_due(session.Options(pack=tmp_path / "none", max_zoom=14))


def test_a_start_s_wait_tells_the_textures_waiting_for_photos_from_those_being_built(
    tmp_path: Path,
) -> None:
    """A start's wait counts apart the textures waiting for their photos and those with all their
    photos, being built: the plugin's and the window's two lines. One count of both, at 0.0 MB/s
    once every photo was in, read as stuck (the user's Shadow, 2026-10-11)."""
    from orthostudio.live.gate import _wait_line

    line = _wait_line(801, "LFBO", 0.37, 100, 0.0, "fr", building=400)
    assert line.startswith("LIVE1 WAIT n=801 b=400 p=370 s=100 mbs=0.0 lang=fr night=0 sq=0 at=")
    s = row_streamer(tmp_path)
    queued, taken, far = f"{ROW[0]}.dds", f"{ROW[1]}.dds", f"{ROW[5]}.dds"
    s.queue[queued] = (0.0, 0)  # urgent, its photos still to ask for
    s.in_flight[taken] = (0.0, 0)  # urgent, its photos coming
    assert s.urgent_building() == 0
    s.photos_in_names = frozenset({taken})  # all its photos in: being built
    assert s.urgent_building() == 1
    s.in_flight[far] = (40.0, 4)  # being built too, but X-Plane does not wait for it
    s.photos_in_names = frozenset({taken, far})
    assert s.urgent_building() == 1


def test_a_neutral_name_made_neutral_again_and_a_stopped_live_s_files_leave_nothing(
    tmp_path: Path,
) -> None:
    """A texture already a name of the neutral texture made one again (a reset of what was
    recorded as built) leaves no temporary file; those a Live stopped in the middle of a write left
    are removed at the next start, the textures kept."""
    from orthostudio.live.names import NeutralPool
    from orthostudio.live.region import TEMP_PREFIX, remove_temps

    pack = region(tmp_path)
    textures = pack / "textures"
    name = textures / f"{NAMES[0]}.dds"
    pool = NeutralPool(pack)
    pool.replace(0, name)
    pool.replace(0, name)  # already the neutral texture's name
    assert not [p for p in textures.iterdir() if p.name.startswith(TEMP_PREFIX)]
    left = textures / f"{TEMP_PREFIX}4980-{NAMES[1]}.dds"
    left.write_bytes(b"half written")
    before = {p.name for p in textures.iterdir()} - {left.name}
    record = pack / "_live" / "ortho.json"
    for half in ("ortho.json.tmp-4980-1a2b3c4d", "ortho.tmp"):  # its own, as 2.2.1 and before
        (record.parent / half).write_text('{"textures": {')
    record.write_text("{}")
    assert remove_temps(pack) == 3
    assert {p.name for p in textures.iterdir()} == before
    assert record.exists() and not list(record.parent.glob("ortho*tmp*"))


def test_a_zoom_no_texture_changes_size_for_takes_nothing_away(tmp_path: Path) -> None:
    """A new zoom no texture of the pack changes size for: nothing to make again, the terrain
    files and the DSFs kept, X-Plane may be flying over them."""
    from orthostudio.live.geo import dsf_rel_path

    pack = region(tmp_path)
    make_squares(pack)
    terrain = sorted(p.name for p in (pack / "terrain").iterdir())
    dsfs = sorted(p.name for p in pack.glob("Earth nav data/*/*.dsf"))
    assert terrain and dsfs and region_layout(pack)[0] != Zooms(16, 18)
    assert not needs_relayout(pack, Zooms(16, 18))
    set_zooms(pack, Zooms(16, 18), quiet)
    assert region_layout(pack) == (Zooms(16, 18), LAYOUT_FIXED)
    assert sorted(p.name for p in (pack / "terrain").iterdir()) == terrain
    assert sorted(p.name for p in pack.glob("Earth nav data/*/*.dsf")) == dsfs
    assert (pack / dsf_rel_path(46, 2)).exists()


def test_the_path_ahead_bends_with_the_turn() -> None:
    """Turning, the path ahead bends at the aircraft's turn, half a turn at most, then goes
    straight on; flying straight or nearly, two points."""
    from orthostudio.live.route import Route
    from orthostudio.live.streamer import path_ahead

    north = Fix(45.0, 7.0, gs_ms=200.0, trk_deg=0.0)
    assert len(path_ahead(north, 2.0, 0.1)) == 2  # slower than TURN_MIN_DEG_S
    bent = path_ahead(north, 2.0, 3.0)  # 3 degrees a second to the right: a half turn in 60 s
    lat, lon = bent[-1]
    assert lat < 45.0  # then a minute south: 12 km
    assert 7.09 < lon < 7.11  # 7.6 km east: the turn's width
    assert abs(Route(["p"] * len(bent), bent).length_km() - 24.0) < 0.5  # two minutes flown


def test_the_turn_is_read_from_the_track() -> None:
    """The turn from the tracks of two plans, across north too; none standing, nor over a long
    silence."""
    from types import SimpleNamespace

    me = SimpleNamespace(_last_track=None)
    assert Streamer.turn_rate(me, Fix(45.0, 7.0, gs_ms=200.0, trk_deg=350.0), 100.0) == 0.0
    assert Streamer.turn_rate(me, Fix(45.0, 7.0, gs_ms=200.0, trk_deg=10.0), 102.0) == 10.0
    assert Streamer.turn_rate(me, Fix(45.0, 7.0, gs_ms=200.0, trk_deg=20.0), 120.0) == 0.0
    assert Streamer.turn_rate(me, Fix(45.0, 7.0, gs_ms=0.0, trk_deg=60.0), 122.0) == 0.0
    # a start's plan, standing, then the flight's: no turn from the one to the other
    assert Streamer.turn_rate(me, Fix(45.0, 7.0, gs_ms=200.0, trk_deg=333.0), 124.0) == 0.0


def test_textures_where_a_source_has_a_map_of_no_photo_are_built_again(tmp_path: Path) -> None:
    """A record of before names textures across Luxembourg's border, where geoportail.lu's map
    says border or none: built again, whatever source built them (their names say Bing's); those
    inside the country (photo cells only) and far from it kept, and a record that follows the
    map kept whole, unless an older version saved it since."""
    import numpy as np

    from orthostudio.live.providers import empty_map

    s = row_streamer(tmp_path)
    s.cache.close()
    x0, y0, cells = empty_map("Lux")
    r, c = np.argwhere(cells == 1)[len(np.argwhere(cells == 1)) // 2]
    border = f"{(y0 + int(r)) // 16 * 16}_{(x0 + int(c)) // 16 * 16}_BI16.dds"
    inside, far = "22256_33872_BI16.dds", f"{ROW[0]}.dds"  # Luxembourg city, and far from it
    record(s.pack_dir, {border: 0, inside: 0, far: 0}, photo_floor=streamer.PHOTO_FLOOR_RULE)
    again = Streamer(s.pack_dir, ChunkCache(tmp_path / "c2.sqlite"), FakeDownloader, log=quiet)
    assert set(again.stale) == {border} and set(again.built) == {inside, far}
    again.built[border] = 0  # built again
    again.save()
    again.cache.close()
    kept = Streamer(s.pack_dir, ChunkCache(tmp_path / "c3.sqlite"), FakeDownloader, log=quiet)
    assert set(kept.built) == {border, inside, far}
    kept.cache.close()
    older = recorded(s.pack_dir) | {"updated": "2026-01-01T00:00:00+0000"}
    (s.pack_dir / "_live" / "ortho.json").write_text(json.dumps(older))
    back = Streamer(s.pack_dir, ChunkCache(tmp_path / "c4.sqlite"), FakeDownloader, log=quiet)
    assert set(back.stale) == {border} and set(back.built) == {inside, far}
    back.cache.close()


def test_a_see_through_piece_kept_by_a_live_before_is_asked_again(tmp_path: Path) -> None:
    """A see-through piece the cache holds as a photo is not taken from it: asked again, Bing
    completes it; a photo and a source's no imagery stay."""
    import io

    from PIL import Image

    from orthostudio.live.cache import IMAGE, NO_IMAGERY

    clear = io.BytesIO()
    Image.new("RGBA", (4, 4), (0, 0, 0, 0)).save(clear, "PNG")
    s = row_streamer(tmp_path)
    photo, sea, none = (16, 1, 1), (16, 1, 2), (16, 1, 3)
    s.cache.put_many(
        s.provider,
        [
            (photo, IMAGE, b"\xff\xd8\xff jpeg"),
            (sea, IMAGE, clear.getvalue()),
            (none, NO_IMAGERY, None),
        ],
    )
    assert set(s.cached_pieces([photo, sea, none])) == {photo, none}
    s.cache.close()
