"""Higher-timeframe imbalance (FVG) detection for the journal.

The champion is blind to 4h structure: an unfilled imbalance below a long
entry is a magnet toward the stop, and an old zone edge can cap the take
profits.  Step 1 of the agreed plan is passive: every champion entry is
logged with the nearest unfilled 4h imbalances above and below, so the
epoch can measure whether they actually hurt.  No trading logic changes.

The 4h candles are built from the 1h klines the pipeline already fetches -
zero extra exchange requests.
"""

import logging

import pandas as pd

logger = logging.getLogger(__name__)

FOUR_H_MS = 4 * 3_600_000


def resample_4h(df_1h: pd.DataFrame | None) -> pd.DataFrame | None:
    """Aggregate already-fetched 1h candles into complete 4h candles."""
    if df_1h is None or df_1h.empty:
        return None
    frame = df_1h.sort_values("time").copy()
    frame["bucket"] = (frame["time"] // FOUR_H_MS) * FOUR_H_MS
    # Drop the still-forming last bucket: a partial candle must never
    # create or fill an imbalance.
    sizes = frame.groupby("bucket").size()
    if len(sizes) and sizes.iloc[-1] < 4:
        frame = frame[frame["bucket"] != sizes.index[-1]]
        if frame.empty:
            return None
    grouped = frame.groupby("bucket").agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
    )
    # Drop the still-forming last bucket: a partial candle must never
    # create or fill an imbalance.
    # Drop the still-forming last bucket: a partial candle must never
    # create or fill an imbalance.
    grouped = grouped.reset_index().rename(columns={"bucket": "time"})
    return grouped


def find_unfilled_fvgs(df_4h: pd.DataFrame | None) -> list[dict]:
    """Unfilled 4h imbalances, oldest first.

    A bullish FVG (gap up):  high[c1] < low[c3]  -> zone [high[c1], low[c3]].
    A bearish FVG (gap down): low[c1] > high[c3] -> zone [high[c3], low[c1]].
    Unfilled = no later candle traded into the zone.
    """
    if df_4h is None or len(df_4h) < 3:
        return []
    rows = df_4h.reset_index(drop=True)
    zones: list[dict] = []
    for index in range(len(rows) - 2):
        c1 = rows.iloc[index]
        c3 = rows.iloc[index + 2]
        zone = None
        kind = None
        if float(c1["low"]) > float(c3["high"]):
            kind, zone = "bearish", (float(c3["high"]), float(c1["low"]))
        elif float(c1["high"]) < float(c3["low"]):
            kind, zone = "bullish", (float(c1["high"]), float(c3["low"]))
        if zone is None:
            continue
        filled = False
        for later in range(index + 3, len(rows)):
            low = float(rows.iloc[later]["low"])
            high = float(rows.iloc[later]["high"])
            if low <= zone[1] and high >= zone[0]:
                filled = True
                break
        if not filled:
            zones.append(
                {
                    "kind": kind,
                    "low": zone[0],
                    "high": zone[1],
                    "created_ms": int(c3["time"]),
                }
            )
    return zones


def nearest_zones(
    zones: list[dict], price: float, atr: float
) -> dict:
    """Closest unfilled imbalances above and below the entry, in ATR units.

    Returns a compact journal payload: {above: {...}|None, below: {...}|None}
    where each entry carries the zone edge nearest to the price, both
    boundaries, the distance of the NEAREST edge in ATR and the zone size.
    """
    def pick(candidates, edge_key, other_key):
        if not candidates:
            return None
        best = min(
            candidates,
            key=lambda z: abs(z[edge_key] - price),
        )
        distance_atr = (
            abs(best[edge_key] - price) / atr if atr and atr > 0 else None
        )
        return {
            "kind": best["kind"],
            "near_edge": best[edge_key],
            "far_edge": best[other_key],
            "distance_atr": round(distance_atr, 3) if distance_atr else None,
            "size_atr": (
                round((best["high"] - best["low"]) / atr, 3)
                if atr and atr > 0
                else None
            ),
            "created_ms": best["created_ms"],
        }

    above = [z for z in zones if z["low"] >= price]
    below = [z for z in zones if z["high"] <= price]
    return {
        "above": pick(above, "low", "high"),
        "below": pick(below, "high", "low"),
    }


def entry_context(df_1h: pd.DataFrame | None, price: float, atr: float) -> dict:
    """Full passive context for one champion entry (None-safe)."""
    try:
        zones = find_unfilled_fvgs(resample_4h(df_1h))
    except Exception as exc:  # context must never break the pipeline
        logger.warning("Ошибка расчёта имбалансов: %s", exc)
        return {"above": None, "below": None}
    return nearest_zones(zones, price, atr)
