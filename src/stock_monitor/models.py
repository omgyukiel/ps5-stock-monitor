"""Normalized inventory evidence; independent of transport and alert delivery."""

from enum import StrEnum


class Vendor(StrEnum):
    BESTBUY = "bestbuy"
    TARGET = "target"
    COSTCO = "costco"
    PLAYSTATION = "playstation"


class Availability(StrEnum):
    IN_STOCK = "in_stock"
    OUT_OF_STOCK = "out_of_stock"
    UNKNOWN = "unknown"
