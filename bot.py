import asyncio
import json
import logging
from pathlib import Path
from uuid import uuid4

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup
from aiogram.utils.token import TokenValidationError

from database import PROJECT, initialize, new_requests, submit

APPLY = "Подать заявку на билеты"
CANCEL = "Отменить заполнение"
SKIP = "Без пожеланий"
CONFIRM = "Подтвердить заявку"
MAX_NOTES = 400

router = Router()
router.message.filter(F.chat.type == "private")


class Application(StatesGroup):
    theater = State()
    show = State()
    performance = State()
    category = State()
    quantity = State()
    notes = State()
    confirmation = State()


def keyboard(*labels: str) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=label)] for label in labels],
        resize_keyboard=True,
    )


def read_json(path: Path) -> dict:
    try:
        document = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise ValueError(f"Файл {path.name} не найден. Проверьте шаги в README.md.") from None
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError(f"Проверьте формат JSON в файле {path.name}.") from None
    if not isinstance(document, dict):
        raise ValueError(f"Файл {path.name} должен содержать объект JSON.")
    return document


def valid_catalog(branch: object, depth: int = 3) -> bool:
    if depth == 0:
        return isinstance(branch, list) and bool(branch) and all(
            isinstance(label, str) and 0 < len(label) <= 100 and label != CANCEL
            for label in branch
        )
    return isinstance(branch, dict) and bool(branch) and all(
        0 < len(label) <= 100 and label != CANCEL and valid_catalog(children, depth - 1)
        for label, children in branch.items()
    )


def summary(draft: dict) -> str:
    return (
        f"{draft['theater']} · {draft['show']}\n"
        f"{draft['performance']} · {draft['category']}\n"
        f"Билетов — {draft['quantity']}\n"
        f"Пожелания — {draft['notes'] or 'нет'}"
    )


