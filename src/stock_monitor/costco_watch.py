"""Costco controller-bundle delivery advisories (not verified ZIP-specific stock)."""

from .adapters.costco import LISTING, CostcoAdapter, LocationMatch
from .listing_watch import MIN_INTERVAL_SECONDS, watch_listing
from .notifications import PushoverClient, PushoverMessage


async def watch_costco(
    adapter: CostcoAdapter,
    notifier: PushoverClient,
    *,
    interval_seconds: int = MIN_INTERVAL_SECONDS,
    high_priority: bool = False,
    checks: int | None = None,
) -> int:
    def create_message(result):
        context = (
            "The displayed delivery region matches your configuration."
            if result.location_match is LocationMatch.CONFIGURED
            else "The displayed delivery region is not confirmed as one of yours."
        )
        return PushoverMessage(
            title="PS5 — Possible Costco bundle delivery restock",
            message="Costco's bundle page shows a possible delivery availability change. "
                    f"{context} Verify stock, price, and your delivery ZIP on Costco before ordering.",
            url=LISTING.url, url_title="Open Costco bundle",
            priority=1 if high_priority else 0,
        )

    return await watch_listing(
        adapter.probe, notifier, retailer="Costco",
        usable=lambda result: result.product_section_matched,
        details=lambda result: f"delivery clue: {result.delivery_clue.value}, "
                               f"location match: {result.location_match.value}",
        message=create_message,
        interval_seconds=interval_seconds, checks=checks,
    )
