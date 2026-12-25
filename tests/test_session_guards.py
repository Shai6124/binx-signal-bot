import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import bot.formatting as formatting
import core.websocket as websocket
from bot.formatting import sizing_line
from config import _parse_pause_hours
from core.journal import _session_name


class PauseHoursTest(unittest.TestCase):
    def test_parser_ranges_and_singles(self):
        self.assertEqual(_parse_pause_hours("2-5,13"), frozenset({2, 3, 4, 5, 13}))
        self.assertEqual(_parse_pause_hours("0,23"), frozenset({0, 23}))
        self.assertEqual(_parse_pause_hours(""), frozenset())
        self.assertEqual(_parse_pause_hours("25,,-3"), frozenset())

    def test_in_pause_hours(self):
        # Mechanics only: whatever set is configured, membership decides.
        # (TRADE_WEEKENDS=True disables the weekend guard so the Saturday
        # date does not matter here; weekends have their own test.)
        with patch.object(websocket, "TRADE_WEEKENDS", True):
            with patch.object(
                websocket, "SIGNAL_PAUSE_HOURS_UTC", frozenset({2, 3, 4, 5, 13})
            ):
                self.assertTrue(
                    websocket._in_pause_hours(datetime(2026, 12, 5, 3, tzinfo=timezone.utc))
                )
                self.assertTrue(
                    websocket._in_pause_hours(datetime(2026, 12, 5, 13, tzinfo=timezone.utc))
                )
                self.assertFalse(
                    websocket._in_pause_hours(datetime(2026, 12, 5, 17, tzinfo=timezone.utc))
                )

    def test_pause_disabled_when_empty(self):
        with patch.object(websocket, "TRADE_WEEKENDS", True):
            with patch.object(websocket, "SIGNAL_PAUSE_HOURS_UTC", frozenset()):
                with patch.object(websocket, "USER_ACTIVE_HOURS_UTC", frozenset()):
                    self.assertFalse(
                        websocket._in_pause_hours(
                            datetime(2026, 12, 5, 3, tzinfo=timezone.utc)
                        )
                    )

    def test_user_asleep_is_paused(self):
        # 21:00 UTC = midnight MSK: outside the 05-20 UTC waking window.
        with patch.object(websocket, "TRADE_WEEKENDS", True):
            with patch.object(websocket, "SIGNAL_PAUSE_HOURS_UTC", frozenset()):
                with patch.object(
                    websocket, "USER_ACTIVE_HOURS_UTC", frozenset(range(5, 21))
                ):
                    self.assertTrue(
                        websocket._in_pause_hours(
                            datetime(2026, 12, 5, 21, tzinfo=timezone.utc)
                        )
                    )
                    self.assertFalse(
                        websocket._in_pause_hours(
                            datetime(2026, 12, 5, 12, tzinfo=timezone.utc)
                        )
                    )

    def test_weekend_is_paused(self):
        # 2026-12-26 is a Saturday, 2026-12-25 a Friday.
        with patch.object(websocket, "TRADE_WEEKENDS", False):
            with patch.object(websocket, "SIGNAL_PAUSE_HOURS_UTC", frozenset()):
                with patch.object(websocket, "USER_ACTIVE_HOURS_UTC", frozenset()):
                    self.assertTrue(
                        websocket._in_pause_hours(
                            datetime(2026, 12, 26, 12, tzinfo=timezone.utc)
                        )
                    )
                    self.assertFalse(
                        websocket._in_pause_hours(
                            datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
                        )
                    )


class SessionTagTest(unittest.TestCase):
    def test_session_names(self):
        self.assertEqual(_session_name(3), "asia")
        self.assertEqual(_session_name(8), "europe")
        self.assertEqual(_session_name(13), "europe")
        self.assertEqual(_session_name(14), "us")
        self.assertEqual(_session_name(21), "us")


class SizingLineTest(unittest.TestCase):
    LEVELS = {"risk_pct": 1.3, "stop": 98.95}

    def test_hidden_without_deposit(self):
        with patch.object(formatting, "DEPOSIT_USDT", 0.0):
            self.assertEqual(sizing_line(100.0, self.LEVELS), "")

    def test_sizing_math(self):
        # deposit 1000, risk 1% -> 10 USDT at risk; stop 1.3% of price
        # -> notional 10/0.013 = 769.2; safe leverage = 1/(1.5*0.013) = 51 -> capped 20.
        with (
            patch.object(formatting, "DEPOSIT_USDT", 1000.0),
            patch.object(formatting, "RISK_PER_TRADE_PCT", 1.0),
            patch.object(formatting, "LIQ_BUFFER", 1.5),
        ):
            line = sizing_line(100.0, self.LEVELS)
        self.assertIn("Объём 769.2", line)
        self.assertIn("20x", line)
        self.assertIn("маржа 38.46", line)
        self.assertIn("риск 1% депозита", line)

    def test_leverage_floor_for_wide_stops(self):
        # Stop 3% of price -> 1/(1.5*0.03) = 22 -> capped 20; 10% -> 0 -> floor 1.
        with (
            patch.object(formatting, "DEPOSIT_USDT", 1000.0),
            patch.object(formatting, "RISK_PER_TRADE_PCT", 1.0),
            patch.object(formatting, "LIQ_BUFFER", 1.5),
        ):
            self.assertIn("20x", sizing_line(100.0, {"risk_pct": 3.0, "stop": 97.0}))
            self.assertIn("6x", sizing_line(100.0, {"risk_pct": 10.0, "stop": 90.0}))


if __name__ == "__main__":
    unittest.main()
