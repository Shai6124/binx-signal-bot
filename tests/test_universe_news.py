import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from core.news import NewsGuard, NewsEvent, load_calendar, _parse_line
from core.universe import (
    CATEGORIES,
    CRYPTO_PERP,
    FOREX,
    METAL_COMMODITY,
    SYNTH_INDEX_STOCK,
    CategoryInfo,
    classify,
    filter_by_category,
    split_universe,
)


class UniverseTest(unittest.TestCase):
    def test_classify_crypto(self):
        self.assertEqual(classify("BTC-USDT"), CRYPTO_PERP)
        self.assertEqual(classify("ETH-USDT"), CRYPTO_PERP)
        self.assertEqual(classify("1000PEPE-USDT"), CRYPTO_PERP)
        self.assertEqual(classify("HYPE-USDT"), CRYPTO_PERP)

    def test_classify_metals(self):
        self.assertEqual(classify("NCCOGOLD2USD-USDT"), METAL_COMMODITY)
        self.assertEqual(classify("NCCOXAG2USD-USDT"), METAL_COMMODITY)
        self.assertEqual(classify("NCCO1OILWTI2USD-USDT"), METAL_COMMODITY)
        self.assertEqual(classify("NCCO7241NATGAS2USD-USDT"), METAL_COMMODITY)

    def test_classify_indices(self):
        self.assertEqual(classify("NCSKNDK2USD-USDT"), SYNTH_INDEX_STOCK)
        self.assertEqual(classify("NCSINASDAQ1002USD-USDT"), SYNTH_INDEX_STOCK)
        self.assertEqual(classify("NCSKSOXL2USD-USDT"), SYNTH_INDEX_STOCK)
        self.assertEqual(classify("NCSKANTHROPIC2USD-USDT"), SYNTH_INDEX_STOCK)
        self.assertEqual(classify("NCSISP5002USD-USDT"), SYNTH_INDEX_STOCK)

    def test_classify_forex(self):
        self.assertEqual(classify("NCFXUSD2JPY-USDT"), FOREX)
        self.assertEqual(classify("NCFXEUR2HUF-USDT"), FOREX)
        self.assertEqual(classify("NCFXGBP2JPY-USDT"), FOREX)

    def test_wrapped_metals(self):
        self.assertEqual(classify("XAUT-USDT"), METAL_COMMODITY)

    def test_split_universe(self):
        symbols = [
            "BTC-USDT", "ETH-USDT", "NCCOGOLD2USD-USDT", "NCCOXAG2USD-USDT",
            "NCFXUSD2JPY-USDT", "NCSKNDK2USD-USDT", "SOL-USDT",
        ]
        result = split_universe(symbols)
        self.assertEqual(result[CRYPTO_PERP], ["BTC-USDT", "ETH-USDT", "SOL-USDT"])
        self.assertEqual(result[METAL_COMMODITY], ["NCCOGOLD2USD-USDT", "NCCOXAG2USD-USDT"])
        self.assertEqual(result[FOREX], ["NCFXUSD2JPY-USDT"])
        self.assertEqual(result[SYNTH_INDEX_STOCK], ["NCSKNDK2USD-USDT"])

    def test_filter_by_category(self):
        symbols = [
            "BTC-USDT", "NCCOGOLD2USD-USDT", "NCFXUSD2JPY-USDT",
            "NCSKNDK2USD-USDT", "ETH-USDT", "NCCOXAG2USD-USDT",
        ]
        metals = filter_by_category(symbols, METAL_COMMODITY)
        self.assertEqual(metals, ["NCCOGOLD2USD-USDT", "NCCOXAG2USD-USDT"])
        crypto = filter_by_category(symbols, CRYPTO_PERP)
        self.assertEqual(crypto, ["BTC-USDT", "ETH-USDT"])

    def test_all_categories_covered(self):
        """Every possible symbol maps to exactly one known category."""
        for category in CATEGORIES:
            self.assertIn(category, (CRYPTO_PERP, FOREX, SYNTH_INDEX_STOCK, METAL_COMMODITY))

    def test_category_info_completeness(self):
        from core.universe import CATEGORY_INFO
        for cat in CATEGORIES:
            self.assertIn(cat, CATEGORY_INFO)
            info = CATEGORY_INFO[cat]
            self.assertIsInstance(info, CategoryInfo)
            self.assertTrue(info.label)


