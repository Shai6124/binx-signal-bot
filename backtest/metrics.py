import math
from collections import defaultdict
from datetime import datetime, timezone
from statistics import mean, pstdev
from typing import Callable, Iterable

from backtest.simulate import SimulatedTrade

STATUSES = ("WIN", "LOSS", "BE", "EXPIRED", "OPEN")


def _safe_div(numerator: float, denominator: float) -> float | None:
    if denominator == 0:
        return None
    return numerator / denominator


def compute_metrics(trades: Iterable[SimulatedTrade]) -> dict:
    items = list(trades)
    total = len(items)
    counts = {status: 0 for status in STATUSES}
    for trade in items:
        counts[trade.status] = counts.get(trade.status, 0) + 1

    wins = counts["WIN"]
    losses = counts["LOSS"]
    decided = wins + losses
    pnls = [trade.pnl_r for trade in items]
    total_r = sum(pnls)
    gross_profit = sum(pnl for pnl in pnls if pnl > 0)
    gross_loss = abs(sum(pnl for pnl in pnls if pnl < 0))
    positives = [pnl for pnl in pnls if pnl > 0]
    negatives = [pnl for pnl in pnls if pnl < 0]

    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    max_consecutive_losses = 0
    consecutive = 0
    for trade in sorted(items, key=lambda item: item.exit_time_ms or 0):
        equity += trade.pnl_r
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
        if trade.pnl_r < 0:
            consecutive += 1
            max_consecutive_losses = max(max_consecutive_losses, consecutive)
        else:
            consecutive = 0

    std = pstdev(pnls) if len(pnls) > 1 else 0.0
    sharpe = (mean(pnls) / std * math.sqrt(len(pnls))) if std > 0 else None

    return {
        "total": total,
        "wins": wins,
        "losses": losses,
        "be": counts["BE"],
        "expired": counts["EXPIRED"],
        "open": counts["OPEN"],
        "winrate_pct": (
            wins / decided * 100 if decided else None
        ),
        "positive_trades": len(positives),
        "negative_trades": len(negatives),
        "total_r": total_r,
        "avg_r": total_r / total if total else None,
        "expectancy_r": total_r / total if total else None,
        "gross_profit_r": gross_profit,
        "gross_loss_r": gross_loss,
        "profit_factor": (
            gross_profit / gross_loss if gross_loss > 0 else None
        ),
        "avg_win_r": mean(positives) if positives else None,
        "avg_loss_r": mean(negatives) if negatives else None,
        "payoff": (
            mean(positives) / abs(mean(negatives))
            if positives and negatives
            else None
        ),
        "max_drawdown_r": max_dd,
        "recovery_factor": (
            total_r / max_dd if max_dd > 0 else None
        ),
        "max_consecutive_losses": max_consecutive_losses,
        "sharpe_trade": sharpe,
        "avg_duration_hours": (
            mean([trade.duration_hours for trade in items]) if items else None
        ),
        "avg_mae_r": mean([trade.mae_r for trade in items]) if items else None,
        "avg_mfe_r": mean([trade.mfe_r for trade in items]) if items else None,
        "tp1_hit_rate_pct": (
            sum(trade.tp1_hit for trade in items) / total * 100 if total else None
        ),
        "tp2_hit_rate_pct": (
            sum(trade.tp2_hit for trade in items) / total * 100 if total else None
        ),
        "tp3_hit_rate_pct": (
            sum(trade.tp3_hit for trade in items) / total * 100 if total else None
        ),
    }


def _bucket(value: float | None, edges: list[tuple[float, str]], default: str) -> str:
    if value is None:
        return "n/a"
    for limit, label in edges:
        if value < limit:
            return label
    return default


def _session(ms: int) -> str:
    hour = datetime.fromtimestamp(ms / 1000, tz=timezone.utc).hour
    if hour < 8:
        return "Asia 00-07 UTC"
    if hour < 16:
        return "Europe 08-15 UTC"
    return "US 16-23 UTC"


def _feature(trade: SimulatedTrade, name: str):
    return getattr(trade.features, name, None) if trade.features else None


