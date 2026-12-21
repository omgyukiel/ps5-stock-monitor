"""Experimental Costco inventory signal; no location or checkout guarantees."""

import json
from dataclasses import dataclass

import httpx

from ..costco_sample_analysis import SampleReason, SampleSignal, analyze_sample
from ..models import Availability, Vendor
from ..policy import LISTINGS
from .public_page import PageSignal, ProbeStatus


LISTING = LISTINGS[Vendor.COSTCO]
INVENTORY_URL = "https://www.costco.com/AjaxSCInventoryUpdate"
WAREHOUSE_NO = "847"
MAX_JSON_BYTES = 64 * 1024


@dataclass(frozen=True)
class CostcoInventoryResult:
    status: ProbeStatus
    availability: Availability = Availability.UNKNOWN
    http_status: int | None = None
    reason: SampleReason | None = None

    @property
    def page_signal(self) -> PageSignal:
        """Translate validated stock signals into the existing notification gate."""
        if self.status is ProbeStatus.PARSED:
            if self.availability is Availability.IN_STOCK:
                return PageSignal.POSSIBLE_RESTOCK
            if self.availability is Availability.OUT_OF_STOCK:
                return PageSignal.UNAVAILABLE_INDICATOR
        return PageSignal.UNKNOWN


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("Nonstandard JSON constant")


class CostcoInventoryAdapter:
    """One bounded GET per probe using an injected, reusable HTTPX client."""

    def __init__(self, client: httpx.AsyncClient, client_id: str):
        if not isinstance(client_id, str) or not client_id.strip():
            raise ValueError("A permitted Costco inventory client ID is required")
        self._client = client
        self._client_id = client_id.strip()

    async def probe(self) -> CostcoInventoryResult:
        try:
            async with self._client.stream(
                "GET", INVENTORY_URL,
                params={"itemNumber": LISTING.product_id, "warehouseNo": WAREHOUSE_NO,
                        "clientId": self._client_id},
                headers={"Accept": "application/json", "User-Agent": "ps5-stock-monitor/0.1"},
                follow_redirects=False, timeout=httpx.Timeout(15.0, connect=5.0),
            ) as response:
                code = response.status_code
                if code != 200:
                    return CostcoInventoryResult(ProbeStatus.HTTP_ERROR, http_status=code)
                media_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if media_type != "application/json" and not media_type.endswith("+json"):
                    return CostcoInventoryResult(ProbeStatus.NON_JSON, http_status=code)
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=MAX_JSON_BYTES):
                    if len(body) + len(chunk) > MAX_JSON_BYTES:
                        return CostcoInventoryResult(ProbeStatus.RESPONSE_TOO_LARGE, http_status=code)
                    body.extend(chunk)
        except httpx.RequestError:
            return CostcoInventoryResult(ProbeStatus.REQUEST_FAILED)

        try:
            payload = json.loads(body, object_pairs_hook=_unique_keys, parse_constant=_reject_constant)
        except (ValueError, RecursionError):
            return CostcoInventoryResult(ProbeStatus.INVALID_JSON, http_status=code)

        # The observed schema and flags are an acceptance boundary, not a
        # documented interpretation of the warehouse or fulfillment center.
        analysis = analyze_sample(payload)
        if analysis.signal is SampleSignal.UNKNOWN:
            return CostcoInventoryResult(ProbeStatus.INVALID_INVENTORY, http_status=code,
                                         reason=analysis.reason)
        availability = (Availability.IN_STOCK if analysis.signal is SampleSignal.REPORTED_AVAILABLE
                        else Availability.OUT_OF_STOCK)
        return CostcoInventoryResult(ProbeStatus.PARSED, availability, code, analysis.reason)
