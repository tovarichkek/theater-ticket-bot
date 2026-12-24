import sqlite3
from datetime import datetime
from pathlib import PurePath
from time import time

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from catalog import category_key
from database import create_event, known_ticket_file
from ui import APPLY, CANCEL, MY_REQUESTS, keyboard

CREATE_EVENT = "admin_create_event"
CONFIRM_EVENT = "Создать сеанс"
CONTINUE_UPLOAD = "Продолжить"
MAX_FILE_SIZE = 50 * 1024 * 1024
router = Router()


class EventDraft(StatesGroup):
    theater = State()
    show = State()
    seance = State()
    end = State()
    capacities = State()
    tickets = State()
    confirm = State()


async def begin(message: Message, state: FSMContext) -> None:
    await state.set_data({})
    await state.set_state(EventDraft.theater)
    await message.answer("Введите название театра.", reply_markup=keyboard(CANCEL))


@router.message(Command("newevent"))
async def newevent(message: Message, state: FSMContext) -> None:
    await begin(message, state)


@router.callback_query(F.data == CREATE_EVENT)
async def create_from_menu(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    if isinstance(callback.message, Message):
        await begin(callback.message, state)


plain_input = F.text & ~F.text.startswith("/") & (F.text != CANCEL)
stage_prompts = {
    EventDraft.theater.state: ("theater", EventDraft.show, "Введите название спектакля."),
    EventDraft.show.state: ("show", EventDraft.seance, "Введите дату и время начала для афиши, например «15 января 2027, 19:00»."),
    EventDraft.seance.state: ("seance", EventDraft.end, "Введите дату и время окончания с часовым поясом, например 2027-01-15T22:00+03:00."),
}


@router.message(EventDraft.theater, plain_input)
@router.message(EventDraft.show, plain_input)
@router.message(EventDraft.seance, plain_input)
async def record_label(message: Message, state: FSMContext) -> None:
    text = message.text.strip()
    if not 1 <= len(text) <= 100 or "\n" in text:
        await message.answer("Введите одну строку длиной до 100 символов.")
        return
    field, next_step, prompt = stage_prompts[await state.get_state()]
    await state.update_data({field: text})
    await state.set_state(next_step)
    await message.answer(prompt)


@router.message(EventDraft.end, plain_input)
async def record_end(message: Message, state: FSMContext) -> None:
    try:
        end = datetime.fromisoformat(message.text.strip())
        if end.utcoffset() is None or end.timestamp() <= time():
            raise ValueError
    except (ValueError, OSError, OverflowError):
        await message.answer("Укажите будущее время окончания с часовым поясом, например 2027-01-15T22:00+03:00.")
        return
    await state.update_data(ends_at=int(end.timestamp()), end_label=end.isoformat(timespec="minutes"))
    await state.set_state(EventDraft.capacities)
    await message.answer(
        "Укажите категорию, запас, цену для члена и цену для остальных в рублях. Каждая категория с новой строки.\n\n"
        "Партер | 12 | 1500 | 2000\nБалкон | 8 | 900 | 1200"
    )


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
    draft = await state.update_data(capacities=capacities, prices=prices, files={label: [] for label in capacities}, category_index=0)
    await state.set_state(EventDraft.tickets)
    await prompt_files(message, draft)


async def prompt_files(message: Message, draft: dict) -> None:
    category = list(draft["capacities"])[draft["category_index"]]
    quantity = draft["capacities"][category]
    await message.answer(
        f"Загрузите билеты категории «{category}» — {quantity} файлов. Один PDF или PNG на билет. "
        "Можно отправить несколько файлов сразу. После загрузки всей категории нажмите «Продолжить».",
        reply_markup=keyboard(CONTINUE_UPLOAD, CANCEL),
    )


@router.message(EventDraft.tickets, F.document | F.photo)
async def collect_ticket_file(message: Message, state: FSMContext) -> None:
    uploaded = message.document or message.photo[-1]
    if message.document and PurePath(uploaded.file_name or "").suffix.lower() not in {".pdf", ".png"}:
        await message.answer("Пришлите PDF или PNG. Для PNG в исходном качестве отправьте изображение файлом.")
        return
    if uploaded.file_size is not None and uploaded.file_size > MAX_FILE_SIZE:
        await message.answer("Каждый билет должен быть файлом до 50 МБ.")
        return
    draft = await state.get_data()
    category = list(draft["capacities"])[draft["category_index"]]
    files = draft["files"]
    expected = draft["capacities"][category]
    if len(files[category]) >= expected:
        await message.answer("Билеты этой категории загружены. Нажмите «Продолжить».")
        return
    unique_id = uploaded.file_unique_id
    if known_ticket_file(unique_id) or any(file["unique_id"] == unique_id for group in files.values() for file in group):
        await message.answer("Этот файл уже загружен. Пришлите следующий билет.")
        return
    files[category].append({
        "file_id": uploaded.file_id, "unique_id": unique_id, "kind": "document" if message.document else "photo",
    })
    await state.update_data(files=files)
    uploaded_count = len(files[category])
    if uploaded_count in {1, expected} or uploaded_count % 10 == 0:
        await message.answer(f"«{category}» — получено {uploaded_count} из {expected}.")


@router.message(EventDraft.tickets, F.text == CONTINUE_UPLOAD)
async def next_ticket_category(message: Message, state: FSMContext) -> None:
    draft = await state.get_data()
    index = draft["category_index"]
    category = list(draft["capacities"])[index]
    missing = draft["capacities"][category] - len(draft["files"][category])
    if missing:
        await message.answer(f"Для категории «{category}» осталось загрузить файлов: {missing}.")
        return
    if index + 1 < len(draft["capacities"]):
        await prompt_files(message, await state.update_data(category_index=index + 1))
        return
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
    if draft["ends_at"] <= int(time()):
        await state.set_state(EventDraft.end)
        await message.answer("Время окончания уже прошло. Введите будущую дату.", reply_markup=keyboard(CANCEL))
        return
    try:
        result = create_event(
            draft["theater"], draft["show"], draft["seance"], draft["ends_at"], draft["capacities"],
            message.from_user.id, files=draft["files"], prices=draft["prices"],
        )
    except sqlite3.IntegrityError:
        await state.clear()
        await message.answer("Один из файлов уже добавлен в другой сеанс. Начните заново через /newevent.",
                             reply_markup=keyboard(APPLY, MY_REQUESTS))
        return
    await state.clear()
    if result is None:
        await message.answer("Такой сеанс уже есть. Откройте /events.", reply_markup=keyboard(APPLY, MY_REQUESTS))
    else:
        await message.answer(f"Сеанс #{result} создан и появился в афише. Открыть список — /events.",
                             reply_markup=keyboard(APPLY, MY_REQUESTS))
