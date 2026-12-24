import asyncio

from aiogram import F, Router
from aiogram.filters import BaseFilter, Command
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from database import approved_report_rows
from report import report_messages, session_totals
from report_pdf import summary_pdf

router = Router()


class CanReadReports(BaseFilter):
    async def __call__(
        self, event: Message | CallbackQuery, admin_ids: set[int], administration_ids: set[int] | None = None,
    ) -> bool:
        return event.from_user is not None and event.from_user.id in (admin_ids | (administration_ids or set()))


router.message.filter(F.chat.type == "private", CanReadReports())
router.callback_query.filter(F.message.chat.type == "private", CanReadReports())


@router.message(Command("report"))
async def report_menu(message: Message) -> None:
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Отчёт текстом", callback_data="report:text")],
        [InlineKeyboardButton(text="Скачать PDF", callback_data="report:pdf")],
    ])
    await message.answer("Сводка по актуальным одобренным заявкам.", reply_markup=markup)


@router.callback_query(F.data.in_({"report:text", "report:pdf"}))
async def send_report(callback: CallbackQuery) -> None:
    await callback.answer()
    if not isinstance(callback.message, Message):
        return
    rows = approved_report_rows()
    events = session_totals(rows)
    if not events or callback.data == "report:text":
        for text in report_messages(events, rows):
            await callback.message.answer(text)
        return
    try:
        pdf = await asyncio.to_thread(summary_pdf, events, rows)
    except (ImportError, OSError):
        await callback.message.answer("PDF пока недоступен. Воспользуйтесь кнопкой «Отчёт текстом».")
        return
    await callback.message.answer_document(
        BufferedInputFile(pdf, filename="theatre-approval-summary.pdf"),
        caption="Актуальные одобренные заявки по сеансам и категориям",
    )
