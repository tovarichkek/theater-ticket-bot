import asyncio
import json
import logging
import sqlite3
from contextlib import closing
from datetime import datetime, time, timedelta
from pathlib import Path
from time import time as unix_time

from aiogram import Bot, F, Router
from aiogram.enums import ParseMode
from aiogram.exceptions import (
    TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramNotFound, TelegramRetryAfter,
)
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message, ReplyKeyboardMarkup

from archive import archive_lock
from database import DATABASE, approved_report_rows, get_performance
from event_info import MOSCOW, send_event_card
from report import report_messages, session_totals
from roles import HasRole, Role, role_of
from ui import ADMIN_MENU, MAIN_MENU, SUBSCRIPTIONS, keyboard

SEND_HOUR = 12
SEND_TIME = f"{SEND_HOUR:02d}:00 МСК"
LABELS = {
    "reminders": "Напоминания о спектаклях",
    "weekly": "Еженедельная афиша",
    "admin_digest": "Сводка и отчёт для админов",
    "administration_report": "Ежедневный отчёт для администрации",
}
SCHEDULE = {
    "reminders": f"За день до спектакля в {SEND_TIME}, если ваша заявка одобрена.",
    "weekly": f"Каждый понедельник в {SEND_TIME}. Бот присылает карточки предстоящих сеансов.",
    "admin_digest": f"Ежедневно в {SEND_TIME}. Текстовый отчёт, число новых заявок и открытых обращений.",
}
BACK_TO_MENU = "Вернуться в главное меню"
router = Router()
router.message.filter(F.chat.type == "private", HasRole(Role.STUDENT, Role.ADMIN))
router.callback_query.filter(F.message.chat.type == "private", HasRole(Role.STUDENT, Role.ADMIN))


class Subscription(CallbackData, prefix="subscription"):
    kind: str
    enabled: bool


class SubscriptionMenu(StatesGroup):
    settings = State()


def subscription_button(kind: str, enabled: bool) -> str:
    status = "Вкл." if enabled else "Выкл."
    return f"{LABELS[kind]} · {status}"


PREFERENCE_ACTIONS = {
    subscription_button(kind, enabled): (kind, not enabled)
    for kind in LABELS for enabled in (True, False)
}


def subscribe_chat(chat_id: int, path: Path = DATABASE) -> None:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("INSERT OR IGNORE INTO notification_preferences (chat_id) VALUES (?)", (chat_id,))


def topics(chat_id: int, admin_ids: set[int], administration_ids: set[int]) -> list[str]:
    role = role_of(chat_id, admin_ids, administration_ids)
    if role == Role.ADMIN:
        return ["admin_digest"]
    if role == Role.STUDENT:
        return ["reminders", "weekly"]
    return []


def delivery_kind(kind: str) -> str:
    return "daily_report" if kind in {"admin_digest", "administration_report"} else kind


def preferences_markup(chat_id: int, available: list[str], path: Path = DATABASE) -> ReplyKeyboardMarkup:
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute("SELECT * FROM notification_preferences WHERE chat_id = ?", (chat_id,)).fetchone()
    buttons = [subscription_button(kind, row is None or bool(row[kind])) for kind in available]
    return keyboard(*buttons, BACK_TO_MENU)


def set_subscription(chat_id: int, kind: str, enabled: bool, path: Path = DATABASE) -> None:
    if kind not in LABELS:
        raise ValueError("Неизвестный вид рассылки.")
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(f"""
            INSERT INTO notification_preferences (chat_id, {kind}) VALUES (?, ?)
            ON CONFLICT (chat_id) DO UPDATE SET {kind} = excluded.{kind}
        """, (chat_id, enabled))


