"""Browser adapter tests use fake rendered pages; no browser install or network required."""

import contextlib
import io
import re
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from stock_monitor.adapters.costco_browser import CostcoBrowserAdapter, ZipSelection, is_listing_url, ready, retry_after_seconds
from stock_monitor.adapters.costco import LISTING, DeliveryClue, LocationMatch, ProbeStatus
from stock_monitor.cli import main
from test_costco import page, shipping

ZIP = "00001"


class FakePage:
    def __init__(self, html, *, status=200, url=LISTING.url, title="Costco"):
        self.url = url
        self.goto = AsyncMock(return_value=SimpleNamespace(status=status))
        self.reload = AsyncMock(return_value=SimpleNamespace(status=status))
        self.content = AsyncMock(return_value=html)
        self.title = AsyncMock(return_value=title)
        self.on = MagicMock()


class BrowserAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_initial_only_reports_first_throttle_without_zip_actions_or_reload(self):
        fake = FakePage(page(shipping("Out of Stock")))
        adapter = CostcoBrowserAdapter(fake, ZIP)
        response = SimpleNamespace(url="https://www.costco.com/private-marker", status=429,
                                   request=SimpleNamespace(resource_type="fetch"),
                                   headers={"retry-after": "120", "private-marker": "00001"})
        async def navigate(*args, **kwargs):
            adapter._observe_response(response)
            return SimpleNamespace(status=200)
        fake.goto.side_effect = navigate
        self.assertIsNone(await adapter.open())
        result = await adapter.observe_initial(attempts=3)
        self.assertEqual(result.browser_throttle_count, 1)
        self.assertEqual(result.browser_fetch_response_count, 1)
        self.assertEqual(result.browser_first_throttle_phase, "initial_navigation")
        self.assertIsNotNone(result.browser_first_throttle_elapsed)
        self.assertEqual(result.browser_retry_after_seconds, 120)
        self.assertFalse(ready(result))
        self.assertNotIn("private-marker", repr(result))
        fake.goto.assert_awaited_once()
        fake.content.assert_awaited_once()
        fake.reload.assert_not_awaited()

    async def test_initial_only_observes_existing_dom_without_retry(self):
        fake = FakePage(page(shipping("Out of Stock", "00002")))
        adapter = CostcoBrowserAdapter(fake, ZIP)
        await adapter.open()
        with patch("stock_monitor.adapters.costco_browser.asyncio.sleep", new_callable=AsyncMock) as sleep:
            result = await adapter.observe_initial(attempts=3)
        self.assertEqual(result.location_match, LocationMatch.OTHER)
        self.assertEqual(fake.content.await_count, 3)
        sleep.assert_awaited_with(1)
        fake.goto.assert_awaited_once()
        fake.reload.assert_not_awaited()

    async def test_retry_after_is_sanitized_and_supports_both_formats(self):
        self.assertEqual(retry_after_seconds(" 120 "), 120)
        self.assertEqual(retry_after_seconds("Wed, 21 Oct 2015 07:28:00 GMT"), 0)
        self.assertIsNone(retry_after_seconds("private-marker"))
        self.assertIsNone(retry_after_seconds(None))
        self.assertIsNone(retry_after_seconds("-30"))

    async def test_shipping_lookup_error_waits_for_real_status_without_reload(self):
        error = page("<div>Sorry, we are unable to determine shipping availability.</div>" + shipping("Unavailable"))
        fake = FakePage(error)
        adapter = CostcoBrowserAdapter(fake, ZIP)
        first = await adapter.wait_for_delivery(attempts=1)
        self.assertTrue(first.delivery_lookup_error_seen)
        self.assertFalse(ready(first))
        fake.content.side_effect = [error, page(shipping("Out of Stock"))]
        with patch("stock_monitor.adapters.costco_browser.asyncio.sleep", new_callable=AsyncMock):
            self.assertTrue(ready(await adapter.wait_for_delivery(attempts=2)))
        fake.reload.assert_not_awaited()

    async def test_fetch_error_codes_are_sanitized_and_denial_stops_wait(self):
        fake = FakePage(page("<div>Sorry, we are unable to determine shipping availability.</div>" + shipping("Unavailable")))
        adapter = CostcoBrowserAdapter(fake, ZIP)
        event, observe = fake.on.call_args.args
        self.assertEqual(event, "response")
        for host, status, resource_type in (
            ("www.costco.com", 403, "xhr"), ("www.costco.com", 503, "fetch"),
            ("another.example", 429, "fetch"), ("www.costco.com", 429, "image"),
        ):
            observe(SimpleNamespace(url=f"https://{host}/private-marker", status=status,
                                    request=SimpleNamespace(resource_type=resource_type)))
        result = await adapter.wait_for_delivery(attempts=3)
        self.assertEqual(result.browser_fetch_error_statuses, (403, 503))
        self.assertTrue(result.delivery_lookup_error_seen)
        self.assertFalse(ready(result))
        self.assertNotIn("private-marker", repr(result))
        fake.content.assert_awaited_once()
        fake.reload.assert_not_awaited()
    async def test_setup_uses_one_navigation_and_primes_first_watch_check(self):
        rendered = page(shipping("Out of Stock", "00001-1234"))
        fake = FakePage(rendered)
        adapter = CostcoBrowserAdapter(fake, ZIP)
        self.assertIsNone(await adapter.open())
        result = await adapter.wait_for_delivery(attempts=1)
        self.assertTrue(ready(result))
        self.assertEqual(result.location_match, LocationMatch.CONFIGURED)
        self.assertEqual(result.delivery_clue, DeliveryClue.UNAVAILABLE)
        adapter.prime(result)
        self.assertEqual(await adapter.probe(), result)
        fake.goto.assert_awaited_once_with(
            LISTING.url, wait_until="domcontentloaded", timeout=30_000
        )
        fake.reload.assert_not_awaited()

    async def test_selecting_other_region_or_loading_does_not_establish_readiness(self):
        fake = FakePage(page(shipping(zip_code="00002")))
        fake.content.side_effect = [page(), page(shipping(zip_code="00002")), page(shipping())]
        adapter = CostcoBrowserAdapter(fake, ZIP)
        await adapter.open()
        with patch("stock_monitor.adapters.costco_browser.asyncio.sleep", new_callable=AsyncMock):
            result = await adapter.wait_for_delivery(attempts=3)
        self.assertTrue(ready(result))
        self.assertEqual(fake.content.await_count, 3)
        fake.goto.assert_awaited_once()
        fake.reload.assert_not_awaited()

    async def test_reevaluate_selected_location_on_reload(self):
        fake = FakePage(page(shipping(zip_code="00002")))
        adapter = CostcoBrowserAdapter(fake, ZIP)
        with patch("stock_monitor.adapters.costco_browser.asyncio.sleep", new_callable=AsyncMock):
            result = await adapter.probe()
        self.assertEqual(result.location_match, LocationMatch.OTHER)
        self.assertFalse(ready(result))
        fake.reload.assert_awaited_once()
        with self.assertRaises(ValueError):
            adapter.prime(result)

    async def test_block_and_redirect_stop_without_challenge_solving(self):
        for fake, expected in (
            (FakePage("blocked", status=403), ProbeStatus.HTTP_ERROR),
            (FakePage("", url="https://www.costco.com/Logon"), ProbeStatus.UNRECOGNIZED_PRODUCT),
        ):
            adapter = CostcoBrowserAdapter(fake, ZIP)
            failure = await adapter.open()
            self.assertEqual(failure.status, expected)
            fake.goto.assert_awaited_once()
            fake.content.assert_not_awaited()
            fake.reload.assert_not_awaited()

    async def test_challenge_title_with_http_200_is_failure(self):
        fake = FakePage(page(shipping()), title="Access Denied")
        adapter = CostcoBrowserAdapter(fake, ZIP)
        await adapter.open()
        result = await adapter.wait_for_delivery(attempts=5)
        self.assertEqual(result.status, ProbeStatus.HTTP_ERROR)
        fake.content.assert_not_awaited()

    async def test_scope_redirects_only_accept_same_pinned_product(self):
        self.assertTrue(is_listing_url(LISTING.url))
        self.assertTrue(is_listing_url("https://www.costco.com/p/-/1792105"))
        for url in (
            "https://www.costco.com/p/-/1792106",
            "https://costco.com.example.test/p/-/1792105",
            "https://www.costco.com/Logon?item=1792105",
        ):
            self.assertFalse(is_listing_url(url))

    async def test_browser_transport_error_stops_without_leaking_exception_text(self):
        fake = FakePage("")
        fake.goto.side_effect = RuntimeError("private marker")
        result = await CostcoBrowserAdapter(fake, ZIP).open()
        self.assertEqual(result.status, ProbeStatus.REQUEST_FAILED)
        self.assertNotIn("private marker", repr(result))


