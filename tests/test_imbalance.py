import unittest

import pandas as pd

from core.imbalance import (
    entry_context,
    find_unfilled_fvgs,
    nearest_zones,
    resample_4h,
)


def make_1h(times, prices):
    rows = []
    for t, price in zip(times, prices):
        rows.append(
            {
                "time": t,
                "open": price,
                "high": price * 1.005,
                "low": price * 0.995,
                "close": price * 1.001,
            }
        )
    return pd.DataFrame(rows)


class Resample4hTest(unittest.TestCase):
    def test_buckets_and_partial_drop(self):
        # 5 часов с 00:00 -> полный бакет 00-03, полный 04-07 неполный (1 свеча) — отбрасывается.
        base = 1_700_000_000_000 // (4 * 3_600_000) * (4 * 3_600_000)
        df = make_1h(
            [base + i * 3_600_000 for i in range(5)],
            [100.0, 101.0, 102.0, 103.0, 104.0],
        )
        result = resample_4h(df)
        self.assertIsNotNone(result)
        self.assertEqual(len(result), 1)
        self.assertAlmostEqual(result.iloc[0]["open"], 100.0)
        self.assertAlmostEqual(result.iloc[0]["high"], 103.0 * 1.005)
        self.assertAlmostEqual(result.iloc[0]["low"], 100.0 * 0.995)

    def test_empty_input(self):
        self.assertIsNone(resample_4h(None))
        self.assertIsNone(resample_4h(pd.DataFrame()))


class FVGTest(unittest.TestCase):
    def test_gap_down_is_detected_and_fill_kills_it(self):
        base = 1_700_000_000_000 // (4 * 3_600_000) * (4 * 3_600_000)
        step = 4 * 3_600_000
        # c1 low=110 > c3 high=100 -> bearish FVG [100, 110]
        df = pd.DataFrame(
            [
                {"time": base, "open": 111, "high": 112, "low": 110, "close": 111},
                {"time": base + step, "open": 108, "high": 109, "low": 105, "close": 106},
                {"time": base + 2 * step, "open": 101, "high": 100.5, "low": 99, "close": 100},
            ]
        )
        zones = find_unfilled_fvgs(df)
        self.assertEqual(len(zones), 1)
        self.assertEqual(zones[0]["kind"], "bearish")
        self.assertAlmostEqual(zones[0]["low"], 100.5, places=6)
        self.assertAlmostEqual(zones[0]["high"], 110.0, places=6)

        # Поздняя свеча, вернувшаяся в зону, закрывает имбаланс.
        filled = pd.concat(
            [
                df,
                pd.DataFrame(
                    [
                        {
                            "time": base + 3 * step,
                            "open": 102,
                            "high": 108,
                            "low": 103,
                            "close": 105,
                        }
                    ]
                ),
            ],
            ignore_index=True,
        )
        self.assertEqual(find_unfilled_fvgs(filled), [])

    def test_nearest_zones_above_and_below(self):
        zones = [
            {"kind": "bullish", "low": 90.0, "high": 95.0, "created_ms": 1},
            {"kind": "bearish", "low": 120.0, "high": 125.0, "created_ms": 2},
        ]
        result = nearest_zones(zones, price=100.0, atr=2.5)
        self.assertIsNotNone(result["below"])
        self.assertAlmostEqual(result["below"]["near_edge"], 95.0)
        self.assertAlmostEqual(result["below"]["distance_atr"], 2.0)
        self.assertAlmostEqual(result["below"]["size_atr"], 2.0)
        self.assertIsNotNone(result["above"])
        self.assertAlmostEqual(result["above"]["near_edge"], 120.0)
        self.assertAlmostEqual(result["above"]["distance_atr"], 8.0)

    def test_entry_context_is_none_safe(self):
        self.assertEqual(
            entry_context(None, 100.0, 1.0), {"above": None, "below": None}
        )


if __name__ == "__main__":
    unittest.main()
