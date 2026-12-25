"""Multi-horizon trading profiles.

The backtest verdict (see backtest_results_master.md, fee-adjusted table)
left four surviving families:

- pump-scalp crypto  - already the live bot's websocket pipeline, untouched;
- volatile stocks 1h - TSLA / MSTR / NVDA, intraday;
- commodities 4h    - gold / silver / natural gas, swing;
- crypto 1d         - slow position trades in wide-stop geometry.

This module adds the last three to the live bot.  Each profile watches the
close of its analysis-timeframe candle for its symbols and runs the SAME
shared engine (analyze_setup + select_signal) as the pump pipeline and the
backtester, then sends/tracks the signal with the profile's horizon badge
and TTL.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone

from bot.formatting import copy_line, signal_header, sizing_line, trade_plan
from config import (
    MAX_ACTIVE_SIGNALS,
    PROFILES_ENABLED,
    TP1_CLOSE,
    TP2_CLOSE,
    TP3_CLOSE,
    TRADE_WEEKENDS,
    USER_ACTIVE_HOURS_UTC,
)
from core.api import get_klines
from core.journal import record_decision
from core.signal_engine import (
    StrategyConfig,
    analyze_setup,
    rejection_reason,
    select_signal,
)
from core.state import AppContext
from core.websocket import _send_and_track, signal_limiter
from strategies.indicators import htf_bias

logger = logging.getLogger(__name__)

TF_MS = {
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}

# How much history to fetch per scan: indicators need EMA50/ATR warm and
# the SMC sweep needs room; 80 bars is the hard floor everywhere.
SCAN_KLINE_LIMIT = {"1h": 300, "4h": 250, "1d": 150}
DIRECTION_KLINE_LIMIT = 120
MIN_BARS = 80
SCAN_INTERVAL_SEC = 60

_TP_FRACTIONS = (TP1_CLOSE, TP2_CLOSE, TP3_CLOSE)


@dataclass(frozen=True)
class Profile:
    """One surviving backtest family turned into a live watch list."""

    name: str
    label: str
    horizon: str  # scalp | intraday | swing (tracker badge)
    analysis_tf: str
    direction_tf: str
    symbols: tuple[str, ...]
    ttl_hours: float
    strategy: StrategyConfig = field(default_factory=StrategyConfig)
    # True = only signal while the user is awake (quick-entry setups);
    # False = signal any time (week-long entry windows, morning entry ok).
    respect_user_hours: bool = False


_BASE = StrategyConfig()

# 1d positions need wide-stop geometry: the daily ATR is ~5-8% of price,
# so the 3% account filter would reject every setup (the same lesson the
# backtester learned via --max-risk-pct).
_CRYPTO_1D = replace(
    _BASE,
    max_entry_atr=1.5,
    levels=replace(_BASE.levels, max_risk_pct=10.0),
)

PROFILES: tuple[Profile, ...] = (
    Profile(
        name="stocks_1h",
        label="📈 Акции · интрадей",
        horizon="intraday",
        analysis_tf="1h",
        direction_tf="4h",
        symbols=(
            "NCSKTSLA2USD-USDT",
            "NCSKMSTR2USD-USDT",
            "NCSKNVDA2USD-USDT",
        ),
        ttl_hours=48.0,
        strategy=_BASE,
        respect_user_hours=True,
    ),
    Profile(
        name="commodities_4h",
        label="🥇 Сырьё · свинг",
        horizon="swing",
        analysis_tf="4h",
        direction_tf="1d",
        symbols=(
            "NCCOGOLD2USD-USDT",
            "NCCOXAG2USD-USDT",
            "NCCO7241NATGAS2USD-USDT",
        ),
        ttl_hours=168.0,
        strategy=_BASE,
    ),
    Profile(
        name="crypto_1d",
        label="🪙 Крипта · позиция",
        horizon="swing",
        analysis_tf="1d",
        direction_tf="1d",
        symbols=("BTC-USDT", "ETH-USDT", "SOL-USDT"),
        ttl_hours=672.0,
        strategy=_CRYPTO_1D,
    ),
)


def latest_closed(df, interval_ms: int, now_ms: int) -> tuple[int, float] | None:
    """Time and close of the newest CLOSED candle in ``df``.

    Klines include the forming candle as the last row: its open time equals
    the current bucket.  Everything before it is closed.
    """
    if df is None or df.empty:
        return None
    times = df["time"].to_numpy(dtype="int64")
    last_open = int(times[-1])
    current_bucket = now_ms - now_ms % interval_ms
    index = len(times) - 1 if last_open < current_bucket else len(times) - 2
    if index < 0:
        return None
    return int(times[index]), float(df["close"].iloc[index])


def _signal_text(profile: Profile, symbol: str, bias: str, price: float,
                 levels: dict) -> str:
    lines = [
        signal_header(bias, symbol, profile.label),
        trade_plan(price, levels, _TP_FRACTIONS),
        copy_line(symbol, bias, price, levels),
    ]
    sizing = sizing_line(price, levels)
    if sizing:
        lines.append(sizing)
    return "\n".join(lines)


async def _scan_profile_symbol(
    session, ctx: AppContext, profile: Profile, symbol: str,
    last_seen: dict[tuple[str, str], int],
) -> None:
    if not ctx.state.running:
        return
    now_ms = int(time.time() * 1000)
    interval_ms = TF_MS[profile.analysis_tf]

    df = await get_klines(
        session, symbol, profile.analysis_tf,
        SCAN_KLINE_LIMIT[profile.analysis_tf],
    )
    if df is None or len(df) < MIN_BARS:
        return

    closed = latest_closed(df, interval_ms, now_ms)
    if closed is None:
        return
    candle_ms, price = closed

    key = (profile.name, symbol)
    seen_before = key in last_seen
    if last_seen.get(key) == candle_ms:
        return
    last_seen[key] = candle_ms
    if not seen_before:
        # First scan after start: learn the current candle, stay silent.
        return

    if ctx.tracker.has_active_signal(symbol):
        return
    if ctx.tracker.active_count >= MAX_ACTIVE_SIGNALS:
        return

    now = datetime.now(timezone.utc)
    # NOTE: the pump pipeline's SIGNAL_PAUSE_HOURS_UTC mask does NOT apply
    # here.  Profile trades are candle-close driven and were validated by
    # the backtests WITHOUT any pause; the crypto_1d candle closes at
    # 00:00 UTC, so a blanket Asia mask would silently kill that profile,
    # and gold's best sessions (Asia/Europe) contradict it anyway.
    # Quick-entry profiles (1h stocks) still respect the user's waking
    # hours: a setup the user cannot act on tonight is stale by morning.
    # Weekends are cut for every profile: synth markets are thin/closed
    # and the user does not trade Sat/Sun (TRADE_WEEKENDS=false).
    if not TRADE_WEEKENDS and now.weekday() >= 5:
        return
    if profile.respect_user_hours and USER_ACTIVE_HOURS_UTC:
        if now.hour not in USER_ACTIVE_HOURS_UTC:
            logger.debug(
                "%s [%s]: сетап есть, но пользователь спит (UTC %d) — пропуск",
                symbol, profile.name, now.hour,
            )
            return

    df_dir = await get_klines(
        session, symbol, profile.direction_tf, DIRECTION_KLINE_LIMIT
    )
    if df_dir is None or len(df_dir) < 60:
        return

    # Single direction TF: passing the same frame twice makes both "votes"
    # agree, which reduces htf_bias to one EMA50 check on the higher TF.
    bias = htf_bias(df_dir, df_dir)
    candidate = analyze_setup(
        df,
        df_dir,
        df_dir,
        price,
        symbol,
        now.replace(tzinfo=None),
        profile.strategy.levels,
        bias=bias,
    )
    decision = select_signal(candidate, profile.strategy)
    reason = (
        "ok" if decision else rejection_reason(candidate, profile.strategy)
    )
    record_decision(
        candidate,
        decision.kind if decision else None,
        reason,
        selected=decision is not None,
    )
    if decision is None:
        logger.debug(
            "%s [%s]: свеча закрылась, сетап не выбран (%s)",
            symbol, profile.name, reason,
        )
        return

    if not signal_limiter.allow():
        logger.info(
            "%s [%s]: сигнал пропущен глобальным лимитером", symbol, profile.name
        )
        return

    text = _signal_text(profile, symbol, decision.bias, price, decision.levels)
    sent = await _send_and_track(
        ctx,
        symbol,
        decision.bias,
        price,
        decision.levels,
        0.0,
        text,
        strategy=decision.kind,
        horizon=profile.horizon,
        ttl_hours=profile.ttl_hours,
    )
    if sent:
        logger.info(
            "Профиль %s: сигнал %s %s @ %.8g (TTL %.0fh)",
            profile.name, symbol, decision.bias, price, profile.ttl_hours,
        )


async def profile_scanner_loop(session, ctx: AppContext) -> None:
    """Watch candle closes for every profile and fire the shared engine."""
    if not PROFILES_ENABLED:
        logger.info("Сканер профилей выключен (PROFILES_ENABLED=false)")
        return
    names = ", ".join(
        f"{p.name}({','.join(s.split('-')[0][:8] for s in p.symbols)})"
        for p in PROFILES
    )
    logger.info("Сканер профилей запущен: %s", names)
    last_seen: dict[tuple[str, str], int] = {}
    while ctx.state.running:
        try:
            for profile in PROFILES:
                for symbol in profile.symbols:
                    try:
                        await _scan_profile_symbol(
                            session, ctx, profile, symbol, last_seen
                        )
                    except Exception as exc:
                        logger.warning(
                            "Сканер %s/%s: %s", profile.name, symbol, exc
                        )
                    # Gentle pacing: one kline request at a time.
                    await asyncio.sleep(1.0)
        except Exception as exc:
            logger.warning("Сканер профилей: %s", exc)
        await asyncio.sleep(SCAN_INTERVAL_SEC)
