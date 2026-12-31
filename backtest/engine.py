import csv
import json
import logging
import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd

from backtest.data import INTERVAL_MS
from backtest.metrics import (
    all_group_metrics,
    compute_metrics,
    format_metrics,
    format_number,
)
from backtest.simulate import SimulatedTrade
from config import (
    GLOBAL_SIGNAL_COOLDOWN_SEC,
    MAX_ACTIVE_SIGNALS,
    MAX_SIGNALS_PER_HOUR,
    PER_SYMBOL_COOLDOWN_MIN,
    PUMP_WINDOW_SEC,
    QUICK_THRESHOLD,
    SIGNAL_TTL_HOURS,
    TP1_CLOSE,
    TP1_STOP_FRACTION,
    TP2_CLOSE,
    TP2_STOP_FRACTION,
    TP3_CLOSE,
    TRIGGER_COOLDOWN_SEC,
)
from core.levels import calculate_levels
from core.rate_limiter import SignalRateLimiter
from core.signal_engine import (
    Candidate,
    FeatureRow,
    StrategyConfig,
    features_from_candidate,
    raw_levels_config,
    select_features,
)
from strategies.indicators import (
    check_indicator_strategy,
    market_context_at,
    prepare_indicators,
    timeframe_bias,
)
from strategies.smc import FullSMCStrategy

logger = logging.getLogger(__name__)

FIVE_MIN_MS = 5 * 60 * 1000
ONE_MIN_MS = 60 * 1000

JOURNAL_FIELDS = [
    "time_utc",
    "time_ms",
    "symbol",
    "price",
    "bias",
    "ema20",
    "atr",
    "rsi",
    "adx",
    "distance_atr",
    "stop",
    "tp1",
    "tp2",
    "tp3",
    "risk_pct",
    "rr1",
    "score",
    "smc_ok",
    "ob_low",
    "ob_high",
    "reason",
    "kind",
    "selected",
    "strategy",
    "smc_desc",
    "indicator_details",
]

TRADE_FIELDS = [
    "symbol",
    "direction",
    "strategy",
    "entry",
    "stop",
    "tp1",
    "tp2",
    "tp3",
    "risk",
    "risk_pct",
    "rr1",
    "opened_at_utc",
    "opened_at_ms",
    "expires_at_utc",
    "closed_at_utc",
    "closed_at_ms",
    "status",
    "pnl_r",
    "realized_r",
    "closed_fraction",
    "tp1_hit",
    "tp2_hit",
    "tp3_hit",
    "mae_r",
    "mfe_r",
    "duration_hours",
    "bars_held",
    "score",
    "adx",
    "rsi",
    "atr",
    "distance_atr",
    "exit_price",
]


# Analysis timeframe -> direction timeframe mapping.
# 5m analysis uses 15m+1h for direction (both must agree).
# 1h analysis uses 4h.  4h uses 1d.  1d uses 1d (self-bias).
TF_DIRECTION = {
    "5m": ("15m", "1h"),
    "1h": ("4h",),
    "4h": ("1d",),
    "1d": ("1d",),
}


@dataclass(frozen=True)
class BacktestParams:
    start_ms: int
    end_ms: int
    trigger_mode: str = "pump"
    analysis_tf: str = "5m"
    ttl_hours: float = SIGNAL_TTL_HOURS
    tp_fractions: tuple[float, float, float] = (
        TP1_CLOSE,
        TP2_CLOSE,
        TP3_CLOSE,
    )
    max_active: int = MAX_ACTIVE_SIGNALS
    per_symbol_cooldown_ms: int = PER_SYMBOL_COOLDOWN_MIN * 60_000
    global_cooldown_sec: float = GLOBAL_SIGNAL_COOLDOWN_SEC
    max_signals_per_hour: int = MAX_SIGNALS_PER_HOUR
    pump_threshold: float = QUICK_THRESHOLD
    pump_window_sec: int = PUMP_WINDOW_SEC
    pump_trigger_cooldown_ms: int = TRIGGER_COOLDOWN_SEC * 1000
    feature_max_entry_atr: float = 1.5
    feature_max_risk_pct: float = 10.0
    tp1_stop_fraction: float = TP1_STOP_FRACTION
    tp2_stop_fraction: float = TP2_STOP_FRACTION
    commission_round_trip_pct: float = 0.0
    slippage_pct: float = 0.0
    be_after_favorable_candle: bool = False
    be_at_r: float = 0.0

    @property
    def outcome_step_ms(self) -> int:
        return ONE_MIN_MS if self.trigger_mode == "pump" else FIVE_MIN_MS


