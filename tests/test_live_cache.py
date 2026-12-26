# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The file of Live's downloaded photos: a damaged one is begun again, a busy one is kept."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from orthostudio.live import session

KEPT = [((16, 1, 2), 1, b"photo")]


def photos_kept(home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The photo cache of a Live of its own, holding :data:`KEPT`."""
    monkeypatch.setenv("OSXP_HOME", str(home))
    cache = session.open_imagery(lambda _: None)
    cache.put_many("BI", KEPT)
    cache.close()
    return session.default_cache_path()


@pytest.mark.parametrize("start", [0, 100])  # its header, then its list of tables
def test_a_damaged_photo_cache_is_replaced_by_an_empty_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: int
) -> None:
    path = photos_kept(tmp_path, monkeypatch)
    content = bytearray(path.read_bytes())
    content[start : start + 600] = b"\xff" * 600
    path.write_bytes(content)
    logged: list[str] = []
    cache = session.open_imagery(logged.append)
    assert "damaged" in logged[0]
    assert cache.get_many("BI", [(16, 1, 2)]) == {}
    cache.put_many("BI", KEPT)
    assert cache.get_many("BI", [(16, 1, 2)]) == {(16, 1, 2): (1, b"photo")}
    cache.close()


def test_a_busy_photo_cache_is_never_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = photos_kept(tmp_path, monkeypatch)
    other = sqlite3.connect(path, isolation_level=None)
    other.execute("BEGIN EXCLUSIVE")
    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **k, timeout=0))
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        session.open_imagery(lambda _: None)
    other.execute("COMMIT")
    other.close()
    cache = session.open_imagery(lambda _: None)
    assert cache.get_many("BI", [(16, 1, 2)]) == {(16, 1, 2): (1, b"photo")}
    cache.close()
