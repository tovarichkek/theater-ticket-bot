import asyncio
import logging
import sqlite3

from aiogram import Bot, F, Router
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNotFound,
    TelegramRetryAfter,
)
from aiogram.filters import BaseFilter, Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Message
from pydantic import Field

from archive import archive_lock, close_event
from database import (
    approved_category_totals, approved_event_export, approved_performances, approved_requests,
    approved_theaters, begin_delivery, finish_delivery,
    event_theaters, events, get_performance, get_request, is_current_approval, new_requests, save_decision,
)
from report import approved_csv, category_name, category_summary
from student import approval_shortcut
from ui import (
    APPLY, CANCEL, MY_REQUESTS, PAGE_SIZE, REAPPLY, STATUS_LABELS, keyboard, page_markup,
    page_title, result_text, summary, update_card,
)

CONFIRM_DECISION = "Подтвердить решение"
MAX_COMMENT = 700
NO_LINK_PREVIEW = LinkPreviewOptions(is_disabled=True)
ACTION_LABELS = {"accepted": "Принять", "rejected": "Отклонить"}
DELIVERY_LABELS = {
    "pending": "ждёт отправки",
    "sending": "нужно проверить, дошло ли сообщение",
    "sent": "отправлено",
    "failed": "Telegram отклонил отправку",
}


class IsAdmin(BaseFilter):
    async def __call__(self, event: Message | CallbackQuery, admin_ids: set[int]) -> bool:
        return event.from_user is not None and event.from_user.id in admin_ids


router = Router()
router.message.filter(F.chat.type == "private", IsAdmin())
router.callback_query.filter(F.message.chat.type == "private", IsAdmin())


class Review(StatesGroup):
    comment = State()
    confirm = State()


class RequestAction(CallbackData, prefix="request"):
    number: int = Field(gt=0, lt=2**63)
    action: str


class AdminView(CallbackData, prefix="adminview"):
    view: str
    number: int = Field(default=0, ge=0, lt=2**63)
    page: int = Field(default=0, ge=0, lt=2**31)


def button(text: str, number: int, action: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=RequestAction(number=number, action=action).pack())


def list_button(text: str, view: str, number: int = 0, page: int = 0) -> InlineKeyboardButton:
    return InlineKeyboardButton(
        text=text, callback_data=AdminView(view=view, number=number, page=page).pack(),
    )


def read_number(raw: str, allow_zero: bool = False) -> int:
    number = int(raw.strip().removeprefix("#"))
    minimum = 0 if allow_zero else 1
    if not minimum <= number < 2**63:
        raise ValueError
    return number


async def show_request(message: Message, number: int) -> None:
    request = get_request(number)
    if request is None:
        await message.answer(f"Заявка #{number} не найдена.")
        return
    status = request["status"]
    text = f"Заявка #{number} {STATUS_LABELS[status]}.\n\n{summary(request)}"
    if request["membership_confirmed"]:
        text += "\nЧленство в профсоюзе — студент отметил в анкете. Проверка пока тестовая."
    buttons = []
    if status == "new":
        buttons = [[button(label, number, action)] for action, label in ACTION_LABELS.items()]
    elif request["comment"] is not None:
        delivery_status = request["delivery_status"]
        text += f"\n\nСообщение для студента\n{result_text(request)}"
        text += f"\n\nУведомление — {DELIVERY_LABELS[delivery_status]}."
        if delivery_status in {"pending", "failed"}:
            buttons.append([button("Отправить уведомление", number, "notify")])
        if is_current_approval(request):
            student = request["display_name"] or "Telegram-пользователь"
            username = f" · @{request['username']}" if request["username"] else ""
            text += f"\n\nСтудент — {student}{username}\nTelegram ID — {request['chat_id']}"
            buttons.append([button("Написать студенту", number, "contact")])
    await message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None)


def queue_page(after: int, index: int):
    rows, index, pages, total = new_requests(after, index, PAGE_SIZE)
    if not rows:
        return "В очереди больше нет заявок.", None
    items = [button(f"#{row['id']} · {row['show'][:43]} · {row['quantity']} бил.", row["id"], "open") for row in rows]
    return page_title("Новые заявки", index, pages, total), page_markup(
        items, index, pages, lambda label, page: list_button(label, "queue", after, page),
    )


