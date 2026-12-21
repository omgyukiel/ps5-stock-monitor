"""Pinned product identity and canonical listing links."""

from dataclasses import dataclass

from .models import Vendor


@dataclass(frozen=True)
class ProductListing:
    product_id: str
    url: str


# Product identity and links are public and controlled by the application.
# A marketplace-provided URL cannot replace a pinned first-party link.
LISTINGS = {
    Vendor.BESTBUY: ProductListing(
        "6646419",
        "https://www.bestbuy.com/product/playstation-5-slim-console-1tb/JXHQ37TYLC/sku/6646419",
    ),
    Vendor.TARGET: ProductListing(
        "90188801", "https://www.target.com/p/playstation-5-console-slim/-/A-90188801"
    ),
    Vendor.COSTCO: ProductListing(
        "1792105",
        "https://www.costco.com/p/-/Sony-Playstation-5-Slim-Disc-Console-and-DualSense-Controller-Bundle/1792105",
    ),
    Vendor.PLAYSTATION: ProductListing(
        "ps5-console-1tb",
        "https://direct.playstation.com/en-us/buy-consoles/playstation5-console-1-tb",
    ),
}
