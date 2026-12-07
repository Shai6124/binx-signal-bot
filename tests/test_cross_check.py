import unittest
from unittest.mock import patch

from core.api import price_divergence_pct
from core.journal import _session_name, record_rejection
from core.websocket import CROSS_CHECK_MAX_DIFF_PCT


class DivergenceMathTest(unittest.TestCase):
    def test_divergence_pct(self):
        self.assertAlmostEqual(
            price_divergence_pct(101.0, 100.0), 1.0, places=6
        )
        self.assertAlmostEqual(
            price_divergence_pct(99.0, 100.0), 1.0, places=6
        )
        # Broken reference never blocks a signal.
        self.assertEqual(price_divergence_pct(101.0, 0.0), 0.0)


class CrossCheckConfigTest(unittest.TestCase):
    def test_default_tolerance(self):
        self.assertGreater(CROSS_CHECK_MAX_DIFF_PCT, 0.0)
        self.assertLess(CROSS_CHECK_MAX_DIFF_PCT, 5.0)


class RecordRejectionTest(unittest.TestCase):
    def test_rejection_writes_journal_line(self):
        import json
        import tempfile
        from pathlib import Path

        import core.journal as journal_module

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "journal.jsonl"
            with (
                patch.object(journal_module, "SIGNAL_JOURNAL", True),
                patch.object(journal_module, "SIGNAL_JOURNAL_FILE", path),
            ):
                record_rejection(
                    "BTC-USDT",
                    100_250.0,
                    "price_divergence",
                    {"binance_price": 99_500.0, "diff_pct": 0.75},
                )
            lines = [
                json.loads(line)
                for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
        self.assertEqual(len(lines), 1)
        record = lines[0]
        self.assertEqual(record["event"], "rejection")
        self.assertEqual(record["symbol"], "BTC-USDT")
        self.assertEqual(record["reason"], "price_divergence")
        self.assertEqual(record["diff_pct"], 0.75)


if __name__ == "__main__":
    unittest.main()
