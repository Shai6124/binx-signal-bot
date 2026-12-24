import asyncio
import gzip
import json
import logging
import re
import time
import uuid
from datetime import datetime, timedelta, timezone

import aiohttp
import websockets
from websockets.exceptions import ConnectionClosed

from bot.formatting import (
    BE_TIP,
    TIME_STOP_HINT,
    copy_line,
    entry_window_line,
    impulse_line,
    quote_block,
    score_bar,
    session_line,
    signal_header,
    sizing_line,
    trade_plan,
)
from bot.notifications import chart_keyboard, send_signal
from config import WEB_TOKEN
from config import (
    ATR_STOP_MULT,
    BINGX_WS_URL,
    CONCURRENCY,
    CROSS_CHECK_MAX_DIFF_PCT,
    EXTRA_STRATEGIES,
    GLOBAL_SIGNAL_COOLDOWN_SEC,
    KLINE_LIMIT_15M,
    KLINE_LIMIT_1H,
    KLINE_LIMIT_5M,
    MAX_ACTIVE_SIGNALS,
    MAX_OB_ATR,
    MAX_RISK_PCT,
    MAX_SIGNALS_PER_HOUR,
    MIN_RR_RATIO,
    MIRROR_STOP_MULT,
    MIRROR_TP1_MULT,
    MIRROR_TP2_MULT,
    MIRROR_TP3_MULT,
    PER_SYMBOL_COOLDOWN_MIN,
    SHADOW_NOTIFY,
    SHADOW_STRATEGIES,
    SHADOW_MODE,
    TP1_ATR_MULT,
    TP1_CLOSE,
    TP2_ATR_MULT,
    TP2_CLOSE,
    TP3_ATR_MULT,
    TP3_CLOSE,
)
from core.api import (
    get_binance_price,
    get_klines,
    get_realtime_price,
    price_divergence_pct,
)
from core.imbalance import entry_context
from core.journal import record_decision, record_htf_context, record_rejection
from core.levels import LevelConfig, calculate_levels
from core.pump_detector import detect_pump
from core.rate_limiter import SignalRateLimiter
from core.signal_engine import (
    StrategyConfig,
    analyze_setup,
    ob_near_price,
    rejection_reason,
    select_signal,
)
from config import SIGNAL_PAUSE_HOURS_UTC
from core.state import AppContext
from strategies.registry import EXTRA_STRATEGIES_MAP

logger = logging.getLogger(__name__)

analysis_semaphore = asyncio.Semaphore(CONCURRENCY)
LAST_SIGNALS: dict[str, datetime] = {}
IN_PROGRESS: set[str] = set()
signal_limiter = SignalRateLimiter(
    GLOBAL_SIGNAL_COOLDOWN_SEC, MAX_SIGNALS_PER_HOUR
)


def _calculate_levels(
    price: float, atr: float, is_up: bool
) -> dict[str, float] | None:
    return calculate_levels(
        price,
        atr,
        is_up,
        LevelConfig(
            stop_mult=ATR_STOP_MULT,
            tp1_mult=TP1_ATR_MULT,
            tp2_mult=TP2_ATR_MULT,
            tp3_mult=TP3_ATR_MULT,
            max_risk_pct=MAX_RISK_PCT,
            min_rr=MIN_RR_RATIO,
        ),
    )


def _ob_near_price(price: float, ob: dict, atr: float) -> bool:
    """Backward-compatible wrapper around the shared OB proximity check."""
    return ob_near_price(price, ob, atr, MAX_OB_ATR)


_TP_FRACTIONS = (TP1_CLOSE, TP2_CLOSE, TP3_CLOSE)


def _signal_tail(
    symbol: str,
    bias: str,
    price: float,
    levels: dict[str, float],
    atr: float | None,
) -> list[str]:
    """Shared post-plan block: copy line, sizing, entry window, hints."""
    lines = [copy_line(symbol, bias, price, levels)]
    sizing = sizing_line(price, levels)
    if sizing:
        lines.append(sizing)
    lines.append("")
    window = entry_window_line(price, atr)
    if window:
        lines.append(window)
    lines.append(TIME_STOP_HINT)
    lines.append("")
    return lines


