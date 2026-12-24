from urllib.parse import urlsplit

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, Message, ReplyKeyboardMarkup
from catalog import category_name

APPLY = "Подать заявку на билеты"
MY_REQUESTS = "Мои заявки"
MEMBERSHIP = "Профсоюз"
SECRET_CODE = "Секретный код"
CANCEL = "Отменить заполнение"
REAPPLY = "apply_again"
PAGE_SIZE = 8
STATUS_LABELS = {
    "new": "ждёт обработки",
    "awaiting_payment": "ожидает подтверждения оплаты",
    "payment_expired": "срок оплаты истёк",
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


MAIN_MENU = keyboard(APPLY, MY_REQUESTS, MEMBERSHIP)
ADMIN_MENU = keyboard(APPLY, MY_REQUESTS, MEMBERSHIP, SECRET_CODE)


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
    if request["status"] == "awaiting_payment":
        amount = ""
        if "unit_price" in request.keys() and request["unit_price"] is not None:
            amount = f"Сумма — {request['unit_price'] * request['quantity']} ₽.\n"
        return (
            f"Для заявки #{request['id']} забронированы билеты.\n\n"
            f"{request['comment']}\n\n{amount}Ссылка на покупку\n{request['payment_link']}\n\n"
            "Тестовый режим. Для имитации ответа платёжного сервиса нажмите кнопку ниже."
        )
    text = f"Заявка #{request['id']} {STATUS_LABELS[request['status']]}.\n\n{request['comment']}"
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
