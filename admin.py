import asyncio
import logging
import sqlite3
from time import time

from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNotFound,
    TelegramRetryAfter,
)
from aiogram.filters import Command, CommandObject, StateFilter
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Message
from pydantic import Field

from archive import archive_lock, clear_bot_data, close_event
from catalog import category_name
from database import (
    InsufficientTickets, InvalidTariffReview, InventoryNotConfigured, PerformanceUnavailable,
    approve_request, approved_category_totals, approved_event_export, approved_performances, approved_requests,
    approved_theaters, begin_delivery, finish_delivery,
    event_inventory, event_theaters, events, get_performance, get_request, is_current_approval, new_requests,
    reject_request,
)
from event_creation import CREATE_EVENT, EditEventInfo, router as event_creation_router
from report import approved_csv, category_summary
from roles import HasRole, Role
from student import approval_shortcut, tariff_choice
from support import admin_router as support_router
from tariffs import has_tariffs, requested_discounts, requested_total, saved_tariff_review, tariff_total
from ui import (
    ADMIN_MENU, CANCEL, PAGE_SIZE, REAPPLY, SECRET_CODE, STATUS_LABELS, VIEW_QUEUE, keyboard, page_markup,
    attendee_lines, attendee_tariff_lines, page_title, result_text, summary, tariff_offer_text, update_card,
)

CONFIRM_DECISION = "Подтвердить решение"
SKIP_DECISION_COMMENT = "Без комментария"
CONFIRM_ALL_DISCOUNTS = "Подтвердить все льготы"
NO_DISCOUNTS = "Льготы не подтверждены"
MAX_COMMENT = 700
NO_LINK_PREVIEW = LinkPreviewOptions(is_disabled=True)
ACTION_LABELS = {"accepted": "Одобрить", "rejected": "Отклонить"}
DELIVERY_LABELS = {
    "pending": "ждёт отправки",
    "sending": "нужно проверить, дошло ли сообщение",
    "sent": "отправлено",
    "failed": "Telegram отклонил отправку",
}


router = Router()
router.message.filter(F.chat.type == "private", HasRole(Role.ADMIN))
router.callback_query.filter(F.message.chat.type == "private", HasRole(Role.ADMIN))
router.include_router(event_creation_router)
router.include_router(support_router)


class Review(StatesGroup):
    discounts = State()
    comment = State()
    confirm = State()


class SecretCode(StatesGroup):
    entry = State()


