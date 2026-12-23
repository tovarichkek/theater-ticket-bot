import sqlite3
from contextlib import closing
from pathlib import Path
from time import time

PROJECT = Path(__file__).resolve().parent
DATABASE = PROJECT / "data" / "requests.sqlite3"
ARCHIVE = DATABASE.with_name("archive.sqlite3")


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
        existing_columns = {column[1] for column in connection.execute("PRAGMA table_info(requests)")}
        if "display_name" not in existing_columns:
            connection.execute("ALTER TABLE requests ADD COLUMN display_name TEXT")
        if "username" not in existing_columns:
            connection.execute("ALTER TABLE requests ADD COLUMN username TEXT")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS performances (
                id INTEGER PRIMARY KEY,
                theater TEXT NOT NULL,
                show TEXT NOT NULL,
                performance TEXT NOT NULL,
                ends_at INTEGER,
                UNIQUE (theater, show, performance)
            )
        """)
        connection.execute("""
            INSERT OR IGNORE INTO performances (theater, show, performance)
            SELECT DISTINCT theater, show, performance FROM requests
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS request_sequence (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                last_id INTEGER NOT NULL
            )
        """)
        connection.execute("""
            INSERT INTO request_sequence (singleton, last_id)
            SELECT 1, COALESCE(MAX(id), 0) FROM requests WHERE true
            ON CONFLICT (singleton) DO UPDATE SET last_id = MAX(last_id, excluded.last_id)
        """)
        connection.execute("CREATE INDEX IF NOT EXISTS requests_status_id ON requests (status, id)")
        connection.execute("CREATE INDEX IF NOT EXISTS requests_student_id ON requests (chat_id, id)")
        connection.execute("""
            CREATE INDEX IF NOT EXISTS requests_performance_status ON requests (theater, show, performance, status)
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
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute(
            "SELECT id FROM requests WHERE submission_id = ?", (draft["submission_id"],)
        ).fetchone()
        if existing:
            return existing[0]
        number = connection.execute("""
            UPDATE request_sequence SET last_id = last_id + 1 WHERE singleton = 1
            RETURNING last_id
        """).fetchone()[0]
        connection.execute("""
            INSERT OR IGNORE INTO performances (theater, show, performance) VALUES (?, ?, ?)
        """, (draft["theater"], draft["show"], draft["performance"]))
        connection.execute("""
            INSERT INTO requests (
                id, submission_id, chat_id, theater, show, performance, category, quantity, notes, display_name, username
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            number, draft["submission_id"], chat_id, draft["theater"], draft["show"],
            draft["performance"], draft["category"], draft["quantity"], draft["notes"],
            draft.get("display_name"), draft.get("username"),
        ))
        return number


def sync_performances(seances: list[tuple[str, str, str, int | None]], path: Path = DATABASE) -> None:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.executemany("""
            INSERT INTO performances (theater, show, performance, ends_at) VALUES (?, ?, ?, ?)
            ON CONFLICT (theater, show, performance) DO UPDATE SET ends_at = COALESCE(excluded.ends_at, ends_at)
        """, seances)


def _page(
    query: str, values: tuple, index: int, limit: int, path: Path,
) -> tuple[list[sqlite3.Row], int, int, int]:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("BEGIN")
        connection.row_factory = sqlite3.Row
        total = connection.execute(f"SELECT COUNT(*) FROM ({query})", values).fetchone()[0]
        pages = max(1, (total + limit - 1) // limit)
        index = min(index, pages - 1)
        rows = connection.execute(
            f"{query} LIMIT ? OFFSET ?", (*values, limit, index * limit)
        ).fetchall()
        return rows, index, pages, total


def new_requests(after: int, index: int, limit: int, path: Path = DATABASE):
    return _page("""
            SELECT id, theater, show, performance, category, quantity, notes
            FROM requests
            WHERE status = 'new' AND id > ?
            ORDER BY id
        """, (after,), index, limit, path)


def student_requests(chat_id: int, index: int, limit: int, path: Path = DATABASE):
    return _page("""
        SELECT id, theater, show, performance, quantity, status
        FROM requests
        WHERE chat_id = ? AND status != 'cancelled'
        ORDER BY id DESC
    """, (chat_id,), index, limit, path)


APPROVED_PERFORMANCES = """
    SELECT performances.id, performances.theater, performances.show, performances.performance, performances.ends_at
    FROM performances
    WHERE (performances.ends_at IS NULL OR performances.ends_at > ?)
    AND EXISTS (
        SELECT 1 FROM requests
        WHERE requests.status = 'accepted'
          AND requests.theater = performances.theater
          AND requests.show = performances.show
          AND requests.performance = performances.performance
    )
"""


def approved_theaters(index: int, limit: int, path: Path = DATABASE):
    return _page(f"""
        SELECT MIN(id) AS id, theater FROM ({APPROVED_PERFORMANCES})
        GROUP BY theater ORDER BY theater
    """, (int(time()),), index, limit, path)


def approved_performances(theater_id: int, index: int, limit: int, path: Path = DATABASE):
    return _page(f"""
        SELECT * FROM ({APPROVED_PERFORMANCES})
        WHERE theater = (SELECT theater FROM performances WHERE id = ?)
        ORDER BY ends_at IS NULL, ends_at, show, performance
    """, (int(time()), theater_id), index, limit, path)


def approved_requests(performance_id: int, index: int, limit: int, path: Path = DATABASE):
    return _page("""
        SELECT requests.*
        FROM requests JOIN performances USING (theater, show, performance)
        WHERE performances.id = ? AND requests.status = 'accepted'
          AND (performances.ends_at IS NULL OR performances.ends_at > ?)
        ORDER BY requests.id
    """, (performance_id, int(time())), index, limit, path)


def get_performance(number: int, path: Path = DATABASE) -> sqlite3.Row | None:
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute("SELECT * FROM performances WHERE id = ?", (number,)).fetchone()


def get_request(number: int, path: Path = DATABASE) -> sqlite3.Row | None:
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute("""
            SELECT requests.*, decisions.comment, decisions.link, decisions.delivery_status, performances.ends_at
            FROM requests
            LEFT JOIN decisions ON requests.id = decisions.request_id
            LEFT JOIN performances USING (theater, show, performance)
            WHERE requests.id = ?
        """, (number,)).fetchone()


def cancel_request(number: int, chat_id: int, path: Path = DATABASE) -> bool:
    with closing(sqlite3.connect(path)) as connection, connection:
        result = connection.execute("""
            UPDATE requests SET status = 'cancelled'
            WHERE id = ? AND chat_id = ? AND status = 'new'
        """, (number, chat_id))
        return bool(result.rowcount)


def save_decision(
    number: int, admin_id: int, status: str, comment: str, path: Path = DATABASE
) -> bool:
    if status not in {"accepted", "rejected"}:
        raise ValueError("Invalid request status")
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        result = connection.execute("""
            UPDATE requests SET status = ? WHERE id = ? AND status = 'new'
        """, (status, number))
        if not result.rowcount:
            return False
        connection.execute("""
            INSERT INTO decisions (request_id, admin_id, comment)
            VALUES (?, ?, ?)
        """, (number, admin_id, comment))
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
