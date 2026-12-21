"""Experimental read-only public PlayStation Direct listing diagnostic.

Not a shipping-inventory API. No authentication, private endpoints, browser
impersonation, challenge solving or automatic retries. Scheduling is separate.
"""

import json
import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import StrEnum
from html.parser import HTMLParser

import httpx

from ..models import Availability, Fulfillment, InventoryKey, StockObservation, Vendor
from ..policy import LISTINGS

LISTING = LISTINGS[Vendor.PLAYSTATION]
MAX_HTML_BYTES = 4 * 1024 * 1024
USER_AGENT = "ps5-stock-monitor/0.1 (personal listing monitor)"
_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())


class ProbeStatus(StrEnum):
    PARSED = "parsed"
    HTTP_ERROR = "http_error"
    REQUEST_FAILED = "request_failed"
    NON_HTML = "non_html"
    RESPONSE_TOO_LARGE = "response_too_large"
    UNRECOGNIZED_PRODUCT = "unrecognized_product"


class PageSignal(StrEnum):
    POSSIBLE_RESTOCK = "possible_restock"
    UNAVAILABLE_INDICATOR = "unavailable_indicator"
    CONFLICTING = "conflicting"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class PlayStationProbeResult:
    status: ProbeStatus
    observation: StockObservation
    http_status: int | None = None
    # Raw HTML clues, not independent proof of actual ordering availability.
    restock_marker: bool = False
    cart_button_marker: bool = False
    structured_offer_count: int = 0
    product_section_matched: bool = False
    scoped_unavailable_marker: bool = False
    scoped_cart_marker: bool = False
    page_signal: PageSignal = PageSignal.UNKNOWN


def _normalize(value: str) -> str:
    return " ".join(
        unicodedata.normalize("NFKC", value.replace("®", "").replace("™", ""))
        .casefold().split()
    )


def _product_name_matches(value: object) -> bool:
    return isinstance(value, str) and _normalize(value) == "playstation5 console - 1 tb"