@router.message(F.text == SECRET_CODE)
async def prompt_secret_code(message: Message, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(SecretCode.entry)
    await message.answer(
        "Введите код действия. Код полного сброса сразу удаляет заявки, сеансы, платежи, "
        "билеты, обращения, профили и архив. Чтобы выйти, нажмите «Отменить заполнение».",
        reply_markup=keyboard(CANCEL),
    )


async def total_removal(message: Message, dispatcher: Dispatcher, catalog: dict) -> None:
    storage = dispatcher.storage
    assert isinstance(storage, MemoryStorage)
    try:
        async with archive_lock:
            await asyncio.to_thread(clear_bot_data)
            catalog.clear()
            storage.storage.clear()
    except (sqlite3.Error, OSError, RuntimeError) as error:
        logging.error("Полный сброс не выполнен: %s", type(error).__name__)
        await message.answer("Сброс не выполнен. Проверьте журнал бота или попробуйте ещё раз.")
        return
    logging.info("Полный сброс выполнен администратором %s", message.from_user.id)
    await message.answer("Данные и архив очищены. Для новой афиши создайте сеанс через /newevent.",
                         reply_markup=ADMIN_MENU)


CODE_ACTIONS = {"TOTAL_REMOVAL": total_removal}


@router.message(SecretCode.entry, F.text, ~F.text.startswith("/"), F.text != CANCEL)
async def enter_secret_code(message: Message, dispatcher: Dispatcher, catalog: dict) -> None:
    action = CODE_ACTIONS.get(message.text)
    if action is None:
        await message.answer("Код не распознан. Введите его ещё раз или отмените действие.")
        return
    await action(message, dispatcher, catalog)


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


async def show_request(message: Message, number: int, staff_ids: set[int]) -> None:
    request = get_request(number)
    if request is None:
        await message.answer(f"Заявка #{number} не найдена.")
        return
    status = request["status"]
    text = f"Заявка #{number} {STATUS_LABELS[status]}.\n\n{summary(request)}"
    student = request["display_name"] or "Telegram-пользователь"
    username = request["username"]
    tag = f" · @{username}" if username else ""
    text += f"\n\nСтудент — {student}{tag}\nTelegram ID — {request['chat_id']}"
    if status == "accepted":
        visitors = attendee_tariff_lines(request) if has_tariffs(request) else attendee_lines(request)
        visitors = visitors or ["Данные не запрашивались."]
        text += "\n\nПосетители и группы\n" + "\n".join(visitors)
    if request["chat_id"] in staff_ids:
        await message.answer(text + "\n\nЗаявитель сейчас в служебной роли. Карточка доступна для просмотра.")
        return
    buttons = []
    if status == "new":
        buttons = [[button(label, number, action)] for action, label in ACTION_LABELS.items()]
        if saved_tariff_review(request) is not None:
            text += "\nСтудент согласился с новой ценой."
    elif status == "awaiting_tariff":
        buttons = [
            [button("Повторить предложение", number, "resend_tariff")],
            [button("Отклонить", number, "rejected")],
        ]
    elif request["comment"] is not None:
        delivery_status = request["delivery_status"]
        if request["comment"]:
            text += f"\n\nСообщение для студента\n{request['comment']}"
        if request["link"]:
            text += f"\n\n{request['link']}"
        text += f"\n\nУведомление — {DELIVERY_LABELS[delivery_status]}."
        if delivery_status in {"pending", "failed"}:
            buttons.append([button("Отправить уведомление", number, "notify")])
        if is_current_approval(request):
            buttons.append([button("Написать студенту", number, "contact")])
    if username:
        buttons.append([InlineKeyboardButton(text="Открыть чат в Telegram", url=f"https://t.me/{username}")])
    await message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None)


