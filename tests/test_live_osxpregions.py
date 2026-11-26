# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""OrthoStudio XP's regions on the disk (orthostudio.live.osxpregions): what a released Live left
made right at a start, an update it staged and a mesh of before it kept deleted with X-Plane not
running; a region's deletion, as it is switched off. Live's own mesh comes square by square now
(tests/test_live_meshstore.py, tests/test_live_mesh_squares.py)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from live_helpers import put
from orthostudio.live import aoregions, osxpregions
from orthostudio.live.geo import dsf_rel_path

SQ = (45, 5)


@pytest.fixture(autouse=True)
def delete_at_once(monkeypatch):
    """What is set aside deleted before the call returns, not in the background: what each test
    looks at is then there or not, whatever the machine's speed."""
    monkeypatch.setattr(osxpregions, "_delete_aside", osxpregions._delete)


def region(root: Path, tag: bytes = b"new", name: str = "z_osxp_eur") -> Path:
    """A region of Live's own mesh by square, one square on the disk."""
    folder = osxpregions.regions_dir(root) / name
    put(folder, SQ, tag)
    (folder / "terrain-lists").mkdir()
    (folder / "terrain-lists" / "+45+005.txt").write_text("1_2_BI16.ter\n")
    (folder / aoregions.MARKER).write_text(
        json.dumps({"world": "2026-11-18", "squares": {"+45+005": {"mesh": "2026-11-18"}}})
    )
    return folder


def hidden(root: Path) -> list[str]:
    return sorted(p.name for p in osxpregions.regions_dir(root).iterdir() if p.name[0] == ".")


def test_an_update_a_released_live_left_staged_is_deleted_with_x_plane_closed(
    tmp_path: Path,
) -> None:
    """An update a released Live made whole beside the region, and its river masks', left waiting
    for its next start: deleted at a start with X-Plane not running (``swap``), freeing its room,
    the region as it was (its changed squares come again by square), never while X-Plane runs."""
    real = region(tmp_path, b"before")
    stage = osxpregions.stage_dir(tmp_path, "eur")
    put(stage, SQ, b"after")
    (stage / aoregions.MARKER).write_text(json.dumps({"id": "eur", "zips": {}}))
    rivers = real / osxpregions.RIVERS_STAGE
    rivers.mkdir()
    (rivers / aoregions.MARKER).write_text("{}")
    said: list[str] = []
    osxpregions.settle(tmp_path, log=said.append, swap=False)  # X-Plane running
    assert stage.exists() and rivers.exists()
    osxpregions.settle(tmp_path, log=said.append, swap=True)
    assert not stage.exists() and not rivers.exists()
    assert (real / dsf_rel_path(*SQ)).read_bytes() == b"before"
    assert any("staged deleted" in line for line in said)


def test_a_region_deleted_takes_its_overlays_with_it(tmp_path: Path) -> None:
    folder = region(tmp_path)
    overlay = put(osxpregions.overlay_pack(tmp_path), SQ, b"roads")
    osxpregions.remove(tmp_path, "eur", [SQ], log=lambda _: None)
    assert not folder.exists() and not overlay.exists()
    assert osxpregions.present(tmp_path, "eur") is False


def test_a_region_held_open_is_not_deleted_at_all(tmp_path: Path, monkeypatch) -> None:
    """Windows refusing the rename that sets it aside (a program holding it): nothing deleted, the
    pilot told to close it and try again."""
    folder = region(tmp_path)

    def held(src, dst):
        raise PermissionError(13, "The process cannot access the file")

    monkeypatch.setattr(osxpregions, "replace_file", held)
    with pytest.raises(osxpregions.InstallError, match="close it, then try again"):
        osxpregions.remove(tmp_path, "eur", [SQ], log=lambda _: None)
    assert (folder / dsf_rel_path(*SQ)).read_bytes() == b"new"


def test_a_kept_old_mesh_a_released_live_left_is_deleted_at_a_start(tmp_path: Path) -> None:
    """The mesh of before a released Live kept beside a region (its « keep the old mesh? »):
    deleted at a start with X-Plane not running, the region, its overlays and its list staying;
    never while X-Plane runs. A region switched off takes it along."""
    folder = region(tmp_path)
    kept = region(tmp_path, b"old", name=".z_osxp_eur.kept")
    overlay = put(osxpregions.overlay_pack(tmp_path), SQ, b"roads")
    said: list[str] = []
    osxpregions.settle(tmp_path, log=said.append, swap=False)
    assert kept.exists()
    osxpregions.settle(tmp_path, log=said.append, swap=True)
    assert not kept.exists() and hidden(tmp_path) == []
    assert (folder / dsf_rel_path(*SQ)).read_bytes() == b"new" and overlay.exists()
    assert any("kept deleted" in line for line in said)
    region(tmp_path, b"old", name=".z_osxp_eur.kept")
    osxpregions.remove(tmp_path, "eur", [SQ], log=lambda _: None)
    assert hidden(tmp_path) == [] and not folder.exists()


def test_a_kept_old_mesh_alone_is_deleted_at_a_start(tmp_path: Path) -> None:
    """A region whose kept mesh of before is all that is left of it (its folder deleted by hand):
    found all the same, and deleted."""
    region(tmp_path, b"old", name=".z_osxp_eur.kept")
    osxpregions.settle(tmp_path, log=lambda _: None, swap=True)
    assert hidden(tmp_path) == []


def test_what_a_quit_left_set_aside_is_deleted_at_the_next_opening(tmp_path: Path) -> None:
    region(tmp_path)
    left = osxpregions.regions_dir(tmp_path) / ".z_osxp_eur.old.123"
    put(left, SQ)
    assert osxpregions.take_up_deletions(tmp_path) == 1
    assert ".z_osxp_eur.old.123" not in hidden(tmp_path)


def test_a_released_live_s_swap_a_stop_cut_is_made_right(tmp_path: Path) -> None:
    """A released Live's update cut between its two renames: the region of before put back where
    the new one never took its place; left beside the new one, deleted whatever its record said
    of keeping it (Live streams onto the host's latest mesh alone), the record dropped."""
    regions = tmp_path / "regions"
    real, old = regions / "z_osxp_eur", regions / ".z_osxp_eur.old"
    old.mkdir(parents=True)
    (old / "x.dsf").write_bytes(b"A")
    osxpregions.settle(tmp_path, log=lambda _: None, swap=False)
    assert (real / "x.dsf").read_bytes() == b"A" and not old.exists()
    old.mkdir()
    (old / "x.dsf").write_bytes(b"B")
    (real / osxpregions.STEP).write_text(json.dumps({"keep_old": True}))
    osxpregions.settle(tmp_path, log=lambda _: None, swap=False)
    assert (real / "x.dsf").read_bytes() == b"A" and hidden(tmp_path) == []
    assert not (real / osxpregions.STEP).exists()