def _in_pause_hours(now: datetime | None = None) -> bool:
    """True during the historically negative UTC hours (Asia night + 13:00).

    Only new entries are paused; active signals keep being tracked.
    """
    if not SIGNAL_PAUSE_HOURS_UTC:
        return False
    hour = (now or datetime.now(timezone.utc)).hour
    return hour in SIGNAL_PAUSE_HOURS_UTC


def _trackers(ctx: AppContext) -> list:
    """Main tracker plus shadow/mirror trackers when the layers are on."""
    trackers = [ctx.tracker]
    for name in ("shadow_tracker", "mirror_tracker"):
        extra = getattr(ctx, name, None)
        if extra is not None:
            trackers.append(extra)
    return trackers


async def _register_mirrors(
    ctx: AppContext,
    symbol: str,
    decision,
    price: float,
    atr: float | None,
) -> None:
    """Re-trade a champion entry 1:1 with the challenger geometry.

    Registration happens at the DECISION moment (not after a successful
    send), so rate limits and portfolio slots never skew the sample.
    Mirrors respect the champion's pause: no champion decision, no mirror.
    """
    mirror = getattr(ctx, "mirror_tracker", None)
    if mirror is None or decision is None or decision.kind not in (
        "indicator", "smc"
    ):
        return
    if mirror.has_active_signal(symbol):
        return
    if not atr or atr <= 0:
        return
    is_up = decision.bias == "UP"
    levels = calculate_levels(
        price,
        atr,
        is_up,
        LevelConfig(
            stop_mult=MIRROR_STOP_MULT,
            tp1_mult=MIRROR_TP1_MULT,
            tp2_mult=MIRROR_TP2_MULT,
            tp3_mult=MIRROR_TP3_MULT,
            max_risk_pct=1e9,
            min_rr=0.0,
        ),
    )
    if not levels:
        return
    label = f"mirror:{decision.kind}"
    if not mirror.add_signal(
        symbol,
        decision.bias,
        price,
        float(levels["tp1"]),
        float(levels["tp2"]),
        float(levels["tp3"]),
        float(levels["stop"]),
        strategy=label,
    ):
        return
    logger.info(
        "MIRROR %s: %s %s entry=%.8g (та же сделка, геометрия %.1f ATR)",
        decision.kind,
        symbol,
        decision.bias,
        price,
        MIRROR_STOP_MULT,
    )


def _shadow_text(
    name: str,
    symbol: str,
    bias: str,
    price: float,
    levels: dict[str, float],
) -> str:
    """A shadow entry message: prominent VIRTUAL marks, same trade plan."""
    return "\n".join(
        [
            f"🧪 <b>ТЕНЬ · {name}</b> — виртуальный тест",
            signal_header(bias, symbol, "🧪 НЕ КОПИРОВАТЬ"),
            session_line(),
            "",
            trade_plan(price, levels, _TP_FRACTIONS),
            "",
            "⚠️ Это виртуальная сделка претендента: она не в трекере "
            "чемпиона и никуда не отправляется как сигнал. Копит "
            "собственную статистику до вердикта по порогу.",
        ]
    )


