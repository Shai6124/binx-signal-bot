import pandas as pd
import ta


class RSI2PullbackStrategy:
    """Larry Connors' classic (late 90s), adapted for crypto pullbacks.

    In an established trend (the HTF bias gates this strategy from the
    caller), a deep short-term oversold/overbought extreme is a
    mean-reversion entry: buy the dip in an uptrend, sell the rip in a
    downtrend.  The regime medicine for chop that kills trend entries.
    """

    @staticmethod
    def check_setup(df_5m: pd.DataFrame, is_up: bool) -> dict | None:
        if len(df_5m) < 30:
            return None

        close = df_5m["close"]
        rsi2 = ta.momentum.RSIIndicator(close, window=2).rsi().iloc[-1]
        if pd.isna(rsi2):
            return None

        if is_up and float(rsi2) < 10:
            return {
                "strategy": "RSI2 Pullback",
                "desc": f"Глубокий откат в тренде: RSI(2)={float(rsi2):.0f}",
            }
        if not is_up and float(rsi2) > 90:
            return {
                "strategy": "RSI2 Pullback",
                "desc": f"Глубокий откат в дауне: RSI(2)={float(rsi2):.0f}",
            }
        return None
