import asyncio
import logging
import time
from urllib.parse import quote, urlencode

from aiogram.enums import ParseMode
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from config import WEB_TOKEN

logger = logging.getLogger(__name__)


def chart_keyboard(
    web_url: str,
    symbol: str,
    levels: dict,
    entry: float,
    token: str = "",
) -> InlineKeyboardMarkup | None:
    """Chart button with the trade levels; None when the web UI is off.

    The bandwidth gate token travels inside the link (the chart page then
    plants the cookie for static files and polling).
    """
    if not web_url:
        return None
    query = urlencode(
        {
            "entry": entry,
            "tp1": levels["tp1"],
            "tp2": levels["tp2"],
            "tp3": levels["tp3"],
            "stop": levels["stop"],
            "t": int(time.time()),
        }
    )
    if token:
        query += f"&token={quote(token)}"
    link = f"{web_url.rstrip('/')}/chart/{quote(symbol)}?{query}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📈 График с уровнями", url=link)]
        ]
    )


async def send_signal(
    bot,
    user_id: int,
    text: str,
    web_url: str,
    symbol: str,
    entry: float,
    tp1: float,
    tp2: float,
    tp3: float,
    stop: float,
) -> bool:
    """Send a signal and return True only if Telegram accepted it.

    The old version swallowed errors, so the tracker counted alerts that the
    user never received.  A short retry makes transient network errors harmless.
    """
    query = urlencode(
        {
            "entry": entry,
            "tp1": tp1,
            "tp2": tp2,
            "tp3": tp3,
            "stop": stop,
            "t": int(time.time()),
        }
    )
    keyboard = None
    if web_url:
        keyboard = chart_keyboard(
            web_url,
            symbol,
            {"tp1": tp1, "tp2": tp2, "tp3": tp3, "stop": stop},
            entry,
            token=WEB_TOKEN,
        )

    last_error: Exception | None = None
    for attempt in range(3):
        try:
            await bot.send_message(
                user_id,
                text,
                reply_markup=keyboard,
                parse_mode=ParseMode.HTML,
            )
            return True
        except Exception as exc:
            last_error = exc
            logger.warning(
                "Ошибка отправки сигнала %s (попытка %s/3): %s",
                symbol,
                attempt + 1,
                exc,
            )
            if attempt < 2:
                await asyncio.sleep(1.0 + attempt)

    logger.error("Не удалось отправить сигнал %s: %s", symbol, last_error)
    return False