def _group_key(trade: SimulatedTrade, dimension: str) -> str:
    if dimension == "strategy":
        return trade.strategy
    if dimension == "symbol":
        return trade.symbol
    if dimension == "direction":
        return trade.direction
    if dimension == "session":
        return _session(trade.opened_at_ms)
    if dimension == "score":
        score = _feature(trade, "score")
        return f"score {score}" if score is not None else "n/a"
    if dimension == "adx":
        return _bucket(
            _feature(trade, "adx"),
            [(25, "ADX 20-25"), (30, "ADX 25-30"), (40, "ADX 30-40")],
            "ADX 40+",
        )
    if dimension == "rsi":
        return _bucket(
            _feature(trade, "rsi"),
            [
                (30, "RSI <30"),
                (40, "RSI 30-40"),
                (50, "RSI 40-50"),
                (60, "RSI 50-60"),
                (70, "RSI 60-70"),
            ],
            "RSI 70+",
        )
    if dimension == "volatility":
        atr = _feature(trade, "atr")
        price = trade.entry
        value = (atr / price * 100) if atr and price > 0 else None
        return _bucket(
            value,
            [
                (0.2, "ATR <0.2%"),
                (0.5, "ATR 0.2-0.5%"),
                (1.0, "ATR 0.5-1.0%"),
                (2.0, "ATR 1.0-2.0%"),
            ],
            "ATR 2.0%+",
        )
    if dimension == "distance":
        distance = _feature(trade, "distance_atr")
        value = abs(distance) if distance is not None else None
        return _bucket(
            value,
            [
                (0.2, "0-0.2 ATR"),
                (0.4, "0.2-0.4 ATR"),
                (0.6, "0.4-0.6 ATR"),
            ],
            "0.6-0.8 ATR",
        )
    if dimension == "rr":
        return _bucket(
            _feature(trade, "rr1"),
            [(1.5, "RR <1.5"), (2.0, "RR 1.5-2.0")],
            "RR 2.0+",
        )
    raise ValueError(f"unknown dimension: {dimension}")


DIMENSIONS = (
    "strategy",
    "symbol",
    "direction",
    "session",
    "score",
    "adx",
    "rsi",
    "volatility",
    "distance",
    "rr",
)


def group_metrics(
    trades: Iterable[SimulatedTrade], dimension: str
) -> list[dict]:
    groups: dict[str, list[SimulatedTrade]] = defaultdict(list)
    for trade in trades:
        groups[_group_key(trade, dimension)].append(trade)

    rows = []
    for key, items in groups.items():
        metrics = compute_metrics(items)
        rows.append(
            {
                "group": key,
                "n": metrics["total"],
                "winrate_pct": metrics["winrate_pct"],
                "total_r": metrics["total_r"],
                "avg_r": metrics["avg_r"],
                "profit_factor": metrics["profit_factor"],
                "tp1_hit_rate_pct": metrics["tp1_hit_rate_pct"],
                "avg_mfe_r": metrics["avg_mfe_r"],
                "avg_mae_r": metrics["avg_mae_r"],
            }
        )
    rows.sort(key=lambda row: (row["total_r"], row["n"]), reverse=True)
    return rows


def all_group_metrics(trades: Iterable[SimulatedTrade]) -> dict[str, list[dict]]:
    items = list(trades)
    return {dimension: group_metrics(items, dimension) for dimension in DIMENSIONS}


def format_number(value, digits: int = 2, suffix: str = "") -> str:
    if value is None:
        return "—"
    if isinstance(value, float) and not math.isfinite(value):
        return "∞"
    return f"{value:.{digits}f}{suffix}"


def format_metrics(metrics: dict) -> str:
    lines = [
        f"Сделок: {metrics['total']} | "
        f"WIN {metrics['wins']} | LOSS {metrics['losses']} | "
        f"BE {metrics['be']} | EXPIRED {metrics['expired']} | "
        f"OPEN {metrics['open']}",
        f"Winrate (WIN/LOSS): {format_number(metrics['winrate_pct'], 1, '%')} | "
        f"Всего: {format_number(metrics['total_r'], 2, 'R')} | "
        f"Средняя: {format_number(metrics['avg_r'], 3, 'R')}",
        f"Profit factor: {format_number(metrics['profit_factor'])} | "
        f"Payoff: {format_number(metrics['payoff'])} | "
        f"Max DD: {format_number(metrics['max_drawdown_r'], 2, 'R')} | "
        f"Recovery: {format_number(metrics['recovery_factor'])}",
        f"TP1: {format_number(metrics['tp1_hit_rate_pct'], 1, '%')} | "
        f"TP2: {format_number(metrics['tp2_hit_rate_pct'], 1, '%')} | "
        f"TP3: {format_number(metrics['tp3_hit_rate_pct'], 1, '%')}",
        f"MFE: {format_number(metrics['avg_mfe_r'], 2, 'R')} | "
        f"MAE: {format_number(metrics['avg_mae_r'], 2, 'R')} | "
        f"Длительность: {format_number(metrics['avg_duration_hours'], 1, 'ч')}",
    ]
    return "\n".join(lines)
