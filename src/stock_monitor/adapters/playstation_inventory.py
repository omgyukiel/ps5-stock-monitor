"""Experimental PlayStation Direct product-list inventory adapter."""

import re
from dataclasses import dataclass

import httpx

from ..models import Availability, Vendor
from ..policy import LISTINGS
from .inventory_json import fetch_inventory_json
from .public_page import PageSignal, ProbeStatus


LISTING = LISTINGS[Vendor.PLAYSTATION]
PRODUCT_CODE = "1000049888"
INVENTORY_URL = "https://api.direct.playstation.com/commercewebservices/ps-direct-us/users/anonymous/products/productList"
MAX_JSON_BYTES = 256 * 1024


@dataclass(frozen=True)
class PlayStationInventoryResult:
    status: ProbeStatus
    http_status: int | None = None
    stock_status: str | None = None

    @property
    def availability(self) -> Availability:
        if self.status is ProbeStatus.PARSED:
            if self.stock_status == "inStock":
                return Availability.IN_STOCK
            if self.stock_status == "outOfStock":
                return Availability.OUT_OF_STOCK
        return Availability.UNKNOWN

    @property
    def page_signal(self) -> PageSignal:
        if self.status is ProbeStatus.PARSED and self.stock_status is not None:
            if self.stock_status == "outOfStock":
                return PageSignal.UNAVAILABLE_INDICATOR
            # A validated unfamiliar token is an advisory, not confirmed stock.
            return PageSignal.POSSIBLE_RESTOCK
        return PageSignal.UNKNOWN


def parse_stock_status(payload: object) -> str | None:
    if not isinstance(payload, dict) or payload.get("errors") or payload.get("error"):
        return None
    products = payload.get("products")
    if not isinstance(products, list) or any(not isinstance(product, dict) for product in products):
        return None
    matches = [product for product in products if product.get("code") == PRODUCT_CODE]
    if len(matches) != 1 or matches[0].get("validProductCode") is not True:
        return None
    stock = matches[0].get("stock")
    if not isinstance(stock, dict):
        return None
    status = stock.get("stockLevelStatus")
    if not isinstance(status, str) or re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", status) is None:
        return None
    return status


class PlayStationInventoryAdapter:
    def __init__(self, client: httpx.AsyncClient):
        self._client = client

    async def probe(self) -> PlayStationInventoryResult:
        fetched = await fetch_inventory_json(
            self._client, INVENTORY_URL, max_bytes=MAX_JSON_BYTES,
            params={"fields": "BASIC", "productCodes": PRODUCT_CODE},
        )
        if fetched.status is not ProbeStatus.PARSED:
            return PlayStationInventoryResult(fetched.status, fetched.http_status)
        status = parse_stock_status(fetched.payload)
        if status is None:
            return PlayStationInventoryResult(ProbeStatus.INVALID_INVENTORY, fetched.http_status)
        return PlayStationInventoryResult(ProbeStatus.PARSED, fetched.http_status, status)