def approved_page(view: str, number: int, index: int):
    back = None
    by_event = view in {"accepted", "event_report"}
    if view == "all":
        rows, index, pages, total = approved_requests(None, index, PAGE_SIZE)
        title = "Все актуальные одобренные заявки"
        items = [
            button(f"#{row['id']} · {row['theater'][:24]} · {row['performance'][:22]}", row["id"], "open")
            for row in rows
        ]
        back = list_button("Фильтр по театру и сеансу", "theaters")
    elif view == "theaters":
        rows, index, pages, total = approved_theaters(index, PAGE_SIZE)
        title = "Одобренные заявки · выберите театр"
        items = [list_button(row["theater"][:58], "shows", row["id"]) for row in rows]
        back = list_button("← Все одобренные", "all")
    elif view == "shows":
        theater = get_performance(number)
        rows, index, pages, total = approved_performances(number, index, PAGE_SIZE)
        title = f"{theater['theater']} · выберите показ" if theater else "Выберите показ"
        items = [
            list_button(f"{row['performance'][:24]} · {row['show'][:31]}", "accepted", row["id"]) for row in rows
        ]
        back = list_button("← Театры", "theaters")
    else:
        performance = get_performance(number)
        rows, index, pages, total = approved_requests(number, index, PAGE_SIZE)
        title = (
            f"Одобренные заявки\n{performance['theater']}\n{performance['show']} · {performance['performance']}"
            if performance else "Одобренные заявки"
        )
        items = [
            button(f"#{row['id']} · {category_name(row['category'])[:41]} · {row['quantity']} бил.", row["id"], "open")
            for row in rows
        ]
        back = (
            list_button("← Карточка сеанса", "open_event", number)
            if view == "event_report" else list_button("← Показы", "shows", number)
        )
    text = page_title(title, index, pages, total) if items else f"{title}\nАктуальных заявок пока нет."
    markup = page_markup(items, index, pages, lambda label, page: list_button(label, view, number, page), back)
    if by_event and items and markup:
        text += f"\n\n{category_summary(approved_category_totals(number))}"
        markup.inline_keyboard.insert(-1, [list_button("Скачать CSV", "export_approved", number)])
    return text, markup


def events_page(view: str, number: int, index: int):
    if view == "event_theaters":
        rows, index, pages, total = event_theaters(index, PAGE_SIZE)
        title = "Сеансы · выберите театр"
        items = [list_button(row["theater"][:58], "events", row["id"]) for row in rows]
        back = None
    else:
        theater = get_performance(number)
        rows, index, pages, total = events(number, index, PAGE_SIZE)
        title = f"{theater['theater']} · выберите сеанс" if theater else "Выберите сеанс"
        items = [
            list_button(f"{row['performance'][:24]} · {row['show'][:31]}", "open_event", row["id"]) for row in rows
        ]
        back = list_button("← Театры", "event_theaters")
    text = page_title(title, index, pages, total) if items else f"{title}\nОткрытых сеансов пока нет."
    return text, page_markup(items, index, pages, lambda label, page: list_button(label, view, number, page), back)


@router.message(Command("queue"))
async def queue(message: Message, command: CommandObject) -> None:
    try:
        after = read_number(command.args or "0", allow_zero=True)
    except ValueError:
        await message.answer("Введите /queue или /queue с номером последней заявки.")
        return
    text, markup = queue_page(after, 0)
    await message.answer(text, reply_markup=markup)


@router.message(Command("approved"))
async def approved(message: Message) -> None:
    text, markup = approved_page("all", 0, 0)
    await message.answer(text, reply_markup=markup)


@router.message(Command("events"))
async def list_events(message: Message) -> None:
    text, markup = events_page("event_theaters", 0, 0)
    await message.answer(text, reply_markup=markup)


@router.callback_query(AdminView.filter(F.view.in_({
    "queue", "all", "theaters", "shows", "accepted", "event_report", "event_theaters", "events",
})))
async def change_page(callback: CallbackQuery, callback_data: AdminView) -> None:
    view, number, page = callback_data.view, callback_data.number, callback_data.page
    if view == "queue":
        text, markup = queue_page(number, page)
    elif view in {"event_theaters", "events"}:
        text, markup = events_page(view, number, page)
    else:
        text, markup = approved_page(view, number, page)
    await update_card(callback, text, markup)


