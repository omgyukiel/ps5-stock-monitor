"""Costco controller-bundle delivery advisories and serial region scheduling."""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .adapters.costco import LISTING, CostcoAdapter, CostcoProbeResult, LocationMatch
from .adapters.costco_browser import CostcoBrowserAdapter, ready
from .listing_watch import ListingEpisode, watch_listing
from .models import Vendor
from .notifications import PushoverClient, PushoverMessage
from .polling import DEFAULT_INTERVAL_SECONDS, validate_interval


def costco_message(
    result: CostcoProbeResult, *, high_priority: bool = False, region: int | None = None,
) -> PushoverMessage:
    context = (
        "The displayed delivery region matches your configuration."
        if result.location_match is LocationMatch.CONFIGURED
        else "The displayed delivery region is not confirmed as one of yours."
    )
    region_label = f" (region #{region})" if region is not None else ""
    return PushoverMessage(
        title=f"PS5 — Possible Costco bundle delivery restock{region_label}",
        message="Costco's bundle page shows a possible delivery availability change. "
                f"{context} Verify stock, price, and your delivery ZIP on Costco before ordering.",
        url=LISTING.url, url_title="Open Costco bundle",
        priority=1 if high_priority else 0,
    )


async def watch_costco(
    adapter: CostcoAdapter | CostcoBrowserAdapter,
    notifier: PushoverClient,
    *,
    interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
    high_priority: bool = False,
    checks: int | None = None,
    require_selected_region: bool = False,
) -> int:
    return await watch_listing(
        adapter.probe, notifier, vendor=Vendor.COSTCO, retailer="Costco",
        usable=(ready if require_selected_region else lambda result: result.product_section_matched
                and not result.delivery_lookup_error_seen),
        details=lambda result: f"delivery clue: {result.delivery_clue.value}, "
                               f"location match: {result.location_match.value}, "
                               f"shipping lookup error: {result.delivery_lookup_error_seen}, "
                               f"first-party fetch errors: {result.browser_fetch_error_statuses}",
        message=lambda result: costco_message(result, high_priority=high_priority),
        interval_seconds=interval_seconds, checks=checks,
    )


@dataclass
class CostcoRegionMonitor:
    """A single browser context and its own independently deduplicated signal."""
    number: int
    adapter: CostcoBrowserAdapter
    episode: ListingEpisode = field(default_factory=ListingEpisode)

    async def consume(
        self, result: CostcoProbeResult, notifier: PushoverClient, *, high_priority: bool,
    ) -> bool:
        if not ready(result):
            print(f"Costco region #{self.number}: unusable delivery evidence "
                  f"({result.status.value}, HTTP {result.http_status or 'n/a'}, "
                  f"location match: {result.location_match.value}, "
                  f"shipping lookup error: {result.delivery_lookup_error_seen}, "
                  f"first-party fetch errors: {result.browser_fetch_error_statuses}). Stopped; no automatic retry.",
                  flush=True)
            return False
        print(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} "
              f"Costco region #{self.number}: {result.page_signal.value} "
              f"(delivery clue: {result.delivery_clue.value}, "
              f"location match: {result.location_match.value})", flush=True)
        if self.episode.observe(result.page_signal):
            delivery = await notifier.send(
                costco_message(result, high_priority=high_priority, region=self.number)
            )
            if not delivery.accepted:
                print(f"Pushover delivery not confirmed: {delivery.status.value}. "
                      "Stopped; inspect your phone before restarting.", flush=True)
                return False
            print(f"Possible-restock notification for region #{self.number} accepted by Pushover.",
                  flush=True)
        return True


async def watch_costco_regions(
    regions: list[CostcoRegionMonitor], notifier: PushoverClient, *,
    interval_seconds: int = DEFAULT_INTERVAL_SECONDS, high_priority: bool = False,
    checks: int | None = None,
) -> int:
    """Round-robin with a single shared retailer-navigation budget.

    Startup observations have already been consumed. Wait before every reload.
    If a context loses delivery verification or is blocked, stop the whole
    watch instead of rotating to other contexts or silently losing coverage.
    """
    validate_interval(Vendor.COSTCO, interval_seconds)
    if not regions:
        raise ValueError("At least one Costco region is required")
    if len({region.number for region in regions}) != len(regions):
        raise ValueError("Duplicate region numbers")
    completed = 0
    while checks is None or completed < checks:
        region = regions[completed % len(regions)]
        await asyncio.sleep(interval_seconds)
        if not await region.consume(await region.adapter.probe(), notifier, high_priority=high_priority):
            return 1
        completed += 1
    return 0
