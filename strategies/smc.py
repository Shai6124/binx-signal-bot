import pandas as pd
import ta

from config import (
    SMC_BOS_BARS,
    SMC_LOOKBACK,
    SMC_OB_LOOKBACK,
    SMC_SWEEP_BARS,
    SMC_SWEEP_SCAN_BARS,
)


class FullSMCStrategy:
    """Liquidity sweep -> BOS -> order block.

    The original code required the sweep, the BOS and the order block to happen
    on the same (oldest, because of the candle-order bug) candle and never used
    the sweep level.  This version looks for a recent sweep in the previous few
    closed candles and then requires a BOS after that sweep.
    """

    @staticmethod
    def detect_liquidity_sweep(
        df: pd.DataFrame, is_up: bool
    ) -> dict | None:
        if df is None or len(df) < SMC_LOOKBACK:
            return None

        current_index = len(df) - 1
        # Only closed candles can be a sweep; the current candle is used for BOS.
        first_candidate = max(
            SMC_SWEEP_BARS,
            current_index - SMC_SWEEP_SCAN_BARS,
        )
        last_candidate = current_index - 1
        if last_candidate < first_candidate:
            return None

        # Newest sweep first.
        for index in range(last_candidate, first_candidate - 1, -1):
            candle = df.iloc[index]
            prior = df.iloc[index - SMC_SWEEP_BARS:index]
            if prior.empty:
                continue

            if is_up:
                swing_low = float(prior["low"].min())
                if float(candle["low"]) < swing_low and float(candle["close"]) > swing_low:
                    return {
                        "type": "sweep_low",
                        "index": index,
                        "level": swing_low,
                        "desc": (
                            f"Снятие ликвидности снизу "
                            f"(прокол ${swing_low:.6g}, свеча #{index})"
                        ),
                    }
            else:
                swing_high = float(prior["high"].max())
                if float(candle["high"]) > swing_high and float(candle["close"]) < swing_high:
                    return {
                        "type": "sweep_high",
                        "index": index,
                        "level": swing_high,
                        "desc": (
                            f"Снятие ликвидности сверху "
                            f"(прокол ${swing_high:.6g}, свеча #{index})"
                        ),
                    }
        return None

    @staticmethod
    def detect_bos(df: pd.DataFrame, is_up: bool, sweep_index: int) -> bool:
        if df is None or len(df) < 2:
            return False
        current_close = float(df["close"].iloc[-1])
        # BOS must happen after the sweep.  Look at the recent structure only.
        start = max(sweep_index, len(df) - 1 - SMC_BOS_BARS)
        end = len(df) - 1  # exclude the current candle
        if end <= start:
            return False

        if is_up:
            reference_high = float(df["high"].iloc[start:end].max())
            return current_close > reference_high

        reference_low = float(df["low"].iloc[start:end].min())
        return current_close < reference_low

    @staticmethod
    def find_order_block(df: pd.DataFrame, is_up: bool) -> dict | None:
        if df is None or len(df) < 2:
            return None

        # The order block is the last opposite-coloured candle before the
        # current impulse.  Looking only at candles after the sweep missed the
        # usual case where the OB is created *before* the liquidity grab.
        start = max(0, len(df) - 1 - SMC_OB_LOOKBACK)
        end = len(df) - 2  # exclude the current candle
        if end < start:
            return None

        for index in range(end, start - 1, -1):
            candle = df.iloc[index]
            if is_up and float(candle["close"]) < float(candle["open"]):
                return {
                    "type": "bullish_ob",
                    "index": index,
                    "low": float(candle["low"]),
                    "high": float(candle["high"]),
                    "desc": (
                        f"Бычий OB: ${float(candle['low']):.6g} - "
                        f"${float(candle['high']):.6g}"
                    ),
                }
            if not is_up and float(candle["close"]) > float(candle["open"]):
                return {
                    "type": "bearish_ob",
                    "index": index,
                    "low": float(candle["low"]),
                    "high": float(candle["high"]),
                    "desc": (
                        f"Медвежий OB: ${float(candle['low']):.6g} - "
                        f"${float(candle['high']):.6g}"
                    ),
                }
        return None

    @staticmethod
    def check_full_setup(
        df_entry: pd.DataFrame,
        df_htf: pd.DataFrame,
        is_up: bool,
        htf_bias: str | None = None,
    ) -> dict | None:
        if df_entry is None or len(df_entry) < SMC_LOOKBACK:
            return None

        if htf_bias is None:
            htf_bias = "N/A"
            if df_htf is not None and len(df_htf) >= 51:
                # The last HTF candle is still forming; using it made the SMC
                # filter flip intrabar and contradict the 5m setup.
                htf_closed = df_htf.iloc[:-1]
                ema50 = ta.trend.EMAIndicator(
                    htf_closed["close"], window=50
                ).ema_indicator().iloc[-1]
                if pd.isna(ema50):
                    return None
                htf_bias = (
                    "UP"
                    if float(htf_closed["close"].iloc[-1]) > float(ema50)
                    else "DOWN"
                )

        if is_up and htf_bias == "DOWN":
            return None
        if not is_up and htf_bias == "UP":
            return None

        sweep = FullSMCStrategy.detect_liquidity_sweep(df_entry, is_up)
        if not sweep:
            return None

        if not FullSMCStrategy.detect_bos(df_entry, is_up, sweep["index"]):
            return None

        ob = FullSMCStrategy.find_order_block(df_entry, is_up)
        if not ob:
            return None

        return {
            "sweep": sweep,
            "ob": ob,
            "htf_bias": htf_bias,
            "sweep_index": sweep["index"],
        }
