import pandas as pd
import ta


class RSI2PullbackStrategy:
    """Larry Connors' classic (late 90s), adapted for crypto pullbacks.

    Tightened on 12.12 after the raw version fired 130 trades/day:
    the extreme must be deep (RSI(2) < 5) AND the price must be pulling
    back INTO the EMA20 zone (within one ATR of the mean) - not just
    anywhere in the trend.
    """

    @staticmethod
    def check_setup(df_5m: pd.DataFrame, is_up: bool) -> dict | None:
        if len(df_5m) < 40:
            return None

        close = df_5m["close"]
        high = df_5m["high"]
        low = df_5m["low"]

        rsi2 = ta.momentum.RSIIndicator(close, window=2).rsi().iloc[-1]
        if pd.isna(rsi2):
            return None

        ema20 = ta.trend.EMAIndicator(close, window=20).ema_indicator().iloc[-1]
        atr = ta.volatility.AverageTrueRange(
            high=high, low=low, close=close, window=14
        ).average_true_range().iloc[-1]
        if pd.isna(ema20) or pd.isna(atr) or float(atr) <= 0:
            return None

        price = float(close.iloc[-1])
        near_mean = abs(price - float(ema20)) <= float(atr)
        if not near_mean:
            return None

        if is_up and float(rsi2) < 5:
            return {
                "strategy": "RSI2 Pullback",
                "desc": (
                    f"Глубокий откат к EMA20: RSI(2)={float(rsi2):.0f}"
                ),
            }
        if not is_up and float(rsi2) > 95:
            return {
                "strategy": "RSI2 Pullback",
                "desc": (
                    f"Глубокий откат к EMA20: RSI(2)={float(rsi2):.0f}"
                ),
            }
        return None
