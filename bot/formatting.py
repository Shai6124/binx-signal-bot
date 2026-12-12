"""Shared Telegram presentation helpers.

One place for every visual convention of the bot's messages: direction
badges, aligned trade-plan blocks, score bars, expandable quotes.  All
signal types (indicator, SMC, extras) and the stats output use these, so
the bot looks like one product instead of three handwriting styles.
"""

import html
from datetime import datetime, timezone

from config import (
    DEPOSIT_USDT,
    LIQ_BUFFER,
    RISK_PER_TRADE_PCT,
    TP1_STOP_FRACTION,
)

LONG_BADGE = "🟢 <b>LONG</b>"
SHORT_BADGE = "🔴 <b>SHORT</b>"

# The entry stays valid only while price is near the signal price; chasing
# a move that already left this band is the classic manual-copy mistake.
ENTRY_WINDOW_ATR = 0.3
TIME_STOP_HINT = (
    "⏳ Нет TP1 за 2 часа → закрывай: такие сделки обычно не выживают"
)

if TP1_STOP_FRACTION > 0:
    BE_TIP = (
        "💡 После TP1 стоп переносится на "
        f"{TP1_STOP_FRACTION:.0%} пути от входа к TP1."
    )
else:
    BE_TIP = "💡 После TP1 перевести стоп в безубыток."


def direction_badge(bias: str | None) -> str:
    return LONG_BADGE if bias == "UP" else SHORT_BADGE


def direction_dot(bias: str | None) -> str:
    return "🟢" if bias == "UP" else "🔴"


def fmt_price(value: float) -> str:
    """Format a price with magnitude-based precision and thin groups.

    Max 6 decimals (the 8-decimal meme tier was pure noise for the eyes);
    BingX itself quotes 5-6 significant places.
    """
    value = float(value)
    if value >= 10_000:
        decimals = 1
    elif value >= 100:
        decimals = 2
    elif value >= 1:
        decimals = 4
    elif value >= 0.01:
        decimals = 5
    else:
        decimals = 6
    text = f"{value:,.{decimals}f}"
    return text.replace(",", " ")


def fmt_pct(value: float, decimals: int = 2, signed: bool = False) -> str:
    prefix = "+" if signed and value > 0 else ""
    return f"{prefix}{value:.{decimals}f}%"


def score_bar(score: int, max_score: int = 10) -> str:
    filled = max(0, min(int(score), int(max_score)))
    return "▰" * filled + "▱" * (int(max_score) - filled)


def impulse_line(quick_change: float, now: datetime | None = None) -> str:
    when = (now or datetime.now()).strftime("%d.%m %H:%M")
    pct = quick_change * 100
    return f"🕐 {when} · импульс 1м <b>{pct:+.2f}%</b>"


def session_line(now: datetime | None = None) -> str:
    """Market session + thin-liquidity warning for the signal header."""
    when = now or datetime.now(timezone.utc)
    hour = when.hour
    if 0 <= hour < 8:
        name = "🌏 Азия"
    elif 8 <= hour < 14:
        name = "🇪🇺 Европа"
    else:
        name = "🇺🇸 США"
    parts = [f"Сессия: {name}"]
    if when.weekday() >= 5:
        parts.append("⚠️ выходные — ликвидность тонкая")
    return " · ".join(parts)


def entry_window_line(entry: float, atr: float | None) -> str:
    if not atr or atr <= 0:
        return ""
    band = ENTRY_WINDOW_ATR * atr
    return (
        f"🎯 Вход действителен в ±{ENTRY_WINDOW_ATR:g} ATR "
        f"({fmt_price(entry - band)} – {fmt_price(entry + band)})"
    )


def copy_line(symbol: str, bias: str, entry: float, levels: dict) -> str:
    """One-tap-copyable plain line with all levels."""
    direction = "LONG" if bias == "UP" else "SHORT"
    return (
        f"<pre>{html.escape(str(symbol))} {direction} "
        f"E {fmt_price(entry)} SL {fmt_price(levels['stop'])} "
        f"TP {fmt_price(levels['tp1'])}/{fmt_price(levels['tp2'])}/"
        f"{fmt_price(levels['tp3'])}</pre>"
    )