class FakeLocator:
    def __init__(self, count=1):
        self._count = count
        self.count = AsyncMock(return_value=count)
        self.click = AsyncMock()
        self.fill = AsyncMock()
        self.wait_for = AsyncMock()
        self.evaluate = AsyncMock(return_value='DIV')
        self.get_by_role = MagicMock()

    def filter(self, **kwargs):
        return self

    def or_(self, other):
        return FakeLocator(self._count + other._count)


class ZipSelectionTests(unittest.IsolatedAsyncioTestCase):
    def setup_page(self, *, opener_count=1, current="00002", blocked=False):
        fake = FakePage(page(shipping("Out of Stock", current)),
                        title="Access Denied" if blocked else "Costco")
        opener, field, submit = FakeLocator(opener_count), FakeLocator(), FakeLocator()
        drawer, main = FakeLocator(), FakeLocator()
        main.get_by_role.return_value = FakeLocator(0)
        drawer.get_by_role.side_effect = lambda role, name, **kwargs: (
            field if role == "textbox" and name == "ZIP Code" else
            submit if role == "button" and name == "Change Delivery Location" else FakeLocator(0)
        )
        field.input_value = AsyncMock(return_value=ZIP)
        fake.get_by_role = MagicMock(side_effect=lambda role, name=None, **kwargs: (
            opener if name == "Change ZIP Code" else
            drawer if role == "dialog" and name == "Change Delivery Location" else
            main if role == "main" else FakeLocator(0)
        ))
        fake.get_by_placeholder = MagicMock(return_value=FakeLocator(0))
        fake.drawer = drawer
        fake.main = main
        fake.get_by_text = MagicMock(return_value=FakeLocator(0))
        return fake, opener, field, submit

    async def test_public_zip_form_clicked_filled_and_submitted_once(self):
        fake, opener, field, submit = self.setup_page()
        result = await CostcoBrowserAdapter(fake, ZIP).select_zip(attempts=1)
        self.assertEqual(result, ZipSelection.SUBMITTED)
        opener.click.assert_awaited_once()
        fake.get_by_placeholder.assert_not_called()
        fake.get_by_role.assert_any_call("dialog", name="Change Delivery Location", exact=True)
        fake.drawer.get_by_role.assert_any_call("textbox", name="ZIP Code", exact=True)
        fake.drawer.get_by_role.assert_any_call("button", name="Change Delivery Location", exact=True)
        field.fill.assert_awaited_once_with(ZIP, timeout=5_000)
        field.input_value.assert_awaited_once()
        submit.click.assert_awaited_once()
        fake.goto.assert_not_awaited()
        fake.reload.assert_not_awaited()

    async def test_verified_accessible_zip_button_in_main(self):
        fake, opener, field, submit = self.setup_page(opener_count=0)
        main_zip = FakeLocator()
        fake.main.get_by_role.return_value = main_zip
        adapter = CostcoBrowserAdapter(fake, ZIP)
        self.assertEqual(await adapter.select_zip(attempts=1), ZipSelection.SUBMITTED)
        role, = fake.main.get_by_role.call_args.args
        name = fake.main.get_by_role.call_args.kwargs["name"]
        self.assertEqual(role, "button")
        self.assertIsInstance(name, re.Pattern)
        self.assertTrue(name.fullmatch("ZIP Code 00002, current delivery location"))
        self.assertTrue(name.fullmatch("ZIP Code 00002-1234, current delivery location"))
        main_zip.click.assert_awaited_once()
        opener.click.assert_not_awaited()

    async def test_modal_may_hide_underlying_product_but_form_still_valid(self):
        fake, _, field, submit = self.setup_page()
        fake.content.side_effect = [page(shipping(zip_code="00002")), '<div role="dialog">Change Delivery Location</div>']
        self.assertEqual(await CostcoBrowserAdapter(fake, ZIP).select_zip(attempts=1), ZipSelection.SUBMITTED)
        field.fill.assert_awaited_once()
        submit.click.assert_awaited_once()

    async def test_challenge_after_opening_prevents_filling(self):
        fake, _, field, submit = self.setup_page()
        fake.title.side_effect = ["Costco", "Access Denied"]
        self.assertEqual(await CostcoBrowserAdapter(fake, ZIP).select_zip(attempts=1), ZipSelection.STOPPED)
        field.fill.assert_not_awaited()
        submit.click.assert_not_awaited()

    async def test_unretained_zip_value_prevents_submission(self):
        fake, _, field, submit = self.setup_page()
        field.input_value.return_value = ""
        adapter = CostcoBrowserAdapter(fake, ZIP)
        self.assertEqual(await adapter.select_zip(attempts=1), ZipSelection.MANUAL_REQUIRED)
        submit.click.assert_not_awaited()
        self.assertIn("did not retain configured value", adapter.selection_diagnostic)

    async def test_ambiguous_control_falls_back_without_clicking(self):
        fake, opener, field, submit = self.setup_page(opener_count=2)
        result = await CostcoBrowserAdapter(fake, ZIP).select_zip(attempts=1)
        self.assertEqual(result, ZipSelection.MANUAL_REQUIRED)
        opener.click.assert_not_awaited()
        field.fill.assert_not_awaited()
        submit.click.assert_not_awaited()

    async def test_exact_visible_change_zip_label_handles_different_accessible_name(self):
        fake, opener, field, submit = self.setup_page(opener_count=0)
        visible_label = FakeLocator(1)
        fake.get_by_text = MagicMock(return_value=visible_label)
        adapter = CostcoBrowserAdapter(fake, ZIP)
        result = await adapter.select_zip(attempts=1)
        self.assertEqual(result, ZipSelection.SUBMITTED)
        opener.click.assert_not_awaited()
        visible_label.click.assert_awaited_once()
        field.fill.assert_awaited_once_with(ZIP, timeout=5_000)
        submit.click.assert_awaited_once()
        self.assertIn("unique visible Change ZIP Code label", adapter.selection_diagnostic)

    async def test_search_is_scoped_to_how_to_get_it_card(self):
        fake, _, field, submit = self.setup_page(opener_count=0)
        heading, parent, card, zip_label = [FakeLocator(1) for _ in range(4)]
        heading.locator = MagicMock(return_value=parent)
        parent.locator = MagicMock(return_value=card)
        parent.get_by_text = MagicMock(return_value=FakeLocator(0))
        card.get_by_text = MagicMock(return_value=zip_label)
        fake.get_by_text = MagicMock(side_effect=lambda name, **kwargs:
                                     FakeLocator(0) if name == "Change ZIP Code" else heading)
        adapter = CostcoBrowserAdapter(fake, ZIP)
        result = await adapter.select_zip(attempts=1)
        self.assertEqual(result, ZipSelection.SUBMITTED)
        zip_label.click.assert_awaited_once()
        field.fill.assert_awaited_once_with(ZIP, timeout=5_000)
        submit.click.assert_awaited_once()
        self.assertIn("How To Get It card", adapter.selection_diagnostic)

    async def test_ambiguous_scoped_zip_does_not_choose_a_random_location(self):
        fake, _, field, submit = self.setup_page(opener_count=2)
        heading, card, ambiguous = FakeLocator(1), FakeLocator(1), FakeLocator(2)
        heading.locator = MagicMock(return_value=card)
        card.get_by_text = MagicMock(return_value=ambiguous)
        fake.get_by_text = MagicMock(side_effect=lambda name, **kwargs:
                                     FakeLocator(2) if name == "Change ZIP Code" else heading)
        adapter = CostcoBrowserAdapter(fake, ZIP)
        result = await adapter.select_zip(attempts=1)
        self.assertEqual(result, ZipSelection.MANUAL_REQUIRED)
        ambiguous.click.assert_not_awaited()
        field.fill.assert_not_awaited()
        submit.click.assert_not_awaited()
        self.assertIn("scoped ZIP labels: 2", adapter.selection_diagnostic)

    async def test_already_selected_region_does_not_touch_form(self):
        fake, opener, field, submit = self.setup_page(current=ZIP)
        result = await CostcoBrowserAdapter(fake, ZIP).select_zip(attempts=1)
        self.assertEqual(result, ZipSelection.ALREADY_MATCHED)
        opener.click.assert_not_awaited()
        field.fill.assert_not_awaited()
        submit.click.assert_not_awaited()

    async def test_access_challenge_stops_before_any_form_action(self):
        fake, opener, field, submit = self.setup_page(blocked=True)
        result = await CostcoBrowserAdapter(fake, ZIP).select_zip(attempts=1)
        self.assertEqual(result, ZipSelection.STOPPED)
        fake.get_by_role.assert_not_called()
        opener.click.assert_not_awaited()
        submit.click.assert_not_awaited()

    async def test_failed_submit_never_retries(self):
        fake, _, _, submit = self.setup_page()
        submit.click.side_effect = RuntimeError("private input")
        adapter = CostcoBrowserAdapter(fake, ZIP)
        result = await adapter.select_zip(attempts=1)
        self.assertEqual(result, ZipSelection.MANUAL_REQUIRED)
        submit.click.assert_awaited_once()
        self.assertIn("submitting delivery form failed (RuntimeError)", adapter.selection_diagnostic)
        self.assertNotIn("private input", adapter.selection_diagnostic)


class BrowserCliTests(unittest.TestCase):
    def test_requires_acknowledgment_and_minimum_interval(self):
        for args in (
            ["probe-costco-browser"],
            ["watch-costco-browser"],
            ["watch-costco-browser", "--acknowledge-site-terms", "--interval", "2"],
            ["watch-costco-browser", "--all-regions", "--auto-zip"],
        ):
            with patch("stock_monitor.cli.load_config") as config:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main(args), 2)
                config.assert_not_called()


if __name__ == "__main__":
    unittest.main()
