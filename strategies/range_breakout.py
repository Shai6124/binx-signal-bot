import pandas as pd
import ta

class RangeBreakoutStrategy:
    @staticmethod
    def check_setup(df_5m: pd.DataFrame, is_up: bool) -> dict | None:
        if len(df_5m) < 30:
            return None

        # 1. Определяем сжатие (Bollinger Squeeze)
        bb = ta.volatility.BollingerBands(df_5m['close'], window=20, window_dev=2)
        bb_upper = bb.bollinger_hband().iloc[-1]
        bb_lower = bb.bollinger_lband().iloc[-1]
        bb_width = (bb_upper - bb_lower) / df_5m['close'].iloc[-1]
        
        # Считаем среднюю ширину за последние 20 свечей
        avg_width = ((bb.bollinger_hband() - bb.bollinger_lband()) / df_5m['close']).rolling(20).mean().iloc[-1]
        
        # Если текущая ширина меньше 80% от средней — это сжатие
        is_squeeze = bb_width < (avg_width * 0.8)

        # 2. Проверяем пробой и объем
        current_close = df_5m['close'].iloc[-1]
        current_vol = df_5m['volume'].iloc[-1]
        avg_vol = df_5m['volume'].rolling(20).mean().iloc[-1]
        vol_spike = current_vol > (avg_vol * 1.5)

        if is_squeeze and vol_spike:
            if is_up and current_close > bb_upper:
                return {"strategy": "Range Breakout", "desc": f"Пробой вверх после сжатия (объем x{current_vol/avg_vol:.1f})"}
            elif not is_up and current_close < bb_lower:
                return {"strategy": "Range Breakout", "desc": f"Пробой вниз после сжатия (объем x{current_vol/avg_vol:.1f})"}
        
        return None