import json
import sqlite3
from contextlib import closing
from pathlib import Path
from time import time

from catalog import category_key
from tariffs import has_tariffs, requested_discounts, requested_total, saved_tariff_review, tariff_total
from test_storage import TEST_DATA, test_mode

PROJECT = Path(__file__).resolve().parent
DATABASE = (TEST_DATA if test_mode() else PROJECT / "data") / "requests.sqlite3"
ARCHIVE = DATABASE.with_name("archive.sqlite3")
MAX_TICKETS = 10
DEMO_PHOTO_ID = "local:demo-ticket"


class PerformanceUnavailable(ValueError):
    pass


class InventoryNotConfigured(ValueError):
    pass


class InvalidTariffReview(ValueError):
    pass


class InsufficientTickets(ValueError):
    def __init__(self, remaining: int) -> None:
        self.remaining = remaining
        super().__init__(f"Доступно билетов — {remaining}.")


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
        if "membership_confirmed" not in existing_columns:
            connection.execute("ALTER TABLE requests ADD COLUMN membership_confirmed INTEGER")
        if "category_key" not in existing_columns:
            connection.execute("ALTER TABLE requests ADD COLUMN category_key TEXT")
        if "unit_price" not in existing_columns:
            connection.execute("ALTER TABLE requests ADD COLUMN unit_price INTEGER")
        if "attendees_json" not in existing_columns:
            connection.execute("ALTER TABLE requests ADD COLUMN attendees_json TEXT NOT NULL DEFAULT '[]'")
        for field, field_type in (
            ("member_price", "INTEGER"), ("regular_price", "INTEGER"), ("tariff_review_json", "TEXT"),
            ("tariff_version", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if field not in existing_columns:
                connection.execute(f"ALTER TABLE requests ADD COLUMN {field} {field_type}")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS membership_profiles (
                chat_id INTEGER PRIMARY KEY,
                member INTEGER NOT NULL CHECK (member IN (0, 1))
            )
        """)
        connection.executemany(
            "UPDATE requests SET category_key = ? WHERE id = ?",
            [(category_key(label), number) for number, label in connection.execute(
                "SELECT id, category FROM requests WHERE category_key IS NULL"
            ).fetchall()],
        )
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
        performance_columns = {column[1] for column in connection.execute("PRAGMA table_info(performances)")}
        if "closed_at" not in performance_columns:
            connection.execute("ALTER TABLE performances ADD COLUMN closed_at INTEGER")
        if "closed_by" not in performance_columns:
            connection.execute("ALTER TABLE performances ADD COLUMN closed_by INTEGER")
        if "created_by" not in performance_columns:
            connection.execute("ALTER TABLE performances ADD COLUMN created_by INTEGER")
        if "ticket_pack" not in performance_columns:
            connection.execute("ALTER TABLE performances ADD COLUMN ticket_pack INTEGER NOT NULL DEFAULT 0")
        if "demo_ticket" not in performance_columns:
            connection.execute("ALTER TABLE performances ADD COLUMN demo_ticket INTEGER NOT NULL DEFAULT 0")
        for field, field_type in (("starts_at", "INTEGER"), ("description", "TEXT"), ("photo_id", "TEXT")):
            if field not in performance_columns:
                connection.execute(f"ALTER TABLE performances ADD COLUMN {field} {field_type}")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS reset_state (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                last_performance_id INTEGER NOT NULL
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
            CREATE INDEX IF NOT EXISTS requests_category_status
            ON requests (theater, show, performance, category_key, status)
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
        connection.execute("""
            CREATE TABLE IF NOT EXISTS performance_categories (
                performance_id INTEGER NOT NULL REFERENCES performances (id),
                category_key TEXT NOT NULL,
                label TEXT NOT NULL,
                capacity INTEGER NOT NULL CHECK (capacity >= 0),
                member_price INTEGER CHECK (member_price >= 0),
                regular_price INTEGER CHECK (regular_price >= 0),
                PRIMARY KEY (performance_id, category_key)
            )
        """)
        category_columns = {column[1] for column in connection.execute("PRAGMA table_info(performance_categories)")}
        for name in ("member_price", "regular_price"):
            if name not in category_columns:
                connection.execute(f"ALTER TABLE performance_categories ADD COLUMN {name} INTEGER")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS payments (
                request_id INTEGER PRIMARY KEY REFERENCES requests (id),
                link TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                confirmed_at INTEGER,
                mode TEXT NOT NULL DEFAULT 'demo'
            )
        """)
        payment_columns = {column[1] for column in connection.execute("PRAGMA table_info(payments)")}
        if "mode" not in payment_columns:
            connection.execute("ALTER TABLE payments ADD COLUMN mode TEXT NOT NULL DEFAULT 'demo'")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS link_cases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                request_id INTEGER NOT NULL REFERENCES requests (id),
                kind TEXT NOT NULL DEFAULT 'link' CHECK (kind IN ('link', 'question')),
                description TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                admin_id INTEGER,
                answer TEXT,
                replacement_link TEXT,
                answered_at TEXT
            )
        """)
        case_columns = {column[1] for column in connection.execute("PRAGMA table_info(link_cases)")}
        if "kind" not in case_columns:
            connection.execute("ALTER TABLE link_cases ADD COLUMN kind TEXT NOT NULL DEFAULT 'link'")
        connection.execute("DROP INDEX IF EXISTS one_open_link_case")
        connection.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS one_open_case_per_kind
            ON link_cases (request_id, kind) WHERE answered_at IS NULL
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS ticket_files (
                id INTEGER PRIMARY KEY,
                performance_id INTEGER NOT NULL REFERENCES performances (id),
                category_key TEXT NOT NULL,
                file_id TEXT NOT NULL,
                unique_id TEXT NOT NULL UNIQUE,
                kind TEXT NOT NULL CHECK (kind IN ('document', 'photo')),
                request_id INTEGER REFERENCES requests (id),
                consumed_at INTEGER,
                delivery_status TEXT CHECK (delivery_status IN ('pending', 'sending', 'sent', 'failed'))
            )
        """)
        connection.execute("""
            CREATE INDEX IF NOT EXISTS ticket_files_category
            ON ticket_files (performance_id, category_key, consumed_at, request_id)
        """)
        connection.execute("""
            CREATE INDEX IF NOT EXISTS ticket_files_request ON ticket_files (request_id)
        """)
        migrate_old_reservations(connection)
        connection.execute("""
            UPDATE requests SET (member_price, regular_price) = (
                SELECT categories.member_price, categories.regular_price
                FROM performances JOIN performance_categories AS categories ON categories.performance_id = performances.id
                WHERE performances.theater = requests.theater AND performances.show = requests.show
                  AND performances.performance = requests.performance AND categories.category_key = requests.category_key
                  AND categories.member_price IS NOT NULL AND categories.regular_price IS NOT NULL
            )
            WHERE status = 'new' AND member_price IS NULL AND unit_price IS NOT NULL
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS notification_preferences (
                chat_id INTEGER PRIMARY KEY,
                reminders INTEGER NOT NULL DEFAULT 1,
                weekly INTEGER NOT NULL DEFAULT 1,
                admin_digest INTEGER NOT NULL DEFAULT 1,
                administration_report INTEGER NOT NULL DEFAULT 1
            )
        """)
        connection.execute("""
            INSERT OR IGNORE INTO notification_preferences (chat_id)
            SELECT chat_id FROM requests UNION SELECT chat_id FROM membership_profiles
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS notification_deliveries (
                day TEXT NOT NULL,
                kind TEXT NOT NULL,
                chat_id INTEGER NOT NULL,
                item INTEGER NOT NULL,
                PRIMARY KEY (day, kind, chat_id, item)
            )
        """)