async def _evaluate_shadow(
    ctx: AppContext,
    symbol: str,
    df_5m,
    candidate,
    price: float,
) -> None:
    """Run candidate strategies virtually: no sends, separate stats.

    Shadow trades live in their own tracker and journal their decisions
    with a ``shadow:`` kind, so a week of live data tells whether the
    candidate deserves promotion into real signals.
    """
    shadow = getattr(ctx, "shadow_tracker", None)
    if shadow is None or not SHADOW_STRATEGIES:
        return
    if shadow.has_active_signal(symbol):
        return
    bias = candidate.bias
    if bias not in ("UP", "DOWN"):
        return
    levels = candidate.levels
    if not levels:
        return
    is_up = bias == "UP"
    for name in SHADOW_STRATEGIES:
        strategy = EXTRA_STRATEGIES_MAP.get(name)
        if strategy is None:
            continue
        try:
            setup = strategy.check_setup(df_5m, is_up)
        except Exception as exc:
            logger.warning("Тень %s упала на %s: %s", name, symbol, exc)
            continue
        if not setup:
            continue
        label = f"shadow:{name}"
        # The full level set: the trade-plan template also reads risk_pct
        # and rr1, not just the prices (the KeyError 'risk_pct' bug).
        shadow_levels = {
            "tp1": float(levels["tp1"]),
            "tp2": float(levels["tp2"]),
            "tp3": float(levels["tp3"]),
            "stop": float(levels["stop"]),
            "risk_pct": float(levels["risk_pct"]),
            "rr1": float(levels["rr1"]),
        }
        if not shadow.add_signal(
            symbol,
            bias,
            price,
            shadow_levels["tp1"],
            shadow_levels["tp2"],
            shadow_levels["tp3"],
            shadow_levels["stop"],
            strategy=label,
        ):
            continue
        logger.info(
            "SHADOW %s: %s %s entry=%.8g (виртуально, своя статистика)",
            name,
            symbol,
            bias,
            price,
        )
        record_decision(candidate, label, "shadow_ok", selected=True)
        # Medium volume: entries are sent to Telegram with VIRTUAL marks;
        # outcomes stay in /stats and the evening digest.  Mirrors are not
        # sent at all (they duplicate champion entries 1:1).
        if SHADOW_NOTIFY and getattr(ctx, "bot", None) is not None:
            try:
                await ctx.bot.send_message(
                    ctx.user_id,
                    _shadow_text(name, symbol, bias, price, shadow_levels),
                    reply_markup=chart_keyboard(
                        ctx.web_url, symbol, shadow_levels, price,
                        token=WEB_TOKEN,
                    ),
                )
            except Exception as exc:
                logger.warning(
                    "Не удалось отправить теневой сигнал %s: %s",
                    symbol,
                    exc,
                )
        break


def _smc_text(
    symbol: str,
    quick_change: float,
    price: float,
    levels: dict[str, float],
    setup: dict,
    bias: str,
    atr: float | None = None,
) -> str:
    structure = [
        f"✂️ {setup['sweep']['desc']}",
        "✅ BOS — структура подтвердила смену направления",
        f"📦 {setup['ob']['desc']}",
    ]
    return "\n".join(
        [
            signal_header(bias, symbol, "🧠 <b>SMC</b>"),
            impulse_line(quick_change),
            session_line(),
            "",
            trade_plan(price, levels, _TP_FRACTIONS),
            *_signal_tail(symbol, bias, price, levels, atr),
            quote_block(structure, title="Структура сделки:"),
            "",
            BE_TIP,
        ]
    )


def _indicator_text(
    symbol: str,
    quick_change: float,
    price: float,
    levels: dict[str, float],
    result: dict,
    bias: str,
    atr: float | None = None,
) -> str:
    context = result["context"]
    details = [f"✅ {item}" for item in result["details"]]
    if not details:
        details = ["—"]
    return "\n".join(
        [
            signal_header(bias, symbol, "📊 <b>ИНДИКАТОРНЫЙ</b>"),
            impulse_line(quick_change),
            session_line(),
            "",
            trade_plan(price, levels, _TP_FRACTIONS),
            *_signal_tail(symbol, bias, price, levels, atr),
            f"Сетап <b>{result['score']}/{result['max_score']}</b> "
            f"{score_bar(result['score'], result['max_score'])}",
            f"ADX {float(context['adx']):.1f} · "
            f"RSI {float(context['rsi']):.1f}",
            "",
            quote_block(details, title="Почему сигнал:"),
            "",
            BE_TIP,
        ]
    )


