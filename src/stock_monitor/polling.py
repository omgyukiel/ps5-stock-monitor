"""Shared retailer polling policy for config, CLI and runtime loops."""

from .models import Vendor

DEFAULT_INTERVAL_SECONDS = 60
MIN_INTERVAL_SECONDS = {
    Vendor.COSTCO: 30,
    Vendor.PLAYSTATION: 60,
    Vendor.BESTBUY: 60,
    Vendor.TARGET: 30,
}


def validate_interval(vendor: Vendor, seconds: int) -> int:
    minimum = MIN_INTERVAL_SECONDS[vendor]
    if type(seconds) is not int or seconds < minimum:
        raise ValueError(f"{vendor.value} check interval must be an integer of at least {minimum} seconds.")
    return seconds


def validate_inventory_interval_range(bounds: tuple[int, int]) -> tuple[int, int]:
    if len(bounds) != 2 or any(type(value) is not int for value in bounds):
        raise ValueError("Inventory interval range requires two integer seconds values.")
    low, high = bounds
    if not 20 <= low <= high:
        raise ValueError("Inventory interval range requires 20 <= minimum <= maximum seconds.")
    return low, high
