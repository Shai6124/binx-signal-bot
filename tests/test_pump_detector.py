import asyncio
import time
import unittest
from collections import deque

from core import pump_detector


class PumpDetectorTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        pump_detector.reset_pump_detector()

    async def test_pump_triggers_callback(self):
        now = time.time()
        pump_detector.PRICE_HISTORY["AAA-USDT"] = deque([(now - 65, 100.0)])
        called = asyncio.Event()
        changes: list[float] = []

        async def callback(symbol: str, change: float) -> None:
            changes.append(change)
            called.set()

        pump_detector.detect_pump("AAA-USDT", 101.0, callback)
        await asyncio.wait_for(called.wait(), timeout=1.0)
        self.assertAlmostEqual(changes[0], 0.01, places=6)

    async def test_stale_reference_does_not_trigger(self):
        now = time.time()
        pump_detector.PRICE_HISTORY["BBB-USDT"] = deque([(now - 200, 100.0)])
        called = False

        async def callback(symbol: str, change: float) -> None:
            nonlocal called
            called = True

        pump_detector.detect_pump("BBB-USDT", 101.0, callback)
        await asyncio.sleep(0.05)
        self.assertFalse(called)

    async def test_small_move_does_not_trigger(self):
        now = time.time()
        pump_detector.PRICE_HISTORY["CCC-USDT"] = deque([(now - 65, 100.0)])
        called = False

        async def callback(symbol: str, change: float) -> None:
            nonlocal called
            called = True

        pump_detector.detect_pump("CCC-USDT", 100.1, callback)
        await asyncio.sleep(0.05)
        self.assertFalse(called)


if __name__ == "__main__":
    unittest.main()
