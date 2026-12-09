from dataclasses import dataclass, field
from datetime import datetime

from config import (
    ATR_STOP_MULT,
    INDICATOR_SCORE_THRESHOLD,
    MAX_ENTRY_ATR,
    MAX_OB_ATR,
    MAX_RSI_UP,
    MAX_RISK_PCT,
    MIN_ADX,
    MIN_RSI_DOWN,
    MIN_RR_RATIO,
    TP1_ATR_MULT,
    TP2_ATR_MULT,
    TP3_ATR_MULT,
)
from core.levels import LevelConfig, calculate_levels
from strategies.indicators import (
    check_indicator_strategy,
    htf_bias,
    market_context,
    market_context_at,
)
from strategies.smc import FullSMCStrategy


def _default_levels() -> LevelConfig:
    return LevelConfig(
        stop_mult=ATR_STOP_MULT,
        tp1_mult=TP1_ATR_MULT,
        tp2_mult=TP2_ATR_MULT,
        tp3_mult=TP3_ATR_MULT,
        max_risk_pct=MAX_RISK_PCT,
        min_rr=MIN_RR_RATIO,
    )


def raw_levels_config() -> LevelConfig:
    """Levels without the account-risk filter.

    The backtester needs the raw stop/TP geometry to test different risk
    limits.  The live path uses the same geometry but rejects too-wide stops in
    :func:`select_features`, so both paths make the same decision.
    """
    return LevelConfig(
        stop_mult=ATR_STOP_MULT,
        tp1_mult=TP1_ATR_MULT,
        tp2_mult=TP2_ATR_MULT,
        tp3_mult=TP3_ATR_MULT,
        max_risk_pct=1e9,
        min_rr=0.0,
    )


@dataclass(frozen=True)
class StrategyConfig:
    """All entry filters in one place, shared by live and backtest."""

    score_threshold: int = INDICATOR_SCORE_THRESHOLD
    min_adx: float = MIN_ADX
    max_rsi_up: float = MAX_RSI_UP
    min_rsi_down: float = MIN_RSI_DOWN
    max_entry_atr: float = MAX_ENTRY_ATR
    max_ob_atr: float = MAX_OB_ATR
    use_smc: bool = True
    levels: LevelConfig = field(default_factory=_default_levels)


@dataclass
class Candidate:
    """A trigger with all features, before the final filters are applied."""

    symbol: str
    time: datetime
    price: float
    bias: str | None
    context: dict | None
    levels: dict | None
    smc: dict | None
    indicator: dict | None
    distance_atr: float | None


@dataclass(slots=True)
class FeatureRow:
    """Compact, serialisable signal DNA row.

    The backtester builds one row per analysed trigger and caches it.  The
    same selection function is used live, so a backtest cannot silently drift
    away from the bot's rules.
    """

    symbol: str
    time: datetime
    time_ms: int
    price: float
    bias: str | None
    ema20: float | None
    atr: float | None
    rsi: float | None
    adx: float | None
    distance_atr: float | None
    stop: float | None
    tp1: float | None
    tp2: float | None
    tp3: float | None
    risk: float | None
    risk_pct: float | None
    rr1: float | None
    smc_ok: bool
    ob_low: float | None
    ob_high: float | None
    score: int | None
    max_score: int
    smc_desc: str
    indicator_details: str
    macd_ok: bool = False

    def context_missing(self) -> bool:
        return (
            self.ema20 is None
            or self.atr is None
            or self.rsi is None
            or self.adx is None
        )

    def levels_missing(self) -> bool:
        return (
            self.stop is None
            or self.tp1 is None
            or self.tp2 is None
            or self.tp3 is None
        )


@dataclass
class SignalDecision:
    kind: str
    symbol: str
    time: datetime
    price: float
    bias: str
    is_up: bool
    context: dict
    levels: dict
    smc: dict | None = None
    indicator: dict | None = None


