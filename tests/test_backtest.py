import unittest

import pandas as pd

from backtest.data import binance_rows_to_df, binance_symbol, gap_stats
from backtest.metrics import compute_metrics
from backtest.simulate import SimulatedTrade


class BinanceSourceTest(unittest.TestCase):
    def test_symbol_mapping(self):
        self.assertEqual(binance_symbol("BTC-USDT"), "BTCUSDT")
        self.assertEqual(binance_symbol("eth-usdt"), "ETHUSDT")
        self.assertEqual(binance_symbol("1000PEPE-USDT"), "1000PEPEUSDT")

    def test_symbol_mapping_rejects_synth(self):
        for symbol in (
            "NCFXEUR2USD-USDT",
            "NCSINASDAQ1002USD-USDT",
            "NCSKNVDA2USD-USDT",
            "NCCOGOLD2USD-USDT",
        ):
            with self.assertRaises(ValueError):
                binance_symbol(symbol)

    def test_rows_to_df(self):
        rows = [
            [1000, "1.0", "2.0", "0.5", "1.5", "42.0", 3000, "q", 1],
            [2000, "1.5", "2.5", "1.0", "2.0", "7.0", 4000, "q", 1],
        ]
        df = binance_rows_to_df(rows)
        self.assertIsNotNone(df)
        self.assertEqual(len(df), 2)
        self.assertEqual(df.iloc[0]["close"], 1.5)
        self.assertEqual(df.iloc[1]["volume"], 7.0)
        self.assertEqual(int(df["time"].iloc[0]), 1000)

    def test_rows_to_df_rejects_garbage(self):
        self.assertIsNone(binance_rows_to_df([]))
        self.assertIsNone(binance_rows_to_df("nope"))
        self.assertIsNone(binance_rows_to_df([[1], [2]]))


def make_trade(**overrides) -> SimulatedTrade:
    values = {
        "symbol": "TEST-USDT",
        "direction": "UP",
        "entry": 100.0,
        "stop": 98.5,
        "tp1": 102.25,
        "tp2": 103.0,
        "tp3": 103.75,
        "risk": 1.5,
        "opened_at_ms": 1_700_000_000_000,
        "expires_at_ms": 1_700_000_000_000 + 8 * 3_600_000,
        "strategy": "indicator",
    }
    values.update(overrides)
    return SimulatedTrade(**values)