def migrate_old_reservations(connection: sqlite3.Connection) -> None:
    for table in ("payments", "decisions"):
        connection.execute(f"""
            DELETE FROM {table} WHERE request_id IN (
                SELECT id FROM requests WHERE status IN ('awaiting_payment', 'payment_expired')
            )
        """)
    connection.execute("""
        UPDATE ticket_files SET request_id = NULL, delivery_status = NULL
        WHERE consumed_at IS NULL AND request_id IN (
            SELECT id FROM requests WHERE status IN ('awaiting_payment', 'payment_expired')
        )
    """)
    connection.execute("""
        UPDATE requests SET status = CASE WHEN EXISTS (
            SELECT 1 FROM performances
            WHERE theater = requests.theater AND show = requests.show AND performance = requests.performance
              AND (closed_at IS NOT NULL OR ends_at <= ?)
        ) THEN 'removed' ELSE 'new' END
        WHERE status IN ('awaiting_payment', 'payment_expired')
    """, (int(time()),))


def catalog_import_enabled(path: Path = DATABASE) -> bool:
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute("SELECT 1 FROM reset_state").fetchone() is None


def _remaining(connection, seance: tuple, key: str) -> int | None:
    inventory = connection.execute("""
        SELECT categories.capacity FROM performance_categories AS categories
        JOIN performances ON performances.id = categories.performance_id
        WHERE performances.theater = ? AND performances.show = ? AND performances.performance = ?
          AND categories.category_key = ?
    """, (*seance, key)).fetchone()
    if inventory is None:
        return None
    allocated = connection.execute("""
        SELECT COALESCE(SUM(quantity), 0)
        FROM requests
        WHERE theater = ? AND show = ? AND performance = ? AND category_key = ?
          AND status = 'accepted'
    """, (*seance, key)).fetchone()[0]
    return max(0, inventory[0] - allocated)


