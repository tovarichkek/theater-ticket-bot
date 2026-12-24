from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest

MOSCOW = timezone(timedelta(hours=3), "МСК")


async def send_event_card(bot: Bot, chat_id: int, event, intro: str = "", *, show_time: bool = True) -> None:
    title = f"{event['theater']} · {event['show']}"
    time = event["performance"] if show_time else ""
    text = "\n\n".join(line for line in (intro, title, time, event["description"]) if line)
    if event["photo_id"]:
        try:
            await bot.send_photo(chat_id, event["photo_id"], caption=text)
            return
        except TelegramBadRequest:
            # An older photo ID can become invalid after changing the bot account.
            pass
    await bot.send_message(chat_id, text)


def event_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("Для времени сеанса нужен часовой пояс.")
    return parsed.astimezone(MOSCOW)
