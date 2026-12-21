"""Experimental shipping-focused Costco public listing diagnostic.

A selected ZIP displayed by the page is compared locally to the configured ZIPs.
No location is sent to the retailer by this adapter.
"""

import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import StrEnum
from html.parser import HTMLParser

import httpx

from ..models import Availability, Fulfillment, InventoryKey, StockObservation, Vendor
from ..policy import LISTINGS
from .public_page import PageSignal, ProbeStatus, fetch_public_html

LISTING = LISTINGS[Vendor.COSTCO]
USER_AGENT = "ps5-stock-monitor/0.1 (personal listing monitor)"
MAX_HTML_BYTES = 8 * 1024 * 1024
PRODUCT_NAME = "Sony Playstation 5 Slim Disc Console and DualSense Controller Bundle"
_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())


def _normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text.replace("®", "").replace("™", "")).casefold().split())


class DeliveryClue(StrEnum):
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    CONFLICTING = "conflicting"
    UNKNOWN = "unknown"


class LocationMatch(StrEnum):
    CONFIGURED = "configured_region"
    OTHER = "other_region"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class CostcoProbeResult:
    status: ProbeStatus
    observation: StockObservation
    http_status: int | None = None
    product_section_matched: bool = False
    delivery_clue: DeliveryClue = DeliveryClue.UNKNOWN
    location_match: LocationMatch = LocationMatch.UNKNOWN
    warehouse_status_seen: bool = False
    cart_control_seen: bool = False
    page_signal: PageSignal = PageSignal.UNKNOWN


