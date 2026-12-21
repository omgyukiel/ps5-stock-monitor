"""One-shot, read-only Best Buy rendered-page feasibility diagnostic."""

import asyncio
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from ..models import Vendor
from ..policy import LISTINGS
from ..signals import PageSignal, ProbeStatus

if TYPE_CHECKING:
    from playwright.async_api import Page, Response


LISTING = LISTINGS[Vendor.BESTBUY]
_ACCESS_MARKERS = re.compile(r"access denied|request blocked|verify (?:that )?you are human|are you a robot|unusual traffic|security check", re.I)
_PRODUCT_MARKERS = re.compile(r"playstation\s*®?\s*5|\bps5\b", re.I)
_PRICE = re.compile(r"\$\d{1,4}(?:,\d{3})?\.\d{2}\b")


def matches_listing(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return (parts.scheme == "https" and parts.hostname == "www.bestbuy.com"
                and parts.port in (None, 443) and not parts.username and not parts.password
                and parts.path.rstrip("/").endswith(f"/sku/{LISTING.product_id}"))
    except ValueError:
        return False


@dataclass(frozen=True)
class BestBuyBrowserResult:
    status: ProbeStatus
    http_status: int | None = None
    product_heading: bool = False
    first_party_marker: bool = False
    price_marker: bool = False
    add_to_cart_controls: int = 0
    unavailable_marker: bool = False
    shipping_marker: bool = False
    pickup_marker: bool = False
    location_marker: bool = False
    blocked_response_statuses: tuple[int, ...] = ()


class BrowserAccess:
    """Collect first-party access/throttling responses for one isolated page."""

    def __init__(self, page):
        self.blocked: set[int] = set()
        page.on("response", self.observe_response)

    def observe_response(self, response: "Response") -> None:
        try:
            host = urlsplit(response.url).hostname or ""
            if (host == "bestbuy.com" or host.endswith(".bestbuy.com")) and response.request.resource_type in {"fetch", "xhr"}:
                if response.status in (401, 403, 429):
                    self.blocked.add(response.status)
        except Exception:
            pass  # Never expose raw network metadata in a diagnostic.


class BestBuyBrowserAdapter:
    def __init__(self, page: "Page"):
        self._page = page
        self._access = BrowserAccess(page)

    @property
    def _blocked(self):
        return self._access.blocked

    async def probe(self) -> BestBuyBrowserResult:
        code = None
        try:
            response = await self._page.goto(LISTING.url, wait_until="domcontentloaded", timeout=30_000)
            code = response.status if response is not None else None
            if code != 200 or self._blocked:
                return BestBuyBrowserResult(ProbeStatus.HTTP_ERROR if code is not None else ProbeStatus.REQUEST_FAILED,
                                            code, blocked_response_statuses=tuple(sorted(self._blocked)))
            if not matches_listing(self._page.url):
                return BestBuyBrowserResult(ProbeStatus.UNRECOGNIZED_PRODUCT, code)
            # Allow ordinary storefront rendering to settle. No retries,
            # scripted requests, location changes or user interaction.
            await asyncio.sleep(5)
            text = await self._page.locator("body").inner_text(timeout=5_000)
            title = await self._page.title()
            if self._blocked or _ACCESS_MARKERS.search(title) or _ACCESS_MARKERS.search(text):
                return BestBuyBrowserResult(ProbeStatus.HTTP_ERROR, code, blocked_response_statuses=tuple(sorted(self._blocked)))
            if not matches_listing(self._page.url):
                return BestBuyBrowserResult(ProbeStatus.UNRECOGNIZED_PRODUCT, code)
            headings = await self._page.get_by_role("heading", level=1).all_inner_texts()
            identified = any(_PRODUCT_MARKERS.search(heading) and "slim" in heading.casefold() for heading in headings)
            if not identified:
                return BestBuyBrowserResult(ProbeStatus.UNRECOGNIZED_PRODUCT, code)
            cart = await self._page.get_by_role("button", name=re.compile(r"^add to cart$", re.I)).count()
            # These are page-wide clues, not offer-scoped stock evidence.
            if self._blocked:
                return BestBuyBrowserResult(ProbeStatus.HTTP_ERROR, code, blocked_response_statuses=tuple(sorted(self._blocked)))
            return BestBuyBrowserResult(
                ProbeStatus.PARSED, code, product_heading=True,
                first_party_marker=bool(re.search(r"sold (?:and shipped )?by\s+best buy", text, re.I)),
                price_marker=bool(_PRICE.search(text)), add_to_cart_controls=cart,
                unavailable_marker=bool(re.search(r"sold out|out of stock|currently unavailable", text, re.I)),
                shipping_marker=bool(re.search(r"shipping|ship to|delivery", text, re.I)),
                pickup_marker=bool(re.search(r"pickup|pick up", text, re.I)),
                location_marker=bool(re.search(r"zip code|change store|your store|ship to", text, re.I)),
            )
        except Exception:
            return BestBuyBrowserResult(ProbeStatus.REQUEST_FAILED, code, blocked_response_statuses=tuple(sorted(self._blocked)))


STORE_LOCATOR = "https://www.bestbuy.com/site/store-locator"
SKU = LISTING.product_id
_STORE_DISTANCE = re.compile(r"\b\d+(?:\.\d+)?\s+(?:miles?|mi)\s+away\b", re.I)
_STORE_RESULT_CHECKS = 16
_STORE_STABLE_CHECKS = 3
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


class BestBuyRegionalBrowserAdapter:
    """One selected store per signed-out context. No account or purchase actions."""

    def __init__(self, page, zip_code: str, store: str | None = None, *, context=None):
        self._page = page
        self._access = BrowserAccess(page) if page is not None else None
        self._context = context
        self.zip_code = zip_code
        self._requested_store = store
        self.store = store or "not selected"
        self._selected = False
        self._phase = "not_started"
        self._http_status = None

    @property
    def _blocked(self):
        return self._access.blocked if self._access else set()

    def _failure(self, status: ProbeStatus, detail: str) -> RegionalResult:
        return RegionalResult(status, self._http_status, phase=self._phase, detail=detail,
                              blocked_response_statuses=tuple(sorted(self._blocked)))

    def _store_header(self):
        return self._page.get_by_role("button", name=f"Your Store: {self.store}", exact=True)

    async def _restricted(self) -> bool:
        return bool(self._blocked or _ACCESS_MARKERS.search(await self._page.title())
                    or _ACCESS_MARKERS.search(await self._page.locator("body").inner_text(timeout=5000)))

    def _visible_store_cards(self):
        return self._page.locator(".shop-location-card").filter(visible=True)

    async def _store_snapshot(self) -> tuple[tuple[str, str], ...] | None:
        """Read only displayed store identities/distances in DOM order.

        The heading can change before the cards do. Include the displayed
        distance, since overlapping ZIP searches may have the same store names.
        Read rows atomically to avoid mixing identities and distances if the
        locator updates in between separate DOM reads.
        """
        rows = await self._visible_store_cards().evaluate_all(
            """cards => cards.map(card => [
                card.querySelector('h2, [role="heading"][aria-level="2"]')?.innerText ?? '',
                card.innerText
            ])"""
        )
        snapshot = []
        for name, text in rows:
            name = " ".join(name.split())
            distance = _STORE_DISTANCE.search(text)
            if not name or distance is None:
                return None
            snapshot.append((name, " ".join(distance.group().lower().split())))
        return tuple(snapshot)

    async def _wait_for_store_results(self, results, invalid, before, already_matching):
        """Wait for refreshed, settled cards after the single ZIP submission."""
        previous = None
        stable = 0
        for attempt in range(_STORE_RESULT_CHECKS):
            if await self._restricted():
                return self._failure(ProbeStatus.HTTP_ERROR, "Access restriction during ZIP search")
            if await invalid.first.is_visible():
                return self._failure(ProbeStatus.REQUEST_FAILED, "Store locator rejected the ZIP input")
            current = await self._store_snapshot() if await results.is_visible() else None
            # When a different ZIP was displayed before Update, the old
            # nonempty cards are not evidence for the new ZIP, even when its
            # heading has appeared. No additional requests are made here.
            if current and (already_matching or current != before):
                stable = stable + 1 if current == previous else 1
                if stable >= _STORE_STABLE_CHECKS:
                    return current
            else:
                stable = 0
            previous = current if stable else None
            if attempt + 1 < _STORE_RESULT_CHECKS:
                await asyncio.sleep(1)
        return self._failure(ProbeStatus.REQUEST_FAILED,
                             "Store cards did not refresh and stabilize for the requested ZIP")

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
        results = page.get_by_role("heading", name=f"Stores Near {self.zip_code}", exact=True)
        self._phase = "store_initial_results"
        before = await self._store_snapshot()
        if before is None:
            return self._failure(ProbeStatus.REQUEST_FAILED, "Initial store cards could not be identified")
        already_matching = await results.is_visible()
        self._phase = "store_zip_input"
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
        invalid = page.get_by_text(re.compile(r"please enter (?:a )?valid zip\s*code", re.I)).filter(visible=True)
        refreshed = await self._wait_for_store_results(results, invalid, before, already_matching)
        if isinstance(refreshed, RegionalResult):
            return refreshed
        print(f"Best Buy ZIP {self.zip_code}: refreshed store results confirmed.", flush=True)
        self._phase = "store_card_lookup"
        names = tuple(name for name, distance in refreshed)
        self.store = self._requested_store or names[0]
        if names.count(self.store) != 1:
            return self._failure(ProbeStatus.REQUEST_FAILED, "Expected one matching store card")
        # Bind the click to the identity from the verified result list, not a
        # potentially different first DOM card if the page re-renders.
        card = self._visible_store_cards().filter(
            has=page.get_by_role("heading", name=self.store, exact=True))
        await card.wait_for(timeout=15_000)
        if (await card.count() != 1 or not await results.is_visible()
                or await self._store_snapshot() != refreshed):
            return self._failure(ProbeStatus.REQUEST_FAILED, "Store results changed before selection")
        print(f"Best Buy ZIP {self.zip_code}: selected candidate store: {self.store}", flush=True)
        if await self._restricted():
            return self._failure(ProbeStatus.HTTP_ERROR, "Access restriction on store results")
        if not await self._store_header().is_visible():
            self._phase = "store_select"
            await card.get_by_role("button", name="Make This Your Store", exact=True).click(timeout=10_000)
            self._phase = "store_confirmation"
            confirmation = page.get_by_text(f"{self.store} has been marked as your store", exact=True)
            # The toast may already exist in the DOM but be hidden. Select the
            # first *visible* match, not the first DOM match across both clues.
            # Never proceed merely because the store button was clicked.
            confirmed = confirmation.or_(self._store_header()).filter(visible=True)
            await confirmed.first.wait_for(timeout=15_000)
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
                self._page = await self._context.new_page()
                self._access = BrowserAccess(self._page)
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
