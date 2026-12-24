import unittest
from datetime import datetime, timedelta

import pandas as pd

from core.tracker import SignalTracker


class TrackerTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.stats_file = base / "stats.json"
        self.active_file = base / "active_signals.json"
        self.tracker = SignalTracker(
            stats_file=str(self.stats_file),
            active_file=str(self.active_file),
        )

    def _add(self, direction="UP", entry=100.0, stop=97.0, tp1=104.5, tp2=106.0, tp3=107.5, strategy="indicator"):
        return self.tracker.add_signal(
            "BTC-USDT", direction, entry, tp1, tp2, tp3, stop, strategy=strategy
        )

    def test_single_tick_to_tp3_counts_all_partials(self):
        self.assertTrue(self._add())
        self.tracker.update_price("BTC-USDT", 107.5)

        self.assertFalse(self.tracker.has_active_signal("BTC-USDT"))
        self.assertEqual(self.tracker.global_stats["win"], 1)
        self.assertEqual(self.tracker.global_stats["pending"], 0)
        # 50% * 1.5R + 30% * 2R + 20% * 2.5R = 1.85R
        self.assertAlmostEqual(self.tracker.global_stats["total_pnl_r"], 1.85, places=6)

    def test_short_single_tick_to_tp3(self):
        self.assertTrue(
            self.tracker.add_signal(
                "ETH-USDT", "DOWN", 100.0, 95.5, 94.0, 92.5, 103.0
            )
        )
        self.tracker.update_price("ETH-USDT", 92.5)
        self.assertEqual(self.tracker.global_stats["win"], 1)
        self.assertAlmostEqual(self.tracker.global_stats["total_pnl_r"], 1.85)

    def test_short_tp1_state_survives_restart(self):
        self.assertTrue(
            self.tracker.add_signal(
                "ETH-USDT", "DOWN", 100.0, 95.5, 94.0, 92.5, 103.0
            )
        )
        self.tracker.update_price("ETH-USDT", 95.5)
        # Short: stop trails DOWN into profit, halfway entry→TP1.
        self.assertAlmostEqual(
            self.tracker.active_signals["ETH-USDT"]["stop"], 97.75
        )

        restored = SignalTracker(
            stats_file=str(self.stats_file),
            active_file=str(self.active_file),
        )
        self.assertIn("ETH-USDT", restored.active_signals)
        restored.update_price("ETH-USDT", 92.5)
        self.assertEqual(restored.global_stats["win"], 1)
        self.assertAlmostEqual(restored.global_stats["total_pnl_r"], 1.85)

    def test_followup_win_single_notice(self):
        notes: list[str] = []
        self.tracker.set_notify(notes.append)
        self.assertTrue(self._add())
        # One tick straight to TP3: only the WIN notice fires; the TP1
        # notice would be pure noise right before it.
        self.tracker.update_price("BTC-USDT", 107.5)
        self.assertEqual(len(notes), 1)
        self.assertIn("WIN", notes[0])
        self.assertIn("+1.85R", notes[0])

    def test_followup_tp1_then_be(self):
        notes: list[str] = []
        self.tracker.set_notify(notes.append)
        self.assertTrue(self._add())
        self.tracker.update_price("BTC-USDT", 104.5)  # TP1, stop trails
        self.assertEqual(len(notes), 1)
        self.assertIn("TP1 взят", notes[0])
        self.tracker.update_price("BTC-USDT", 100.0)  # BE at the trailed stop
        self.assertEqual(len(notes), 2)
        self.assertIn("Защитное закрытие", notes[1])
        self.assertIn("+1.1", notes[1])

    def test_followup_loss_notice(self):
        notes: list[str] = []
        self.tracker.set_notify(notes.append)
        self.assertTrue(self._add())
        self.tracker.update_price("BTC-USDT", 96.0)
        self.assertEqual(len(notes), 1)
        self.assertIn("Стоп", notes[0])
        self.assertIn("-1.00R", notes[0])

    def test_old_signal_does_not_pollute_new_session(self):
        self.assertTrue(self._add())
        self.tracker.reset_session()
        self.tracker.update_price("BTC-USDT", 107.5)
        self.assertEqual(self.tracker.global_stats["win"], 1)
        self.assertEqual(self.tracker.session_stats["win"], 0)
        self.assertEqual(self.tracker.session_stats["total"], 0)

    def test_new_signal_counts_in_session(self):
        self.tracker.reset_session()
        self.assertTrue(self._add())
        self.tracker.update_price("BTC-USDT", 107.5)
        self.assertEqual(self.tracker.session_stats["win"], 1)
        self.assertEqual(self.tracker.session_stats["total"], 1)
        self.assertAlmostEqual(
            self.tracker.session_stats["total_pnl_r"], 1.85, places=6
        )

    def test_tp1_then_breakeven(self):
        self.assertTrue(self._add())
        self.tracker.update_price("BTC-USDT", 104.5)
        self.assertAlmostEqual(
            self.tracker.active_signals["BTC-USDT"]["realized_r"], 0.75
        )
        # Long: stop trails UP into profit, halfway entry→TP1.
        self.assertAlmostEqual(
            self.tracker.active_signals["BTC-USDT"]["stop"], 102.25
        )

        self.tracker.update_price("BTC-USDT", 100.0)
        self.assertEqual(self.tracker.global_stats["be"], 1)
        # TP1 partial 0.75R + remaining 50% closed at 102.25 (+0.375R).
        self.assertAlmostEqual(self.tracker.global_stats["total_pnl_r"], 1.125)

    def test_tp1_then_classic_breakeven_mode(self):
        from unittest.mock import patch

        import core.tracker as tracker_module

        with patch.object(
            tracker_module, "resolve_exit_fractions", lambda s: (0.0, 0.0)
        ):
            self.assertTrue(self._add())
            self.tracker.update_price("BTC-USDT", 104.5)
            self.assertEqual(
                self.tracker.active_signals["BTC-USDT"]["stop"], 100.0
            )
            self.tracker.update_price("BTC-USDT", 100.0)
            self.assertEqual(self.tracker.global_stats["be"], 1)
            self.assertAlmostEqual(
                self.tracker.global_stats["total_pnl_r"], 0.75
            )

    def test_stop_loss_before_tp1(self):
        self.assertTrue(self._add())
        self.tracker.update_price("BTC-USDT", 96.0)
        self.assertEqual(self.tracker.global_stats["loss"], 1)
        self.assertAlmostEqual(self.tracker.global_stats["total_pnl_r"], -1.0)

    def test_tp1_state_survives_restart(self):
        self.assertTrue(self._add())
        self.tracker.update_price("BTC-USDT", 104.5)

        restored = SignalTracker(
            stats_file=str(self.stats_file),
            active_file=str(self.active_file),
        )
        self.assertIn("BTC-USDT", restored.active_signals)
        signal = restored.active_signals["BTC-USDT"]
        self.assertAlmostEqual(signal["stop"], 102.25)
        self.assertAlmostEqual(signal["risk"], 3.0)

        restored.update_price("BTC-USDT", 106.0)
        self.assertAlmostEqual(
            restored.active_signals["BTC-USDT"]["realized_r"], 1.35
        )
        restored.update_price("BTC-USDT", 107.5)
        self.assertEqual(restored.global_stats["win"], 1)
        self.assertAlmostEqual(restored.global_stats["total_pnl_r"], 1.85)

    def test_expiry_marks_expired(self):
        self.assertTrue(self._add())
        signal = self.tracker.active_signals["BTC-USDT"]
        signal["expires_at"] = datetime.now() - timedelta(seconds=1)
        self.assertEqual(self.tracker.expire_stale(), 1)
        self.assertEqual(self.tracker.global_stats["expired"], 1)
        self.assertEqual(self.tracker.global_stats["pending"], 0)

    def test_tp2_win_stop_locks_profit(self):
        # After TP1+TP2 the stop trails to the midpoint entry->TP2 (103),
        # so the remaining 20% banks +1R on top of the realized 1.35R.
        self.assertTrue(self._add())
        self.tracker.update_price("BTC-USDT", 106.0)  # TP1 + TP2 in one tick
        self.assertAlmostEqual(
            self.tracker.active_signals["BTC-USDT"]["stop"], 103.0
        )
        self.tracker.update_price("BTC-USDT", 102.5)
        self.assertEqual(self.tracker.global_stats["be"], 1)
        self.assertAlmostEqual(self.tracker.global_stats["total_pnl_r"], 1.55)

    def test_tp2_win_stop_can_be_disabled(self):
        from unittest.mock import patch

        import core.tracker as tracker_module

        with patch.object(tracker_module, "TP2_STOP_FRACTION", 0.0):
            with patch.object(
                tracker_module, "resolve_exit_fractions",
                lambda s: (0.5, 0.0),
            ):
                self.assertTrue(self._add())
                self.tracker.update_price("BTC-USDT", 106.0)
                # Stop stays at the TP1 trail (102.25), no TP2 win-stop.
                self.assertAlmostEqual(
                    self.tracker.active_signals["BTC-USDT"]["stop"], 102.25
                )

    def test_shadow_strategy_bucket(self):
        self.assertTrue(
            self.tracker.add_signal(
                "BTC-USDT", "UP", 100.0, 104.5, 106.0, 107.5, 97.0,
                strategy="shadow:bb_squeeze",
            )
        )
        self.tracker.update_price("BTC-USDT", 107.5)
        bucket = self.tracker.strategy_stats["shadow:bb_squeeze"]
        self.assertEqual(bucket["win"], 1)
        self.assertAlmostEqual(bucket["total_pnl_r"], 1.85)

    def test_per_strategy_counters(self):
        self.assertTrue(self._add())  # default -> indicator
        self.tracker.update_price("BTC-USDT", 107.5)  # WIN
        self.assertTrue(
            self.tracker.add_signal(
                "ETH-USDT", "DOWN", 100.0, 95.5, 94.0, 92.5, 103.0,
                strategy="smc",
            )
        )
        self.tracker.update_price("ETH-USDT", 103.5)  # LOSS: stop above

        indicator = self.tracker.strategy_stats["indicator"]
        smc = self.tracker.strategy_stats["smc"]
        self.assertEqual(indicator["win"], 1)
        self.assertAlmostEqual(indicator["total_pnl_r"], 1.85)
        self.assertEqual(smc["loss"], 1)
        self.assertAlmostEqual(smc["total_pnl_r"], -1.0)
        # Globals still aggregate everything.
        self.assertEqual(self.tracker.global_stats["win"], 1)
        self.assertEqual(self.tracker.global_stats["loss"], 1)

    def test_strategy_stats_survive_restart(self):
        self.assertTrue(
            self.tracker.add_signal(
                "BTC-USDT", "UP", 100.0, 104.5, 106.0, 107.5, 97.0,
                strategy="smc",
            )
        )
        self.tracker.update_price("BTC-USDT", 107.5)

        restored = SignalTracker(
            stats_file=str(self.stats_file),
            active_file=str(self.active_file),
        )
        self.assertIn("smc", restored.strategy_stats)
        self.assertEqual(restored.strategy_stats["smc"]["win"], 1)

    def test_stats_text_contains_strategy_table(self):
        self.assertTrue(self._add(strategy="indicator"))
        self.tracker.update_price("BTC-USDT", 107.5)
        text = self.tracker.get_stats_text(self.tracker.session_started_at)
        # All strategies shown with horizon badges.
        self.assertIn("⚡", text)
        self.assertIn("📊", text)  # intraday badge
        self.assertIn("indicator", text)
        self.assertIn("+1.85R", text)
        # Idle strategies show dashes, not empty rows.
        self.assertIn("vwap_reversion", text)
        self.assertIn("—", text)

    def test_invalid_levels_rejected(self):
        self.assertFalse(self._add(tp1=99.0))
        self.assertEqual(self.tracker.global_stats["total"], 0)

    def test_old_pending_is_migrated_and_backed_up(self):
        import json

        self.stats_file.write_text(
            json.dumps(
                {
                    "total": 60,
                    "win": 3,
                    "loss": 2,
                    "pending": 55,
                    "total_pnl_r": 1.2,
                }
            ),
            encoding="utf-8",
        )
        tracker = SignalTracker(
            stats_file=str(self.stats_file),
            active_file=str(self.active_file),
        )
        self.assertEqual(tracker.global_stats["pending"], 0)
        self.assertEqual(tracker.global_stats["expired"], 55)
        self.assertEqual(tracker.global_stats["win"], 3)
        self.assertEqual(tracker.global_stats["loss"], 2)
        self.assertAlmostEqual(tracker.global_stats["total_pnl_r"], 1.2)
        self.assertTrue(self.stats_file.with_suffix(".json.bak").exists())


if __name__ == "__main__":
    unittest.main()
