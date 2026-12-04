import unittest

import pandas as pd

from strategies.indicators import (
    check_indicator_strategy,
    entry_is_extended,
    htf_bias,
    market_context,
)


def make_trend(count: int = 80, up: bool = True, base: float = 100.0) -> pd.DataFrame:
    rows = []
    price = base
    drift = 0.002 if up else -0.002
    for index in range(count):
        open_price = price
        close_price = price * (1.0 + drift)
        rows.append(
            {
                "time": index * 300_000,
                "open": open_price,
                "high": max(open_price, close_price) * 1.0005,
                "low": min(open_price, close_price) * 0.9995,
                "close": close_price,
                "volume": 100.0,
            }
        )
        price = close_price
    # Volume spike on the last closed candle.
    rows[-2]["volume"] = 300.0
    return pd.DataFrame(rows)


class IndicatorStrategyTest(unittest.TestCase):
    def test_uptrend_scores_high(self):
        result = check_indicator_strategy(make_trend(up=True), True)
        self.assertIsNotNone(result)
        self.assertGreaterEqual(result["score"], 6)
        self.assertEqual(result["max_score"], 10)

    def test_downtrend_scores_high_for_short(self):
        result = check_indicator_strategy(make_trend(up=False), False)
        self.assertIsNotNone(result)
        self.assertGreaterEqual(result["score"], 6)

    def test_unfinished_candle_does_not_change_score(self):
        df = make_trend(up=True)
        wild = df.copy()
        wild.loc[wild.index[-1], ["open", "high", "low", "close", "volume"]] = [
            100.0,
            100.0,
            1.0,
            1.0,
            999_999.0,
        ]
        normal = check_indicator_strategy(df, True)
        manipulated = check_indicator_strategy(wild, True)
        self.assertEqual(normal["score"], manipulated["score"])

    def test_htf_bias_requires_agreement(self):
        up_15m = make_trend(up=True)
        up_1h = make_trend(up=True)
        down_1h = make_trend(up=False)
        self.assertEqual(htf_bias(up_15m, up_1h), "UP")
        self.assertIsNone(htf_bias(up_15m, down_1h))

    def test_entry_extension_filter(self):
        context = {"ema20": 100.0, "atr": 1.0}
        self.assertFalse(entry_is_extended(101.0, context, 1.5))
        self.assertTrue(entry_is_extended(102.0, context, 1.5))
        self.assertTrue(entry_is_extended(98.0, context, 1.5))
        self.assertFalse(entry_is_extended(99.0, context, 1.5))
        # A deep pullback is not a valid "buy the dip" entry either.
        self.assertTrue(entry_is_extended(98.0, context, 0.8))

    def test_market_context_needs_enough_candles(self):
        self.assertIsNone(market_context(make_trend(count=10)))


if __name__ == "__main__":
    unittest.main()
