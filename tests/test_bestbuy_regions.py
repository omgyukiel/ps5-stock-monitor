"""Offline tests for the Best Buy regional marker heuristic."""

import asyncio
import contextlib
import io
import itertools
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from stock_monitor.signals import PageSignal, ProbeStatus
from stock_monitor.bestbuy_browser_watch import (
    MARKERS, BestBuyRegionalBrowserAdapter, RegionalResult, watch_bestbuy_regions,
)
from stock_monitor.cli import main


def store_rows(*entries):
    return [[name, f"{name}\n{distance} miles away"] for name, distance in entries]


def mock_zip_form(page, *, value="00001", invalid=False, initial=None, refreshed=None,
                  stale_reads=0, already_matching=False):
    control = page.get_by_role.return_value
    control.wait_for = AsyncMock()
    control.click = AsyncMock()
    control.press = AsyncMock()
    control.press_sequentially = AsyncMock()
    control.input_value = AsyncMock(return_value=value)
    results = MagicMock()
    results.is_visible = AsyncMock(side_effect=itertools.chain([already_matching], itertools.repeat(True)))
    update = MagicMock()
    update.wait_for = AsyncMock()
    update.click = AsyncMock()

    def role(kind, **kwargs):
        if kind == "heading" and kwargs.get("name") == f"Stores Near {value}":
            return results
        if kind == "button" and kwargs.get("name") == "Update":
            return update
        return control

    page.get_by_role.side_effect = role
    page.get_by_text.return_value.filter.return_value.first.is_visible = AsyncMock(return_value=invalid)
    cards = page.locator.return_value.filter.return_value
    initial = initial if initial is not None else store_rows(("Default Store", 1.0))
    refreshed = refreshed if refreshed is not None else store_rows(("Test Store", 2.0))
    cards.evaluate_all = AsyncMock(side_effect=itertools.chain(
        [initial] * (1 + stale_reads), itertools.repeat(refreshed)))
    card = cards.filter.return_value
    card.wait_for = AsyncMock()
    card.count = AsyncMock(return_value=1)
    card.get_by_role.return_value.click = AsyncMock()
    return control