class _CostcoHTML(HTMLParser):
    """Collect the purchase section, not product reviews or related offers."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text: list[str] = []
        self.section_text: list[str] = []
        self.buttons: list[str] = []
        self.section_count = 0
        self._active = False
        self._stack: list[tuple[str, bool]] = []
        self._heading: list[str] | None = None
        self._heading_tag = ""
        self._control: list[str] | None = None
        self._control_tag = ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        hidden = bool(
            (self._stack and self._stack[-1][1])
            or tag in {"head", "script", "style", "template", "noscript", "svg"}
            or "hidden" in attrs or (attrs.get("aria-hidden") or "").lower() == "true"
            or re.search(r"display\s*:\s*none|visibility\s*:\s*hidden", attrs.get("style") or "", re.I)
        )
        if not hidden:
            if tag in {"h1", "h2", "h3"}:
                # A subordinate h3 may label a delivery method; only h1/h2 end
                # the purchase section.
                if tag in {"h1", "h2"}:
                    self._active = False
                self._heading = []
                self._heading_tag = tag
            if tag == "footer":
                self._active = False
            if self._active and (tag == "button" or (tag == "a" and attrs.get("role") == "button")):
                if "disabled" not in attrs and (attrs.get("aria-disabled") or "").lower() != "true":
                    self._control = []
                    self._control_tag = tag
        if tag not in _VOID:
            self._stack.append((tag, hidden))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_data(self, data):
        if self._stack and self._stack[-1][1]:
            return
        self.text.append(data)
        if self._heading is not None:
            self._heading.append(data)
        if self._active:
            if _normalize(data) in {"view product details", "product details", "member reviews"}:
                self._active = False
            else:
                self.section_text.append(data)
        if self._control is not None:
            self._control.append(data)

    def handle_endtag(self, tag):
        if tag == self._heading_tag and self._heading is not None:
            if _normalize("".join(self._heading)) == "how to get it":
                self.section_count += 1
                self._active = True
            self._heading = None
        if tag == self._control_tag and self._control is not None:
            if self._active:
                self.buttons.append(_normalize("".join(self._control)))
            self._control = None
        if tag in {"main", "body"}:
            self._active = False
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] == tag:
                del self._stack[index:]
                break


def _observation(identified=False):
    # Static page clues never assert address-specific availability or fulfillment.
    return StockObservation(
        key=InventoryKey(vendor=Vendor.COSTCO, product_id=LISTING.product_id,
                         fulfillment=Fulfillment.ONLINE_UNSPECIFIED),
        availability=Availability.UNKNOWN, observed_at=datetime.now(timezone.utc),
        correct_product=True if identified else None,
        first_party=True if identified else None,
        new_condition=True if identified else None,
        fulfillment_verified=False,
    )


def parse_listing(html: str, zip_codes: tuple[str, ...] = ()) -> CostcoProbeResult:
    parser = _CostcoHTML()
    try:
        parser.feed(html)
        parser.close()
    except (ValueError, AssertionError):
        return CostcoProbeResult(ProbeStatus.UNRECOGNIZED_PRODUCT, _observation())

    full_text = _normalize(" ".join(parser.text))
    identified = (
        _normalize(PRODUCT_NAME) in full_text
        and re.search(r"\bitem\s*(?:#|number\s*)?\s*" + LISTING.product_id + r"\b", full_text)
    )
    if not identified:
        return CostcoProbeResult(ProbeStatus.UNRECOGNIZED_PRODUCT, _observation())

    section = _normalize(" ".join(parser.section_text))
    matched = parser.section_count == 1
    zip_buttons = {control for control in parser.buttons if re.fullmatch(r"[0-9]{5}", control)}
    location = LocationMatch.UNKNOWN
    clue = DeliveryClue.UNKNOWN
    warehouse = matched and ("warehouse" in section or "in-warehouse" in section)
    cart = matched and any(control in {"add", "add to cart"} for control in parser.buttons)
    delivery_context = bool(re.search(r"\b(?:delivery|shipping|ship to)\b", section))
    if matched and len(zip_buttons) == 1:
        selected = next(iter(zip_buttons))
        if zip_codes:
            location = LocationMatch.CONFIGURED if selected in zip_codes else LocationMatch.OTHER
        # Match a status immediately following the ZIP control. Never treat a
        # warehouse stock message or an unrelated Add button as shipping.
        if delivery_context:
            statuses = set(re.findall(
                r"(?<![0-9])" + re.escape(selected)
                + r"(?![0-9])\s+(unavailable|available|out of stock|in stock)\b",
                section,
            ))
            positive = bool(statuses & {"available", "in stock"})
            negative = bool(statuses & {"unavailable", "out of stock"})
            if positive and negative:
                clue = DeliveryClue.CONFLICTING
            elif positive:
                clue = DeliveryClue.AVAILABLE
            elif negative:
                clue = DeliveryClue.UNAVAILABLE

    # No contextual ZIP/availability evidence -> unknown, even if the
    # warehouse portion of the page says In Stock or Unavailable.
    signal = {
        DeliveryClue.AVAILABLE: PageSignal.POSSIBLE_RESTOCK,
        DeliveryClue.UNAVAILABLE: PageSignal.UNAVAILABLE_INDICATOR,
        DeliveryClue.CONFLICTING: PageSignal.CONFLICTING,
        DeliveryClue.UNKNOWN: PageSignal.UNKNOWN,
    }[clue]
    return CostcoProbeResult(
        ProbeStatus.PARSED, _observation(True), product_section_matched=matched,
        delivery_clue=clue, location_match=location, warehouse_status_seen=warehouse,
        cart_control_seen=cart, page_signal=signal,
    )


class CostcoAdapter:
    """Public URL only; local ZIP metadata is never a request parameter."""

    def __init__(self, client: httpx.AsyncClient, zip_codes: tuple[str, ...] = ()):
        self._client = client
        self._zip_codes = zip_codes

    async def probe(self) -> CostcoProbeResult:
        fetched = await fetch_public_html(
            self._client, LISTING.url, user_agent=USER_AGENT, max_bytes=MAX_HTML_BYTES,
        )
        if fetched.html is None:
            return CostcoProbeResult(fetched.status, _observation(), fetched.http_status)
        return replace(parse_listing(fetched.html, self._zip_codes), http_status=fetched.http_status)
