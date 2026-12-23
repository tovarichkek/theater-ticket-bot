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
        connection.execute("""
            CREATE TABLE IF NOT EXISTS decisions (
                request_id INTEGER PRIMARY KEY REFERENCES requests (id),
                admin_id INTEGER NOT NULL,
                comment TEXT NOT NULL,
                link TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                delivery_status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (delivery_status IN ('pending', 'sending', 'sent', 'failed')),
                notified_at TEXT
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


def get_request(number: int, path: Path = DATABASE) -> sqlite3.Row | None:
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute("""
            SELECT requests.*, decisions.comment, decisions.link, decisions.delivery_status
            FROM requests
            LEFT JOIN decisions ON requests.id = decisions.request_id
            WHERE requests.id = ?
        """, (number,)).fetchone()


def save_decision(
    number: int, admin_id: int, status: str, comment: str, link: str | None, path: Path = DATABASE
) -> bool:
    if status not in {"accepted", "rejected", "removed"}:
        raise ValueError("Invalid request status")
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        result = connection.execute("""
            UPDATE requests SET status = ? WHERE id = ? AND status = 'new'
        """, (status, number))
        if not result.rowcount:
            return False
        connection.execute("""
            INSERT INTO decisions (request_id, admin_id, comment, link)
            VALUES (?, ?, ?, ?)
        """, (number, admin_id, comment, link))
        return True


def begin_delivery(number: int, path: Path = DATABASE) -> bool:
    with closing(sqlite3.connect(path)) as connection, connection:
        result = connection.execute("""
            UPDATE decisions SET delivery_status = 'sending'
            WHERE request_id = ? AND delivery_status IN ('pending', 'failed')
        """, (number,))
        return bool(result.rowcount)


def finish_delivery(number: int, sent: bool, path: Path = DATABASE) -> None:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("""
            UPDATE decisions SET delivery_status = ?, notified_at = CASE WHEN ? THEN CURRENT_TIMESTAMP END
            WHERE request_id = ? AND delivery_status = 'sending'
        """, ("sent" if sent else "failed", sent, number))
