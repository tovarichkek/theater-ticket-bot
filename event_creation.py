from datetime import datetime
from time import time

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from pydantic import Field

from catalog import category_key
from database import create_event, event_theaters, get_performance, update_event_info
from event_info import MOSCOW, event_time
from ui import ADMIN_MENU, CANCEL, PAGE_SIZE, keyboard, page_markup, page_title, update_card

CREATE_EVENT = "admin_create_event"
CONFIRM_EVENT = "Создать сеанс"
SKIP_EVENT_INFO = "Пропустить"
EVENT_TIME_ENTRY = "%d.%m.%Y %H:%M"
EVENT_TIME_LABEL = "%d.%m.%Y, %H:%M МСК"
TIMES_PROMPT = (
    "Пришлите начало и окончание спектакля одним сообщением.\n"
    "Первая строка — начало, вторая — окончание. Время по Москве.\n\n"
    "Пример\n15.01.2027 19:00\n15.01.2027 22:00"
)
SHOW_PROMPT = "Введите название спектакля."
router = Router()


class EventDraft(StatesGroup):
    theater = State()
    show = State()
    times = State()
    description = State()
    photo = State()
    capacities = State()
    confirm = State()


class EditEventInfo(CallbackData, prefix="event_info"):
    number: int = Field(gt=0, lt=2**63)


class TheaterPicker(CallbackData, prefix="event_theater"):
    action: str
    number: int = Field(default=0, ge=0, lt=2**63)
    page: int = Field(default=0, ge=0, lt=2**31)


def theater_picker_button(text: str, action: str, number: int = 0, page: int = 0) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=TheaterPicker(action=action, number=number, page=page).pack())


def theaters_for_creation(index: int):
    rows, index, pages, total = event_theaters(index, PAGE_SIZE, include_closed=True)
    cancel = theater_picker_button("Отменить создание", "cancel")
    items = [theater_picker_button(row["theater"], "choose", row["id"]) for row in rows]
    title = page_title("Выберите театр или введите название нового", index, pages, total) if rows else "Введите название театра."
    return title, page_markup(items, index, pages, lambda text, page: theater_picker_button(text, "page", page=page), cancel)


async def begin(message: Message, state: FSMContext) -> None:
    await state.set_data({})
    await state.set_state(EventDraft.theater)
    text, markup = theaters_for_creation(0)
    await message.answer(text, reply_markup=markup)


@router.message(Command("newevent"))
async def newevent(message: Message, state: FSMContext) -> None:
    await begin(message, state)


