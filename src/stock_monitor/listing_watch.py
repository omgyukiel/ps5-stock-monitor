"""Shared, serial foreground loop for experimental public-listing advisories."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Protocol, TypeVar

from .adapters.public_page import PageSignal, ProbeStatus
from .notifications import PushoverClient, PushoverMessage
from .models import Vendor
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


async def watch_listing(
    probe: Callable[[], Awaitable[R]], notifier: PushoverClient,
    *, vendor: Vendor, retailer: str, usable: Callable[[R], bool], details: Callable[[R], str],
    message: Callable[[R], PushoverMessage], interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
    checks: int | None = None, next_interval: Callable[[], int] | None = None,
) -> int:
    validate_interval(vendor, interval_seconds)
    gate = ListingEpisode()
    completed = 0
    while checks is None or completed < checks:
        result = await probe()
        if result.status is not ProbeStatus.PARSED:
            print(f"Check failed: {result.status.value} (HTTP {result.http_status or 'n/a'}). "
                  "Stopped; no automatic retry.", flush=True)
            return 1
        if not usable(result):
            print("The product purchase section could not be established. "
                  f"Details: {details(result)}. Stopped rather than repeatedly checking unrecognized markup.", flush=True)
            return 1

        print(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} "
              f"{retailer}: {result.page_signal.value} ({details(result)})", flush=True)
        if gate.observe(result.page_signal):
            delivery = await notifier.send(message(result))
            if not delivery.accepted:
                print(f"Pushover delivery not confirmed: {delivery.status.value}. "
                      "Stopped; inspect your phone before restarting.", flush=True)
                return 1
            print("Possible-restock notification accepted by Pushover.", flush=True)
        completed += 1
        if checks is None or completed < checks:
            await asyncio.sleep(next_interval() if next_interval is not None else interval_seconds)
    return 0
