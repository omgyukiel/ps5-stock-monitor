"""Exercise the real watcher with synthetic HTML and mocked HTTPS services."""

import contextlib
import io
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs

import httpx

from stock_monitor.adapters.playstation import LISTING, PageSignal, PlayStationAdapter, parse_listing
from stock_monitor.cli import main
from stock_monitor.config import PushoverCredentials
from stock_monitor.models import Availability
from stock_monitor.notifications import PushoverClient, PUSHOVER_MESSAGES_URL
from stock_monitor.playstation_watch import ListingEpisode, watch_playstation
from test_playstation import page, product


class PageSignalTests(unittest.TestCase):
    def test_live_reported_negative_wording_and_positive_markup_remain_clues(self):
        for wording in ("Currently unavailable", "We are regularly restocking this item."):
            result = parse_listing(page(extra=f"<p>{wording}</p>"))
            self.assertTrue(result.product_section_matched)
            self.assertEqual(result.page_signal, PageSignal.UNAVAILABLE_INDICATOR)
            self.assertEqual(result.observation.availability, Availability.UNKNOWN)

        positive = parse_listing(page(extra="<button>Add to Cart</button>"))
        self.assertEqual(positive.page_signal, PageSignal.POSSIBLE_RESTOCK)
        self.assertEqual(positive.observation.availability, Availability.UNKNOWN)
        self.assertFalse(positive.observation.fulfillment_verified)

    def test_recommendation_button_does_not_create_positive_signal(self):
        result = parse_listing(page(extra="<h2>Other products</h2><button>Add to Cart</button>"))
        self.assertTrue(result.cart_button_marker)
        self.assertFalse(result.scoped_cart_marker)
        self.assertEqual(result.page_signal, PageSignal.UNKNOWN)

    def test_conflicts_and_hidden_buttons(self):
        result = parse_listing(page(extra="<p>Currently unavailable</p><button>Add to Cart</button>"))
        self.assertEqual(result.page_signal, PageSignal.CONFLICTING)
        result = parse_listing(page(extra='<div style="display: none"><button>Add to Cart</button></div>'))
        self.assertEqual(result.page_signal, PageSignal.UNKNOWN)

    def test_structured_conflicting_stock_cannot_become_alert(self):
        result = parse_listing(page({"@graph": [product(), product("OutOfStock")]}))
        self.assertEqual(result.page_signal, PageSignal.CONFLICTING)


class EpisodeTests(unittest.TestCase):
    def test_unknown_and_conflicting_do_not_reset_episode(self):
        episode = ListingEpisode()
        self.assertFalse(episode.observe(PageSignal.UNAVAILABLE_INDICATOR))
        self.assertTrue(episode.observe(PageSignal.POSSIBLE_RESTOCK))
        self.assertFalse(episode.observe(PageSignal.UNKNOWN))
        self.assertFalse(episode.observe(PageSignal.CONFLICTING))
        self.assertFalse(episode.observe(PageSignal.POSSIBLE_RESTOCK))
        self.assertFalse(episode.observe(PageSignal.UNAVAILABLE_INDICATOR))
        self.assertTrue(episode.observe(PageSignal.POSSIBLE_RESTOCK))


class WatchTests(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, responses, *, push_status=200, priority=False):
        requests = []
        messages = []
        items = iter(responses)

        def retailer(request):
            requests.append(request)
            status, text = next(items)
            return httpx.Response(status, text=text, headers={"Content-Type": "text/html"})

        def push(request):
            self.assertEqual(str(request.url), PUSHOVER_MESSAGES_URL)
            messages.append(parse_qs(request.content.decode()))
            return httpx.Response(push_status, json={"status": 1 if push_status == 200 else 0})

        creds = PushoverCredentials(app_token="test-app", user_key="test-user")
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(retailer)) as http,
            httpx.AsyncClient(transport=httpx.MockTransport(push)) as push_http,
        ):
            with patch("stock_monitor.listing_watch.asyncio.sleep", new_callable=AsyncMock) as sleep:
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    code = await watch_playstation(
                        PlayStationAdapter(http), PushoverClient(push_http, creds),
                        checks=len(responses), high_priority=priority,
                    )
        return code, requests, messages, sleep, output.getvalue()

    async def test_full_candidate_pipeline_and_deduplication(self):
        negative = page(extra="<p>Currently unavailable</p>")
        positive = page(extra="<button>Add to Cart</button>")
        unknown = page()
        code, calls, messages, sleep, output = await self.exercise([
            (200, negative), (200, positive), (200, positive), (200, unknown),
            (200, positive), (200, negative), (200, positive),
        ])
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 7)
        self.assertEqual(len(messages), 2)
        self.assertEqual(sleep.await_count, 6)
        sleep.assert_awaited_with(60)
        self.assertEqual(messages[0]["title"], ["PlayStation Direct"])
        self.assertEqual(messages[0]["message"], [f"{LISTING.url}\nStatus updated to: possible restock"])
        self.assertEqual(messages[0]["priority"], ["0"])
        self.assertIn("accepted by Pushover", output)

    async def test_stops_on_block_and_does_not_notify(self):
        code, calls, messages, sleep, output = await self.exercise([
            (403, "blocked"), (200, page(extra="<button>Add to Cart</button>")),
        ])
        self.assertEqual(code, 1)
        self.assertEqual(len(calls), 1)
        self.assertFalse(messages)
        self.assertEqual(sleep.await_count, 0)
        self.assertIn("Stopped", output)

    async def test_stops_on_delivery_failure_and_high_priority(self):
        code, calls, messages, sleep, output = await self.exercise([
            (200, page(extra="<button>Add to Cart</button>")),
            (200, page(extra="<button>Add to Cart</button>")),
        ], push_status=500, priority=True)
        self.assertEqual(code, 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["priority"], ["1"])
        self.assertEqual(sleep.await_count, 0)

    async def test_unrecognized_section_stops_without_guessing(self):
        wrong_section = page(extra="<p>Other content</p>").replace(
            "<p>This console has a disc drive.</p>", "<h2>Details</h2><p>This console has a disc drive.</p>"
        )
        code, calls, messages, _, output = await self.exercise([(200, wrong_section)])
        self.assertEqual(code, 1)
        self.assertEqual(len(calls), 1)
        self.assertFalse(messages)
        self.assertIn("could not be established", output)


class WatchCliTests(unittest.TestCase):
    def test_ack_and_minimum_interval_required(self):
        for args in (
            ["watch-playstation"], ["watch-playstation", "--acknowledge-site-terms", "--interval", "59"]
        ):
            with patch("stock_monitor.cli.httpx.AsyncClient") as client:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main(args), 2)
                client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