@router.message(F.text == SUBSCRIPTIONS)
async def open_preferences(
    message: Message, state: FSMContext, admin_ids: set[int], administration_ids: set[int] | None = None,
) -> None:
    chat_id = message.chat.id
    subscribe_chat(chat_id)
    available = topics(chat_id, admin_ids, administration_ids or set())
    await state.clear()
    await state.set_state(SubscriptionMenu.settings)
    schedule = "\n\n".join(f"{LABELS[kind]}\n{SCHEDULE[kind]}" for kind in available)
    await message.answer(
        f"Рассылки\n\n{schedule}\n\nНажмите кнопку внизу, чтобы включить или отключить рассылку.",
        reply_markup=preferences_markup(chat_id, available),
    )


@router.message(SubscriptionMenu.settings, F.text.in_(PREFERENCE_ACTIONS.keys()))
async def toggle_preference(
    message: Message, admin_ids: set[int], administration_ids: set[int] | None = None,
) -> None:
    chat_id = message.chat.id
    kind, enabled = PREFERENCE_ACTIONS[message.text]
    available = topics(chat_id, admin_ids, administration_ids or set())
    if kind not in available:
        await message.answer("Эта подписка недоступна.", reply_markup=preferences_markup(chat_id, available))
        return
    set_subscription(chat_id, kind, enabled)
    await message.answer(
        f"{subscription_button(kind, enabled)}\n{SCHEDULE[kind]}",
        reply_markup=preferences_markup(chat_id, available),
    )


@router.message(SubscriptionMenu.settings, F.text == BACK_TO_MENU)
async def return_to_menu(message: Message, state: FSMContext, admin_ids: set[int]) -> None:
    await state.clear()
    menu = ADMIN_MENU if message.chat.id in admin_ids else MAIN_MENU
    await message.answer("Главное меню.", reply_markup=menu)


@router.callback_query(Subscription.filter())
async def change_from_old_button(
    callback: CallbackQuery, callback_data: Subscription, state: FSMContext,
    admin_ids: set[int], administration_ids: set[int] | None = None,
) -> None:
    chat_id = callback.from_user.id
    available = topics(chat_id, admin_ids, administration_ids or set())
    if callback_data.kind not in available:
        await callback.answer("Эта подписка недоступна.", show_alert=True)
        return
    set_subscription(chat_id, callback_data.kind, callback_data.enabled)
    await callback.answer(subscription_button(callback_data.kind, callback_data.enabled))
    if isinstance(callback.message, Message):
        await open_preferences(callback.message, state, admin_ids, administration_ids)


def scheduled_jobs(
    now: datetime, admin_ids: set[int], administration_ids: set[int], path: Path = DATABASE,
) -> list[tuple[str, int, int]]:
    day = now.date().isoformat()
    tomorrow = datetime.combine(now.date() + timedelta(days=1), time(), MOSCOW)
    day_after = tomorrow + timedelta(days=1)
    staff_ids = admin_ids | administration_ids
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.row_factory = sqlite3.Row
        old = (now.date() - timedelta(days=35)).isoformat()
        connection.execute("DELETE FROM notification_deliveries WHERE day < ?", (old,))
        claimed = {tuple(row) for row in connection.execute(
            "SELECT kind, chat_id, item FROM notification_deliveries WHERE day = ?", (day,),
        )}
        prefs = {row["chat_id"]: row for row in connection.execute("SELECT * FROM notification_preferences")}
        jobs = []
        for chat_id in sorted(staff_ids):
            row = prefs.get(chat_id)
            if row is None:
                continue
            if chat_id in admin_ids and row["admin_digest"]:
                jobs.append(("admin_digest", chat_id, 0))
            elif chat_id in administration_ids and row["administration_report"]:
                jobs.append(("administration_report", chat_id, 0))
        jobs.extend(("reminders", row["chat_id"], row["id"]) for row in connection.execute("""
            SELECT DISTINCT requests.chat_id, performances.id
            FROM requests JOIN performances USING (theater, show, performance)
            JOIN notification_preferences ON notification_preferences.chat_id = requests.chat_id
            WHERE requests.status = 'accepted' AND performances.closed_at IS NULL
              AND reminders = 1 AND COALESCE(starts_at, ends_at) >= ? AND COALESCE(starts_at, ends_at) < ?
            ORDER BY performances.id, requests.chat_id
        """, (int(tomorrow.timestamp()), int(day_after.timestamp()))) if row["chat_id"] not in staff_ids)
        if now.weekday() == 0:
            events = connection.execute("""
                SELECT id FROM performances WHERE closed_at IS NULL
                  AND COALESCE(starts_at, ends_at) > ? ORDER BY COALESCE(starts_at, ends_at), id
            """, (int(now.timestamp()),)).fetchall()
            subscribers = [chat_id for chat_id, row in prefs.items() if chat_id not in staff_ids and row["weekly"]]
            jobs.extend(("weekly", chat_id, event["id"]) for event in events for chat_id in subscribers)
    return [job for job in jobs if (delivery_kind(job[0]), job[1], job[2]) not in claimed]


