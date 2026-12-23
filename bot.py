import asyncio
import json
import logging
import sqlite3
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from time import time
from uuid import uuid4

from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BotCommand, BotCommandScopeChat, CallbackQuery, Message
from aiogram.utils.token import TokenValidationError

from admin import router as admin_router
from archive import archive_expired, archive_lock
from catalog import category_key
from database import (
    MAX_TICKETS, PROJECT, InsufficientTickets, PerformanceUnavailable, available_tickets, closed_performances,
    expire_payments, initialize, managed_sessions, submit, sync_inventory, sync_performances,
)
from event_creation import CREATE_EVENT
from student import router as student_router
from support import student_router as link_support_router
from ui import APPLY, CANCEL, MY_REQUESTS, REAPPLY, keyboard, summary

SKIP = "Без пожеланий"
CONFIRM = "Подтвердить заявку"
CONFIRM_MEMBERSHIP = "Подтверждаю членство"
MAX_NOTES = 400
PUBLIC_COMMANDS = [
    BotCommand(command="start", description="Открыть главное меню"),
    BotCommand(command="help", description="Показать список команд"),
    BotCommand(command="my", description="Посмотреть свои заявки"),
    BotCommand(command="myapproved", description="Посмотреть свои одобренные заявки"),
    BotCommand(command="link", description="Сообщить о проблеме со ссылкой"),
    BotCommand(command="ask", description="Задать вопрос по заявке"),
    BotCommand(command="myid", description="Показать ваш Telegram ID"),
    BotCommand(command="cancel", description="Отменить текущее действие"),
]
ADMIN_COMMANDS = [
    BotCommand(command="queue", description="Показать новые заявки"),
    BotCommand(command="approved", description="Показать одобренные заявки по сеансам"),
    BotCommand(command="events", description="Посмотреть и закрыть сеанс"),
    BotCommand(command="newevent", description="Создать сеанс и указать запас билетов"),
    BotCommand(command="request", description="Открыть заявку по номеру"),
    BotCommand(command="support", description="Посмотреть обращения студентов"),
    BotCommand(command="report", description="Получить сводку для администрации"),
]

router = Router()
router.message.filter(F.chat.type == "private")


class Application(StatesGroup):
    membership = State()
    theater = State()
    show = State()
    performance = State()
    category = State()
    quantity = State()
    notes = State()
    confirmation = State()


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


def session_details(session) -> tuple[list[str], int | None]:
    if isinstance(session, list):
        return session, None
    if not isinstance(session, dict) or not isinstance(session.get("ends_at"), str):
        raise ValueError("Укажите дату окончания сеанса.")
    end = datetime.fromisoformat(session["ends_at"])
    if end.utcoffset() is None:
        raise ValueError("Укажите часовой пояс окончания сеанса.")
    return session.get("categories"), int(end.timestamp())


def valid_catalog(branch: object, depth: int = 3) -> bool:
    if depth == 0:
        try:
            categories, _ = session_details(branch)
        except (ValueError, OverflowError, OSError):
            return False
        if not isinstance(categories, list) or not categories or not all(
            isinstance(label, str) and 0 < len(label) <= 100 and label != CANCEL
            for label in categories
        ):
            return False
        if len({category_key(label) for label in categories}) != len(categories):
            return False
        if isinstance(branch, dict) and "capacity" in branch:
            slots = branch["capacity"]
            return isinstance(slots, dict) and slots.keys() == set(categories) and all(
                type(capacity) is int and 0 <= capacity <= 10000 for capacity in slots.values()
            )
        return True
    return isinstance(branch, dict) and bool(branch) and all(
        0 < len(label) <= 100 and label != CANCEL and valid_catalog(children, depth - 1)
        for label, children in branch.items()
    )


def open_performances(performances: dict, theater: str, show: str, closed: set[tuple[str, str, str]]) -> dict:
    now = int(time())
    return {
        performance: session for performance, session in performances.items()
        if (theater, show, performance) not in closed
        and ((end := session_details(session)[1]) is None or end > now)
    }


