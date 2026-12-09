import pandas as pd
import ta

from config import VOLUME_SPIKE_MIN


class CleanTrendStrategy:
    """Early-stage trend entry: momentum confirmed, SAR not yet flipped.

    The combinatorics showed "EMA + volume + MACD with SAR OFF" is one of
    the best cuts (avg +0.36R, wr 34%): when SAR has not confirmed yet,
    the move is young and has room to run.
    """

    @staticmethod
    def check_setup(df_5m: pd.DataFrame, is_up: bool) -> dict | None:
        if len(df_5m) < 40:
            return None

        close = df_5m["close"]
        high = df_5m["high"]
        low = df_5m["low"]
        volume = df_5m["volume"]

        ema9 = ta.trend.EMAIndicator(close, window=9).ema_indicator().iloc[-1]
        ema21 = ta.trend.EMAIndicator(close, window=21).ema_indicator().iloc[-1]
        if pd.isna(ema9) or pd.isna(ema21):
            return None

        vol_avg = volume.rolling(20).mean().shift(1).iloc[-1]
        if pd.isna(vol_avg) or float(vol_avg) <= 0:
            return None
        vol_ratio = float(volume.iloc[-1]) / float(vol_avg)
        if vol_ratio < VOLUME_SPIKE_MIN:
            return None

        macd = ta.trend.MACD(close, window_slow=26, window_fast=12, window_sign=9)
        macd_line = macd.macd().iloc[-1]
        macd_signal = macd.macd_signal().iloc[-1]
        if pd.isna(macd_line) or pd.isna(macd_signal):
            return None

        sar = (
            ta.trend.PSARIndicator(
                high=high, low=low, close=close, step=0.02, max_step=0.2
            )
            .psar()
            .iloc[-1]
        )
        price = float(close.iloc[-1])

        if is_up:
            aligned = float(ema9) > float(ema21) and float(macd_line) > float(macd_signal)
            # SAR has not flipped bullish yet -> the move is early.
            early = not pd.isna(sar) and float(sar) >= price
            if aligned and early:
                return {
                    "strategy": "Clean Trend",
                    "desc": (
                        f"Молодой тренд вверх: EMA + объём x{vol_ratio:.1f} "
                        "+ MACD, SAR ещё не подтвердил"
                    ),
                }
        else:
            aligned = float(ema9) < float(ema21) and float(macd_line) < float(macd_signal)
            early = not pd.isna(sar) and float(sar) <= price
            if aligned and early:
                return {
                    "strategy": "Clean Trend",
                    "desc": (
                        f"Молодой тренд вниз: EMA + объём x{vol_ratio:.1f} "
                        "+ MACD, SAR ещё не подтвердил"
                    ),
                }
        return None
