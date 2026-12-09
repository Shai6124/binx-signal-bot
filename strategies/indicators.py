import pandas as pd
import ta

from config import VOLUME_SPIKE_MIN


def _closed(df: pd.DataFrame) -> pd.DataFrame | None:
    """Return only finished candles.

    The last BingX candle is still forming.  Indicators calculated on it
    repaint until the candle closes, which made signals look random on the
    chart.  All scoring below uses closed candles; the live price is used only
    as the entry level.
    """
    if df is None or len(df) < 2:
        return None
    return df.iloc[:-1]


def timeframe_bias(df: pd.DataFrame) -> pd.Series:
    """Return UP/DOWN for every candle of one timeframe.

    A candle is UP when its close is above EMA50.  The series is used by the
    backtester to avoid recomputing EMA50 for every trigger.  The live
    ``htf_bias`` uses the last *closed* value of this series.
    """
    close = df["close"]
    ema50 = ta.trend.EMAIndicator(close, window=50).ema_indicator()
    bias = pd.Series(index=df.index, dtype=object)
    bias[close > ema50] = "UP"
    bias[close < ema50] = "DOWN"
    return bias


def htf_bias(df_15m: pd.DataFrame, df_1h: pd.DataFrame) -> str | None:
    """Return UP/DOWN only when 15m and 1h trends agree.

    Trend is price above/below EMA50 on both timeframes.  The unfinished candle
    is ignored, so the bias cannot flip intrabar.  When the timeframes disagree
    the market is choppy and the bot stays out instead of shorting a pullback
    in an uptrend.
    """

    def one_timeframe(df: pd.DataFrame) -> str | None:
        closed = _closed(df)
        if closed is None or len(closed) < 52:
            return None
        value = timeframe_bias(closed).iloc[-1]
        return value if value in ("UP", "DOWN") else None

    short = one_timeframe(df_15m)
    long = one_timeframe(df_1h)
    if short is not None and short == long:
        return short
    return None


def prepare_indicators(df_5m: pd.DataFrame) -> pd.DataFrame:
    """Precompute all 5m indicator columns once.

    The live bot only needs the last closed row, but the backtester evaluates
    thousands of triggers.  Computing EMA/MACD/SAR/RSI/ADX for the whole series
    once is dramatically faster than recalculating them for every trigger.
    """
    prepared = df_5m.copy()
    close = prepared["close"]
    high = prepared["high"]
    low = prepared["low"]
    volume = prepared["volume"]

    prepared["ema9"] = ta.trend.EMAIndicator(close, window=9).ema_indicator()
    prepared["ema20"] = ta.trend.EMAIndicator(close, window=20).ema_indicator()
    prepared["ema21"] = ta.trend.EMAIndicator(close, window=21).ema_indicator()
    prepared["atr"] = ta.volatility.AverageTrueRange(
        high=high, low=low, close=close, window=14
    ).average_true_range()
    prepared["rsi"] = ta.momentum.RSIIndicator(close, window=14).rsi()
    prepared["adx"] = ta.trend.ADXIndicator(
        high=high, low=low, close=close, window=14
    ).adx()

    macd = ta.trend.MACD(
        close, window_slow=26, window_fast=12, window_sign=9
    )
    prepared["macd"] = macd.macd()
    prepared["macd_signal"] = macd.macd_signal()
    prepared["bb_mid"] = ta.volatility.BollingerBands(
        close, window=20, window_dev=2
    ).bollinger_mavg()
    bb = ta.volatility.BollingerBands(close, window=20, window_dev=2)
    prepared["bb_upper"] = bb.bollinger_hband()
    prepared["bb_lower"] = bb.bollinger_lband()
    # Squeeze state: current band width vs its own 20-bar average.  A
    # compression below 70% of the norm precedes volatility expansion -
    # this replaces the dead "price above BB mid" point in the score.
    band_width = (prepared["bb_upper"] - prepared["bb_lower"]) / close
    prepared["bb_width"] = band_width
    prepared["bb_width_avg20"] = (
        band_width.rolling(20).mean().shift(1)
    )
    prepared["sar"] = ta.trend.PSARIndicator(
        high=high, low=low, close=close, step=0.02, max_step=0.2
    ).psar()

    # Average volume of the 20 candles *before* the current one.  The live
    # candle is never included.
    prepared["vol_avg20"] = volume.rolling(20).mean().shift(1)
    return prepared


def market_context_at(prepared: pd.DataFrame, index: int) -> dict | None:
    """Stable 5m context at one closed candle."""
    if prepared is None or index < 0 or index >= len(prepared):
        return None
    row = prepared.iloc[index]
    values = (row["ema20"], row["atr"], row["rsi"], row["adx"])
    if any(pd.isna(value) for value in values):
        return None
    return {
        "ema20": float(row["ema20"]),
        "atr": float(row["atr"]),
        "rsi": float(row["rsi"]),
        "adx": float(row["adx"]),
        "close": float(row["close"]),
    }


