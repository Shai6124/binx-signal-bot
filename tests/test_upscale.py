import asyncio
import unittest
from decimal import Decimal

from core.upscale import (
    UPSCALE_BASE,
    UpscaleClient,
    UpscaleError,
    from_fp9,
    to_fp9,
    upscale_asset,
)


class Fp9Test(unittest.TestCase):
    def test_to_fp9_examples_from_docs(self):
        self.assertEqual(to_fp9(100), "100000000000")
        self.assertEqual(to_fp9("0.5"), "500000000")
        self.assertEqual(to_fp9(10), "10000000000")  # 10x leverage
        self.assertEqual(to_fp9(0.05), "50000000")   # 5%

    def test_from_fp9_roundtrip(self):
        for value in ("100", "0.5", "12345.678901234", "7"):
            self.assertEqual(str(from_fp9(to_fp9(value))), value)

    def test_from_fp9_is_decimal_not_float(self):
        result = from_fp9("100000000000")
        self.assertIsInstance(result, Decimal)
        self.assertEqual(result, Decimal("100"))


class AssetMappingTest(unittest.TestCase):
    def test_crypto_direct(self):
        self.assertEqual(upscale_asset("BTC-USDT"), "BTC")
        self.assertEqual(upscale_asset("ETH-USDT"), "ETH")
        self.assertEqual(upscale_asset("1000PEPE-USDT"), "PEPE")

    def test_synth_stocks(self):
        self.assertEqual(upscale_asset("NCSKTSLA2USD-USDT"), "TSLA")
        self.assertEqual(upscale_asset("NCSKMSTR2USD-USDT"), "MSTR")
        self.assertEqual(upscale_asset("NCSKNVDA2USD-USDT"), "NVDA")

    def test_synth_indices_and_metals(self):
        self.assertEqual(
            upscale_asset("NCSINASDAQ1002USD-USDT"), "NASDAQ100"
        )
        # Upscale lists gold as XAU; silver is XAU's sibling XAG.
        self.assertEqual(upscale_asset("NCCOGOLD2USD-USDT"), "XAU")
        self.assertEqual(upscale_asset("NCCOXAG2USD-USDT"), "XAG")

    def test_synth_with_numeric_prefix(self):
        # BingX prefixes some contracts with digits: 7241NATGAS2USD.
        self.assertEqual(
            upscale_asset("NCCO7241NATGAS2USD-USDT"), "NATGAS"
        )

    def test_forex(self):
        self.assertEqual(upscale_asset("NCFXEUR2USD-USDT"), "EUR")
        self.assertEqual(upscale_asset("NCFXGBP2USD-USDT"), "GBP")

    def test_garbage_rejected(self):
        self.assertIsNone(upscale_asset("BTC-USDC"))
        self.assertIsNone(upscale_asset(""))
        self.assertIsNone(upscale_asset("NCSK"))
        self.assertIsNone(upscale_asset("NCCO2USD-USDT"))


class UpscaleClientTest(unittest.TestCase):
    def _make_client(self, captured, body=None, status=200):
        class FakeResponse:
            def __init__(self, payload, status):
                self._payload = payload
                self.status = status
                self.ok = status < 400

            async def json(self, content_type=None):
                return self._payload

        class FakeCtx:
            def __init__(self, payload, status):
                self._payload = payload
                self._status = status

            async def __aenter__(self):
                return FakeResponse(self._payload, self._status)

            async def __aexit__(self, *args):
                return False

        class FakeSession:
            def request(self, method, url, json=None, headers=None):
                captured.update(
                    method=method, url=url, body=json, headers=headers
                )
                return FakeCtx(body or {}, status)

        return UpscaleClient(FakeSession(), "usk_test_key")

    def test_bearer_header_and_base_url(self):
        captured = {}
        client = self._make_client(captured, body={"ok": 1})
        result = asyncio.run(client.call("GET", "/accounts/with-risk-status"))
        self.assertEqual(result, {"ok": 1})
        self.assertEqual(
            captured["headers"]["Authorization"], "Bearer usk_test_key"
        )
        self.assertTrue(
            captured["url"].startswith(UPSCALE_BASE + "/accounts")
        )

    def test_write_requests_carry_idempotency_key(self):
        captured = {}
        client = self._make_client(captured, body={"id": "o1"})
        order = {"type": "market", "amount": to_fp9(100)}
        asyncio.run(
            client.call("POST", "/orders", order, idempotency_tag="open-1")
        )
        first_key = captured["headers"]["x-idempotency-key"]
        self.assertTrue(first_key)
        # Same logical request -> same key (retry safety).
        asyncio.run(
            client.call("POST", "/orders", order, idempotency_tag="open-1")
        )
        self.assertEqual(captured["headers"]["x-idempotency-key"], first_key)

    def test_error_raises_with_stable_code(self):
        captured = {}
        client = self._make_client(
            captured,
            body={"error": "insufficient_balance", "message": "no funds"},
            status=400,
        )
        with self.assertRaises(UpscaleError) as ctx:
            asyncio.run(client.call("POST", "/orders", {"type": "market"}))
        self.assertEqual(ctx.exception.code, "insufficient_balance")
        self.assertEqual(ctx.exception.status, 400)

    def test_missing_key_fails_before_network(self):
        client = UpscaleClient(None, "")
        with self.assertRaises(UpscaleError):
            asyncio.run(client.call("GET", "/accounts/with-risk-status"))

    def test_pick_trading_account_filters(self):
        captured = {}
        accounts = [
            {"accountId": "a1", "status": "active", "apiTrading": False},
            {"accountId": "a2", "status": "active", "apiTrading": True},
            {"accountId": "a3", "status": "failed", "apiTrading": True},
        ]
        client = self._make_client(captured, body=accounts)
        picked = asyncio.run(client.pick_trading_account())
        self.assertEqual(picked["accountId"], "a2")
        explicit = asyncio.run(client.pick_trading_account("a2"))
        self.assertEqual(explicit["accountId"], "a2")


if __name__ == "__main__":
    unittest.main()
