"""Automatic execution of bot signals on an Upscale demo challenge.

Mirrors the Telegram trade plan on Upscale (TRADE_MODE=upscale):

1. opening MARKET order in the signal's direction, sized so that the
   stop distance equals RISK_PER_TRADE_PCT of DEPOSIT_USDT, with the
   plan's stop attached as ``stopTriggerPrice``;
2. three conditional TAKE orders at TP1/TP2/TP3 closing 50/30/20 of the
   base size - the same ladder the tracker applies to virtual signals;
3. when TP1 has filled, the stop order's trigger is PATCHed to the
   TP1_STOP_FRACTION point (breakeven-style), after TP2 - to the
   TP2 win-stop point;
4. on TTL expiry the remainder is closed at market and leftover orders
   are cancelled.

Symbols are mapped from BingX to Upscale tickers (core.upscale.
upscale_asset); a signal for an unmapped market still goes to Telegram
but is not executed.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from config import (
    DEPOSIT_USDT,
    RISK_PER_TRADE_PCT,
    TP1_CLOSE,
    TP2_CLOSE,
    TP3_CLOSE,
    resolve_exit_fractions,
)
from core.state import AppContext
from core.upscale import (
    UpscaleClient,
    UpscaleError,
    from_fp9,
    to_fp9,
    upscale_asset,
)

logger = logging.getLogger(__name__)

MANAGE_INTERVAL_SEC = 30
DEFAULT_DEMO_DEPOSIT = 10_000.0
DEFAULT_LEVERAGE = 5
QTY_DECIMALS = 8


def _round_base(qty: float) -> str:
    return f"{qty:.{QTY_DECIMALS}f}".rstrip("0").rstrip(".") or "0"


@dataclass
class UpscalePosition:
    symbol: str            # BingX symbol (for logs)
    asset: str             # Upscale ticker
    market_id: str
    direction: str         # long | short
    position_id: str | int
    entry: float
    stop: float
    tp1: float
    tp2: float
    tp3: float
    base_size: float       # position size in base units
    expires_at: datetime
    strategy: str
    stop_order_id: str = ""
    tp_ids: dict[str, str] = field(default_factory=dict)
    tp1_done: bool = False
    tp2_done: bool = False
    closed: bool = False


class UpscaleExecutor:
    """Executes and manages the signal plans on an Upscale demo account."""

    def __init__(self, ctx: AppContext, session, account_id: str = "") -> None:
        from config import UPSCALE_API_KEY

        self.ctx = ctx
        self.client = UpscaleClient(session, UPSCALE_API_KEY)
        self.account_id = account_id
        self._account_ready = False
        self._markets: dict[str, dict] = {}  # ticker -> market record
        self.positions: dict[str, UpscalePosition] = {}

    # -- bootstrap ----------------------------------------------------------

    async def _ensure_account(self) -> bool:
        if self._account_ready:
            return True
        try:
            account = await self.client.pick_trading_account(self.account_id)
        except UpscaleError as exc:
            logger.error("Upscale: счёт для торговли не найден: %s", exc)
            return False
        self.account_id = account["accountId"]
        equity = from_fp9(
            (account.get("riskStatus") or {}).get("currentEquity", "0")
        )
        markets = await self.client.markets(self.account_id)
        for market in markets:
            ticker = (market.get("config") or {}).get("baseAsset")
            if ticker:
                self._markets[ticker.upper()] = market
        self._account_ready = True
        logger.info(
            "Upscale: счёт %s, эквити %s USD, рынков: %s",
            self.account_id, equity, len(self._markets),
        )
        return True

    def _market_for(self, asset: str) -> dict | None:
        return self._markets.get(asset.upper())

    # -- entry --------------------------------------------------------------

    async def on_signal(
        self,
        symbol: str,
        direction: str,
        price: float,
        levels: dict[str, float],
        strategy: str = "indicator",
        ttl_hours: float = 8.0,
    ) -> bool:
        if symbol in self.positions:
            return False
        if not await self._ensure_account():
            return False
        asset = upscale_asset(symbol)
        market = self._market_for(asset) if asset else None
        if market is None:
            logger.info(
                "Upscale: %s не листингован (asset=%s) — только Telegram",
                symbol, asset,
            )
            return False

        risk_distance = abs(price - levels["stop"])
        if risk_distance <= 0:
            return False
        deposit = max(DEPOSIT_USDT, DEFAULT_DEMO_DEPOSIT)
        risk_amount = deposit * RISK_PER_TRADE_PCT / 100.0
        base_size = risk_amount / risk_distance          # base units
        notional = base_size * price                     # USD
        reserve = notional / DEFAULT_LEVERAGE            # quote margin

        direction_word = "long" if direction == "UP" else "short"
        tag = f"open-{symbol}-{int(time.time())}"
        try:
            order = await self.client.place_order(
                {
                    "accountId": self.account_id,
                    "marketId": market["id"],
                    "type": "market",
                    "direction": direction_word,
                    "amount": to_fp9(round(reserve, 2)),
                    "leverage": to_fp9(DEFAULT_LEVERAGE),
                    "stopTriggerPrice": to_fp9(levels["stop"]),
                    "expectedAmount": "0",
                },
                idempotency_tag=tag,
            )
        except UpscaleError as exc:
            logger.error("Upscale: вход %s не размещён: %s", symbol, exc)
            return False

        # The order response does not carry the position id - read it back.
        try:
            positions = await self.client.active_positions(self.account_id)
        except UpscaleError as exc:
            logger.error("Upscale: позиции %s не прочитаны: %s", symbol, exc)
            return False
        position = next(
            (
                p for p in positions
                if p.get("market") == market["id"]
                and p.get("direction") == direction_word
            ),
            None,
        )
        if position is None:
            logger.warning(
                "Upscale: позиция %s не найдена после ордера %s — возможно, "
                "отложен или отклонён", symbol, order.get("id"),
            )
            return False

        size_dec = from_fp9(position.get("size", "0"))
        record = UpscalePosition(
            symbol=symbol,
            asset=(market.get("config") or {}).get("baseAsset", asset or ""),
            market_id=market["id"],
            direction=direction_word,
            position_id=position.get("idx") or position.get("id") or "",
            entry=price,
            stop=levels["stop"],
            tp1=levels["tp1"],
            tp2=levels["tp2"],
            tp3=levels["tp3"],
            base_size=float(size_dec),
            expires_at=datetime.now() + timedelta(hours=ttl_hours),
            strategy=strategy,
        )

        # TP ladder: conditional take orders closing 50/30/20 of the size.
        fractions = (TP1_CLOSE, TP2_CLOSE, TP3_CLOSE)
        for name, level, fraction in zip(
            ("tp1", "tp2", "tp3"),
            (levels["tp1"], levels["tp2"], levels["tp3"]),
            fractions,
        ):
            try:
                tp_order = await self.client.place_order(
                    {
                        "accountId": self.account_id,
                        "marketId": market["id"],
                        "type": "take",
                        "direction": direction_word,
                        "positionId": record.position_id,
                        "amount": to_fp9(
                            _round_base(record.base_size * fraction)
                        ),
                        "triggerPrice": to_fp9(level),
                    },
                    idempotency_tag=f"{tag}-{name}",
                )
                record.tp_ids[name] = str(tp_order.get("id") or "")
            except UpscaleError as exc:
                logger.error(
                    "Upscale: %s-тейк %s не размещён: %s", name, symbol, exc
                )

        # Remember the stop order id for later PATCHing (move to BE).
        try:
            orders = await self.client.active_orders(self.account_id)
            stop_order = next(
                (
                    o for o in orders
                    if o.get("type") == "stop"
                    and o.get("market") == market["id"]
                    and o.get("positionId") == record.position_id
                ),
                None,
            )
            if stop_order:
                record.stop_order_id = str(stop_order.get("id") or "")
        except UpscaleError as exc:
            logger.warning("Upscale: стоп-ордер %s не найден: %s", symbol, exc)

        self.positions[symbol] = record
        logger.info(
            "Upscale: %s %s size=%s entry=%.8g stop=%.8g tp1=%.8g (демо-челлендж)",
            symbol, direction_word, record.base_size, price,
            levels["stop"], levels["tp1"],
        )
        return True

    # -- management ---------------------------------------------------------

    async def _move_stop(self, record: UpscalePosition, new_stop: float) -> None:
        if not record.stop_order_id:
            return
        try:
            await self.client.patch_order_trigger(
                record.stop_order_id, new_stop
            )
            record.stop = new_stop
            logger.info(
                "Upscale: %s стоп -> %.8g", record.symbol, new_stop
            )
        except UpscaleError as exc:
            logger.warning(
                "Upscale: перенос стопа %s: %s", record.symbol, exc
            )

    async def _close_remaining(self, record: UpscalePosition) -> None:
        for order_id in list(record.tp_ids.values()):
            if order_id:
                try:
                    await self.client.cancel_order(order_id)
                except UpscaleError:
                    pass  # already filled or cancelled
        try:
            await self.client.place_order(
                {
                    "accountId": self.account_id,
                    "marketId": record.market_id,
                    "type": "take",
                    "direction": record.direction,
                    "positionId": record.position_id,
                    "amount": to_fp9(_round_base(record.base_size)),
                    "triggerPrice": "0",  # fill now at market
                },
                idempotency_tag=f"ttl-{record.symbol}-{int(time.time())}",
            )
        except UpscaleError as exc:
            logger.warning("Upscale: TTL-закрытие %s: %s", record.symbol, exc)
        record.closed = True

    async def manage_once(self) -> None:
        if not self._account_ready and not await self._ensure_account():
            return
        for symbol, record in list(self.positions.items()):
            try:
                await self._manage_record(record)
            except UpscaleError as exc:
                logger.warning("Upscale: управление %s: %s", symbol, exc)
            if record.closed:
                self.positions.pop(symbol, None)

    async def _manage_record(self, record: UpscalePosition) -> None:
        # Position fully closed?
        positions = await self.client.active_positions(self.account_id)
        still_open = any(
            (str(p.get("idx") or p.get("id") or "")) == str(record.position_id)
            and float(from_fp9(p.get("size", "0"))) > 0
            for p in positions
        )
        if not still_open:
            record.closed = True
            logger.info("Upscale: %s позиция закрыта", record.symbol)
            return

        open_ids: set[str] = set()
        for order in await self.client.active_orders(self.account_id):
            order_id = str(order.get("id") or "")
            if order_id:
                open_ids.add(order_id)

        tp1_fraction, tp2_fraction = resolve_exit_fractions(record.strategy)

        if not record.tp1_done and record.tp_ids.get("tp1", "x") not in open_ids:
            record.tp1_done = True
            if tp1_fraction > 0:
                new_stop = record.entry + tp1_fraction * (
                    record.tp1 - record.entry
                )
            else:
                new_stop = record.entry
            await self._move_stop(record, new_stop)

        if not record.tp2_done and record.tp_ids.get("tp2", "x") not in open_ids:
            record.tp2_done = True
            if tp2_fraction > 0:
                candidate = record.entry + tp2_fraction * (
                    record.tp2 - record.entry
                )
                new_stop = (
                    max(record.stop, candidate)
                    if record.direction == "long"
                    else min(record.stop, candidate)
                )
                await self._move_stop(record, new_stop)

        if datetime.now() >= record.expires_at:
            logger.info(
                "Upscale: %s TTL истёк — закрываю остаток", record.symbol
            )
            await self._close_remaining(record)

    async def manage_loop(self) -> None:
        logger.info("Upscale demo-исполнитель запущен (TRADE_MODE=upscale)")
        while self.ctx.state.running:
            try:
                await self.manage_once()
            except Exception as exc:
                logger.warning("Upscale manage: %s", exc)
            await asyncio.sleep(MANAGE_INTERVAL_SEC)