def current_catalog(base: dict) -> dict:
    catalog = {theater: {show: dict(seances) for show, seances in shows.items()} for theater, shows in base.items()}
    received = set()
    for row in managed_sessions():
        performances = catalog.setdefault(row["theater"], {}).setdefault(row["show"], {})
        key = row["theater"], row["show"], row["performance"]
        if key not in received:
            performances[row["performance"]] = {
                "categories": [],
                "ends_at": datetime.fromtimestamp(row["ends_at"], timezone.utc).isoformat(),
            }
            received.add(key)
        performances[row["performance"]]["categories"].append(row["label"])
    return catalog


async def archive_loop() -> None:
    while True:
        try:
            async with archive_lock:
                await asyncio.to_thread(expire_payments)
                count = await asyncio.to_thread(archive_expired)
            if count:
                logging.info("Заявок перенесено в архив: %d", count)
        except (sqlite3.Error, OSError, RuntimeError) as error:
            logging.warning("Архивация отложена: %s", error)
        await asyncio.sleep(60)


async def register_commands(bot: Bot, admin_ids: set[int]) -> None:
    try:
        await bot.set_my_commands(PUBLIC_COMMANDS)
    except TelegramAPIError as error:
        logging.warning("Меню команд Telegram не обновлено: %s", type(error).__name__)
    updated = 0
    for user_id in sorted(admin_ids):
        try:
            await bot.set_my_commands(
                PUBLIC_COMMANDS + ADMIN_COMMANDS, scope=BotCommandScopeChat(chat_id=user_id)
            )
            updated += 1
        except TelegramAPIError as error:
            logging.warning("Служебное меню Telegram не обновлено: %s", type(error).__name__)
    logging.info("Обновлено служебных меню Telegram: %d", updated)


