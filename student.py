from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from pydantic import Field

from database import cancel_request, get_request, student_requests
from ui import MY_REQUESTS, PAGE_SIZE, STATUS_LABELS, page_markup, page_title, result_text, summary, update_card

router = Router()
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")


class StudentView(CallbackData, prefix="student"):
    view: str
    number: int = Field(default=0, ge=0, lt=2**63)
    page: int = Field(default=0, ge=0, lt=2**31)


def button(label: str, view: str, number: int = 0, page: int = 0) -> InlineKeyboardButton:
    return InlineKeyboardButton(
        text=label, callback_data=StudentView(view=view, number=number, page=page).pack(),
    )


def application_list(chat_id: int, index: int):
    rows, index, pages, total = student_requests(chat_id, index, PAGE_SIZE)
    if not rows:
        return "У вас пока нет заявок в списке.", None
    items = [
        button(f"#{row['id']} · {STATUS_LABELS[row['status']]} · {row['show'][:36]}", "open", row["id"])
        for row in rows
    ]
    return (
        page_title("Мои заявки", index, pages, total),
        page_markup(items, index, pages, lambda label, page: button(label, "list", page=page)),
    )


@router.message(Command("my"))
@router.message(StateFilter(None), F.text == MY_REQUESTS)
async def list_requests(message: Message) -> None:
    text, markup = application_list(message.chat.id, 0)
    await message.answer(text, reply_markup=markup)


@router.callback_query(StudentView.filter(F.view == "list"))
async def turn_page(callback: CallbackQuery, callback_data: StudentView) -> None:
    text, markup = application_list(callback.from_user.id, callback_data.page)
    await update_card(callback, text, markup)


def owned_request(number: int, user_id: int):
    request = get_request(number)
    if request is not None and request["chat_id"] == user_id:
        return request
    return None


@router.callback_query(StudentView.filter(F.view == "open"))
async def open_request(callback: CallbackQuery, callback_data: StudentView) -> None:
    request = owned_request(callback_data.number, callback.from_user.id)
    rows = [[button("← Мои заявки", "list")]]
    if request is None:
        text = "Заявка недоступна."
    else:
        status = request["status"]
        text = f"Заявка #{request['id']} {STATUS_LABELS[status]}.\n\n{summary(request)}"
        if status == "new":
            rows.insert(0, [button("Отозвать заявку", "cancel", request["id"])])
        elif request["comment"]:
            text += f"\n\n{result_text(request)}"
    await update_card(callback, text, InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(StudentView.filter(F.view == "cancel"))
async def offer_cancel(callback: CallbackQuery, callback_data: StudentView) -> None:
    number = callback_data.number
    request = owned_request(number, callback.from_user.id)
    if request is None or request["status"] != "new":
        await callback.answer("Отзыв доступен только до решения по вашей заявке.", show_alert=True)
        return
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [button("Подтвердить отзыв", "confirm", number)],
        [button("← Вернуться к заявке", "open", number)],
    ])
    await update_card(callback, f"Отозвать заявку #{number}?", markup)


@router.callback_query(StudentView.filter(F.view == "confirm"))
async def confirm_cancel(callback: CallbackQuery, callback_data: StudentView) -> None:
    number = callback_data.number
    if not cancel_request(number, callback.from_user.id):
        await callback.answer("Отзыв доступен только до решения по вашей заявке.", show_alert=True)
        return
    await update_card(
        callback, f"Заявка #{number} отозвана.",
        InlineKeyboardMarkup(inline_keyboard=[[button("← Мои заявки", "list")]]),
    )
