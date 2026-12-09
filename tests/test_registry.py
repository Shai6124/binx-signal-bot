import unittest

import numpy as np
import pandas as pd

from strategies.registry import EXTRA_STRATEGIES_MAP


class RegistryTest(unittest.TestCase):
    def test_all_optional_strategies_are_callable(self):
        rng = np.random.default_rng(1)
        n = 250
        close = 100 + np.cumsum(rng.normal(0, 0.3, n))
        open_ = np.r_[close[0], close[:-1]]
        high = np.maximum(open_, close) + rng.uniform(0, 0.5, n)
        low = np.minimum(open_, close) - rng.uniform(0, 0.5, n)
        volume = rng.uniform(100, 1000, n)
        df = pd.DataFrame(
            {
                "time": np.arange(n) * 300_000,
                "open": open_,
                "high": high,
                "low": low,
                "close": close,
                "volume": volume,
            }
        )

        self.assertEqual(len(EXTRA_STRATEGIES_MAP), 11)
        for name, strategy in EXTRA_STRATEGIES_MAP.items():
            with self.subTest(strategy=name):
                for is_up in (True, False):
                    result = strategy.check_setup(df, is_up)
                    self.assertTrue(result is None or isinstance(result, dict))


if __name__ == "__main__":
    unittest.main()
