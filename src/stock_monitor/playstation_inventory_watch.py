"""Stock and unfamiliar-status advisories from PlayStation Direct JSON."""

from .adapters.playstation_inventory import LISTING, PlayStationInventoryAdapter, PlayStationInventoryResult
from .listing_watch import watch_listing
from .models import Availability, Vendor
from .notifications import PushoverClient, PushoverMessage
from .polling import DEFAULT_INTERVAL_SECONDS


async def watch_playstation_inventory(adapter: PlayStationInventoryAdapter, notifier: PushoverClient, *,
                                     interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
                                     high_priority: bool = False, checks: int | None = None) -> int:
    def message(result: PlayStationInventoryResult) -> PushoverMessage:
        in_stock = result.availability is Availability.IN_STOCK
        return PushoverMessage(
            title="PS5 - PlayStation Direct in stock" if in_stock else "PS5 - PlayStation Direct stock status changed",
            message=(f"Inventory status: {result.stock_status}. "
                     + ("The endpoint reports in stock. " if in_stock else "Unfamiliar stock status; stock is not confirmed. ")
                     + "Verify delivery eligibility and price on PlayStation Direct before ordering."),
            url=LISTING.url, url_title="Open official console listing", priority=1 if high_priority else 0,
        )
    return await watch_listing(
        adapter.probe, notifier, vendor=Vendor.PLAYSTATION, retailer="PlayStation Direct inventory",
        usable=lambda result: result.stock_status is not None,
        details=lambda result: f"stock status: {result.stock_status}, availability: {result.availability.value}",
        message=message, interval_seconds=interval_seconds, checks=checks,
    )
