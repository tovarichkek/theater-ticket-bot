from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, Message, ReplyKeyboardMarkup

APPLY = "Подать заявку на билеты"
MY_REQUESTS = "Мои заявки"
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


def keyboard(*labels: str) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=label)] for label in labels],
        resize_keyboard=True,
    )


def summary(draft) -> str:
    return (
        f"{draft['theater']} · {draft['show']}\n"
        f"{draft['performance']} · {draft['category']}\n"
        f"Билетов — {draft['quantity']}\n"
        f"Пожелания — {draft['notes'] or 'нет'}"
    )


def result_text(request) -> str:
    if request["status"] == "rejected":
        return f"Вашу заявку отклонили по следующей причине: {request['comment']}"
    if request["status"] == "awaiting_payment":
        return (
            f"Для заявки #{request['id']} забронированы билеты.\n\n"
            f"{request['comment']}\n\nСсылка на покупку\n{request['payment_link']}\n\n"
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
