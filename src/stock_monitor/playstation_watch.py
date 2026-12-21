"""PlayStation Direct advisory watcher built on the common foreground loop."""

from .adapters.playstation import LISTING, PlayStationAdapter
from .listing_watch import ListingEpisode, watch_listing
from .models import Vendor
from .notifications import PushoverClient, listing_notification
from .polling import DEFAULT_INTERVAL_SECONDS


async def watch_playstation(
    adapter: PlayStationAdapter,
    notifier: PushoverClient,
    *,
    interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
    high_priority: bool = False,
    checks: int | None = None,
) -> int:
    return await watch_listing(
        adapter.probe, notifier, vendor=Vendor.PLAYSTATION, retailer="PlayStation Direct",
        usable=lambda result: result.product_section_matched or result.structured_offer_count > 0,
        details=lambda result: f"section matched: {result.product_section_matched}, "
                               f"structured offers: {result.structured_offer_count}",
        message=lambda result: listing_notification("PlayStation Direct", LISTING.url, "possible restock",
                                                    high_priority=high_priority),
        interval_seconds=interval_seconds, checks=checks,
    )