@router.callback_query(AdminView.filter(F.view == "export_approved"))
async def export_approved(callback: CallbackQuery, callback_data: AdminView) -> None:
    rows = approved_event_export(callback_data.number)
    if not rows:
        await callback.answer("У сеанса пока нет актуальных одобрений.", show_alert=True)
        return
    await callback.answer()
    if isinstance(callback.message, Message):
        document = BufferedInputFile(approved_csv(rows), filename=f"approved-event-{callback_data.number}.csv")
        await callback.message.answer_document(
            document, caption=f"Одобренные заявки · {rows[0]['show']} · {rows[0]['performance']}",
        )


@router.callback_query(AdminView.filter(F.view.in_({"open_event", "review_close"})))
async def event_card(callback: CallbackQuery, callback_data: AdminView) -> None:
    number = callback_data.number
    event = get_performance(number)
    if event is None or event["closed_at"] is not None:
        await callback.answer("Сеанс уже закрыт или недоступен.", show_alert=True)
        return
    text = f"{event['theater']}\n{event['show']} · {event['performance']}\nЗаписей для архива — {event['request_count']}."
    if callback_data.view == "review_close":
        text += "\n\nСеанс исчезнет из афиши. Все его заявки будут перенесены в архив."
        rows = [
            [list_button("Подтвердить закрытие", "close_event", number)],
            [list_button("← Вернуться к сеансу", "open_event", number)],
        ]
    else:
        rows = [
            [list_button("Одобренные заявки и итоги", "event_report", number)],
            [list_button("Закрыть сеанс", "review_close", number)],
            [list_button("← Сеансы", "events", number)],
        ]
    await update_card(callback, text, InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(AdminView.filter(F.view == "close_event"))
async def confirm_close_event(callback: CallbackQuery, callback_data: AdminView) -> None:
    try:
        async with archive_lock:
            total = await asyncio.to_thread(close_event, callback_data.number, callback.from_user.id)
    except (sqlite3.Error, OSError, RuntimeError) as error:
        logging.warning("Закрытие сеанса #%d отложено: %s", callback_data.number, error)
        await callback.answer("Не удалось сохранить архив. Сеанс остаётся открытым.", show_alert=True)
        return
    if total is None:
        await callback.answer("Сеанс уже закрыт или недоступен.", show_alert=True)
        return
    markup = InlineKeyboardMarkup(inline_keyboard=[[list_button("← Сеансы", "events", callback_data.number)]])
    await update_card(callback, f"Сеанс закрыт. Заявок перенесено в архив — {total}.", markup)


@router.message(Command("request"))
async def request_card(message: Message, command: CommandObject) -> None:
    try:
        number = read_number(command.args or "")
    except ValueError:
        await message.answer("Укажите номер заявки, например /request 1.")
        return
    await show_request(message, number)


@router.callback_query(RequestAction.filter(F.action == "open"))
async def open_card(callback: CallbackQuery, callback_data: RequestAction) -> None:
    await callback.answer()
    if isinstance(callback.message, Message):
        await show_request(callback.message, callback_data.number)


@router.callback_query(RequestAction.filter(F.action.in_(ACTION_LABELS)))
async def start_review(callback: CallbackQuery, callback_data: RequestAction, state: FSMContext) -> None:
    await callback.answer()
    if not isinstance(callback.message, Message):
        return
    number = callback_data.number
    request = get_request(number)
    if request is None or request["status"] != "new":
        await show_request(callback.message, number)
        return
    action = callback_data.action
    await state.set_data({"number": number, "action": action})
    await state.set_state(Review.comment)
    if action == "accepted":
        prompt = f"Напишите сообщение для студента по заявке #{number}."
    else:
        prompt = f"Напишите причину отклонения заявки #{number}."
    await callback.message.answer(prompt, reply_markup=keyboard(CANCEL))


@router.callback_query(RequestAction.filter(F.action == "contact"))
async def start_contact(callback: CallbackQuery, callback_data: RequestAction, state: FSMContext) -> None:
    number = callback_data.number
    if not is_current_approval(get_request(number)):
        await callback.answer("Связь доступна по актуальной одобренной заявке.", show_alert=True)
        return
    await callback.answer()
    if isinstance(callback.message, Message):
        await state.set_data({"number": number, "action": "contact"})
        await state.set_state(Review.comment)
        await callback.message.answer(f"Напишите сообщение студенту по заявке #{number}.", reply_markup=keyboard(CANCEL))


review_text = F.text & ~F.text.startswith("/") & (F.text != CANCEL)


def contact_message(number: int, comment: str) -> str:
    return f"Сообщение по заявке #{number}\n\n{comment}"


@router.message(Review.comment, review_text)
async def record_comment(message: Message, state: FSMContext) -> None:
    comment = (message.text or "").strip()
    if not comment or len(comment) > MAX_COMMENT:
        await message.answer(f"Введите комментарий от 1 до {MAX_COMMENT} символов.")
        return
    draft = await state.update_data(comment=comment)
    await state.set_state(Review.confirm)
    if draft["action"] == "contact":
        preview = contact_message(draft["number"], comment)
    else:
        preview = result_text({"id": draft["number"], "status": draft["action"], "link": None, **draft})
    await message.answer(
        f"Проверьте сообщение перед отправкой\n\n{preview}",
        reply_markup=keyboard(CONFIRM_DECISION, CANCEL),
        link_preview_options=NO_LINK_PREVIEW,
    )


async def send_result(bot: Bot, number: int) -> str:
    request = get_request(number)
    if request is None or not begin_delivery(number):
        return "Повторная отправка остановлена. Проверьте состояние в карточке заявки."
    markup = None
    if request["status"] == "accepted":
        markup = approval_shortcut()
    elif request["status"] in {"rejected", "removed"}:
        markup = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Подать новую заявку", callback_data=REAPPLY)]
        ])
    try:
        await bot.send_message(
            request["chat_id"], result_text(request), reply_markup=markup,
            link_preview_options=NO_LINK_PREVIEW,
        )
    except (TelegramBadRequest, TelegramForbiddenError, TelegramNotFound, TelegramRetryAfter):
        finish_delivery(number, sent=False)
        return "Telegram отклонил отправку. Повтор доступен в карточке заявки."
    except TelegramAPIError as error:
        logging.warning("Не удалось подтвердить отправку заявки #%d: %s", number, type(error).__name__)
        return "Доставка не подтверждена. Проверьте у студента, получил ли он сообщение."
    finish_delivery(number, sent=True)
    return "Студенту отправлено уведомление."


