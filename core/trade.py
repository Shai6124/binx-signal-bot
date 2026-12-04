import hashlib
import hmac
import logging
import os
import time
import urllib.parse

import aiohttp

from config import BINGX_BASE, ENABLE_TRADING

logger = logging.getLogger(__name__)

API_KEY = os.getenv("BINGX_API_KEY", "").strip()
SECRET_KEY = os.getenv("BINGX_SECRET_KEY", "").strip()
IS_DEMO = os.getenv("BINGX_DEMO", "false").lower() == "true"
BASE_URL = "https://open-api-vst.bingx.com" if IS_DEMO else BINGX_BASE


def _sign(params: dict) -> str:
    """BingX signature: sorted query string, HMAC-SHA256, hex digest."""
    query = urllib.parse.urlencode(sorted(params.items()))
    return hmac.new(
        SECRET_KEY.encode("utf-8"),
        query.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


async def place_order(
    symbol: str,
    side: str,
    entry_price: float,
    tp1: float,
    tp2: float,
    tp3: float,
    stop: float,
    quantity: float = 1.0,
) -> bool:
    """Experimental market order helper.

    This module is intentionally NOT connected to the signal pipeline.  The
    bot only sends virtual alerts by default.  Real orders require all of:

    * ``ENABLE_TRADING=true`` in .env;
    * ``BINGX_API_KEY`` / ``BINGX_SECRET_KEY``;
    * a manually chosen ``quantity`` (it is not calculated from risk).

    Use at your own risk and test on the VST/demo endpoint first.
    """
    if not ENABLE_TRADING:
        logger.error("Торговля отключена. Установите ENABLE_TRADING=true для включения.")
        return False
    if not API_KEY or not SECRET_KEY:
        logger.error("BINGX_API_KEY / BINGX_SECRET_KEY не заданы в .env")
        return False
    if side not in ("UP", "DOWN") or quantity <= 0:
        logger.error("Некорректные параметры ордера: side=%s quantity=%s", side, quantity)
        return False

    order_side = "BUY" if side == "UP" else "SELL"
    position_side = "LONG" if side == "UP" else "SHORT"

    params = {
        "symbol": symbol,
        "side": order_side,
        "positionSide": position_side,
        "type": "MARKET",
        "quantity": f"{quantity:g}",
        "timestamp": str(int(time.time() * 1000)),
        # Only TP1/SL can be attached to the entry order; TP2/TP3 would need
        # separate reduce-only orders.  The tracker stays virtual regardless.
        "takeProfit": f"{tp1:g}",
        "stopLoss": f"{stop:g}",
    }
    params["signature"] = _sign(params)

    headers = {
        "X-BX-APIKEY": API_KEY,
        "Content-Type": "application/x-www-form-urlencoded",
    }
    url = f"{BASE_URL}/openApi/swap/v2/trade/order"

    try:
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(url, headers=headers, data=params) as response:
                data = await response.json(content_type=None)
        if data.get("code") == 0:
            logger.info(
                "Ордер открыт: %s %s qty=%s entry≈%s tp1=%s stop=%s",
                symbol,
                order_side,
                quantity,
                entry_price,
                tp1,
                stop,
            )
            return True
        logger.error("Ошибка открытия ордера %s: %s", symbol, data)
        return False
    except Exception as exc:
        logger.error("Ошибка сети при открытии ордера %s: %s", symbol, exc)
        return False
