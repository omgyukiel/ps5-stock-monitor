"""Offline tests only: never contact retailers or load the real local config."""

import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import httpx

from scripts.probe_bestbuy import BASE_URL, SKU, MODEL, probe, load_settings, summarize_product


PRODUCT = {
    "sku": SKU, "modelNumber": MODEL, "active": True, "preowned": False,
    "salePrice": 649.99, "onlineAvailability": True, "inStorePickup": True,
}
ZIPS = ["00001", "00002", "00003"]
KEY = "synthetic-test-token"
RADIUS = Decimal("25")
CEILING = Decimal("749.99")


class ProbeTests(unittest.IsolatedAsyncioTestCase):
    async def run_probe(self, handler):
        async with httpx.AsyncClient(
            base_url=BASE_URL, transport=httpx.MockTransport(handler),
            follow_redirects=False,
        ) as client:
            return await probe(client, KEY, ZIPS, RADIUS, CEILING)

    async def test_requests_filter_and_deduplicate_without_leaking_inputs(self):
        calls = []

        def handler(request):
            calls.append(request)
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.params["apiKey"], KEY)
            if request.url.path.endswith(f"/{SKU}.json"):
                self.assertIn("onlineAvailability", request.url.params["show"])
                return httpx.Response(200, json=PRODUCT)
            postal = request.url.params["postalCode"]
            self.assertIn(postal, ZIPS)
            rows = [
                {"storeID": "1000", "distance": 25},
                {"storeID": "1001", "distance": 25.01},
            ]
            if postal == ZIPS[1]:
                rows.append({"storeID": "1002", "distance": 2})
            return httpx.Response(200, json={"ispuEligible": True, "stores": rows})

        report = await self.run_probe(handler)
        self.assertEqual(len(calls), 4)
        self.assertTrue(report["all_requests_completed"])
        self.assertTrue(report["product"]["price_within_ceiling"])
        self.assertIsNone(report["product"]["first_party_verified"])
        self.assertIsNone(report["product"]["zip_specific_shipping_verified"])
        self.assertEqual(report["observed_unique_stores_within_radius"], 2)
        rendered = json.dumps(report)
        for value in [KEY, *ZIPS, '"1000"', '"1001"', '"1002"']:
            self.assertNotIn(value, rendered)

    async def test_blocked_response_stops_without_retry(self):
        for status in (401, 403, 429, 503):
            with self.subTest(status=status):
                calls = []

                def handler(request):
                    calls.append(request)
                    return httpx.Response(status, text=KEY, headers={"retry-after": "120"})

                report = await self.run_probe(handler)
                self.assertFalse(report["all_requests_completed"])
                self.assertEqual(report["product"]["http_status"], status)
                self.assertNotIn(KEY, json.dumps(report))
                self.assertEqual(len(calls), 1)

    async def test_network_failure_does_not_print_credential(self):
        def handler(request):
            raise httpx.ConnectTimeout(f"secret in exception: {KEY}", request=request)

        report = await self.run_probe(handler)
        self.assertEqual(report["product"]["error"], "ConnectTimeout")
        self.assertNotIn(KEY, json.dumps(report))
        self.assertFalse(report["all_requests_completed"])

    async def test_html_success_is_not_stock_observation(self):
        report = await self.run_probe(
            lambda request: httpx.Response(200, html="<html>Challenge</html>")
        )
        self.assertEqual(report["product"]["error"], "unexpected_content_type")
        self.assertFalse(report["all_requests_completed"])

    async def test_malformed_json_and_redirects_are_unknown(self):
        responses = [
            (httpx.Response(200, content=b"{", headers={"content-type": "application/json"}), "invalid_json"),
            (httpx.Response(200, json=[]), "unexpected_json_shape"),
            (httpx.Response(302, headers={"location": "https://example.invalid/"}), "http_failure"),
        ]
        for response, expected in responses:
            with self.subTest(expected=expected):
                report = await self.run_probe(lambda request: response)
                self.assertEqual(report["product"]["error"], expected)
                self.assertFalse(report["all_requests_completed"])

    async def test_wrong_model_stops_before_store_queries(self):
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(200, json={**PRODUCT, "modelNumber": "incorrect"})

        report = await self.run_probe(handler)
        self.assertEqual(len(calls), 1)
        self.assertEqual(report["product"]["error"], "product_identity_unverified")

    async def test_missing_distance_does_not_create_stock_candidate(self):
        def handler(request):
            if request.url.path.endswith(f"/{SKU}.json"):
                return httpx.Response(200, json=PRODUCT)
            return httpx.Response(200, json={"ispuEligible": True, "stores": [{"storeID": "1"}]})

        report = await self.run_probe(handler)
        self.assertFalse(report["all_requests_completed"])
        self.assertEqual(report["pickup"][0]["error"], "store_response_incomplete")
        self.assertEqual(report["pickup"][0]["observed_stores_within_radius"], 0)
        self.assertIsNone(report["observed_unique_stores_within_radius"])

    def test_price_policy_and_unknown_booleans(self):
        self.assertTrue(summarize_product({**PRODUCT, "salePrice": 749.99}, CEILING)["price_within_ceiling"])
        self.assertFalse(summarize_product({**PRODUCT, "salePrice": 750}, CEILING)["price_within_ceiling"])
        self.assertIsNone(summarize_product(PRODUCT, None)["price_within_ceiling"])
        malformed = summarize_product({**PRODUCT, "onlineAvailability": "true", "salePrice": True}, CEILING)
        self.assertIsNone(malformed["online_available"])
        self.assertIsNone(malformed["price_within_ceiling"])

    def test_config_reads_private_file_and_supports_unset_msrp(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "local.yaml"
            path.write_text(
                'locations:\n  zip_codes: ["00001", "00001"]\n  pickup_radius_miles: 25\n'
                'price_policy:\n  currency: USD\n  standalone_msrp: null\n  max_markup: 100\n',
                encoding="utf-8",
            )
            self.assertEqual(load_settings(path), (["00001"], RADIUS, None))


if __name__ == "__main__":
    unittest.main()
