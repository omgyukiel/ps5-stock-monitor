"""Concurrent Best Buy regional cycles and independently latched notifications."""

import asyncio
from datetime import datetime, timezone

from .adapters.bestbuy_browser import LISTING, MARKERS, STORE_LOCATOR, BestBuyRegionalBrowserAdapter, RegionalResult
from .signals import PageSignal, ProbeStatus
from .listing_watch import ListingEpisode
from .models import Vendor
from .monitor_status import MonitorStatus
from .notifications import PushoverClient, listing_notification
from .polling import validate_interval


async def watch_bestbuy_regions(adapters: list[BestBuyRegionalBrowserAdapter], notifier: PushoverClient | None,
                                *, interval_seconds: int, high_priority: bool = False,
                                checks: int | None = None, monitor: MonitorStatus | None = None) -> int:
    validate_interval(Vendor.BESTBUY, interval_seconds)
    if not adapters:
        raise ValueError("At least one Best Buy store is required")
    episodes = [ListingEpisode() for _ in adapters]
    completed = 0

    async def probe(index: int) -> tuple[int, RegionalResult]:
        if monitor is not None:
            monitor.checking(Vendor.BESTBUY, adapters[index].zip_code)
        return index, await adapters[index].probe_region()

    while checks is None or completed < checks:
        count = len(adapters) if checks is None else min(len(adapters), checks - completed)
        tasks = [asyncio.create_task(probe(index)) for index in range(count)]
        results: dict[int, RegionalResult] = {}
        try:
            for finished in asyncio.as_completed(tasks):
                index, result = await finished
                adapter = adapters[index]
                print(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} Best Buy ZIP {adapter.zip_code} "
                      f"({adapter.store}): {result.page_signal.value}; request: {result.status.value}; "
                      f"missing markers: {', '.join(result.missing) if result.missing else 'none' if result.missing == () else 'unknown'}",
                      flush=True)
                if result.status is not ProbeStatus.PARSED or result.page_signal is PageSignal.UNKNOWN:
                    if monitor is not None:
                        monitor.observed(Vendor.BESTBUY, adapter.zip_code, signal=PageSignal.UNKNOWN,
                                         detail=f"{result.status.value} · {result.phase or 'unknown phase'}",
                                         http_status=result.http_status)
                    print(f"Failed phase: {result.phase or 'unknown'}; HTTP: {result.http_status or 'n/a'}; "
                          f"detail: {result.detail or 'unknown'}; access/throttling statuses: "
                          f"{result.blocked_response_statuses or 'none observed'}", flush=True)
                    print("Stopped all regions; no automatic retry or alternate access.", flush=True)
                    return 1
                results[index] = result
        finally:
            # A blocked/failed region or cancellation ends the whole cycle.
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        # Only notify after the concurrent cycle has been validated. Each region
        # owns its episode latch, and notification delivery remains serial.
        if monitor is not None:
            for index, result in sorted(results.items()):
                adapter = adapters[index]
                markers = (f"Missing markers: {', '.join(result.missing)}"
                           if result.missing else 'All unavailable markers present')
                monitor.observed(Vendor.BESTBUY, adapter.zip_code, signal=result.page_signal,
                                 detail=f"{adapter.store} · {markers}", http_status=result.http_status)
        for index, result in sorted(results.items()):
            adapter = adapters[index]
            if notifier is not None and episodes[index].observe(result.page_signal):
                delivery = await notifier.send(listing_notification(
                    "Best Buy", LISTING.url, "possible restock", location=adapter.zip_code,
                    details=(f"Store: {adapter.store}", f"Missing markers: {', '.join(result.missing or ())}"),
                    high_priority=high_priority,
                ))
                if not delivery.accepted:
                    print("Pushover delivery not confirmed. Stopped.", flush=True)
                    return 1
                if monitor is not None:
                    monitor.alert_accepted(Vendor.BESTBUY, adapter.zip_code)
                print("Restock advisory accepted by Pushover.", flush=True)
        completed += count
        if checks is None or completed < checks:
            await asyncio.sleep(interval_seconds)
    return 0