def sizing_line(entry: float, levels: dict) -> str:
    """Position sizing for manual copying; empty when DEPOSIT_USDT is unset.

    Risk is defined by the position size, not the leverage: notional =
    (deposit x risk%) / stop%.  The leverage is only chosen so that the
    liquidation sits beyond the stop with LIQ_BUFFER headroom.
    """
    if DEPOSIT_USDT <= 0:
        return ""
    risk_pct = float(levels.get("risk_pct") or 0.0)
    if risk_pct <= 0:
        return ""
    risk_usdt = DEPOSIT_USDT * RISK_PER_TRADE_PCT / 100.0
    notional = risk_usdt * 100.0 / risk_pct
    safe_lev = int(1.0 / (LIQ_BUFFER * risk_pct / 100.0))
    safe_lev = max(1, min(safe_lev, 20))
    margin = notional / safe_lev
    return (
        "💼 <code>"
        f"Объём {fmt_price(notional)} USDT · {safe_lev}x · "
        f"маржа {fmt_price(margin)} USDT · риск {RISK_PER_TRADE_PCT:.0f}% депозита"
        "</code>"
    )


OUTCOME_META = {
    "WIN": ("🏆", "WIN — все тейки взяты"),
    "LOSS": ("❌", "Стоп"),
    "BE": ("⚖️", "Защитное закрытие после TP1"),
    "EXPIRED": ("⌛", "TTL истёк"),
}


def outcome_notice(
    symbol: str, direction: str, status: str, pnl_r: float
) -> str:
    emoji, title = OUTCOME_META.get(status, ("•", status))
    sign = "+" if pnl_r >= 0 else ""
    return "\n".join(
        [
            f"{emoji} <b>{title}</b> · <b>{html.escape(str(symbol))}</b> "
            f"{direction_dot(direction)}",
            f"<code>Результат: {sign}{pnl_r:.2f}R</code>",
        ]
    )


def tp1_notice(
    symbol: str,
    direction: str,
    tp1: float,
    stop: float,
    realized_r: float,
) -> str:
    return "\n".join(
        [
            f"✅ TP1 взят · <b>{html.escape(str(symbol))}</b> "
            f"{direction_dot(direction)}",
            f"<code>+{realized_r:.2f}R · стоп перенесён на "
            f"{fmt_price(stop)}</code>",
            "🛡 Сделка в защите — дальше только плюс.",
        ]
    )


def signal_header(bias: str, symbol: str, strategy_label: str) -> str:
    return (
        f"{direction_badge(bias)} · <b>{html.escape(str(symbol))}</b>"
        f" · {strategy_label}"
    )


def trade_plan(entry: float, levels: dict, fractions: tuple) -> str:
    """Aligned monospace block with the whole trade layout.

    Every row lives in one ``<code>`` element, so the price, fraction and
    RR columns line up perfectly regardless of price magnitude.
    """
    entry_s = fmt_price(entry)
    stop_s = fmt_price(levels["stop"])
    tp_s = [fmt_price(levels[f"tp{index}"]) for index in (1, 2, 3)]
    width = max(len(entry_s), len(stop_s), *(len(item) for item in tp_s))

    rows = [
        f"{'Вход':<5}{entry_s:>{width}}",
        f"{'Стоп':<5}{stop_s:>{width}}  -{levels['risk_pct']:.2f}%",
        f"{'TP1':<5}{tp_s[0]:>{width}}  {fractions[0]:.0%}"
        f"  RR 1:{levels['rr1']:.2f}",
        f"{'TP2':<5}{tp_s[1]:>{width}}  {fractions[1]:.0%}",
        f"{'TP3':<5}{tp_s[2]:>{width}}  {fractions[2]:.0%}",
    ]
    return "<code>" + "\n".join(rows) + "</code>"


def quote_block(lines, title: str | None = None) -> str:
    """Collapsible explanation block; long reasoning never floods the chat."""
    body = [html.escape(str(line)) for line in lines if str(line)]
    if title:
        body.insert(0, f"<b>{html.escape(title)}</b>")
    return "<blockquote expandable>" + "\n".join(body) + "</blockquote>"


def metric_row(*pairs: tuple[str, str]) -> str:
    """Aligned label/value rows for stats blocks."""
    width = max(len(label) for label, _value in pairs)
    rows = [f"{label:<{width}}  {value}" for label, value in pairs]
    return "<code>" + "\n".join(rows) + "</code>"


def counts_line(**counts: int) -> str:
    parts = [
        f"{emoji} {counts[key]}"
        for key, emoji in (
            ("win", "✅"),
            ("loss", "❌"),
            ("be", "⚖️"),
            ("expired", "⌛"),
            ("pending", "⏳"),
        )
        if key in counts
    ]
    return " · ".join(parts)