def queue_page(after: int, index: int, staff_ids: set[int]):
    rows, index, pages, total = new_requests(after, index, PAGE_SIZE, staff_ids=staff_ids)
    if not rows:
        return "В очереди больше нет заявок.", None
    items = []
    for row in rows:
        student = row["display_name"] or f"ID {row['chat_id']}"
        contact = f"@{row['username']}" if row["username"] else student[:25]
        label = f"#{row['id']} · {contact} · {row['show'][:24]} · {row['quantity']} бил."
        items.append(button(label, row["id"], "open"))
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
        back = InlineKeyboardButton(text="Создать сеанс", callback_data=CREATE_EVENT)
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
@router.message(StateFilter(None), F.text == VIEW_QUEUE)
async def queue(message: Message, staff_ids: set[int], command: CommandObject | None = None) -> None:
    try:
        after = read_number(command.args if command and command.args else "0", allow_zero=True)
    except ValueError:
        await message.answer("Введите /queue или /queue с номером последней заявки.")
        return
    text, markup = queue_page(after, 0, staff_ids)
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
async def change_page(callback: CallbackQuery, callback_data: AdminView, staff_ids: set[int]) -> None:
    view, number, page = callback_data.view, callback_data.number, callback_data.page
    if view == "queue":
        text, markup = queue_page(number, page, staff_ids)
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
    if event is None or event["closed_at"] is not None or (event["ends_at"] is not None and event["ends_at"] <= time()):
        await callback.answer("Сеанс уже закрыт или недоступен.", show_alert=True)
        return
    text = f"{event['theater']}\n{event['show']} · {event['performance']}\nЗаписей для архива — {event['request_count']}."
    if callback_data.view == "review_close":
        text += (
            "\n\nСеанс исчезнет из афиши. Бот отменит активные заявки и перенесёт их в архив. "
            "Студенты, чьи заявки ждут решения или согласия с ценой, получат уведомление об отмене."
        )
        rows = [
            [list_button("Подтвердить закрытие", "close_event", number)],
            [list_button("← Вернуться к сеансу", "open_event", number)],
        ]
    else:
        inventory = event_inventory(number)
        if inventory:
            text += "\n\nОстатки билетов\n" + "\n".join(
                f"{label} — {available} из {capacity}" for label, capacity, available in inventory
            )
        rows = [
            [list_button("Одобренные заявки и итоги", "event_report", number)],
            [InlineKeyboardButton(text="Фото и описание", callback_data=EditEventInfo(number=number).pack())],
            [list_button("Закрыть сеанс", "review_close", number)],
            [list_button("← Сеансы", "events", number)],
        ]
    await update_card(callback, text, InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(AdminView.filter(F.view == "close_event"))
async def confirm_close_event(callback: CallbackQuery, callback_data: AdminView, staff_ids: set[int]) -> None:
    try:
        async with archive_lock:
            total = await asyncio.to_thread(close_event, callback_data.number, callback.from_user.id, staff_ids=staff_ids)
    except (sqlite3.Error, OSError, RuntimeError) as error:
        logging.warning("Закрытие сеанса #%d отложено: %s", callback_data.number, error)
        await callback.answer("Не удалось сохранить архив. Сеанс остаётся открытым.", show_alert=True)
        return
    if total is None:
        await callback.answer("Сеанс уже закрыт или недоступен.", show_alert=True)
        return
    markup = InlineKeyboardMarkup(inline_keyboard=[[list_button("← Сеансы", "events", callback_data.number)]])
    await update_card(
        callback,
        f"Сеанс закрыт. Заявок перенесено в архив — {total}.\n"
        "Бот отправит уведомления студентам по заявкам, которые ждали решения или согласия с ценой.",
        markup,
    )


@router.message(Command("request"))
async def request_card(message: Message, command: CommandObject, staff_ids: set[int]) -> None:
    try:
        number = read_number(command.args or "")
    except ValueError:
        await message.answer("Укажите номер заявки, например /request 1.")
        return
    await show_request(message, number, staff_ids)


@router.callback_query(RequestAction.filter(F.action == "open"))
async def open_card(callback: CallbackQuery, callback_data: RequestAction, staff_ids: set[int]) -> None:
    await callback.answer()
    if isinstance(callback.message, Message):
        await show_request(callback.message, callback_data.number, staff_ids)


@router.callback_query(RequestAction.filter(F.action.in_(ACTION_LABELS)))
async def start_review(callback: CallbackQuery, callback_data: RequestAction, state: FSMContext, staff_ids: set[int]) -> None:
    await callback.answer()
    if not isinstance(callback.message, Message):
        return
    number = callback_data.number
    request = get_request(number)
    action = callback_data.action
    if not review_available(request, action) or request["chat_id"] in staff_ids:
        await show_request(callback.message, number, staff_ids)
        return
    await state.set_data({"number": number, "action": action, "version": request["tariff_version"]})
    if action == "accepted" and has_tariffs(request) and saved_tariff_review(request) is None:
        requested = requested_discounts(request)
        if requested:
            await state.update_data(requested=requested)
            await state.set_state(Review.discounts)
            names = attendee_lines(request)
            to_check = "\n".join(f"{index}. {names[index - 1]}" for index in requested)
            await callback.message.answer(
                f"Сверьте со списком профкома посетителей по заявке #{number}.\n\n{to_check}\n\n"
                "Введите номера тех, чьё членство подтвердилось, через пробел или запятую.",
                reply_markup=keyboard(CONFIRM_ALL_DISCOUNTS, NO_DISCOUNTS, CANCEL),
            )
            return
    await ask_review_comment(callback.message, state, number, action)


def review_available(request, action: str) -> bool:
    return request is not None and (
        request["status"] == "new" or (action == "rejected" and request["status"] == "awaiting_tariff")
    )


async def ask_review_comment(message: Message, state: FSMContext, number: int, action: str) -> None:
    await state.set_state(Review.comment)
    prompt = (
        f"Добавьте сообщение по заявке #{number} или нажмите «Без комментария»."
        if action == "accepted"
        else f"Укажите причину отклонения заявки #{number} или нажмите «Без комментария»."
    )
    await message.answer(prompt, reply_markup=keyboard(SKIP_DECISION_COMMENT, CANCEL))


@router.callback_query(RequestAction.filter(F.action == "contact"))
async def start_contact(callback: CallbackQuery, callback_data: RequestAction, state: FSMContext, staff_ids: set[int]) -> None:
    number = callback_data.number
    request = get_request(number)
    if not is_current_approval(request) or request["chat_id"] in staff_ids:
        await callback.answer("Связь доступна по актуальной одобренной заявке.", show_alert=True)
        return
    await callback.answer()
    if isinstance(callback.message, Message):
        await state.set_data({"number": number, "action": "contact"})
        await state.set_state(Review.comment)
        await callback.message.answer(f"Напишите сообщение студенту по заявке #{number}.", reply_markup=keyboard(CANCEL))


review_text = F.text & ~F.text.startswith("/") & (F.text != CANCEL)


@router.message(Review.discounts, review_text)
async def check_discounts(message: Message, state: FSMContext) -> None:
    draft = await state.get_data()
    text = message.text.strip()
    if text == CONFIRM_ALL_DISCOUNTS:
        confirmed = draft["requested"]
    elif text == NO_DISCOUNTS:
        confirmed = []
    else:
        try:
            confirmed = sorted({int(number) for number in text.replace(",", " ").split()})
        except ValueError:
            confirmed = []
        if not confirmed or not set(confirmed).issubset(draft["requested"]):
            await message.answer("Укажите подтверждённые номера из списка или нажмите «Льготы не подтверждены».")
            return
    await state.update_data(confirmed=confirmed)
    await ask_review_comment(message, state, draft["number"], "accepted")


def contact_message(number: int, comment: str) -> str:
    return f"Сообщение по заявке #{number}\n\n{comment}"


@router.message(Review.comment, review_text)
async def record_comment(message: Message, state: FSMContext) -> None:
    comment = (message.text or "").strip()
    current = await state.get_data()
    if not comment or len(comment) > MAX_COMMENT:
        await message.answer(f"Введите комментарий от 1 до {MAX_COMMENT} символов.")
        return
    if current["action"] in ACTION_LABELS and comment == SKIP_DECISION_COMMENT:
        comment = ""
    draft = await state.update_data(comment=comment)
    await state.set_state(Review.confirm)
    if draft["action"] == "contact":
        preview = contact_message(draft["number"], comment)
    else:
        request = get_request(draft["number"])
        if not review_available(request, draft["action"]) or request["tariff_version"] != draft["version"]:
            await state.clear()
            await message.answer("Заявка уже обработана или недоступна.", reply_markup=ADMIN_MENU)
            return
        checked = draft.get("confirmed")
        needs_offer = (
            draft["action"] == "accepted" and has_tariffs(request) and saved_tariff_review(request) is None
            and tariff_total(request, checked or []) > requested_total(request)
        )
        preview = (
            tariff_offer_text(request, checked or [], comment) if needs_offer
            else result_text({**dict(request), **draft, "status": draft["action"]}, checked)
        )
    await message.answer(
        f"Проверьте сообщение перед отправкой\n\n{preview}",
        reply_markup=keyboard(CONFIRM_DECISION, CANCEL),
        link_preview_options=NO_LINK_PREVIEW,
    )


async def send_result(bot: Bot, number: int, staff_ids: set[int]) -> str:
    request = get_request(number)
    if request is None or request["chat_id"] in staff_ids or not begin_delivery(number):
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


async def send_tariff_offer(bot: Bot, number: int, staff_ids: set[int]) -> str:
    request = get_request(number)
    if request is None or request["status"] != "awaiting_tariff" or request["chat_id"] in staff_ids:
        return "Предложение уже недоступно."
    if request["closed_at"] is not None or (request["ends_at"] is not None and request["ends_at"] <= time()):
        return "Сеанс уже завершился или закрыт."
    review = saved_tariff_review(request)
    if review is None:
        return "У предложения отсутствуют результаты сверки."
    try:
        await bot.send_message(
            request["chat_id"], tariff_offer_text(request, review["confirmed"], review["comment"]),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=tariff_choice(request)), link_preview_options=NO_LINK_PREVIEW,
        )
    except TelegramAPIError:
        return "Предложение сохранено в «Моих заявках». Доставку уведомления подтвердить не удалось."
    return "Студенту отправлена новая цена. Заявка вернётся в очередь после его согласия."


