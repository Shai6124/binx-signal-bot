import unittest
from unittest.mock import patch

import config


class ConfigTest(unittest.TestCase):
    def test_defaults_are_valid_without_telegram(self):
        config.validate_config(require_telegram=False)

    def test_telegram_required(self):
        with patch.object(config, "TELEGRAM_TOKEN", ""):
            with self.assertRaisesRegex(RuntimeError, "TELEGRAM_TOKEN"):
                config.validate_config(require_telegram=True)

    def test_telegram_token_format(self):
        with patch.object(config, "TELEGRAM_TOKEN", "not-a-token"):
            with self.assertRaisesRegex(RuntimeError, "неверный формат"):
                config.validate_config(require_telegram=True)

    def test_tp_fractions_must_sum_to_one(self):
        with patch.object(config, "TP1_CLOSE", 0.5), patch.object(
            config, "TP2_CLOSE", 0.5
        ), patch.object(config, "TP3_CLOSE", 0.5):
            with self.assertRaisesRegex(RuntimeError, "TP1_CLOSE"):
                config.validate_config(require_telegram=False)

    def test_rr_filter_is_enforced(self):
        with patch.object(config, "MIN_RR_RATIO", 10.0):
            with self.assertRaisesRegex(RuntimeError, "RR до TP1"):
                config.validate_config(require_telegram=False)

    def test_max_risk_pct_is_validated(self):
        with patch.object(config, "MAX_RISK_PCT", 0.0):
            with self.assertRaisesRegex(RuntimeError, "MAX_RISK_PCT"):
                config.validate_config(require_telegram=False)

    def test_rsi_bounds_are_validated(self):
        with patch.object(config, "MIN_RSI_DOWN", 80.0), patch.object(
            config, "MAX_RSI_UP", 70.0
        ):
            with self.assertRaisesRegex(RuntimeError, "MIN_RSI_DOWN"):
                config.validate_config(require_telegram=False)


if __name__ == "__main__":
    unittest.main()
