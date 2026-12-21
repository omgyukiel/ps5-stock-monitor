"""Opt-in foreground monitoring of possible PlayStation listing changes.

The listing signal is intentionally not verified local stock or fulfillment.
"""

import asyncio
from datetime import datetime, timezone

from .adapters.playstation import LISTING, PageSignal, PlayStationAdapter, ProbeStatus
from .notifications import PushoverClient, PushoverMessage

MIN_INTERVAL_SECONDS = 60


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
        # Unknown and conflicting signals do not establish a new episode.
        return False


async def watch_playstation(
    adapter: PlayStationAdapter,
    notifier: PushoverClient,
    *,
    interval_seconds: int = MIN_INTERVAL_SECONDS,
    high_priority: bool = False,
    checks: int | None = None,
) -> int:
    """Run serial checks, spaced after completion, stopping on errors.

    checks is an optional finite run length used to test the loop without
    sleeping indefinitely. The CLI exposes only the foreground live mode.
    """
    if interval_seconds < MIN_INTERVAL_SECONDS:
        raise ValueError("Interval must be at least 60 seconds")
    gate = ListingEpisode()
    completed = 0
    while checks is None or completed < checks:
        result = await adapter.probe()
        if result.status is not ProbeStatus.PARSED:
            print(f"Check failed: {result.status.value} (HTTP {result.http_status or 'n/a'}). "
                  "Stopped; no automatic retry.", flush=True)
            return 1
        if not result.product_section_matched and result.structured_offer_count == 0:
            print("The product purchase section could not be established. "
                  "Stopped rather than repeatedly checking unrecognized markup.", flush=True)
            return 1

        print(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} "
              f"PlayStation Direct: {result.page_signal.value} "
              f"(section matched: {result.product_section_matched}, "
              f"structured offers: {result.structured_offer_count})", flush=True)

        if gate.observe(result.page_signal):
            message = PushoverMessage(
                title="PS5 — Possible PlayStation Direct restock",
                message="The official disc-console listing shows a possible availability change. "
                        "Open the page to verify stock, price and delivery before purchasing.",
                url=LISTING.url,
                url_title="Open official console listing",
                priority=1 if high_priority else 0,
            )
            delivery = await notifier.send(message)
            if not delivery.accepted:
                print(f"Pushover delivery not confirmed: {delivery.status.value}. "
                      "Stopped; inspect your phone before restarting.", flush=True)
                return 1
            print("Possible-restock notification accepted by Pushover.", flush=True)

        completed += 1
        if checks is None or completed < checks:
            await asyncio.sleep(interval_seconds)
    return 0
