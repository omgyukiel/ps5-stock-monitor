"""Experimental pickup-only Target inventory signal for explicitly permitted access."""

import re
from dataclasses import dataclass

import httpx

from ..models import Availability, Vendor
from ..policy import LISTINGS
from .inventory_json import fetch_inventory_json
from .public_page import PageSignal, ProbeStatus


LISTING = LISTINGS[Vendor.TARGET]
INVENTORY_URL = "https://redsky.target.com/redsky_aggregations/v1/web/fiats_v1"
RADIUS_MILES = 50
STORE_LIMIT = 20
MAX_JSON_BYTES = 1024 * 1024


@dataclass(frozen=True)
class TargetInventoryResult:
    status: ProbeStatus
    search_zip: str
    http_status: int | None = None
    location_count: int | None = None

    @property
    def availability(self) -> Availability:
        if self.status is ProbeStatus.PARSED and self.location_count is not None:
            return Availability.IN_STOCK if self.location_count else Availability.OUT_OF_STOCK
        return Availability.UNKNOWN

    @property
    def page_signal(self) -> PageSignal:
        return {Availability.IN_STOCK: PageSignal.POSSIBLE_RESTOCK,
                Availability.OUT_OF_STOCK: PageSignal.UNAVAILABLE_INDICATOR,
                Availability.UNKNOWN: PageSignal.UNKNOWN}[self.availability]


def parse_location_count(payload: object) -> int | None:
    if not isinstance(payload, dict) or payload.get("errors") or payload.get("error"):
        return None
    data = payload.get("data")
    fiats = data.get("fulfillment_fiats") if isinstance(data, dict) else None
    if not isinstance(fiats, dict) or fiats.get("product_id") != LISTING.product_id:
        return None
    product = fiats.get("product")
    if not isinstance(product, dict) or product.get("tcin") != LISTING.product_id:
        return None
    locations = fiats.get("locations")
    if not isinstance(locations, list) or len(locations) > STORE_LIMIT:
        return None
    seen = set()
    for location in locations:
        if not isinstance(location, dict):
            return None
        store_id = location.get("location_id")
        if not isinstance(store_id, str) or not store_id.strip() or store_id in seen:
            return None
        seen.add(store_id)
    # Per the experiment, a nonempty valid available-stores array is the
    # signal, not verified pickup eligibility or an item quantity per store.
    return len(locations)


class TargetInventoryAdapter:
    def __init__(self, client: httpx.AsyncClient, api_key: str, visitor_id: str):
        if not api_key.strip() or not visitor_id.strip():
            raise ValueError("Permitted Target inventory key and visitor ID are required")
        self._client, self._key, self._visitor_id = client, api_key, visitor_id

    async def probe(self, search_zip: str) -> TargetInventoryResult:
        if re.fullmatch(r"[0-9]{5}", search_zip) is None:
            raise ValueError("Expected a five-digit search ZIP")
        fetched = await fetch_inventory_json(
            self._client, INVENTORY_URL, max_bytes=MAX_JSON_BYTES,
            params={"key": self._key, "tcin": LISTING.product_id, "nearby": search_zip,
                    "radius": str(RADIUS_MILES), "limit": str(STORE_LIMIT),
                    "include_only_available_stores": "true", "requested_quantity": "1",
                    "visitor_id": self._visitor_id, "channel": "WEB", "page": f"/p/A-{LISTING.product_id}"},
        )
        if fetched.status is not ProbeStatus.PARSED:
            return TargetInventoryResult(fetched.status, search_zip, fetched.http_status)
        count = parse_location_count(fetched.payload)
        if count is None:
            return TargetInventoryResult(ProbeStatus.INVALID_INVENTORY, search_zip, fetched.http_status)
        return TargetInventoryResult(ProbeStatus.PARSED, search_zip, fetched.http_status, count)
