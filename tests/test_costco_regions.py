"""Synthetic regional episodes and shared serial scheduling."""

import contextlib
import io
import unittest
from unittest.mock import AsyncMock, patch

from stock_monitor.adapters.costco import parse_listing
from stock_monitor.costco_watch import CostcoRegionMonitor, watch_costco_regions
from stock_monitor.notifications import DeliveryResult, DeliveryStatus
from test_costco import page, shipping


def result(index, status="Available"):
    fake_zip = f"{index:05d}"
    return parse_listing(page(shipping(status, fake_zip)), (fake_zip,))


class RegionalTests(unittest.IsolatedAsyncioTestCase):
    async def test_initial_positive_and_independent_episodes(self):
        adapter = AsyncMock()
        notifier = AsyncMock()
        notifier.send.return_value = DeliveryResult(DeliveryStatus.QUEUED, 200)
        region1 = CostcoRegionMonitor(1, adapter, zip_code="00001")
        region2 = CostcoRegionMonitor(2, adapter, zip_code="00002")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(await region1.consume(result(1), notifier, high_priority=False))
            self.assertTrue(await region1.consume(result(1), notifier, high_priority=False))
            self.assertTrue(await region2.consume(result(2), notifier, high_priority=False))
            self.assertTrue(await region1.consume(result(1, "Out of Stock"), notifier, high_priority=False))
            self.assertTrue(await region1.consume(result(1), notifier, high_priority=False))
        self.assertEqual(notifier.send.await_count, 3)
        titles = [call.args[0].title for call in notifier.send.await_args_list]
        self.assertEqual(titles, ["Costco | 00001", "Costco | 00002", "Costco | 00001"])

    async def test_round_robin_spaces_all_reloads(self):
        order = []
        regions = []
        for index in range(1, 4):
            adapter = AsyncMock()
            async def probe(index=index):
                order.append(index)
                return result(index, "Out of Stock")
            adapter.probe.side_effect = probe
            regions.append(CostcoRegionMonitor(index, adapter))
        notifier = AsyncMock()
        with contextlib.redirect_stdout(io.StringIO()):
            with patch("stock_monitor.costco_watch.asyncio.sleep", new_callable=AsyncMock) as sleep:
                code = await watch_costco_regions(regions, notifier, checks=6)
        self.assertEqual(code, 0)
        self.assertEqual(order, [1, 2, 3, 1, 2, 3])
        self.assertEqual(sleep.await_count, 6)
        sleep.assert_awaited_with(60)
        notifier.send.assert_not_awaited()

    async def test_thirty_second_schedule_and_floor(self):
        adapter = AsyncMock()
        adapter.probe.return_value = result(1, "Out of Stock")
        regions = [CostcoRegionMonitor(1, adapter)]
        notifier = AsyncMock()
        with contextlib.redirect_stdout(io.StringIO()):
            with patch("stock_monitor.costco_watch.asyncio.sleep", new_callable=AsyncMock) as sleep:
                self.assertEqual(await watch_costco_regions(regions, notifier, interval_seconds=30, checks=2), 0)
                self.assertEqual(sleep.await_count, 2)
                sleep.assert_awaited_with(30)
                with self.assertRaises(ValueError):
                    await watch_costco_regions(regions, notifier, interval_seconds=29, checks=1)
                self.assertEqual(adapter.probe.await_count, 2)

    async def test_lost_region_stops_all_contexts_not_rotating(self):
        one, two, three = AsyncMock(), AsyncMock(), AsyncMock()
        one.probe.return_value = result(1, "Out of Stock")
        two.probe.return_value = parse_listing(page(shipping(zip_code="00004")), ("00002",))
        regions = [CostcoRegionMonitor(1, one), CostcoRegionMonitor(2, two),
                   CostcoRegionMonitor(3, three)]
        notifier = AsyncMock()
        with contextlib.redirect_stdout(io.StringIO()) as output:
            with patch("stock_monitor.costco_watch.asyncio.sleep", new_callable=AsyncMock):
                self.assertEqual(await watch_costco_regions(regions, notifier, checks=3), 1)
        self.assertIn("region #2", output.getvalue())
        three.probe.assert_not_awaited()
        notifier.send.assert_not_awaited()

    async def test_out_of_stock_rearm_is_independent_of_other_regions(self):
        a, b = AsyncMock(), AsyncMock()
        a.probe.side_effect = [result(1, "Out of Stock"), result(1)]
        b.probe.side_effect = [result(2), result(2)]
        regions = [CostcoRegionMonitor(1, a), CostcoRegionMonitor(2, b)]
        notifier = AsyncMock()
        notifier.send.return_value = DeliveryResult(DeliveryStatus.QUEUED, 200)
        with contextlib.redirect_stdout(io.StringIO()):
            with patch("stock_monitor.costco_watch.asyncio.sleep", new_callable=AsyncMock):
                self.assertEqual(await watch_costco_regions(regions, notifier, checks=4), 0)
        self.assertEqual(notifier.send.await_count, 2)


if __name__ == "__main__":
    unittest.main()
