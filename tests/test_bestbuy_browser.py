"""Offline feasibility diagnostic tests; no browser or live requests needed."""

import contextlib
import io
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from stock_monitor.adapters.bestbuy_browser import LISTING, BestBuyBrowserAdapter, matches_listing
from stock_monitor.signals import ProbeStatus
from stock_monitor.cli import main
from stock_monitor.application import SourcePlan
from stock_monitor.models import Vendor
from test_application import fake_playwright


def fake_page(text="Sold by Best Buy $649.99 Shipping Pickup ZIP code Sold Out", status=200, url=LISTING.url):
    page = MagicMock()
    page.url = url
    page.goto = AsyncMock(return_value=SimpleNamespace(status=status))
    page.title = AsyncMock(return_value="Product listing")
    page.locator.return_value.inner_text = AsyncMock(return_value=text)
    page.get_by_role.return_value.all_inner_texts = AsyncMock(return_value=["Sony PlayStation 5 Slim Console 1TB"])
    page.get_by_role.return_value.count = AsyncMock(return_value=1)
    return page


class BestBuyBrowserTests(unittest.IsolatedAsyncioTestCase):
    def test_matches_only_pinned_sku(self):
        self.assertTrue(matches_listing(LISTING.url))
        self.assertFalse(matches_listing(LISTING.url.replace("6646419", "12700852")))
        self.assertFalse(matches_listing(LISTING.url.replace("www.bestbuy.com", "example.com")))

    async def test_one_navigation_reports_clues_only(self):
        page = fake_page()
        with patch("stock_monitor.adapters.bestbuy_browser.asyncio.sleep", new_callable=AsyncMock):
            result = await BestBuyBrowserAdapter(page).probe()
        self.assertEqual(result.status, ProbeStatus.PARSED)
        self.assertTrue(result.product_heading)
        self.assertTrue(result.first_party_marker)
        self.assertTrue(result.price_marker)
        self.assertTrue(result.shipping_marker)
        self.assertTrue(result.pickup_marker)
        self.assertTrue(result.location_marker)
        self.assertEqual(result.add_to_cart_controls, 1)
        page.goto.assert_awaited_once()
        page.reload.assert_not_called()

    async def test_access_page_and_wrong_sku_stop(self):
        for page in (fake_page(status=403), fake_page(text="Access Denied"),
                     fake_page(url=LISTING.url.replace("6646419", "12700852"))):
            with patch("stock_monitor.adapters.bestbuy_browser.asyncio.sleep", new_callable=AsyncMock):
                result = await BestBuyBrowserAdapter(page).probe()
            self.assertNotEqual(result.status, ProbeStatus.PARSED)
            page.goto.assert_awaited_once()
            page.reload.assert_not_called()

    async def test_first_party_throttling_stops(self):
        page = fake_page()
        adapter = BestBuyBrowserAdapter(page)
        async def navigate(*args, **kwargs):
            adapter._access.observe_response(SimpleNamespace(url="https://www.bestbuy.com/api", status=429,
                                                      request=SimpleNamespace(resource_type="fetch")))
            return SimpleNamespace(status=200)
        page.goto.side_effect = navigate
        result = await adapter.probe()
        self.assertEqual(result.status, ProbeStatus.HTTP_ERROR)
        self.assertEqual(result.blocked_response_statuses, (429,))
        page.locator.assert_not_called()


class CliTests(unittest.TestCase):
    def test_page_probe_preflight(self):
        with (fake_playwright(), patch("stock_monitor.cli.run_source", new_callable=AsyncMock, return_value=0) as run,
              contextlib.redirect_stdout(io.StringIO())):
            self.assertEqual(main(["probe-bestbuy-browser"]), 0)
        run.assert_awaited_once_with(SourcePlan(Vendor.BESTBUY, 60, page_only=True), hold_open=False)
