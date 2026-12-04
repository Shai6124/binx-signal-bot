import time
from collections import deque


class SignalRateLimiter:
    """Global throttle for outgoing alerts.

    ``PER_SYMBOL_COOLDOWN_MIN`` protects one symbol, but a market-wide move can
    still produce dozens of alerts across different symbols.  This limiter adds
    a global minimum interval and an hourly cap.
    """

    def __init__(self, min_interval_sec: float, max_per_hour: int):
        self.min_interval_sec = max(0.0, float(min_interval_sec))
        self.max_per_hour = max(1, int(max_per_hour))
        self._timestamps: deque[float] = deque()

    def _prune(self, now: float) -> None:
        cutoff = now - 3600.0
        while self._timestamps and self._timestamps[0] < cutoff:
            self._timestamps.popleft()

    def allow(self, now: float | None = None) -> bool:
        """Reserve a slot if the alert is allowed.

        The slot is reserved immediately (not after the network request), so
        two tasks cannot pass the limit at the same time.
        """
        now = time.time() if now is None else now
        self._prune(now)

        if len(self._timestamps) >= self.max_per_hour:
            return False
        if self._timestamps and now - self._timestamps[-1] < self.min_interval_sec:
            return False

        self._timestamps.append(now)
        return True

    def reset(self) -> None:
        self._timestamps.clear()
