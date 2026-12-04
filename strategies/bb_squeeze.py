import pandas as pd
import ta

class BBSqueezeStrategy:
    @staticmethod
    def check_setup(df_5m: pd.DataFrame, is_up: bool) -> dict | None:
        if len(df_5m) < 30:
            return None

        bb = ta.volatility.BollingerBands(df_5m['close'], window=20, window_dev=2)
        bb_upper = bb.bollinger_hband().iloc[-1]
        bb_lower = bb.bollinger_lband().iloc[-1]
        current_price = df_5m['close'].iloc[-1]

        # Ширина полос
        width = (bb_upper - bb_lower) / current_price
        avg_width = ((bb.bollinger_hband() - bb.bollinger_lband()) / df_5m['close']).rolling(20).mean().iloc[-1]

        # Сжатие: ширина меньше 70% от средней
        if width < avg_width * 0.7:
            if is_up and current_price > bb_upper:
                return {"strategy": "BB Squeeze", "desc": f"Пробой вверх после сжатия (ширина {width:.2%})"}
            elif not is_up and current_price < bb_lower:
                return {"strategy": "BB Squeeze", "desc": f"Пробой вниз после сжатия (ширина {width:.2%})"}

        return None