import sqlite3
from contextlib import closing
from pathlib import Path

PROJECT = Path(__file__).resolve().parent
DATABASE = PROJECT / "data" / "requests.sqlite3"


def initialize(path: Path = DATABASE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS requests (
                id INTEGER PRIMARY KEY,
                submission_id TEXT NOT NULL UNIQUE,
                chat_id INTEGER NOT NULL,
                theater TEXT NOT NULL,
                show TEXT NOT NULL,
                performance TEXT NOT NULL,
                category TEXT NOT NULL,
                quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 10),
                notes TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'new',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)


def submit(chat_id: int, draft: dict, path: Path = DATABASE) -> int:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("""
            INSERT INTO requests (
                submission_id, chat_id, theater, show, performance, category, quantity, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (submission_id) DO NOTHING
        """, (
            draft["submission_id"], chat_id, draft["theater"], draft["show"],
            draft["performance"], draft["category"], draft["quantity"], draft["notes"],
        ))
        row = connection.execute(
            "SELECT id FROM requests WHERE submission_id = ?", (draft["submission_id"],)
        ).fetchone()
        return row[0]


def new_requests(after: int, limit: int, path: Path = DATABASE) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute("""
            SELECT id, theater, show, performance, category, quantity, notes
            FROM requests
            WHERE status = 'new' AND id > ?
            ORDER BY id LIMIT ?
        """, (after, limit)).fetchall()
