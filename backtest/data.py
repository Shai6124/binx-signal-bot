import asyncio
import logging
import time
from pathlib import Path

import aiohttp
import pandas as pd

from core.api import get_all_tickers, get_klines

logger = logging.getLogger(__name__)

# --- Binance as an alternative history source -------------------------------
#
# BingX keeps only ~45 days of 5m candles, which starves the scalping
# horizon of statistics.  Binance spot has years of 1m/5m/15m/1h history for
# the same majors and needs no API key.  Prices match BingX within the
# divergence the live bot already tolerates (<0.4% for majors), and every
# volume filter in the strategy layer is a ratio (current/rolling-average of
# the same symbol), so the larger Binance volume scale does not distort it.
#
# Synthetic instruments (NCFX*/NCSI*/NCSK*/NCCO* - forex, indices, stocks,
# metals) exist only on BingX and have no Binance equivalent.

BINANCE_KLINES_URL = "https://api.binance.com/api/v3/klines"
SYNTH_PREFIXES = ("NCFX", "NCSI", "NCSK", "NCCO")


def binance_symbol(symbol: str) -> str:
    """Map a BingX symbol like BTC-USDT to the Binance spot BTCUSDT."""
    if symbol.upper().startswith(SYNTH_PREFIXES):
        raise ValueError(
            f"{symbol}: синтетический инструмент BingX, на Binance его нет"
        )
    base = symbol.upper().replace("-SWAP", "")
    if not base.endswith("-USDT"):
        raise ValueError(f"{symbol}: ожидалась пара вида BASE-USDT")
    return base.replace("-", "")


def binance_rows_to_df(rows) -> pd.DataFrame | None:
    """Parse Binance kline rows into the same schema as BingX klines."""
    if not isinstance(rows, list) or not rows:
        return None
    try:
        df = pd.DataFrame(rows)
        out = pd.DataFrame(
            {
                "time": df[0].astype("int64"),
                "open": df[1].astype(float),
                "high": df[2].astype(float),
                "low": df[3].astype(float),
                "close": df[4].astype(float),
                "volume": df[5].astype(float),
            }
        )
    except Exception:
        return None
    if len(out) < 2:
        return None
    return (
        out.sort_values("time")
        .drop_duplicates(subset=["time"], keep="last")
        .reset_index(drop=True)
    )


async def get_binance_klines(
    session: aiohttp.ClientSession,
    bsymbol: str,
    interval: str,
    limit: int = 1000,
    start_time: int | None = None,
) -> pd.DataFrame | None:
    """Fetch spot klines from Binance with a small retry on errors."""
    params: dict[str, str | int] = {
        "symbol": bsymbol,
        "interval": interval,
        "limit": limit,
    }
    if start_time is not None:
        params["startTime"] = int(start_time)
    for attempt in range(3):
        try:
            async with session.get(BINANCE_KLINES_URL, params=params) as r:
                r.raise_for_status()
                rows = await r.json()
            return binance_rows_to_df(rows)
        except Exception as exc:
            if attempt < 2:
                logger.warning(
                    "Binance klines %s %s, повтор: %s", bsymbol, interval, exc
                )
                await asyncio.sleep(1.0)
                continue
            logger.error("Binance klines %s %s: %s", bsymbol, interval, exc)
            return None
    return None

INTERVAL_MS = {
    "1m": 60 * 1000,
    "5m": 5 * 60 * 1000,
    "15m": 15 * 60 * 1000,
    "30m": 30 * 60 * 1000,
    "1h": 60 * 60 * 1000,
    "4h": 4 * 60 * 60 * 1000,
    "1d": 24 * 60 * 60 * 1000,
}

# Extra history so EMA50/ATR are already warm at the first simulated candle.
WARMUP_DAYS = {
    "1m": 1,
    "5m": 2,
    "15m": 4,
    "30m": 5,
    "1h": 7,
    "4h": 30,
    "1d": 60,
}

# More than 2% missing candles between the first and the last timestamp is
# treated as a data hole: the range is used, but never cached.
GAP_TOLERANCE = 0.02


def _cache_path(cache_dir: str | Path, symbol: str, interval: str) -> Path:
    safe = symbol.replace("/", "_")
    return Path(cache_dir) / f"{safe}_{interval}.pkl"


def gap_stats(df: pd.DataFrame, interval: str) -> tuple[int, int]:
    """Expected candle count and the number of missing candles.

    BingX can return an empty page mid-range under request bursts, and a
    naive fetch then stops early leaving a hole in the middle.  This check
    makes such holes visible instead of silently caching broken history.
    """
    step = INTERVAL_MS[interval]
    first = int(df["time"].min())
    last = int(df["time"].max())
    expected = (last - first) // step + 1
    return expected, expected - len(df)


def _covers(df: pd.DataFrame, start_ms: int, end_ms: int, interval: str) -> bool:
    if df is None or df.empty:
        return False
    step = INTERVAL_MS[interval]
    return (
        int(df["time"].min()) <= start_ms + step
        and int(df["time"].max()) >= end_ms - 2 * step
    )


