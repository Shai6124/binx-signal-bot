import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

import web.app as web_app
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
TOKEN = "test-secret-42"


class BandwidthGateTest(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_gate_off_by_default(self):
        # WEB_TOKEN empty -> everything open (local runs, old links).
        with patch.object(web_app, "WEB_TOKEN", ""):
            response = self.client.get("/api/stats")
        self.assertEqual(response.status_code, 200)

    def test_gate_blocks_without_token(self):
        with patch.object(web_app, "WEB_TOKEN", TOKEN):
            response = self.client.get("/api/stats")
        self.assertEqual(response.status_code, 403)
        self.assertLess(len(response.content), 64)

    def test_gate_passes_with_token(self):
        with patch.object(web_app, "WEB_TOKEN", TOKEN):
            response = self.client.get("/api/stats", params={"token": TOKEN})
        self.assertEqual(response.status_code, 200)
        self.assertIn("web_url", response.json())

    def test_health_and_robots_stay_open(self):
        with patch.object(web_app, "WEB_TOKEN", TOKEN):
            health = self.client.get("/health")
            robots = self.client.get("/robots.txt")
            root = self.client.get("/")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(robots.status_code, 200)
        self.assertIn("Disallow: /", robots.text)
        self.assertEqual(root.status_code, 200)

    def test_crawler_user_agent_is_rejected(self):
        with patch.object(web_app, "WEB_TOKEN", TOKEN):
            response = self.client.get(
                "/chart/BTC-USDT",
                params=dict(LEVELS, token=TOKEN),
                headers={"User-Agent": "SomeCrawlerBot/1.0"},
            )
        self.assertEqual(response.status_code, 403)

    def test_chart_sets_cookie_for_subresources(self):
        with (
            patch.object(web_app, "WEB_TOKEN", TOKEN),
            patch(
                "web.app._load_market",
                new=AsyncMock(return_value=(CANDLES, 104.0)),
            ),
        ):
            response = self.client.get(
                "/chart/BTC-USDT", params=dict(LEVELS, token=TOKEN)
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("bt_token", response.cookies)
        # Static files pass with the planted cookie.
        static = self.client.get(
            "/static/manifest.webmanifest",
            cookies=response.cookies,
        )
        self.assertEqual(static.status_code, 200)

    def test_chart_link_carries_token(self):
        from bot.notifications import chart_keyboard

        keyboard = chart_keyboard(
            "https://example.onrender.com",
            "SOL-USDT",
            {"tp1": 110.0, "tp2": 120.0, "tp3": 130.0, "stop": 90.0},
            100.0,
            token="sekret",
        )
        url = keyboard.inline_keyboard[0][0].url
        self.assertIn("token=sekret", url)


if __name__ == "__main__":
    unittest.main()
