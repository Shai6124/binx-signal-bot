import unittest

from bot.formatting import (
    BE_TIP,
    TIME_STOP_HINT,
    copy_line,
    counts_line,
    direction_badge,
    entry_window_line,
    fmt_price,
    impulse_line,
    metric_row,
    outcome_notice,
    quote_block,
    score_bar,
    session_line,
    signal_header,
    tp1_notice,
    trade_plan,
)
from core.websocket import _indicator_text, _smc_text

LEVELS = {
    "stop": 98_950.25,
    "tp1": 101_480.7,
    "tp2": 102_610.9,
    "tp3": 103_741.1,
    "risk_pct": 1.3,
    "rr1": 1.5,
}


class FmtPriceTest(unittest.TestCase):
    def test_grouping_and_precision(self):
        self.assertEqual(fmt_price(100_250.5), "100 250.5")
        self.assertEqual(fmt_price(98_950.256), "98 950.3")
        self.assertEqual(fmt_price(3_100.5), "3 100.50")
        self.assertEqual(fmt_price(123.456), "123.46")
        self.assertEqual(fmt_price(2.25), "2.2500")
        # Meme tier capped at 6 decimals (was 8 - pure eye noise).
        self.assertEqual(fmt_price(0.000012345), "0.000012")

    def test_score_bar(self):
        self.assertEqual(score_bar(7, 10), "▰▰▰▰▰▰▰▱▱▱")
        self.assertEqual(score_bar(0, 10), "▱" * 10)
        self.assertEqual(score_bar(12, 10), "▰" * 10)


class BlocksTest(unittest.TestCase):
    def test_session_line(self):
        from datetime import datetime, timezone

        # Wednesday 12:00 UTC -> Europe session, no weekend warning.
        line = session_line(datetime(2026, 12, 2, 12, tzinfo=timezone.utc))
        self.assertIn("🇪🇺 Европа", line)
        self.assertNotIn("выходные", line)
        # Saturday night -> Asia session + thin liquidity warning.
        line = session_line(datetime(2026, 12, 5, 3, tzinfo=timezone.utc))
        self.assertIn("🌏 Азия", line)
        self.assertIn("выходные", line)

    def test_entry_window_line(self):
        line = entry_window_line(100.0, 2.0)
        self.assertIn("±0.3 ATR", line)
        self.assertIn("99.4000 – 100.60", line)
        self.assertEqual(entry_window_line(100.0, 0.0), "")

    def test_copy_line_is_plain_pre(self):
        line = copy_line("BTC-USDT", "UP", 100_250.5, LEVELS)
        self.assertTrue(line.startswith("<pre>"))
        self.assertTrue(line.endswith("</pre>"))
        self.assertIn("BTC-USDT LONG", line)
        self.assertIn(f"E {fmt_price(100_250.5)}", line)
        self.assertIn(f"SL {fmt_price(LEVELS['stop'])}", line)

    def test_outcome_and_tp1_notices(self):
        win = outcome_notice("BTC-USDT", "UP", "WIN", 1.85)
        self.assertIn("WIN", win)
        self.assertIn("+1.85R", win)
        loss = outcome_notice("BTC-USDT", "DOWN", "LOSS", -1.0)
        self.assertIn("-1.00R", loss)
        notice = tp1_notice("BTC-USDT", "UP", 101.5, 100.75, 0.75)
        self.assertIn("TP1 взят", notice)
        self.assertIn("+0.75R", notice)

    def test_trade_plan_columns_align(self):
        block = trade_plan(100_250.5, LEVELS, (0.5, 0.3, 0.2))
        self.assertTrue(block.startswith("<code>"))
        rows = block.removeprefix("<code>").removesuffix("</code>").split("\n")
        self.assertEqual(len(rows), 5)
        width = max(
            len(fmt_price(value))
            for value in (100_250.5, LEVELS["stop"], LEVELS["tp1"])
        )
        for row in rows:
            # Every price column is right-aligned to the same boundary:
            # label(5) + width, so the percent/RR columns line up.
            self.assertEqual(len(row[: 5 + width].rstrip()), 5 + width)
        self.assertIn("RR 1:1.50", rows[2])
        self.assertIn("-1.30%", rows[1])

    def test_trade_plan_pads_short_prices(self):
        levels = dict(LEVELS, tp3=103.0)
        block = trade_plan(100_250.5, levels, (0.5, 0.3, 0.2))
        rows = block.removeprefix("<code>").removesuffix("</code>").split("\n")
        width = len(fmt_price(100_250.5))
        for row in rows:
            self.assertEqual(len(row[: 5 + width].rstrip()), 5 + width)

    def test_quote_block_escapes_html(self):
        block = quote_block(["a < b & c"], title="Почему")
        self.assertIn("a &lt; b &amp; c", block)
        self.assertTrue(block.startswith("<blockquote expandable>"))
        self.assertIn("<b>Почему</b>", block)

    def test_counts_line_and_metric_row(self):
        line = counts_line(win=1, loss=2, be=0, expired=3)
        self.assertEqual(line, "✅ 1 · ❌ 2 · ⚖️ 0 · ⌛ 3")
        row = metric_row(("Винрейт", "50.0%"), ("PnL", "+1.00R"))
        self.assertIn("<code>", row)
        self.assertIn("Винрейт  50.0%", row)

    def test_headers_and_badges(self):
        self.assertIn("LONG", direction_badge("UP"))
        self.assertIn("SHORT", direction_badge("DOWN"))
        header = signal_header("UP", "BTC-USDT", "📊 <b>ИНДИКАТОРНЫЙ</b>")
        self.assertIn("<b>BTC-USDT</b>", header)


