import json
from urllib.parse import urlsplit

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, Message, ReplyKeyboardMarkup
from catalog import category_name

APPLY = "Подать заявку на билеты"
MY_REQUESTS = "Мои заявки"
MEMBERSHIP = "Профком"
SUBSCRIPTIONS = "Рассылки"
VIEW_QUEUE = "Посмотреть заявки"
VIEW_SUPPORT = "Вопросы по заявкам"
SECRET_CODE = "Секретный код"
CANCEL = "Отменить заполнение"
REAPPLY = "apply_again"
PAGE_SIZE = 8
STATUS_LABELS = {
    "new": "ждёт обработки",
    "accepted": "принята",
    "rejected": "отклонена",
    "removed": "закрыта",
    "cancelled": "отозвана",
}


def valid_http_link(link: str) -> bool:
    try:
        parsed = urlsplit(link)
        return (
            len(link) <= 500 and parsed.scheme in {"https", "http"} and bool(parsed.hostname)
            and not any(character.isspace() for character in link)
        )
    except ValueError:
        return False


def keyboard(*labels: str) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=label)] for label in labels],
        resize_keyboard=True,
    )


MAIN_MENU = keyboard(APPLY, MY_REQUESTS, MEMBERSHIP, SUBSCRIPTIONS)
ADMIN_MENU = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=VIEW_QUEUE), KeyboardButton(text=VIEW_SUPPORT)],
        *MAIN_MENU.keyboard,
        [KeyboardButton(text=SECRET_CODE)],
    ],
    resize_keyboard=True,
)


def membership_label(member: bool) -> str:
    return "член профкома" if member else "не член профкома"


def attendee_lines(request) -> list[str]:
    attendees = request["attendees"] if "attendees" in request.keys() else json.loads(request["attendees_json"])
    return [f"{name} · {group}" for name, group in attendees]


def summary(draft) -> str:
    price = draft["unit_price"] if "unit_price" in draft.keys() else None
    category = category_name(draft["category"]) if price is not None else draft["category"]
    text = (
        f"{draft['theater']} · {draft['show']}\n"
        f"{draft['performance']} · {category}\n"
        f"Билетов — {draft['quantity']}\n"
        f"Пожелания — {draft['notes'] or 'нет'}"
    )
    if price is not None:
        text += f"\nЦена за билет — {price} ₽. Итого — {price * draft['quantity']} ₽."
    return text


def result_text(request) -> str:
    if request["status"] == "rejected":
        return (
            f"Заявка #{request['id']}\n\n{summary(request)}\n\n"
            f"Вашу заявку отклонили по следующей причине: {request['comment']}"
        )
    text = f"Заявка #{request['id']} одобрена.\n\n{summary(request)}"
    if request["comment"]:
        text += f"\n\n{request['comment']}"
    if request["link"]:
        return f"{text}\n\n{request['link']}"
    return text


def page_markup(items, index, pages, turn, back=None) -> InlineKeyboardMarkup | None:
    buttons = [[item] for item in items]
    arrows = []
    if index > 0:
        arrows.append(turn("← Назад", index - 1))
    if index + 1 < pages:
        arrows.append(turn("Дальше →", index + 1))
    if arrows:
        buttons.append(arrows)
    if back:
        buttons.append([back])
    return InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None


def page_title(title: str, index: int, pages: int, total: int) -> str:
    return f"{title}\nВсего — {total}. Страница {index + 1} из {pages}."


async def update_card(callback: CallbackQuery, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
    await callback.answer()
    if isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(text, reply_markup=markup)
        except TelegramBadRequest as error:
            if "message is not modified" not in error.message.lower():
                raise
