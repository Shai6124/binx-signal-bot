import pandas as pd
import ta

from config import VOLUME_SPIKE_MIN


class TrioSniperStrategy:
    """The strongest component combo found on 14 days of history.

    Volume burst + strong ADX + MACD confirmation, all at once:
    avg +0.45R, winrate 39% on the in-sample cut (n=45, ~3/day).
    """

    @staticmethod
    def check_setup(df_5m: pd.DataFrame, is_up: bool) -> dict | None:
        if len(df_5m) < 40:
            return None

        close = df_5m["close"]
        high = df_5m["high"]
        low = df_5m["low"]
        volume = df_5m["volume"]

        vol_avg = volume.rolling(20).mean().shift(1).iloc[-1]
        if pd.isna(vol_avg) or float(vol_avg) <= 0:
            return None
        vol_ratio = float(volume.iloc[-1]) / float(vol_avg)
        if vol_ratio < VOLUME_SPIKE_MIN:
            return None

        adx = (
            ta.trend.ADXIndicator(high=high, low=low, close=close, window=14)
            .adx()
            .iloc[-1]
        )
        if pd.isna(adx) or float(adx) <= 25:
            return None

        macd = ta.trend.MACD(close, window_slow=26, window_fast=12, window_sign=9)
        macd_line = macd.macd().iloc[-1]
        macd_signal = macd.macd_signal().iloc[-1]
        if pd.isna(macd_line) or pd.isna(macd_signal):
            return None

        if is_up and float(macd_line) > float(macd_signal):
            return {
                "strategy": "Trio Sniper",
                "desc": (
                    f"Снайпер: объём x{vol_ratio:.1f} + ADX {float(adx):.0f} "
                    "+ MACD вверх"
                ),
            }
        if not is_up and float(macd_line) < float(macd_signal):
            return {
                "strategy": "Trio Sniper",
                "desc": (
                    f"Снайпер: объём x{vol_ratio:.1f} + ADX {float(adx):.0f} "
                    "+ MACD вниз"
                ),
            }
        return None
