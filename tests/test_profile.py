import unittest
from dataclasses import replace
from datetime import datetime, timezone

import pandas as pd

from core.profile import (
    MIN_BARS,
    PROFILES,
    TF_MS,
    latest_closed,
)
from core.signal_engine import StrategyConfig


def make_df(times, closes):
    return pd.DataFrame(
        {
            "time": times,
            "open": closes,
            "high": closes,
            "low": closes,
            "close": closes,
            "volume": [1.0] * len(times),
        }
    )


class ProfilesTest(unittest.TestCase):
    def test_user_active_window_conversion(self):
        # MSK 08:00-23:00 must convert to UTC 05:00-20:00.
        from config import USER_ACTIVE_HOURS_UTC

        self.assertEqual(USER_ACTIVE_HOURS_UTC, frozenset(range(5, 21)))

    def test_stocks_respect_user_hours_others_do_not(self):
        stocks = next(p for p in PROFILES if p.name == "stocks_1h")
        commod = next(p for p in PROFILES if p.name == "commodities_4h")
        crypto = next(p for p in PROFILES if p.name == "crypto_1d")
        self.assertTrue(stocks.respect_user_hours)
        self.assertFalse(commod.respect_user_hours)
        self.assertFalse(crypto.respect_user_hours)

    def test_registry_sanity(self):
        self.assertGreaterEqual(len(PROFILES), 3)
        for profile in PROFILES:
            self.assertIn(profile.horizon, ("scalp", "intraday", "swing"))
            self.assertIn(profile.analysis_tf, TF_MS)
            self.assertIn(profile.direction_tf, TF_MS)
            self.assertGreater(len(profile.symbols), 0)
            self.assertGreater(profile.ttl_hours, 0)
            for symbol in profile.symbols:
                self.assertRegex(symbol, r"^[A-Z0-9]+-USDT$")

    def test_no_symbol_overlap_between_profiles(self):
        seen = {}
        for profile in PROFILES:
            for symbol in profile.symbols:
                self.assertNotIn(
                    symbol,
                    seen,
                    f"{symbol} в двух профилях: {seen.get(symbol)} и {profile.name}",
                )
                seen[symbol] = profile.name

    def test_crypto_1d_has_position_geometry(self):
        crypto = next(p for p in PROFILES if p.name == "crypto_1d")
        self.assertGreaterEqual(crypto.strategy.levels.max_risk_pct, 10.0)
        self.assertGreaterEqual(crypto.strategy.max_entry_atr, 1.5)
        self.assertGreaterEqual(crypto.ttl_hours, 672.0)

    def test_stocks_survivors_present(self):
        stocks = next(p for p in PROFILES if p.name == "stocks_1h")
        for name in ("TSLA", "MSTR", "NVDA"):
            self.assertTrue(
                any(name in s for s in stocks.symbols),
                f"{name} отсутствует в stocks_1h",
            )

    def test_min_bars_above_indicator_warmup(self):
        self.assertGreaterEqual(MIN_BARS, 80)


class LatestClosedTest(unittest.TestCase):
    def test_forming_candle_excluded(self):
        now_ms = 1_700_000_000_000
        bucket = now_ms - now_ms % TF_MS["1h"]
        df = make_df(
            [bucket - 2 * TF_MS["1h"], bucket - TF_MS["1h"], bucket],
            [100.0, 110.0, 120.0],
        )
        # The last row opens at the current bucket -> still forming.
        result = latest_closed(df, TF_MS["1h"], now_ms)
        self.assertIsNotNone(result)
        self.assertEqual(result[0], bucket - TF_MS["1h"])
        self.assertEqual(result[1], 110.0)

    def test_all_closed_when_no_forming_row(self):
        now_ms = 1_700_000_000_000
        bucket = now_ms - now_ms % TF_MS["4h"]
        df = make_df(
            [bucket - 2 * TF_MS["4h"], bucket - TF_MS["4h"]],
            [50.0, 55.0],
        )
        result = latest_closed(df, TF_MS["4h"], now_ms)
        self.assertIsNotNone(result)
        self.assertEqual(result[1], 55.0)

    def test_single_row_is_forming(self):
        now_ms = 1_700_000_000_000
        bucket = now_ms - now_ms % TF_MS["1h"]
        df = make_df([bucket], [42.0])
        self.assertIsNone(latest_closed(df, TF_MS["1h"], now_ms))


if __name__ == "__main__":
    unittest.main()
