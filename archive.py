import asyncio
import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from time import time

from database import ARCHIVE, DATABASE

archive_lock = asyncio.Lock()


@contextmanager
def archive_transaction(database: Path, archive: Path):
    if database.resolve() == archive.resolve():
        raise ValueError("Рабочая и архивная базы должны быть разными файлами.")
    archive.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=rw", uri=True)) as connection, connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("ATTACH DATABASE ? AS history", (str(archive.resolve()),))
        for name in ("main", "history"):
            journal = connection.execute(f"PRAGMA {name}.journal_mode").fetchone()[0]
            if journal not in {"delete", "truncate", "persist"}:
                raise RuntimeError("Для архивации нужен дисковый журнал SQLite.")
        connection.execute("BEGIN IMMEDIATE")
        yield connection


def archive_expired(
    database: Path = DATABASE, archive: Path = ARCHIVE, *, now: int | None = None
) -> int:
    now = int(time()) if now is None else now
    with archive_transaction(database, archive) as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS history.archived_requests (
                id INTEGER PRIMARY KEY,
                archived_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                request_json TEXT NOT NULL,
                decision_json TEXT NOT NULL
            )
        """)
        rows = connection.execute("""
            SELECT requests.*, performances.ends_at
            FROM requests JOIN performances USING (theater, show, performance)
            WHERE requests.status = 'accepted' AND performances.ends_at <= ?
            ORDER BY requests.id
        """, (now,)).fetchall()
        for row in rows:
            number = row["id"]
            decision = connection.execute("SELECT * FROM decisions WHERE request_id = ?", (number,)).fetchone()
            if decision is None:
                raise sqlite3.IntegrityError(f"У одобренной заявки #{number} отсутствует решение.")
            connection.execute("""
                INSERT INTO history.archived_requests (id, request_json, decision_json) VALUES (?, ?, ?)
            """, (number, json.dumps(dict(row), ensure_ascii=False), json.dumps(dict(decision), ensure_ascii=False)))
            connection.execute("DELETE FROM decisions WHERE request_id = ?", (number,))
            connection.execute("DELETE FROM requests WHERE id = ?", (number,))
        return len(rows)
