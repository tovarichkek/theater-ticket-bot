from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

APPLY = "Подать заявку на билеты"
CANCEL = "Отменить заполнение"
REAPPLY = "apply_again"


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
