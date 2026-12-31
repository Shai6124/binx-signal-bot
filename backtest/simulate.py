from dataclasses import dataclass, field

from core.signal_engine import FeatureRow


@dataclass
class SimulatedTrade:
    """One virtual trade with exactly the tracker's partial-TP rules.

    The class is deliberately independent of Telegram, JSON files and
    ``datetime.now()`` so it can be unit-tested with hand-written candles.
    """

    symbol: str
    direction: str
    entry: float
    stop: float
    tp1: float
    tp2: float
    tp3: float
    risk: float
    opened_at_ms: int
    expires_at_ms: int
    strategy: str
    features: FeatureRow | None = None
    fractions: tuple[float, float, float] = (0.5, 0.3, 0.2)
    tp1_stop_fraction: float = 0.0
    tp2_stop_fraction: float = 0.0
    # Round-trip commission as % of price (taker in + taker out).
    # 0 = off.  The cost is converted to R via the initial stop distance:
    # a 0.10% round trip with a stop 1% away eats 0.10R per trade.
    commission_round_trip_pct: float = 0.0
    # Adverse slippage as % of price.  Charged at entry (market order on
    # the trigger impulse) and again on market exits (stop/BE/expire fill
    # worse than the level); TP exits are limit-like and pay nothing.
    slippage_pct: float = 0.0
    # Early breakeven: move the stop to entry as soon as one outcome
    # candle CLOSES in the trade's favour (instead of waiting for TP1).
    # The stop only ever improves: if TP1 trailing already moved it past
    # the entry, it stays there.
    be_after_favorable_candle: bool = False
    # Distance-based breakeven: move the stop to entry as soon as price
    # travels be_at_r * risk in the trade's favour (wick counts).  0 = off.
    be_at_r: float = 0.0
    _candle_be_done: bool = field(default=False, init=False, repr=False)
    _stop_moved: bool = field(default=False, init=False, repr=False)
    entry_index: int = 0
    next_index: int = 0
    tp1_hit: bool = False
    tp2_hit: bool = False
    tp3_hit: bool = False
    realized_r: float = 0.0
    closed_fraction: float = 0.0
    status: str = "ACTIVE"
    last_price: float = field(default=0.0)
    exit_price: float | None = None
    exit_time_ms: int | None = None
    pnl_r: float = 0.0
    mae_r: float = 0.0
    mfe_r: float = 0.0
    bars_held: int = 0

    def __post_init__(self) -> None:
        if self.last_price <= 0:
            self.last_price = self.entry

    @property
    def is_up(self) -> bool:
        return self.direction == "UP"

    @property
    def r1(self) -> float:
        return abs(self.tp1 - self.entry) / self.risk

    @property
    def r2(self) -> float:
        return abs(self.tp2 - self.entry) / self.risk

    @property
    def r3(self) -> float:
        return abs(self.tp3 - self.entry) / self.risk

    def process_price(self, price: float, time_ms: int) -> None:
        if self.status != "ACTIVE":
            return
        self.last_price = float(price)
        is_up = self.is_up

        stop_hit = price <= self.stop if is_up else price >= self.stop
        if stop_hit:
            if self.tp1_hit or self._stop_moved:
                # After TP1 the stop trails at entry (classic BE) or
                # part-way to TP1; the early-candle BE moves it the same
                # way.  The remaining fraction closes at the current stop
                # price, banking that move on top of realized_r.
                remaining = max(0.0, 1.0 - self.closed_fraction)
                realized = self.realized_r
                if remaining > 0:
                    if is_up:
                        realized += (
                            remaining * (self.stop - self.entry) / self.risk
                        )
                    else:
                        realized += (
                            remaining * (self.entry - self.stop) / self.risk
                        )
                self._close("BE", realized, time_ms, price)
            else:
                self._close("LOSS", -1.0, time_ms, price)
            return

        levels = (
            ("tp1", self.tp1, self.r1, self.fractions[0]),
            ("tp2", self.tp2, self.r2, self.fractions[1]),
            ("tp3", self.tp3, self.r3, self.fractions[2]),
        )
        for name, level, r_mult, fraction in levels:
            if getattr(self, f"{name}_hit"):
                continue
            reached = price >= level if is_up else price <= level
            if not reached:
                break
            setattr(self, f"{name}_hit", True)
            self.realized_r += fraction * r_mult
            self.closed_fraction += fraction
            if name == "tp1":
                # Trail the stop: 0.0 = entry (classic BE), 0.5 = halfway
                # to TP1.  The formula works for both directions.
                if self.tp1_stop_fraction > 0:
                    self.stop = self.entry + self.tp1_stop_fraction * (
                        self.tp1 - self.entry
                    )
                else:
                    self.stop = self.entry
            if name == "tp2" and self.tp2_stop_fraction > 0:
                # Win-stop: after TP2 the stop trails towards TP2.  It only
                # ever moves into profit, never back.
                candidate = self.entry + self.tp2_stop_fraction * (
                    self.tp2 - self.entry
                )
                if self.is_up:
                    self.stop = max(self.stop, candidate)
                else:
                    self.stop = min(self.stop, candidate)
            if name == "tp3":
                self._close("WIN", self.realized_r, time_ms, price)
                return

        # Distance-based breakeven: price travelled be_at_r * risk in our
        # favour -> park the stop at the entry (never worsening a stop
        # that TP1/TP2 trailing already moved into profit).
        if (
            self.be_at_r > 0
            and not self._stop_moved
            and self.status == "ACTIVE"
            and self.risk > 0
        ):
            travel = (
                (price - self.entry) if is_up else (self.entry - price)
            ) / self.risk
            if travel >= self.be_at_r:
                self._stop_moved = True
                if is_up:
                    self.stop = max(self.stop, self.entry)
                else:
                    self.stop = min(self.stop, self.entry)

    def process_candle(
        self,
        open_price: float,
        high: float,
        low: float,
        close: float,
        open_time_ms: int,
        close_time_ms: int,
    ) -> None:
        """Process one finished candle, including its wicks.

        The intrabar path is unknown, so the same approximation as the live
        tracker is used: bullish candle -> low first, then high; bearish
        candle -> high first, then low.
        """
        if self.status != "ACTIVE":
            return
        if close_time_ms <= self.opened_at_ms:
            return

        if self.expires_at_ms <= open_time_ms:
            self.expire(self.last_price, open_time_ms)
            return

        if self.is_up:
            self.mfe_r = max(self.mfe_r, (high - self.entry) / self.risk)
            self.mae_r = min(self.mae_r, (low - self.entry) / self.risk)
        else:
            self.mfe_r = max(self.mfe_r, (self.entry - low) / self.risk)
            self.mae_r = min(self.mae_r, (self.entry - high) / self.risk)

        if close >= open_price:
            path = (open_price, low, high, close)
        else:
            path = (open_price, high, low, close)
        for price in path:
            if self.status != "ACTIVE":
                break
            self.process_price(float(price), close_time_ms)

        self.bars_held += 1

        if (
            self.be_after_favorable_candle
            and not self._candle_be_done
            and self.status == "ACTIVE"
        ):
            favorable = (
                close > self.entry if self.is_up else close < self.entry
            )
            if favorable:
                self._candle_be_done = True
                # Move to breakeven, never worsening an already-trailed
                # stop (TP1/TP2 trailing may sit past the entry).
                if self.is_up:
                    self.stop = max(self.stop, self.entry)
                else:
                    self.stop = min(self.stop, self.entry)
                self._stop_moved = True

        if self.status == "ACTIVE" and self.expires_at_ms <= close_time_ms:
            self.expire(close, close_time_ms)

    def expire(self, price: float, time_ms: int) -> None:
        if self.status != "ACTIVE":
            return
        remaining = max(0.0, 1.0 - self.closed_fraction)
        pnl = self.realized_r
        if remaining > 0 and price > 0:
            if self.is_up:
                move_r = (price - self.entry) / self.risk
            else:
                move_r = (self.entry - price) / self.risk
            pnl += remaining * move_r
        self._close("EXPIRED", pnl, time_ms, price)

    def close_open(self, price: float, time_ms: int) -> None:
        """Mark an unfinished trade at the end of the test window."""
        if self.status != "ACTIVE":
            return
        remaining = max(0.0, 1.0 - self.closed_fraction)
        pnl = self.realized_r
        if remaining > 0 and price > 0:
            if self.is_up:
                move_r = (price - self.entry) / self.risk
            else:
                move_r = (self.entry - price) / self.risk
            pnl += remaining * move_r
        self._close("OPEN", pnl, time_ms, price)

    def _close(
        self, status: str, pnl_r: float, time_ms: int, price: float
    ) -> None:
        pnl = float(pnl_r)
        if self.commission_round_trip_pct > 0 and self.risk > 0:
            # Round-trip fee on notional, expressed in R via the initial
            # stop distance.  self.risk is the never-mutated initial
            # |entry - stop|, so the cost is the same for every exit path.
            pnl -= (
                self.commission_round_trip_pct
                / 100.0
                * self.entry
                / self.risk
            )
        if self.slippage_pct > 0 and self.risk > 0:
            slip = self.slippage_pct / 100.0
            # Entry slip: a market entry always fills worse by `slip`.
            pnl -= slip * self.entry / self.risk
            # Market-exit slip: stop/BE/expire fills slip on the fraction
            # that is still open at that moment.  TP exits are limits.
            if status in ("LOSS", "BE", "EXPIRED", "OPEN"):
                remaining = max(0.0, 1.0 - self.closed_fraction)
                pnl -= slip * float(price) / self.risk * remaining
        self.status = status
        self.pnl_r = pnl
        self.exit_price = float(price)
        self.exit_time_ms = int(time_ms)
        self.last_price = float(price)

    @property
    def duration_hours(self) -> float:
        if self.exit_time_ms is None:
            return 0.0
        return max(0.0, (self.exit_time_ms - self.opened_at_ms) / 3_600_000)
