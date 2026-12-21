"""Normalized inventory evidence; independent of transport and alert delivery."""

from datetime import datetime, timezone
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator


class Vendor(StrEnum):
    BESTBUY = "bestbuy"
    TARGET = "target"
    COSTCO = "costco"
    PLAYSTATION = "playstation"


class Availability(StrEnum):
    IN_STOCK = "in_stock"
    OUT_OF_STOCK = "out_of_stock"
    UNKNOWN = "unknown"


class Fulfillment(StrEnum):
    SHIPPING = "shipping"
    PICKUP = "pickup"
    ONLINE_UNSPECIFIED = "online_unspecified"


class InventoryKey(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    vendor: Vendor
    product_id: str = Field(min_length=1, max_length=100)
    fulfillment: Fulfillment
    # ZIP or "US" for verified shipping; retailer store ID for pickup.
    # No location for a generic online-availability signal.
    location_id: str | None = Field(default=None, repr=False, max_length=100)

    @model_validator(mode="after")
    def validate_location(self):
        if self.fulfillment is Fulfillment.ONLINE_UNSPECIFIED:
            if self.location_id is not None:
                raise ValueError("Generic online availability has no fulfillment location")
        elif not self.location_id or not self.location_id.strip():
            raise ValueError("Shipping and pickup require an explicit location")
        return self


class StockObservation(BaseModel):
    """Typed facts, not a guarantee that checkout will succeed.

    Unknown boolean evidence is represented by None rather than False.
    No raw API payload, request URL, or secret is stored in the observation.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: InventoryKey
    availability: Availability
    observed_at: datetime
    correct_product: StrictBool | None = None
    first_party: StrictBool | None = None
    new_condition: StrictBool | None = None
    fulfillment_verified: StrictBool = False
    price: Decimal | None = Field(default=None, gt=0, decimal_places=2, allow_inf_nan=False)
    currency: Literal["USD"] = "USD"
    pickup_region_zip: str | None = Field(
        default=None, repr=False, pattern=r"^[0-9]{5}$"
    )
    pickup_distance_miles: Decimal | None = Field(
        default=None, ge=0, allow_inf_nan=False, repr=False
    )

    @field_validator("price", "pickup_distance_miles", mode="before")
    @classmethod
    def reject_boolean_numbers(cls, value):
        if isinstance(value, bool):
            raise ValueError("Expected a number, not a boolean")
        return value

    @field_validator("observed_at")
    @classmethod
    def timezone_required(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Observation timestamp must be timezone-aware")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def pickup_evidence_scope(self):
        if self.key.fulfillment is not Fulfillment.PICKUP and (
            self.pickup_region_zip is not None or self.pickup_distance_miles is not None
        ):
            raise ValueError("Pickup details belong only to pickup observations")
        return self
