import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from bot.digest import build_equity_photo, load_outcomes


def _write_journal(path: Path, records: list) -> None:
    with path.open("w", encoding="utf-8") as file:
        for record in records:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")


class LoadOutcomesTest(unittest.TestCase):
    def test_loads_and_sorts_closed_trades(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = Path(tmp) / "journal.jsonl"
            _write_journal(
                journal,
                [
                    {
                        "ts": "2026-12-07T12:00:00+00:00",
                        "event": "outcome",
                        "strategy": "shadow:bb_squeeze",
                        "pnl_r": -1.0,
                    },
                    {
                        "ts": "2026-12-07T10:00:00+00:00",
                        "event": "outcome",
                        "strategy": "indicator",
                        "pnl_r": 1.85,
                    },
                    {
                        "ts": "2026-12-07T11:00:00+00:00",
                        "event": "decision",
                        "pnl_r": 99.0,
                    },
                    "не-json-строка",
                ],
            )
            outcomes = load_outcomes(journal)
        self.assertEqual(len(outcomes), 2)
        # Sorted by time: +1.85R first, -1R second; strategy carried along.
        self.assertAlmostEqual(outcomes[0][1], 1.85)
        self.assertAlmostEqual(outcomes[1][1], -1.0)
        self.assertEqual(outcomes[0][2], "indicator")
        self.assertEqual(outcomes[1][2], "shadow:bb_squeeze")
        self.assertEqual(
            outcomes[0][0],
            datetime(2026, 12, 7, 10, tzinfo=timezone.utc),
        )

    def test_missing_journal_is_empty(self):
        self.assertEqual(load_outcomes(Path("no-such-file.jsonl")), [])


class EquityPhotoTest(unittest.TestCase):
    OUTCOMES = [
        (datetime(2026, 12, 7, 10, tzinfo=timezone.utc), 1.85, "indicator"),
        (datetime(2026, 12, 7, 11, tzinfo=timezone.utc), -1.0, "indicator"),
        (datetime(2026, 12, 7, 12, tzinfo=timezone.utc), -1.0, "shadow:rsi2_pullback"),
        (datetime(2026, 12, 7, 13, tzinfo=timezone.utc), 1.85, "shadow:rsi2_pullback"),
    ]

    def test_photo_renders_both_curves(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "curve.png"
            photo = build_equity_photo(self.OUTCOMES, out)
            self.assertIsNotNone(photo)
            self.assertTrue(photo.exists())
            self.assertGreater(photo.stat().st_size, 10_000)

    def test_nothing_to_draw(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "curve.png"
            self.assertIsNone(build_equity_photo([], out))
            single = self.OUTCOMES[:1]
            self.assertIsNone(build_equity_photo(single, out))


if __name__ == "__main__":
    unittest.main()
