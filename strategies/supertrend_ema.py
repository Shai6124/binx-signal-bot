import pandas as pd
import ta

class SuperTrendEMAStrategy:
    @staticmethod
    def check_setup(df_5m: pd.DataFrame, is_up: bool) -> dict | None:
        if len(df_5m) < 200:
            return None

        # EMA 200 — глобальный фильтр
        ema200 = ta.trend.EMAIndicator(df_5m['close'], window=200).ema_indicator().iloc[-1]
        current_price = df_5m['close'].iloc[-1]

        # SuperTrend (упрощенная реализация через ATR)
        atr = ta.volatility.AverageTrueRange(high=df_5m['high'], low=df_5m['low'], close=df_5m['close'], window=10).average_true_range().iloc[-1]
        # Простая логика: если цена выше EMA200 и последняя свеча бычья — бычий тренд
        if is_up and current_price > ema200 and df_5m['close'].iloc[-1] > df_5m['open'].iloc[-1]:
            return {"strategy": "SuperTrend + EMA200", "desc": f"Цена выше EMA200 (${ema200:.6g}) + бычья свеча"}
        elif not is_up and current_price < ema200 and df_5m['close'].iloc[-1] < df_5m['open'].iloc[-1]:
            return {"strategy": "SuperTrend + EMA200", "desc": f"Цена ниже EMA200 (${ema200:.6g}) + медвежья свеча"}

        return None