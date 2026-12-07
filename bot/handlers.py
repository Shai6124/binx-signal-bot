from aiogram import types
from aiogram.filters import BaseFilter, Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup


class OwnerFilter(BaseFilter):
    """Allow only the configured Telegram user to control the bot."""

    def __init__(self, user_id: int):
        self.user_id = user_id

    async def __call__(self, event) -> bool:
        user = getattr(event, "from_user", None)
        return bool(user and user.id == self.user_id)


def register_handlers(
    dp,
    tracker,
    reset_pump_detector_func,
    state,
    user_id: int,
    shadow_tracker=None,
):
    owner = OwnerFilter(user_id)
    dp.message.filter(owner)
    dp.callback_query.filter(owner)

    @dp.message(Command("start"))
    async def cmd_start(message: types.Message):
        state.start_session()
        tracker.reset_session()
        reset_pump_detector_func()
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="📊 Статистика", callback_data="stats")]
            ]
        )
        await message.answer(
            "▶️ Мониторинг запущен. Новая сессия начата.\n"
            "Поиск новых сигналов включён, история цен сброшена.\n"
            "Ранее открытые сигналы продолжают отслеживаться.",
            reply_markup=keyboard,
        )

    async def _stats_text() -> str:
        text = tracker.get_stats_text(state.session_start)
        if shadow_tracker is not None:
            text += (
                "\n\n🧪 <b>Тени-стратегии</b> (виртуально, не отправляются):\n"
                + shadow_tracker.strategy_table_text()
            )
        return text

    @dp.message(Command("stats"))
    async def cmd_stats(message: types.Message):
        await message.answer(
            await _stats_text(),
            parse_mode="HTML",
        )

    @dp.message(Command("status"))
    async def cmd_status(message: types.Message):
        status = "🟢 работает" if state.running else "🔴 остановлен"
        await message.answer(
            f"Статус: {status}\n"
            f"Сессия с: {state.session_start.strftime('%d.%m %H:%M')}\n\n"
            f"{tracker.describe_active()}"
        )

    @dp.message(Command("stop"))
    async def cmd_stop(message: types.Message):
        state.stop()
        await message.answer(
            "🛑 Поиск новых сигналов остановлен.\n"
            "Уже открытые сигналы продолжают отслеживаться до TP/SL/истечения. "
            "/start возобновит поиск."
        )

    @dp.callback_query(lambda c: c.data == "stats")
    async def cb_stats(callback: CallbackQuery):
        await callback.message.answer(
            await _stats_text(),
            parse_mode="HTML",
        )
        await callback.answer()
