"""Serial inventory polling and independent per-region alert episodes."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Protocol, TypeVar

from .signals import PageSignal, ProbeStatus
from .notifications import PushoverClient, PushoverMessage
from .models import Availability, Vendor
from .monitor_status import MonitorStatus
from .polling import DEFAULT_INTERVAL_SECONDS, validate_interval


class ListingEpisode:
    """Do not repeat a possible-restock notification until a negative clue returns."""

    def __init__(self):
        self._alerted = False

    def observe(self, signal: PageSignal) -> bool:
        if signal is PageSignal.UNAVAILABLE_INDICATOR:
            self._alerted = False
        elif signal is PageSignal.POSSIBLE_RESTOCK and not self._alerted:
            self._alerted = True
            return True
        return False


class ProbeResult(Protocol):
    status: ProbeStatus
    http_status: int | None
    page_signal: PageSignal


R = TypeVar("R", bound=ProbeResult)


async def watch_serial(
    probe: Callable[[str], Awaitable[R]], notifier: PushoverClient,
    *, regions: tuple[str, ...], vendor: Vendor, retailer: str,
    usable: Callable[[R], bool], details: Callable[[R], str],
    message: Callable[[R], PushoverMessage], interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
    checks: int | None = None, next_interval: Callable[[], int] | None = None,
    monitor: MonitorStatus | None = None,
) -> int:
    validate_interval(vendor, interval_seconds)
    if not regions or len(set(regions)) != len(regions):
        raise ValueError("Distinct polling regions are required")
    episodes = {region: ListingEpisode() for region in regions}
    completed = 0
    while checks is None or completed < checks:
        region = regions[completed % len(regions)]
        label = f"{retailer} ZIP {region}" if region else retailer
        if monitor is not None:
            monitor.checking(vendor, region)
        result = await probe(region)
        if result.status is not ProbeStatus.PARSED:
            if monitor is not None:
                monitor.observed(vendor, region, signal=PageSignal.UNKNOWN,
                                 detail=result.status.value, http_status=result.http_status)
            print(f"{label}: check failed: {result.status.value} (HTTP {result.http_status or 'n/a'}). "
                  "Stopped; no automatic retry.", flush=True)
            return 1
        if not usable(result) or result.page_signal in (PageSignal.UNKNOWN, PageSignal.CONFLICTING):
            if monitor is not None:
                monitor.observed(vendor, region, signal=PageSignal.UNKNOWN,
                                 detail="Unrecognized inventory evidence", http_status=result.http_status)
            print(f"{label}: unrecognized inventory evidence. Stopped; no automatic retry.", flush=True)
            return 1
        summary = details(result)
        if monitor is not None:
            monitor.observed(vendor, region, signal=result.page_signal, detail=summary,
                             http_status=result.http_status,
                             availability=getattr(result, "availability", Availability.UNKNOWN))
        print(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} "
              f"{label}: {result.page_signal.value} ({summary})", flush=True)
        if episodes[region].observe(result.page_signal):
            delivery = await notifier.send(message(result))
            if not delivery.accepted:
                print("Pushover delivery not confirmed. Stopped; inspect your phone before restarting.", flush=True)
                return 1
            if monitor is not None:
                monitor.alert_accepted(vendor, region)
            print("Restock notification accepted by Pushover.", flush=True)
        completed += 1
        if checks is None or completed < checks:
            await asyncio.sleep(next_interval() if next_interval is not None else interval_seconds)
    return 0


async def watch_listing(
    probe: Callable[[], Awaitable[R]], notifier: PushoverClient,
    *, vendor: Vendor, retailer: str, usable: Callable[[R], bool], details: Callable[[R], str],
    message: Callable[[R], PushoverMessage], interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
    checks: int | None = None, next_interval: Callable[[], int] | None = None,
    monitor: MonitorStatus | None = None,
) -> int:
    return await watch_serial(
        lambda _region: probe(), notifier, regions=("",), vendor=vendor, retailer=retailer,
        usable=usable, details=details, message=message, interval_seconds=interval_seconds,
        checks=checks, next_interval=next_interval, monitor=monitor,
    )
