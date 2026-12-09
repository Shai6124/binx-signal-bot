import unittest
from datetime import datetime

import pandas as pd

from backtest.engine import BacktestParams, SymbolSeries, Trigger, simulate
from core.signal_engine import (
    Candidate,
    FeatureRow,
    StrategyConfig,
    features_from_candidate,
    raw_levels_config,
    rejection_reason,
    select_features,
    select_signal,
)


def make_row(**overrides) -> FeatureRow:
    values = {
        "symbol": "TEST-USDT",
        "time": datetime(2024, 1, 1),
        "time_ms": 1_700_000_000_000,
        "price": 100.0,
        "bias": "UP",
        "ema20": 99.8,
        "atr": 1.0,
        "rsi": 60.0,
        "adx": 25.0,
        "distance_atr": 0.2,
        "stop": 99.0,
        "tp1": 101.5,
        "tp2": 102.0,
        "tp3": 103.0,
        "risk": 1.0,
        "risk_pct": 1.0,
        "rr1": 1.5,
        "smc_ok": False,
        "ob_low": None,
        "ob_high": None,
        "score": 7,
        "max_score": 10,
        "macd_ok": True,
        "smc_desc": "",
        "indicator_details": "",
    }
    values.update(overrides)
    return FeatureRow(**values)


class SelectionTest(unittest.TestCase):
    def test_valid_indicator_row_is_selected(self):
        kind, reason = select_features(make_row(), StrategyConfig())
        self.assertEqual(kind, "indicator")
        self.assertEqual(reason, "ok")

    def test_htf_and_extension_filters(self):
        config = StrategyConfig()
        self.assertEqual(
            select_features(make_row(bias=None), config), (None, "htf")
        )
        self.assertEqual(
            select_features(make_row(distance_atr=1.0), config),
            (None, "extended"),
        )

    def test_risk_filter_and_raw_levels(self):
        row = make_row(risk_pct=5.0)
        self.assertEqual(
            select_features(row, StrategyConfig()), (None, "risk")
        )
        relaxed = StrategyConfig(levels=raw_levels_config())
        self.assertEqual(select_features(row, relaxed), ("indicator", "ok"))

    def test_rr_has_its_own_reason_code(self):
        # "rr" (TP1 too close) must be distinguishable from "risk"
        # (stop too wide) in the signal journal.
        row = make_row(rr1=1.0)
        self.assertEqual(
            select_features(row, StrategyConfig()), (None, "rr")
        )
        relaxed = StrategyConfig(levels=raw_levels_config())
        self.assertEqual(select_features(row, relaxed), ("indicator", "ok"))

    def test_smc_selection_and_switch(self):
        row = make_row(
            score=None,
            smc_ok=True,
            ob_low=99.5,
            ob_high=100.5,
        )
        self.assertEqual(
            select_features(row, StrategyConfig()), ("smc", "ok")
        )
        self.assertEqual(
            select_features(row, StrategyConfig(use_smc=False)),
            (None, "no_setup"),
        )

    def test_select_signal_matches_feature_selection(self):
        candidate = Candidate(
            symbol="TEST-USDT",
            time=datetime(2024, 1, 1),
            price=100.0,
            bias="UP",
            context={
                "ema20": 99.8,
                "atr": 1.0,
                "rsi": 60.0,
                "adx": 25.0,
            },
            levels={
                "stop": 99.0,
                "tp1": 101.5,
                "tp2": 102.0,
                "tp3": 103.0,
                "risk": 1.0,
                "risk_pct": 1.0,
                "rr1": 1.5,
            },
            smc=None,
            indicator={
                "score": 7,
                "max_score": 10,
                "macd_ok": True,
                "details": [],
            },
            distance_atr=0.2,
        )
        config = StrategyConfig()
        expected_kind, expected_reason = select_features(
            features_from_candidate(candidate), config
        )
        decision = select_signal(candidate, config)
        self.assertIsNotNone(decision)
        self.assertEqual(decision.kind, expected_kind)
        self.assertEqual(rejection_reason(candidate, config), expected_reason)
        self.assertEqual(decision.bias, "UP")


def make_frame(start_ms: int, count: int, step_ms: int) -> pd.DataFrame:
    rows = []
    for index in range(count):
        rows.append(
            {
                "time": start_ms + index * step_ms,
                "open": 100.0,
                "high": 100.2,
                "low": 99.8,
                "close": 100.0,
                "volume": 100.0,
            }
        )
    return pd.DataFrame(rows)


class SyntheticBacktestTest(unittest.TestCase):
    def test_trade_opens_and_hits_all_tps(self):
        start_ms = 1_700_000_000_000
        frame_5m = make_frame(start_ms, 60, 300_000)
        # The candle after entry runs through TP3 without touching the stop.
        frame_5m.loc[36, ["open", "high", "low", "close"]] = [
            100.0,
            103.0,
            99.5,
            102.8,
        ]
        data = {
            "5m": frame_5m,
            "15m": make_frame(start_ms - 50 * 900_000, 60, 900_000),
            "1h": make_frame(start_ms - 50 * 3_600_000, 60, 3_600_000),
        }
        series = SymbolSeries("TEST-USDT", data, "candle")
        trigger_time = int(frame_5m.loc[35, "time"]) + 300_000
        trigger = Trigger(
            symbol="TEST-USDT",
            time_ms=trigger_time,
            index_5m=35,
            outcome_index=35,
            price=100.0,
            row=make_row(
                time_ms=trigger_time,
                stop=99.0,
                tp1=101.5,
                tp2=102.0,
                tp3=102.5,
                risk=1.0,
            ),
        )
        params = BacktestParams(
            start_ms=start_ms,
            end_ms=int(frame_5m["time"].iloc[-1]) + 300_000,
            trigger_mode="candle",
        )
        trades = simulate(
            {"TEST-USDT": series}, [trigger], StrategyConfig(), params
        )
        self.assertEqual(len(trades), 1)
        trade = trades[0]
        self.assertEqual(trade.status, "WIN")
        self.assertTrue(trade.tp1_hit)
        self.assertTrue(trade.tp2_hit)
        self.assertTrue(trade.tp3_hit)
        self.assertAlmostEqual(trade.pnl_r, 1.85)


if __name__ == "__main__":
    unittest.main()