@router.message(Review.confirm, F.text == CONFIRM_DECISION)
async def confirm_review(message: Message, state: FSMContext, bot: Bot) -> None:
    draft = await state.get_data()
    number = draft["number"]
    if draft["action"] == "contact":
        await state.clear()
        async with archive_lock:
            request = get_request(number)
            if not is_current_approval(request):
                response = "Связь доступна по актуальной одобренной заявке."
            else:
                try:
                    await bot.send_message(
                        request["chat_id"], contact_message(number, draft["comment"]), link_preview_options=NO_LINK_PREVIEW,
                    )
                    response = "Студенту отправлено сообщение."
                except (TelegramBadRequest, TelegramForbiddenError, TelegramNotFound, TelegramRetryAfter):
                    response = "Telegram отклонил отправку сообщения."
                except TelegramAPIError:
                    response = "Доставка не подтверждена. Проверьте, получил ли студент сообщение."
        await message.answer(response, reply_markup=keyboard(APPLY, MY_REQUESTS))
        return
    async with archive_lock:
        saved = save_decision(number, message.from_user.id, draft["action"], draft["comment"])
        await state.clear()
        if saved:
            delivery = await send_result(bot, number)
            response = f"Решение по заявке #{number} сохранено. {delivery}\nКарточка — /request {number}"
        else:
            response = "Заявка уже обработана или отозвана."
    await message.answer(response, reply_markup=keyboard(APPLY, MY_REQUESTS))


@router.message(Review.confirm, review_text)
async def remind_to_confirm(message: Message) -> None:
    await message.answer("Нажмите «Подтвердить решение» или «Отменить заполнение».")


@router.callback_query(RequestAction.filter(F.action == "notify"))
async def retry_delivery(callback: CallbackQuery, callback_data: RequestAction, bot: Bot) -> None:
    await callback.answer()
    if isinstance(callback.message, Message):
        number = callback_data.number
        async with archive_lock:
            delivery = await send_result(bot, number)
        await callback.message.answer(f"Заявка #{number}. {delivery}\nКарточка — /request {number}")