def _extra_text(
    symbol: str,
    quick_change: float,
    price: float,
    levels: dict[str, float],
    setup: dict,
    bias: str,
    atr: float | None = None,
) -> str:
    return "\n".join(
        [
            signal_header(bias, symbol, f"⚡ <b>{setup['strategy']}</b>"),
            impulse_line(quick_change),
            session_line(),
            "",
            trade_plan(price, levels, _TP_FRACTIONS),
            *_signal_tail(symbol, bias, price, levels, atr),
            quote_block([setup["desc"]], title="Идея сделки:"),
            "",
            BE_TIP,
        ]
    )


async def _send_and_track(
    ctx: AppContext,
    symbol: str,
    direction: str,
    price: float,
    levels: dict[str, float],
    quick_change: float,
    text: str,
    strategy: str = "indicator",
) -> bool:
    if not ctx.state.running:
        return False

    if SHADOW_MODE:
        # Validate the full pipeline without sending or tracking anything.
        # The per-symbol cooldown still applies so the log stays readable.
        LAST_SIGNALS[symbol] = datetime.now()
        logger.info(
            "SHADOW: %s %s entry=%.8g stop=%.8g tp1=%.8g (не отправлено)",
            symbol,
            direction,
            price,
            levels["stop"],
            levels["tp1"],
        )
        return True

    if ctx.tracker.has_active_signal(symbol):
        return False
    if ctx.tracker.active_count >= MAX_ACTIVE_SIGNALS:
        logger.info(
            "Сигнал %s пропущен: лимит активных %s",
            symbol,
            MAX_ACTIVE_SIGNALS,
        )
        return False

    if not signal_limiter.allow():
        logger.info(
            "Сигнал %s пропущен глобальным лимитером (%s/час, пауза %sс)",
            symbol,
            MAX_SIGNALS_PER_HOUR,
            GLOBAL_SIGNAL_COOLDOWN_SEC,
        )
        return False

    added = ctx.tracker.add_signal(
        symbol,
        direction,
        price,
        levels["tp1"],
        levels["tp2"],
        levels["tp3"],
        levels["stop"],
        strategy=strategy,
    )
    if not added:
        return False

    sent = await send_signal(
        ctx.bot,
        ctx.user_id,
        text,
        ctx.web_url,
        symbol,
        price,
        levels["tp1"],
        levels["tp2"],
        levels["tp3"],
        levels["stop"],
    )
    if not sent:
        ctx.tracker.remove_signal(symbol)
        return False

    LAST_SIGNALS[symbol] = datetime.now()
    logger.info(
        "Сигнал отправлен: %s %s entry=%.8g stop=%.8g tp1=%.8g",
        symbol,
        direction,
        price,
        levels["stop"],
        levels["tp1"],
    )
    return True


