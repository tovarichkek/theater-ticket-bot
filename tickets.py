import logging
import sqlite3
from contextlib import closing
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNotFound,
    TelegramRetryAfter,
)

from database import DATABASE


def order_tickets(number: int, chat_id: int, path: Path = DATABASE) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute("""
            SELECT ticket_files.id, file_id, kind, delivery_status
            FROM ticket_files JOIN requests ON requests.id = ticket_files.request_id
            WHERE requests.id = ? AND requests.chat_id = ? AND requests.status = 'accepted'
              AND ticket_files.consumed_at IS NOT NULL
            ORDER BY ticket_files.id
        """, (number, chat_id)).fetchall()


def claim_ticket(file_number: int, number: int, path: Path = DATABASE) -> bool:
    with closing(sqlite3.connect(path)) as connection, connection:
        result = connection.execute("""
            UPDATE ticket_files SET delivery_status = 'sending'
            WHERE id = ? AND request_id = ? AND delivery_status IN ('pending', 'failed')
        """, (file_number, number))
        return bool(result.rowcount)


def finish_ticket(file_number: int, sent: bool, path: Path = DATABASE) -> None:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("""
            UPDATE ticket_files SET delivery_status = ? WHERE id = ? AND delivery_status = 'sending'
        """, ("sent" if sent else "failed", file_number))


async def deliver_tickets(bot: Bot, number: int, chat_id: int) -> str | None:
    tickets = order_tickets(number, chat_id)
    if not tickets:
        return None
    failed = False
    uncertain = False
    for index, ticket in enumerate(tickets, 1):
        if not claim_ticket(ticket["id"], number):
            uncertain |= ticket["delivery_status"] == "sending"
            continue
        caption = f"Билет {index} из {len(tickets)} по заявке #{number}"
        try:
            if ticket["kind"] == "photo":
                await bot.send_photo(chat_id, ticket["file_id"], caption=caption)
            else:
                await bot.send_document(chat_id, ticket["file_id"], caption=caption)
        except (TelegramBadRequest, TelegramForbiddenError, TelegramNotFound, TelegramRetryAfter):
            finish_ticket(ticket["id"], sent=False)
            failed = True
        except TelegramAPIError as error:
            logging.warning("Telegram не подтвердил отправку билета по заявке #%d: %s", number, type(error).__name__)
            uncertain = True
        else:
            finish_ticket(ticket["id"], sent=True)
    if failed:
        return "Часть билетов не отправилась. Нажмите «Получить билеты» в карточке заявки для повторной попытки."
    if uncertain:
        return "Telegram не подтвердил доставку всех билетов. Проверьте чат и при необходимости задайте вопрос по заявке."
    return "Все билеты по этой заявке отправлены в чат."
