"""Region-scoped Best Buy marker checks using the normal storefront UI."""

import asyncio
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlsplit

from .adapters.bestbuy_browser import LISTING, BestBuyBrowserAdapter, _ACCESS_MARKERS, matches_listing
from .adapters.public_page import PageSignal, ProbeStatus
from .listing_watch import ListingEpisode
from .models import Vendor
from .notifications import PushoverClient, listing_notification
from .polling import validate_interval

STORE_LOCATOR = "https://www.bestbuy.com/site/store-locator"
SKU = LISTING.product_id
MARKERS = {
    "Unavailable button": f"pdp-unavailable-{SKU}",
    "Pickup not available": f"pdp-high-velocity-sku-pickup-unavailable-{SKU}",
    "Shipping not available": f"pdp-high-velocity-sku-shipping-unavailable-{SKU}",
}


@dataclass(frozen=True)
class RegionalResult:
    status: ProbeStatus
    http_status: int | None = None
    missing: tuple[str, ...] | None = None
    phase: str | None = None
    detail: str | None = None
    blocked_response_statuses: tuple[int, ...] = ()

    @property
    def page_signal(self) -> PageSignal:
        if self.status is not ProbeStatus.PARSED or self.missing is None:
            return PageSignal.UNKNOWN
        return PageSignal.POSSIBLE_RESTOCK if self.missing else PageSignal.UNAVAILABLE_INDICATOR


