from aiogram import Bot, F, Router
from aiogram.filters import Command, StateFilter
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from pydantic import Field

from archive import archive_lock
from database import cancel_request, get_request, is_current_approval, respond_to_tariff, student_requests
from roles import HasRole, Role
from support_store import can_replace_link, latest_cases
from tariffs import has_tariffs, saved_tariff_review
from tickets import deliver_tickets, order_tickets
from ui import (
    MY_REQUESTS, PAGE_SIZE, STATUS_LABELS, attendee_lines, attendee_tariff_lines, page_markup, page_title, summary, update_card,
)

router = Router()
router.message.filter(F.chat.type == "private", HasRole(Role.STUDENT))
router.callback_query.filter(F.message.chat.type == "private", HasRole(Role.STUDENT))


class StudentView(CallbackData, prefix="student"):
    view: str
    number: int = Field(default=0, ge=0, lt=2**63)
    page: int = Field(default=0, ge=0, lt=2**31)


def button(label: str, view: str, number: int = 0, page: int = 0) -> InlineKeyboardButton:
    return InlineKeyboardButton(
        text=label, callback_data=StudentView(view=view, number=number, page=page).pack(),
    )


def approval_shortcut() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[button("Мои одобренные заявки", "approved_notice")]])


def tariff_choice(request) -> list[list[InlineKeyboardButton]]:
    number, version = request["id"], request["tariff_version"]
    return [
        [button("Согласен с новой ценой", "accept_tariff", number, version)],
        [button("Отозвать заявку", "decline_tariff", number, version)],
    ]




def application_list(chat_id: int, index: int, view: str = "list"):
    approved_only = view == "approved"
    rows, index, pages, total = student_requests(chat_id, index, PAGE_SIZE, approved_only=approved_only)
    if approved_only:
        title = "Мои актуальные одобренные заявки"
        empty = "У вас пока нет актуальных одобренных заявок."
        navigation = button("← Все мои заявки", "list")
        open_view = "approved_open"
    else:
        title = "Мои заявки"
        empty = "У вас пока нет заявок в списке."
        navigation = button("Мои одобренные заявки", "approved")
        open_view = "open"
    items = [
        button(f"#{row['id']} · {STATUS_LABELS[row['status']]} · {row['show'][:36]}", open_view, row["id"], index)
        for row in rows
    ]
    return (
        page_title(title, index, pages, total) if items else empty,
        page_markup(items, index, pages, lambda label, page: button(label, view, page=page), navigation),
    )


@router.message(Command("my"))
@router.message(StateFilter(None), F.text == MY_REQUESTS)
async def list_requests(message: Message) -> None:
    text, markup = application_list(message.chat.id, 0)
    await message.answer(text, reply_markup=markup)


@router.message(Command("myapproved"))
async def list_approved(message: Message) -> None:
    text, markup = application_list(message.chat.id, 0, "approved")
    await message.answer(text, reply_markup=markup)


@router.callback_query(StudentView.filter(F.view == "approved_notice"))
async def open_approval_shortcut(callback: CallbackQuery) -> None:
    await callback.answer()
    if isinstance(callback.message, Message):
        text, markup = application_list(callback.from_user.id, 0, "approved")
        await callback.message.answer(text, reply_markup=markup)


@router.callback_query(StudentView.filter(F.view.in_({"list", "approved"})))
async def turn_page(callback: CallbackQuery, callback_data: StudentView) -> None:
    text, markup = application_list(callback.from_user.id, callback_data.page, callback_data.view)
    await update_card(callback, text, markup)


def owned_request(number: int, user_id: int):
    request = get_request(number)
    if request is not None and request["chat_id"] == user_id:
        return request
    return None


@router.callback_query(StudentView.filter(F.view.in_({"open", "approved_open"})))
async def open_request(callback: CallbackQuery, callback_data: StudentView) -> None:
    request = owned_request(callback_data.number, callback.from_user.id)
    approved_only = callback_data.view == "approved_open"
    if approved_only:
        rows = [[button("← Мои одобренные заявки", "approved", page=callback_data.page)]]
    else:
        rows = [[button("← Мои заявки", "list", page=callback_data.page)]]
    if request is None or (approved_only and not is_current_approval(request)):
        text = "Заявка недоступна."
    else:
        status = request["status"]
        text = f"Заявка #{request['id']} {STATUS_LABELS[status]}.\n\n{summary(request)}"
        visitors = attendee_tariff_lines(request) if has_tariffs(request) else attendee_lines(request)
        if visitors:
            text += "\n\nПосетители и группы\n" + "\n".join(visitors)
        if status == "new":
            rows.insert(0, [button("Отозвать заявку", "cancel", request["id"])])
        elif status == "awaiting_tariff":
            rows = tariff_choice(request) + rows
            review = saved_tariff_review(request)
            if review and review["comment"]:
                text += f"\n\nКомментарий к новой цене\n{review['comment']}"
        if request["comment"]:
            text += f"\n\nКомментарий к заявке\n{request['comment']}"
        if request["link"]:
            text += f"\n{request['link']}"
        if can_replace_link(request):
            rows.insert(-1, [button("Проблема со ссылкой", "link_issue", request["id"])])
        if status != "cancelled":
            rows.insert(-1, [button("Вопрос по заявке", "ask", request["id"])])
        if status == "accepted" and order_tickets(request["id"], callback.from_user.id):
            rows.insert(0, [button("Получить билеты", "tickets", request["id"])])
        for case in latest_cases(request["id"]):
            subject = "Обращение по ссылке" if case["kind"] == "link" else "Вопрос по заявке"
            text += (
                f"\n\n{subject} #{case['id']} · ответ\n{case['answer']}"
                if case["answer"] else f"\n\n{subject} #{case['id']} ждёт ответа."
            )
    await update_card(callback, text, InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(StudentView.filter(F.view.in_({"accept_tariff", "decline_tariff"})))
async def review_tariff_offer(callback: CallbackQuery, callback_data: StudentView) -> None:
    number = callback_data.number
    accepted = callback_data.view == "accept_tariff"
    async with archive_lock:
        saved = respond_to_tariff(number, callback.from_user.id, callback_data.page, accepted)
    if not saved:
        await callback.answer("Это предложение уже недоступно. Откройте «Мои заявки».", show_alert=True)
        return
    text = (
        f"Новая цена по заявке #{number} подтверждена. Заявка вернулась в очередь на одобрение."
        if accepted else f"Заявка #{number} отозвана."
    )
    await update_card(callback, text, InlineKeyboardMarkup(inline_keyboard=[[button("Мои заявки", "list")]]))


@router.callback_query(StudentView.filter(F.view == "demo_payment"))
async def outdated_payment_button(callback: CallbackQuery) -> None:
    await callback.answer("Откройте карточку заявки в разделе «Мои заявки».", show_alert=True)


@router.callback_query(StudentView.filter(F.view == "tickets"))
async def retrieve_tickets(callback: CallbackQuery, callback_data: StudentView, bot: Bot) -> None:
    await callback.answer()
    user = callback.from_user.id
    number = callback_data.number
    async with archive_lock:
        request = owned_request(number, user)
        delivery = await deliver_tickets(bot, number, user) if is_current_approval(request) else None
    if isinstance(callback.message, Message):
        await callback.message.answer(delivery or "Для этой заявки сейчас нет доступных файлов билетов.")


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
