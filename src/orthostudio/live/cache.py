# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Downloaded imagery pieces, kept in one SQLite file rather than as millions of small files.

A piece is ``(provider, zoom, x, y)``: a 256 x 256 JPEG, or the provider's word that it has no
imagery there (kept too, so that the sea is not asked for again at every build).

The file has a rollback journal, not a write-ahead log: in the WAL every piece was written twice,
2.5 times its bytes in all, 1.4 with the journal (measured, 2026-09-28, pieces as Live asks for
them); new pages are not journaled, and a crash still leaves the file whole.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterable
from pathlib import Path

IMAGE = 1
NO_IMAGERY = 2
BUSY_MS = 100
"""How long each statement waits while another connection uses the file. It is short, because no
texture is built meanwhile."""
KEYS_A_QUERY = 900  # 3 values a key, under SQLite's 32,766 values a statement
ROWS_A_STATEMENT = 4000  # 7 values a row

Key = tuple[int, int, int]  # zoom, x, y


def damaged(error: sqlite3.Error) -> bool:
    """Whether SQLite says that the file itself is damaged, not only busy or out of reach."""
    code = getattr(error, "sqlite_errorcode", 0) & 0xFF  # the low byte is the main error code
    return code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


class ChunkCache:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        # Opened by the main thread, used by the builder's: one user at a time, never both.
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        try:
            self._prepare()
        except sqlite3.Error:
            self.db.close()  # Windows cannot delete an open file
            raise

    def _prepare(self) -> None:
        self.db.execute("PRAGMA journal_mode=TRUNCATE")  # the module's docstring
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS chunks (provider TEXT, z INTEGER, x INTEGER, y INTEGER,"
            " status INTEGER, data BLOB, fetched INTEGER, PRIMARY KEY (provider, z, x, y)) "
            "WITHOUT ROWID"
        )
        self.db.execute("CREATE INDEX IF NOT EXISTS chunks_fetched ON chunks (fetched)")
        # set last, so that opening the file keeps SQLite's own longer wait
        self.db.execute(f"PRAGMA busy_timeout={BUSY_MS}")

    def get_many(self, provider: str, keys: Iterable[Key]) -> dict[Key, tuple[int, bytes | None]]:
        """{key: (status, body)} of the keys the cache holds, read in one query for up to
        :data:`KEYS_A_QUERY` of them; the keys the cache does not hold cost no row."""
        keys = list(dict.fromkeys(keys))
        out: dict[Key, tuple[int, bytes | None]] = {}
        for i in range(0, len(keys), KEYS_A_QUERY):
            part = keys[i : i + KEYS_A_QUERY]
            values = ",".join("(?, ?, ?)" for _ in part)
            for z, x, y, status, data in self.db.execute(
                f"WITH k(z, x, y) AS (VALUES {values}) SELECT c.z, c.x, c.y, c.status, c.data "
                "FROM k JOIN chunks c ON c.provider = ? AND c.z = k.z AND c.x = k.x AND c.y = k.y",
                [v for key in part for v in key] + [provider],
            ):
                out[(z, x, y)] = (status, data)
        return out

    def put_many(self, provider: str, rows: Iterable[tuple[Key, int, bytes | None]]) -> None:
        """The rows written in one statement for up to :data:`ROWS_A_STATEMENT` of them."""
        now = int(time.time())
        flat = [(provider, z, x, y, status, data, now) for (z, x, y), status, data in rows]
        with self.db:
            for i in range(0, len(flat), ROWS_A_STATEMENT):
                part = flat[i : i + ROWS_A_STATEMENT]
                self.db.execute(
                    "INSERT OR REPLACE INTO chunks VALUES "
                    + ",".join("(?, ?, ?, ?, ?, ?, ?)" for _ in part),
                    [v for row in part for v in row],
                )

    def size_bytes(self) -> int:
        """Bytes of the file's pages in use, from its header; the freed ones, which the next
        pieces reuse, left out."""
        pages, free, size = (
            self.db.execute(f"PRAGMA {name}").fetchone()[0]
            for name in ("page_count", "freelist_count", "page_size")
        )
        return (pages - free) * size

    def evict_oldest(self, nbytes: int) -> int:
        """Delete the pieces downloaded longest ago until ``nbytes`` are freed; bytes freed."""
        freed = 0
        while freed < nbytes:
            rows = self.db.execute(
                "SELECT provider, z, x, y, COALESCE(LENGTH(data), 0) FROM chunks ORDER BY fetched "
                "LIMIT 2000"
            ).fetchall()
            if not rows:
                break
            batch = []
            for provider, z, x, y, size in rows:
                batch.append((provider, z, x, y))
                freed += size
                if freed >= nbytes:
                    break
            with self.db:
                self.db.executemany(
                    "DELETE FROM chunks WHERE provider=? AND z=? AND x=? AND y=?", batch
                )
        return freed

    def close(self) -> None:
        self.db.close()