class SimulatedTradeTest(unittest.TestCase):
    def test_commission_eats_r(self):
        # entry=100, stop=98.5 -> risk distance 1.5% of price.
        # A 0.1% round-trip fee = 0.1/1.5 = 0.0667R per trade.
        trade = make_trade(commission_round_trip_pct=0.1)
        trade.process_price(95.0, 1_700_000_000_001)  # stop hit -> LOSS
        self.assertEqual(trade.status, "LOSS")
        self.assertAlmostEqual(trade.pnl_r, -1 - 0.1 / 1.5, places=6)

    def test_commission_off_by_default(self):
        trade = make_trade()
        trade.process_price(95.0, 1_700_000_000_001)
        self.assertAlmostEqual(trade.pnl_r, -1.0, places=6)

    def test_slippage_entry_and_market_exit(self):
        # entry=100, stop=98.5, risk=1.5. Slip 0.1%:
        # entry cost = 0.1%*100/1.5 = 0.0667R (always),
        # stop-exit cost on full position = 0.1%*95/1.5 = 0.0633R.
        trade = make_trade(slippage_pct=0.1)
        trade.process_price(95.0, 1_700_000_000_001)  # stop -> LOSS
        self.assertEqual(trade.status, "LOSS")
        self.assertAlmostEqual(
            trade.pnl_r, -1.0 - 0.1 / 1.5 - 0.1 * 95.0 / 150.0, places=6
        )

    def test_be_on_first_favorable_candle(self):
        # Entry 100 (UP).  First candle closes at 101 -> stop jumps to 100.
        # Price then dips to 99 -> BE close at entry, not a loss.
        base = 1_700_000_000_000
        trade = make_trade(be_after_favorable_candle=True)
        trade.process_candle(100.0, 100.5, 99.8, 101.0, base + 60_000, base + 120_000)
        self.assertEqual(trade.stop, 100.0)
        trade.process_candle(101.0, 101.0, 99.0, 99.5, base + 120_000, base + 180_000)
        self.assertEqual(trade.status, "BE")
        self.assertAlmostEqual(trade.pnl_r, 0.0, places=6)

    def test_be_on_candle_ignores_unfavorable_close(self):
        base = 1_700_000_000_000
        trade = make_trade(be_after_favorable_candle=True)
        trade.process_candle(100.0, 100.5, 99.0, 99.5, base + 60_000, base + 120_000)
        self.assertEqual(trade.stop, 98.5)  # стоп не тронут
        self.assertEqual(trade.status, "ACTIVE")

    def test_be_on_candle_never_worsens_trailed_stop(self):
        # TP1 hits first (stop trails to 100 by tp1_stop_fraction=0),
        # the favourable candle then must not move the stop anywhere.
        base = 1_700_000_000_000
        trade = make_trade(be_after_favorable_candle=True, tp1_stop_fraction=0.0)
        trade.process_candle(100.0, 102.5, 99.5, 102.25, base + 60_000, base + 120_000)
        self.assertTrue(trade.tp1_hit)
        self.assertEqual(trade.stop, 100.0)
        trade.process_candle(102.25, 103.0, 101.0, 102.5, base + 120_000, base + 180_000)
        self.assertEqual(trade.stop, 100.0)
        self.assertEqual(trade.status, "ACTIVE")

    def test_be_at_r_moves_stop_on_travel(self):
        # Entry 100 (UP), risk 1.5.  Price travels +0.75 (0.5R) -> BE.
        base = 1_700_000_000_000
        trade = make_trade(be_at_r=0.5)
        trade.process_price(100.75, base + 60_000)  # +0.5R travel
        self.assertEqual(trade.stop, 100.0)
        trade.process_price(99.5, base + 120_000)   # retest -> BE close
        self.assertEqual(trade.status, "BE")
        self.assertAlmostEqual(trade.pnl_r, 0.0, places=6)

    def test_be_at_r_requires_full_distance(self):
        base = 1_700_000_000_000
        trade = make_trade(be_at_r=0.5)
        trade.process_price(100.5, base + 60_000)   # only 0.33R -> no BE
        self.assertEqual(trade.stop, 98.5)
        trade.process_price(98.0, base + 120_000)    # stop 98.5 hit -> LOSS
        self.assertEqual(trade.status, "LOSS")
        self.assertAlmostEqual(trade.pnl_r, -1.0, places=6)

    def test_be_at_r_never_worsens_trailed_stop(self):
        # TP1 first (stop trails to entry at fraction 0), travel check
        # afterwards must not move anything.
        base = 1_700_000_000_000
        trade = make_trade(be_at_r=0.5, tp1_stop_fraction=0.0)
        trade.process_price(102.25, base + 60_000)  # TP1
        self.assertEqual(trade.stop, 100.0)
        trade.process_price(101.0, base + 120_000)
        self.assertEqual(trade.stop, 100.0)
        self.assertEqual(trade.status, "ACTIVE")

    def test_slippage_not_charged_on_full_tp_win(self):
        # Full TP1->TP2->TP3 run: only the entry slip is paid, no exit slip.
        trade = make_trade(slippage_pct=0.1, tp1_stop_fraction=0.0)
        trade.process_price(102.25, 1)   # TP1
        trade.process_price(103.0, 2)    # TP2
        trade.process_price(103.75, 3)   # TP3 -> WIN
        self.assertEqual(trade.status, "WIN")
        expected = trade.realized_r - 0.1 / 1.5
        self.assertAlmostEqual(trade.pnl_r, expected, places=6)


    def test_tp2_win_stop_in_simulator(self):
        trade = make_trade(
            tp1_stop_fraction=0.5, tp2_stop_fraction=0.5
        )
        # entry 100, tp1 102.25, tp2 103.0, risk 1.5
        trade.process_candle(100.0, 103.0, 99.9, 102.8, 1_700_000_000_000, 1_700_000_300_000)
        self.assertTrue(trade.tp2_hit)
        self.assertAlmostEqual(trade.stop, 101.5)  # midpoint entry->TP2
        self.assertAlmostEqual(trade.realized_r, 1.35)
        trade.process_candle(102.0, 102.0, 101.0, 101.3, 1_700_000_300_000, 1_700_000_600_000)
        self.assertEqual(trade.status, "BE")
        # 1.35 realized + remaining 20% closed at 101.5 (+0.2R)
        self.assertAlmostEqual(trade.pnl_r, 1.55)

    def test_tp1_then_midpoint_stop(self):
        # New default: after TP1 the stop trails halfway entry→TP1, so a
        # rescued trade banks +1.125R instead of +0.75R.
        trade = make_trade(tp1_stop_fraction=0.5)
        trade.process_candle(100.0, 102.3, 99.8, 102.0, 1_700_000_000_000, 1_700_000_300_000)
        self.assertTrue(trade.tp1_hit)
        self.assertAlmostEqual(trade.stop, 101.125)
        self.assertAlmostEqual(trade.realized_r, 0.75)
        trade.process_candle(102.0, 102.0, 100.5, 101.0, 1_700_000_300_000, 1_700_000_600_000)
        self.assertEqual(trade.status, "BE")
        self.assertAlmostEqual(trade.pnl_r, 1.125)

    def test_tp1_then_breakeven(self):
        trade = make_trade()
        trade.process_candle(100.0, 102.3, 99.8, 102.0, 1_700_000_000_000, 1_700_000_300_000)
        self.assertTrue(trade.tp1_hit)
        self.assertFalse(trade.tp2_hit)
        self.assertEqual(trade.status, "ACTIVE")
        self.assertAlmostEqual(trade.realized_r, 0.75)
        trade.process_candle(102.0, 102.0, 99.9, 100.0, 1_700_000_300_000, 1_700_000_600_000)
        self.assertEqual(trade.status, "BE")
        self.assertAlmostEqual(trade.pnl_r, 0.75)

    def test_full_tp_is_win(self):
        trade = make_trade()
        trade.process_candle(100.0, 104.0, 99.9, 103.9, 1_700_000_000_000, 1_700_000_300_000)
        self.assertEqual(trade.status, "WIN")
        self.assertTrue(trade.tp1_hit)
        self.assertTrue(trade.tp2_hit)
        self.assertTrue(trade.tp3_hit)
        self.assertAlmostEqual(trade.pnl_r, 1.85)

    def test_stop_before_tp1_is_loss(self):
        trade = make_trade()
        trade.process_candle(100.0, 100.4, 98.4, 98.6, 1_700_000_000_000, 1_700_000_300_000)
        self.assertEqual(trade.status, "LOSS")
        self.assertAlmostEqual(trade.pnl_r, -1.0)
        self.assertLessEqual(trade.mae_r, -1.0)

    def test_short_tp1_then_breakeven(self):
        trade = make_trade(
            direction="DOWN",
            stop=101.5,
            tp1=97.75,
            tp2=97.0,
            tp3=96.25,
        )
        trade.process_candle(100.0, 100.2, 97.7, 98.0, 1_700_000_000_000, 1_700_000_300_000)
        self.assertTrue(trade.tp1_hit)
        trade.process_candle(98.0, 100.1, 98.0, 99.9, 1_700_000_300_000, 1_700_000_600_000)
        self.assertEqual(trade.status, "BE")
        self.assertAlmostEqual(trade.pnl_r, 0.75)

    def test_expiry_marks_to_market(self):
        trade = make_trade(expires_at_ms=1_700_000_300_000)
        trade.process_candle(100.0, 101.0, 99.5, 100.5, 1_700_000_000_000, 1_700_000_300_000)
        self.assertEqual(trade.status, "EXPIRED")
        self.assertAlmostEqual(trade.pnl_r, 0.5 / 1.5)

    def test_mfe_and_mae(self):
        trade = make_trade()
        trade.process_candle(100.0, 101.5, 99.0, 101.0, 1_700_000_000_000, 1_700_000_300_000)
        self.assertAlmostEqual(trade.mfe_r, 1.0)
        self.assertAlmostEqual(trade.mae_r, -2.0 / 3.0)


