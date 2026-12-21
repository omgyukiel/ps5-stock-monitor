"""Direct stock alerts for the experimental Costco inventory signal."""

from .adapters.costco_inventory import LISTING, CostcoInventoryAdapter
from .listing_watch import watch_listing
from .models import Availability, Vendor
from .notifications import PushoverClient, PushoverMessage
from .polling import DEFAULT_INTERVAL_SECONDS


async def watch_costco_inventory(
    adapter: CostcoInventoryAdapter,
    notifier: PushoverClient,
    *,
    interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
    high_priority: bool = False,
    checks: int | None = None,
) -> int:
    return await watch_listing(
        adapter.probe, notifier, vendor=Vendor.COSTCO, retailer="Costco inventory",
        usable=lambda result: result.availability is not Availability.UNKNOWN,
        details=lambda result: f"availability: {result.availability.value}",
        message=lambda result: PushoverMessage(
            title="PS5 - Costco bundle in stock",
            message="The experimental Costco inventory endpoint reports the PS5 bundle in stock. "
                    "Verify delivery eligibility and price at Costco before ordering.",
            url=LISTING.url, url_title="Open Costco bundle",
            priority=1 if high_priority else 0,
        ),
        interval_seconds=interval_seconds, checks=checks,
    )