def claim_delivery(day: str, kind: str, chat_id: int, item: int, path: Path = DATABASE) -> bool:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute("SELECT * FROM notification_preferences WHERE chat_id = ?", (chat_id,)).fetchone()
        if (row is None and item) or (row is not None and not row[kind]):
            return False
        # One report per day even if the user's role has changed.
        return bool(connection.execute(
            "INSERT OR IGNORE INTO notification_deliveries VALUES (?, ?, ?, ?)",
            (day, delivery_kind(kind), chat_id, item),
        ).rowcount)


def release_delivery(day: str, kind: str, chat_id: int, item: int, path: Path = DATABASE) -> None:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("""
            DELETE FROM notification_deliveries WHERE day = ? AND kind = ? AND chat_id = ? AND item = ?
        """, (day, delivery_kind(kind), chat_id, item))


def pending_counts(path: Path = DATABASE, *, staff_ids: set[int] | None = None) -> tuple[int, int]:
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute("""
            WITH staff AS (SELECT value FROM json_each(?))
            SELECT (SELECT COUNT(*) FROM requests WHERE status = 'new' AND chat_id NOT IN (SELECT value FROM staff)),
                   (SELECT COUNT(*) FROM link_cases JOIN requests ON requests.id = request_id
                    WHERE answered_at IS NULL AND chat_id NOT IN (SELECT value FROM staff))
        """, (json.dumps(sorted(staff_ids or ())),)).fetchone()


def reminder_quantity(chat_id: int, event_id: int, path: Path = DATABASE) -> int:
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute("""
            SELECT COALESCE(SUM(quantity), 0)
            FROM requests JOIN performances USING (theater, show, performance)
            WHERE requests.chat_id = ? AND requests.status = 'accepted' AND performances.id = ?
        """, (chat_id, event_id)).fetchone()[0]


async def deliver_job(bot: Bot, day: str, job: tuple[str, int, int], staff_ids: set[int]) -> float:
    kind, chat_id, item = job
    async with archive_lock:
        event = get_performance(item) if item else None
        if item and (
            event is None or event["closed_at"] is not None
            or (event["ends_at"] is not None and event["ends_at"] <= datetime.now(MOSCOW).timestamp())
        ):
            return 0
        intro = "Еженедельная афиша"
        if kind == "reminders":
            quantity = reminder_quantity(chat_id, item)
            if not quantity:
                return 0
            intro = f"Напоминание на завтра · билетов — {quantity}"
        if not claim_delivery(day, kind, chat_id, item):
            return 0
        sent = False
        try:
            if event is not None:
                await send_event_card(bot, chat_id, event, intro)
            else:
                rows = approved_report_rows()
                messages = report_messages(session_totals(rows), rows)
                if kind == "admin_digest":
                    pending, open_cases = pending_counts(staff_ids=staff_ids)
                    messages[0] = (
                        f"Сводка на сегодня\nНовых заявок — {pending}\nОткрытых обращений — {open_cases}\n\n{messages[0]}"
                    )
                for index, text in enumerate(messages):
                    if index:
                        await asyncio.sleep(1)
                    await bot.send_message(chat_id, text, parse_mode=ParseMode.HTML)
                    sent = True
        except TelegramRetryAfter as error:
            if not sent:
                release_delivery(day, kind, chat_id, item)
            return float(error.retry_after)
        except TelegramAPIError as error:
            logging.warning("Не удалось доставить рассылку %s: %s", kind, type(error).__name__)
    await asyncio.sleep(0.06)
    return 0


