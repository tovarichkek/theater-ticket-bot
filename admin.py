import logging
from urllib.parse import urlsplit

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
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Message
from pydantic import Field

from database import begin_delivery, finish_delivery, get_request, new_requests, save_decision
from ui import APPLY, CANCEL, REAPPLY, keyboard, summary

CONFIRM_DECISION = "Подтвердить решение"
MAX_COMMENT = 700
NO_LINK_PREVIEW = LinkPreviewOptions(is_disabled=True)
ACTION_LABELS = {"accepted": "Принять", "rejected": "Отклонить", "removed": "Удалить"}
STATUS_LABELS = {
    "new": "ждёт обработки",
    "accepted": "принята",
    "rejected": "отклонена",
    "removed": "закрыта",
}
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
    link = State()
    comment = State()
    confirm = State()


class RequestAction(CallbackData, prefix="request"):
    number: int = Field(gt=0, lt=2**63)
    action: str


def button(text: str, number: int, action: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=RequestAction(number=number, action=action).pack())


def read_number(raw: str, allow_zero: bool = False) -> int:
    number = int(raw.strip().removeprefix("#"))
    minimum = 0 if allow_zero else 1
    if not minimum <= number < 2**63:
        raise ValueError
    return number


def result_text(request) -> str:
    text = f"Заявка #{request['id']} {STATUS_LABELS[request['status']]}.\n\n{request['comment']}"
    if request["link"]:
        return f"{text}\n\nСсылка для оформления\n{request['link']}"
    return f"{text}\n\nЕсли вам подходит другой вариант, подайте новую заявку."


async def show_request(message: Message, number: int) -> None:
    request = get_request(number)
    if request is None:
        await message.answer(f"Заявка #{number} не найдена.")
        return
    status = request["status"]
    text = f"Заявка #{number} {STATUS_LABELS[status]}.\n\n{summary(request)}"
    buttons = []
    if status == "new":
        buttons = [[button(label, number, action)] for action, label in ACTION_LABELS.items()]
    else:
        delivery_status = request["delivery_status"]
        text += f"\n\nСообщение для студента\n{result_text(request)}"
        text += f"\n\nУведомление — {DELIVERY_LABELS[delivery_status]}."
        if delivery_status in {"pending", "failed"}:
            buttons = [[button("Отправить уведомление", number, "notify")]]
    await message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None)


@router.message(Command("queue"))
async def queue(message: Message, command: CommandObject) -> None:
    try:
        after = read_number(command.args or "0", allow_zero=True)
    except ValueError:
        await message.answer("Введите /queue или /queue с номером последней заявки.")
        return
    page_size = 4
    rows = new_requests(after, page_size + 1)
    if not rows:
        await message.answer("В очереди больше нет заявок.")
        return
    page = rows[:page_size]
    items = [f"Заявка #{row['id']}\n{summary(row)}" for row in page]
    buttons = [[button(f"Открыть заявку #{row['id']}", row["id"], "open")] for row in page]
    if len(rows) > page_size:
        items.append(f"Следующие заявки — /queue {page[-1]['id']}")
    await message.answer("\n\n".join(items), reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))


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
    await state.set_data({"number": number, "action": action, "link": None})
    if action == "accepted":
        await state.set_state(Review.link)
        prompt = f"Пришлите ссылку для оформления билетов по заявке #{number}."
    else:
        await state.set_state(Review.comment)
        prompt = (
            f"Напишите студенту, почему заявка #{number} не прошла. "
            "Если доступен другой вариант, укажите его."
        )
    await callback.message.answer(prompt, reply_markup=keyboard(CANCEL))


def valid_link(text: str) -> bool:
    if not text or len(text) > 500 or any(character.isspace() for character in text):
        return False
    try:
        parsed = urlsplit(text)
        return parsed.scheme in {"https", "http"} and bool(parsed.hostname)
    except ValueError:
        return False


review_text = F.text & ~F.text.startswith("/") & (F.text != CANCEL)


@router.message(Review.link, review_text)
async def record_link(message: Message, state: FSMContext) -> None:
    link = (message.text or "").strip()
    if not valid_link(link):
        await message.answer("Введите одну ссылку, которая начинается с https:// или http://.")
        return
    await state.update_data(link=link)
    await state.set_state(Review.comment)
    await message.answer("Напишите инструкцию для студента.")


@router.message(Review.comment, review_text)
async def record_comment(message: Message, state: FSMContext) -> None:
    comment = (message.text or "").strip()
    if not comment or len(comment) > MAX_COMMENT:
        await message.answer(f"Введите комментарий от 1 до {MAX_COMMENT} символов.")
        return
    draft = await state.update_data(comment=comment)
    await state.set_state(Review.confirm)
    preview = result_text({"id": draft["number"], "status": draft["action"], **draft})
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
    if request["status"] in {"rejected", "removed"}:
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
    saved = save_decision(number, message.from_user.id, draft["action"], draft["comment"], draft["link"])
    await state.clear()
    if not saved:
        await message.answer("Заявка уже обработана.", reply_markup=keyboard(APPLY))
        return
    delivery = await send_result(bot, number)
    await message.answer(
        f"Решение по заявке #{number} сохранено. {delivery}\nКарточка — /request {number}",
        reply_markup=keyboard(APPLY),
    )


@router.message(Review.confirm, review_text)
async def remind_to_confirm(message: Message) -> None:
    await message.answer("Нажмите «Подтвердить решение» или «Отменить заполнение».")


@router.callback_query(RequestAction.filter(F.action == "notify"))
async def retry_delivery(callback: CallbackQuery, callback_data: RequestAction, bot: Bot) -> None:
    await callback.answer()
    if isinstance(callback.message, Message):
        number = callback_data.number
        delivery = await send_result(bot, number)
        await callback.message.answer(f"Заявка #{number}. {delivery}\nКарточка — /request {number}")