@router.callback_query(F.data == CREATE_EVENT)
async def create_from_menu(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    if isinstance(callback.message, Message):
        await begin(callback.message, state)


@router.callback_query(EventDraft.theater, TheaterPicker.filter(F.action == "page"))
async def theater_page(callback: CallbackQuery, callback_data: TheaterPicker) -> None:
    text, markup = theaters_for_creation(callback_data.page)
    await update_card(callback, text, markup)


@router.callback_query(EventDraft.theater, TheaterPicker.filter(F.action == "choose"))
async def reuse_theater(callback: CallbackQuery, callback_data: TheaterPicker, state: FSMContext) -> None:
    event = get_performance(callback_data.number)
    if event is None:
        await callback.answer("Театр больше недоступен. Введите название вручную.", show_alert=True)
        return
    await callback.answer()
    if isinstance(callback.message, Message):
        await state.update_data(theater=event["theater"])
        await state.set_state(EventDraft.show)
        await callback.message.answer(f"Театр — {event['theater']}\n\n{SHOW_PROMPT}", reply_markup=keyboard(CANCEL))


@router.callback_query(EventDraft.theater, TheaterPicker.filter(F.action == "cancel"))
async def cancel_theater(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.clear()
    if isinstance(callback.message, Message):
        await callback.message.answer("Создание сеанса отменено.", reply_markup=ADMIN_MENU)


@router.callback_query(EditEventInfo.filter())
async def edit_event_info(callback: CallbackQuery, callback_data: EditEventInfo, state: FSMContext) -> None:
    event = get_performance(callback_data.number)
    if event is None or event["closed_at"] is not None or (event["ends_at"] is not None and event["ends_at"] <= time()):
        await callback.answer("Сеанс уже недоступен.", show_alert=True)
        return
    await callback.answer()
    if isinstance(callback.message, Message):
        await state.set_data({
            "edit_number": event["id"], "description": event["description"], "photo_id": event["photo_id"],
        })
        await prompt_description(callback.message, state)


plain_input = F.text & ~F.text.startswith("/") & (F.text != CANCEL)
stage_prompts = {
    EventDraft.theater.state: ("theater", EventDraft.show, SHOW_PROMPT),
    EventDraft.show.state: ("show", EventDraft.times, TIMES_PROMPT),
}


@router.message(EventDraft.theater, plain_input)
@router.message(EventDraft.show, plain_input)
async def record_label(message: Message, state: FSMContext) -> None:
    text = message.text.strip()
    if not 1 <= len(text) <= 100 or "\n" in text:
        await message.answer("Введите одну строку длиной до 100 символов.")
        return
    field, next_step, prompt = stage_prompts[await state.get_state()]
    await state.update_data({field: text})
    await state.set_state(next_step)
    await message.answer(prompt, reply_markup=keyboard(CANCEL))


def entered_event_time(text: str) -> datetime:
    try:
        return datetime.strptime(text, EVENT_TIME_ENTRY).replace(tzinfo=MOSCOW)
    except ValueError:
        return event_time(text)


@router.message(EventDraft.times, plain_input)
async def record_times(message: Message, state: FSMContext) -> None:
    try:
        start_line, end_line = (line.strip() for line in message.text.splitlines() if line.strip())
        start, end = entered_event_time(start_line), entered_event_time(end_line)
        starts_at, ends_at = int(start.timestamp()), int(end.timestamp())
    except (ValueError, OSError, OverflowError):
        await message.answer(TIMES_PROMPT)
        return
    if starts_at <= time() or ends_at <= starts_at:
        await message.answer("Начало должно быть в будущем, а окончание — позже начала.\n\n" + TIMES_PROMPT)
        return
    await state.update_data(
        starts_at=starts_at, ends_at=ends_at, seance=start.strftime(EVENT_TIME_LABEL), end_label=end.strftime(EVENT_TIME_LABEL),
    )
    await prompt_description(message, state)


async def prompt_description(message: Message, state: FSMContext) -> None:
    await state.set_state(EventDraft.description)
    await message.answer(
        "Введите описание спектакля для афиши или нажмите «Пропустить». При редактировании пропуск сохраняет описание.",
        reply_markup=keyboard(SKIP_EVENT_INFO, CANCEL),
    )


@router.message(EventDraft.description, plain_input)
async def record_description(message: Message, state: FSMContext) -> None:
    description = message.text.strip()
    if not description or len(description.encode("utf-16-le")) > 1000:
        await message.answer("Введите описание до 500 символов или нажмите «Пропустить».")
        return
    if description != SKIP_EVENT_INFO:
        await state.update_data(description=description)
    await state.set_state(EventDraft.photo)
    await message.answer(
        "Пришлите фото для афиши или нажмите «Пропустить». При редактировании пропуск сохраняет фото.",
        reply_markup=keyboard(SKIP_EVENT_INFO, CANCEL),
    )


@router.message(EventDraft.photo, F.photo | (F.text == SKIP_EVENT_INFO))
async def record_photo(message: Message, state: FSMContext) -> None:
    if message.photo:
        await state.update_data(photo_id=message.photo[-1].file_id)
    draft = await state.get_data()
    if "edit_number" in draft:
        saved = update_event_info(draft["edit_number"], draft.get("description"), draft.get("photo_id"))
        await state.clear()
        await message.answer(
            "Фото и описание сохранены. Откройте /events." if saved else "Сеанс уже недоступен.",
            reply_markup=ADMIN_MENU,
        )
        return
    await state.set_state(EventDraft.capacities)
    await message.answer(
        "Укажите категорию, запас, цену для члена и цену для остальных в рублях. Каждая категория с новой строки.\n\n"
        "Партер | 12 | 1500 | 2000\nБалкон | 8 | 900 | 1200"
    )


@router.message(EventDraft.photo, F.document | plain_input)
async def request_photo(message: Message) -> None:
    await message.answer("Пришлите изображение как фото или нажмите «Пропустить».")


def parse_capacities(text: str) -> tuple[dict[str, int], dict[str, tuple[int, int]]]:
    lines = [line for line in text.splitlines() if line.strip()]
    if not 1 <= len(lines) <= 20:
        raise ValueError
    capacities = {}
    prices = {}
    keys = set()
    for line in lines:
        label, amount, member, regular = (part.strip() for part in line.rsplit("|", 3))
        capacity = int(amount)
        member_price, regular_price = int(member), int(regular)
        key = category_key(label)
        if not 1 <= len(label) <= 100 or label == CANCEL or not key or key in keys or not 1 <= capacity <= 10000:
            raise ValueError
        if not all(0 <= price <= 1_000_000_000 for price in (member_price, regular_price)):
            raise ValueError
        capacities[label] = capacity
        prices[label] = member_price, regular_price
        keys.add(key)
    return capacities, prices


@router.message(EventDraft.capacities, plain_input)
async def record_capacities(message: Message, state: FSMContext) -> None:
    try:
        capacities, prices = parse_capacities(message.text)
    except ValueError:
        await message.answer("Введите до 20 категорий в формате «Партер | 12 | 1500 | 2000». Цены в целых рублях.")
        return
    draft = await state.update_data(capacities=capacities, prices=prices)
    await state.set_state(EventDraft.confirm)
    places = "\n".join(
        f"{label} — {count} бил., цены {draft['prices'][label][0]} ₽ для членов и {draft['prices'][label][1]} ₽ для остальных"
        for label, count in draft["capacities"].items()
    )
    await message.answer(
        f"{draft['theater']}\n{draft['show']} · {draft['seance']}\n"
        f"Окончание — {draft['end_label']}\n\n{places}",
        reply_markup=keyboard(CONFIRM_EVENT, CANCEL),
    )


@router.message(EventDraft.confirm, F.text == CONFIRM_EVENT)
async def confirm_event(message: Message, state: FSMContext) -> None:
    draft = await state.get_data()
    if draft["starts_at"] <= int(time()):
        await state.clear()
        await message.answer("Время начала уже прошло. Создайте новый сеанс через /newevent.")
        return
    result = create_event(
        draft["theater"], draft["show"], draft["seance"], draft["ends_at"], draft["capacities"],
        message.from_user.id, prices=draft["prices"], starts_at=draft["starts_at"],
        description=draft.get("description"), photo_id=draft.get("photo_id"),
    )
    await state.clear()
    if result is None:
        await message.answer("Такой сеанс уже есть. Откройте /events.", reply_markup=ADMIN_MENU)
    else:
        await message.answer(f"Сеанс #{result} создан и появился в афише. Открыть список — /events.",
                             reply_markup=ADMIN_MENU)
