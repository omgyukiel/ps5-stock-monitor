"""One-shot, read-only Best Buy rendered-page feasibility diagnostic."""

import asyncio
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from ..models import Vendor
from ..policy import LISTINGS
from .public_page import ProbeStatus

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


class BestBuyBrowserAdapter:
    def __init__(self, page: "Page"):
        self._page = page
        self._blocked: set[int] = set()
        self._page.on("response", self._observe_response)

    def _observe_response(self, response: "Response") -> None:
        try:
            host = urlsplit(response.url).hostname or ""
            if (host == "bestbuy.com" or host.endswith(".bestbuy.com")) and response.request.resource_type in {"fetch", "xhr"}:
                if response.status in (401, 403, 429):
                    self._blocked.add(response.status)
        except Exception:
            pass  # Never expose raw network metadata in a diagnostic.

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
