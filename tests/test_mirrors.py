import unittest
from types import SimpleNamespace

from core.tracker import SignalTracker
from core.websocket import _register_mirrors


class FakeContext(SimpleNamespace):
    pass


class MirrorRegistrationTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.mirror = SignalTracker(
            stats_file=str(base / "mirror_stats.json"),
            active_file=str(base / "mirror_active.json"),
        )
        self.ctx = FakeContext(mirror_tracker=self.mirror)

    def _decision(self, kind="indicator", bias="UP"):
        return SimpleNamespace(
            kind=kind,
            bias=bias,
            levels={
                "stop": 98.5,
                "tp1": 103.0,
                "tp2": 105.0,
                "tp3": 107.0,
                "risk": 1.5,
                "risk_pct": 1.5,
                "rr1": 1.5,
            },
            context={"atr": 3.0},
        )

    def test_mirror_registers_with_challenger_geometry(self):
        import asyncio

        decision = self._decision()
        asyncio.run(
            _register_mirrors(self.ctx, "BTC-USDT", decision, 100.0, 3.0)
        )
        self.assertTrue(self.mirror.has_active_signal("BTC-USDT"))
        sig = self.mirror.active_signals["BTC-USDT"]
        self.assertEqual(sig["strategy"], "mirror:indicator")
        # Challenger geometry: stop 1.0 ATR below, TP1 1.5 ATR above.
        self.assertAlmostEqual(sig["stop"], 97.0)
        self.assertAlmostEqual(sig["tp1"], 104.5)
        # Per-strategy bucket under the mirror label.
        self.assertIn("mirror:indicator", self.mirror.strategy_stats)

    def test_mirror_skips_second_signal_on_same_symbol(self):
        import asyncio

        asyncio.run(
            _register_mirrors(self.ctx, "BTC-USDT", self._decision(), 100.0, 3.0)
        )
        asyncio.run(
            _register_mirrors(self.ctx, "BTC-USDT", self._decision(), 101.0, 3.0)
        )
        self.assertEqual(self.mirror.global_stats["total"], 1)

    def test_no_mirror_without_atr(self):
        import asyncio

        asyncio.run(
            _register_mirrors(self.ctx, "BTC-USDT", self._decision(), 100.0, None)
        )
        self.assertEqual(self.mirror.global_stats["total"], 0)

    def test_short_mirror_geometry(self):
        import asyncio

        decision = self._decision(kind="smc", bias="DOWN")
        asyncio.run(
            _register_mirrors(self.ctx, "ETH-USDT", decision, 100.0, 2.0)
        )
        sig = self.mirror.active_signals["ETH-USDT"]
        self.assertEqual(sig["strategy"], "mirror:smc")
        # Short: stop 1.0 ATR above, TP1 1.5 ATR below.
        self.assertAlmostEqual(sig["stop"], 102.0)
        self.assertAlmostEqual(sig["tp1"], 97.0)


if __name__ == "__main__":
    unittest.main()