class SignalTextTest(unittest.TestCase):
    RESULT = {
        "score": 7,
        "max_score": 10,
        "details": ["EMA9/21: +2", "Объём: x2.1 +2"],
        "context": {"rsi": 58.2, "adx": 25.3},
    }

    def test_shadow_text_is_clearly_marked(self):
        from core.websocket import _shadow_text

        # The exact fields the shadow path provides - the KeyError
        # 'risk_pct' bug shipped because tests used the full LEVELS dict.
        shadow_levels = {
            "tp1": LEVELS["tp1"],
            "tp2": LEVELS["tp2"],
            "tp3": LEVELS["tp3"],
            "stop": LEVELS["stop"],
            "risk_pct": 1.3,
            "rr1": 1.5,
        }
        text = _shadow_text(
            "bb_squeeze", "SOL-USDT", "UP", 100_250.5, shadow_levels
        )
        self.assertIn("🧪 <b>ТЕНЬ · bb_squeeze</b>", text)
        self.assertIn("НЕ КОПИРОВАТЬ", text)
        self.assertIn("виртуальный тест", text)
        self.assertIn("<b>SOL-USDT</b>", text)
        # The full aligned trade plan is included, like a real signal.
        self.assertIn("<code>", text)
        self.assertIn("TP1", text)
        self.assertIn("RR 1:1.50", text)
        self.assertTrue(text.endswith("вердикта по порогу."))

    def test_chart_keyboard_carries_levels_and_time(self):
        from bot.notifications import chart_keyboard

        keyboard = chart_keyboard(
            "https://example.onrender.com",
            "SOL-USDT",
            LEVELS,
            100_250.5,
        )
        self.assertIsNotNone(keyboard)
        url = keyboard.inline_keyboard[0][0].url
        self.assertIn("https://example.onrender.com/chart/SOL-USDT", url)
        self.assertIn("t=", url)
        self.assertIn("tp1", url)
        self.assertIsNone(chart_keyboard("", "SOL-USDT", LEVELS, 100.0))

    def test_indicator_text_layout(self):
        text = _indicator_text(
            "BTC-USDT",
            0.0062,
            100_250.5,
            LEVELS,
            self.RESULT,
            "UP",
            atr=1.0,
        )
        self.assertIn("🟢 <b>LONG</b> · <b>BTC-USDT</b>", text)
        self.assertIn("импульс 1м <b>+0.62%</b>", text)
        self.assertIn("Сессия:", text)
        self.assertIn("<pre>BTC-USDT LONG", text)
        self.assertIn("Вход действителен в ±0.3 ATR", text)
        self.assertIn(TIME_STOP_HINT, text)
        self.assertIn("Сетап <b>7/10</b> ▰▰▰▰▰▰▰▱▱▱", text)
        self.assertIn("ADX 25.3 · RSI 58.2", text)
        self.assertIn("<blockquote expandable>", text)
        self.assertIn("EMA9/21: +2", text)
        self.assertTrue(text.endswith(BE_TIP))

    def test_indicator_text_without_atr_skips_window(self):
        text = _indicator_text(
            "BTC-USDT", 0.0062, 100_250.5, LEVELS, self.RESULT, "UP", atr=None
        )
        self.assertNotIn("Вход действителен", text)
        self.assertIn(TIME_STOP_HINT, text)

    def test_smc_text_structure(self):
        setup = {
            "sweep": {"desc": "Прокол $98 900"},
            "ob": {"desc": "OB 98 900–99 100"},
        }
        text = _smc_text(
            "BTC-USDT", -0.0051, 100_250.5, LEVELS, setup, "DOWN"
        )
        self.assertIn("🔴 <b>SHORT</b>", text)
        self.assertIn("🧠 <b>SMC</b>", text)
        self.assertIn("импульс 1м <b>-0.51%</b>", text)
        self.assertIn("BOS", text)
        self.assertIn("Прокол", text)


if __name__ == "__main__":
    unittest.main()
