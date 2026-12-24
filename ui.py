from urllib.parse import urlsplit

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, Message, ReplyKeyboardMarkup
from catalog import category_name
from tariffs import attendees, has_tariffs, requested_discounts, requested_total, saved_tariff_review, tariff_total

APPLY = "Подать заявку на билеты"
MY_REQUESTS = "Мои заявки"
SUBSCRIPTIONS = "Рассылки"
VIEW_QUEUE = "Посмотреть заявки"
VIEW_SUPPORT = "Вопросы по заявкам"
SECRET_CODE = "Секретный код"
CANCEL = "Отменить заполнение"
REAPPLY = "apply_again"
PAGE_SIZE = 8
STATUS_LABELS = {
    "new": "ждёт обработки",
    "awaiting_tariff": "ждёт согласия с ценой",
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


MAIN_MENU = keyboard(APPLY, MY_REQUESTS, SUBSCRIPTIONS)
ADMIN_MENU = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=VIEW_QUEUE), KeyboardButton(text=VIEW_SUPPORT)],
        [KeyboardButton(text=SUBSCRIPTIONS)],
        [KeyboardButton(text=SECRET_CODE)],
    ],
    resize_keyboard=True,
)


def attendee_lines(request) -> list[str]:
    return [f"{name} · {group}" for name, group, _ in attendees(request)]


def applicant_label(request) -> str:
    name = request["display_name"] or "Telegram-пользователь"
    username = request["username"]
    return f"Студент — {name} · @{username}" if username else f"Студент — {name}"


def applicant_chat_button(request) -> InlineKeyboardButton | None:
    if username := request["username"]:
        return InlineKeyboardButton(text="Открыть чат в Telegram", url=f"https://t.me/{username}")
    return None


def attendee_tariff_lines(request, checked: list[int] | None = None) -> list[str]:
    review = saved_tariff_review(request)
    if checked is None and review is not None:
        checked = review["confirmed"]
    discounted = set(requested_discounts(request) if checked is None else checked)
    lines = []
    for index, name in enumerate(attendee_lines(request), 1):
        if index in discounted:
            description = "запрошена льгота" if checked is None else "льгота подтверждена"
            price = request["member_price"]
        else:
            description = "обычный тариф"
            price = request["regular_price"]
        lines.append(f"{index}. {name} — {description}, {price} ₽")
    return lines


def summary(draft, checked: list[int] | None = None) -> str:
    price = draft["unit_price"] if "unit_price" in draft.keys() else None
    priced = has_tariffs(draft)
    category = category_name(draft["category"]) if priced or price is not None else draft["category"]
    text = (
        f"{draft['theater']} · {draft['show']}\n"
        f"{draft['performance']} · {category}\n"
        f"Билетов — {draft['quantity']}\n"
        f"Пожелания — {draft['notes'] or 'нет'}"
    )
    if priced:
        review = saved_tariff_review(draft)
        if checked is None and review is not None:
            checked = review["confirmed"]
        if checked is None:
            text += f"\nПредварительный итог — {requested_total(draft)} ₽."
        else:
            text += f"\nИтого — {tariff_total(draft, checked)} ₽."
    elif price is not None:
        text += f"\nЦена за билет — {price} ₽. Итого — {price * draft['quantity']} ₽."
    return text


def tariff_offer_text(request, checked: list[int], comment: str = "") -> str:
    lines = attendee_tariff_lines(request, checked)
    text = (
        f"После проверки льгот изменилась цена по заявке #{request['id']}.\n"
        f"{request['theater']} · {request['show']} · {request['performance']}\n\n"
        f"Предварительно — {requested_total(request)} ₽. По итогам сверки — {tariff_total(request, checked)} ₽."
    )
    if lines:
        text += "\n\n" + "\n".join(lines)
    if comment:
        text += f"\n\n{comment}"
    return text + "\n\nПодтвердите новую цену или отзовите заявку."


def result_text(request, checked: list[int] | None = None) -> str:
    if request["status"] == "rejected":
        text = f"Заявка #{request['id']}\n\n{summary(request)}"
        if request["comment"]:
            return f"{text}\n\nВашу заявку отклонили по следующей причине: {request['comment']}"
        return f"{text}\n\nВашу заявку отклонили."
    text = f"Заявка #{request['id']} одобрена.\n\n{summary(request, checked)}"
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
