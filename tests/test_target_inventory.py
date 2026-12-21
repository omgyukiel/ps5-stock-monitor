"""Offline Target query, identity, region scheduling and notification tests."""

import contextlib
import io
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs

import httpx

from stock_monitor.signals import ProbeStatus
from stock_monitor.adapters.target_inventory import INVENTORY_URL, LISTING, TargetInventoryAdapter, parse_location_count
from stock_monitor.cli import main
from stock_monitor.config import MonitorConfig, PushoverCredentials
from stock_monitor.models import Availability
from stock_monitor.notifications import PushoverClient, PUSHOVER_MESSAGES_URL
from stock_monitor.target_inventory_watch import watch_target_inventory


def specimen(count=0, tcin="90188801"):
    return {"data": {"fulfillment_fiats": {"product_id": tcin, "product": {"tcin": tcin},
        "locations": [{"location_id": str(i), "order_pickup": {"availability_status": "UNAVAILABLE"}}
                      for i in range(count)]}}}


class TargetTests(unittest.IsolatedAsyncioTestCase):
    async def test_query_and_location_count(self):
        for count, availability in ((0, Availability.OUT_OF_STOCK), (3, Availability.IN_STOCK), (20, Availability.IN_STOCK)):
            def handler(request):
                self.assertEqual(str(request.url.copy_with(query=None)), INVENTORY_URL)
                self.assertEqual(dict(request.url.params), {"key": "test-key", "tcin": "90188801",
                    "nearby": "00001", "radius": "50", "limit": "20", "include_only_available_stores": "true",
                    "requested_quantity": "1", "visitor_id": "test-visitor", "channel": "WEB", "page": "/p/A-90188801"})
                return httpx.Response(200, json=specimen(count))
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                result = await TargetInventoryAdapter(http, "test-key", "test-visitor").probe("00001")
            self.assertEqual(result.status, ProbeStatus.PARSED)
            self.assertEqual(result.availability, availability)
            self.assertEqual(result.location_count, count)

    def test_invalid_payload_never_becomes_zero_or_positive(self):
        for payload in (None, {}, specimen(3, "77464001"), specimen(21), {**specimen(), "errors": ["error"]}):
            self.assertIsNone(parse_location_count(payload))
        for locations in (None, {}, [None], [{}], [{"location_id": "1"}, {"location_id": "1"}]):
            payload = specimen()
            payload["data"]["fulfillment_fiats"]["locations"] = locations
            self.assertIsNone(parse_location_count(payload))

    async def test_round_robin_and_independent_episodes(self):
        sequence = iter([2, 0, 3, 1, 0, 1, 1, 0])
        zips, messages = [], []
        def retailer(request):
            zips.append(request.url.params["nearby"])
            return httpx.Response(200, json=specimen(next(sequence)))
        def push(request):
            self.assertEqual(str(request.url), PUSHOVER_MESSAGES_URL)
            messages.append(parse_qs(request.content.decode()))
            return httpx.Response(200, json={"status": 1})
        async with (httpx.AsyncClient(transport=httpx.MockTransport(retailer)) as http,
                    httpx.AsyncClient(transport=httpx.MockTransport(push)) as push_http):
            with (patch("stock_monitor.listing_watch.asyncio.sleep", new_callable=AsyncMock) as sleep,
                  contextlib.redirect_stdout(io.StringIO())):
                code = await watch_target_inventory(TargetInventoryAdapter(http, "key", "visitor"),
                    PushoverClient(push_http, PushoverCredentials(app_token="test", user_key="test")),
                    search_zips=("00001", "00002"), checks=8)
        self.assertEqual(code, 0)
        self.assertEqual(zips, ["00001", "00002"] * 4)
        self.assertEqual(sleep.await_count, 7)
        sleep.assert_awaited_with(30)
        self.assertEqual(len(messages), 3)
        self.assertEqual(messages[0]["title"], ["Target | 00001"])
        self.assertEqual(messages[0]["message"], [f"{LISTING.url}\nStatus updated to: in_stock\nAvailable locations: 2"])
        self.assertEqual(messages[1]["title"], ["Target | 00002"])
        self.assertEqual(messages[2]["title"], ["Target | 00001"])

    async def test_access_failure_stops_all_regions(self):
        for response in (httpx.Response(403), httpx.Response(429), httpx.Response(200, json=specimen(3, "77464001"))):
            calls = []
            def retailer(request):
                calls.append(request)
                return response
            async with httpx.AsyncClient(transport=httpx.MockTransport(retailer)) as http:
                with (patch("stock_monitor.listing_watch.asyncio.sleep", new_callable=AsyncMock) as sleep,
                      contextlib.redirect_stdout(io.StringIO())):
                    notifier = AsyncMock()
                    code = await watch_target_inventory(TargetInventoryAdapter(http, "key", "visitor"),
                        notifier, search_zips=("00001", "00002"), checks=2)
            self.assertEqual(code, 1)
            self.assertEqual(len(calls), 1)
            notifier.send.assert_not_awaited()
            sleep.assert_not_awaited()


class CliTests(unittest.TestCase):
    def test_permission_and_interval_gate_before_network(self):
        for args in (["probe-target-inventory"], ["watch-target-inventory"],
                     ["watch-target-inventory", "--confirm-permitted-access", "--interval", "29"]):
            with patch("stock_monitor.cli.httpx.AsyncClient") as client, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(args), 2)
            client.assert_not_called()

    def test_probe_both_zips_without_pushover(self):
        calls = []
        def retailer(request):
            calls.append(request.url.params["nearby"])
            return httpx.Response(200, json=specimen())
        http = httpx.AsyncClient(transport=httpx.MockTransport(retailer))
        with (patch("stock_monitor.cli.httpx.AsyncClient", return_value=http),
              patch("stock_monitor.cli.load_config", return_value=MonitorConfig.model_validate({
                  "retailers": {"target": {"zip_codes": ["00001", "00002"]}}})),
              patch("stock_monitor.cli.load_env", return_value={"TARGET_INVENTORY_KEY": "key", "TARGET_INVENTORY_VISITOR_ID": "visitor"}),
              patch("stock_monitor.cli.load_pushover_credentials") as credentials,
              patch("stock_monitor.application.asyncio.sleep", new_callable=AsyncMock) as sleep,
              contextlib.redirect_stdout(io.StringIO())):
            self.assertEqual(main(["probe", "--vendor", "target", "--config", "private.yaml", "--confirm-permitted-access", "--interval", "30"]), 0)
        self.assertEqual(calls, ["00001", "00002"])
        credentials.assert_not_called()
        sleep.assert_awaited_once_with(30)
