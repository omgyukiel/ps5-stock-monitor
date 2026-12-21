"""Synthetic Costco purchase-section and end-to-end advisory tests."""

import contextlib
import io
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs

import httpx

from stock_monitor.adapters.costco import (
    LISTING, PRODUCT_NAME, USER_AGENT, CostcoAdapter, DeliveryClue,
    LocationMatch, PageSignal, ProbeStatus, parse_listing,
)
from stock_monitor.cli import main
from stock_monitor.config import PushoverCredentials
from stock_monitor.costco_watch import watch_costco
from stock_monitor.models import Availability
from stock_monitor.notifications import PushoverClient

ZIPS = ("00001", "00002", "00003")


def page(section="", *, title=PRODUCT_NAME, item="1792105", after=""):
    return f"""<html><head><title>Inventory fixture</title></head><body><main>
    <h1>{title}</h1><div>Item {item}</div><h2>How To Get It</h2>
    {section}<h2>Product Details</h2>{after}</main></body></html>"""


def shipping(status="Available", zip_code="00001"):
    return f"<button>{zip_code}</button><span>{status}</span><h3>Delivery</h3><button>Add</button>"


class CostcoParsingTests(unittest.TestCase):
    def test_exact_bundle_and_configured_delivery_clue(self):
        result = parse_listing(page(shipping()), ZIPS)
        self.assertEqual(result.status, ProbeStatus.PARSED)
        self.assertTrue(result.product_section_matched)
        self.assertEqual(result.delivery_clue, DeliveryClue.AVAILABLE)
        self.assertEqual(result.location_match, LocationMatch.CONFIGURED)
        self.assertEqual(result.page_signal, PageSignal.POSSIBLE_RESTOCK)
        self.assertEqual(result.observation.availability, Availability.UNKNOWN)
        self.assertFalse(result.observation.fulfillment_verified)
        self.assertNotIn("00001", repr(result))

    def test_other_region_never_claims_local_shipping(self):
        result = parse_listing(page(shipping(zip_code="00004")), ZIPS)
        self.assertEqual(result.location_match, LocationMatch.OTHER)
        self.assertEqual(result.page_signal, PageSignal.POSSIBLE_RESTOCK)
        self.assertFalse(result.observation.fulfillment_verified)

    def test_warehouse_availability_does_not_indicate_shipping(self):
        for status in ("In Stock", "Unavailable"):
            result = parse_listing(page(
                f"<button>Change My Warehouse</button><span>{status}</span><button>Add to Cart</button>"
            ), ZIPS)
            self.assertTrue(result.warehouse_status_seen)
            self.assertEqual(result.page_signal, PageSignal.UNKNOWN)
            self.assertEqual(result.delivery_clue, DeliveryClue.UNKNOWN)

    def test_unavailable_delivery_does_not_get_overridden_by_warehouse(self):
        result = parse_listing(page(shipping("Out of Stock") +
                                    "<button>Change My Warehouse</button><span>In Stock</span>"), ZIPS)
        self.assertEqual(result.delivery_clue, DeliveryClue.UNAVAILABLE)
        self.assertEqual(result.page_signal, PageSignal.UNAVAILABLE_INDICATOR)

    def test_bare_unavailable_is_not_confirmed_out_of_stock(self):
        result = parse_listing(page(shipping("Unavailable")), ZIPS)
        self.assertEqual(result.delivery_clue, DeliveryClue.UNKNOWN)
        self.assertEqual(result.page_signal, PageSignal.UNKNOWN)

    def test_shipping_lookup_error_is_unknown_even_with_stale_tiles(self):
        banner = "<div>Sorry, we are unable to determine shipping availability. Please try again later or change your delivery ZIP code.</div>"
        for status in ("Unavailable", "Out of Stock", "Available"):
            with self.subTest(status=status):
                result = parse_listing(page(banner + shipping(status) +
                                            "<div>In-Warehouse Out of Stock</div>"), ZIPS)
                self.assertEqual(result.location_match, LocationMatch.CONFIGURED)
                self.assertTrue(result.delivery_lookup_error_seen)
                self.assertEqual(result.delivery_clue, DeliveryClue.UNKNOWN)
                self.assertEqual(result.page_signal, PageSignal.UNKNOWN)
        healthy = parse_listing(page(shipping("Out of Stock"), after=banner), ZIPS)
        self.assertFalse(healthy.delivery_lookup_error_seen)
        self.assertEqual(healthy.page_signal, PageSignal.UNAVAILABLE_INDICATOR)

    def test_conflicting_status_and_multiple_zips_are_not_positive(self):
        mixed = parse_listing(page(shipping() + shipping("Unavailable")), ZIPS)
        self.assertEqual(mixed.page_signal, PageSignal.CONFLICTING)
        multiple = parse_listing(page(shipping() + shipping(zip_code="00002")), ZIPS)
        self.assertEqual(multiple.page_signal, PageSignal.UNKNOWN)

    def test_unscoped_and_hidden_shipping_not_a_signal(self):
        for markup in (
            page(after=shipping()),
            page(f'<div hidden>{shipping()}</div>'),
            page(f'<div style="display: none">{shipping()}</div>'),
            page("<button>00001</button><button>Change My Warehouse</button><span>In Stock</span>Delivery"),
        ):
            with self.subTest(markup=markup):
                self.assertEqual(parse_listing(markup, ZIPS).page_signal, PageSignal.UNKNOWN)

    def test_screenshot_style_zip_plus_four_and_separate_tiles(self):
        markup = page("""
          <a href="#zip">00001-1234</a><span>Out of Stock</span>
          <a href="#warehouse">Example warehouse</a><span>In Stock</span>
          <div><strong>Delivery</strong><span>Out of Stock</span></div>
          <div><strong>In-Warehouse</strong><span>In Stock</span></div>
          <div><strong>Same-Day Delivery</strong><span>In Stock</span></div>
          <div>Item out of stock for delivery at 00001-1234.</div>
          <button>Change ZIP Code</button>
        """)
        result = parse_listing(markup, ZIPS)
        self.assertEqual(result.location_match, LocationMatch.CONFIGURED)
        self.assertEqual(result.delivery_clue, DeliveryClue.UNAVAILABLE)
        self.assertEqual(result.page_signal, PageSignal.UNAVAILABLE_INDICATOR)
        self.assertTrue(result.delivery_zip_control_seen)
        self.assertTrue(result.delivery_tile_status_seen)
        self.assertTrue(result.delivery_unavailable_banner_seen)
        self.assertNotIn("00001", repr(result))
        self.assertNotIn("1234", repr(result))

    def test_standard_delivery_tile_without_displayed_zip_is_only_advisory(self):
        result = parse_listing(page(
            "<div>Delivery<span>In Stock</span></div>"
            "<div>In-Warehouse<span>Out of Stock</span></div>"
            "<div>Same-Day Delivery<span>Out of Stock</span></div>"
        ), ZIPS)
        self.assertEqual(result.page_signal, PageSignal.POSSIBLE_RESTOCK)
        self.assertEqual(result.location_match, LocationMatch.UNKNOWN)
        self.assertFalse(result.observation.fulfillment_verified)

    def test_same_day_tile_without_standard_delivery_never_notifies(self):
        for wording in ("Same-Day Delivery", "Same Day Delivery", "Sameday Delivery"):
            result = parse_listing(page(
                f"<a>00001-1234</a><span>In Stock</span><div>{wording}</div><span>In Stock</span>"
            ), ZIPS)
            self.assertEqual(result.page_signal, PageSignal.UNKNOWN)
            self.assertFalse(result.delivery_tile_status_seen)
            self.assertFalse(result.delivery_context_seen)

    def test_delivery_tile_and_banner_conflict_is_not_positive(self):
        result = parse_listing(page(
            "<div>Delivery<span>In Stock</span></div>"
            "<div>Item out of stock for delivery at 00001-1234.</div>"
        ), ZIPS)
        self.assertEqual(result.page_signal, PageSignal.CONFLICTING)

    def test_screenshot_banner_can_match_zip_without_control(self):
        result = parse_listing(page(
            "<div>Item out of stock for delivery at 00002-9876.</div>"
        ), ZIPS)
        self.assertEqual(result.location_match, LocationMatch.CONFIGURED)
        self.assertEqual(result.page_signal, PageSignal.UNAVAILABLE_INDICATOR)
        self.assertTrue(result.delivery_unavailable_banner_seen)
        self.assertFalse(result.delivery_zip_control_seen)

    def test_wrong_identity_rejected(self):
        for markup in (
            page(shipping(), item="1792106"),
            page(shipping(), title="Sony PlayStation Digital Console"),
        ):
            self.assertEqual(parse_listing(markup, ZIPS).status, ProbeStatus.UNRECOGNIZED_PRODUCT)


class CostcoTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_get_does_not_send_configured_zip(self):
        seen = []
        def handle(request):
            seen.append(request)
            return httpx.Response(200, text=page(shipping()), headers={"Content-Type": "text/html"})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            result = await CostcoAdapter(http, ZIPS).probe()
        self.assertEqual(len(seen), 1)
        self.assertEqual(str(seen[0].url), LISTING.url)
        self.assertEqual(seen[0].method, "GET")
        self.assertEqual(seen[0].headers["User-Agent"], USER_AGENT)
        self.assertNotIn("authorization", seen[0].headers)
        self.assertNotIn("cookie", seen[0].headers)
        self.assertNotIn("00001", str(seen[0].headers))
        self.assertEqual(result.location_match, LocationMatch.CONFIGURED)

    async def test_block_does_not_retry(self):
        seen = []
        def handle(request):
            seen.append(request)
            return httpx.Response(403)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            result = await CostcoAdapter(http, ZIPS).probe()
        self.assertEqual(len(seen), 1)
        self.assertEqual(result.status, ProbeStatus.HTTP_ERROR)
        self.assertEqual(result.page_signal, PageSignal.UNKNOWN)


class CostcoWatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_delivery_only_notifications_and_deduplication(self):
        negative = page(shipping("Out of Stock"))
        positive = page(shipping())
        warehouse = page("<button>Change My Warehouse</button><span>In Stock</span>")
        bodies = iter([negative, warehouse, positive, positive, warehouse, negative, positive])
        messages = []

        def retailer(request):
            return httpx.Response(200, text=next(bodies), headers={"Content-Type": "text/html"})

        def push(request):
            messages.append(parse_qs(request.content.decode()))
            return httpx.Response(200, json={"status": 1})

        creds = PushoverCredentials(app_token="test-app", user_key="test-user")
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(retailer)) as http,
            httpx.AsyncClient(transport=httpx.MockTransport(push)) as push_http,
        ):
            with patch("stock_monitor.listing_watch.asyncio.sleep", new_callable=AsyncMock):
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    code = await watch_costco(
                        CostcoAdapter(http, ZIPS), PushoverClient(push_http, creds), checks=7,
                    )
        self.assertEqual(code, 0)
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0]["title"], ["Costco"])
        self.assertTrue(messages[0]["message"][0].startswith(f"{LISTING.url}\nStatus updated to: possible restock\n"))
        self.assertNotIn("00001", str(messages))
        self.assertNotIn("00001", output.getvalue())
        self.assertEqual(messages[0]["url"], [LISTING.url])


class CostcoCommandTests(unittest.TestCase):
    def test_no_implicit_network_and_min_interval(self):
        for command in (
            ["probe-costco"], ["watch-costco"],
            ["watch-costco", "--acknowledge-site-terms", "--interval", "1"],
        ):
            with patch("stock_monitor.cli.httpx.AsyncClient") as client:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main(command), 2)
                client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
