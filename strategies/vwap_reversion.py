import pandas as pd
import ta

class VWAPReversionStrategy:
    @staticmethod
    def check_setup(df_5m: pd.DataFrame, is_up: bool) -> dict | None:
        if len(df_5m) < 30:
            return None

        # Рассчитываем VWAP (типичная цена * объем)
        typical_price = (df_5m['high'] + df_5m['low'] + df_5m['close']) / 3
        vwap = (typical_price * df_5m['volume']).cumsum() / df_5m['volume'].cumsum()
        current_vwap = vwap.iloc[-1]
        current_price = df_5m['close'].iloc[-1]
        
        # Отклонение от VWAP в процентах
        deviation = (current_price - current_vwap) / current_vwap * 100
        
        # RSI для подтверждения
        rsi = ta.momentum.RSIIndicator(df_5m['close'], window=14).rsi().iloc[-1]

        # Если цена сильно ниже VWAP и RSI перепродан (для лонга)
        if is_up and deviation < -0.5 and rsi < 35:
            return {"strategy": "VWAP Reversion", "desc": f"Отскок от VWAP снизу (откл. {deviation:.2f}%, RSI {rsi:.1f})"}
        
        # Если цена сильно выше VWAP и RSI перекуплен (для шорта)
        elif not is_up and deviation > 0.5 and rsi > 65:
            return {"strategy": "VWAP Reversion", "desc": f"Отскок от VWAP сверху (откл. {deviation:.2f}%, RSI {rsi:.1f})"}

        return None