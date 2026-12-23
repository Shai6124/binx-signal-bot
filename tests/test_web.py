import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from web.app import app

CANDLES = [
    {
        "time": 1_700_000_000 + index * 300,
        "open": 100.0 + index,
        "high": 101.0 + index,
        "low": 99.0 + index,
        "close": 100.5 + index,
    }
    for index in range(5)
]
LEVELS = {
    "entry": 100.0,
    "tp1": 110.0,
    "tp2": 120.0,
    "tp3": 130.0,
    "stop": 90.0,
}


class WebChartTest(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_chart_page_contains_live_feed(self):
        with patch(
            "web.app._load_market",
            new=AsyncMock(return_value=(CANDLES, 104.0)),
        ):
            response = self.client.get("/chart/BTC-USDT", params=LEVELS)
        self.assertEqual(response.status_code, 200)
        self.assertIn("/api/candles/", response.text)
        self.assertIn("REFRESH_MS = 5000", response.text)
        self.assertIn("candleSeries.update(last)", response.text)
        self.assertIn("lightweight-charts.standalone.production.js", response.text)

    def test_chart_library_is_served_locally(self):
        response = self.client.get(
            "/static/lightweight-charts.standalone.production.js"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("TradingView Lightweight Charts", response.text[:500])
        self.assertIn("window.LightweightCharts", response.text[-500:])

    def test_api_returns_candles_and_price(self):
        with patch(
            "web.app._load_market",
            new=AsyncMock(return_value=(CANDLES, 104.0)),
        ):
            response = self.client.get("/api/candles/BTC-USDT")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["symbol"], "BTC-USDT")
        self.assertEqual(payload["price"], 104.0)
        self.assertEqual(len(payload["candles"]), len(CANDLES))
        times = [candle["time"] for candle in payload["candles"]]
        self.assertEqual(times, sorted(times))

    def test_bad_symbol_is_rejected(self):
        response = self.client.get("/chart/btc-usdt", params=LEVELS)
        self.assertEqual(response.status_code, 400)

    def test_bad_levels_are_rejected(self):
        bad = dict(LEVELS, entry=-1)
        response = self.client.get("/chart/BTC-USDT", params=bad)
        self.assertEqual(response.status_code, 400)

    def test_chart_page_is_mobile_ready(self):
        with patch(
            "web.app._load_market",
            new=AsyncMock(return_value=(CANDLES, 104.0)),
        ):
            response = self.client.get("/chart/BTC-USDT", params=LEVELS)
        self.assertEqual(response.status_code, 200)
        # PWA manifest + iOS home-screen icon + safe areas + rotation.
        self.assertIn('rel="manifest"', response.text)
        self.assertIn("apple-touch-icon", response.text)
        self.assertIn("viewport-fit=cover", response.text)
        self.assertIn("safe-area-inset-bottom", response.text)
        self.assertIn("autoSize: true", response.text)

    def test_chart_page_has_tf_switcher_and_marker(self):
        with patch(
            "web.app._load_market",
            new=AsyncMock(return_value=(CANDLES, 104.0)),
        ):
            response = self.client.get("/chart/BTC-USDT", params=LEVELS)
        self.assertEqual(response.status_code, 200)
        self.assertIn('data-tf="1h"', response.text)
        self.assertIn("applyEntryMarker", response.text)
        # With no entry timestamp the marker code stays inert.
        self.assertIn("const ENTRY_TS = 0", response.text)

    def test_chart_page_has_session_bands_and_badge(self):
        with patch(
            "web.app._load_market",
            new=AsyncMock(return_value=(CANDLES, 104.0)),
        ):
            response = self.client.get("/chart/BTC-USDT", params=LEVELS)
        self.assertEqual(response.status_code, 200)
        # Colour bands for Asia / London / US + floating label + badge.
        self.assertIn("SESSIONS", response.text)
        self.assertIn("🇪🇺 Лондон", response.text)
        self.assertIn("buildSessionBands", response.text)
        self.assertIn("sessionTip", response.text)
        self.assertIn("nowSession", response.text)
        self.assertIn("Межсессия", response.text)

    def test_bad_timeframe_is_rejected(self):
        response = self.client.get(
            "/chart/BTC-USDT", params=dict(LEVELS, tf="7m")
        )
        self.assertEqual(response.status_code, 400)
        response = self.client.get("/api/candles/BTC-USDT", params={"tf": "9h"})
        self.assertEqual(response.status_code, 400)

    def test_api_accepts_timeframe(self):
        with patch(
            "web.app._load_market",
            new=AsyncMock(return_value=(CANDLES, 104.0)),
        ) as mock_load:
            response = self.client.get(
                "/api/candles/BTC-USDT", params={"tf": "1h"}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["tf"], "1h")
        mock_load.assert_awaited_once_with("BTC-USDT", "1h")

    def test_manifest_is_served(self):
        response = self.client.get("/static/manifest.webmanifest")
        self.assertEqual(response.status_code, 200)
        self.assertIn("standalone", response.text)
        self.assertIn("icon-512.png", response.text)

    def test_stats_endpoint_reports_web_url(self):
        response = self.client.get("/api/stats")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn("web_url", payload)
        self.assertIn("active", payload)
        self.assertIn("server_time", payload)

    def test_journal_tail_serves_last_lines_only(self):
        import tempfile
        from pathlib import Path

        import core.journal as journal_module

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "journal.jsonl"
            with (
                patch.object(journal_module, "SIGNAL_JOURNAL", True),
                patch.object(journal_module, "SIGNAL_JOURNAL_FILE", path),
            ):
                for index in range(10):
                    journal_module._append({"event": "outcome", "i": index})
            with patch("web.app.SIGNAL_JOURNAL_FILE", path):
                full = self.client.get("/api/journal")
                self.assertEqual(full.status_code, 200)
                self.assertEqual(len(full.text.strip().splitlines()), 10)
                tailed = self.client.get("/api/journal", params={"tail": 3})
                self.assertEqual(tailed.status_code, 200)
                lines = tailed.text.strip().splitlines()
                self.assertEqual(len(lines), 3)
                # The tail is the END of the file, not the beginning.
                import json

                self.assertEqual(json.loads(lines[-1])["i"], 9)


if __name__ == "__main__":
    unittest.main()
