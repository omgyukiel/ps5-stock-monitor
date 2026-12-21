"""Serial Target pickup-search monitoring with independent ZIP episodes."""

from .adapters.target_inventory import LISTING, STORE_LIMIT, TargetInventoryAdapter, TargetInventoryResult
from .listing_watch import watch_serial
from .monitor_status import MonitorStatus
from .models import Vendor
from .notifications import PushoverClient, PushoverMessage, listing_notification


def target_message(result: TargetInventoryResult, *, high_priority: bool = False) -> PushoverMessage:
    count = result.location_count
    suffix = " (result limit reached)" if count == STORE_LIMIT else ""
    return listing_notification("Target", LISTING.url, "in_stock", location=result.search_zip,
                                details=(f"Available locations: {count}{suffix}",), high_priority=high_priority)


async def watch_target_inventory(adapter: TargetInventoryAdapter, notifier: PushoverClient, *,
                                 search_zips: tuple[str, ...], interval_seconds: int = 30,
                                 high_priority: bool = False, checks: int | None = None,
                                  monitor: MonitorStatus | None = None) -> int:
    return await watch_serial(
        adapter.probe, notifier, regions=search_zips, vendor=Vendor.TARGET, retailer="Target",
        usable=lambda result: result.location_count is not None,
        details=lambda result: f"{result.availability.value}, available locations: {result.location_count}",
        message=lambda result: target_message(result, high_priority=high_priority),
        interval_seconds=interval_seconds, checks=checks, monitor=monitor,
    )
