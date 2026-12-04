import json
import logging
import math
import re
import time
from html import escape
from pathlib import Path

import aiohttp
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from config import TP1_CLOSE, TP2_CLOSE, TP3_CLOSE
from core.api import get_klines, get_realtime_price
from web.templates import HTML_TEMPLATE

logger = logging.getLogger(__name__)
app = FastAPI(title="BingX Signal Chart")

_STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")

_SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,20}-USDT$")
_CACHE_TTL_SEC = 4.0
_MAX_CACHE_ITEMS = 100
# symbol -> (cached_at, candles, last_price)
_market_cache: dict[str, tuple[float, list[dict], float | None]] = {}


async def _load_market(symbol: str) -> tuple[list[dict], float]:
    """Return candles and the latest price, cached for a few seconds.

    The chart page polls this every 5 seconds, so the current 5m candle is
    updated almost live without hammering the exchange on every browser tick.
    """
    now = time.time()
    cached = _market_cache.get(symbol)
    if cached and now - cached[0] < _CACHE_TTL_SEC:
        return cached[1], cached[2] or cached[1][-1]["close"]

    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        df = await get_klines(session, symbol, "5m", 120)
        price = await get_realtime_price(session, symbol)

    if df is None or df.empty:
        raise HTTPException(status_code=502, detail="Не удалось загрузить свечи")

    candles = [
        {
            "time": int(row["time"] // 1000),
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
        }
        for _, row in df.iterrows()
    ]
    if not candles:
        raise HTTPException(status_code=502, detail="Пустой ответ по свечам")

    if price is None or not math.isfinite(price) or price <= 0:
        price = candles[-1]["close"]

    if len(_market_cache) >= _MAX_CACHE_ITEMS:
        _market_cache.clear()
    _market_cache[symbol] = (now, candles, price)
    return candles, price


def _validate_symbol(symbol: str) -> None:
    if not _SYMBOL_RE.fullmatch(symbol):
        raise HTTPException(status_code=400, detail="Некорректный символ")


@app.get("/chart/{symbol}", response_class=HTMLResponse)
async def get_chart(
    symbol: str,
    entry: float,
    tp1: float,
    tp2: float,
    tp3: float,
    stop: float,
):
    _validate_symbol(symbol)

    values = (entry, tp1, tp2, tp3, stop)
    if not all(math.isfinite(value) and value > 0 for value in values):
        raise HTTPException(status_code=400, detail="Некорректные уровни")

    candles, last_price = await _load_market(symbol)
    levels = [
        {"price": entry, "color": "#42a5f5", "title": "Entry"},
        {"price": tp1, "color": "#26a69a", "title": "TP1"},
        {"price": tp2, "color": "#26a69a", "title": "TP2"},
        {"price": tp3, "color": "#26a69a", "title": "TP3"},
        {"price": stop, "color": "#ef5350", "title": "Stop"},
    ]

    return HTML_TEMPLATE.format(
        symbol=escape(symbol),
        symbol_js=json.dumps(symbol),
        entry=entry,
        tp1=tp1,
        tp2=tp2,
        tp3=tp3,
        stop=stop,
        tp1_pct=TP1_CLOSE * 100,
        tp2_pct=TP2_CLOSE * 100,
        tp3_pct=TP3_CLOSE * 100,
        last_price=last_price,
        candles=json.dumps(candles, ensure_ascii=False, separators=(",", ":")),
        levels=json.dumps(levels, ensure_ascii=False, separators=(",", ":")),
    )


@app.get("/api/candles/{symbol}")
async def api_candles(symbol: str):
    """JSON feed for the live chart (polled by the page every 5 seconds)."""
    _validate_symbol(symbol)
    candles, price = await _load_market(symbol)
    return {
        "symbol": symbol,
        "price": price,
        "server_time": int(time.time()),
        "candles": candles,
    }


@app.get("/")
async def health():
    return {"status": "ok"}


@app.get("/health")
async def health_alias():
    return {"status": "ok"}
