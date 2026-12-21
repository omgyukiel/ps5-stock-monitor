"""Direct stock alerts for the experimental Costco inventory signal."""

import random

from .adapters.costco_inventory import LISTING, CostcoInventoryAdapter
from .listing_watch import watch_listing
from .models import Availability, Vendor
from .notifications import PushoverClient, PushoverMessage
from .polling import DEFAULT_INTERVAL_SECONDS


def validate_inventory_interval_range(bounds: tuple[int, int]) -> tuple[int, int]:
    if len(bounds) != 2 or any(type(value) is not int for value in bounds):
        raise ValueError("Inventory interval range requires two integer seconds values.")
    low, high = bounds
    if not 20 <= low <= high:
        raise ValueError("Inventory interval range requires 20 <= minimum <= maximum seconds.")
    return low, high


async def watch_costco_inventory(
    adapter: CostcoInventoryAdapter,
    notifier: PushoverClient,
    *,
    interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
    interval_range: tuple[int, int] | None = None,
    high_priority: bool = False,
    checks: int | None = None,
    test_notification: bool = False,
) -> int:
    next_interval = None
    if interval_range is not None:
        low, high = validate_inventory_interval_range(interval_range)
        next_interval = lambda: random.randint(low, high)
    return await watch_listing(
        adapter.probe, notifier, vendor=Vendor.COSTCO, retailer="Costco inventory",
        usable=lambda result: result.availability is not Availability.UNKNOWN,
        details=lambda result: f"availability: {result.availability.value}",
        message=lambda result: PushoverMessage(
            title="TEST - Costco inventory notification" if test_notification else "PS5 - Costco bundle in stock",
            message=("TEST ONLY: Synthetic in-stock response. No live Costco inventory was checked."
                     if test_notification else "The experimental Costco inventory endpoint reports the PS5 bundle in stock. "
                     "Verify delivery eligibility and price at Costco before ordering."),
            url=LISTING.url, url_title="Open Costco bundle",
            priority=1 if high_priority else 0,
        ),
        interval_seconds=interval_seconds, checks=checks, next_interval=next_interval,
    )