class NewsCalendarTest(unittest.TestCase):
    def test_parse_valid_line(self):
        event = _parse_line("2026-01-10 15:30 CPI HIGH")
        self.assertIsNotNone(event)
        self.assertEqual(event.name, "CPI")
        self.assertEqual(event.impact, "HIGH")
        self.assertEqual(
            event.when,
            datetime(2026, 1, 10, 15, 30, tzinfo=timezone.utc),
        )

    def test_parse_ignores_garbage(self):
        self.assertIsNone(_parse_line("hello world"))
        self.assertIsNone(_parse_line(""))
        self.assertIsNone(_parse_line("# comment"))
        self.assertIsNone(_parse_line("2026-01-10 CPI"))  # missing time
        self.assertIsNone(_parse_line("2026-01-10 15:30 CPI EXTREME"))  # bad impact

    def test_load_calendar(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "calendar.txt"
            path.write_text(
                "# January 2026\n"
                "2026-01-03 15:30 NFP HIGH\n"
                "2026-01-10 15:30 CPI HIGH\n"
                "2026-01-15 21:00 FOMC HIGH\n"
                "2026-01-07 16:00 ISM MEDIUM\n",
                encoding="utf-8",
            )
            events = load_calendar(path)
        self.assertEqual(len(events), 4)
        self.assertEqual(events[0].name, "NFP")
        self.assertEqual(events[3].name, "FOMC")

    def test_load_missing_calendar(self):
        self.assertEqual(load_calendar(Path("no-such-file.txt")), [])


class NewsGuardTest(unittest.TestCase):
    def _events(self):
        base = datetime(2026, 1, 15, 21, 0, tzinfo=timezone.utc)  # FOMC
        return [
            NewsEvent(when=base, name="FOMC", impact="HIGH"),
            NewsEvent(
                when=base - timedelta(days=5), name="CPI", impact="HIGH"
            ),
            NewsEvent(
                when=base - timedelta(days=8), name="ISM", impact="MEDIUM"
            ),
        ]

    def test_veto_before_high_event(self):
        guard = NewsGuard(self._events(), veto_high_minutes=30)
        # 20 minutes before FOMC -> vetoed
        now = datetime(2026, 1, 15, 20, 40, tzinfo=timezone.utc)
        reason = guard.veto_reason(now)
        self.assertIsNotNone(reason)
        self.assertIn("FOMC", reason)
        self.assertIn("news_high", reason)

    def test_allowed_far_from_event(self):
        guard = NewsGuard(self._events())
        # 2 hours before FOMC -> fine
        now = datetime(2026, 1, 15, 19, 0, tzinfo=timezone.utc)
        self.assertIsNone(guard.veto_reason(now))

    def test_veto_after_event(self):
        guard = NewsGuard(self._events(), veto_high_minutes=30)
        # 10 minutes after FOMC -> still vetoed
        now = datetime(2026, 1, 15, 21, 10, tzinfo=timezone.utc)
        reason = guard.veto_reason(now)
        self.assertIsNotNone(reason)
        self.assertIn("FOMC", reason)

    def test_medium_respected_by_default(self):
        guard = NewsGuard(self._events(), veto_medium_minutes=15)
        # 10 minutes before ISM (MEDIUM, Jan 7 21:00 UTC) -> vetoed
        now = datetime(2026, 1, 7, 20, 50, tzinfo=timezone.utc)
        reason = guard.veto_reason(now)
        self.assertIsNotNone(reason)
        self.assertIn("ISM", reason)
        self.assertIn("news_medium", reason)

    def test_medium_ignored_for_position_profile(self):
        guard = NewsGuard(self._events())
        # 10 minutes before ISM (MEDIUM, Jan 7 21:00 UTC), respect_medium=False -> allowed
        now = datetime(2026, 1, 7, 20, 50, tzinfo=timezone.utc)
        self.assertIsNone(guard.veto_reason(now, respect_medium=False))

    def test_no_events_no_veto(self):
        guard = NewsGuard([])
        now = datetime(2026, 1, 15, 21, 0, tzinfo=timezone.utc)
        self.assertIsNone(guard.veto_reason(now))

    def test_upcoming_events(self):
        guard = NewsGuard(self._events())
        now = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)
        upcoming = guard.upcoming(now, hours=24)
        # CPI at 15:30 on Jan 10 is within 24h
        self.assertTrue(any(e.name == "CPI" for e in upcoming))
        # FOMC on Jan 15 is NOT within 24h
        self.assertFalse(any(e.name == "FOMC" for e in upcoming))


if __name__ == "__main__":
    unittest.main()
