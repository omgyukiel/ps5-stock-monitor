"""Dashboard telemetry is observational and shares the production result gates."""

import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from stock_monitor.adapters.costco_inventory import CostcoInventoryResult
from stock_monitor.adapters.playstation_inventory import PlayStationInventoryResult
from stock_monitor.adapters.target_inventory import TargetInventoryResult
from stock_monitor.adapters.bestbuy_browser import RegionalResult
from stock_monitor.application import NotificationFailure, SourcePlan, supervise
from stock_monitor.bestbuy_browser_watch import watch_bestbuy_regions
from stock_monitor.costco_inventory_watch import watch_costco_inventory
from stock_monitor.models import Availability, Vendor
from stock_monitor.monitor_status import MonitorStatus
from stock_monitor.notifications import DeliveryResult, DeliveryStatus
from stock_monitor.playstation_inventory_watch import watch_playstation_inventory
from stock_monitor.signals import ProbeStatus
from stock_monitor.target_inventory_watch import watch_target_inventory


def notifier():
    return SimpleNamespace(send=AsyncMock(return_value=DeliveryResult(DeliveryStatus.QUEUED)))


def regions(monitor, vendor):
    return next(item["regions"] for item in monitor.snapshot()["vendors"] if item["id"] == vendor)


class StatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_costco_same_episode_and_failed_check(self):
        monitor = MonitorStatus([SourcePlan(Vendor.COSTCO, 60, client_id="PRIVATE_CLIENT")])
        positive = CostcoInventoryResult(ProbeStatus.PARSED, Availability.IN_STOCK, 200)
        unavailable = CostcoInventoryResult(ProbeStatus.PARSED, Availability.OUT_OF_STOCK, 200)
        adapter = SimpleNamespace(probe=AsyncMock(side_effect=[
            positive, positive, unavailable, positive, CostcoInventoryResult(ProbeStatus.HTTP_ERROR, http_status=429)
        ]))
        push = notifier()
        with patch("stock_monitor.listing_watch.asyncio.sleep", new_callable=AsyncMock):
            code = await supervise({Vendor.COSTCO: lambda: watch_costco_inventory(
                adapter, push, checks=5, monitor=monitor)}, monitor=monitor)
        self.assertEqual(code, 1)
        row = regions(monitor, Vendor.COSTCO)[0]
        self.assertEqual((row["checks"], row["alerts"], row["signal"], row["http_status"]), (5, 2, "unknown", 429))
        self.assertEqual(push.send.await_count, 2)
        self.assertEqual(monitor.snapshot()["vendors"][0]["state"], "failed")
        self.assertNotIn("PRIVATE_CLIENT", json.dumps(monitor.snapshot()))
        self.assertFalse(row["checking"])

    async def test_playstation_advisory_retains_status(self):
        monitor = MonitorStatus([SourcePlan(Vendor.PLAYSTATION, 60)])
        adapter = SimpleNamespace(probe=AsyncMock(return_value=PlayStationInventoryResult(
            ProbeStatus.PARSED, 200, "unfamiliarStatus")))
        await watch_playstation_inventory(adapter, notifier(), checks=1, monitor=monitor)
        row = regions(monitor, Vendor.PLAYSTATION)[0]
        self.assertEqual(row["signal"], "advisory")
        self.assertIn("unfamiliarStatus", row["detail"])

    async def test_target_counts_and_regions(self):
        zips = ("00001", "00002")
        monitor = MonitorStatus([SourcePlan(Vendor.TARGET, 30, zip_codes=zips, key="PRIVATE_KEY")])
        adapter = SimpleNamespace(probe=AsyncMock(side_effect=[
            TargetInventoryResult(ProbeStatus.PARSED, zips[0], 200, 4),
            TargetInventoryResult(ProbeStatus.PARSED, zips[1], 200, 0),
        ]))
        push = notifier()
        with patch("stock_monitor.listing_watch.asyncio.sleep", new_callable=AsyncMock):
            await watch_target_inventory(adapter, push, search_zips=zips, checks=2, monitor=monitor)
        first, second = regions(monitor, Vendor.TARGET)
        self.assertEqual((first["signal"], first["alerts"]), ("reported_stock", 1))
        self.assertIn("available locations: 4", first["detail"])
        self.assertEqual((second["signal"], second["alerts"]), ("out_of_stock", 0))
        self.assertNotIn("PRIVATE_KEY", json.dumps(monitor.snapshot()))
        first["signal"] = "injected"
        self.assertEqual(regions(monitor, Vendor.TARGET)[0]["signal"], "reported_stock")

    async def test_bestbuy_advisory_and_whole_cycle_failure(self):
        zips = ("00001", "00002")
        plan = SourcePlan(Vendor.BESTBUY, 60, zip_codes=zips)
        positive = RegionalResult(ProbeStatus.PARSED, 200, ("Pickup not available",))
        negative = RegionalResult(ProbeStatus.PARSED, 200, ())
        adapters = [SimpleNamespace(zip_code=zips[0], store="Test Store One",
                                    probe_region=AsyncMock(return_value=positive)),
                    SimpleNamespace(zip_code=zips[1], store="Test Store Two",
                                    probe_region=AsyncMock(return_value=negative))]
        monitor = MonitorStatus([plan])
        push = notifier()
        await watch_bestbuy_regions(adapters, push, interval_seconds=60, checks=2, monitor=monitor)
        first, second = regions(monitor, Vendor.BESTBUY)
        self.assertEqual((first["signal"], second["signal"]), ("advisory", "out_of_stock"))
        self.assertIn("Test Store One", first["detail"])
        self.assertEqual(push.send.await_count, 1)

        monitor = MonitorStatus([plan])
        adapters[1].probe_region.return_value = RegionalResult(ProbeStatus.HTTP_ERROR, 429)
        push = notifier()
        code = await supervise({Vendor.BESTBUY: lambda: watch_bestbuy_regions(
            adapters, push, interval_seconds=60, checks=2, monitor=monitor)}, monitor=monitor)
        self.assertEqual(code, 1)
        first, second = regions(monitor, Vendor.BESTBUY)
        self.assertEqual(first["signal"], "pending")
        self.assertEqual(second["signal"], "unknown")
        self.assertFalse(first["checking"])
        push.send.assert_not_awaited()

    async def test_global_notification_failure_marks_cancelled_peer(self):
        monitor = MonitorStatus([SourcePlan(Vendor.COSTCO, 60), SourcePlan(Vendor.PLAYSTATION, 60)])
        ready = asyncio.Event()

        async def failed():
            await ready.wait()
            raise NotificationFailure

        async def peer():
            ready.set()
            await asyncio.Event().wait()

        self.assertEqual(await supervise({Vendor.COSTCO: failed, Vendor.PLAYSTATION: peer}, monitor), 1)
        snapshot = monitor.snapshot()
        self.assertTrue(snapshot["notification_failed"])
        self.assertEqual([v["state"] for v in snapshot["vendors"]], ["failed", "cancelled"])
