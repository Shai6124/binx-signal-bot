import unittest
from unittest.mock import patch

import core.websocket as websocket


class LevelsTest(unittest.TestCase):
    def test_levels_have_expected_rr(self):
        levels = websocket._calculate_levels(100.0, 1.0, True)
        self.assertIsNotNone(levels)
        self.assertAlmostEqual(levels["risk_pct"], 1.5)
        self.assertAlmostEqual(levels["rr1"], 1.5)

    def test_high_risk_is_rejected(self):
        with patch.object(websocket, "MAX_RISK_PCT", 3.0):
            self.assertIsNone(websocket._calculate_levels(100.0, 10.0, True))

    def test_invalid_inputs_are_rejected(self):
        self.assertIsNone(websocket._calculate_levels(0.0, 1.0, True))
        self.assertIsNone(websocket._calculate_levels(100.0, 0.0, True))

    def test_order_block_proximity(self):
        ob = {"high": 101.0, "low": 99.0}
        self.assertTrue(websocket._ob_near_price(102.0, ob, 1.0))
        self.assertFalse(websocket._ob_near_price(103.0, ob, 1.0))
        self.assertTrue(websocket._ob_near_price(98.0, ob, 1.0))
        self.assertFalse(websocket._ob_near_price(97.0, ob, 1.0))
        # Far below a broken bullish OB is not a valid long entry.
        self.assertFalse(websocket._ob_near_price(95.0, ob, 1.0))


if __name__ == "__main__":
    unittest.main()
