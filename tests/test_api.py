import unittest

from core.api import parse_klines


class ParseKlinesTest(unittest.TestCase):
    def test_descending_rows_become_ascending(self):
        rows = [
            {"time": 3000, "open": "3", "high": "4", "low": "2", "close": "3.5", "volume": "30"},
            {"time": 2000, "open": "2", "high": "3", "low": "1", "close": "2.5", "volume": "20"},
            {"time": 1000, "open": "1", "high": "2", "low": "0.5", "close": "1.5", "volume": "10"},
        ]
        df = parse_klines(rows)
        self.assertIsNotNone(df)
        self.assertEqual(df["time"].tolist(), [1000, 2000, 3000])
        self.assertAlmostEqual(float(df["close"].iloc[-1]), 3.5)

    def test_array_rows_supported(self):
        rows = [
            [2000, "2", "3", "1", "2.5", "20"],
            [1000, "1", "2", "0.5", "1.5", "10"],
        ]
        df = parse_klines(rows)
        self.assertIsNotNone(df)
        self.assertEqual(df["time"].tolist(), [1000, 2000])

    def test_duplicates_and_bad_values(self):
        rows = [
            {"time": 2000, "open": "2", "high": "3", "low": "1", "close": "2.5", "volume": "20"},
            {"time": 1000, "open": "bad", "high": "2", "low": "0.5", "close": "1.5", "volume": "10"},
            {"time": 1000, "open": "1", "high": "2", "low": "0.5", "close": "1.5", "volume": "10"},
        ]
        df = parse_klines(rows)
        self.assertIsNotNone(df)
        self.assertEqual(df["time"].tolist(), [1000, 2000])

    def test_invalid_payload(self):
        self.assertIsNone(parse_klines([]))
        self.assertIsNone(parse_klines([{"foo": 1}, {"foo": 2}]))
        self.assertIsNone(parse_klines("not a list"))


if __name__ == "__main__":
    unittest.main()
