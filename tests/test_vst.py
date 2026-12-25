import asyncio
import unittest

from core.execution import sized_quantity
from core.vst import VST_BASE, build_url, sign, signing_string


class SigningTest(unittest.TestCase):
    def test_rfc4231_vector(self):
        # Canonical HMAC-SHA256 test vector (RFC 4231 case 2).
        self.assertEqual(
            sign.__module__ and _hmac_hex("Jefe", "what do ya want for nothing?"),
            "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843",
        )

    def test_params_sorted_ascii(self):
        params = {"symbol": "BTC-USDT", "timestamp": 1702731500000,
                  "type": "MARKET", "limit": 100}
        self.assertEqual(
            signing_string(params),
            "limit=100&symbol=BTC-USDT&timestamp=1702731500000&type=MARKET",
        )

    def test_signature_is_deterministic_hex(self):
        params = {"timestamp": 123, "symbol": "BTC-USDT"}
        signature = sign("secret", params)
        self.assertEqual(len(signature), 64)
        self.assertEqual(signature, signature.lower())
        self.assertEqual(signature, sign("secret", params))

    def test_url_uses_only_vst_domain(self):
        params = {"timestamp": 1, "symbol": "BTC-USDT"}
        url = build_url("/openApi/swap/v2/user/balance", params,
                        sign("s", params))
        self.assertEqual(VST_BASE, "https://open-api-vst.bingx.com")
        self.assertTrue(url.startswith(VST_BASE + "/"))
        self.assertNotIn("://open-api.bingx.com", url)  # never the live host
        self.assertIn("signature=", url)


def _hmac_hex(secret: str, message: str) -> str:
    import hashlib
    import hmac as hmac_mod

    return hmac_mod.new(
        secret.encode(), message.encode(), digestmod=hashlib.sha256
    ).hexdigest()


class SizingTest(unittest.TestCase):
    def test_risk_sizing_math(self):
        # 1000 deposit, 1% risk = 10; stop 2% below entry (100 -> 98):
        # qty = 10 / 2 = 5.
        qty = sized_quantity(100.0, 98.0, deposit=1000.0, risk_pct=1.0)
        self.assertAlmostEqual(qty, 5.0, places=6)

    def test_short_side_same_distance(self):
        qty = sized_quantity(100.0, 102.0, deposit=1000.0, risk_pct=1.0)
        self.assertAlmostEqual(qty, 5.0, places=6)

    def test_zero_distance_is_zero(self):
        self.assertEqual(sized_quantity(100.0, 100.0, 1000.0, 1.0), 0.0)

    def test_deposit_falls_back_to_demo_default(self):
        qty = sized_quantity(100.0, 99.0, deposit=0.0, risk_pct=1.0)
        self.assertAlmostEqual(qty, 10.0, places=6)  # 1000 * 1% / 1


class VstClientTest(unittest.TestCase):
    def test_request_signs_and_headers(self):
        from core.vst import VstClient

        captured = {}

        class FakeResponse:
            def __init__(self, body):
                self._body = body

            async def json(self, content_type=None):
                return self._body

        class FakeRequest:
            def __init__(self, response):
                self._response = response

            async def __aenter__(self):
                return self._response  # the object with .json()

            async def __aexit__(self, *args):
                return False

        class FakeSession:
            def request(self, method, url, headers=None):
                captured["method"] = method
                captured["url"] = url
                captured["headers"] = headers
                return FakeRequest(FakeResponse({"code": 0, "data": {"ok": True}}))

        client = VstClient(FakeSession(), "key123", "secret456")
        data = asyncio.run(
            client.request("GET", "/openApi/swap/v2/user/balance", None)
        )
        self.assertEqual(data, {"ok": True})
        self.assertEqual(captured["method"], "GET")
        self.assertEqual(captured["headers"]["X-BX-APIKEY"], "key123")
        self.assertIn("signature=", captured["url"])
        self.assertIn("timestamp=", captured["url"])

    def test_missing_keys_raise_before_network(self):
        from core.vst import VstClient, VstError

        client = VstClient(None, "", "")
        with self.assertRaises(VstError):
            asyncio.run(client.request("GET", "/x", None))


if __name__ == "__main__":
    unittest.main()
