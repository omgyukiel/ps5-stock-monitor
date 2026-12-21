"""Serial Target pickup-search monitoring with independent ZIP episodes."""

import asyncio
from datetime import datetime, timezone

from .adapters.target_inventory import LISTING, STORE_LIMIT, TargetInventoryAdapter, TargetInventoryResult
from .adapters.public_page import ProbeStatus
from .listing_watch import ListingEpisode
from .models import Vendor
from .notifications import PushoverClient, PushoverMessage, listing_notification
from .polling import validate_interval


def target_message(result: TargetInventoryResult, *, high_priority: bool = False) -> PushoverMessage:
    count = result.location_count
    suffix = " (result limit reached)" if count == STORE_LIMIT else ""
    return listing_notification("Target", LISTING.url, "in_stock", location=result.search_zip,
                                details=(f"Available locations: {count}{suffix}",), high_priority=high_priority)


async def watch_target_inventory(adapter: TargetInventoryAdapter, notifier: PushoverClient, *,
                                 search_zips: tuple[str, ...], interval_seconds: int = 30,
                                 high_priority: bool = False, checks: int | None = None) -> int:
    validate_interval(Vendor.TARGET, interval_seconds)
    if not search_zips or len(set(search_zips)) != len(search_zips):
        raise ValueError("Distinct Target search ZIPs are required")
    episodes = {zip_code: ListingEpisode() for zip_code in search_zips}
    completed = 0
    while checks is None or completed < checks:
        zip_code = search_zips[completed % len(search_zips)]
        result = await adapter.probe(zip_code)
        if result.status is not ProbeStatus.PARSED:
            print(f"Target ZIP {zip_code}: {result.status.value} (HTTP {result.http_status or 'n/a'}). "
                  "Stopped; no automatic retry.", flush=True)
            return 1
        print(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} Target ZIP {zip_code}: "
              f"{result.availability.value}, available locations: {result.location_count}", flush=True)
        if episodes[zip_code].observe(result.page_signal):
            delivery = await notifier.send(target_message(result, high_priority=high_priority))
            if not delivery.accepted:
                print(f"Pushover delivery not confirmed: {delivery.status.value}. Stopped.", flush=True)
                return 1
            print("Restock notification accepted by Pushover.", flush=True)
        completed += 1
        if checks is None or completed < checks:
            await asyncio.sleep(interval_seconds)
    return 0