@router.message(CommandStart())
async def start(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Здесь можно подать заявку на билеты.", reply_markup=keyboard(APPLY))


@router.message(Command("myid"))
async def my_id(message: Message) -> None:
    if message.from_user:
        await message.answer(f"Ваш Telegram ID — {message.from_user.id}")


@router.message(Command("queue"))
async def queue(message: Message, command: CommandObject, admin_ids: set[int]) -> None:
    if not message.from_user or message.from_user.id not in admin_ids:
        await message.answer("Очередь доступна активистам.")
        return
    try:
        after = int(command.args or 0)
        if not 0 <= after < 2 ** 63:
            raise ValueError
    except ValueError:
        await message.answer("Введите /queue или /queue с номером последней заявки.")
        return
    page_size = 4
    rows = new_requests(after, page_size + 1)
    if not rows:
        await message.answer("В очереди больше нет заявок.")
        return
    items = [f"Заявка #{row['id']}\n{summary(row)}" for row in rows[:page_size]]
    if len(rows) > page_size:
        items.append(f"Следующие заявки — /queue {rows[page_size - 1]['id']}")
    await message.answer("\n\n".join(items))


@router.message(F.text == CANCEL)
async def cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Заполнение остановлено.", reply_markup=keyboard(APPLY))


@router.message(StateFilter(None), F.text == APPLY)
async def choose_theater(message: Message, state: FSMContext, catalog: dict) -> None:
    await state.set_data({"submission_id": uuid4().hex})
    await state.set_state(Application.theater)
    await message.answer("Выберите театр.", reply_markup=keyboard(*catalog, CANCEL))


@router.message(Application.theater)
async def choose_show(message: Message, state: FSMContext, catalog: dict) -> None:
    theater = message.text
    if theater not in catalog:
        await message.answer("Выберите театр кнопкой под полем ввода.")
        return
    await state.update_data(theater=theater)
    await state.set_state(Application.show)
    await message.answer("Выберите спектакль.", reply_markup=keyboard(*catalog[theater], CANCEL))


@router.message(Application.show)
async def choose_performance(message: Message, state: FSMContext, catalog: dict) -> None:
    shows = catalog[(await state.get_data())["theater"]]
    show = message.text
    if show not in shows:
        await message.answer("Выберите спектакль кнопкой.")
        return
    await state.update_data(show=show)
    await state.set_state(Application.performance)
    await message.answer("Выберите сеанс.", reply_markup=keyboard(*shows[show], CANCEL))


@router.message(Application.performance)
async def choose_category(message: Message, state: FSMContext, catalog: dict) -> None:
    draft = await state.get_data()
    performances = catalog[draft["theater"]][draft["show"]]
    performance = message.text
    if performance not in performances:
        await message.answer("Выберите сеанс кнопкой.")
        return
    await state.update_data(performance=performance)
    await state.set_state(Application.category)
    await message.answer(
        "Выберите категорию мест. Наличие билетов уточняется при обработке заявки.",
        reply_markup=keyboard(*performances[performance], CANCEL),
    )


@router.message(Application.category)
async def choose_quantity(message: Message, state: FSMContext, catalog: dict) -> None:
    draft = await state.get_data()
    categories = catalog[draft["theater"]][draft["show"]][draft["performance"]]
    if message.text not in categories:
        await message.answer("Выберите категорию кнопкой.")
        return
    await state.update_data(category=message.text)
    await state.set_state(Application.quantity)
    await message.answer(
        "Сколько билетов нужно? Введите число от 1 до 10.",
        reply_markup=keyboard("1", "2", "3", "4", CANCEL),
    )


@router.message(Application.quantity)
async def ask_notes(message: Message, state: FSMContext) -> None:
    try:
        quantity = int(message.text or "")
        if not 1 <= quantity <= 10:
            raise ValueError
    except ValueError:
        await message.answer("Введите целое число от 1 до 10.")
        return
    await state.update_data(quantity=quantity)
    await state.set_state(Application.notes)
    await message.answer(
        "Введите пожелания или нажмите «Без пожеланий».", reply_markup=keyboard(SKIP, CANCEL)
    )


@router.message(Application.notes)
async def confirm_details(message: Message, state: FSMContext) -> None:
    notes = (message.text or "").strip()
    if not notes or len(notes) > MAX_NOTES:
        await message.answer(f"Введите текст до {MAX_NOTES} символов или нажмите «Без пожеланий».")
        return
    draft = await state.update_data(notes="" if notes == SKIP else notes)
    await state.set_state(Application.confirmation)
    await message.answer(
        f"Проверьте заявку\n\n{summary(draft)}", reply_markup=keyboard(CONFIRM, CANCEL)
    )


@router.message(Application.confirmation, F.text == CONFIRM)
async def save_application(message: Message, state: FSMContext) -> None:
    number = submit(message.chat.id, await state.get_data())
    await message.answer(
        f"Заявка #{number} получена и ждёт обработки.", reply_markup=keyboard(APPLY)
    )
    await state.clear()


@router.message(Application.confirmation)
async def remind_to_confirm(message: Message) -> None:
    await message.answer("Нажмите «Подтвердить заявку» или «Отменить заполнение».")


@router.message()
async def unknown(message: Message) -> None:
    await message.answer("Чтобы открыть меню, отправьте /start.", reply_markup=keyboard(APPLY))


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        config = read_json(PROJECT / "config.local.json")
        token = config.get("bot_token")
        if not isinstance(token, str) or not token.strip():
            raise ValueError("Добавьте токен в config.local.json.")
        admins = config.get("admin_ids", [])
        if not isinstance(admins, list) or any(type(value) is not int or value <= 0 for value in admins):
            raise ValueError("Поле admin_ids должно содержать список числовых Telegram ID.")
        local_catalog = PROJECT / "catalog.local.json"
        catalog = read_json(local_catalog if local_catalog.exists() else PROJECT / "catalog.example.json")
        if not valid_catalog(catalog):
            raise ValueError("Сверьте структуру афиши с catalog.example.json.")
        bot = Bot(token=token.strip())
    except TokenValidationError:
        raise SystemExit("Проверьте токен в config.local.json.") from None
    except ValueError as error:
        raise SystemExit(str(error)) from None

    initialize()
    dispatcher = Dispatcher(catalog=catalog, admin_ids=set(admins))
    dispatcher.include_router(router)
    await dispatcher.start_polling(bot, handle_as_tasks=False)


if __name__ == "__main__":
    asyncio.run(main())
