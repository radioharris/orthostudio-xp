# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""OrthoStudio XP's regions on the disk (orthostudio.live.osxpregions): what a released Live left
made right at a start, a stage waiting whole put in place with X-Plane not running; a region's
deletion, its kept old mesh taking its place; the kept mesh deleted alone. Live's own mesh comes
square by square now (tests/test_live_meshstore.py, tests/test_live_mesh_squares.py)."""

from __future__ import annotations

import io
import json
import zipfile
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


def test_a_stage_a_released_live_left_waiting_is_put_in_place_with_x_plane_closed(
    tmp_path: Path,
) -> None:
    """An update a released Live made whole beside the region and left waiting for its next start:
    put in place at a start with X-Plane not running (``swap``), never while it runs."""
    real = region(tmp_path, b"before")
    stage = osxpregions.stage_dir(tmp_path, "eur")
    put(stage, SQ, b"after")
    (stage / aoregions.MARKER).write_text(json.dumps({"id": "eur", "zips": {}}))
    osxpregions.settle(tmp_path, log=lambda _: None, swap=False)  # X-Plane running
    assert (real / dsf_rel_path(*SQ)).read_bytes() == b"before"
    osxpregions.settle(tmp_path, log=lambda _: None, swap=True)
    assert (real / dsf_rel_path(*SQ)).read_bytes() == b"after"
    assert not stage.exists()


def test_a_region_deleted_takes_its_overlays_with_it(tmp_path: Path) -> None:
    folder = region(tmp_path)
    overlay = put(osxpregions.overlay_pack(tmp_path), SQ, b"roads")
    osxpregions.remove(tmp_path, "eur", [SQ], log=lambda _: None)
    assert not folder.exists() and not overlay.exists()
    assert osxpregions.present(tmp_path, "eur") is False


def test_a_region_held_open_is_not_deleted_at_all(tmp_path: Path, monkeypatch) -> None:
    """Windows refusing the rename that sets it aside (a program holding it): nothing deleted, the
    pilot told to close it and delete again."""
    folder = region(tmp_path)

    def held(src, dst):
        raise PermissionError(13, "The process cannot access the file")

    monkeypatch.setattr(osxpregions, "replace_file", held)
    with pytest.raises(osxpregions.InstallError, match="delete it again"):
        osxpregions.remove(tmp_path, "eur", [SQ], log=lambda _: None)
    assert (folder / dsf_rel_path(*SQ)).read_bytes() == b"new"


def test_the_region_s_delete_puts_its_kept_mesh_back(tmp_path: Path) -> None:
    """Its new mesh deleted, the old one kept takes its place, the overlays staying; the kept
    mesh deleted alone keeps the region and the overlays."""
    folder = region(tmp_path)
    kept = region(tmp_path, b"old", name=".z_osxp_eur.kept")
    assert osxpregions.kept_mesh(tmp_path, "eur") == kept and osxpregions.keeps_old(tmp_path, "eur")
    overlay = put(osxpregions.overlay_pack(tmp_path), SQ, b"roads")
    osxpregions.remove(tmp_path, "eur", [SQ], log=lambda _: None)
    assert (folder / dsf_rel_path(*SQ)).read_bytes() == b"old" and overlay.exists()
    assert osxpregions.kept_mesh(tmp_path, "eur") is None
    region(tmp_path, b"old again", name=".z_osxp_eur.kept")
    osxpregions.remove_kept(tmp_path, "eur", log=lambda _: None)
    assert osxpregions.kept_mesh(tmp_path, "eur") is None
    assert (folder / dsf_rel_path(*SQ)).read_bytes() == b"old" and overlay.exists()


def test_what_a_quit_left_set_aside_is_deleted_at_the_next_opening(tmp_path: Path) -> None:
    region(tmp_path)
    left = osxpregions.regions_dir(tmp_path) / ".z_osxp_eur.old.123"
    put(left, SQ)
    assert osxpregions.take_up_deletions(tmp_path) == 1
    assert ".z_osxp_eur.old.123" not in hidden(tmp_path)


def test_a_zip_that_would_write_outside(tmp_path: Path) -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        zf.writestr("z_osxp_eur_+45+005/../../escape.txt", b"no")
    bad = tmp_path / "bad.zip"
    bad.write_bytes(out.getvalue())
    with pytest.raises(osxpregions.InstallError):
        osxpregions.unpack(bad, tmp_path / "region")
    assert not (tmp_path / "escape.txt").exists()


def test_a_swap_keeps_a_mesh_an_earlier_one_could_not_rename_yet(tmp_path: Path) -> None:
    """The region of before an earlier swap left beside the region, its rename into the kept
    mesh refused a moment (Windows): the next swap keeps it as its record says, then honours its
    own answer, never deleting the mesh to keep."""
    regions = tmp_path / "regions"
    real, old, new = (regions / n for n in ("z_osxp_eur", ".z_osxp_eur.old", ".z_osxp_eur.new"))
    for folder, tag in ((real, b"B"), (old, b"A"), (new, b"C")):
        folder.mkdir(parents=True)
        (folder / "x.dsf").write_bytes(tag)
    (real / osxpregions.STEP).write_text(json.dumps({"keep_old": True}))  # B's answer: keep A
    (new / osxpregions.STEP).write_text(json.dumps({"keep_old": False}))  # C's: B not kept
    assert osxpregions._swap_in(new, real, "eur") is False
    assert (real / "x.dsf").read_bytes() == b"C"
    assert (regions / ".z_osxp_eur.kept" / "x.dsf").read_bytes() == b"A"
    assert not old.exists() and not (real / osxpregions.STEP).exists()
