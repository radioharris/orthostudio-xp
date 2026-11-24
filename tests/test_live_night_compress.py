# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Windows: the night textures' folder compressed by NTFS (region.compress_nights), and their count
in its 4 KB steps (evict.night_block)."""

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from orthostudio.live import evict, filesystem, region
from orthostudio.textures.ter import NIGHT_FOLDER


def night_pack(root: Path, night: bool = True, names=("a_LIT.dds", "b_LIT.dds")) -> Path:
    pack = root / "pack"
    (pack / "_live").mkdir(parents=True)
    (pack / region.NIGHT_RECORD).write_text(json.dumps({"night": night}))
    if names:
        (pack / NIGHT_FOLDER).mkdir()
    for name in names:
        (pack / NIGHT_FOLDER / name).write_bytes(b"x")
    return pack


@pytest.fixture
def ntfs(monkeypatch):
    """NTFS's compression: the files done, one for all of a file's names, those it refuses, and
    every call in order."""
    state = SimpleNamespace(done=set(), refuse=set(), calls=[])

    def key(path):
        st = os.stat(path)
        return st.st_dev, st.st_ino

    def compress(path):
        state.calls.append(Path(path).name)
        if Path(path).name in state.refuse:
            return False
        state.done.add(key(path))
        return True

    def compressed(path):
        try:
            return key(path) in state.done
        except OSError:
            return False

    monkeypatch.setattr(filesystem, "WINDOWS", True)
    monkeypatch.setattr(filesystem, "compress", compress)
    monkeypatch.setattr(filesystem, "compressed", compressed)
    return state


def test_each_night_compressed_once_then_their_folder(tmp_path, ntfs):
    pack = night_pack(tmp_path)
    folder = pack / NIGHT_FOLDER
    os.link(folder / "b_LIT.dds", folder / "c_LIT.dds")  # a black one's other name: one file
    said = []
    region.compress_nights(pack, said.append)
    assert len(ntfs.calls) == 3 and ntfs.calls[-1] == NIGHT_FOLDER  # marked last
    assert {"a_LIT.dds"} < set(ntfs.calls) and filesystem.compressed(folder / "c_LIT.dds")
    assert said[0].startswith("night textures' folder compressed, 2 files in it")
    region.compress_nights(pack, said.append)  # marked: nothing more at the next start
    assert len(ntfs.calls) == 3 and len(said) == 1


def test_a_file_refused_leaves_the_folder_unmarked_until_the_next_start(tmp_path, ntfs):
    pack = night_pack(tmp_path)
    ntfs.refuse.add("b_LIT.dds")
    said = []
    region.compress_nights(pack, said.append)
    assert not filesystem.compressed(pack / NIGHT_FOLDER)  # its nights counted as before
    assert said == [
        "night textures left uncompressed, Windows refused b_LIT.dds: tried at the next start"
    ]
    ntfs.refuse.clear()
    region.compress_nights(pack, said.append)
    assert filesystem.compressed(pack / NIGHT_FOLDER)


def test_a_disk_that_cannot_compress_said_with_the_folder(tmp_path, ntfs):
    pack = night_pack(tmp_path, names=())
    ntfs.refuse.add(NIGHT_FOLDER)
    said = []
    region.compress_nights(pack, said.append)
    assert (pack / NIGHT_FOLDER).is_dir() and "refused textures_night" in said[0]


def test_a_new_pack_has_its_night_folder_made_compressed(tmp_path, ntfs):
    pack = night_pack(tmp_path, names=())
    region.compress_nights(pack, lambda _: None)
    assert filesystem.compressed(pack / NIGHT_FOLDER)


def test_nothing_without_windows_or_night(tmp_path, ntfs, monkeypatch):
    region.compress_nights(night_pack(tmp_path / "off", night=False), lambda _: None)
    monkeypatch.setattr(filesystem, "WINDOWS", False)
    region.compress_nights(night_pack(tmp_path / "mac"), lambda _: None)
    assert ntfs.calls == []


def test_the_window_says_so_while_nights_made_before_wait(tmp_path, ntfs, monkeypatch):
    """Under Starting, while the start compresses night textures made before (session.nights_due):
    not for an empty folder, done at once, nor once marked."""
    from orthostudio.live import session

    pack = night_pack(tmp_path)
    options = session.Options(pack=pack)
    assert session.nights_due(options)
    region.compress_nights(pack, lambda _: None)
    assert not session.nights_due(options)
    assert not region.nights_to_compress(night_pack(tmp_path / "new", names=()))
    monkeypatch.setattr(filesystem, "WINDOWS", False)
    assert not region.nights_to_compress(night_pack(tmp_path / "mac"))


def test_nights_in_a_compressed_folder_counted_in_its_4_kb_steps(tmp_path, ntfs):
    """A far night: 128 KB on NTFS, 8 KB compressed (a Windows 11 PC, 2026-11-24)."""
    pack = night_pack(tmp_path)
    assert evict.night_block(pack) == evict.ALLOC_BLOCK
    region.compress_nights(pack, lambda _: None)
    block = evict.night_block(pack)
    assert block == evict.COMPRESSED_BLOCK
    assert (evict.night_bytes(4, 65536), evict.night_bytes(4, block)) == (131_072, 8_192)
    lit = {"a.dds": 0, "b.dds": 4}
    counted = evict.night_bytes(0, block) + evict.night_bytes(4, block)
    assert evict.usage({}, lit=lit, night_block=block) == counted
    assert evict.held_bytes("b.dds", 9, 0, lit, night_block=block) == evict.night_bytes(4, block)
    # within the space so counted: none made black; in NTFS's 64 KB steps, over it
    assert evict.pick({}, {}, lambda n: True, counted, lit=lit, night_block=block) == []
    assert evict.pick({}, {}, lambda n: True, counted, lit=lit, night_block=65536) != []


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS")
def test_a_night_written_in_the_compressed_folder_reads_the_same(tmp_path):
    from orthostudio.live import dds
    from orthostudio.live.texture import write_sparse

    pack = night_pack(tmp_path)
    region.compress_nights(pack, lambda _: None)
    folder = pack / NIGHT_FOLDER
    if not filesystem.compressed(folder):
        pytest.skip("a disk that does not compress")
    assert filesystem.compressed(folder / "a_LIT.dds")  # there before: compressed with it
    top = region.NIGHT_TOP
    levels = region.neutral_levels(top + 4, rgb=(255, 200, 90), file_top=top)
    write_sparse(folder / "c_LIT.dds", top + 4, levels, file_top=top)
    assert filesystem.compressed(folder / "c_LIT.dds")
    data = (folder / "c_LIT.dds").read_bytes()
    start = dds.level_layout(top)[4][0]
    assert data[start:] == b"".join(levels)
    assert data[dds.HEADER_SIZE : start] == bytes(start - dds.HEADER_SIZE)