@dataclass(frozen=True)
class Trigger:
    symbol: str
    time_ms: int
    index: int
    outcome_index: int
    price: float
    row: FeatureRow


@dataclass
class SymbolSeries:
    symbol: str
    data: dict[str, pd.DataFrame]
    mode: str
    tf: str = "5m"
    feature_max_entry_atr: float = 1.5
    feature_max_risk_pct: float = 10.0
    df: pd.DataFrame = field(init=False)
    prepared: pd.DataFrame = field(init=False)
    times: np.ndarray = field(init=False)
    open: np.ndarray = field(init=False)
    high: np.ndarray = field(init=False)
    low: np.ndarray = field(init=False)
    close: np.ndarray = field(init=False)
    tf_step_ms: int = field(init=False)
    dir_series: list = field(init=False)
    times_pump: np.ndarray = field(init=False)
    close_pump: np.ndarray = field(init=False)
    out_times: np.ndarray = field(init=False)
    out_open: np.ndarray = field(init=False)
    out_high: np.ndarray = field(init=False)
    out_low: np.ndarray = field(init=False)
    out_close: np.ndarray = field(init=False)
    out_step: int = field(init=False)

    def __post_init__(self) -> None:
        # Analysis timeframe data: the engine runs on these candles.
        self.df = (
            self.data[self.tf].sort_values("time").reset_index(drop=True)
        )
        self.prepared = prepare_indicators(self.df)
        self.times = self.df["time"].to_numpy(dtype=np.int64)
        self.open = self.df["open"].to_numpy(dtype=float)
        self.high = self.df["high"].to_numpy(dtype=float)
        self.low = self.df["low"].to_numpy(dtype=float)
        self.close = self.df["close"].to_numpy(dtype=float)
        self.tf_step_ms = INTERVAL_MS[self.tf]

        # Direction timeframe(s): EMA50 bias on the higher TF(s).
        # For 5m analysis both 15m AND 1h must agree.
        self.dir_series = []
        for dir_tf in TF_DIRECTION.get(self.tf, ("1h",)):
            df_dir = self.data.get(dir_tf)
            if df_dir is None or df_dir.empty:
                continue
            df_dir = df_dir.sort_values("time").reset_index(drop=True)
            dir_times = df_dir["time"].to_numpy(dtype=np.int64)
            dir_bias = timeframe_bias(df_dir).to_numpy()
            dir_step = INTERVAL_MS.get(dir_tf, 3_600_000)
            self.dir_series.append((dir_times, dir_bias, dir_step))

        # 1m data for the pump trigger (separate from analysis TF).
        df_1m = self.data.get("1m")
        if df_1m is not None and not df_1m.empty:
            df_1m = df_1m.sort_values("time").reset_index(drop=True)
            self.times_pump = df_1m["time"].to_numpy(dtype=np.int64)
            self.close_pump = df_1m["close"].to_numpy(dtype=float)
        else:
            self.times_pump = np.array([], dtype=np.int64)
            self.close_pump = np.array([], dtype=float)

        # Outcome advancement: pump mode uses 1m candles, everything
        # else uses the analysis timeframe's own candles.
        if self.mode == "pump" and "1m" in self.data:
            df_1m = self.data["1m"].sort_values("time").reset_index(drop=True)
            self.out_times = df_1m["time"].to_numpy(dtype=np.int64)
            self.out_open = df_1m["open"].to_numpy(dtype=float)
            self.out_high = df_1m["high"].to_numpy(dtype=float)
            self.out_low = df_1m["low"].to_numpy(dtype=float)
            self.out_close = df_1m["close"].to_numpy(dtype=float)
            self.out_step = ONE_MIN_MS
        else:
            self.out_times = self.times
            self.out_open = self.open
            self.out_high = self.high
            self.out_low = self.low
            self.out_close = self.close
            self.out_step = self.tf_step_ms

    def index_at(self, time_ms: int) -> int:
        """Latest analysis-TF candle that is fully closed at ``time_ms``."""
        return int(
            np.searchsorted(
                self.times, time_ms - self.tf_step_ms, side="right"
            )
        ) - 1

    def bias_at(self, time_ms: int) -> str | None:
        """Direction TF bias using only candles closed at ``time_ms``.

        All direction TFs must agree.  For 5m analysis, both the 15m
        and the 1h EMA50 must point the same way.
        """
        result: str | None = None
        for dir_times, dir_bias, dir_step in self.dir_series:
            idx = int(
                np.searchsorted(
                    dir_times, time_ms - dir_step, side="right"
                )
            ) - 1
            if idx < 51:
                return None
            value = dir_bias[idx]
            if value not in ("UP", "DOWN"):
                return None
            if result is None:
                result = str(value)
            elif result != value:
                return None
        return result

    def build_row(
        self, time_ms: int, index: int, price: float, bias: str | None
    ) -> FeatureRow:
        when = datetime.fromtimestamp(
            time_ms / 1000, tz=timezone.utc
        ).replace(tzinfo=None)
        if bias not in ("UP", "DOWN"):
            candidate = Candidate(
                symbol=self.symbol,
                time=when,
                price=price,
                bias=None,
                context=None,
                levels=None,
                smc=None,
                indicator=None,
                distance_atr=None,
            )
            return features_from_candidate(candidate, time_ms)

        context = market_context_at(self.prepared, index)
        if context is None:
            candidate = Candidate(
                symbol=self.symbol,
                time=when,
                price=price,
                bias=bias,
                context=None,
                levels=None,
                smc=None,
                indicator=None,
                distance_atr=None,
            )
            return features_from_candidate(candidate, time_ms)

        is_up = bias == "UP"
        levels = calculate_levels(
            price, context["atr"], is_up, raw_levels_config()
        )
        distance_atr = (
            (price - context["ema20"]) / context["atr"]
            if context["atr"] > 0
            else None
        )
        if levels is None:
            candidate = Candidate(
                symbol=self.symbol,
                time=when,
                price=price,
                bias=bias,
                context=context,
                levels=None,
                smc=None,
                indicator=None,
                distance_atr=distance_atr,
            )
            return features_from_candidate(candidate, time_ms)

        # Skip the expensive SMC/indicator work for entries that are clearly
        # outside every tested filter.  The journal still records the reason.
        too_extended = (
            distance_atr is not None
            and abs(distance_atr) > self.feature_max_entry_atr
        )
        too_risky = float(levels["risk_pct"]) > self.feature_max_risk_pct
        if too_extended or too_risky:
            smc = None
            indicator = None
        else:
            closed = self.df.iloc[: index + 1]
            smc = FullSMCStrategy.check_full_setup(
                closed, None, is_up, htf_bias=bias
            )
            indicator = check_indicator_strategy(
                self.df,
                is_up,
                context=context,
                prepared=self.prepared,
                index=index,
            )

        candidate = Candidate(
            symbol=self.symbol,
            time=when,
            price=price,
            bias=bias,
            context=context,
            levels=levels,
            smc=smc,
            indicator=indicator,
            distance_atr=distance_atr,
        )
        return features_from_candidate(candidate, time_ms)

    def last_closed_close(self, time_ms: int) -> tuple[float, int]:
        idx = int(
            np.searchsorted(self.out_times, time_ms - self.out_step, side="right")
        ) - 1
        if idx < 0:
            idx = len(self.out_close) - 1
        return float(self.out_close[idx]), int(self.out_times[idx])


