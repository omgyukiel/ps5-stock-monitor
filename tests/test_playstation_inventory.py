"""Offline validation and episode tests for the PlayStation inventory source."""

import contextlib
import io
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs

import httpx

from stock_monitor.adapters.playstation_inventory import (
    INVENTORY_URL, LISTING, PRODUCT_CODE, PlayStationInventoryAdapter, parse_stock_status,
)
from stock_monitor.adapters.public_page import PageSignal, ProbeStatus
from stock_monitor.cli import main
from stock_monitor.config import PushoverCredentials
from stock_monitor.models import Availability
from stock_monitor.notifications import PushoverClient, PUSHOVER_MESSAGES_URL
from stock_monitor.playstation_inventory_watch import watch_playstation_inventory


def product(status="outOfStock", code=PRODUCT_CODE):
    return {"code": code, "validProductCode": True, "stock": {"stockLevelStatus": status}}


def specimen(status="outOfStock"):
    return {"products": [product(status)], "totalProductCount": 0}


class InventoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_exact_request_and_status_mapping(self):
        for status, availability, signal in (
            ("outOfStock", Availability.OUT_OF_STOCK, PageSignal.UNAVAILABLE_INDICATOR),
            ("inStock", Availability.IN_STOCK, PageSignal.POSSIBLE_RESTOCK),
            ("lowStock", Availability.UNKNOWN, PageSignal.POSSIBLE_RESTOCK),
        ):
            def handler(request):
                self.assertEqual(request.method, "GET")
                self.assertEqual(str(request.url.copy_with(query=None)), INVENTORY_URL)
                self.assertEqual(dict(request.url.params), {"fields": "BASIC", "productCodes": PRODUCT_CODE})
                return httpx.Response(200, json={"products": [product("inStock", "3005837"), product(status)]})
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                result = await PlayStationInventoryAdapter(http).probe()
            self.assertEqual(result.status, ProbeStatus.PARSED)
            self.assertEqual(result.stock_status, status)
            self.assertEqual(result.availability, availability)
            self.assertEqual(result.page_signal, signal)

    def test_schema_rejects_missing_duplicate_wrong_item_and_invalid_status(self):
        for payload in (None, {}, {"products": []}, {"products": [product("inStock", "3005837")]},
                        {"products": [product(), product()]}, {"products": [{**product(), "validProductCode": False}]},
                        {"products": [{**product(), "validProductCode": 1}]},
                        {"products": [None]}, {"products": [{**product(), "stock": {}}]},
                        {**specimen(), "errors": [{"message": "failed"}]},
                        *[specimen(status) for status in (None, "", " ", True, 0, "<html>")]):
            with self.subTest(payload=payload):
                self.assertIsNone(parse_stock_status(payload))

    async def test_failed_transport_and_real_html_remain_unknown(self):
        for response, expected in ((httpx.Response(403), ProbeStatus.HTTP_ERROR),
                                   (httpx.Response(429), ProbeStatus.HTTP_ERROR),
                                   (httpx.Response(302, headers={"Location": "https://example.com"}), ProbeStatus.HTTP_ERROR),
                                   (httpx.Response(200, text="<html>Denied</html>", headers={"Content-Type": "text/html"}), ProbeStatus.NON_JSON),
                                   (httpx.Response(200, content=b"{", headers={"Content-Type": "application/json"}), ProbeStatus.INVALID_JSON),
                                   (httpx.Response(200, json={"products": []}), ProbeStatus.INVALID_INVENTORY)):
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as http:
                result = await PlayStationInventoryAdapter(http).probe()
            self.assertEqual(result.status, expected)
            self.assertEqual(result.availability, Availability.UNKNOWN)
            self.assertEqual(result.page_signal, PageSignal.UNKNOWN)

    async def test_watch_advises_once_until_valid_out_of_stock(self):
        sequence = iter(["outOfStock", "lowStock", "lowStock", "inStock", "outOfStock", "inStock", "inStock"])
        messages = []
        def retailer(_):
            return httpx.Response(200, json=specimen(next(sequence)))
        def push(request):
            self.assertEqual(str(request.url), PUSHOVER_MESSAGES_URL)
            messages.append(parse_qs(request.content.decode()))
            return httpx.Response(200, json={"status": 1})
        async with (httpx.AsyncClient(transport=httpx.MockTransport(retailer)) as http,
                    httpx.AsyncClient(transport=httpx.MockTransport(push)) as push_http):
            with (patch("stock_monitor.listing_watch.asyncio.sleep", new_callable=AsyncMock) as sleep,
                  contextlib.redirect_stdout(io.StringIO())):
                code = await watch_playstation_inventory(
                    PlayStationInventoryAdapter(http), PushoverClient(push_http, PushoverCredentials(
                        app_token="test", user_key="test")), checks=7)
        self.assertEqual(code, 0)
        self.assertEqual(sleep.await_count, 6)
        sleep.assert_awaited_with(60)
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0]["title"], ["PlayStation Direct"])
        self.assertEqual(messages[0]["message"], [f"{LISTING.url}\nStatus updated to: lowStock"])
        self.assertEqual(messages[1]["title"], ["PlayStation Direct"])
        self.assertEqual(messages[1]["message"], [f"{LISTING.url}\nStatus updated to: inStock"])


class CliTests(unittest.TestCase):
    def test_commands_require_permission_and_minimum_interval(self):
        for args in (["probe-playstation-inventory"], ["watch-playstation-inventory"],
                     ["watch-playstation-inventory", "--confirm-permitted-access", "--interval", "59"]):
            with patch("stock_monitor.cli.httpx.AsyncClient") as client, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(args), 2)
            client.assert_not_called()

    def test_probe_is_independent_of_pushover(self):
        http = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=specimen())))
        with (patch("stock_monitor.cli.httpx.AsyncClient", return_value=http),
              patch("stock_monitor.cli.load_pushover_credentials") as credentials,
              contextlib.redirect_stdout(io.StringIO()) as output):
            self.assertEqual(main(["probe-playstation-inventory", "--confirm-permitted-access"]), 0)
        credentials.assert_not_called()
        self.assertIn("Stock status: outOfStock", output.getvalue())