class BestBuyRegionalBrowserAdapter(BestBuyBrowserAdapter):
    """One selected store per signed-out context. No account or purchase actions."""

    def __init__(self, page, zip_code: str, store: str | None = None, *, context=None):
        if page is not None:
            super().__init__(page)
        else:
            self._page = None
            self._blocked = set()
        self._context = context
        self.zip_code = zip_code
        self._requested_store = store
        self.store = store or "not selected"
        self._selected = False
        self._phase = "not_started"
        self._http_status = None

    def _failure(self, status: ProbeStatus, detail: str) -> RegionalResult:
        return RegionalResult(status, self._http_status, phase=self._phase, detail=detail,
                              blocked_response_statuses=tuple(sorted(self._blocked)))

    def _store_header(self):
        return self._page.get_by_role("button", name=f"Your Store: {self.store}", exact=True)

    async def _restricted(self) -> bool:
        return bool(self._blocked or _ACCESS_MARKERS.search(await self._page.title())
                    or _ACCESS_MARKERS.search(await self._page.locator("body").inner_text(timeout=5000)))

    async def _select_store(self) -> RegionalResult | None:
        page = self._page
        self._phase = "store_locator_navigation"
        response = await page.goto(STORE_LOCATOR, wait_until="domcontentloaded", timeout=30_000)
        self._http_status = response.status if response is not None else None
        if response is None:
            return self._failure(ProbeStatus.REQUEST_FAILED, "No navigation response")
        if response.status != 200 or await self._restricted():
            return self._failure(ProbeStatus.HTTP_ERROR, "Store locator HTTP error or access restriction")
        parts = urlsplit(page.url)
        if parts.scheme != "https" or parts.netloc != "www.bestbuy.com" or parts.path.rstrip("/") != "/site/store-locator":
            return self._failure(ProbeStatus.REQUEST_FAILED, "Unexpected store locator destination")
        self._phase = "store_zip_input"
        field = page.get_by_role("textbox", name="Enter city and state or zip code", exact=True)
        update = page.get_by_role("button", name="Update", exact=True)
        # Wait for the visible form to settle before interacting. Some controlled
        # inputs need keyboard events (including keyup) and blur validation.
        await field.wait_for(timeout=10_000)
        await update.wait_for(timeout=10_000)
        await asyncio.sleep(2)
        if await self._restricted():
            return self._failure(ProbeStatus.HTTP_ERROR, "Access restriction before ZIP entry")
        await field.click(timeout=10_000)
        await field.press("ControlOrMeta+a", timeout=10_000)
        await field.press("Backspace", timeout=10_000)
        await field.press_sequentially(self.zip_code, timeout=10_000)
        await field.press("Tab", timeout=10_000)
        if await field.input_value(timeout=5_000) != self.zip_code:
            return self._failure(ProbeStatus.REQUEST_FAILED, "ZIP input did not retain configured value")
        print(f"Best Buy ZIP {self.zip_code}: ZIP input verified.", flush=True)
        self._phase = "store_zip_submit"
        await update.click(timeout=10_000)
        self._phase = "store_zip_results"
        results = page.get_by_role("heading", name=f"Stores Near {self.zip_code}", exact=True)
        invalid = page.get_by_text(re.compile(r"please enter (?:a )?valid zip\s*code", re.I)).filter(visible=True)
        await results.or_(invalid).first.wait_for(timeout=15_000)
        if await invalid.first.is_visible():
            return self._failure(ProbeStatus.REQUEST_FAILED, "Store locator rejected the ZIP input")
        if await self._restricted():
            return self._failure(ProbeStatus.HTTP_ERROR, "Access restriction after ZIP search")
        print(f"Best Buy ZIP {self.zip_code}: search results confirmed.", flush=True)
        self._phase = "store_card_lookup"
        cards = page.locator(".shop-location-card")
        card = (cards.filter(has=page.get_by_role("heading", name=self._requested_store, exact=True))
                if self._requested_store else cards.first)
        await card.wait_for(timeout=15_000)
        if await card.count() != 1:
            return self._failure(ProbeStatus.REQUEST_FAILED, "Expected one matching store card")
        if self._requested_store is None:
            self._phase = "store_first_card_name"
            heading = card.get_by_role("heading", level=2).first
            self.store = (await heading.inner_text(timeout=10_000)).strip()
            if not self.store:
                return self._failure(ProbeStatus.REQUEST_FAILED, "First store has no identifiable heading")
        print(f"Best Buy ZIP {self.zip_code}: selected candidate store: {self.store}", flush=True)
        if await self._restricted():
            return self._failure(ProbeStatus.HTTP_ERROR, "Access restriction on store results")
        if not await self._store_header().is_visible():
            self._phase = "store_select"
            await card.get_by_role("button", name="Make This Your Store", exact=True).click(timeout=10_000)
            self._phase = "store_confirmation"
            confirmation = page.get_by_text(f"{self.store} has been marked as your store", exact=True)
            await confirmation.or_(self._store_header()).first.wait_for(timeout=15_000)
        if await self._restricted():
            return self._failure(ProbeStatus.HTTP_ERROR, "Access restriction after store selection")
        print(f"Best Buy ZIP {self.zip_code}: store selection confirmed; navigating to PS5.", flush=True)
        return None

    async def _marker_snapshot(self) -> tuple[str, ...] | None:
        page = self._page
        # Do not require the high-demand section itself: it could disappear on
        # restock. Wait for independently rendered product/store/seller evidence.
        if (not matches_listing(page.url) or not await self._store_header().is_visible()
                or not await page.get_by_role("heading", level=1, name=re.compile(r"PlayStation 5 Slim Console")).is_visible()
                or not await self._seller().first.is_visible()):
            return None
        missing = []
        for label, test_id in MARKERS.items():
            # DOM absence (not hidden or disabled): the observed exact SKU marker.
            if await page.get_by_test_id(test_id).count() == 0:
                missing.append(label)
        return tuple(missing)

    def _seller(self):
        banner = self._page.get_by_test_id("seller-details-first-party-sold-by-banner-container")
        # Best Buy may render its name as an image's accessible label, not text.
        return banner.filter(has_text=re.compile(r"^\s*Sold by\s+Best Buy\s*$", re.I)).or_(
            banner.filter(has=self._page.get_by_role("img", name="Best Buy", exact=True)))

    async def probe_region(self) -> RegionalResult:
        self._http_status = None
        self._phase = "precheck"
        try:
            if self._page is None:
                self._phase = "open_region_page"
                super().__init__(await self._context.new_page())
            if self._blocked:
                return self._failure(ProbeStatus.HTTP_ERROR, "First-party access restriction observed")
            if not self._selected:
                failure = await self._select_store()
                if failure is not None:
                    return failure
                self._selected = True
            self._phase = "product_navigation"
            self._http_status = None
            response = await self._page.goto(LISTING.url, wait_until="domcontentloaded", timeout=30_000)
            code = response.status if response is not None else None
            self._http_status = code
            if code != 200 or await self._restricted():
                return self._failure(ProbeStatus.HTTP_ERROR if code else ProbeStatus.REQUEST_FAILED,
                                     "Product HTTP error or access restriction")
            if not matches_listing(self._page.url):
                return self._failure(ProbeStatus.UNRECOGNIZED_PRODUCT, "Unexpected product destination")
            self._phase = "product_seller"
            await self._seller().first.wait_for(timeout=15_000)
            self._phase = "product_marker_validation"
            await asyncio.sleep(5)
            first = await self._marker_snapshot()
            await asyncio.sleep(2)
            second = await self._marker_snapshot()
            if await self._restricted():
                return self._failure(ProbeStatus.HTTP_ERROR, "Access restriction while rendering product")
            if first is None or first != second:
                return self._failure(ProbeStatus.UNRECOGNIZED_PRODUCT,
                                     "Store, product or seller not confirmed, or marker snapshots disagree")
            return RegionalResult(ProbeStatus.PARSED, code, second)
        except Exception as exc:
            return self._failure(ProbeStatus.HTTP_ERROR if self._blocked else ProbeStatus.REQUEST_FAILED,
                                 f"{type(exc).__name__} during browser step")