async def process_symbol_wrapper(
    session, symbol: str, quick_change: float, ctx: AppContext
) -> None:
    if not ctx.state.running:
        return
    if quick_change == 0:
        return
    if symbol in IN_PROGRESS:
        return

    IN_PROGRESS.add(symbol)
    try:
        if ctx.tracker.has_active_signal(symbol):
            return
        if symbol in LAST_SIGNALS and (
            datetime.now() - LAST_SIGNALS[symbol]
            < timedelta(minutes=PER_SYMBOL_COOLDOWN_MIN)
        ):
            return
        if ctx.tracker.active_count >= MAX_ACTIVE_SIGNALS:
            return

        async with analysis_semaphore:
            df_5m = await get_klines(session, symbol, "5m", KLINE_LIMIT_5M)
            df_15m = await get_klines(session, symbol, "15m", KLINE_LIMIT_15M)
            df_1h = await get_klines(session, symbol, "1h", KLINE_LIMIT_1H)

        if df_5m is None or len(df_5m) < 35:
            return

        real_price = await get_realtime_price(session, symbol)
        if real_price is None or real_price <= 0:
            return

        # Anti-false-pump: a move that exists only on BingX (thin book,
        # manipulation, data glitch) is not a market move.  Compare with
        # Binance and reject the trigger on a large divergence.
        if CROSS_CHECK_MAX_DIFF_PCT > 0:
            ref_price = await get_binance_price(session, symbol)
            diff_pct = price_divergence_pct(real_price, ref_price or 0.0)
            if ref_price and diff_pct > CROSS_CHECK_MAX_DIFF_PCT:
                record_rejection(
                    symbol,
                    real_price,
                    "price_divergence",
                    {
                        "binance_price": ref_price,
                        "diff_pct": round(diff_pct, 3),
                    },
                )
                logger.info(
                    "%s: движение только на BingX (расхождение с Binance "
                    "%.2f%% > %.2f%%) — сигнал отменён",
                    symbol,
                    diff_pct,
                    CROSS_CHECK_MAX_DIFF_PCT,
                )
                return

        # The last row is the live candle.  Update it for completeness, but all
        # indicator math below uses only closed candles.
        last_index = df_5m.index[-1]
        df_5m.loc[last_index, "close"] = real_price
        df_5m.loc[last_index, "high"] = max(
            float(df_5m.loc[last_index, "high"]), real_price
        )
        df_5m.loc[last_index, "low"] = min(
            float(df_5m.loc[last_index, "low"]), real_price
        )

        # One shared engine for live and backtest: direction comes from the
        # 15m/1h trend, all indicators are calculated on closed 5m candles.
        strategy_config = StrategyConfig()
        candidate = analyze_setup(
            df_5m,
            df_15m,
            df_1h,
            real_price,
            symbol,
            datetime.now(),
            strategy_config.levels,
        )
        decision = select_signal(candidate, strategy_config)
        reason = "ok" if decision else rejection_reason(
            candidate, strategy_config
        )
        record_decision(
            candidate,
            decision.kind if decision else None,
            reason,
            selected=decision is not None,
        )
        # Passive HTF context: unfilled 4h imbalances above/below the
        # entry.  Measurement only - the veto decision comes later, by
        # the threshold, from the accumulated journal data.
        if decision:
            record_htf_context(
                symbol,
                real_price,
                decision.kind,
                entry_context(
                    df_1h,
                    real_price,
                    float((candidate.context or {}).get("atr") or 0.0),
                ),
            )
        # Candidate strategies trade virtually on every trigger, even when
        # the main pipeline already sent its own signal.  Shadows run 24/7:
        # the pause below blocks only the champion, so the shadow layer is
        # a counterfactual universe where nothing is switched off.
        await _evaluate_shadow(ctx, symbol, df_5m, candidate, real_price)
        if decision:
            if _in_pause_hours():
                logger.debug(
                    "%s: сигнал чемпиона заблокирован паузой (UTC-часы %s)",
                    symbol,
                    sorted(SIGNAL_PAUSE_HOURS_UTC),
                )
                return
            # Challenger geometry mirror: same entry, alternative exits.
            atr_value = float(
                (decision.context or {}).get("atr") or 0.0
            ) or None
            await _register_mirrors(ctx, symbol, decision, real_price, atr_value)
            if decision.kind == "smc":
                text = _smc_text(
                    symbol,
                    quick_change,
                    real_price,
                    decision.levels,
                    decision.smc,
                    decision.bias,
                    atr=atr_value,
                )
            else:
                text = _indicator_text(
                    symbol,
                    quick_change,
                    real_price,
                    decision.levels,
                    decision.indicator,
                    decision.bias,
                    atr=atr_value,
                )
            sent = await _send_and_track(
                ctx,
                symbol,
                decision.bias,
                real_price,
                decision.levels,
                quick_change,
                text,
                strategy=decision.kind,
            )
            # SMC is terminal even if the rate limiter rejects it, matching the
            # old flow.  An indicator signal may fall through to extras.
            if decision.kind == "smc" or sent:
                return
        else:
            logger.debug("%s: сигнал не выбран (%s)", symbol, reason)
            if reason in ("htf", "context", "risk", "rr", "extended", "macd"):
                return

        bias = candidate.bias
        is_up = bias == "UP"
        levels = candidate.levels
        atr_value = float(
            (candidate.context or {}).get("atr") or 0.0
        ) or None

        # Optional strategies are disabled unless EXTRA_STRATEGIES is set.
        for strategy_name in EXTRA_STRATEGIES:
            strategy = EXTRA_STRATEGIES_MAP.get(strategy_name)
            if strategy is None:
                continue
            try:
                extra_setup = strategy.check_setup(df_5m, is_up)
            except Exception as exc:
                logger.warning(
                    "Стратегия %s упала на %s: %s", strategy_name, symbol, exc
                )
                continue
            if extra_setup:
                sent = await _send_and_track(
                    ctx,
                    symbol,
                    bias,
                    real_price,
                    levels,
                    quick_change,
                    _extra_text(
                        symbol,
                        quick_change,
                        real_price,
                        levels,
                        extra_setup,
                        bias,
                        atr=atr_value,
                    ),
                    strategy=f"extra:{strategy_name}",
                )
                if sent:
                    return
    except Exception as exc:
        logger.exception("Ошибка анализа %s: %s", symbol, exc)
    finally:
        IN_PROGRESS.discard(symbol)


_SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,20}-USDT$")
_WS_CHUNK_SIZE = 150  # BingX allows up to 200 topics per connection.
_WS_SUB_BATCH = 100


async def _socket_loop(
    session: aiohttp.ClientSession,
    symbols: list[str],
    ctx: AppContext,
) -> None:
    """Maintain one WebSocket connection with automatic reconnects."""
    subscribe_msgs = [
        {"id": str(uuid.uuid4()), "reqType": "sub", "dataType": f"{sym}@lastPrice"}
        for sym in symbols
    ]
    allowed = set(symbols)

    async def on_pump(symbol: str, change: float) -> None:
        await process_symbol_wrapper(session, symbol, change, ctx)

    while True:
        try:
            async with websockets.connect(
                BINGX_WS_URL,
                max_size=2**24,
                ping_interval=None,
                ping_timeout=None,
                close_timeout=5,
            ) as ws:
                logger.info(
                    "Подключено к BingX WebSocket (%s символов в канале)",
                    len(symbols),
                )
                for i in range(0, len(subscribe_msgs), _WS_SUB_BATCH):
                    for msg in subscribe_msgs[i:i + _WS_SUB_BATCH]:
                        await ws.send(json.dumps(msg))
                    await asyncio.sleep(0.3)

                async for message in ws:
                    if isinstance(message, bytes):
                        try:
                            message = gzip.decompress(message).decode("utf-8")
                        except Exception:
                            try:
                                message = message.decode("utf-8")
                            except UnicodeDecodeError:
                                continue

                    # Always answer the application-level heartbeat, even when
                    # monitoring is stopped, otherwise BingX may close the socket.
                    if message == "Ping":
                        await ws.send("Pong")
                        continue

                    try:
                        data = json.loads(message)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(data, dict):
                        continue

                    if "dataType" not in data:
                        if data.get("code") not in (0, None):
                            logger.warning("WebSocket error: %s", data)
                        continue

                    data_type = str(data.get("dataType", ""))
                    if "@lastPrice" not in data_type:
                        continue

                    symbol = data_type.split("@", 1)[0]
                    if symbol not in allowed or not _SYMBOL_RE.fullmatch(symbol):
                        continue

                    payload = data.get("data")
                    if isinstance(payload, list):
                        payload = payload[0] if payload else None
                    try:
                        price = float(payload["c"])
                    except (KeyError, TypeError, ValueError, IndexError):
                        continue

                    ctx.tracker.update_price(symbol, price)
                    if ctx.state.running:
                        detect_pump(symbol, price, on_pump)

        except asyncio.CancelledError:
            raise
        except (ConnectionClosed, OSError) as exc:
            logger.warning(
                "Связь потеряна (%s символов): %s. Переподключение...",
                len(symbols),
                exc,
            )
            await asyncio.sleep(3)
        except Exception as exc:
            logger.error("Ошибка WebSocket: %s", exc, exc_info=True)
            await asyncio.sleep(10)


