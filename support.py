from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from pydantic import Field

from archive import archive_lock
from student import StudentView, application_list, owned_request
from support_store import LinkNoLongerAvailable, answer_case, can_replace_link, get_case, latest_case, open_case, open_cases
from ui import APPLY, CANCEL, MY_REQUESTS, PAGE_SIZE, keyboard, page_markup, page_title, update_card, valid_http_link

student_router = Router()
student_router.message.filter(F.chat.type == "private")
student_router.callback_query.filter(F.message.chat.type == "private")
admin_router = Router()
CONFIRM_REPLY = "Отправить ответ"
MAX_MESSAGE = 700
plain_text = F.text & ~F.text.startswith("/") & (F.text != CANCEL)


class LinkIssue(StatesGroup):
    description = State()


class SupportReply(StatesGroup):
    link = State()
    answer = State()
    confirm = State()


class SupportView(CallbackData, prefix="support"):
    action: str
    number: int = Field(default=0, ge=0, lt=2**63)
    page: int = Field(default=0, ge=0, lt=2**31)


def button(text: str, action: str, number: int = 0, page: int = 0) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=SupportView(action=action, number=number, page=page).pack())


async def begin_issue(message: Message, state: FSMContext, number: int, chat_id: int) -> None:
    if not can_replace_link(owned_request(number, chat_id)):
        await message.answer("Сообщить о ссылке можно из своей заявки с действующей бронью или одобрением.")
        return
    case = latest_case(number)
    if case and case["answer"] is None:
        await message.answer(f"Обращение #{case['id']} по этой заявке уже ждёт ответа.")
        return
    await state.set_data({"request_number": number})
    await state.set_state(LinkIssue.description)
    await message.answer(f"Расскажите, что не работает со ссылкой в заявке #{number}.", reply_markup=keyboard(CANCEL))


@student_router.message(Command("link"))
async def request_link_help(message: Message, state: FSMContext, command: CommandObject) -> None:
    if not command.args:
        text, markup = application_list(message.chat.id, 0)
        await message.answer(
            f"Откройте нужную заявку и нажмите «Проблема со ссылкой».\n\n{text}",
            reply_markup=markup,
        )
        return
    try:
        number = int(command.args.strip().removeprefix("#"))
        if not 1 <= number < 2**63:
            raise ValueError
    except ValueError:
        await message.answer("Укажите номер заявки, например /link 1.")
        return
    await begin_issue(message, state, number, message.chat.id)


@student_router.callback_query(StudentView.filter(F.view == "link_issue"))
async def issue_from_card(callback: CallbackQuery, callback_data: StudentView, state: FSMContext) -> None:
    await callback.answer()
    if isinstance(callback.message, Message):
        await begin_issue(callback.message, state, callback_data.number, callback.from_user.id)


@student_router.message(LinkIssue.description, plain_text)
async def submit_issue(message: Message, state: FSMContext) -> None:
    description = message.text.strip()
    if not 1 <= len(description) <= MAX_MESSAGE:
        await message.answer(f"Опишите проблему текстом до {MAX_MESSAGE} символов.")
        return
    number = (await state.get_data())["request_number"]
    result = open_case(number, message.chat.id, description)
    await state.clear()
    if result is None:
        response = "Заявка больше недоступна для замены ссылки."
    else:
        case_number, created = result
        response = (
            f"Активисту передано обращение #{case_number} по заявке #{number}."
            if created else f"Обращение #{case_number} уже ждёт ответа."
        )
    await message.answer(response, reply_markup=keyboard(APPLY, MY_REQUESTS))


def cases_page(index: int):
    rows, index, pages, total = open_cases(index, PAGE_SIZE)
    if not rows:
        return "Открытых обращений по ссылкам пока нет.", None
    items = [
        button(f"Обращение #{row['id']} · заявка #{row['request_id']}", "open", row["id"]) for row in rows
    ]
    return page_title("Проблемы со ссылками", index, pages, total), page_markup(
        items, index, pages, lambda label, page: button(label, "list", page=page),
    )


@admin_router.message(Command("support"))
async def support_queue(message: Message) -> None:
    text, markup = cases_page(0)
    await message.answer(text, reply_markup=markup)


