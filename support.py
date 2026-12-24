from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject, StateFilter
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from pydantic import Field

from archive import archive_lock
from roles import HasRole, Role
from student import StudentView, application_list, owned_request
from support_store import (
    LinkNoLongerAvailable, answer_case, can_replace_link, get_case, latest_case, open_case, open_case_shows, open_cases,
)
from ui import (
    ADMIN_MENU, CANCEL, MAIN_MENU, PAGE_SIZE, VIEW_SUPPORT, applicant_chat_button, applicant_label,
    keyboard, page_markup, page_title, update_card, valid_http_link,
)

student_router = Router()
student_router.message.filter(F.chat.type == "private", HasRole(Role.STUDENT))
student_router.callback_query.filter(F.message.chat.type == "private", HasRole(Role.STUDENT))
admin_router = Router()
CONFIRM_REPLY = "Отправить ответ"
LINK_BROKEN = "Ссылка не открывается"
LINK_REPLACEMENT = "Запросить новую ссылку"
DESCRIBE_ISSUE = "Описать проблему"
TITLES = {"link": "Проблема со ссылкой", "question": "Вопрос по заявке"}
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


async def begin_issue(message: Message, state: FSMContext, number: int, chat_id: int, kind: str) -> None:
    request = owned_request(number, chat_id)
    if request is None or request["status"] == "cancelled":
        await message.answer("Выберите свою заявку в разделе «Мои заявки».")
        return
    if kind == "link" and not can_replace_link(request):
        await message.answer("Сообщить о ссылке можно из своей актуальной одобренной заявки.")
        return
    case = latest_case(number, kind=kind)
    if case and case["answer"] is None:
        await message.answer(f"Обращение #{case['id']} такого типа уже ждёт ответа.")
        return
    await state.set_data({"request_number": number, "kind": kind})
    await state.set_state(LinkIssue.description)
    if kind == "link":
        await message.answer(
            f"Что случилось со ссылкой в заявке #{number}? Выберите вариант или напишите своими словами.",
            reply_markup=keyboard(LINK_BROKEN, LINK_REPLACEMENT, DESCRIBE_ISSUE, CANCEL),
        )
    else:
        await message.answer(f"Напишите вопрос по заявке #{number}. Вам ответят здесь.",
                             reply_markup=keyboard(CANCEL))


@student_router.message(Command("link", "ask"))
async def request_link_help(message: Message, state: FSMContext, command: CommandObject) -> None:
    kind = "link" if command.command == "link" else "question"
    if not command.args:
        text, markup = application_list(message.chat.id, 0)
        await message.answer(
            f"Откройте нужную заявку и нажмите «{TITLES[kind]}».\n\n{text}",
            reply_markup=markup,
        )
        return
    try:
        number = int(command.args.strip().removeprefix("#"))
        if not 1 <= number < 2**63:
            raise ValueError
    except ValueError:
        await message.answer(f"Укажите номер заявки, например /{command.command} 1.")
        return
    await begin_issue(message, state, number, message.chat.id, kind)


@student_router.callback_query(StudentView.filter(F.view.in_({"link_issue", "ask"})))
async def issue_from_card(callback: CallbackQuery, callback_data: StudentView, state: FSMContext) -> None:
    await callback.answer()
    if isinstance(callback.message, Message):
        kind = "link" if callback_data.view == "link_issue" else "question"
        await begin_issue(callback.message, state, callback_data.number, callback.from_user.id, kind)


@student_router.message(LinkIssue.description, plain_text)
async def submit_issue(message: Message, state: FSMContext) -> None:
    description = message.text.strip()
    if not 1 <= len(description) <= MAX_MESSAGE:
        await message.answer(f"Опишите проблему текстом до {MAX_MESSAGE} символов.")
        return
    draft = await state.get_data()
    if draft["kind"] == "link" and description == DESCRIBE_ISSUE:
        await message.answer("Опишите проблему своими словами. Можно указать, что вы видите при открытии ссылки.",
                             reply_markup=keyboard(CANCEL))
        return
    number = draft["request_number"]
    result = open_case(number, message.chat.id, description, kind=draft["kind"])
    await state.clear()
    if result is None:
        response = "Заявка больше недоступна для этого обращения."
    else:
        case_number, created = result
        response = (
            f"Обращение #{case_number} по заявке #{number} принято. Вам ответят здесь."
            if created else f"Обращение #{case_number} уже ждёт ответа."
        )
    await message.answer(response, reply_markup=MAIN_MENU)


def cases_page(index: int, staff_ids: set[int], show_id: int | None = None):
    rows, index, pages, total = open_cases(index, PAGE_SIZE, show_id=show_id, staff_ids=staff_ids)
    back = button("По спектаклю", "shows") if show_id is None else button("← Спектакли", "shows")
    if not rows:
        return "Открытых обращений пока нет.", InlineKeyboardMarkup(inline_keyboard=[[back]]) if show_id else None
    items = [
        button(f"#{row['id']} · {TITLES[row['kind']]} · {row['show'][:28]} · заявка #{row['request_id']}", "open", row["id"])
        for row in rows
    ]
    title = "Обращения по заявкам" if show_id is None else f"{rows[0]['theater']} · {rows[0]['show']}"
    action = "list" if show_id is None else "by_show"
    return page_title(title, index, pages, total), page_markup(
        items, index, pages, lambda label, page: button(label, action, show_id or 0, page), back,
    )


