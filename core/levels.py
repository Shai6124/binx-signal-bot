from dataclasses import dataclass


@dataclass(frozen=True)
class LevelConfig:
    stop_mult: float
    tp1_mult: float
    tp2_mult: float
    tp3_mult: float
    max_risk_pct: float
    min_rr: float


def calculate_levels(
    price: float, atr: float, is_up: bool, config: LevelConfig
) -> dict[str, float] | None:
    """Build stop/TP levels and reject trades with too much risk or bad RR.

    This function is shared by the live signal pipeline and the backtester so
    both always use exactly the same risk model.
    """
    if price <= 0 or atr <= 0 or atr != atr:  # NaN check without pandas
        return None

    sign = 1.0 if is_up else -1.0
    stop = price - sign * config.stop_mult * atr
    tp1 = price + sign * config.tp1_mult * atr
    tp2 = price + sign * config.tp2_mult * atr
    tp3 = price + sign * config.tp3_mult * atr

    risk = abs(price - stop)
    if risk <= 0 or min(stop, tp1, tp2, tp3) <= 0:
        return None

    risk_pct = risk / price * 100
    if risk_pct > config.max_risk_pct:
        return None

    rr1 = abs(tp1 - price) / risk
    if rr1 + 1e-9 < config.min_rr:
        return None

    return {
        "stop": stop,
        "tp1": tp1,
        "tp2": tp2,
        "tp3": tp3,
        "risk": risk,
        "risk_pct": risk_pct,
        "rr1": rr1,
    }
