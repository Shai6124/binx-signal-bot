import unittest

from core.rate_limiter import SignalRateLimiter


class RateLimiterTest(unittest.TestCase):
    def test_global_interval_and_hourly_cap(self):
        limiter = SignalRateLimiter(min_interval_sec=60, max_per_hour=2)
        self.assertTrue(limiter.allow(now=1000.0))
        self.assertFalse(limiter.allow(now=1030.0))
        self.assertTrue(limiter.allow(now=1061.0))
        self.assertFalse(limiter.allow(now=1122.0))  # hourly cap
        self.assertTrue(limiter.allow(now=8000.0))

    def test_reset(self):
        limiter = SignalRateLimiter(min_interval_sec=60, max_per_hour=1)
        self.assertTrue(limiter.allow(now=1000.0))
        limiter.reset()
        self.assertTrue(limiter.allow(now=1000.0))


if __name__ == "__main__":
    unittest.main()
