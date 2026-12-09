import pandas as pd
import ta

class RSIDivergenceStrategy:
    @staticmethod
    def check_setup(df_5m: pd.DataFrame, is_up: bool) -> dict | None:
        if len(df_5m) < 30:
            return None

        rsi = ta.momentum.RSIIndicator(df_5m['close'], window=14).rsi()

        # Ищем локальные экстремумы за последние 20 свечей
        recent = df_5m.iloc[-20:]
        recent_rsi = rsi.iloc[-20:]

        if is_up:
            # Бычья дивергенция: цена делает новый минимум, RSI — нет
            price_low = recent['low'].min()
            price_low_idx = recent['low'].idxmin()
            rsi_at_price_low = rsi.loc[price_low_idx] if price_low_idx in rsi.index else 50

            # Ищем предыдущий минимум
            prev_lows = recent['low'][recent['low'] < price_low * 1.001]
            if len(prev_lows) >= 2:
                prev_low = prev_lows.iloc[-2] if len(prev_lows) >= 2 else price_low
                prev_idx = prev_lows.index[-2] if len(prev_lows) >= 2 else price_low_idx
                prev_rsi = rsi.loc[prev_idx] if prev_idx in rsi.index else 50

                if price_low < prev_low and rsi_at_price_low > prev_rsi:
                    return {"strategy": "RSI Divergence", "desc": "Бычья дивергенция (цена ниже, RSI выше)"}

        else:
            # Медвежья дивергенция: цена делает новый максимум, RSI — нет
            price_high = recent['high'].max()
            price_high_idx = recent['high'].idxmax()
            rsi_at_price_high = rsi.loc[price_high_idx] if price_high_idx in rsi.index else 50

            prev_highs = recent['high'][recent['high'] > price_high * 0.999]
            if len(prev_highs) >= 2:
                prev_high = prev_highs.iloc[-2]
                prev_idx = prev_highs.index[-2]
                prev_rsi = rsi.loc[prev_idx] if prev_idx in rsi.index else 50

                if price_high > prev_high and rsi_at_price_high < prev_rsi:
                    return {"strategy": "RSI Divergence", "desc": "Медвежья дивергенция (цена выше, RSI ниже)"}

        return None