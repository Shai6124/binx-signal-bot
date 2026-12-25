"""Demo order execution on BingX VST.

When TRADE_MODE=demo, every signal the bot sends to Telegram is also
opened automatically on the BingX Perpetual Futures DEMO account with
exactly the trade plan from the message:

- market entry, quantity sized by RISK_PER_TRADE_PCT of DEPOSIT_USDT;
- three reduce-only LIMIT take-profits sized 50/30/20 at TP1/TP2/TP3;
- a conditional MARKET stop for the full size at the plan's stop;
- after TP1 fills, the stop is re-placed at the TP1_STOP_FRACTION point
  (same rule the tracker applies to virtual signals);
- on TTL expiry the remainder is closed at market and orders cancelled.

Only the VST demo domain is ever used (see core.vst) - live trading is
not wired anywhere in this project.
"""

import asyncio
import logging
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from config import (
    BINGX_API_KEY,
    BINGX_API_SECRET,
    DEPOSIT_USDT,
    RISK_PER_TRADE_PCT,
    TP1_CLOSE,
    TP2_CLOSE,
    TP3_CLOSE,
    resolve_exit_fractions,
)
from core.state import AppContext
from core.vst import VstClient, VstError

logger = logging.getLogger(__name__)

MANAGE_INTERVAL_SEC = 30
DEFAULT_DEMO_DEPOSIT = 1000.0
QTY_DECIMALS = 6


def round_qty(qty: float) -> float:
    return math.floor(qty * 10**QTY_DECIMALS) / 10**QTY_DECIMALS


def sized_quantity(
    entry: float, stop: float, deposit: float, risk_pct: float
) -> float:
    """Position size so that stop distance = risk_pct of the deposit."""
    risk_distance = abs(entry - stop)
    if risk_distance <= 0:
        return 0.0
    risk_amount = max(deposit, DEFAULT_DEMO_DEPOSIT) * risk_pct / 100.0
    return round_qty(risk_amount / risk_distance)


@dataclass
class ManagedPosition:
    symbol: str
    direction: str  # UP | DOWN
    entry: float
    stop: float
    tp1: float
    tp2: float
    tp3: float
    quantity: float
    expires_at: datetime
    strategy: str
    tp_ids: dict[str, str] = field(default_factory=dict)
    sl_id: str = ""
    tp1_done: bool = False
    tp2_done: bool = False
    closed: bool = False

    @property
    def is_up(self) -> bool:
        return self.direction == "UP"

    @property
    def close_side(self) -> str:
        return "SELL" if self.is_up else "BUY"

    @property
    def position_side(self) -> str:
        return "LONG" if self.is_up else "SHORT"