async def fetch_interval(
    session: aiohttp.ClientSession,
    symbol: str,
    interval: str,
    start_ms: int,
    end_ms: int,
    cache_dir: str | Path,
    refresh: bool = False,
    source: str = "bingx",
) -> pd.DataFrame | None:
    """Fetch a historical range with pagination and a local pickle cache."""
    bsymbol = binance_symbol(symbol) if source == "binance" else None
    cache = _cache_path(cache_dir, symbol, interval)
    if cache.exists() and not refresh:
        try:
            cached = pd.read_pickle(cache)
            if _covers(cached, start_ms, end_ms, interval):
                expected, missing = gap_stats(cached, interval)
                tolerance = max(2, int(expected * GAP_TOLERANCE))
                if missing > tolerance:
                    logger.warning(
                        "%s %s: в кэше дыры (%s из %s свечей); "
                        "игнорирую кэш и перекачиваю историю",
                        symbol,
                        interval,
                        missing,
                        expected,
                    )
                else:
                    return cached[
                        (cached["time"] >= start_ms)
                        & (cached["time"] <= end_ms)
                    ].reset_index(drop=True)
        except Exception:
            pass

    frames: list[pd.DataFrame] = []
    cursor = start_ms
    step = INTERVAL_MS[interval]
    while cursor < end_ms:
        if source == "binance":
            frame = await get_binance_klines(
                session, bsymbol, interval, limit=1000, start_time=cursor
            )
        else:
            frame = await get_klines(
                session, symbol, interval, limit=1000, start_time=cursor
            )
        if frame is None or len(frame) < 2:
            break
        frames.append(frame)
        last_time = int(frame["time"].max())
        if last_time <= cursor:
            break
        cursor = last_time + step

    if not frames:
        return None

    full = (
        pd.concat(frames)
        .drop_duplicates(subset=["time"], keep="last")
        .sort_values("time")
        .reset_index(drop=True)
    )

    expected, missing = gap_stats(full, interval)
    tolerance = max(2, int(expected * GAP_TOLERANCE))
    if missing > tolerance:
        # Do not poison the cache with a gapped range: this run still
        # proceeds on what was fetched, the next one refetches.
        logger.warning(
            "%s %s: в истории дыры — отсутствует %s из %s свечей; "
            "кэш не записан, при следующем запуске будет повторная загрузка",
            symbol,
            interval,
            missing,
            expected,
        )
        return full[
            (full["time"] >= start_ms) & (full["time"] <= end_ms)
        ].reset_index(drop=True)

    cache.parent.mkdir(parents=True, exist_ok=True)
    try:
        full.to_pickle(cache)
    except Exception:
        pass
    return full[(full["time"] >= start_ms) & (full["time"] <= end_ms)].reset_index(
        drop=True
    )


async def load_symbol_data(
    session: aiohttp.ClientSession,
    symbol: str,
    days: int,
    end_ms: int,
    cache_dir: str | Path,
    refresh: bool = False,
    intervals: tuple[str, ...] = ("5m", "15m", "1h"),
    source: str = "bingx",
) -> dict[str, pd.DataFrame] | None:
    data: dict[str, pd.DataFrame] = {}
    for interval in intervals:
        warmup = WARMUP_DAYS.get(interval, 1)
        start_ms = end_ms - (days + warmup) * 86_400_000
        frame = await fetch_interval(
            session,
            symbol,
            interval,
            start_ms,
            end_ms,
            cache_dir,
            refresh,
            source=source,
        )
        if frame is None or len(frame) < 60:
            logger.warning(
                "Недостаточно данных %s %s: %s свечей",
                symbol,
                interval,
                0 if frame is None else len(frame),
            )
            return None
        data[interval] = frame
    return data


async def load_all_symbols(
    session: aiohttp.ClientSession,
    symbols: list[str],
    days: int,
    end_ms: int,
    cache_dir: str | Path,
    refresh: bool = False,
    intervals: tuple[str, ...] = ("5m", "15m", "1h"),
    concurrency: int = 3,
    source: str = "bingx",
) -> dict[str, dict[str, pd.DataFrame]]:
    """Load all symbols with a small concurrency limit.

    BingX allows a handful of parallel requests but starts returning empty
    pages under bursts.  Three workers is a safe default; the result is cached
    on disk, so a second backtest run is almost instant.
    """
    semaphore = asyncio.Semaphore(max(1, concurrency))
    result: dict[str, dict[str, pd.DataFrame]] = {}

    async def one(symbol: str) -> None:
        async with semaphore:
            logger.info("Загрузка истории %s...", symbol)
            data = await load_symbol_data(
                session,
                symbol,
                days,
                end_ms,
                cache_dir,
                refresh,
                intervals,
                source=source,
            )
            if data is not None:
                result[symbol] = data
            else:
                logger.warning("Символ %s пропущен: нет истории", symbol)

    await asyncio.gather(*(one(symbol) for symbol in symbols))
    return result


async def resolve_symbols(
    session: aiohttp.ClientSession, requested: str, top: int
) -> list[str]:
    if requested.strip().lower() != "auto":
        symbols = [item.strip().upper() for item in requested.split(",")]
        return [symbol for symbol in symbols if symbol]

    tickers = await get_all_tickers(session)
    if not tickers:
        return []
    ranked = sorted(
        tickers.items(), key=lambda item: float(item[1]["vol"]), reverse=True
    )
    return [symbol for symbol, _ in ranked[: max(1, top)]]


def align_end_ms(now_ms: int | None = None) -> int:
    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    return now - now % INTERVAL_MS["5m"]
