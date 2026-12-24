import asyncio
import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from time import time

from database import ARCHIVE, DATABASE

archive_lock = asyncio.Lock()
UNDECIDED = {"new", "awaiting_tariff"}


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


def prepare_history(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS history.archived_requests (
            id INTEGER PRIMARY KEY,
            archived_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            request_json TEXT NOT NULL,
            decision_json TEXT NOT NULL,
            archive_reason TEXT NOT NULL DEFAULT 'completed',
            payment_json TEXT,
            link_cases_json TEXT,
            ticket_files_json TEXT
        )
    """)
    columns = {column[1] for column in connection.execute("PRAGMA history.table_info(archived_requests)")}
    if "archive_reason" not in columns:
        connection.execute("""
            ALTER TABLE history.archived_requests ADD COLUMN archive_reason TEXT NOT NULL DEFAULT 'completed'
        """)
    if "payment_json" not in columns:
        connection.execute("ALTER TABLE history.archived_requests ADD COLUMN payment_json TEXT")
    if "link_cases_json" not in columns:
        connection.execute("ALTER TABLE history.archived_requests ADD COLUMN link_cases_json TEXT")
    if "ticket_files_json" not in columns:
        connection.execute("ALTER TABLE history.archived_requests ADD COLUMN ticket_files_json TEXT")
    connection.execute("""
        CREATE TABLE IF NOT EXISTS history.archived_events (
            id INTEGER PRIMARY KEY,
            archived_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            event_json TEXT NOT NULL
        )
    """)


def move_requests(connection: sqlite3.Connection, rows: list[sqlite3.Row], reason: str) -> int:
    for row in rows:
        number = row["id"]
        decision = connection.execute("SELECT * FROM decisions WHERE request_id = ?", (number,)).fetchone()
        payment = connection.execute("SELECT * FROM payments WHERE request_id = ?", (number,)).fetchone()
        link_cases = connection.execute("SELECT * FROM link_cases WHERE request_id = ? ORDER BY id", (number,)).fetchall()
        files = connection.execute("SELECT * FROM ticket_files WHERE request_id = ? ORDER BY id", (number,)).fetchall()
        if decision is None and row["status"] == "accepted":
            raise sqlite3.IntegrityError(f"У одобренной заявки #{number} отсутствует решение.")
        request = dict(row)
        if reason == "event_closed" and (row["status"] in UNDECIDED or row["status"] == "accepted"):
            request["status_before_event_cancel"] = row["status"]
            request["status"] = "cancelled"
        request_json = json.dumps(request, ensure_ascii=False)
        decision_json = json.dumps(dict(decision) if decision else None, ensure_ascii=False)
        connection.execute("""
            INSERT INTO history.archived_requests (
                id, request_json, decision_json, archive_reason, payment_json, link_cases_json, ticket_files_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            number, request_json, decision_json, reason, json.dumps(dict(payment)) if payment else None,
            json.dumps([dict(case) for case in link_cases], ensure_ascii=False),
            json.dumps([dict(file) for file in files], ensure_ascii=False),
        ))
        connection.execute("UPDATE ticket_files SET request_id = NULL WHERE request_id = ?", (number,))
        connection.execute("DELETE FROM link_cases WHERE request_id = ?", (number,))
        connection.execute("DELETE FROM payments WHERE request_id = ?", (number,))
        connection.execute("DELETE FROM decisions WHERE request_id = ?", (number,))
        connection.execute("DELETE FROM requests WHERE id = ?", (number,))
    return len(rows)


def archive_expired(
    database: Path = DATABASE, archive: Path = ARCHIVE, *, now: int | None = None
) -> int:
    now = int(time()) if now is None else now
    with archive_transaction(database, archive) as connection:
        prepare_history(connection)
        events = connection.execute("""
            UPDATE performances SET closed_at = ends_at, closed_by = NULL
            WHERE closed_at IS NULL AND ends_at <= ?
            RETURNING *
        """, (now,)).fetchall()
        return sum(archive_event(connection, event, "completed") for event in events)


def archive_event(
    connection: sqlite3.Connection, event: sqlite3.Row, reason: str, staff_ids: set[int] | None = None,
) -> int:
    connection.execute("""
        INSERT INTO history.archived_events (id, event_json) VALUES (?, ?)
    """, (event["id"], json.dumps(dict(event), ensure_ascii=False)))
    rows = connection.execute("""
        SELECT requests.*, performances.ends_at
        FROM requests JOIN performances USING (theater, show, performance)
        WHERE performances.id = ?
        ORDER BY requests.id
    """, (event["id"],)).fetchall()
    if reason == "event_closed":
        recipients = {}
        for row in rows:
            if row["status"] in UNDECIDED and (staff_ids is None or row["chat_id"] not in staff_ids):
                recipients.setdefault(row["chat_id"], []).append(row["id"])
        connection.executemany("""
            INSERT INTO event_cancellation_notices (performance_id, chat_id, request_ids) VALUES (?, ?, ?)
        """, [(event["id"], chat_id, json.dumps(numbers)) for chat_id, numbers in recipients.items()])
    return move_requests(connection, rows, reason)


def close_event(
    number: int, admin_id: int, database: Path = DATABASE, archive: Path = ARCHIVE,
    *, staff_ids: set[int] | None = None,
) -> int | None:
    with archive_transaction(database, archive) as connection:
        now = int(time())
        event = connection.execute("""
            UPDATE performances SET closed_at = ?, closed_by = ?
            WHERE id = ? AND closed_at IS NULL AND (ends_at IS NULL OR ends_at > ?)
            RETURNING *
        """, (now, admin_id, number, now)).fetchone()
        if event is None:
            return None
        prepare_history(connection)
        return archive_event(connection, event, "event_closed", staff_ids)


def clear_bot_data(database: Path = DATABASE, archive: Path = ARCHIVE) -> None:
    with archive_transaction(database, archive) as connection:
        prepare_history(connection)
        connection.execute("""
            INSERT INTO reset_state (singleton, last_performance_id)
            SELECT 1, COALESCE(MAX(id), 0) FROM performances WHERE true
            ON CONFLICT (singleton) DO UPDATE
            SET last_performance_id = MAX(reset_state.last_performance_id, excluded.last_performance_id)
        """)
        for table in (
            "ticket_files", "link_cases", "payments", "decisions", "requests",
            "event_cancellation_notices", "performance_categories", "performances", "membership_profiles",
            "notification_deliveries", "notification_preferences",
            "history.archived_requests", "history.archived_events",
        ):
            connection.execute(f"DELETE FROM {table}")
