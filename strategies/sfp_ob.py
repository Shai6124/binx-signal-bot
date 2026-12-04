import pandas as pd

class SFPOrderBlockStrategy:
    @staticmethod
    def check_setup(df_5m: pd.DataFrame, is_up: bool) -> dict | None:
        if len(df_5m) < 20:
            return None

        # Ищем свинг за последние 15 свечей (исключая текущую)
        recent = df_5m.iloc[-16:-1]
        current = df_5m.iloc[-1]

        if is_up:
            swing_low = recent['low'].min()
            # SFP: прокол минимума и возврат выше
            if current['low'] < swing_low and current['close'] > swing_low:
                # Ищем бычий Order Block (последняя медвежья свеча перед импульсом)
                for i in range(len(recent) - 2, 0, -1):
                    candle = recent.iloc[i]
                    if candle['close'] < candle['open']:
                        return {"strategy": "SFP + OB", "desc": f"Бычий SFP (прокол ${swing_low:.6g}) + OB ${candle['low']:.6g}"}
        else:
            swing_high = recent['high'].max()
            if current['high'] > swing_high and current['close'] < swing_high:
                for i in range(len(recent) - 2, 0, -1):
                    candle = recent.iloc[i]
                    if candle['close'] > candle['open']:
                        return {"strategy": "SFP + OB", "desc": f"Медвежий SFP (прокол ${swing_high:.6g}) + OB ${candle['high']:.6g}"}

        return None