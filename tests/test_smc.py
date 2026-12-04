import unittest

import pandas as pd

from strategies.smc import FullSMCStrategy


def make_candles(count: int = 40) -> pd.DataFrame:
    rows = []
    for i in range(count):
        base = 101.0
        rows.append(
            {
                "time": i * 300_000,
                "open": base,
                "high": base + 1.0,
                "low": base - 1.0,
                "close": base,
                "volume": 10.0,
            }
        )
    df = pd.DataFrame(rows)

    # A clear swing low at index 20.
    df.loc[20, "low"] = 100.0
    df.loc[20, "high"] = 102.0
    df.loc[20, "open"] = 101.5
    df.loc[20, "close"] = 101.0

    # Last opposite candle before the impulse: a bearish order block.
    df.loc[37, "open"] = 102.0
    df.loc[37, "close"] = 101.0
    df.loc[37, "high"] = 102.5
    df.loc[37, "low"] = 100.5

    # Sweep of the swing low on the previous closed candle.
    df.loc[38, "open"] = 101.0
    df.loc[38, "close"] = 101.2
    df.loc[38, "high"] = 101.8
    df.loc[38, "low"] = 99.0

    # Current candle: BOS above the recent high.
    df.loc[39, "open"] = 101.2
    df.loc[39, "close"] = 104.0
    df.loc[39, "high"] = 104.2
    df.loc[39, "low"] = 101.0
    return df


class SMCTest(unittest.TestCase):
    def test_full_bullish_setup(self):
        df = make_candles()
        setup = FullSMCStrategy.check_full_setup(df, None, is_up=True)
        self.assertIsNotNone(setup)
        self.assertEqual(setup["sweep"]["type"], "sweep_low")
        self.assertEqual(setup["ob"]["type"], "bullish_ob")
        self.assertLess(setup["sweep"]["level"], 100.5)

    def test_wrong_direction_has_no_setup(self):
        df = make_candles()
        self.assertIsNone(FullSMCStrategy.check_full_setup(df, None, is_up=False))

    def test_bos_must_happen_after_sweep(self):
        df = make_candles()
        self.assertFalse(FullSMCStrategy.detect_bos(df, True, sweep_index=39))

    def test_unfinished_htf_candle_is_ignored(self):
        df = make_candles()
        rows = []
        for index in range(60):
            price = 100.0 + index * 0.2
            rows.append(
                {
                    "time": index * 3_600_000,
                    "open": price,
                    "high": price + 0.1,
                    "low": price - 0.1,
                    "close": price,
                    "volume": 10.0,
                }
            )
        htf = pd.DataFrame(rows)
        # A live crash would flip the 1h bias to DOWN if it were included.
        live = {
            "time": 60 * 3_600_000,
            "open": 112.0,
            "high": 112.0,
            "low": 80.0,
            "close": 80.0,
            "volume": 10.0,
        }
        htf = pd.concat([htf, pd.DataFrame([live])], ignore_index=True)

        setup = FullSMCStrategy.check_full_setup(df, htf, is_up=True)
        self.assertIsNotNone(setup)

    def test_short_setup(self):
        df = make_candles()
        # Mirror the scenario for a downside sweep/BOS.
        df.loc[20, "high"] = 102.0
        df.loc[37, "open"] = 101.0
        df.loc[37, "close"] = 102.0
        df.loc[37, "high"] = 102.5
        df.loc[37, "low"] = 100.5
        df.loc[38, "open"] = 101.0
        df.loc[38, "close"] = 100.8
        df.loc[38, "high"] = 104.0
        df.loc[38, "low"] = 100.2
        df.loc[39, "open"] = 100.8
        df.loc[39, "close"] = 98.0
        df.loc[39, "high"] = 101.0
        df.loc[39, "low"] = 97.8

        setup = FullSMCStrategy.check_full_setup(df, None, is_up=False)
        self.assertIsNotNone(setup)
        self.assertEqual(setup["sweep"]["type"], "sweep_high")
        self.assertEqual(setup["ob"]["type"], "bearish_ob")


if __name__ == "__main__":
    unittest.main()
