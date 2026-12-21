"""Stock and unfamiliar-status advisories from PlayStation Direct JSON."""

from .adapters.playstation_inventory import LISTING, PlayStationInventoryAdapter, PlayStationInventoryResult
from .listing_watch import watch_listing
from .monitor_status import MonitorStatus
from .models import Vendor
from .notifications import PushoverClient, PushoverMessage, listing_notification
from .polling import DEFAULT_INTERVAL_SECONDS


async def watch_playstation_inventory(adapter: PlayStationInventoryAdapter, notifier: PushoverClient, *,
                                     interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
                                     high_priority: bool = False, checks: int | None = None,
                                  monitor: MonitorStatus | None = None) -> int:
    def message(result: PlayStationInventoryResult) -> PushoverMessage:
        return listing_notification("PlayStation Direct", LISTING.url, str(result.stock_status),
                                    high_priority=high_priority)
    return await watch_listing(
        adapter.probe, notifier, vendor=Vendor.PLAYSTATION, retailer="PlayStation Direct inventory",
        usable=lambda result: result.stock_status is not None,
        details=lambda result: f"stock status: {result.stock_status}, availability: {result.availability.value}",
        message=message, interval_seconds=interval_seconds, checks=checks, monitor=monitor,
    )
