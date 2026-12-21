"""Offline comparison of user-supplied, sanitized availability samples.

This is not a retailer adapter. It makes no requests and cannot produce an
inventory observation or alert. The observed response does not verify the ZIP,
the fulfillment method, or the actual ability to order the item.
"""

from dataclasses import dataclass, field
from enum import StrEnum

from .policy import LISTINGS
from .models import Vendor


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
    """Interpret the two observed offline specimens, not a live stock state.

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
