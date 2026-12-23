from datetime import datetime
from time import time

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from catalog import category_key
from database import create_event
from ui import APPLY, CANCEL, MY_REQUESTS, keyboard

CREATE_EVENT = "admin_create_event"
CONFIRM_EVENT = "Создать сеанс"
router = Router()


class EventDraft(StatesGroup):
    theater = State()
    show = State()
    seance = State()
    end = State()
    capacities = State()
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
        "Укажите категории и общее число билетов. Каждая категория с новой строки.\n\n"
        "Партер | 12\nБалкон | 8"
    )


def parse_capacities(text: str) -> dict[str, int]:
    lines = [line for line in text.splitlines() if line.strip()]
    if not 1 <= len(lines) <= 20:
        raise ValueError
    capacities = {}
    keys = set()
    for line in lines:
        label, amount = (part.strip() for part in line.rsplit("|", 1))
        capacity = int(amount)
        key = category_key(label)
        if not 1 <= len(label) <= 100 or label == CANCEL or not key or key in keys or not 1 <= capacity <= 10000:
            raise ValueError
        capacities[label] = capacity
        keys.add(key)
    return capacities


@router.message(EventDraft.capacities, plain_input)
async def record_capacities(message: Message, state: FSMContext) -> None:
    try:
        capacities = parse_capacities(message.text)
    except ValueError:
        await message.answer("Введите до 20 разных категорий в формате «Партер | 12». Количество от 1 до 10000.")
        return
    draft = await state.update_data(capacities=capacities)
    await state.set_state(EventDraft.confirm)
    places = "\n".join(f"{label} — {capacity} бил." for label, capacity in capacities.items())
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
    result = create_event(
        draft["theater"], draft["show"], draft["seance"], draft["ends_at"], draft["capacities"], message.from_user.id,
    )
    await state.clear()
    if result is None:
        await message.answer("Такой сеанс уже есть. Откройте /events.", reply_markup=keyboard(APPLY, MY_REQUESTS))
    else:
        await message.answer(f"Сеанс #{result} создан и появился в афише. Открыть список — /events.",
                             reply_markup=keyboard(APPLY, MY_REQUESTS))
