import asyncio
import logging

import aiohttp
import pandas as pd

from config import BINGX_BASE, CROSS_CHECK_MAX_DIFF_PCT, MIN_VOLUME_USDT

logger = logging.getLogger(__name__)

BINANCE_TICKER_URL = "https://api.binance.com/api/v3/ticker/price"


async def get_binance_price(session: aiohttp.ClientSession, symbol: str) -> float | None:
    """Binance last price for the cross-exchange sanity check.

    Returns None when the symbol is not listed on Binance (index/synthetic
    tickers) or the request fails: a missing reference never blocks a signal.
    """
    if not symbol.endswith("-USDT"):
        return None
    mapping = symbol.replace("-USDT", "USDT")
    try:
        async with session.get(
            BINANCE_TICKER_URL, params={"symbol": mapping}
        ) as response:
            if response.status != 200:
                return None
            payload = await response.json()
            price = float(payload.get("price") or 0.0)
            return price if price > 0 else None
    except Exception as exc:
        logger.debug("Binance price unavailable for %s: %s", symbol, exc)
        return None


def price_divergence_pct(real_price: float, ref_price: float) -> float:
    """Absolute price difference in percent relative to the reference."""
    if ref_price <= 0:
        return 0.0
    return abs(real_price - ref_price) / ref_price * 100.0


async def get_all_tickers(session: aiohttp.ClientSession) -> dict[str, dict]:
    """Return liquid USDT perpetual symbols with their last price and 24h volume."""
    url = f"{BINGX_BASE}/openApi/swap/v2/quote/ticker"
    try:
        async with session.get(url) as r:
            r.raise_for_status()
            payload = await r.json()
        if payload.get("code") not in (0, None):
            logger.error(
                "BingX tickers error: code=%s msg=%s",
                payload.get("code"),
                payload.get("msg"),
            )
            return {}

        tickers: dict[str, dict] = {}
        data = payload.get("data") or []
        if isinstance(data, dict):
            data = [data]
        for item in data:
            if not isinstance(item, dict):
                continue
            symbol = item.get("symbol", "")
            if not symbol.endswith("-USDT"):
                continue
            try:
                volume = float(item.get("quoteVolume") or 0)
                price = float(item.get("lastPrice") or 0)
            except (TypeError, ValueError):
                continue
            if volume >= MIN_VOLUME_USDT and price > 0:
                tickers[symbol] = {"price": price, "vol": volume}
        return tickers
    except Exception as exc:
        logger.error("Ошибка получения тикеров: %s", exc)
        return {}


def parse_klines(rows: list) -> pd.DataFrame | None:
    """Convert BingX kline rows to a clean, time-ascending DataFrame.

    BingX returns the newest candle first and may return either objects or
    arrays.  This helper is separated from the network code so it can be unit
    tested without hitting the exchange.
    """
    if not isinstance(rows, list) or len(rows) < 2:
        return None

    required = ["time", "open", "high", "low", "close", "volume"]
    if isinstance(rows[0], dict):
        df = pd.DataFrame(rows)
    elif isinstance(rows[0], (list, tuple)):
        df = pd.DataFrame(rows, columns=required)
    else:
        return None

    if any(col not in df.columns for col in required):
        return None

    df = df[required].copy()
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["time"] = pd.to_numeric(df["time"], errors="coerce")
    df = df.dropna(subset=required)

    if len(df) < 2:
        return None

    return (
        df.sort_values("time")
        .drop_duplicates(subset=["time"], keep="last")
        .reset_index(drop=True)
    )


async def get_klines(
    session: aiohttp.ClientSession,
    symbol: str,
    interval: str = "5m",
    limit: int = 100,
    start_time: int | None = None,
) -> pd.DataFrame | None:
    """Fetch OHLCV candles and return them in chronological order.

    BingX returns the newest candle first.  The old code used ``iloc[-1]`` as
    "current", so it was analysing a candle several hours old.  Sorting here is
    the single most important fix in this project.
    """
    params: dict[str, str | int] = {
        "symbol": symbol,
        "interval": interval,
        "limit": limit,
    }
    if start_time is not None:
        params["startTime"] = int(start_time)

    url = f"{BINGX_BASE}/openApi/swap/v3/quote/klines"
    # BingX 100410 = "Too many requests".  Раньше здесь сразу возвращался
    # None и кандидат терялся; теперь ждём и пробуем снова с нарастающей
    # паузой (0.5s -> 1s -> 2s -> 4s -> 8s, максимум 5 попыток).
    rate_limit_delay = 0.5
    for attempt in range(5):
        try:
            await asyncio.sleep(0.2)
            async with session.get(url, params=params) as r:
                r.raise_for_status()
                payload = await r.json()

            code = payload.get("code")
            if code in (0, None):
                df = parse_klines(payload.get("data") or [])
                if df is None:
                    logger.debug(
                        "BingX klines %s %s: пустой/битый ответ", symbol, interval
                    )
                return df

            if code == 100410:
                logger.warning(
                    "BingX klines %s %s: rate limit, жду %.1fs (попытка %d/5)",
                    symbol,
                    interval,
                    rate_limit_delay,
                    attempt + 1,
                )
                await asyncio.sleep(rate_limit_delay)
                rate_limit_delay = min(rate_limit_delay * 2, 8.0)
                continue

            logger.warning(
                "BingX klines %s %s: code=%s msg=%s",
                symbol,
                interval,
                code,
                payload.get("msg"),
            )
            return None
        except Exception as exc:
            if attempt < 4:
                logger.warning(
                    "Ошибка klines %s %s, повтор: %s", symbol, interval, exc
                )
                await asyncio.sleep(0.5)
                continue
            logger.error("Ошибка klines %s %s: %s", symbol, interval, exc)
            return None
    return None


async def get_realtime_price(
    session: aiohttp.ClientSession, symbol: str
) -> float | None:
    url = f"{BINGX_BASE}/openApi/swap/v2/quote/ticker"
    params = {"symbol": symbol}
    try:
        async with session.get(url, params=params) as r:
            r.raise_for_status()
            payload = await r.json()
        if payload.get("code") not in (0, None):
            return None
        data = payload.get("data")
        if isinstance(data, list):
            data = data[0] if data else None
        if isinstance(data, dict):
            return float(data["lastPrice"])
    except Exception as exc:
        logger.debug("Не удалось получить цену %s: %s", symbol, exc)
    return None