def ob_near_values(
    price: float,
    ob_low: float | None,
    ob_high: float | None,
    atr: float | None,
    max_atr: float,
) -> bool:
    """True when price is inside or next to the order block."""
    if ob_low is None or ob_high is None or atr is None or atr <= 0:
        return False
    limit = max_atr * atr
    return float(ob_low) - limit <= price <= float(ob_high) + limit


def ob_near_price(
    price: float, ob: dict | None, atr: float, max_atr: float
) -> bool:
    if ob is None:
        return False
    return ob_near_values(
        price, float(ob["low"]), float(ob["high"]), atr, max_atr
    )


def features_from_candidate(
    candidate: Candidate, time_ms: int = 0
) -> FeatureRow:
    context = candidate.context or {}
    levels = candidate.levels or {}
    smc = candidate.smc
    ob = smc.get("ob") if smc else None
    indicator = candidate.indicator
    score = int(indicator["score"]) if indicator else None
    max_score = int(indicator.get("max_score", 10)) if indicator else 10
    details = (
        "; ".join(str(item) for item in indicator.get("details", []))
        if indicator
        else ""
    )
    smc_desc = ""
    if smc:
        sweep = smc.get("sweep") or {}
        order_block = smc.get("ob") or {}
        smc_desc = " | ".join(
            part
            for part in (sweep.get("desc"), order_block.get("desc"))
            if part
        )
    return FeatureRow(
        symbol=candidate.symbol,
        time=candidate.time,
        time_ms=int(time_ms),
        price=float(candidate.price),
        bias=candidate.bias,
        ema20=_opt_float(context.get("ema20")),
        atr=_opt_float(context.get("atr")),
        rsi=_opt_float(context.get("rsi")),
        adx=_opt_float(context.get("adx")),
        distance_atr=_opt_float(candidate.distance_atr),
        stop=_opt_float(levels.get("stop")),
        tp1=_opt_float(levels.get("tp1")),
        tp2=_opt_float(levels.get("tp2")),
        tp3=_opt_float(levels.get("tp3")),
        risk=_opt_float(levels.get("risk")),
        risk_pct=_opt_float(levels.get("risk_pct")),
        rr1=_opt_float(levels.get("rr1")),
        smc_ok=smc is not None,
        ob_low=_opt_float(ob.get("low")) if ob else None,
        ob_high=_opt_float(ob.get("high")) if ob else None,
        score=score,
        max_score=max_score,
        smc_desc=smc_desc,
        indicator_details=details,
        macd_ok=bool(indicator.get("macd_ok")) if indicator else False,
    )


def _opt_float(value) -> float | None:
    if value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result else None


def select_features(
    row: FeatureRow, config: StrategyConfig
) -> tuple[str | None, str]:
    """Return ``(kind, reason)`` for one signal-DNA row.

    ``kind`` is ``"smc"``, ``"indicator"`` or ``None``.  ``reason`` is always
    a short machine-readable code; ``"ok"`` means the signal was selected.
    """
    if row.bias not in ("UP", "DOWN"):
        return None, "htf"
    if row.context_missing():
        return None, "context"
    if row.levels_missing():
        return None, "risk"
    if row.distance_atr is None:
        return None, "context"
    if abs(row.distance_atr) > config.max_entry_atr:
        return None, "extended"
    if (
        row.risk_pct is not None
        and row.risk_pct > config.levels.max_risk_pct
    ):
        return None, "risk"
    if row.rr1 is not None and row.rr1 + 1e-9 < config.levels.min_rr:
        # A separate code from "risk": the stop is fine, but TP1 is too
        # close to justify the entry.  The journal must tell them apart.
        return None, "rr"

    is_up = row.bias == "UP"

    # SMC guard: a sweep/BOS in a weak, choppy trend (ADX below the
    # threshold) is noise, not structure.  The live epoch showed all SMC
    # losses entering at ADX 12-18 while the indicator path demanded 20+.
    if (
        config.use_smc
        and row.smc_ok
        and row.adx is not None
        and row.adx >= config.min_adx
        and ob_near_values(
            row.price,
            row.ob_low,
            row.ob_high,
            row.atr,
            config.max_ob_atr,
        )
    ):
        return "smc", "ok"

    if row.score is None:
        return (
            None,
            "smc_ob" if (config.use_smc and row.smc_ok) else "no_setup",
        )

    if row.adx is None:
        return None, "context"
    if row.adx < config.min_adx:
        return None, "adx"
    if is_up and row.rsi is not None and row.rsi > config.max_rsi_up:
        return None, "rsi"
    if (
        not is_up
        and row.rsi is not None
        and row.rsi < config.min_rsi_down
    ):
        return None, "rsi"
    if not row.macd_ok:
        # Combinatorics verdict: trades without MACD confirmation are net
        # negative under every other component mix.  MACD is required.
        return None, "macd"
    if row.score < config.score_threshold:
        return None, "score"
    return "indicator", "ok"