class _ListingHTML(HTMLParser):
    """Collect narrow HTML evidence, excluding script/style text from page clues."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.headings: list[str] = []
        self.buttons: list[str] = []
        self.text: list[str] = []
        self.json_ld: list[str] = []
        self._stack: list[tuple[str, bool]] = []
        self._heading: list[str] | None = None
        self._button: list[str] | None = None
        self._script: list[str] | None = None
        self.scoped_text: list[str] = []
        self.scoped_buttons: list[str] = []
        self.scope_count = 0
        self._scope_active = False
        self._button_tag: str | None = None
        self._button_scoped = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        blocked = (
            (self._stack and self._stack[-1][1])
            or tag in {"head", "script", "style", "template", "noscript", "svg"}
            or "hidden" in attrs
            or (attrs.get("aria-hidden") or "").lower() == "true"
            or bool(re.search(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", attrs.get("style") or "", re.I))
        )
        if tag == "script" and (attrs.get("type") or "").lower() == "application/ld+json":
            self._script = []
        if not blocked:
            if tag in {"h1", "h2", "footer"}:
                self._scope_active = False
            if tag == "h1":
                self._heading = []
            is_control = tag == "button" or (tag == "a" and attrs.get("role") == "button")
            if is_control and "disabled" not in attrs and (attrs.get("aria-disabled") or "").lower() != "true":
                self._button = []
                self._button_tag = tag
                self._button_scoped = self._scope_active
        if tag not in _VOID:
            self._stack.append((tag, bool(blocked)))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_data(self, data):
        if self._script is not None:
            self._script.append(data)
        if self._stack and self._stack[-1][1]:
            return
        self.text.append(data)
        if self._scope_active:
            self.scoped_text.append(data)
        if self._heading is not None:
            self._heading.append(data)
        if self._button is not None:
            self._button.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._script is not None:
            self.json_ld.append("".join(self._script))
            self._script = None
        if tag == "h1" and self._heading is not None:
            heading = "".join(self._heading)
            self.headings.append(heading)
            self._heading = None
            if _product_name_matches(heading):
                self.scope_count += 1
                self._scope_active = True
        if tag == self._button_tag and self._button is not None:
            label = "".join(self._button)
            self.buttons.append(label)
            if self._button_scoped and self._scope_active:
                self.scoped_buttons.append(label)
            self._button = None
            self._button_tag = None
        if tag in {"main", "body"}:
            self._scope_active = False
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] == tag:
                del self._stack[index:]
                break


def _schema_term(value: object, term: str) -> bool:
    return isinstance(value, str) and value in (
        term, f"https://schema.org/{term}", f"http://schema.org/{term}"
    )


def _nodes(root: object):
    """Support common top-level JSON-LD objects, arrays and @graph containers."""
    pending = [root]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(node)
        elif isinstance(node, dict):
            yield node
            graph = node.get("@graph")
            if isinstance(graph, (list, dict)):
                pending.append(graph)


def _offer_states(documents: list[str]) -> list[Availability]:
    states = []
    for document in documents:
        try:
            root = json.loads(document)
        except (ValueError, RecursionError):
            continue
        for node in _nodes(root):
            types = node.get("@type")
            types = types if isinstance(types, list) else [types]
            if not any(_schema_term(item, "Product") for item in types):
                continue
            if not _product_name_matches(node.get("name")):
                continue
            product_url = node.get("url")
            if product_url is not None and product_url != LISTING.url:
                continue
            offers = node.get("offers")
            offers = offers if isinstance(offers, list) else [offers]
            for offer in offers:
                if not isinstance(offer, dict):
                    continue
                offer_url = offer.get("url", product_url)
                if offer_url != LISTING.url:
                    continue
                condition = offer.get("itemCondition")
                if condition is not None and not _schema_term(condition, "NewCondition"):
                    continue
                availability = offer.get("availability")
                if _schema_term(availability, "InStock"):
                    states.append(Availability.IN_STOCK)
                elif any(_schema_term(availability, term) for term in ("OutOfStock", "SoldOut")):
                    states.append(Availability.OUT_OF_STOCK)
                else:
                    states.append(Availability.UNKNOWN)
    return states


def _observation(*, availability=Availability.UNKNOWN, identified=False):
    return StockObservation(
        key=InventoryKey(
            vendor=Vendor.PLAYSTATION, product_id=LISTING.product_id,
            fulfillment=Fulfillment.ONLINE_UNSPECIFIED,
        ),
        availability=availability, observed_at=datetime.now(timezone.utc),
        correct_product=True if identified else None,
        # The pinned official storefront, after matching its product identity.
        first_party=True if identified else None,
        new_condition=True if identified else None,
        fulfillment_verified=False,
    )


def parse_listing(html: str) -> PlayStationProbeResult:
    parser = _ListingHTML()
    try:
        parser.feed(html)
        parser.close()
    except (ValueError, AssertionError):
        return PlayStationProbeResult(ProbeStatus.UNRECOGNIZED_PRODUCT, _observation())
    text = _normalize(" ".join(parser.text))
    restock = "regularly restocking this item" in text
    cart = any(_normalize(button) == "add to cart" for button in parser.buttons)
    identified = (
        any(_product_name_matches(heading) for heading in parser.headings)
        and "this console has a disc drive" in text
    )
    if not identified:
        return PlayStationProbeResult(ProbeStatus.UNRECOGNIZED_PRODUCT, _observation())

    scoped_text = _normalize(" ".join(parser.scoped_text))
    scope_matched = parser.scope_count == 1 and "this console has a disc drive" in scoped_text
    unavailable = scope_matched and (
        "regularly restocking this item" in scoped_text
        or "currently unavailable" in scoped_text
    )
    scoped_cart = scope_matched and any(
        _normalize(button) == "add to cart" for button in parser.scoped_buttons
    )
    states = _offer_states(parser.json_ld)
    availability = Availability.UNKNOWN
    if states and len(set(states)) == 1:
        availability = states[0]
        # Static HTML can contain multiple UI states or unrelated cart widgets.
        # Do not turn conflicting clues into a positive or negative observation.
        if (availability is Availability.IN_STOCK and (unavailable or restock)) or (
            availability is Availability.OUT_OF_STOCK and scoped_cart
        ):
            availability = Availability.UNKNOWN

    # The independent page signal deliberately does not upgrade HTML clues
    # into a StockObservation with verified stock or fulfillment.
    schema_positive = Availability.IN_STOCK in states
    schema_negative = Availability.OUT_OF_STOCK in states
    positive = scoped_cart or schema_positive
    negative = unavailable or schema_negative or (schema_positive and restock)
    if positive and negative:
        signal = PageSignal.CONFLICTING
    elif states and (len(set(states)) > 1 or Availability.UNKNOWN in states):
        signal = PageSignal.UNKNOWN
    elif positive:
        signal = PageSignal.POSSIBLE_RESTOCK
    elif negative:
        signal = PageSignal.UNAVAILABLE_INDICATOR
    else:
        signal = PageSignal.UNKNOWN

    return PlayStationProbeResult(
        ProbeStatus.PARSED, _observation(availability=availability, identified=True),
        restock_marker=restock, cart_button_marker=cart, structured_offer_count=len(states),
        product_section_matched=scope_matched, scoped_unavailable_marker=unavailable,
        scoped_cart_marker=scoped_cart, page_signal=signal,
    )


class PlayStationAdapter:
    """One public product URL, one GET, bounded response size, no retries."""

    def __init__(self, client: httpx.AsyncClient):
        self._client = client

    async def probe(self) -> PlayStationProbeResult:
        try:
            async with self._client.stream(
                "GET", LISTING.url, follow_redirects=False,
                headers={"User-Agent": USER_AGENT, "Accept": "text/html"},
                timeout=httpx.Timeout(15.0, connect=5.0),
            ) as response:
                code = response.status_code
                if code != 200:
                    return PlayStationProbeResult(ProbeStatus.HTTP_ERROR, _observation(), code)
                content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if content_type != "text/html":
                    return PlayStationProbeResult(ProbeStatus.NON_HTML, _observation(), code)
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=65536):
                    if len(body) + len(chunk) > MAX_HTML_BYTES:
                        return PlayStationProbeResult(
                            ProbeStatus.RESPONSE_TOO_LARGE, _observation(), code
                        )
                    body.extend(chunk)
                result = parse_listing(body.decode("utf-8", errors="replace"))
                return replace(result, http_status=code)
        except httpx.RequestError:
            return PlayStationProbeResult(ProbeStatus.REQUEST_FAILED, _observation())