async def websocket_listener(session, symbols: list[str], ctx: AppContext) -> None:
    """Split symbols into channels and run all of them concurrently.

    The previous version put every symbol into a single connection.  BingX
    accepts at most ~200 topics per socket, so with a lower volume filter a
    large part of the market silently stopped being monitored.
    """
    chunks = [
        symbols[i:i + _WS_CHUNK_SIZE]
        for i in range(0, len(symbols), _WS_CHUNK_SIZE)
    ]
    if len(chunks) > 1:
        logger.info(
            "Символов %s: открываю %s WebSocket-каналов по %s",
            len(symbols),
            len(chunks),
            _WS_CHUNK_SIZE,
        )

    tasks = [
        asyncio.create_task(_socket_loop(session, chunk, ctx))
        for chunk in chunks
    ]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def monitor_active_signals(
    session, ctx: AppContext, interval_sec: int = 30
) -> None:
    """Fill gaps in lastPrice tracking with finished 1m candles."""
    while True:
        await asyncio.sleep(interval_sec)
        trackers = _trackers(ctx)
        symbols: set[str] = set()
        for tracker in trackers:
            symbols.update(tracker.active_signals)
        if not symbols:
            continue

        now_ms = time.time() * 1000
        for symbol in sorted(symbols):
            try:
                df = await get_klines(session, symbol, "1m", 5)
                if df is None:
                    continue
                for _, row in df.iterrows():
                    candle_time = int(row["time"])
                    if candle_time + 60_000 > now_ms:
                        continue  # still forming
                    for tracker in trackers:
                        sig = tracker.active_signals.get(symbol)
                        if not sig:
                            continue
                        if candle_time <= int(sig.get("last_kline_time", 0)):
                            continue
                        tracker.update_candle(
                            symbol,
                            float(row["open"]),
                            float(row["high"]),
                            float(row["low"]),
                            float(row["close"]),
                            candle_time,
                        )
            except Exception as exc:
                logger.exception("Ошибка мониторинга %s: %s", symbol, exc)


async def expiry_loop(ctx: AppContext, interval_sec: int = 300) -> None:
    while True:
        await asyncio.sleep(interval_sec)
        for tracker in _trackers(ctx):
            try:
                tracker.expire_stale()
            except Exception as exc:
                logger.exception("Ошибка expiry_loop: %s", exc)


async def reconcile_active_signals(session, ctx: AppContext) -> None:
    """Replay 1m candles since entry for signals restored from disk."""
    trackers = _trackers(ctx)
    symbols: set[str] = set()
    for tracker in trackers:
        symbols.update(tracker.active_signals)
    if not symbols:
        return

    logger.info(
        "Сверка %s восстановленных сигналов с 1m-свечами...",
        len(symbols),
    )
    now_ms = time.time() * 1000
    for symbol in sorted(symbols):
        opened_ms = 0
        for tracker in trackers:
            sig = tracker.active_signals.get(symbol)
            if sig:
                opened_ms = max(
                    opened_ms, int(sig["opened_at"].timestamp() * 1000)
                )
        if not opened_ms:
            continue
        try:
            df = await get_klines(
                session,
                symbol,
                "1m",
                1000,
                start_time=opened_ms,
            )
            if df is None:
                continue
            for _, row in df.iterrows():
                candle_time = int(row["time"])
                if candle_time < opened_ms:
                    continue
                if candle_time + 60_000 > now_ms:
                    continue
                for tracker in trackers:
                    sig = tracker.active_signals.get(symbol)
                    if not sig:
                        continue
                    if candle_time <= int(sig.get("last_kline_time", 0)):
                        continue
                    tracker.update_candle(
                        symbol,
                        float(row["open"]),
                        float(row["high"]),
                        float(row["low"]),
                        float(row["close"]),
                        candle_time,
                    )
        except Exception as exc:
            logger.exception("Ошибка сверки %s: %s", symbol, exc)

    for tracker in trackers:
        tracker.expire_stale()
        logger.info("Сверка завершена: %s", tracker.describe_active())