async def watch_bestbuy_regions(adapters: list[BestBuyRegionalBrowserAdapter], notifier: PushoverClient | None,
                                *, interval_seconds: int, high_priority: bool = False,
                                checks: int | None = None) -> int:
    validate_interval(Vendor.BESTBUY, interval_seconds)
    if not adapters:
        raise ValueError("At least one Best Buy store is required")
    episodes = [ListingEpisode() for _ in adapters]
    completed = 0

    async def probe(index: int) -> tuple[int, RegionalResult]:
        return index, await adapters[index].probe_region()

    while checks is None or completed < checks:
        count = len(adapters) if checks is None else min(len(adapters), checks - completed)
        tasks = [asyncio.create_task(probe(index)) for index in range(count)]
        results: dict[int, RegionalResult] = {}
        try:
            for finished in asyncio.as_completed(tasks):
                index, result = await finished
                adapter = adapters[index]
                print(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} Best Buy ZIP {adapter.zip_code} "
                      f"({adapter.store}): {result.page_signal.value}; request: {result.status.value}; "
                      f"missing markers: {', '.join(result.missing) if result.missing else 'none' if result.missing == () else 'unknown'}",
                      flush=True)
                if result.status is not ProbeStatus.PARSED or result.page_signal is PageSignal.UNKNOWN:
                    print(f"Failed phase: {result.phase or 'unknown'}; HTTP: {result.http_status or 'n/a'}; "
                          f"detail: {result.detail or 'unknown'}; access/throttling statuses: "
                          f"{result.blocked_response_statuses or 'none observed'}", flush=True)
                    print("Stopped all regions; no automatic retry or alternate access.", flush=True)
                    return 1
                results[index] = result
        finally:
            # A blocked/failed region or cancellation ends the whole cycle.
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        # Only notify after the concurrent cycle has been validated. Each region
        # owns its episode latch, and notification delivery remains serial.
        for index, result in sorted(results.items()):
            adapter = adapters[index]
            if notifier is not None and episodes[index].observe(result.page_signal):
                delivery = await notifier.send(listing_notification(
                    "Best Buy", LISTING.url, "possible restock", location=adapter.zip_code,
                    details=(f"Store: {adapter.store}", f"Missing markers: {', '.join(result.missing or ())}"),
                    high_priority=high_priority,
                ))
                if not delivery.accepted:
                    print("Pushover delivery not confirmed. Stopped.", flush=True)
                    return 1
                print("Restock advisory accepted by Pushover.", flush=True)
        completed += count
        if checks is None or completed < checks:
            await asyncio.sleep(interval_seconds)
    return 0