class DemoExecutor:
    """Opens and manages the signal plan on the VST demo account."""

    def __init__(self, ctx: AppContext, session) -> None:
        self.ctx = ctx
        self.client = VstClient(session, BINGX_API_KEY, BINGX_API_SECRET)
        self.positions: dict[str, ManagedPosition] = {}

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
            logger.info("VST: %s уже под управлением — пропуск", symbol)
            return False
        risk = abs(price - levels["stop"])
        quantity = sized_quantity(
            price, levels["stop"], DEPOSIT_USDT, RISK_PER_TRADE_PCT
        )
        if quantity <= 0 or risk <= 0:
            logger.warning("VST: некорректный размер/риск для %s", symbol)
            return False

        stamp = int(time.time() * 1000)
        position = ManagedPosition(
            symbol=symbol,
            direction=direction,
            entry=price,
            stop=levels["stop"],
            tp1=levels["tp1"],
            tp2=levels["tp2"],
            tp3=levels["tp3"],
            quantity=quantity,
            expires_at=datetime.now() + timedelta(hours=ttl_hours),
            strategy=strategy,
        )
        try:
            await self.client.place_order(
                symbol=symbol,
                side="BUY" if position.is_up else "SELL",
                position_side=position.position_side,
                order_type="MARKET",
                quantity=quantity,
                client_order_id=f"sig{stamp}",
            )
            fractions = (TP1_CLOSE, TP2_CLOSE, TP3_CLOSE)
            for name, level, fraction in zip(
                ("tp1", "tp2", "tp3"),
                (levels["tp1"], levels["tp2"], levels["tp3"]),
                fractions,
            ):
                order_id = f"{name}{stamp}"
                await self.client.place_order(
                    symbol=symbol,
                    side=position.close_side,
                    position_side=position.position_side,
                    order_type="LIMIT",
                    quantity=round_qty(quantity * fraction),
                    price=level,
                    client_order_id=order_id,
                    reduce_only=True,
                )
                position.tp_ids[name] = order_id
            position.sl_id = f"sl{stamp}"
            await self.client.stop_order(
                symbol=symbol,
                side=position.close_side,
                position_side=position.position_side,
                stop_price=position.stop,
                client_order_id=position.sl_id,
            )
        except VstError as exc:
            logger.error("VST: ордер %s не размещён: %s", symbol, exc)
            return False

        self.positions[symbol] = position
        logger.info(
            "VST: %s %s qty=%s entry=%.8g stop=%.8g tp1=%.8g (демо)",
            symbol, direction, quantity, price, levels["stop"],
            levels["tp1"],
        )
        return True

    # -- management ---------------------------------------------------------

    async def _refresh_stop(
        self, position: ManagedPosition, new_stop: float
    ) -> None:
        try:
            await self.client.cancel_order(position.symbol, position.sl_id)
        except VstError as exc:
            logger.warning("VST: не удалось снять стоп %s: %s", position.symbol, exc)
        position.stop = new_stop
        stamp = int(time.time() * 1000)
        position.sl_id = f"sl{stamp}"
        await self.client.stop_order(
            symbol=position.symbol,
            side=position.close_side,
            position_side=position.position_side,
            stop_price=new_stop,
            client_order_id=position.sl_id,
        )

    async def _close_position(self, position: ManagedPosition) -> None:
        for order_id in list(position.tp_ids.values()) + [position.sl_id]:
            try:
                await self.client.cancel_order(position.symbol, order_id)
            except VstError:
                pass  # already filled or cancelled
        try:
            await self.client.place_order(
                symbol=position.symbol,
                side=position.close_side,
                position_side=position.position_side,
                order_type="MARKET",
                quantity=position.quantity,
                client_order_id=f"ttl{int(time.time() * 1000)}",
                reduce_only=True,
            )
        except VstError as exc:
            logger.warning("VST: закрытие %s по TTL: %s", position.symbol, exc)
        position.closed = True

    async def manage_once(self) -> None:
        for symbol, position in list(self.positions.items()):
            try:
                await self._manage_symbol(position)
            except VstError as exc:
                logger.warning("VST: управление %s: %s", symbol, exc)
            if position.closed:
                self.positions.pop(symbol, None)

    async def _manage_symbol(self, position: ManagedPosition) -> None:
        open_ids: set[str] = set()
        orders = await self.client.open_orders(position.symbol) or []
        if isinstance(orders, dict):
            orders = orders.get("orders") or []
        for order in orders:
            client_id = order.get("clientOrderId")
            if client_id:
                open_ids.add(str(client_id))

        # TP1 filled -> trail the stop (same rule as the tracker).
        tp1_fraction, tp2_fraction = resolve_exit_fractions(position.strategy)
        if not position.tp1_done and position.tp_ids["tp1"] not in open_ids:
            position.tp1_done = True
            if tp1_fraction > 0:
                new_stop = position.entry + tp1_fraction * (
                    position.tp1 - position.entry
                )
            else:
                new_stop = position.entry
            await self._refresh_stop(position, new_stop)
            logger.info(
                "VST: %s TP1 исполнен, стоп -> %.8g", position.symbol, new_stop
            )

        # TP2 filled -> win-stop.
        if position.tp2_done is False and position.tp_ids["tp2"] not in open_ids:
            position.tp2_done = True
            if tp2_fraction > 0:
                new_stop = max(
                    position.stop,
                    position.entry
                    + tp2_fraction * (position.tp2 - position.entry),
                ) if position.is_up else min(
                    position.stop,
                    position.entry
                    + tp2_fraction * (position.tp2 - position.entry),
                )
                await self._refresh_stop(position, new_stop)
                logger.info(
                    "VST: %s TP2 исполнен, вин-стоп -> %.8g",
                    position.symbol, new_stop,
                )

        # Position fully closed?
        positions = await self.client.positions(position.symbol) or []
        if isinstance(positions, dict):
            positions = positions.get("positions") or []
        still_open = any(
            (p or {}).get("positionSide") == position.position_side
            and float((p or {}).get("qty") or 0) > 0
            for p in positions
        )
        if not still_open:
            position.closed = True
            logger.info("VST: %s позиция закрыта", position.symbol)
            return

        # TTL expiry -> close the remainder at market.
        if datetime.now() >= position.expires_at:
            logger.info("VST: %s TTL истёк — закрываю остаток", position.symbol)
            await self._close_position(position)

    async def manage_loop(self) -> None:
        logger.info("VST demo-исполнитель запущен (управление ордерами)")
        while self.ctx.state.running:
            try:
                await self.manage_once()
            except Exception as exc:  # keep the loop alive no matter what
                logger.warning("VST manage: %s", exc)
            await asyncio.sleep(MANAGE_INTERVAL_SEC)