def available_tickets(seance: tuple, labels: list[str], path: Path = DATABASE) -> dict[str, int | None]:
    now = int(time())
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("BEGIN")
        event = connection.execute("""
            SELECT ends_at, closed_at FROM performances WHERE theater = ? AND show = ? AND performance = ?
        """, seance).fetchone()
        if event is not None:
            end, closed = event
            if closed is not None or (end is not None and end <= now):
                return dict.fromkeys(labels, 0)
        return {label: _remaining(connection, seance, category_key(label)) for label in labels}


def _seat_prices(connection, seance: tuple) -> dict[str, tuple[int, int]]:
    rows = connection.execute("""
        SELECT category_key, member_price, regular_price
        FROM performance_categories JOIN performances ON performances.id = performance_id
        WHERE theater = ? AND show = ? AND performance = ?
          AND member_price IS NOT NULL AND regular_price IS NOT NULL
    """, seance).fetchall()
    return {key: (member, regular) for key, member, regular in rows}


def seat_prices(seance: tuple, path: Path = DATABASE) -> dict[str, tuple[int, int]]:
    with closing(sqlite3.connect(path)) as connection:
        return _seat_prices(connection, seance)


def submit(chat_id: int, draft: dict, path: Path = DATABASE) -> int:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute(
            "SELECT id FROM requests WHERE submission_id = ?", (draft["submission_id"],)
        ).fetchone()
        if existing:
            return existing[0]
        seance = draft["theater"], draft["show"], draft["performance"]
        performance = connection.execute("""
            SELECT ends_at, closed_at FROM performances
            WHERE theater = ? AND show = ? AND performance = ?
        """, seance).fetchone()
        if performance is None:
            if connection.execute("SELECT 1 FROM reset_state").fetchone():
                raise PerformanceUnavailable
            connection.execute(
                "INSERT INTO performances (theater, show, performance) VALUES (?, ?, ?)", seance,
            )
        end, closed = performance or (None, None)
        now = int(time())
        if closed is not None or (end is not None and end <= now):
            raise PerformanceUnavailable
        key = category_key(draft["category"])
        prices = _seat_prices(connection, seance).get(key, (None, None))
        remaining = _remaining(connection, seance, key)
        if remaining is not None and draft["quantity"] > remaining:
            raise InsufficientTickets(remaining)
        number = connection.execute("""
            UPDATE request_sequence SET last_id = last_id + 1 WHERE singleton = 1
            RETURNING last_id
        """).fetchone()[0]
        connection.execute("""
            INSERT INTO requests (
                id, submission_id, chat_id, theater, show, performance, category, quantity, notes,
                display_name, username, category_key, attendees_json, member_price, regular_price
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            number, draft["submission_id"], chat_id, *seance, draft["category"], draft["quantity"], draft["notes"],
            draft.get("display_name"), draft.get("username"), key,
            json.dumps(draft.get("attendees", []), ensure_ascii=False), *prices,
        ))
        return number


def sync_performances(
    seances: list[tuple[str, str, str, int | None]], path: Path = DATABASE, *, demo_tickets: bool = False,
    starts: dict[tuple[str, str, str], int] | None = None,
) -> None:
    starts = starts or {}
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE performances SET demo_ticket = 0 WHERE demo_ticket = 1")
        connection.executemany("""
            INSERT INTO performances (theater, show, performance, ends_at, demo_ticket, starts_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (theater, show, performance) DO UPDATE SET
                ends_at = COALESCE(excluded.ends_at, ends_at),
                demo_ticket = CASE WHEN created_by IS NULL THEN excluded.demo_ticket ELSE 0 END,
                starts_at = COALESCE(excluded.starts_at, starts_at)
        """, [(*seance, int(demo_tickets), starts.get(seance[:3])) for seance in seances])


def sync_inventory(
    inventory: list[tuple[str, str, str, str, int]], path: Path = DATABASE, *,
    prices: dict[tuple[str, str, str, str], tuple[int, int]] | None = None,
) -> None:
    prices = prices or {}
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.executemany("""
            INSERT INTO performance_categories (performance_id, category_key, label, capacity, member_price, regular_price)
            SELECT id, ?, ?, ?, ?, ? FROM performances
            WHERE theater = ? AND show = ? AND performance = ? AND created_by IS NULL
            ON CONFLICT (performance_id, category_key) DO UPDATE SET
                label = excluded.label, capacity = excluded.capacity,
                member_price = excluded.member_price, regular_price = excluded.regular_price
        """, [(category_key(label), label, capacity, *prices.get((theater, show, seance, label), (None, None)), theater, show, seance)
              for theater, show, seance, label, capacity in inventory])


def create_event(
    theater: str, show: str, seance: str, ends_at: int, capacities: dict[str, int], admin_id: int,
    path: Path = DATABASE, *, files: dict[str, list[dict]] | None = None,
    prices: dict[str, tuple[int, int]] | None = None, starts_at: int | None = None,
    description: str | None = None, photo_id: str | None = None,
) -> int | None:
    if files is not None and (
        files.keys() != capacities.keys() or any(len(files[label]) != count for label, count in capacities.items())
    ):
        raise ValueError("Для каждой категории нужен один файл на билет.")
    prices = prices or {}
    if prices and prices.keys() != capacities.keys():
        raise ValueError("Укажите две цены для каждой категории.")
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        event = connection.execute("""
            INSERT INTO performances (id, theater, show, performance, ends_at, created_by, ticket_pack,
                                      starts_at, description, photo_id)
            VALUES (MAX(
                COALESCE((SELECT MAX(id) FROM performances), 0),
                COALESCE((SELECT last_performance_id FROM reset_state), 0)
            ) + 1, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (theater, show, performance) DO NOTHING
            RETURNING id
        """, (theater, show, seance, ends_at, admin_id, files is not None, starts_at, description, photo_id)).fetchone()
        if event is None:
            return None
        number = event[0]
        connection.executemany("""
            INSERT INTO performance_categories (performance_id, category_key, label, capacity, member_price, regular_price)
            VALUES (?, ?, ?, ?, ?, ?)
        """, [(number, category_key(label), label, capacity, *prices.get(label, (None, None)))
              for label, capacity in capacities.items()])
        if files is not None:
            connection.executemany("""
                INSERT INTO ticket_files (performance_id, category_key, file_id, unique_id, kind)
                VALUES (?, ?, ?, ?, ?)
            """, [
                (number, category_key(label), file["file_id"], file["unique_id"], file["kind"])
                for label, documents in files.items() for file in documents
            ])
        return number


def managed_sessions(path: Path = DATABASE) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute("""
            SELECT performances.theater, performances.show, performances.performance,
                   performances.ends_at, performance_categories.label
            FROM performances JOIN performance_categories ON performance_id = performances.id
            WHERE created_by IS NOT NULL AND closed_at IS NULL AND ends_at > ?
            ORDER BY performances.id, performance_categories.rowid
        """, (int(time()),)).fetchall()


def event_inventory(number: int, path: Path = DATABASE) -> list[tuple[str, int, int]]:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("BEGIN")
        event = connection.execute(
            "SELECT theater, show, performance FROM performances WHERE id = ?", (number,)
        ).fetchone()
        if event is None:
            return []
        categories = connection.execute("""
            SELECT label, capacity, category_key FROM performance_categories
            WHERE performance_id = ? ORDER BY rowid
        """, (number,)).fetchall()
        return [
            (label, capacity, _remaining(connection, event, key))
            for label, capacity, key in categories
        ]


def known_ticket_file(unique_id: str, path: Path = DATABASE) -> bool:
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute(
            "SELECT 1 FROM ticket_files WHERE unique_id = ?", (unique_id,)
        ).fetchone() is not None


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


def new_requests(after: int, index: int, limit: int, path: Path = DATABASE, *, staff_ids: set[int] | None = None):
    return _page("""
            SELECT id, theater, show, performance, category, quantity, notes, display_name, username, chat_id
            FROM requests
            WHERE status = 'new' AND id > ?
              AND chat_id NOT IN (SELECT value FROM json_each(?))
            ORDER BY id
        """, (after, json.dumps(sorted(staff_ids or ()))), index, limit, path)


def student_requests(
    chat_id: int, index: int, limit: int, path: Path = DATABASE, *, approved_only: bool = False
):
    return _page("""
        SELECT requests.id, requests.theater, requests.show, requests.performance, quantity, status
        FROM requests JOIN performances USING (theater, show, performance)
        WHERE chat_id = ? AND status != 'cancelled'
        AND (
            NOT ? OR (
                status = 'accepted' AND performances.closed_at IS NULL
                AND (performances.ends_at IS NULL OR performances.ends_at > ?)
            )
        )
        ORDER BY requests.id DESC
    """, (chat_id, approved_only, int(time())), index, limit, path)


def is_current_approval(request: sqlite3.Row | None) -> bool:
    return (
        request is not None and request["status"] == "accepted"
        and request["closed_at"] is None
        and (request["ends_at"] is None or request["ends_at"] > int(time()))
    )


def closed_performances(path: Path = DATABASE) -> set[tuple[str, str, str]]:
    with closing(sqlite3.connect(path)) as connection:
        return set(connection.execute("""
            SELECT theater, show, performance FROM performances WHERE closed_at IS NOT NULL
        """))


def event_theaters(index: int, limit: int, path: Path = DATABASE):
    return _page("""
        SELECT MIN(id) AS id, theater FROM performances
        WHERE closed_at IS NULL AND (ends_at IS NULL OR ends_at > ?)
        GROUP BY theater ORDER BY theater
    """, (int(time()),), index, limit, path)


def events(theater_id: int, index: int, limit: int, path: Path = DATABASE):
    return _page("""
        SELECT * FROM performances
        WHERE closed_at IS NULL AND (ends_at IS NULL OR ends_at > ?)
          AND theater = (SELECT theater FROM performances WHERE id = ?)
        ORDER BY ends_at IS NULL, ends_at, show, performance
    """, (int(time()), theater_id), index, limit, path)


APPROVED_PERFORMANCES = """
    SELECT performances.id, performances.theater, performances.show, performances.performance, performances.ends_at
    FROM performances
    WHERE performances.closed_at IS NULL
    AND (performances.ends_at IS NULL OR performances.ends_at > ?)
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


APPROVED_REQUESTS = """
    SELECT requests.*
    FROM requests JOIN performances USING (theater, show, performance)
    WHERE (? IS NULL OR performances.id = ?) AND requests.status = 'accepted'
      AND performances.closed_at IS NULL
      AND (performances.ends_at IS NULL OR performances.ends_at > ?)
"""


def approved_requests(performance_id: int | None, index: int, limit: int, path: Path = DATABASE):
    return _page(
        f"{APPROVED_REQUESTS} ORDER BY requests.id", (performance_id, performance_id, int(time())),
        index, limit, path,
    )


def approved_category_totals(performance_id: int, path: Path = DATABASE) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute(f"""
            SELECT category, COUNT(*) AS applications, SUM(quantity) AS tickets
            FROM ({APPROVED_REQUESTS}) GROUP BY category
        """, (performance_id, performance_id, int(time()))).fetchall()


def approved_event_export(performance_id: int, path: Path = DATABASE) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute(f"""
            SELECT id, theater, show, performance, category, quantity, attendees_json FROM ({APPROVED_REQUESTS})
            ORDER BY id
        """, (performance_id, performance_id, int(time()))).fetchall()


def approved_report_rows(path: Path = DATABASE) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute(f"""
            {APPROVED_REQUESTS}
            ORDER BY theater, show, performance, category, requests.id
        """, (None, None, int(time()))).fetchall()


def event_details(theater: str, path: Path = DATABASE) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute("""
            SELECT * FROM performances
            WHERE theater = ? AND closed_at IS NULL AND (ends_at IS NULL OR ends_at > ?)
              AND (description IS NOT NULL OR photo_id IS NOT NULL)
            ORDER BY COALESCE(starts_at, ends_at), id
        """, (theater, int(time()))).fetchall()


def update_event_info(number: int, description: str | None, photo_id: str | None, path: Path = DATABASE) -> bool:
    with closing(sqlite3.connect(path)) as connection, connection:
        updated = connection.execute("""
            UPDATE performances SET description = ?, photo_id = ?
            WHERE id = ? AND closed_at IS NULL AND (ends_at IS NULL OR ends_at > ?)
        """, (description, photo_id, number, int(time())))
        return bool(updated.rowcount)


def get_performance(number: int, path: Path = DATABASE) -> sqlite3.Row | None:
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute("""
            SELECT performances.*, (
                SELECT COUNT(*) FROM requests
                WHERE requests.theater = performances.theater AND requests.show = performances.show
                  AND requests.performance = performances.performance
            ) AS request_count
            FROM performances WHERE id = ?
        """, (number,)).fetchone()


def get_request(number: int, path: Path = DATABASE) -> sqlite3.Row | None:
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute("""
            SELECT requests.*, decisions.comment, decisions.link, decisions.delivery_status,
                   performances.ends_at, performances.closed_at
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


def respond_to_tariff(number: int, chat_id: int, version: int, accepted: bool, path: Path = DATABASE) -> bool:
    with closing(sqlite3.connect(path)) as connection, connection:
        result = connection.execute("""
            UPDATE requests SET status = ?, tariff_version = tariff_version + 1
            WHERE id = ? AND chat_id = ? AND status = 'awaiting_tariff' AND tariff_version = ?
              AND (NOT ? OR EXISTS (
                  SELECT 1 FROM performances
                  WHERE theater = requests.theater AND show = requests.show AND performance = requests.performance
                    AND closed_at IS NULL AND (ends_at IS NULL OR ends_at > ?)
              ))
        """, ("new" if accepted else "cancelled", number, chat_id, version, accepted, int(time())))
        return bool(result.rowcount)


def reject_request(number: int, admin_id: int, comment: str, path: Path = DATABASE, *, version: int = 0) -> bool:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        result = connection.execute("""
            UPDATE requests SET status = 'rejected'
            WHERE id = ? AND tariff_version = ? AND status IN ('new', 'awaiting_tariff')
        """, (number, version))
        if not result.rowcount:
            return False
        connection.execute("""
            INSERT INTO decisions (request_id, admin_id, comment)
            VALUES (?, ?, ?)
        """, (number, admin_id, comment))
        return True


def approve_request(
    number: int, admin_id: int, comment: str, path: Path = DATABASE, *,
    confirmed: list[int] | None = None, version: int = 0,
) -> str | None:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        now = int(time())
        connection.row_factory = sqlite3.Row
        request = connection.execute("""
            SELECT requests.*, performances.id AS performance_id, performances.ends_at,
                   performances.closed_at, performances.ticket_pack, performances.demo_ticket
            FROM requests LEFT JOIN performances USING (theater, show, performance)
            WHERE requests.id = ? AND requests.status = 'new' AND requests.tariff_version = ?
        """, (number, version)).fetchone()
        if request is None:
            return None
        end = request["ends_at"]
        if request["closed_at"] is not None or (end is not None and end <= now):
            raise PerformanceUnavailable
        seance = request["theater"], request["show"], request["performance"]
        remaining = _remaining(connection, seance, request["category_key"])
        if remaining is None:
            raise InventoryNotConfigured
        if request["quantity"] > remaining:
            raise InsufficientTickets(remaining)
        review_json = request["tariff_review_json"]
        if has_tariffs(request) and saved_tariff_review(request) is None:
            requested = set(requested_discounts(request))
            if (confirmed is None and requested) or not set(confirmed or []).issubset(requested):
                raise InvalidTariffReview
            checked = sorted(set(confirmed or []))
            review_json = json.dumps({"confirmed": checked, "admin_id": admin_id, "comment": comment}, ensure_ascii=False)
            if tariff_total(request, checked) > requested_total(request):
                connection.execute("""
                    UPDATE requests SET status = 'awaiting_tariff', tariff_review_json = ?, tariff_version = tariff_version + 1
                    WHERE id = ?
                """, (review_json, number))
                return "offered"
        if request["ticket_pack"]:
            files = connection.execute("""
                SELECT id FROM ticket_files
                WHERE performance_id = ? AND category_key = ? AND consumed_at IS NULL AND request_id IS NULL
                ORDER BY id LIMIT ?
            """, (request["performance_id"], request["category_key"], request["quantity"])).fetchall()
            if len(files) < request["quantity"]:
                raise InsufficientTickets(len(files))
            connection.executemany("""
                UPDATE ticket_files SET request_id = ?, consumed_at = ?, delivery_status = 'pending' WHERE id = ?
            """, [(number, now, row["id"]) for row in files])
        elif request["demo_ticket"]:
            connection.executemany("""
                INSERT INTO ticket_files (
                    performance_id, category_key, file_id, unique_id, kind, request_id, consumed_at, delivery_status
                ) VALUES (?, ?, ?, ?, 'photo', ?, ?, 'pending')
            """, [
                (request["performance_id"], request["category_key"], DEMO_PHOTO_ID, f"demo:{number}:{index}", number, now)
                for index in range(1, request["quantity"] + 1)
            ])
        connection.execute(
            "UPDATE requests SET status = 'accepted', tariff_review_json = ? WHERE id = ?", (review_json, number),
        )
        connection.execute("""
            INSERT INTO decisions (request_id, admin_id, comment) VALUES (?, ?, ?)
        """, (number, admin_id, comment))
        return "accepted"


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
