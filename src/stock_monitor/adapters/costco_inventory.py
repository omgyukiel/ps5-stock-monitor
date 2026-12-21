"""Experimental Costco inventory signal; no location or checkout guarantees."""

from dataclasses import dataclass, field
from enum import StrEnum

import httpx

from ..models import Availability, Vendor
from ..policy import LISTINGS
from .inventory_json import fetch_inventory_json
from ..signals import PageSignal, ProbeStatus


LISTING = LISTINGS[Vendor.COSTCO]
INVENTORY_URL = "https://www.costco.com/AjaxSCInventoryUpdate"
WAREHOUSE_NO = "847"
MAX_JSON_BYTES = 64 * 1024


class SampleSignal(StrEnum):
    REPORTED_AVAILABLE = "reported_available"
    REPORTED_UNAVAILABLE = "reported_unavailable"
    UNKNOWN = "unknown"


class SampleReason(StrEnum):
    REPORTED_BOOLEAN_ONLY = "reported_boolean_only"
    UNRECOGNIZED_SHAPE = "unrecognized_shape"
    WRONG_ITEM = "wrong_item"
    ERROR_OR_MISSING_ERROR_FIELD = "error_or_missing_error_field"
    UNVALIDATED_FLAGS = "unvalidated_flags"
    INVALID_BOOLEAN = "invalid_boolean"


@dataclass(frozen=True)
class SampleAnalysis:
    signal: SampleSignal
    reason: SampleReason
    location_verified: bool = field(default=False, init=False)
    standard_delivery_verified: bool = field(default=False, init=False)


def analyze_sample(
    payload: object, *, expected_item: str = LISTINGS[Vendor.COSTCO].product_id,
) -> SampleAnalysis:
    """Validate the observed inventory response schema without inferring fulfillment.

    Do not infer documented meanings from the undocumented flags. A changed
    flag is outside the two observed cases and is treated as unknown. Numeric
    internal identifiers, including fulfillment-center identifiers, are not
    retained or interpreted as location evidence.
    """
    if not isinstance(payload, dict) or payload.get("viewTaskName") != "AjaxActionResponse":
        return SampleAnalysis(SampleSignal.UNKNOWN, SampleReason.UNRECOGNIZED_SHAPE)
    if payload.get("itemNumber") != expected_item:
        return SampleAnalysis(SampleSignal.UNKNOWN, SampleReason.WRONG_ITEM)
    if not isinstance(payload.get("errorParam"), dict) or payload["errorParam"]:
        return SampleAnalysis(SampleSignal.UNKNOWN, SampleReason.ERROR_OR_MISSING_ERROR_FIELD)
    if payload.get("backorderType") != "0" or payload.get("inventoryFlag") != "0":
        return SampleAnalysis(SampleSignal.UNKNOWN, SampleReason.UNVALIDATED_FLAGS)
    availability = payload.get("isAvailable")
    if type(availability) is not bool:
        return SampleAnalysis(SampleSignal.UNKNOWN, SampleReason.INVALID_BOOLEAN)
    signal = SampleSignal.REPORTED_AVAILABLE if availability else SampleSignal.REPORTED_UNAVAILABLE
    return SampleAnalysis(signal, SampleReason.REPORTED_BOOLEAN_ONLY)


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


class CostcoInventoryAdapter:
    """One bounded GET per probe using an injected, reusable HTTPX client."""

    def __init__(self, client: httpx.AsyncClient, client_id: str):
        if not isinstance(client_id, str) or not client_id.strip():
            raise ValueError("A permitted Costco inventory client ID is required")
        self._client = client
        self._client_id = client_id.strip()

    async def probe(self) -> CostcoInventoryResult:
        # Costco's observed JSON is mislabeled text/html; accept that label
        # only for this source, while still validating the complete body.
        fetched = await fetch_inventory_json(
            self._client, INVENTORY_URL, max_bytes=MAX_JSON_BYTES, allow_html_label=True,
            params={"itemNumber": LISTING.product_id, "warehouseNo": WAREHOUSE_NO,
                    "clientId": self._client_id},
        )
        code = fetched.http_status
        if fetched.status is not ProbeStatus.PARSED:
            return CostcoInventoryResult(fetched.status, http_status=code)

        # The observed schema and flags are an acceptance boundary, not a
        # documented interpretation of the warehouse or fulfillment center.
        analysis = analyze_sample(fetched.payload)
        if analysis.signal is SampleSignal.UNKNOWN:
            return CostcoInventoryResult(ProbeStatus.INVALID_INVENTORY, http_status=code,
                                         reason=analysis.reason)
        availability = (Availability.IN_STOCK if analysis.signal is SampleSignal.REPORTED_AVAILABLE
                        else Availability.OUT_OF_STOCK)
        return CostcoInventoryResult(ProbeStatus.PARSED, availability, code, analysis.reason)
