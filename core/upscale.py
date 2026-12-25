"""Upscale Trade API client (demo challenge accounts).

Upscale (upscale.trade) is a prop-trading platform whose demo challenge
accounts replicate real trading conditions (spreads, commissions,
funding).  Its public API lets a bot open and manage positions with a
personal bearer key created in the app: «Настройки аккаунта» →
«Настройки API и MCP» → «API-ключи».  Trading requires the (free)
API Trading option enabled on the account at challenge creation.

Key conventions (see developers docs, b29ea5e):
- every number is an fp9 raw integer string: value scaled by 10^9
  ("100000000000" = 100 USD, "10000000000" = 10x leverage);
- `amount` on an opening market order is a QUOTE (USD) reserve; on a
  closing `take` order it is a BASE size;
- positions are directional: closing is a `take` order in the SAME
  direction as the position, never an opposite market order;
- write requests carry an x-idempotency-key; a retry must reuse it;
- errors return a stable machine-readable `error` code - branch on it.

This module never touches real money accounts beyond what the key's
owner enables; the bot targets demo challenges (TRADE_MODE=upscale).
"""

import asyncio
import logging
import uuid
from decimal import Decimal
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

UPSCALE_BASE = "https://api.upscale.trade"
FP9 = Decimal(10) ** 9


class UpscaleError(RuntimeError):
    """Non-2xx answer with a stable machine-readable code."""

    def __init__(self, method: str, path: str, status: int, code: str,
                 message: str):
        self.status = status
        self.code = code
        super().__init__(f"{method} {path} -> {status} {code}: {message}")


def to_fp9(value) -> str:
    """Human decimal -> fp9 raw string: 100 -> '100000000000'."""
    return str(int(Decimal(str(value)) * FP9))


def from_fp9(raw: str) -> Decimal:
    """fp9 raw string -> Decimal (never float: it drops low digits)."""
    return Decimal(str(raw)) / FP9


class UpscaleClient:
    """Thin REST client with bearer auth, fp9 and idempotency handling."""

    def __init__(self, session: aiohttp.ClientSession, api_key: str) -> None:
        self.session = session
        self.api_key = api_key
        self._idempotency_keys: dict[str, str] = {}

    async def call(
        self, method: str, path: str, body: dict[str, Any] | None = None,
        idempotency_tag: str | None = None,
    ) -> Any:
        if not self.api_key:
            raise UpscaleError("GET", path, 401, "auth_required",
                               "UPSCALE_API_KEY не задан")
        headers = {"Authorization": f"Bearer {self.api_key}"}
        if body is not None:
            # One key per logical request; retries of the same logical
            # request (same tag) must send the same key again.
            if idempotency_tag:
                key = self._idempotency_keys.setdefault(
                    idempotency_tag, str(uuid.uuid4())
                )
            else:
                key = str(uuid.uuid4())
            headers["Content-Type"] = "application/json"
            headers["x-idempotency-key"] = key
        try:
            async with self.session.request(
                method, f"{UPSCALE_BASE}{path}",
                json=body, headers=headers,
            ) as response:
                if response.status == 204:
                    return None
                payload = await response.json(content_type=None)
        except UpscaleError:
            raise
        except Exception as exc:
            raise UpscaleError(method, path, 0, "network_error", str(exc))

        if not response.ok:
            raise UpscaleError(
                method, path, response.status,
                str((payload or {}).get("error", "unknown")),
                str((payload or {}).get("message", "")),
            )
        return payload

    # --- accounts ----------------------------------------------------------

    async def accounts_with_risk(self) -> list[dict[str, Any]]:
        """All accounts of the key owner; tradable ones have apiTrading."""
        return await self.call("GET", "/accounts/with-risk-status") or []

    async def pick_trading_account(self, account_id: str = "") -> dict:
        accounts = await self.accounts_with_risk()
        for item in accounts:
            if item.get("status") != "active" or not item.get("apiTrading"):
                continue
            if account_id and item.get("accountId") != account_id:
                continue
            return item
        raise UpscaleError(
            "GET", "/accounts/with-risk-status", 403,
            "api_trading_not_enabled",
            "Нет активного счёта с опцией API Trading (создайте демо-"
            "челлендж с опцией API Trading)",
        )

    # --- markets -----------------------------------------------------------

    async def markets(self, account_id: str) -> list[dict[str, Any]]:
        return await self.call(
            "GET", f"/v2/markets?accountId={account_id}"
        ) or []

    # --- orders ------------------------------------------------------------

    async def place_order(self, order: dict[str, Any],
                          idempotency_tag: str | None = None) -> dict:
        return await self.call(
            "POST", "/orders", order, idempotency_tag=idempotency_tag
        ) or {}

    async def active_orders(self, account_id: str) -> list[dict]:
        return await self.call(
            "GET", f"/orders/{account_id}/active"
        ) or []

    async def patch_order_trigger(self, order_id: str, price) -> dict:
        return await self.call(
            "PATCH", f"/orders/{order_id}",
            {"triggerPrice": to_fp9(price)},
        ) or {}

    async def cancel_order(self, order_id: str) -> Any:
        return await self.call("DELETE", f"/orders/{order_id}")

    # --- positions ---------------------------------------------------------

    async def active_positions(self, account_id: str) -> list[dict]:
        return await self.call(
            "GET", f"/positions/{account_id}/active"
        ) or []

    async def position_history(self, account_id: str) -> list[dict]:
        return await self.call(
            "GET", f"/positions/{account_id}/portfolio/history"
        ) or []


def upscale_asset(bingx_symbol: str) -> str | None:
    """Map a BingX symbol to an Upscale base-asset ticker.

    Crypto majors map directly; BingX synth instruments map to Upscale
    RWA tickers where the naming allows it.  Unknown -> None (the signal
    is skipped for execution, Telegram still gets it).
    """
    name = bingx_symbol.upper().replace("-SWAP", "")
    if not name.endswith("-USDT"):
        return None
    base = name[: -len("-USDT")]

    if base.startswith("NCSK"):  # synth stocks: NCSKTSLA2USD -> TSLA
        inner = base[len("NCSK"):]
        for suffix in ("2USD", "USD"):
            if inner.endswith(suffix):
                inner = inner[: -len(suffix)]
                # BingX prefixes some contracts with digits (7241NATGAS).
                return inner.lstrip("0123456789") or None
        return None
    if base.startswith("NCSI"):  # synth indices
        inner = base[len("NCSI"):]
        for suffix in ("2USD", "USD"):
            if inner.endswith(suffix):
                inner = inner[: -len(suffix)]
                return inner.lstrip("0123456789") or None
        return None
    if base.startswith("NCCO"):  # metals/commodities
        inner = base[len("NCCO"):]
        for suffix in ("2USD", "USD"):
            if inner.endswith(suffix):
                inner = inner[: -len(suffix)]
                inner = inner.lstrip("0123456789")
                # BingX GOLD is the spot metal: Upscale lists it as XAU.
                return {"GOLD": "XAU"}.get(inner, inner) or None
        return None
    if base.startswith("NCFX"):  # forex: NCFXEUR2USD -> EUR
        inner = base[len("NCFX"):]
        for suffix in ("2USD", "USD"):
            if inner.endswith(suffix):
                inner = inner[: -len(suffix)]
                return inner.lstrip("0123456789") or None
        return None
    if base.startswith("1000"):
        return base[len("1000"):]  # 1000PEPE -> PEPE if listed
    return base
