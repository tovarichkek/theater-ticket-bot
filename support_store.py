import sqlite3
from contextlib import closing
from pathlib import Path
from time import time

from database import DATABASE, _page

LINK_REQUEST = """
    SELECT requests.id, requests.chat_id, requests.status, performances.ends_at, performances.closed_at,
           payments.expires_at AS payment_expires_at
    FROM requests
    LEFT JOIN performances USING (theater, show, performance)
    LEFT JOIN payments ON payments.request_id = requests.id
    WHERE requests.id = ?
"""


def can_replace_link(request: sqlite3.Row | None) -> bool:
    if request is None or request["closed_at"] is not None:
        return False
    now = int(time())
    if request["ends_at"] is not None and request["ends_at"] <= now:
        return False
    return request["status"] == "accepted" or (
        request["status"] == "awaiting_payment" and request["payment_expires_at"] > now
    )


def open_case(
    number: int, chat_id: int, description: str, path: Path = DATABASE, *, kind: str = "link"
) -> tuple[int, bool] | None:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        request = connection.execute(LINK_REQUEST, (number,)).fetchone()
        if request is None or request["chat_id"] != chat_id or request["status"] == "cancelled":
            return None
        if kind == "link" and not can_replace_link(request):
            return None
        existing = connection.execute(
            "SELECT id FROM link_cases WHERE request_id = ? AND kind = ? AND answered_at IS NULL", (number, kind)
        ).fetchone()
        if existing:
            return existing[0], False
        case_number = connection.execute(
            "INSERT INTO link_cases (request_id, kind, description) VALUES (?, ?, ?) RETURNING id",
            (number, kind, description),
        ).fetchone()[0]
        return case_number, True


def latest_case(request_number: int, path: Path = DATABASE, *, kind: str = "link") -> sqlite3.Row | None:
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute("""
            SELECT id, answer, replacement_link FROM link_cases
            WHERE request_id = ? AND kind = ? ORDER BY id DESC LIMIT 1
        """, (request_number, kind)).fetchone()


def latest_cases(request_number: int, path: Path = DATABASE) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute("""
            SELECT id, kind, answer, replacement_link FROM link_cases
            WHERE id IN (SELECT MAX(id) FROM link_cases WHERE request_id = ? GROUP BY kind)
            ORDER BY id
        """, (request_number,)).fetchall()


def open_cases(index: int, limit: int, path: Path = DATABASE):
    return _page("""
        SELECT id, request_id, kind FROM link_cases WHERE answered_at IS NULL ORDER BY id
    """, (), index, limit, path)


def get_case(case_number: int, path: Path = DATABASE) -> sqlite3.Row | None:
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute(
            "SELECT * FROM link_cases WHERE id = ?", (case_number,)
        ).fetchone()


class LinkNoLongerAvailable(ValueError):
    pass


def answer_case(
    case_number: int, admin_id: int, answer: str, link: str | None, path: Path = DATABASE
) -> int | None:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.row_factory = sqlite3.Row
        case = connection.execute(
            "SELECT request_id, kind FROM link_cases WHERE id = ? AND answered_at IS NULL", (case_number,)
        ).fetchone()
        if case is None:
            return None
        number = case["request_id"]
        request = connection.execute(LINK_REQUEST, (number,)).fetchone()
        if request is None:
            return None
        if link:
            if case["kind"] != "link" or not can_replace_link(request):
                raise LinkNoLongerAvailable
            if request["status"] == "awaiting_payment":
                connection.execute("UPDATE payments SET link = ? WHERE request_id = ?", (link, number))
            else:
                connection.execute("UPDATE decisions SET link = ? WHERE request_id = ?", (link, number))
        connection.execute("""
            UPDATE link_cases SET admin_id = ?, answer = ?, replacement_link = ?, answered_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (admin_id, answer, link, case_number))
        return request["chat_id"]