class GapStatsTest(unittest.TestCase):
    def test_dense_history_has_no_gaps(self):
        frame = pd.DataFrame({"time": [i * 300_000 for i in range(100)]})
        expected, missing = gap_stats(frame, "5m")
        self.assertEqual(expected, 100)
        self.assertEqual(missing, 0)

    def test_holes_are_counted(self):
        # BingX can return an empty page mid-range; the hole must be visible.
        times = [0, 300_000, 600_000, 900_000, 3_000_000, 3_300_000]
        frame = pd.DataFrame({"time": times})
        expected, missing = gap_stats(frame, "5m")
        self.assertEqual(expected, 12)
        self.assertEqual(missing, 6)


class MetricsTest(unittest.TestCase):
    def test_profit_factor_and_drawdown(self):
        first = make_trade()
        first.status = "WIN"
        first.pnl_r = 2.0
        first.exit_time_ms = 1
        second = make_trade()
        second.status = "LOSS"
        second.pnl_r = -1.0
        second.exit_time_ms = 2
        third = make_trade()
        third.status = "BE"
        third.pnl_r = 0.5
        third.exit_time_ms = 3

        metrics = compute_metrics([first, second, third])
        self.assertEqual(metrics["total"], 3)
        self.assertEqual(metrics["wins"], 1)
        self.assertEqual(metrics["losses"], 1)
        self.assertAlmostEqual(metrics["winrate_pct"], 50.0)
        self.assertAlmostEqual(metrics["total_r"], 1.5)
        self.assertAlmostEqual(metrics["profit_factor"], 2.5)
        self.assertAlmostEqual(metrics["max_drawdown_r"], 1.0)


if __name__ == "__main__":
    unittest.main()
