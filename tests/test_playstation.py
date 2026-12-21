"""Synthetic HTML and HTTPX transport tests; no real retailer requests."""

import contextlib
import io
import json
import unittest
from unittest.mock import patch

import httpx

from stock_monitor.adapters.playstation import (
    LISTING, USER_AGENT, PlayStationAdapter, ProbeStatus, parse_listing,
)
from stock_monitor.cli import main
from stock_monitor.config import MonitorConfig
from stock_monitor.models import Availability, Fulfillment
from stock_monitor.policy import AlertDecision, evaluate_alert
from test_domain import config_data


def product(availability="InStock", **offer_fields):
    return {
        "@context": "https://schema.org", "@type": "Product",
        "name": "PlayStation®5 Console - 1 TB", "url": LISTING.url,
        "offers": {
            "@type": "Offer", "availability": f"https://schema.org/{availability}",
            "itemCondition": "https://schema.org/NewCondition", **offer_fields,
        },
    }


def page(doc=None, extra="", heading="PlayStation®5 Console - 1 TB"):
    # Invented markup, not copied from the retailer.
    structured = "" if doc is None else (
        '<script type="application/ld+json">' + json.dumps(doc) + "</script>"
    )
    return f"""<html><head>{structured}</head><body>
        <main><h1>{heading}</h1><p>This console has a disc drive.</p>{extra}</main>
        </body></html>"""


class ParsingTests(unittest.TestCase):
    def test_structured_matching_offer_is_only_online_evidence(self):
        result = parse_listing(page(product(), "<button>Add to Cart</button>"))
        self.assertEqual(result.status, ProbeStatus.PARSED)
        self.assertEqual(result.observation.availability, Availability.IN_STOCK)
        self.assertEqual(result.observation.key.fulfillment, Fulfillment.ONLINE_UNSPECIFIED)
        self.assertFalse(result.observation.fulfillment_verified)
        self.assertTrue(result.cart_button_marker)
        self.assertEqual(
            evaluate_alert(result.observation, MonitorConfig.model_validate(config_data())),
            AlertDecision.FULFILLMENT_UNVERIFIED,
        )

    def test_structured_negative_with_restock_wording(self):
        result = parse_listing(page(product("OutOfStock"), "<p>We are regularly restocking this item.</p>"))
        self.assertEqual(result.observation.availability, Availability.OUT_OF_STOCK)
        self.assertTrue(result.restock_marker)

    def test_only_text_or_button_is_unknown(self):
        for extra in ("<button>Add to Cart</button>", "<p>We are regularly restocking this item.</p>"):
            result = parse_listing(page(extra=extra))
            self.assertEqual(result.observation.availability, Availability.UNKNOWN)

    def test_conflicting_and_unrecognized_signals_are_unknown(self):
        cases = [
            page(product(), "<p>We are regularly restocking this item.</p>"),
            page(product("OutOfStock"), "<button>Add to Cart</button>"),
            page({"@graph": [product(), product("OutOfStock")]}),
            page(product("PreOrder")),
            page(product(url="https://example.test/other")),
            page(product(itemCondition="https://schema.org/UsedCondition")),
            page(product(), heading="Refurbished PlayStation5"),
            page(product()).replace("This console has a disc drive.", "Digital console"),
        ]
        for html in cases:
            with self.subTest(html=html):
                self.assertEqual(parse_listing(html).observation.availability, Availability.UNKNOWN)

    def test_hidden_and_disabled_markup_is_not_an_active_button(self):
        result = parse_listing(page(product("OutOfStock"), """
          <div hidden><button>Add to Cart</button></div>
          <button disabled>Add to Cart</button>
          <script>const button = "Add to Cart";</script>
        """))
        self.assertFalse(result.cart_button_marker)
        self.assertEqual(result.observation.availability, Availability.OUT_OF_STOCK)

    def test_invalid_json_does_not_crash(self):
        html = page(extra='<script type="application/ld+json">{oops</script>')
        self.assertEqual(parse_listing(html).observation.availability, Availability.UNKNOWN)


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_single_pinned_get_without_credentials(self):
        seen = []
        def handle(request):
            seen.append(request)
            return httpx.Response(200, text=page(product()), headers={"Content-Type": "text/html; charset=utf-8"})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            result = await PlayStationAdapter(client).probe()
        self.assertEqual(len(seen), 1)
        self.assertEqual(str(seen[0].url), LISTING.url)
        self.assertEqual(seen[0].method, "GET")
        self.assertEqual(seen[0].headers["User-Agent"], USER_AGENT)
        self.assertNotIn("authorization", seen[0].headers)
        self.assertEqual(result.observation.availability, Availability.IN_STOCK)

    async def test_blocks_redirects_throttle_and_errors_are_not_stock(self):
        for status in (302, 401, 403, 429, 503):
            with self.subTest(status=status):
                seen = []
                def handle(request):
                    seen.append(request)
                    return httpx.Response(status, headers={"Location": "https://example.test/redirect"})
                async with httpx.AsyncClient(
                    transport=httpx.MockTransport(handle), follow_redirects=True
                ) as client:
                    result = await PlayStationAdapter(client).probe()
                self.assertEqual(len(seen), 1)
                self.assertEqual(result.http_status, status)
                self.assertEqual(result.status, ProbeStatus.HTTP_ERROR)
                self.assertEqual(result.observation.availability, Availability.UNKNOWN)

    async def test_non_html_and_size_bound(self):
        for content_type, expected in (
            ("application/json", ProbeStatus.NON_HTML),
            ("text/html", ProbeStatus.RESPONSE_TOO_LARGE),
        ):
            with self.subTest(content_type=content_type):
                async with httpx.AsyncClient(
                    transport=httpx.MockTransport(lambda request: httpx.Response(
                        200, content=b"x" * 20, headers={"Content-Type": content_type}
                    ))
                ) as client:
                    with patch("stock_monitor.adapters.playstation.MAX_HTML_BYTES", 10):
                        result = await PlayStationAdapter(client).probe()
                self.assertEqual(result.status, expected)
                self.assertEqual(result.observation.availability, Availability.UNKNOWN)

    async def test_transport_failure_is_unknown(self):
        def handle(request):
            raise httpx.ConnectError("synthetic failure", request=request)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            result = await PlayStationAdapter(client).probe()
        self.assertEqual(result.status, ProbeStatus.REQUEST_FAILED)
        self.assertEqual(result.observation.availability, Availability.UNKNOWN)


class CommandTests(unittest.TestCase):
    def test_requires_explicit_acknowledgment_before_network(self):
        with patch("stock_monitor.cli.httpx.AsyncClient") as client:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["probe-playstation"]), 2)
            client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
