import asyncio
import logging
import time
from collections import deque
from typing import Awaitable, Callable

from config import (
    PRICE_HISTORY_TTL_SEC,
    PUMP_REF_MAX_AGE_SEC,
    PUMP_WINDOW_SEC,
    QUICK_THRESHOLD,
    TRIGGER_COOLDOWN_SEC,
)

logger = logging.getLogger(__name__)

PRICE_HISTORY: dict[str, deque[tuple[float, float]]] = {}
LAST_ANALYSIS: dict[str, float] = {}

# Strong references prevent the garbage collector from collecting analysis
# tasks while they are waiting on the network.
_TASKS: set[asyncio.Task] = set()


def reset_pump_detector() -> None:
    PRICE_HISTORY.clear()
    LAST_ANALYSIS.clear()


def _reference_price(history: deque[tuple[float, float]], now: float) -> float | None:
    """Return the most recent price that is at least PUMP_WINDOW_SEC old.

    The previous implementation could silently use a 3-minute-old sample for a
    "1 minute" pump.  If no sufficiently fresh reference exists, we skip.
    """
    cutoff = now - PUMP_WINDOW_SEC
    reference: tuple[float, float] | None = None
    for ts, price in history:
        if ts <= cutoff:
            reference = (ts, price)
        else:
            break

    if reference is None:
        return None
    if now - reference[0] > PUMP_REF_MAX_AGE_SEC:
        return None
    return reference[1]


def _on_task_done(task: asyncio.Task) -> None:
    _TASKS.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("Ошибка задачи анализа: %s", exc, exc_info=exc)


def detect_pump(
    symbol: str,
    price: float,
    callback: Callable[[str, float], Awaitable[None]],
) -> None:
    """Record a tick and schedule analysis when a 1-minute move is large enough.

    ``callback`` is responsible for the analysis; keeping it as a parameter
    removes the old circular import between pump_detector and websocket.
    """
    if price <= 0:
        return

    now = time.time()
    history = PRICE_HISTORY.setdefault(symbol, deque())
    if not history or now - history[-1][0] >= 1.0:
        history.append((now, price))

    ttl_cutoff = now - PRICE_HISTORY_TTL_SEC
    while history and history[0][0] < ttl_cutoff:
        history.popleft()

    if now - LAST_ANALYSIS.get(symbol, 0) < TRIGGER_COOLDOWN_SEC:
        return

    ref_price = _reference_price(history, now)
    if ref_price is None or ref_price <= 0:
        return

    change = (price - ref_price) / ref_price
    if abs(change) < QUICK_THRESHOLD:
        return

    LAST_ANALYSIS[symbol] = now
    logger.info(
        "Триггер %s: %+.2f%% за ~%ss (ref=%.8g, now=%.8g)",
        symbol,
        change * 100,
        PUMP_WINDOW_SEC,
        ref_price,
        price,
    )
    task = asyncio.create_task(callback(symbol, change))
    _TASKS.add(task)
    task.add_done_callback(_on_task_done)
