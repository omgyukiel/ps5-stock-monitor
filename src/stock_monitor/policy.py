"""Conservative, deterministic purchase-alert eligibility."""

from dataclasses import dataclass
from enum import StrEnum

from .config import MonitorConfig
from .models import Availability, Fulfillment, StockObservation, Vendor


@dataclass(frozen=True)
class ProductListing:
    product_id: str
    url: str
    price_cap_required: bool


# Product identity and links are public and controlled by the application.
# A marketplace-provided URL cannot replace a pinned first-party link.
LISTINGS = {
    Vendor.BESTBUY: ProductListing(
        "6646419",
        "https://www.bestbuy.com/product/playstation-5-slim-console-1tb/JXHQ37TYLC/sku/6646419",
        True,
    ),
    Vendor.TARGET: ProductListing(
        "90188801", "https://www.target.com/p/playstation-5-console-slim/-/A-90188801", True
    ),
    Vendor.COSTCO: ProductListing(
        "1792105",
        "https://www.costco.com/p/-/Sony-Playstation-5-Slim-Disc-Console-and-DualSense-Controller-Bundle/1792105",
        False,
    ),
    Vendor.PLAYSTATION: ProductListing(
        "ps5-console-1tb",
        "https://direct.playstation.com/en-us/buy-consoles/playstation5-console-1-tb",
        False,
    ),
}


class AlertDecision(StrEnum):
    ELIGIBLE = "eligible"
    OUT_OF_STOCK = "out_of_stock"
    UNKNOWN = "unknown"
    PRODUCT_UNVERIFIED = "product_unverified"
    SELLER_UNVERIFIED = "seller_unverified"
    CONDITION_UNVERIFIED = "condition_unverified"
    FULFILLMENT_UNVERIFIED = "fulfillment_unverified"
    FULFILLMENT_DISABLED = "fulfillment_disabled"
    LOCATION_OUT_OF_SCOPE = "location_out_of_scope"
    PRICE_UNVERIFIED = "price_unverified"
    PRICE_ABOVE_CEILING = "price_above_ceiling"


def evaluate_scope(observation: StockObservation, config: MonitorConfig) -> AlertDecision:
    """Verify identity and fulfillment scope independently of stock and price."""
    key = observation.key
    listing = LISTINGS[key.vendor]
    if key.product_id != listing.product_id or observation.correct_product is not True:
        return AlertDecision.PRODUCT_UNVERIFIED
    if observation.first_party is not True:
        return AlertDecision.SELLER_UNVERIFIED
    if observation.new_condition is not True:
        return AlertDecision.CONDITION_UNVERIFIED
    if key.fulfillment is Fulfillment.ONLINE_UNSPECIFIED or not observation.fulfillment_verified:
        return AlertDecision.FULFILLMENT_UNVERIFIED

    retailer = config.retailers[key.vendor]
    if key.fulfillment is Fulfillment.SHIPPING:
        if not retailer.shipping:
            return AlertDecision.FULFILLMENT_DISABLED
        # "US" must come from explicit nationwide shipping evidence, not
        # generic availability online. That is an adapter acceptance criterion.
        if key.location_id != "US" and key.location_id not in config.locations.zip_codes:
            return AlertDecision.LOCATION_OUT_OF_SCOPE
    elif key.fulfillment is Fulfillment.PICKUP:
        if not retailer.pickup:
            return AlertDecision.FULFILLMENT_DISABLED
        if (
            observation.pickup_region_zip not in config.locations.zip_codes
            or observation.pickup_distance_miles is None
            or observation.pickup_distance_miles > config.locations.pickup_radius_miles
        ):
            return AlertDecision.LOCATION_OUT_OF_SCOPE

    return AlertDecision.ELIGIBLE


def evaluate_alert(observation: StockObservation, config: MonitorConfig) -> AlertDecision:
    """Evaluate evidence only; no notification, state changes, or network calls."""
    if observation.availability is Availability.UNKNOWN:
        return AlertDecision.UNKNOWN
    if observation.availability is Availability.OUT_OF_STOCK:
        return AlertDecision.OUT_OF_STOCK

    scope = evaluate_scope(observation, config)
    if scope is not AlertDecision.ELIGIBLE:
        return scope
    listing = LISTINGS[observation.key.vendor]
    if listing.price_cap_required:
        ceiling = config.price_policy.ceiling
        if ceiling is None or observation.price is None:
            return AlertDecision.PRICE_UNVERIFIED
        if observation.price > ceiling:
            return AlertDecision.PRICE_ABOVE_CEILING
    return AlertDecision.ELIGIBLE