@router.message(CommandStart())
async def start(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Здесь можно подать заявку на билеты.", reply_markup=keyboard(APPLY, MY_REQUESTS))


@router.message(Command("myid"))
async def my_id(message: Message) -> None:
    if message.from_user:
        await message.answer(f"Ваш Telegram ID — {message.from_user.id}")


@router.message(Command("help"))
async def help_commands(message: Message, admin_ids: set[int]) -> None:
    is_admin = message.from_user is not None and message.from_user.id in admin_ids
    commands = PUBLIC_COMMANDS + (ADMIN_COMMANDS if is_admin else [])
    lines = [f"/{item.command} — {item.description}" for item in commands]
    if is_admin:
        lines.append("\nПример открытия по номеру — /request 1.")
    lines.append("\nПо всем техническим проблемам и предложениям по сотрудничеству пишите https://t.me/tovarich_kek")
    await message.answer("\n".join(lines), link_preview_options={"is_disabled": True})


@router.message(Command("queue", "request", "approved", "events", "newevent", "support", "report"))
async def restricted_command(message: Message) -> None:
    await message.answer("Очередь и карточки заявок доступны активистам.")


@router.callback_query(
    F.data.startswith("request:") | F.data.startswith("adminview:") | F.data.startswith("report:")
    | F.data.startswith("support:") | (F.data == CREATE_EVENT)
)
async def restricted_action(callback: CallbackQuery) -> None:
    await callback.answer("Откройте карточку из своего служебного меню.", show_alert=True)


@router.message(Command("cancel"))
@router.message(F.text == CANCEL)
async def cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Текущее действие отменено.", reply_markup=keyboard(APPLY, MY_REQUESTS))


@router.message(StateFilter(None), F.text == APPLY)
async def begin_application(message: Message, state: FSMContext) -> None:
    await state.set_data({"submission_id": uuid4().hex})
    await state.set_state(Application.membership)
    await message.answer(
        "Подтвердите членство в профсоюзе. Это тестовый шаг, отметка сохраняется со слов студента.",
        reply_markup=keyboard(CONFIRM_MEMBERSHIP, CANCEL),
    )


@router.message(Application.membership, F.text == CONFIRM_MEMBERSHIP)
async def choose_theater(message: Message, state: FSMContext, catalog: dict) -> None:
    catalog = current_catalog(catalog)
    closed = closed_performances()
    theaters = [
        theater for theater, shows in catalog.items()
        if any(open_performances(performances, theater, show, closed) for show, performances in shows.items())
    ]
    if not theaters:
        await state.clear()
        await message.answer("Сейчас в афише нет предстоящих сеансов.", reply_markup=keyboard(APPLY, MY_REQUESTS))
        return
    await state.update_data(membership_confirmed=True)
    await state.set_state(Application.theater)
    await message.answer("Выберите театр.", reply_markup=keyboard(*theaters, CANCEL))


@router.message(Application.membership)
async def remind_membership(message: Message) -> None:
    await message.answer("Выберите «Подтверждаю членство» или «Отменить заполнение».")


@router.callback_query(F.data == REAPPLY, F.message.chat.type == "private")
async def apply_again(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    if isinstance(callback.message, Message):
        await begin_application(callback.message, state)


@router.message(Application.theater)
async def choose_show(message: Message, state: FSMContext, catalog: dict) -> None:
    catalog = current_catalog(catalog)
    theater = message.text
    if theater not in catalog:
        await message.answer("Выберите театр кнопкой под полем ввода.")
        return
    closed = closed_performances()
    available = [
        show for show, performances in catalog[theater].items()
        if open_performances(performances, theater, show, closed)
    ]
    if not available:
        await message.answer("У этого театра сейчас нет предстоящих сеансов. Выберите другой театр.")
        return
    await state.update_data(theater=theater)
    await state.set_state(Application.show)
    await message.answer("Выберите спектакль.", reply_markup=keyboard(*available, CANCEL))


@router.message(Application.show)
async def choose_performance(message: Message, state: FSMContext, catalog: dict) -> None:
    theater = (await state.get_data())["theater"]
    shows = current_catalog(catalog).get(theater, {})
    show = message.text
    if show not in shows:
        await message.answer("Выберите спектакль кнопкой.")
        return
    performances = open_performances(shows[show], theater, show, closed_performances())
    if not performances:
        await message.answer("Сеансы этого спектакля уже завершились. Выберите другой спектакль.")
        return
    await state.update_data(show=show)
    await state.set_state(Application.performance)
    await message.answer("Выберите сеанс.", reply_markup=keyboard(*performances, CANCEL))


@router.message(Application.performance)
async def choose_category(message: Message, state: FSMContext, catalog: dict, demo_catalog: bool = False) -> None:
    draft = await state.get_data()
    theater, show = draft["theater"], draft["show"]
    all_sessions = current_catalog(catalog).get(theater, {}).get(show, {})
    performances = open_performances(all_sessions, theater, show, closed_performances())
    performance = message.text
    if performance not in performances:
        await message.answer("Выберите сеанс кнопкой.")
        return
    categories, end = session_details(performances[performance])
    stock = available_tickets((theater, show, performance), categories)
    offered = [category for category, remaining in stock.items() if remaining != 0]
    if not offered:
        await message.answer("Свободных билетов на этот сеанс пока нет. Выберите другой сеанс.")
        return
    await state.update_data(performance=performance, ends_at=end, categories=categories)
    await state.set_state(Application.category)
    prompt = "Выберите категорию мест. Наличие билетов уточняется при обработке заявки."
    if demo_catalog and theater in catalog and show in catalog[theater] and performance in catalog[theater][show]:
        prompt += "\nЦены демонстрационные."
    availability = [f"{category} — доступно {stock[category]}" for category in offered if stock[category] is not None]
    if availability:
        prompt += "\n\n" + "\n".join(availability)
    await message.answer(prompt, reply_markup=keyboard(*offered, CANCEL))


@router.message(Application.category)
async def choose_quantity(message: Message, state: FSMContext) -> None:
    draft = await state.get_data()
    category = message.text
    if category not in draft["categories"]:
        await message.answer("Выберите категорию кнопкой.")
        return
    seance = draft["theater"], draft["show"], draft["performance"]
    remaining = available_tickets(seance, [category])[category]
    if remaining == 0:
        await message.answer("Эта категория уже распродана. Выберите другую категорию или начните заново через /start.")
        return
    maximum = MAX_TICKETS if remaining is None else min(remaining, MAX_TICKETS)
    await state.update_data(category=category)
    await state.set_state(Application.quantity)
    await message.answer(
        f"Сколько билетов нужно? Введите число от 1 до {maximum}.",
        reply_markup=keyboard(*(str(n) for n in range(1, min(maximum, 4) + 1)), CANCEL),
    )


@router.message(Application.quantity)
async def ask_notes(message: Message, state: FSMContext) -> None:
    draft = await state.get_data()
    seance = draft["theater"], draft["show"], draft["performance"]
    category = draft["category"]
    remaining = available_tickets(seance, [category])[category]
    if remaining == 0:
        await state.set_state(Application.category)
        await message.answer("Эта категория распродана. Выберите другую.",
                             reply_markup=keyboard(*(label for label in draft["categories"] if label != category), CANCEL))
        return
    maximum = MAX_TICKETS if remaining is None else min(remaining, MAX_TICKETS)
    try:
        quantity = int(message.text or "")
        if not 1 <= quantity <= maximum:
            raise ValueError
    except ValueError:
        await message.answer(f"Введите целое число от 1 до {maximum}.")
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
    draft = await state.get_data()
    if draft["ends_at"] is not None and draft["ends_at"] <= int(time()):
        await state.clear()
        await message.answer("Этот сеанс уже завершился. Выберите другой.", reply_markup=keyboard(APPLY, MY_REQUESTS))
        return
    if message.from_user:
        draft.update(display_name=message.from_user.full_name, username=message.from_user.username)
    try:
        number = submit(message.chat.id, draft)
    except InsufficientTickets as error:
        if error.remaining:
            maximum = min(error.remaining, MAX_TICKETS)
            await state.set_state(Application.quantity)
            await message.answer(
                f"Остаток изменился. Введите количество от 1 до {maximum}.",
                reply_markup=keyboard(*(str(n) for n in range(1, min(maximum, 4) + 1)), CANCEL),
            )
        else:
            await state.set_state(Application.category)
            await message.answer("Эта категория распродана. Выберите другую.", reply_markup=keyboard(*draft["categories"], CANCEL))
        return
    except PerformanceUnavailable:
        await state.clear()
        await message.answer("Этот сеанс закрыт. Выберите другой.", reply_markup=keyboard(APPLY, MY_REQUESTS))
        return
    await message.answer(
        f"Заявка #{number} получена и ждёт обработки.", reply_markup=keyboard(APPLY, MY_REQUESTS)
    )
    await state.clear()


@router.message(Application.confirmation)
async def remind_to_confirm(message: Message) -> None:
    await message.answer("Нажмите «Подтвердить заявку» или «Отменить заполнение».")


@router.message()
async def unknown(message: Message) -> None:
    await message.answer("Чтобы открыть меню, отправьте /start.", reply_markup=keyboard(APPLY, MY_REQUESTS))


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
        demo_catalog = not local_catalog.exists()
        catalog = read_json(PROJECT / "catalog.example.json" if demo_catalog else local_catalog)
        if not valid_catalog(catalog):
            raise ValueError("Сверьте структуру афиши с catalog.example.json.")
        bot = Bot(token=token.strip())
    except TokenValidationError:
        raise SystemExit("Проверьте токен в config.local.json.") from None
    except ValueError as error:
        raise SystemExit(str(error)) from None

    initialize()
    sync_performances([
        (theater, show, performance, session_details(session)[1])
        for theater, shows in catalog.items()
        for show, performances in shows.items()
        for performance, session in performances.items()
    ])
    sync_inventory([
        (theater, show, performance, category, capacity)
        for theater, shows in catalog.items()
        for show, performances in shows.items()
        for performance, session in performances.items()
        if isinstance(session, dict)
        for category, capacity in session.get("capacity", {}).items()
    ])
    dispatcher = Dispatcher(catalog=catalog, admin_ids=set(admins), demo_catalog=demo_catalog)
    dispatcher.startup.register(register_commands)
    dispatcher.include_router(admin_router)
    dispatcher.include_router(link_support_router)
    dispatcher.include_router(student_router)
    dispatcher.include_router(router)
    archive_task = asyncio.create_task(archive_loop())
    try:
        await dispatcher.start_polling(bot, handle_as_tasks=False)
    finally:
        archive_task.cancel()
        with suppress(asyncio.CancelledError):
            await archive_task


if __name__ == "__main__":
    asyncio.run(main())
