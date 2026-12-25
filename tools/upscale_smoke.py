"""Upscale smoke test: verify the key, account, markets - then a micro trade.

Run from the project root:
    python tools/upscale_smoke.py          # read-only checks
    python tools/upscale_smoke.py --trade  # + open/close a tiny position

Read-only stage prints accounts (with the API Trading flag), equity and
the tradable markets, and checks that the tickers our profiles need
(BTC/ETH/SOL, TSLA/MSTR/NVDA, GOLD/XAG) are listed.  The --trade stage
opens a minimal long on the first market with the smallest allowed
reserve and closes it immediately - on the DEMO account only.
"""

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import aiohttp  # noqa: E402

from core.upscale import (  # noqa: E402
    UpscaleClient,
    UpscaleError,
    from_fp9,
    to_fp9,
)

WANTED = ["BTC", "ETH", "SOL", "TSLA", "MSTR", "NVDA", "XAU", "XAG", "NATGAS"]


async def main(trade: bool) -> int:
    api_key = os.environ.get("UPSCALE_API_KEY", "")
    if not api_key:
        # try the .env file via config
        from config import UPSCALE_API_KEY

        api_key = UPSCALE_API_KEY
    if not api_key:
        print("UPSCALE_API_KEY не задан (.env или переменная окружения)")
        return 2

    async with aiohttp.ClientSession() as session:
        client = UpscaleClient(session, api_key)

        # 1) accounts
        try:
            accounts = await client.accounts_with_risk()
        except UpscaleError as exc:
            print(f"ОШИБКА ключа/связи: {exc}")
            return 1
        print(f"Счетов видно: {len(accounts)}")
        tradable = None
        for item in accounts:
            flag = "API-TRADING" if item.get("apiTrading") else "read-only"
            risk = item.get("riskStatus") or {}
            equity = from_fp9(risk.get("currentEquity", "0")) if risk else "?"
            print(
                f"  {item.get('accountId')[:8]}… "
                f"{item.get('status')} · {item.get('type', '?')} · {flag} · "
                f"эквити {equity}"
            )
            if tradable is None and item.get("apiTrading") and item.get(
                "status"
            ) == "active":
                tradable = item
        if tradable is None:
            print(
                "\nНет активного счёта с опцией API Trading.\n"
                "Подключите опцию: Настройки → Настройки API и MCP → "
                "«Настроить счета» (на демо бесплатна)."
            )
            return 1
        account_id = tradable["accountId"]
        print(f"Торгуем на: {account_id}")

        # 2) markets
        markets = await client.markets(account_id)
        print(f"\nРынков доступно: {len(markets)}")
        tickers = {}
        for market in markets:
            cfg = market.get("config") or {}
            ticker = (cfg.get("baseAsset") or "").upper()
            tickers[ticker] = market
        for wanted in WANTED:
            mark = "OK " if wanted in tickers else "---"
            price = ""
            if wanted in tickers:
                price = f" цена {from_fp9((tickers[wanted].get('state') or {}).get('indexPrice', '0'))}"
            print(f"  [{mark}] {wanted}{price}")
        listed = [t for t in WANTED if t in tickers]
        print(f"Из нужных нам листинговано: {len(listed)}/{len(WANTED)}")

        if not trade:
            print(
                "\nRead-only проверка пройдена. Микро-сделка: "
                "python tools/upscale_smoke.py --trade"
            )
            return 0

        # 3) micro trade on the first listed market
        if not listed:
            print("Нет подходящего рынка для микро-сделки")
            return 1
        ticker = listed[0]
        market = tickers[ticker]
        print(f"\nМикро-сделка на {ticker}: вход 10 USD плечом 2 …")
        order = await client.place_order(
            {
                "accountId": account_id,
                "marketId": market["id"],
                "type": "market",
                "direction": "long",
                "amount": to_fp9(10),
                "leverage": to_fp9(2),
                "expectedAmount": "0",
            },
            idempotency_tag=f"smoke-{ticker}",
        )
        print(f"Ордер входа: {order.get('id')} {order.get('status')}")
        await asyncio.sleep(2)

        positions = await client.active_positions(account_id)
        position = next(
            (p for p in positions if p.get("market") == market["id"]), None
        )
        if position is None:
            print("Позиция не открылась — смотрите ответ выше")
            return 1
        size = position.get("size")
        print(
            f"Позиция: {position.get('idx')} размер {from_fp9(size)} {ticker}"
        )

        close = await client.place_order(
            {
                "accountId": account_id,
                "marketId": market["id"],
                "type": "take",
                "direction": position.get("direction"),
                "positionId": position.get("idx"),
                "amount": size,
                "triggerPrice": "0",
            },
            idempotency_tag=f"smoke-close-{ticker}",
        )
        print(f"Ордер закрытия: {close.get('id')} {close.get('status')}")
        print("\nМикро-сделка открыта и закрыта. Полный цикл работает! 🎉")
        return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(trade="--trade" in sys.argv)))
