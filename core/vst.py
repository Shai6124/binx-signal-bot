"""BingX VST demo-trading client.

Places and manages orders on the BingX Perpetual Futures DEMO environment
(VST virtual USDT).  Safety by construction: the ONLY base URL in this
module is the VST demo domain (https://open-api-vst.bingx.com).  The live
domain appears nowhere in the codebase, so no configuration mistake can
route a demo order to real money.

Signing (BingX v2/v3): all business parameters + timestamp, sorted by key
in ASCII order, joined as ``key=value&...`` (values NOT url-encoded in the
signature source); ``signature`` = lowercase hex HMAC-SHA256 of that
string with the API secret; header ``X-BX-APIKEY`` carries the key.

The user enables this with TRADE_MODE=demo and BINGX_API_KEY /
BINGX_API_SECRET in .env.  The same key trades live if pointed at the
production domain, so keep the key on a dedicated sub-account with an IP
whitelist (see .env.example notes).
"""

import hashlib
import hmac
import json
import logging
import time
from typing import Any
from urllib.parse import quote

import aiohttp

logger = logging.getLogger(__name__)

# The ONLY host this module can ever talk to: the VST demo environment.
VST_BASE = "https://open-api-vst.bingx.com"


class VstError(RuntimeError):
    """BingX answered with a non-zero business code."""


def signing_string(params: dict[str, Any]) -> str:
    """``key=value&...`` with keys in ASCII order, values unencoded."""
    return "&".join(
        f"{key}={params[key]}" for key in sorted(params)
    )


def sign(secret: str, params: dict[str, Any]) -> str:
    return hmac.new(
        secret.encode("utf-8"), signing_string(params).encode("utf-8"),
        digestmod=hashlib.sha256,
    ).hexdigest()


def build_url(path: str, params: dict[str, Any], signature: str) -> str:
    """Signed URL; encode values only when the raw string needs it."""
    raw = signing_string(params)
    needs_encoding = "[" in raw or "{" in raw
    query = "&".join(
        f"{key}={quote(str(params[key]), safe='') if needs_encoding else params[key]}"
        for key in sorted(params)
    )
    return f"{VST_BASE}{path}?{query}&signature={signature}"


class VstClient:
    """Thin signed REST client for the demo environment."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        api_key: str,
        api_secret: str,
    ) -> None:
        self.session = session
        self.api_key = api_key
        self.api_secret = api_secret

    async def request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> Any:
        if not self.api_key or not self.api_secret:
            raise VstError("BINGX_API_KEY / BINGX_API_SECRET не заданы")
        payload: dict[str, Any] = {}
        for key, value in (params or {}).items():
            if value is None or value == "":
                continue
            if isinstance(value, (dict, list)):
                value = json.dumps(value, separators=(",", ":"))
            payload[key] = value
        payload["timestamp"] = int(time.time() * 1000)
        payload["recvWindow"] = 5000

        signature = sign(self.api_secret, payload)
        url = build_url(path, payload, signature)
        try:
            async with self.session.request(
                method, url, headers={"X-BX-APIKEY": self.api_key}
            ) as response:
                body = await response.json(content_type=None)
        except Exception as exc:
            raise VstError(f"{method} {path}: {exc}") from exc

        # BingX returns business errors with HTTP 200.
        code = body.get("code")
        if code not in (0, None):
            raise VstError(
                f"{method} {path}: code={code} msg={body.get('msg')}"
            )
        return body.get("data")

    # --- account -----------------------------------------------------------

    async def balance(self) -> Any:
        """Demo (VST) USDT-M perpetual account balance."""
        return await self.request("GET", "/openApi/swap/v2/user/balance")

    async def claim_vst(self, amount: int = 100_000) -> Any:
        """Top up demo funds (max 1M per call, 10M total)."""
        return await self.request(
            "POST", "/openApi/swap/v2/trade/getVst", {"amount": amount}
        )

    # --- orders ------------------------------------------------------------

    async def place_order(
        self,
        symbol: str,
        side: str,
        position_side: str,
        order_type: str = "MARKET",
        quantity: float | None = None,
        price: float | None = None,
        client_order_id: str | None = None,
        reduce_only: bool = False,
    ) -> Any:
        params: dict[str, Any] = {
            "symbol": symbol,
            "side": side,
            "positionSide": position_side,
            "type": order_type,
            "reduceOnly": str(reduce_only).lower(),
        }
        if quantity is not None:
            params["quantity"] = quantity
        if price is not None:
            params["price"] = price
        if client_order_id:
            params["clientOrderId"] = client_order_id
        return await self.request(
            "POST", "/openApi/swap/v2/trade/order", params
        )

    async def stop_order(
        self,
        symbol: str,
        side: str,
        position_side: str,
        stop_price: float,
        client_order_id: str | None = None,
    ) -> Any:
        """Conditional MARKET close when stop_price is crossed."""
        params: dict[str, Any] = {
            "symbol": symbol,
            "side": side,
            "positionSide": position_side,
            "stopPrice": stop_price,
            "type": "MARKET",
        }
        if client_order_id:
            params["clientOrderId"] = client_order_id
        return await self.request(
            "POST", "/openApi/swap/v2/trade/stopOrder", params
        )

    async def cancel_order(
        self, symbol: str, client_order_id: str
    ) -> Any:
        return await self.request(
            "DELETE",
            "/openApi/swap/v2/trade/order",
            {"symbol": symbol, "clientOrderId": client_order_id},
        )

    async def open_orders(self, symbol: str) -> Any:
        return await self.request(
            "GET", "/openApi/swap/v2/trade/openOrders", {"symbol": symbol}
        )

    async def positions(self, symbol: str | None = None) -> Any:
        return await self.request(
            "GET", "/openApi/swap/v2/user/positions",
            {"symbol": symbol} if symbol else None,
        )