class RegionalTests(unittest.IsolatedAsyncioTestCase):
    def test_all_marker_combinations(self):
        for present in itertools.product((False, True), repeat=3):
            missing = tuple(label for label, exists in zip(MARKERS, present) if not exists)
            result = RegionalResult(ProbeStatus.PARSED, 200, missing)
            self.assertEqual(result.page_signal, PageSignal.POSSIBLE_RESTOCK if missing
                             else PageSignal.UNAVAILABLE_INDICATOR)
        self.assertEqual(RegionalResult(ProbeStatus.PARSED, 200).page_signal, PageSignal.UNKNOWN)
        self.assertEqual(RegionalResult(ProbeStatus.HTTP_ERROR, 403, ("Pickup not available",)).page_signal,
                         PageSignal.UNKNOWN)

    async def test_snapshot_requires_store_product_and_seller(self):
        from stock_monitor.bestbuy_browser_watch import LISTING
        page = MagicMock()
        page.url = LISTING.url
        visible = MagicMock()
        visible.is_visible = AsyncMock(return_value=True)
        visible.count = AsyncMock(return_value=1)
        visible.filter.return_value.first = visible
        visible.filter.return_value.or_.return_value.first = visible
        page.get_by_role.return_value = visible
        page.get_by_test_id.return_value = visible
        adapter = BestBuyRegionalBrowserAdapter(page, "00001", "Test Store")
        self.assertEqual(await adapter._marker_snapshot(), ())
        missing_id = next(iter(MARKERS.values()))
        absent = MagicMock()
        absent.count = AsyncMock(return_value=0)
        page.get_by_test_id.side_effect = lambda identifier: absent if identifier == missing_id else visible
        self.assertEqual(await adapter._marker_snapshot(), (next(iter(MARKERS)),))
        visible.is_visible.return_value = False
        self.assertIsNone(await adapter._marker_snapshot())

    async def test_unstable_snapshot_is_unknown(self):
        from stock_monitor.bestbuy_browser_watch import LISTING
        page = MagicMock()
        page.url = LISTING.url
        page.goto = AsyncMock(return_value=SimpleNamespace(status=200))
        page.get_by_test_id.return_value.filter.return_value.or_.return_value.first.wait_for = AsyncMock()
        adapter = BestBuyRegionalBrowserAdapter(page, "00001", "Test Store")
        adapter._selected = True
        adapter._restricted = AsyncMock(return_value=False)
        adapter._marker_snapshot = AsyncMock(side_effect=[(), ("Unavailable button",)])
        with patch("stock_monitor.bestbuy_browser_watch.asyncio.sleep", new_callable=AsyncMock):
            result = await adapter.probe_region()
        self.assertEqual(result.page_signal, PageSignal.UNKNOWN)
        self.assertEqual(result.phase, "product_marker_validation")

    async def test_store_selection_precedes_product_and_only_happens_once(self):
        from stock_monitor.bestbuy_browser_watch import LISTING, STORE_LOCATOR
        page = MagicMock()
        async def navigate(url, **kwargs):
            page.url = url
            return SimpleNamespace(status=200)
        page.goto = AsyncMock(side_effect=navigate)
        field = mock_zip_form(page)
        page.get_by_role.return_value.is_visible = AsyncMock(return_value=False)
        card = page.locator.return_value.filter.return_value.filter.return_value
        card.wait_for = AsyncMock()
        card.count = AsyncMock(return_value=1)
        card.get_by_role.return_value.click = AsyncMock()
        # Reproduce the former failure: the first DOM match can be a hidden
        # toast even while a later matching header is visible.
        confirmation_candidates = page.get_by_text.return_value.or_.return_value
        confirmation_candidates.first.wait_for = AsyncMock(side_effect=TimeoutError("hidden DOM match"))
        confirmation_candidates.filter.return_value.first.wait_for = AsyncMock()
        page.get_by_test_id.return_value.filter.return_value.or_.return_value.first.wait_for = AsyncMock()
        adapter = BestBuyRegionalBrowserAdapter(page, "00001", "Test Store")
        adapter._restricted = AsyncMock(return_value=False)
        adapter._marker_snapshot = AsyncMock(return_value=())
        with patch("stock_monitor.bestbuy_browser_watch.asyncio.sleep", new_callable=AsyncMock):
            self.assertEqual((await adapter.probe_region()).page_signal, PageSignal.UNAVAILABLE_INDICATOR)
            self.assertEqual((await adapter.probe_region()).page_signal, PageSignal.UNAVAILABLE_INDICATOR)
        self.assertEqual([call.args[0] for call in page.goto.await_args_list], [STORE_LOCATOR, LISTING.url, LISTING.url])
        field.press_sequentially.assert_awaited_once_with("00001", timeout=10_000)
        self.assertEqual([c.args[0] for c in field.press.await_args_list], ["ControlOrMeta+a", "Backspace", "Tab"])
        card.get_by_role.return_value.click.assert_awaited_once()
        confirmation_candidates.filter.assert_called_once_with(visible=True)
        confirmation_candidates.filter.return_value.first.wait_for.assert_awaited_once_with(timeout=15_000)
        confirmation_candidates.first.wait_for.assert_not_awaited()

    async def test_unconfirmed_store_does_not_navigate_to_product(self):
        from stock_monitor.bestbuy_browser_watch import STORE_LOCATOR
        page = MagicMock()
        page.url = STORE_LOCATOR
        page.goto = AsyncMock(return_value=SimpleNamespace(status=200))
        mock_zip_form(page)
        page.get_by_role.return_value.is_visible = AsyncMock(return_value=False)
        card = page.locator.return_value.filter.return_value.filter.return_value
        card.wait_for = AsyncMock()
        card.count = AsyncMock(return_value=1)
        card.get_by_role.return_value.click = AsyncMock()
        confirmed = page.get_by_text.return_value.or_.return_value.filter.return_value.first
        confirmed.wait_for = AsyncMock(side_effect=TimeoutError("no visible confirmation"))
        adapter = BestBuyRegionalBrowserAdapter(page, "00001", "Test Store")
        adapter._restricted = AsyncMock(return_value=False)
        with patch("stock_monitor.bestbuy_browser_watch.asyncio.sleep", new_callable=AsyncMock):
            result = await adapter.probe_region()
        self.assertEqual(result.status, ProbeStatus.REQUEST_FAILED)
        self.assertEqual(result.phase, "store_confirmation")
        self.assertEqual(result.page_signal, PageSignal.UNKNOWN)
        self.assertFalse(adapter._selected)
        self.assertEqual([call.args[0] for call in page.goto.await_args_list], [STORE_LOCATOR])
        card.get_by_role.return_value.click.assert_awaited_once()

    async def test_selects_literal_first_card_and_reads_name(self):
        from stock_monitor.bestbuy_browser_watch import STORE_LOCATOR
        page = MagicMock()
        page.url = STORE_LOCATOR
        page.goto = AsyncMock(return_value=SimpleNamespace(status=200))
        mock_zip_form(page, refreshed=store_rows(("Pacific Sales Example", 2.2), ("Second Store", 5.9)),
                      stale_reads=4)
        page.get_by_role.return_value.is_visible = AsyncMock(return_value=False)
        cards = page.locator.return_value.filter.return_value
        card = cards.filter.return_value
        def click_after_refresh(*args, **kwargs):
            self.assertGreaterEqual(cards.evaluate_all.await_count, 9)
        card.get_by_role.return_value.click.side_effect = click_after_refresh
        page.get_by_text.return_value.or_.return_value.filter.return_value.first.wait_for = AsyncMock()
        adapter = BestBuyRegionalBrowserAdapter(page, "00001")
        adapter._restricted = AsyncMock(return_value=False)
        with patch("stock_monitor.bestbuy_browser_watch.asyncio.sleep", new_callable=AsyncMock), contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(await adapter._select_store())
        self.assertEqual(adapter.store, "Pacific Sales Example")
        page.get_by_role.assert_any_call("heading", name="Pacific Sales Example", exact=True)
        cards.filter.assert_called_once()
        card.get_by_role.return_value.click.assert_awaited_once()

    async def test_new_zip_heading_with_stale_cards_never_selects(self):
        from stock_monitor.bestbuy_browser_watch import STORE_LOCATOR
        page = MagicMock()
        page.url = STORE_LOCATOR
        page.goto = AsyncMock(return_value=SimpleNamespace(status=200))
        stale = store_rows(("Default Store", 1.0), ("Other Store", 3.2))
        mock_zip_form(page, initial=stale, refreshed=stale)
        adapter = BestBuyRegionalBrowserAdapter(page, "00001")
        adapter._restricted = AsyncMock(return_value=False)
        with patch("stock_monitor.bestbuy_browser_watch.asyncio.sleep", new_callable=AsyncMock):
            result = await adapter.probe_region()
        self.assertEqual(result.phase, "store_zip_results")
        self.assertEqual(result.page_signal, PageSignal.UNKNOWN)
        self.assertIn("did not refresh", result.detail)
        page.get_by_role("button", name="Update", exact=True).click.assert_awaited_once()
        page.locator.return_value.filter.return_value.filter.return_value.get_by_role.return_value.click.assert_not_awaited()
        page.goto.assert_awaited_once()
        self.assertFalse(adapter._selected)

    async def test_refreshed_distances_distinguish_overlapping_store_lists(self):
        from stock_monitor.bestbuy_browser_watch import STORE_LOCATOR
        page = MagicMock()
        page.url = STORE_LOCATOR
        page.goto = AsyncMock(return_value=SimpleNamespace(status=200))
        mock_zip_form(page, initial=store_rows(("Same Store", 1.0)), refreshed=store_rows(("Same Store", 2.0)))
        page.get_by_role.return_value.is_visible = AsyncMock(return_value=True)
        adapter = BestBuyRegionalBrowserAdapter(page, "00001")
        adapter._restricted = AsyncMock(return_value=False)
        with patch("stock_monitor.bestbuy_browser_watch.asyncio.sleep", new_callable=AsyncMock):
            self.assertIsNone(await adapter._select_store())
        self.assertEqual(adapter.store, "Same Store")

    async def test_already_matching_zip_may_keep_its_existing_cards(self):
        from stock_monitor.bestbuy_browser_watch import STORE_LOCATOR
        page = MagicMock()
        page.url = STORE_LOCATOR
        page.goto = AsyncMock(return_value=SimpleNamespace(status=200))
        same = store_rows(("Same Store", 2.0))
        mock_zip_form(page, initial=same, refreshed=same, already_matching=True)
        page.get_by_role.return_value.is_visible = AsyncMock(return_value=True)
        adapter = BestBuyRegionalBrowserAdapter(page, "00001")
        adapter._restricted = AsyncMock(return_value=False)
        with patch("stock_monitor.bestbuy_browser_watch.asyncio.sleep", new_callable=AsyncMock):
            self.assertIsNone(await adapter._select_store())
        self.assertEqual(adapter.store, "Same Store")

    async def test_changed_results_after_settling_do_not_select(self):
        from stock_monitor.bestbuy_browser_watch import STORE_LOCATOR
        page = MagicMock()
        page.url = STORE_LOCATOR
        page.goto = AsyncMock(return_value=SimpleNamespace(status=200))
        mock_zip_form(page)
        cards = page.locator.return_value.filter.return_value
        cards.evaluate_all.side_effect = itertools.chain(
            [store_rows(("Old Store", 1.0))],
            [store_rows(("Region Store", 2.0))] * 3,
            itertools.repeat(store_rows(("Different Store", 3.0))))
        adapter = BestBuyRegionalBrowserAdapter(page, "00001")
        adapter._restricted = AsyncMock(return_value=False)
        with patch("stock_monitor.bestbuy_browser_watch.asyncio.sleep", new_callable=AsyncMock):
            result = await adapter.probe_region()
        self.assertEqual(result.phase, "store_card_lookup")
        self.assertIn("changed", result.detail)
        cards.filter.return_value.get_by_role.return_value.click.assert_not_awaited()
        page.goto.assert_awaited_once()

    async def test_store_input_failure_preserves_phase_and_http_status(self):
        from stock_monitor.bestbuy_browser_watch import STORE_LOCATOR
        page = MagicMock()
        page.url = STORE_LOCATOR
        page.goto = AsyncMock(return_value=SimpleNamespace(status=200))
        mock_zip_form(page).press_sequentially.side_effect = TimeoutError("private details")
        adapter = BestBuyRegionalBrowserAdapter(page, "00001", "Test Store")
        adapter._restricted = AsyncMock(return_value=False)
        with patch("stock_monitor.bestbuy_browser_watch.asyncio.sleep", new_callable=AsyncMock):
            result = await adapter.probe_region()
        self.assertEqual(result.status, ProbeStatus.REQUEST_FAILED)
        self.assertEqual(result.http_status, 200)
        self.assertEqual(result.phase, "store_zip_input")
        self.assertEqual(result.detail, "TimeoutError during browser step")
        self.assertEqual(result.page_signal, PageSignal.UNKNOWN)
        page.goto.assert_awaited_once()

    async def test_zip_validation_error_stops_before_store_selection(self):
        from stock_monitor.bestbuy_browser_watch import STORE_LOCATOR
        page = MagicMock()
        page.url = STORE_LOCATOR
        page.goto = AsyncMock(return_value=SimpleNamespace(status=200))
        mock_zip_form(page, invalid=True)
        adapter = BestBuyRegionalBrowserAdapter(page, "00001")
        adapter._restricted = AsyncMock(return_value=False)
        with patch("stock_monitor.bestbuy_browser_watch.asyncio.sleep", new_callable=AsyncMock):
            result = await adapter.probe_region()
        self.assertEqual(result.phase, "store_zip_results")
        self.assertEqual(result.detail, "Store locator rejected the ZIP input")
        self.assertEqual(result.page_signal, PageSignal.UNKNOWN)
        page.goto.assert_awaited_once()

    async def test_lazy_page_creation(self):
        page = MagicMock()
        page.goto = AsyncMock(return_value=SimpleNamespace(status=403))
        context = SimpleNamespace(new_page=AsyncMock(return_value=page))
        adapter = BestBuyRegionalBrowserAdapter(None, "00001", context=context)
        context.new_page.assert_not_called()
        result = await adapter.probe_region()
        self.assertEqual(result.status, ProbeStatus.HTTP_ERROR)
        context.new_page.assert_awaited_once()

    async def test_notification_dedup_and_rearm_by_region(self):
        negative = RegionalResult(ProbeStatus.PARSED, 200, ())
        positive = RegionalResult(ProbeStatus.PARSED, 200, ("Pickup not available",))
        two_missing = RegionalResult(ProbeStatus.PARSED, 200, ("Pickup not available", "Unavailable button"))
        first = SimpleNamespace(zip_code="00001", store="First", probe_region=AsyncMock(
            side_effect=[positive, two_missing, negative, positive]))
        second = SimpleNamespace(zip_code="00002", store="Second", probe_region=AsyncMock(
            side_effect=[negative, positive, positive, positive]))
        notifier = SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(accepted=True)))
        with patch("stock_monitor.bestbuy_browser_watch.asyncio.sleep", new_callable=AsyncMock), contextlib.redirect_stdout(io.StringIO()):
            code = await watch_bestbuy_regions([first, second], notifier, interval_seconds=60, checks=8)
        self.assertEqual(code, 0)
        self.assertEqual(notifier.send.await_count, 3)
        from stock_monitor.bestbuy_browser_watch import LISTING
        first_message = notifier.send.await_args_list[0].args[0]
        self.assertEqual(first_message.title, "Best Buy | 00001")
        self.assertEqual(first_message.message, f"{LISTING.url}\nStatus updated to: possible restock\nStore: First\nMissing markers: Pickup not available")
        self.assertEqual(notifier.send.await_args_list[1].args[0].title, "Best Buy | 00002")

    async def test_unknown_stops_without_alert(self):
        unknown = RegionalResult(ProbeStatus.UNRECOGNIZED_PRODUCT, 200)
        adapter = SimpleNamespace(zip_code="00001", store="First", probe_region=AsyncMock(return_value=unknown))
        notifier = SimpleNamespace(send=AsyncMock())
        with contextlib.redirect_stdout(io.StringIO()):
            code = await watch_bestbuy_regions([adapter], notifier, interval_seconds=60, checks=2)
        self.assertEqual(code, 1)
        notifier.send.assert_not_called()
        adapter.probe_region.assert_awaited_once()

    async def test_regions_start_concurrently(self):
        both_started = asyncio.Event()
        started = []

        async def probe(zip_code):
            started.append(zip_code)
            if len(started) == 2:
                both_started.set()
            await asyncio.wait_for(both_started.wait(), timeout=1)
            return RegionalResult(ProbeStatus.PARSED, 200, ())

        adapters = [SimpleNamespace(zip_code=zip_code, store="Test Store",
                    probe_region=AsyncMock(side_effect=lambda: None)) for zip_code in ("00001", "00002")]
        for adapter in adapters:
            async def check(zip_code=adapter.zip_code):
                return await probe(zip_code)
            adapter.probe_region.side_effect = check
        with contextlib.redirect_stdout(io.StringIO()):
            result = await watch_bestbuy_regions(adapters, None, interval_seconds=60, checks=2)
        self.assertEqual(result, 0)
        self.assertCountEqual(started, ["00001", "00002"])

    async def test_failed_region_cancels_other_region(self):
        second_started = asyncio.Event()
        second_cancelled = asyncio.Event()

        async def blocked():
            await second_started.wait()
            return RegionalResult(ProbeStatus.HTTP_ERROR, 429)

        async def pending():
            second_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                second_cancelled.set()

        adapters = [SimpleNamespace(zip_code="00001", store="First", probe_region=AsyncMock(side_effect=blocked)),
                    SimpleNamespace(zip_code="00002", store="Second", probe_region=AsyncMock(side_effect=pending))]
        notifier = SimpleNamespace(send=AsyncMock())
        with contextlib.redirect_stdout(io.StringIO()):
            result = await asyncio.wait_for(watch_bestbuy_regions(adapters, notifier, interval_seconds=60), timeout=1)
        self.assertEqual(result, 1)
        self.assertTrue(second_cancelled.is_set())
        notifier.send.assert_not_called()

    def test_regional_probe_and_watch_require_zips(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["watch-bestbuy-browser"]), 2)
            self.assertEqual(main(["probe-bestbuy-browser", "--regional"]), 2)