def shows_page(index: int, staff_ids: set[int]):
    rows, index, pages, total = open_case_shows(index, PAGE_SIZE, staff_ids=staff_ids)
    items = [button(f"{row['show'][:36]} · {row['theater'][:25]}", "by_show", row["id"]) for row in rows]
    title = page_title("Укажите спектакль", index, pages, total) if items else "Спектаклей с открытыми обращениями пока нет."
    return title, page_markup(
        items, index, pages, lambda label, page: button(label, "shows", page=page), button("← Все обращения", "list"),
    )


@admin_router.message(Command("support"))
@admin_router.message(StateFilter(None), F.text == VIEW_SUPPORT)
async def support_queue(message: Message, staff_ids: set[int]) -> None:
    text, markup = cases_page(0, staff_ids)
    await message.answer(text, reply_markup=markup)


@admin_router.callback_query(SupportView.filter(F.action.in_({"list", "shows", "by_show"})))
async def support_page(callback: CallbackQuery, callback_data: SupportView, staff_ids: set[int]) -> None:
    if callback_data.action == "shows":
        text, markup = shows_page(callback_data.page, staff_ids)
    else:
        show_id = callback_data.number if callback_data.action == "by_show" else None
        text, markup = cases_page(callback_data.page, staff_ids, show_id)
    await update_card(callback, text, markup)


@admin_router.callback_query(SupportView.filter(F.action == "open"))
async def show_case(callback: CallbackQuery, callback_data: SupportView, staff_ids: set[int]) -> None:
    case = get_case(callback_data.number)
    if case is None or case["answered_at"] is not None or case["chat_id"] in staff_ids:
        await callback.answer("Обращение больше недоступно в очереди.", show_alert=True)
        return
    text = (
        f"{TITLES[case['kind']]} · обращение #{case['id']} к заявке #{case['request_id']}\n"
        f"{case['theater']} · {case['show']} · {case['performance']}\n\n{case['description']}"
    )
    text += f"\n\n{applicant_label(case)}\nКарточка заявки — /request {case['request_id']}"
    actions = [[button("Дать новую ссылку", "replace", case["id"])]] if case["kind"] == "link" else []
    answer_label = "Ответить без новой ссылки" if case["kind"] == "link" else "Ответить"
    navigation = [button("← Все обращения", "list")]
    if case["performance_id"] is not None:
        navigation.append(button("К спектаклю", "by_show", case["performance_id"]))
    actions.append([button(answer_label, "reply", case["id"])])
    if chat_button := applicant_chat_button(case):
        actions.append([chat_button])
    markup = InlineKeyboardMarkup(inline_keyboard=actions + [navigation])
    await update_card(callback, text, markup)


@admin_router.callback_query(SupportView.filter(F.action.in_({"replace", "reply"})))
async def start_reply(callback: CallbackQuery, callback_data: SupportView, state: FSMContext, staff_ids: set[int]) -> None:
    case = get_case(callback_data.number)
    if case is None or case["answered_at"] is not None or case["chat_id"] in staff_ids:
        await callback.answer("Обращение больше недоступно в очереди.", show_alert=True)
        return
    if callback_data.action == "replace" and case["kind"] != "link":
        await callback.answer("На вопрос можно отправить текстовый ответ.", show_alert=True)
        return
    await callback.answer()
    if isinstance(callback.message, Message):
        applicant = applicant_label(case)
        await state.set_data({
            "case_number": case["id"], "request_number": case["request_id"], "link": None, "applicant": applicant,
        })
        replacing = callback_data.action == "replace"
        await state.set_state(SupportReply.link if replacing else SupportReply.answer)
        prompt = "Отправьте новую ссылку." if replacing else "Напишите ответ студенту."
        await callback.message.answer(f"{prompt}\n\n{applicant}", reply_markup=keyboard(CANCEL))


@admin_router.message(SupportReply.link, plain_text)
async def capture_link(message: Message, state: FSMContext) -> None:
    link = message.text.strip()
    if not valid_http_link(link):
        await message.answer("Введите одну ссылку, начинающуюся с https:// или http://.")
        return
    draft = await state.update_data(link=link)
    await state.set_state(SupportReply.answer)
    await message.answer(f"Напишите короткий комментарий студенту.\n\n{draft['applicant']}")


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
        f"Проверьте ответ\n{draft['applicant']}\n\n{reply_text(draft)}", reply_markup=keyboard(CONFIRM_REPLY, CANCEL),
        link_preview_options={"is_disabled": True},
    )


@admin_router.message(SupportReply.confirm, F.text == CONFIRM_REPLY)
async def send_reply(message: Message, state: FSMContext, bot: Bot, staff_ids: set[int]) -> None:
    draft = await state.get_data()
    async with archive_lock:
        case = get_case(draft["case_number"])
        if case is not None and case["chat_id"] in staff_ids:
            await state.clear()
            await message.answer("Обращение больше недоступно в очереди.", reply_markup=ADMIN_MENU)
            return
        try:
            chat_id = answer_case(draft["case_number"], message.from_user.id, draft["answer"], draft["link"])
        except LinkNoLongerAvailable:
            await state.clear()
            await message.answer("Заявка уже закрыта. Можно открыть обращение и ответить без новой ссылки.",
                                 reply_markup=ADMIN_MENU)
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
    await message.answer(response, reply_markup=ADMIN_MENU)