def market_context(df_5m: pd.DataFrame) -> dict | None:
    """Stable 5m context: EMA20, ATR, RSI and ADX on closed candles."""
    if df_5m is None or len(df_5m) < 36:
        return None
    prepared = prepare_indicators(df_5m)
    index = len(prepared) - 2
    return market_context_at(prepared, index)


def score_at(
    prepared: pd.DataFrame,
    index: int,
    is_up: bool,
    context: dict | None = None,
) -> dict | None:
    """Score a trend-following 5m setup at one closed candle."""
    if prepared is None or index < 0 or index >= len(prepared):
        return None

    ctx = context or market_context_at(prepared, index)
    if ctx is None:
        return None

    row = prepared.iloc[index]
    current_close = float(row["close"])
    ema9 = row["ema9"]
    ema21 = row["ema21"]
    macd = row["macd"]
    macd_sig = row["macd_signal"]
    bb_width = row["bb_width"]
    bb_width_avg = row["bb_width_avg20"]
    rsi = ctx["rsi"]
    adx = ctx["adx"]

    avg_vol = row["vol_avg20"]
    last_vol = row["volume"]
    vol_ratio = (
        float(last_vol) / float(avg_vol)
        if not pd.isna(avg_vol) and float(avg_vol) > 0
        else 0.0
    )

    score = 0
    details: list[str] = []
    macd_ok = False

    def valid(*values: float) -> bool:
        return all(not pd.isna(value) for value in values)

    if valid(ema9, ema21) and (
        (float(ema9) > float(ema21) and is_up)
        or (float(ema9) < float(ema21) and not is_up)
    ):
        score += 2
        details.append("EMA9/21: +2")

    if vol_ratio > VOLUME_SPIKE_MIN:
        score += 2
        details.append(f"Объём: x{vol_ratio:.1f} +2")

    if valid(adx) and float(adx) > 25:
        score += 1
        details.append(f"ADX: {float(adx):.1f} +1")

    if valid(rsi) and (
        (float(rsi) > 50 and is_up) or (float(rsi) < 50 and not is_up)
    ):
        score += 1
        details.append(f"RSI: {float(rsi):.1f} +1")

    if valid(macd, macd_sig) and (
        (float(macd) > float(macd_sig) and is_up)
        or (float(macd) < float(macd_sig) and not is_up)
    ):
        score += 1
        macd_ok = True
        details.append("MACD: +1")

    # Squeeze instead of the dead "price above BB mid" point: a band
    # compressed below 70% of its own norm precedes volatility expansion.
    if valid(bb_width, bb_width_avg) and float(bb_width_avg) > 0:
        if float(bb_width) < 0.7 * float(bb_width_avg):
            score += 2
            squeeze_pct = float(bb_width) / float(bb_width_avg)
            details.append(f"Сжатие: {squeeze_pct:.0%} +2")

    return {
        "score": score,
        "max_score": 9,
        "macd_ok": macd_ok,
        "details": details,
        "context": ctx,
    }


def entry_is_extended(
    price: float, context: dict | None, max_atr: float
) -> bool:
    """True when price is too far from EMA20 in either direction.

    A trend entry should happen near the mean: a pullback to EMA20 in an
    uptrend, or a rally to EMA20 in a downtrend.  Entering 1.5+ ATR above the
    mean is chasing the impulse; entering 1.5+ ATR below it is catching a
    falling knife.  Both produced the "sell at the low / buy at the high"
    signals on the chart.
    """
    if context is None or context["atr"] <= 0:
        return True
    return abs(price - context["ema20"]) > max_atr * context["atr"]


def check_indicator_strategy(
    df_5m: pd.DataFrame,
    is_up: bool,
    context: dict | None = None,
    prepared: pd.DataFrame | None = None,
    index: int | None = None,
) -> dict | None:
    """Score a trend-following 5m setup on closed candles.

    ``is_up`` must come from :func:`htf_bias`, not from the one-minute trigger.
    The trigger only decides *when* to analyse; it must not decide direction.
    ``index`` lets the backtester point at a historical closed candle.
    """
    if df_5m is None or len(df_5m) < 36:
        return None

    frame = prepared if prepared is not None else prepare_indicators(df_5m)
    if index is None:
        index = len(frame) - 2
    if index < 34 or index >= len(frame):
        return None

    ctx = context or market_context_at(frame, index)
    if ctx is None:
        return None
    return score_at(frame, index, is_up, ctx)