@admin_router.callback_query(SupportView.filter(F.action == "list"))
async def support_page(callback: CallbackQuery, callback_data: SupportView) -> None:
    text, markup = cases_page(callback_data.page)
    await update_card(callback, text, markup)


@admin_router.callback_query(SupportView.filter(F.action == "open"))
async def show_case(callback: CallbackQuery, callback_data: SupportView) -> None:
    case = get_case(callback_data.number)
    if case is None or case["answered_at"] is not None:
        await callback.answer("Обращение уже обработано или в архиве.", show_alert=True)
        return
    text = f"Обращение #{case['id']} к заявке #{case['request_id']}\n\n{case['description']}"
    text += f"\n\nКарточка заявки — /request {case['request_id']}"
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [button("Дать новую ссылку", "replace", case["id"])],
        [button("Ответить без новой ссылки", "reply", case["id"])],
        [button("← Обращения", "list")],
    ])
    await update_card(callback, text, markup)


@admin_router.callback_query(SupportView.filter(F.action.in_({"replace", "reply"})))
async def start_reply(callback: CallbackQuery, callback_data: SupportView, state: FSMContext) -> None:
    case = get_case(callback_data.number)
    if case is None or case["answered_at"] is not None:
        await callback.answer("Обращение уже обработано или в архиве.", show_alert=True)
        return
    await callback.answer()
    if isinstance(callback.message, Message):
        await state.set_data({"case_number": case["id"], "request_number": case["request_id"], "link": None})
        replacing = callback_data.action == "replace"
        await state.set_state(SupportReply.link if replacing else SupportReply.answer)
        await callback.message.answer(
            "Отправьте новую ссылку." if replacing else "Напишите ответ студенту.", reply_markup=keyboard(CANCEL)
        )


@admin_router.message(SupportReply.link, plain_text)
async def capture_link(message: Message, state: FSMContext) -> None:
    link = message.text.strip()
    if not valid_http_link(link):
        await message.answer("Введите одну ссылку, начинающуюся с https:// или http://.")
        return
    await state.update_data(link=link)
    await state.set_state(SupportReply.answer)
    await message.answer("Напишите короткий комментарий студенту.")


def reply_text(draft: dict) -> str:
    text = f"Ответ по обращению #{draft['case_number']} к заявке #{draft['request_number']}\n\n{draft['answer']}"
    return f"{text}\n\nНовая ссылка\n{draft['link']}" if draft["link"] else text


@admin_router.message(SupportReply.answer, plain_text)
async def capture_answer(message: Message, state: FSMContext) -> None:
    answer = message.text.strip()
    if not 1 <= len(answer) <= MAX_MESSAGE:
        await message.answer(f"Введите ответ до {MAX_MESSAGE} символов.")
        return
    draft = await state.update_data(answer=answer)
    await state.set_state(SupportReply.confirm)
    await message.answer(
        f"Проверьте ответ\n\n{reply_text(draft)}", reply_markup=keyboard(CONFIRM_REPLY, CANCEL),
        link_preview_options={"is_disabled": True},
    )


@admin_router.message(SupportReply.confirm, F.text == CONFIRM_REPLY)
async def send_reply(message: Message, state: FSMContext, bot: Bot) -> None:
    draft = await state.get_data()
    async with archive_lock:
        try:
            chat_id = answer_case(draft["case_number"], message.from_user.id, draft["answer"], draft["link"])
        except LinkNoLongerAvailable:
            await state.clear()
            await message.answer("Заявка или бронь уже закрыта. Можно открыть обращение и ответить без новой ссылки.",
                                 reply_markup=keyboard(APPLY, MY_REQUESTS))
            return
        await state.clear()
        if chat_id is None:
            response = "Обращение уже обработано или в архиве."
        else:
            try:
                await bot.send_message(chat_id, reply_text(draft), link_preview_options={"is_disabled": True})
                response = "Ответ сохранён и отправлен студенту."
            except TelegramAPIError:
                response = "Ответ сохранён в карточке заявки. Telegram не подтвердил доставку уведомления."
    await message.answer(response, reply_markup=keyboard(APPLY, MY_REQUESTS))