async def run_notifications(bot: Bot, admin_ids: set[int], administration_ids: set[int], now: datetime) -> float:
    now = now.astimezone(MOSCOW)
    if now.hour < SEND_HOUR:
        return 0
    day = now.date().isoformat()
    for job in scheduled_jobs(now, admin_ids, administration_ids):
        retry_after = await deliver_job(bot, day, job, admin_ids | administration_ids)
        if retry_after:
            return retry_after
    return 0


def next_cancellation_notice(path: Path = DATABASE) -> sqlite3.Row | None:
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute("""
            SELECT event_cancellation_notices.*, theater, show, performance
            FROM event_cancellation_notices JOIN performances ON performances.id = performance_id
            WHERE send_after <= ?
            ORDER BY send_after, performance_id, chat_id
            LIMIT 1
        """, (int(unix_time()),)).fetchone()


def finish_cancellation_notice(notice: sqlite3.Row, path: Path = DATABASE, *, retry_in: int = 0) -> None:
    key = notice["performance_id"], notice["chat_id"]
    with closing(sqlite3.connect(path)) as connection, connection:
        if retry_in:
            connection.execute("""
                UPDATE event_cancellation_notices SET send_after = ?
                WHERE performance_id = ? AND chat_id = ?
            """, (int(unix_time()) + retry_in, *key))
        else:
            connection.execute("""
                DELETE FROM event_cancellation_notices WHERE performance_id = ? AND chat_id = ?
            """, key)


def cancellation_notice_text(notice: sqlite3.Row) -> str:
    numbers = json.loads(notice["request_ids"])
    labels = ", ".join(f"#{number}" for number in numbers[:8])
    if len(numbers) > 8:
        labels += f" и ещё {len(numbers) - 8}"
    details = f"{notice['theater']} · {notice['show']} · {notice['performance']}"
    if len(numbers) == 1:
        decision = f"Ваша заявка {labels} отменена."
    else:
        decision = f"Ваши заявки отменены — {labels}."
    return f"К сожалению, сеанс отменён.\n{details}\n\n{decision}"


async def send_cancellation_notices(bot: Bot, staff_ids: set[int]) -> int:
    while True:
        async with archive_lock:
            notice = next_cancellation_notice()
            if notice is None:
                return 0
            if notice["chat_id"] in staff_ids:
                finish_cancellation_notice(notice)
                continue
            try:
                await bot.send_message(notice["chat_id"], cancellation_notice_text(notice))
            except TelegramRetryAfter as error:
                retry_in = max(1, error.retry_after)
                finish_cancellation_notice(notice, retry_in=retry_in)
                return retry_in
            except (TelegramBadRequest, TelegramForbiddenError, TelegramNotFound) as error:
                logging.warning("Уведомление об отмене сеанса отклонено Telegram: %s", type(error).__name__)
                finish_cancellation_notice(notice)
            except TelegramAPIError as error:
                logging.warning("Уведомление об отмене сеанса отложено: %s", type(error).__name__)
                finish_cancellation_notice(notice, retry_in=60)
            else:
                finish_cancellation_notice(notice)
        await asyncio.sleep(0.06)


async def notification_loop(bot: Bot, admin_ids: set[int], administration_ids: set[int]) -> None:
    while True:
        retry_after = 0
        try:
            retry_after = await send_cancellation_notices(bot, admin_ids | administration_ids)
            if not retry_after:
                retry_after = await run_notifications(bot, admin_ids, administration_ids, datetime.now(MOSCOW))
        except (OSError, sqlite3.Error) as error:
            logging.warning("Рассылки отложены: %s", type(error).__name__)
        await asyncio.sleep(max(30, retry_after))
