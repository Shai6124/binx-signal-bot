import pandas as pd

class BOSFVGStrategy:
    @staticmethod
    def check_setup(df_5m: pd.DataFrame, is_up: bool) -> dict | None:
        if len(df_5m) < 10:
            return None

        # BOS: текущая свеча пробивает локальный экстремум
        recent = df_5m.iloc[-6:-1]
        current = df_5m.iloc[-1]

        if is_up:
            local_high = recent['high'].max()
            if current['close'] > local_high:
                # FVG: ищем разрыв между текущей и свечой 2 назад
                if len(df_5m) >= 3:
                    c1 = df_5m.iloc[-3]
                    if current['low'] > c1['high']:
                        return {"strategy": "BOS + FVG", "desc": f"Пробой вверх (${local_high:.6g}) + FVG ${c1['high']:.6g} - ${current['low']:.6g}"}
        else:
            local_low = recent['low'].min()
            if current['close'] < local_low:
                if len(df_5m) >= 3:
                    c1 = df_5m.iloc[-3]
                    if current['high'] < c1['low']:
                        return {"strategy": "BOS + FVG", "desc": f"Пробой вниз (${local_low:.6g}) + FVG ${current['high']:.6g} - ${c1['low']:.6g}"}

        return None