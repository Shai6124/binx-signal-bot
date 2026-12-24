import json
import logging
import math
import re
import time
from html import escape
from pathlib import Path

import aiohttp
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from config import (
    ACTIVE_SIGNALS_FILE,
    SIGNAL_JOURNAL_FILE,
    STATS_FILE,
    TP1_CLOSE,
    TP2_CLOSE,
    TP3_CLOSE,
    WEB_TOKEN,
    WEB_URL,
)
from core.api import get_klines, get_realtime_price
from web.templates import HTML_TEMPLATE

logger = logging.getLogger(__name__)
app = FastAPI(title="BingX Signal Chart")

# ---------------------------------------------------------------------------
# Bandwidth gate + crawler block (Render free tier: 5 GB/month shared by
# the whole workspace; public URLs get scanned relentlessly).
# ---------------------------------------------------------------------------
_OPEN_PREFIXES = ("/health", "/robots.txt")
_CRAWLER_MARKERS = (
    "bot",
    "crawl",
    "spider",
    "slurp",
    "headless",
    "curl/",
    "wget",
    "python-requests",
)


@app.middleware("http")
async def bandwidth_gate(request, call_next):
    user_agent = (request.headers.get("user-agent") or "").lower()
    path = request.url.path

    # Keep-alive and the port check stay open; everything else is locked.
    if path == "/" or any(path.startswith(p) for p in _OPEN_PREFIXES):
        return await call_next(request)

    if WEB_TOKEN:
        if any(marker in user_agent for marker in _CRAWLER_MARKERS):
            return Response(
                content="403", status_code=403, media_type="text/plain"
            )
        token = request.query_params.get("token") or request.cookies.get(
            "bt_token"
        )
        if token != WEB_TOKEN:
            return Response(
                content="token required",
                status_code=403,
                media_type="text/plain",
            )
        response = await call_next(request)
        if path.startswith("/chart"):
            # Plant the cookie so static files and candle polling
            # (which never carry the query param) pass the gate too.
            response.set_cookie(
                "bt_token", WEB_TOKEN, max_age=30 * 86_400
            )
        return response

    return await call_next(request)


@app.get("/robots.txt")
async def robots():
    return Response(
        content="User-agent: *\nDisallow: /\n",
        media_type="text/plain",
    )

_STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")

_SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,20}-USDT$")
_TIMEFRAMES = ("1m", "5m", "15m", "1h", "4h", "1d")
_TF_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}
_CACHE_TTL_SEC = 4.0
_MAX_CACHE_ITEMS = 300
# (symbol, tf) -> (cached_at, candles, last_price)
_market_cache: dict[tuple[str, str], tuple[float, list[dict], float | None]] = {}


def _validate_tf(tf: str) -> str:
    if tf not in _TIMEFRAMES:
        raise HTTPException(
            status_code=400, detail="Некорректный таймфрейм"
        )
    return tf


async def _load_market(
    symbol: str, tf: str = "5m"
) -> tuple[list[dict], float]:
    """Return candles and the latest price, cached for a few seconds.

    The chart page polls this every 5 seconds, so the current 5m candle is
    updated almost live without hammering the exchange on every browser tick.
    """
    now = time.time()
    cached = _market_cache.get((symbol, tf))
    if cached and now - cached[0] < _CACHE_TTL_SEC:
        return cached[1], cached[2] or cached[1][-1]["close"]

    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        df = await get_klines(session, symbol, tf, 120)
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
    _market_cache[(symbol, tf)] = (now, candles, price)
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
    tf: str = "5m",
    t: int | None = None,
):
    _validate_symbol(symbol)
    _validate_tf(tf)

    values = (entry, tp1, tp2, tp3, stop)
    if not all(math.isfinite(value) and value > 0 for value in values):
        raise HTTPException(status_code=400, detail="Некорректные уровни")
    if t is not None and t <= 0:
        t = None

    candles, last_price = await _load_market(symbol, tf)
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
        tf=escape(tf),
        tf_ms=_TF_MS[tf],
        entry_ts=(t if t is not None else 0),
    )


@app.get("/api/candles/{symbol}")
async def api_candles(symbol: str, tf: str = "5m"):
    """JSON feed for the live chart (polled by the page every 5 seconds)."""
    _validate_symbol(symbol)
    _validate_tf(tf)
    candles, price = await _load_market(symbol, tf)
    return {
        "symbol": symbol,
        "tf": tf,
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


@app.get("/api/journal")
async def api_journal(tail: int = 0):
    """Download the signal-DNA journal (JSONL), so epochs are never lost.

    ``?tail=N`` serves only the last N lines: the daily checks need the
    recent window, and full-file downloads were eating the free Render
    bandwidth (5 GB/month).  Default remains the whole file.
    """
    path = Path(SIGNAL_JOURNAL_FILE)
    if not path.exists():
        return Response(content="", media_type="application/x-ndjson")
    if tail <= 0:
        return FileResponse(
            path,
            media_type="application/x-ndjson",
            filename="signal_journal.jsonl",
        )
    try:
        with path.open("rb") as file:
            file.seek(0, 2)
            size = file.tell()
            chunk = min(size, max(tail, 1) * 4096)
            file.seek(max(0, size - chunk))
            blob = file.read()
        lines = blob.splitlines(keepends=True)
        if len(lines) > max(tail, 1):
            lines = lines[-max(tail, 1):]
        return Response(
            content=b"".join(lines), media_type="application/x-ndjson"
        )
    except OSError as exc:
        logger.warning("Не удалось отдать журнал: %s", exc)
        return Response(content="", media_type="application/x-ndjson")


@app.get("/api/stats")
async def api_stats():
    """Tracker counters + active signal count, readable without Telegram."""
    payload: dict = {}
    stats_path = Path(STATS_FILE)
    if stats_path.exists():
        try:
            loaded = json.loads(stats_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                payload.update(loaded)
        except Exception as exc:  # stats must never break the API
            logger.warning("Не удалось прочитать stats.json: %s", exc)
    active = 0
    active_path = Path(ACTIVE_SIGNALS_FILE)
    if active_path.exists():
        try:
            data = json.loads(active_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                active = sum(
                    1
                    for sig in data.values()
                    if isinstance(sig, dict)
                    and sig.get("status", "ACTIVE") == "ACTIVE"
                )
        except Exception as exc:
            logger.warning("Не удалось прочитать active_signals.json: %s", exc)
    payload["active"] = active
    payload["web_url"] = WEB_URL
    payload["server_time"] = int(time.time())
    return payload