@router.callback_query(RequestAction.filter(F.action == "resend_tariff"))
async def resend_tariff(callback: CallbackQuery, callback_data: RequestAction, bot: Bot, staff_ids: set[int]) -> None:
    await callback.answer()
    if isinstance(callback.message, Message):
        async with archive_lock:
            response = await send_tariff_offer(bot, callback_data.number, staff_ids)
        await callback.message.answer(response)


@router.message(Review.confirm, F.text == CONFIRM_DECISION)
async def confirm_review(message: Message, state: FSMContext, bot: Bot, staff_ids: set[int]) -> None:
    draft = await state.get_data()
    number = draft["number"]
    request = get_request(number)
    if request is not None and request["chat_id"] in staff_ids:
        await state.clear()
        await message.answer("Заявитель сейчас в служебной роли. Заявка доступна для просмотра.", reply_markup=ADMIN_MENU)
        return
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
        await message.answer(response, reply_markup=ADMIN_MENU)
        return
    async with archive_lock:
        try:
            if draft["action"] == "accepted":
                saved = approve_request(
                    number, message.from_user.id, draft["comment"],
                    confirmed=draft.get("confirmed"), version=draft["version"],
                )
            else:
                saved = reject_request(number, message.from_user.id, draft["comment"], version=draft["version"])
        except InvalidTariffReview:
            await state.clear()
            await message.answer(f"Откройте /request {number} и повторите сверку льгот.", reply_markup=ADMIN_MENU)
            return
        except InsufficientTickets as error:
            await state.clear()
            await message.answer(
                f"Для заявки #{number} доступно билетов — {error.remaining}. "
                f"Откройте /request {number}, чтобы сообщить студенту о доступном варианте.",
                reply_markup=ADMIN_MENU,
            )
            return
        except InventoryNotConfigured:
            await state.clear()
            await message.answer(
                "Для этой категории ещё не задан лимит билетов. Укажите его в афише перед одобрением.",
                reply_markup=ADMIN_MENU,
            )
            return
        except PerformanceUnavailable:
            await state.clear()
            await message.answer("Этот сеанс уже завершился или закрыт.", reply_markup=ADMIN_MENU)
            return
        await state.clear()
        if saved == "offered":
            delivery = await send_tariff_offer(bot, number, staff_ids)
            response = f"Заявка #{number}. {delivery}\n\nКарточка — /request {number}"
        elif saved:
            delivery = await send_result(bot, number, staff_ids)
            visitors = ""
            if draft["action"] == "accepted":
                approved_request = get_request(number)
                attendees = (
                    attendee_tariff_lines(approved_request) if has_tariffs(approved_request) else attendee_lines(approved_request)
                )
                if attendees:
                    visitors = "\n\nПосетители и группы\n" + "\n".join(attendees)
            response = f"Заявка #{number}. Решение сохранено. {delivery}{visitors}\n\nКарточка — /request {number}"
        else:
            response = "Заявка уже обработана или отозвана."
    await message.answer(response, reply_markup=ADMIN_MENU)


@router.message(Review.confirm, review_text)
async def remind_to_confirm(message: Message) -> None:
    await message.answer("Нажмите «Подтвердить решение» или «Отменить заполнение».")


@router.callback_query(RequestAction.filter(F.action == "notify"))
async def retry_delivery(callback: CallbackQuery, callback_data: RequestAction, bot: Bot, staff_ids: set[int]) -> None:
    await callback.answer()
    if isinstance(callback.message, Message):
        number = callback_data.number
        async with archive_lock:
            delivery = await send_result(bot, number, staff_ids)
        await callback.message.answer(f"Заявка #{number}. {delivery}\nКарточка — /request {number}")
