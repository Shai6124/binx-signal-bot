import pandas as pd
import ta

class VolumeClimaxStrategy:
    @staticmethod
    def check_setup(df_5m: pd.DataFrame, is_up: bool) -> dict | None:
        if len(df_5m) < 20:
            return None

        current = df_5m.iloc[-1]
        avg_vol = df_5m['volume'].rolling(20).mean().iloc[-1]
        vol_ratio = current['volume'] / avg_vol if avg_vol > 0 else 0

        # Аномальный объем
        if vol_ratio > 2.5:
            candle_range = current['high'] - current['low']
            body = abs(current['close'] - current['open'])
            upper_wick = current['high'] - max(current['close'], current['open'])
            lower_wick = min(current['close'], current['open']) - current['low']

            # Pin Bar: длинная тень, маленькое тело
            if body < candle_range * 0.3:
                if is_up and lower_wick > body * 2:
                    return {"strategy": "Volume Climax", "desc": f"Бычий Pin Bar + объем x{vol_ratio:.1f}"}
                elif not is_up and upper_wick > body * 2:
                    return {"strategy": "Volume Climax", "desc": f"Медвежий Pin Bar + объем x{vol_ratio:.1f}"}

        return None