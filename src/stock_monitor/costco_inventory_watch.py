"""Direct stock alerts for the experimental Costco inventory signal."""

import random

from .adapters.costco_inventory import LISTING, CostcoInventoryAdapter
from .listing_watch import watch_listing
from .models import Availability, Vendor
from .notifications import PushoverClient, listing_notification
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
        message=lambda result: listing_notification(
            "Costco", LISTING.url, "in_stock (isAvailable=true)",
            details=("TEST ONLY: Synthetic response; no live inventory checked.",) if test_notification else (),
            high_priority=high_priority, test=test_notification,
        ),
        interval_seconds=interval_seconds, checks=checks, next_interval=next_interval,
    )
