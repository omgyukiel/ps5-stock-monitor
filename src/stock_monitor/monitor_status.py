"""In-memory, read-only monitoring snapshots; no source credentials or payloads."""

from copy import deepcopy
from datetime import datetime, timezone
from threading import Lock

from .models import Availability, Vendor
from .policy import LISTINGS
from .signals import PageSignal


NAMES = {
    Vendor.COSTCO: "Costco",
    Vendor.PLAYSTATION: "PlayStation Direct",
    Vendor.TARGET: "Target",
    Vendor.BESTBUY: "Best Buy",
}


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class MonitorStatus:
    """Single writer-side API, safe snapshots for a local HTTP server thread."""

    def __init__(self, plans):
        self._lock = Lock()
        self._started_at = timestamp()
        self._notification_failed = False
        self._vendors = {}
        for plan in plans:
            cadence = (f"{plan.interval_range[0]}–{plan.interval_range[1]}s"
                       if plan.interval_range else f"{plan.interval}s")
            if plan.vendor is Vendor.TARGET:
                cadence += " · round-robin"
            elif plan.vendor is Vendor.BESTBUY:
                cadence += " · concurrent"
            self._vendors[plan.vendor] = {
                "id": plan.vendor.value,
                "name": NAMES[plan.vendor],
                "url": LISTINGS[plan.vendor].url,
                "transport": (("Firefox (headless)" if plan.headless else "Firefox")
                              if plan.vendor is Vendor.BESTBUY else "HTTPX"),
                "cadence": cadence,
                "state": "starting",
                "regions": {
                    region: {"zip": region or None, "checking": False, "signal": "pending",
                             "detail": "", "http_status": None, "checked_at": None,
                             "checks": 0, "alerts": 0}
                    for region in plan.zip_codes or ("",)
                },
            }

    def lifecycle(self, vendor, state):
        with self._lock:
            item = self._vendors[vendor]
            item["state"] = state
            if state != "running":
                for row in item["regions"].values():
                    row["checking"] = False

    def checking(self, vendor, region):
        with self._lock:
            self._vendors[vendor]["regions"][region]["checking"] = True

    def observed(self, vendor, region, *, signal, detail, http_status=None,
                 availability=Availability.UNKNOWN):
        # The caller passes only accepted evidence (or UNKNOWN for failed checks).
        if signal is PageSignal.UNAVAILABLE_INDICATOR:
            label = "out_of_stock"
        elif signal is PageSignal.POSSIBLE_RESTOCK:
            label = "reported_stock" if availability is Availability.IN_STOCK else "advisory"
        else:
            label = "unknown"
        with self._lock:
            row = self._vendors[vendor]["regions"][region]
            row.update(signal=label, detail=detail, http_status=http_status,
                       checked_at=timestamp(), checking=False, checks=row["checks"] + 1)

    def alert_accepted(self, vendor, region):
        with self._lock:
            self._vendors[vendor]["regions"][region]["alerts"] += 1

    def notification_failed(self):
        with self._lock:
            self._notification_failed = True

    def snapshot(self):
        with self._lock:
            return {
                "started_at": self._started_at,
                "notification_failed": self._notification_failed,
                "vendors": [
                    {**vendor, "regions": list(vendor["regions"].values())}
                    for vendor in deepcopy(self._vendors).values()
                ],
            }