def analyze_setup(
    df_5m,
    df_15m,
    df_1h,
    price: float,
    symbol: str,
    when: datetime,
    levels_config: LevelConfig,
    prepared=None,
    bias: str | None = None,
    index: int | None = None,
) -> Candidate:
    """Compute all features for one trigger without applying entry filters."""
    if bias is None:
        bias = htf_bias(df_15m, df_1h)

    if bias not in ("UP", "DOWN"):
        return Candidate(
            symbol=symbol,
            time=when,
            price=price,
            bias=None,
            context=None,
            levels=None,
            smc=None,
            indicator=None,
            distance_atr=None,
        )

    if prepared is not None:
        if index is None:
            index = len(prepared) - 2
        context = market_context_at(prepared, index)
    else:
        context = market_context(df_5m)

    if context is None:
        return Candidate(
            symbol=symbol,
            time=when,
            price=price,
            bias=bias,
            context=None,
            levels=None,
            smc=None,
            indicator=None,
            distance_atr=None,
        )

    is_up = bias == "UP"
    levels = calculate_levels(price, context["atr"], is_up, levels_config)
    distance_atr = (
        (price - context["ema20"]) / context["atr"]
        if context["atr"] > 0
        else None
    )

    if levels is None:
        return Candidate(
            symbol=symbol,
            time=when,
            price=price,
            bias=bias,
            context=context,
            levels=None,
            smc=None,
            indicator=None,
            distance_atr=distance_atr,
        )

    smc = FullSMCStrategy.check_full_setup(
        df_5m, df_1h, is_up, htf_bias=bias
    )
    indicator = check_indicator_strategy(
        df_5m, is_up, context=context, prepared=prepared, index=index
    )
    return Candidate(
        symbol=symbol,
        time=when,
        price=price,
        bias=bias,
        context=context,
        levels=levels,
        smc=smc,
        indicator=indicator,
        distance_atr=distance_atr,
    )


def select_signal(
    candidate: Candidate, config: StrategyConfig
) -> SignalDecision | None:
    """Apply the same filters as the live bot and return the selected setup."""
    kind, _reason = select_features(
        features_from_candidate(candidate), config
    )
    if kind is None:
        return None
    if candidate.context is None or candidate.levels is None:
        return None
    return SignalDecision(
        kind=kind,
        symbol=candidate.symbol,
        time=candidate.time,
        price=candidate.price,
        bias=candidate.bias or "",
        is_up=candidate.bias == "UP",
        context=candidate.context,
        levels=candidate.levels,
        smc=candidate.smc,
        indicator=candidate.indicator,
    )


def rejection_reason(
    candidate: Candidate, config: StrategyConfig
) -> str:
    """Human-readable reason why a candidate was not selected."""
    _kind, reason = select_features(
        features_from_candidate(candidate), config
    )
    return reason