class SignalJournal:
    """Streaming CSV writer for every analysed trigger."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._file = self.path.open("w", newline="", encoding="utf-8")
        self._writer = csv.DictWriter(self._file, fieldnames=JOURNAL_FIELDS)
        self._writer.writeheader()
        self.rows = 0

    def write(
        self,
        row: FeatureRow,
        reason: str,
        kind: str | None,
        selected: bool,
        strategy: str = "",
    ) -> None:
        self._writer.writerow(
            {
                "time_utc": _iso(row.time_ms),
                "time_ms": row.time_ms,
                "symbol": row.symbol,
                "price": row.price,
                "bias": row.bias or "",
                "ema20": _num(row.ema20),
                "atr": _num(row.atr),
                "rsi": _num(row.rsi),
                "adx": _num(row.adx),
                "distance_atr": _num(row.distance_atr),
                "stop": _num(row.stop),
                "tp1": _num(row.tp1),
                "tp2": _num(row.tp2),
                "tp3": _num(row.tp3),
                "risk_pct": _num(row.risk_pct),
                "rr1": _num(row.rr1),
                "score": row.score if row.score is not None else "",
                "smc_ok": int(row.smc_ok),
                "ob_low": _num(row.ob_low),
                "ob_high": _num(row.ob_high),
                "reason": reason,
                "kind": kind or "",
                "selected": int(selected),
                "strategy": strategy,
                "smc_desc": row.smc_desc,
                "indicator_details": row.indicator_details,
            }
        )
        self.rows += 1

    def close(self) -> None:
        self._file.close()


def _num(value: float | None) -> str:
    if value is None:
        return ""
    return f"{value:.10g}"


def _iso(time_ms: int) -> str:
    return datetime.fromtimestamp(
        time_ms / 1000, tz=timezone.utc
    ).isoformat()


def build_triggers(
    series_by_symbol: dict[str, SymbolSeries],
    params: BacktestParams,
) -> list[Trigger]:
    triggers: list[Trigger] = []
    for symbol, series in series_by_symbol.items():
        before = len(triggers)
        if params.trigger_mode == "pump":
            if len(series.times_pump) < 2:
                logger.warning("%s: нет 1m данных, пропуск", symbol)
                continue
            k = max(1, int(round(params.pump_window_sec / 60)))
            last_trigger = -10**18
            for j in range(k, len(series.times_pump)):
                time_ms = int(series.times_pump[j]) + ONE_MIN_MS
                if time_ms < params.start_ms or time_ms > params.end_ms:
                    continue
                ref = float(series.close_pump[j - k])
                current = float(series.close_pump[j])
                if ref <= 0:
                    continue
                change = (current - ref) / ref
                if abs(change) < params.pump_threshold:
                    continue
                if time_ms - last_trigger < params.pump_trigger_cooldown_ms:
                    continue
                last_trigger = time_ms

                index = series.index_at(time_ms)
                if index < 34:
                    continue
                bias = series.bias_at(time_ms)
                row = series.build_row(time_ms, index, current, bias)
                triggers.append(
                    Trigger(
                        symbol=symbol,
                        time_ms=time_ms,
                        index=index,
                        outcome_index=j,
                        price=current,
                        row=row,
                    )
                )
        else:
            for i in range(34, len(series.times)):
                time_ms = int(series.times[i]) + series.tf_step_ms
                if time_ms < params.start_ms or time_ms > params.end_ms:
                    continue
                bias = series.bias_at(time_ms)
                price = float(series.close[i])
                row = series.build_row(time_ms, i, price, bias)
                triggers.append(
                    Trigger(
                        symbol=symbol,
                        time_ms=time_ms,
                        index=i,
                        outcome_index=i,
                        price=price,
                        row=row,
                    )
                )
        logger.info(
            "%s: %s триггеров (всего %s)",
            symbol,
            len(triggers) - before,
            len(triggers),
        )

    triggers.sort(key=lambda item: (item.time_ms, item.symbol))
    return triggers


def _advance_trade(
    series: SymbolSeries, trade: SimulatedTrade, time_ms: int
) -> None:
    while (
        trade.status == "ACTIVE"
        and trade.next_index < len(series.out_times)
    ):
        idx = trade.next_index
        open_time = int(series.out_times[idx])
        close_time = open_time + series.out_step
        if close_time > time_ms:
            break
        trade.process_candle(
            float(series.out_open[idx]),
            float(series.out_high[idx]),
            float(series.out_low[idx]),
            float(series.out_close[idx]),
            open_time,
            close_time,
        )
        trade.next_index += 1

    if trade.status == "ACTIVE" and time_ms >= trade.expires_at_ms:
        trade.expire(trade.last_price, time_ms)


def simulate(
    series_by_symbol: dict[str, SymbolSeries],
    triggers: Iterable[Trigger],
    config: StrategyConfig,
    params: BacktestParams,
    journal: SignalJournal | None = None,
) -> list[SimulatedTrade]:
    """Replay triggers through the portfolio and outcome model."""
    items = list(triggers)
    active: dict[str, SimulatedTrade] = {}
    last_signal: dict[str, int] = {}
    limiter = SignalRateLimiter(
        params.global_cooldown_sec, params.max_signals_per_hour
    )
    trades: list[SimulatedTrade] = []

    def advance_all(time_ms: int) -> None:
        for symbol, trade in list(active.items()):
            _advance_trade(series_by_symbol[symbol], trade, time_ms)
            if trade.status != "ACTIVE":
                trades.append(active.pop(symbol))

    def write_rejection(
        trigger: Trigger, reason: str, kind: str | None = None
    ) -> None:
        if journal is not None:
            journal.write(
                trigger.row, reason, kind, False, strategy=""
            )

    i = 0
    while i < len(items):
        time_ms = items[i].time_ms
        advance_all(time_ms)
        while i < len(items) and items[i].time_ms == time_ms:
            trigger = items[i]
            i += 1
            symbol = trigger.symbol
            row = trigger.row

            if symbol in active:
                write_rejection(trigger, "active")
                continue
            last = last_signal.get(symbol)
            if (
                last is not None
                and time_ms - last < params.per_symbol_cooldown_ms
            ):
                write_rejection(trigger, "cooldown")
                continue
            if len(active) >= params.max_active:
                write_rejection(trigger, "max_active")
                continue

            kind, reason = select_features(row, config)
            if kind is None:
                write_rejection(trigger, reason)
                continue

            if not limiter.allow(time_ms / 1000.0):
                write_rejection(trigger, "rate_limit", kind)
                continue

            levels = {
                "stop": row.stop,
                "tp1": row.tp1,
                "tp2": row.tp2,
                "tp3": row.tp3,
                "risk": row.risk,
            }
            if any(value is None for value in levels.values()):
                write_rejection(trigger, "risk", kind)
                continue
            if row.bias not in ("UP", "DOWN"):
                write_rejection(trigger, "htf", kind)
                continue

            trade = SimulatedTrade(
                symbol=symbol,
                direction=row.bias,
                entry=trigger.price,
                stop=float(levels["stop"]),
                tp1=float(levels["tp1"]),
                tp2=float(levels["tp2"]),
                tp3=float(levels["tp3"]),
                risk=float(levels["risk"]),
                opened_at_ms=time_ms,
                expires_at_ms=time_ms + int(params.ttl_hours * 3_600_000),
                strategy=kind,
                features=row,
                fractions=params.tp_fractions,
                tp1_stop_fraction=params.tp1_stop_fraction,
                tp2_stop_fraction=params.tp2_stop_fraction,
                commission_round_trip_pct=params.commission_round_trip_pct,
                slippage_pct=params.slippage_pct,
                be_after_favorable_candle=params.be_after_favorable_candle,
                be_at_r=params.be_at_r,
                entry_index=trigger.outcome_index,
                next_index=trigger.outcome_index + 1,
            )
            active[symbol] = trade
            last_signal[symbol] = time_ms
            if journal is not None:
                journal.write(row, "ok", kind, True, strategy=kind)

    advance_all(params.end_ms)
    for symbol, trade in list(active.items()):
        last_price, last_time = series_by_symbol[symbol].last_closed_close(
            params.end_ms
        )
        trade.close_open(last_price, last_time)
        trades.append(active.pop(symbol))

    trades.sort(key=lambda item: (item.opened_at_ms, item.symbol))
    return trades


def run_walk_forward(
    series_by_symbol: dict[str, SymbolSeries],
    triggers: list[Trigger],
    config: StrategyConfig,
    params: BacktestParams,
    folds: int,
) -> tuple[list[dict], list[SimulatedTrade]]:
    if folds < 2:
        return [], []
    span = params.end_ms - params.start_ms
    boundaries = [
        params.start_ms + span * index // folds for index in range(folds + 1)
    ]
    rows: list[dict] = []
    all_trades: list[SimulatedTrade] = []
    for index in range(folds):
        fold_start = boundaries[index]
        fold_end = boundaries[index + 1]
        fold_triggers = [
            trigger
            for trigger in triggers
            if fold_start <= trigger.time_ms < fold_end
        ]
        fold_params = replace(
            params, start_ms=fold_start, end_ms=fold_end
        )
        trades = simulate(
            series_by_symbol, fold_triggers, config, fold_params
        )
        all_trades.extend(trades)
        metrics = compute_metrics(trades)
        rows.append(
            {
                "fold": index + 1,
                "start": _iso(fold_start),
                "end": _iso(fold_end),
                "metrics": metrics,
            }
        )
    return rows, all_trades


def _variant_configs(base: StrategyConfig) -> list[tuple[str, str, StrategyConfig]]:
    variants: list[tuple[str, str, StrategyConfig]] = [
        ("baseline", "текущие настройки", base)
    ]

    def add(name: str, value, config: StrategyConfig) -> None:
        variants.append((name, str(value), config))

    for value in (5, 6, 7, 8):
        if value != base.score_threshold:
            add("score_threshold", value, replace(base, score_threshold=value))
    for value in (0.5, 0.65, 0.8, 1.0):
        if abs(value - base.max_entry_atr) > 1e-9:
            add("max_entry_atr", value, replace(base, max_entry_atr=value))
    for value in (15.0, 20.0, 25.0, 30.0):
        if abs(value - base.min_adx) > 1e-9:
            add("min_adx", value, replace(base, min_adx=value))
    for value in (0.5, 1.0, 1.5):
        if abs(value - base.max_ob_atr) > 1e-9:
            add("max_ob_atr", value, replace(base, max_ob_atr=value))
    if base.use_smc:
        add("use_smc", "off", replace(base, use_smc=False))
    return variants


def run_sensitivity(
    series_by_symbol: dict[str, SymbolSeries],
    triggers: list[Trigger],
    config: StrategyConfig,
    params: BacktestParams,
) -> list[dict]:
    rows: list[dict] = []
    for name, value, variant in _variant_configs(config):
        trades = simulate(
            series_by_symbol, triggers, variant, params
        )
        metrics = compute_metrics(trades)
        rows.append(
            {
                "parameter": name,
                "value": value,
                "metrics": metrics,
            }
        )
    return rows


def write_trades_csv(path: str | Path, trades: Iterable[SimulatedTrade]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=TRADE_FIELDS)
        writer.writeheader()
        for trade in trades:
            feature = trade.features
            writer.writerow(
                {
                    "symbol": trade.symbol,
                    "direction": trade.direction,
                    "strategy": trade.strategy,
                    "entry": f"{trade.entry:.10g}",
                    "stop": f"{trade.stop:.10g}",
                    "tp1": f"{trade.tp1:.10g}",
                    "tp2": f"{trade.tp2:.10g}",
                    "tp3": f"{trade.tp3:.10g}",
                    "risk": f"{trade.risk:.10g}",
                    "risk_pct": _num(feature.risk_pct if feature else None),
                    "rr1": _num(feature.rr1 if feature else None),
                    "opened_at_utc": _iso(trade.opened_at_ms),
                    "opened_at_ms": trade.opened_at_ms,
                    "expires_at_utc": _iso(trade.expires_at_ms),
                    "closed_at_utc": (
                        _iso(trade.exit_time_ms)
                        if trade.exit_time_ms is not None
                        else ""
                    ),
                    "closed_at_ms": trade.exit_time_ms or "",
                    "status": trade.status,
                    "pnl_r": f"{trade.pnl_r:.6f}",
                    "realized_r": f"{trade.realized_r:.6f}",
                    "closed_fraction": f"{trade.closed_fraction:.4f}",
                    "tp1_hit": int(trade.tp1_hit),
                    "tp2_hit": int(trade.tp2_hit),
                    "tp3_hit": int(trade.tp3_hit),
                    "mae_r": f"{trade.mae_r:.6f}",
                    "mfe_r": f"{trade.mfe_r:.6f}",
                    "duration_hours": f"{trade.duration_hours:.4f}",
                    "bars_held": trade.bars_held,
                    "score": feature.score if feature else "",
                    "adx": _num(feature.adx if feature else None),
                    "rsi": _num(feature.rsi if feature else None),
                    "atr": _num(feature.atr if feature else None),
                    "distance_atr": _num(
                        feature.distance_atr if feature else None
                    ),
                    "exit_price": (
                        f"{trade.exit_price:.10g}"
                        if trade.exit_price is not None
                        else ""
                    ),
                }
            )


def _clean_json(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: _clean_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_clean_json(item) for item in value]
    return value


def write_json(path: str | Path, payload: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(_clean_json(payload), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _markdown_table(rows: list[dict], columns: list[tuple[str, str]]) -> str:
    if not rows:
        return "_Нет данных._\n"
    header = "| " + " | ".join(label for _key, label in columns) + " |"
    separator = "|" + "|".join("---" for _ in columns) + "|"
    lines = [header, separator]
    for row in rows:
        cells = []
        for key, _label in columns:
            value = row.get(key)
            if isinstance(value, float):
                cells.append(format_number(value, 2))
            elif value is None:
                cells.append("—")
            else:
                cells.append(str(value))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def write_report(
    path: str | Path,
    *,
    symbols: list[str],
    mode: str,
    days: int,
    config: StrategyConfig,
    params: BacktestParams,
    metrics: dict,
    groups: dict[str, list[dict]],
    walk_forward: list[dict],
    walk_forward_aggregate: dict | None,
    sensitivity: list[dict],
    trigger_count: int,
) -> None:
    lines: list[str] = []
    lines.append("# Бэктест сигнального бота\n")
    lines.append(
        f"Период: {_iso(params.start_ms)} — {_iso(params.end_ms)} "
        f"({days} дней)\n"
    )
    lines.append(
        f"Режим триггеров: **{mode}** · символов: {len(symbols)} · "
        f"проанализировано триггеров: {trigger_count}\n"
    )
    lines.append(
        "Настройки: "
        f"score≥{config.score_threshold}, ADX≥{config.min_adx:g}, "
        f"entry≤{config.max_entry_atr:g} ATR, OB≤{config.max_ob_atr:g} ATR, "
        f"SMC={'вкл' if config.use_smc else 'выкл'}, "
        f"risk≤{config.levels.max_risk_pct:g}%\n"
    )
    lines.append("## Итоги\n")
    lines.append("```\n" + format_metrics(metrics) + "\n```\n")

    if walk_forward:
        lines.append("## Walk-forward\n")
        lines.append(
            "Каждый фолд — независимый прогон с чистым портфелем. "
            "Позиции на границе закрываются по последней цене.\n"
        )
        rows = []
        for item in walk_forward:
            item_metrics = item["metrics"]
            rows.append(
                {
                    "fold": item["fold"],
                    "period": f"{item['start'][:10]} — {item['end'][:10]}",
                    "n": item_metrics["total"],
                    "winrate": item_metrics["winrate_pct"],
                    "total_r": item_metrics["total_r"],
                    "pf": item_metrics["profit_factor"],
                    "dd": item_metrics["max_drawdown_r"],
                }
            )
        lines.append(
            _markdown_table(
                rows,
                [
                    ("fold", "Фолд"),
                    ("period", "Период"),
                    ("n", "Сделок"),
                    ("winrate", "Winrate %"),
                    ("total_r", "Total R"),
                    ("pf", "PF"),
                    ("dd", "Max DD R"),
                ],
            )
        )
        if walk_forward_aggregate:
            aggregate = walk_forward_aggregate
            lines.append(
                "**Итого по фолдам:** "
                f"сделок {aggregate.get('total', 0)}, "
                f"winrate {format_number(aggregate.get('winrate_pct'), 1, '%')}, "
                f"total {format_number(aggregate.get('total_r'), 2, 'R')}, "
                f"PF {format_number(aggregate.get('profit_factor'))}, "
                f"max DD {format_number(aggregate.get('max_drawdown_r'), 2, 'R')}.\n"
            )

    if sensitivity:
        lines.append("## Чувствительность\n")
        rows = []
        for item in sensitivity:
            item_metrics = item["metrics"]
            rows.append(
                {
                    "parameter": item["parameter"],
                    "value": item["value"],
                    "n": item_metrics["total"],
                    "winrate": item_metrics["winrate_pct"],
                    "total_r": item_metrics["total_r"],
                    "pf": item_metrics["profit_factor"],
                    "dd": item_metrics["max_drawdown_r"],
                }
            )
        lines.append(
            _markdown_table(
                rows,
                [
                    ("parameter", "Параметр"),
                    ("value", "Значение"),
                    ("n", "Сделок"),
                    ("winrate", "Winrate %"),
                    ("total_r", "Total R"),
                    ("pf", "PF"),
                    ("dd", "Max DD R"),
                ],
            )
        )

    lines.append("## Разбивка по признакам\n")
    titles = {
        "strategy": "Стратегия",
        "symbol": "Символ",
        "direction": "Направление",
        "session": "Сессия (UTC)",
        "score": "Score",
        "adx": "ADX",
        "rsi": "RSI",
        "volatility": "Волатильность (ATR%)",
        "distance": "Расстояние до EMA20",
        "rr": "RR до TP1",
    }
    for dimension in (
        "strategy",
        "direction",
        "symbol",
        "score",
        "adx",
        "rsi",
        "session",
        "volatility",
        "distance",
        "rr",
    ):
        rows = groups.get(dimension, [])
        if not rows:
            continue
        lines.append(f"### {titles.get(dimension, dimension)}\n")
        lines.append(
            _markdown_table(
                rows,
                [
                    ("group", "Группа"),
                    ("n", "Сделок"),
                    ("winrate_pct", "Winrate %"),
                    ("total_r", "Total R"),
                    ("avg_r", "Avg R"),
                    ("profit_factor", "PF"),
                    ("tp1_hit_rate_pct", "TP1 %"),
                    ("avg_mfe_r", "MFE R"),
                    ("avg_mae_r", "MAE R"),
                ],
            )
        )

    lines.append("## Ограничения\n")
    lines.append(
        "- Внутри 5m/1m свечи порядок касаний TP и стопа неизвестен; "
        "используется приближение трекера: бычья свеча — сначала low, "
        "потом high, медвежья — наоборот.\n"
        "- Комиссии, проскальзывание и funding не учтены. Результат в R, "
        "а не в долларах.\n"
        "- Режим `pump` повторяет живой триггер (рост/падение за ~1 минуту), "
        "режим `candle` проверяет каждый закрытый 5m бар и даёт больше "
        "сделок для статистики.\n"
        "- Walk-forward здесь — проверка устойчивости во времени, а не "
        "оптимизация параметров на обучающем окне.\n"
        "- SMC в бэктесте использует последнюю закрытую 5m свечу как "
        "текущую; живой бот видит ещё и формирующуюся свечу.\n"
    )
    Path(path).write_text("\n".join(lines), encoding="utf-8")
