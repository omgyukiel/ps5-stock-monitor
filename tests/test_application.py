"""Production orchestration, preflight and resource ownership; no retailer network."""

import asyncio
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from pydantic import ValidationError

from stock_monitor.application import (
    NotificationFailure, SourcePlan, StopOnFailedDelivery, prepare_sources, run_bestbuy, run_watch, supervise,
)
from stock_monitor.cli import main
from stock_monitor.config import ConfigError, MonitorConfig, PushoverCredentials, load_config, load_pushover_credentials
from stock_monitor.models import Vendor
from stock_monitor.notifications import DeliveryResult, DeliveryStatus, PushoverMessage

ENV = {"COSTCO_INVENTORY_CLIENT_ID": "private-id", "TARGET_INVENTORY_KEY": "private-key",
       "TARGET_INVENTORY_VISITOR_ID": "private-visitor"}
CREDS = PushoverCredentials(app_token="test-app", user_key="test-user")


def config(**retailers):
    return MonitorConfig.model_validate({"retailers": retailers})


@contextlib.contextmanager
def fake_playwright(browser=None):
    """Make optional browser imports deterministic even in base-only CI."""
    module = ModuleType("playwright.async_api")
    module.Error = type("BrowserError", (Exception,), {})
    manager = MagicMock()
    manager.__aenter__ = AsyncMock(return_value=SimpleNamespace(
        firefox=SimpleNamespace(launch=AsyncMock(return_value=browser))))
    manager.__aexit__ = AsyncMock(return_value=False)
    module.async_playwright = MagicMock(return_value=manager)
    with patch.dict(sys.modules, {"playwright": ModuleType("playwright"), "playwright.async_api": module}):
        yield manager


class ConfigTests(unittest.TestCase):
    def test_defaults_and_private_region_settings(self):
        c = config(target={"zip_codes": ["00001", "00002"]}, bestbuy={"zip_codes": ["00001", "00002"]})
        self.assertEqual(c.retailers.costco.poll_interval_seconds, (20, 25))
        self.assertEqual(c.retailers.playstation.poll_interval_seconds, 60)
        self.assertEqual(c.retailers.target.poll_interval_seconds, 30)
        self.assertEqual(c.retailers.target.radius_miles, 50)
        self.assertEqual(c.retailers.bestbuy.poll_interval_seconds, 60)
        self.assertFalse(c.retailers.bestbuy.headless)
        self.assertNotIn("00001", repr(c))
        self.assertNotIn("00002", repr(c))

    def test_config_rejects_invalid_types_and_cadences(self):
        invalid = [
            ("costco", {"poll_interval_seconds": [19, 25]}),
            ("costco", {"poll_interval_seconds": [25, 20]}),
            ("costco", {"poll_interval_seconds": [True, 25]}),
            ("costco", {"poll_interval_seconds": 29}),
            ("playstation", {"poll_interval_seconds": 59}),
            ("target", {"poll_interval_seconds": 29}),
            ("bestbuy", {"poll_interval_seconds": 59}),
            ("bestbuy", {"headless": "true"}),
            ("target", {"headless": True}),
            ("target", {"radius_miles": 25}),
            ("target", {"zip_codes": ["00001", "00001"]}),
            ("bestbuy", {"zip_codes": [12345]}),
            ("target", {"zip_codes": ["private-value"]}),
            ("costco", {"enabled": "true"}),
            ("costco", {"zip_codes": ["00001"]}),
        ]
        for vendor, fields in invalid:
            with self.subTest(vendor=vendor, fields=fields), self.assertRaises(ValidationError):
                config(**{vendor: fields})

    def test_private_yaml_errors_are_sanitized(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "private.yaml"
            path.write_text("retailers: {target: {zip_codes: [PRIVATE_MARKER]}}", encoding="utf-8")
            with self.assertRaises(ConfigError) as caught:
                load_config(path)
            self.assertNotIn("PRIVATE_MARKER", str(caught.exception))
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["check-config", "--config", str(path)]), 2)
            self.assertNotIn("PRIVATE_MARKER", output.getvalue())

    def test_credentials_file_and_environment_override(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {}, clear=True):
            path = Path(folder) / ".env"
            path.write_text("PUSHOVER_APP_TOKEN=test-file\nPUSHOVER_USER_KEY=test-user\n", encoding="utf-8")
            creds = load_pushover_credentials(path)
            self.assertEqual(creds.app_token.get_secret_value(), "test-file")
            self.assertNotIn("test-file", repr(creds))
            with patch.dict(os.environ, {"PUSHOVER_APP_TOKEN": "test-override"}):
                self.assertEqual(load_pushover_credentials(path).app_token.get_secret_value(), "test-override")

    def test_selected_vendor_only_requires_its_own_settings(self):
        plans = prepare_sources(config(), (Vendor.PLAYSTATION,), {})
        self.assertEqual(plans, (SourcePlan(Vendor.PLAYSTATION, 60),))
        with self.assertRaises(ConfigError):
            prepare_sources(config(), (Vendor.COSTCO,), {})

    def test_all_four_plans_preserve_cadence_and_region_coverage(self):
        c = config(target={"zip_codes": ["00001", "00002"]}, bestbuy={"zip_codes": ["00001", "00002"]})
        with fake_playwright():
            plans = {p.vendor: p for p in prepare_sources(c, tuple(Vendor), ENV)}
        self.assertEqual(plans[Vendor.COSTCO].interval_range, (20, 25))
        self.assertFalse(plans[Vendor.COSTCO].zip_codes)
        self.assertFalse(plans[Vendor.PLAYSTATION].zip_codes)
        self.assertEqual(plans[Vendor.TARGET].zip_codes, ("00001", "00002"))
        self.assertEqual(plans[Vendor.BESTBUY].zip_codes, ("00001", "00002"))
        self.assertNotIn("private-id", repr(plans))
        self.assertNotIn("private-key", repr(plans))
        self.assertNotIn("private-visitor", repr(plans))

    def test_override_constraints(self):
        for vendors, kwargs in [
            ((Vendor.PLAYSTATION, Vendor.COSTCO), {"interval": 60}),
            ((Vendor.TARGET,), {"interval_range": (20, 25)}),
            ((Vendor.COSTCO,), {"interval_range": (19, 25)}),
            ((Vendor.PLAYSTATION,), {"interval": 59}),
            ((Vendor.COSTCO,), {"interval": 60, "interval_range": (20, 25)}),
            ((Vendor.COSTCO, Vendor.COSTCO), {}),
        ]:
            with self.subTest(vendors=vendors, kwargs=kwargs), self.assertRaises(ConfigError):
                prepare_sources(config(), vendors, ENV, **kwargs)
        self.assertEqual(prepare_sources(config(), (Vendor.COSTCO,), ENV,
                                         interval=40)[0].interval, 40)
        self.assertEqual(prepare_sources(config(), (Vendor.COSTCO,), ENV,
                                         interval_range=(24, 26))[0].interval_range, (24, 26))

    def test_bestbuy_browser_mode_config_and_overrides(self):
        c = config(bestbuy={"zip_codes": ["00001"], "headless": True})
        with fake_playwright():
            plan, = prepare_sources(c, (Vendor.BESTBUY,), {})
            self.assertTrue(plan.headless)
            plan, = prepare_sources(c, (Vendor.BESTBUY,), {}, headless=False)
            self.assertFalse(plan.headless)
            plan, = prepare_sources(config(bestbuy={"zip_codes": ["00001"]}),
                                    (Vendor.BESTBUY,), {}, headless=True)
            self.assertTrue(plan.headless)
        with self.assertRaises(ConfigError):
            prepare_sources(c, (Vendor.PLAYSTATION,), {}, headless=True)

    def test_cli_headless_probe_and_headed_visual_override(self):
        c = config(bestbuy={"zip_codes": ["00001"], "headless": True})
        with (fake_playwright(),
              patch("stock_monitor.cli.load_config", return_value=c),
              patch("stock_monitor.cli.load_env", return_value={}),
              patch("stock_monitor.cli.load_pushover_credentials") as credentials,
              patch("stock_monitor.cli.run_source", new_callable=AsyncMock, return_value=0) as run,
              contextlib.redirect_stdout(io.StringIO())):
            self.assertEqual(main(["probe", "--vendor", "bestbuy", "--headless",
                                   "--config", "private.yaml"]), 0)
            self.assertTrue(run.await_args.args[0].headless)
            self.assertEqual(main(["probe", "--vendor", "bestbuy", "--hold-open",
                                   "--config", "private.yaml"]), 2)
            self.assertEqual(run.await_count, 1)
            self.assertEqual(main(["probe", "--vendor", "bestbuy", "--headed",
                                   "--hold-open", "--config", "private.yaml"]), 0)
            self.assertFalse(run.await_args.args[0].headless)
            self.assertTrue(run.await_args.kwargs["hold_open"])
        credentials.assert_not_called()

    def test_cli_all_enabled_and_priority_config(self):
        c = MonitorConfig.model_validate({"notifications": {"high_priority": True},
            "retailers": {"bestbuy": {"enabled": False}, "target": {"enabled": False},
                          "costco": {}, "playstation": {}}})
        with (patch("stock_monitor.cli.load_config", return_value=c),
              patch("stock_monitor.cli.load_env", return_value=ENV),
              patch("stock_monitor.cli.load_pushover_credentials", return_value=CREDS),
              patch("stock_monitor.cli.run_watch", new_callable=AsyncMock, return_value=0) as run):
            self.assertEqual(main(["watch", "--config", "private.yaml"]), 0)
        plans = run.await_args.args[0]
        self.assertEqual({p.vendor for p in plans}, {Vendor.COSTCO, Vendor.PLAYSTATION})
        self.assertTrue(run.await_args.kwargs["high_priority"])

    def test_cli_fails_preflight_before_any_task_or_pushover(self):
        c = config(costco={}, playstation={"enabled": False})
        with (patch("stock_monitor.cli.load_config", return_value=c),
              patch("stock_monitor.cli.load_env", return_value=ENV),
              patch("stock_monitor.cli.load_pushover_credentials") as credentials,
              patch("stock_monitor.cli.run_watch") as run,
              contextlib.redirect_stdout(io.StringIO())):
            self.assertEqual(main(["watch", "--config", "private.yaml", "--vendor", "costco",
                                   "--vendor", "playstation"]), 2)
        run.assert_not_called()
        credentials.assert_not_called()

    def test_cli_probe_never_loads_pushover(self):
        with (patch("stock_monitor.cli.load_config", return_value=config()),
              patch("stock_monitor.cli.load_pushover_credentials") as credentials,
              patch("stock_monitor.cli.run_source", new_callable=AsyncMock, return_value=0) as run):
            self.assertEqual(main(["probe", "--vendor", "playstation", "--config", "private.yaml"]), 0)
        credentials.assert_not_called()
        self.assertEqual(run.await_args.args, (SourcePlan(Vendor.PLAYSTATION, 60),))


class OrchestrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_four_tasks_start_concurrently(self):
        started = set()
        ready = asyncio.Event()

        async def job(vendor):
            started.add(vendor)
            if len(started) == 4:
                ready.set()
            await asyncio.wait_for(ready.wait(), 1)
            return 0

        with contextlib.redirect_stdout(io.StringIO()):
            result = await supervise({vendor: lambda vendor=vendor: job(vendor) for vendor in Vendor})
        self.assertEqual(result, 0)
        self.assertEqual(started, set(Vendor))

    async def test_vendor_failure_does_not_cancel_other_vendors(self):
        first_done = asyncio.Event()
        remaining = []

        async def blocked():
            first_done.set()
            return 1

        async def healthy():
            await first_done.wait()
            await asyncio.sleep(0)
            remaining.append("continued")
            return 0

        with contextlib.redirect_stdout(io.StringIO()) as output:
            result = await supervise({Vendor.COSTCO: blocked, Vendor.PLAYSTATION: healthy})
        self.assertEqual(result, 1)
        self.assertEqual(remaining, ["continued"])
        self.assertIn("costco: STOPPED", output.getvalue())

    async def test_exception_isolated_and_does_not_leak_metadata(self):
        async def crash():
            raise RuntimeError("PRIVATE_QUERY_URL")
        healthy = AsyncMock(return_value=0)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            result = await supervise({Vendor.COSTCO: crash, Vendor.TARGET: healthy})
        healthy.assert_awaited_once()
        self.assertEqual(result, 1)
        self.assertNotIn("PRIVATE_QUERY_URL", output.getvalue())

    async def test_delivery_failure_cancels_all_others(self):
        running = asyncio.Event()
        closed = asyncio.Event()

        async def notification_failed():
            await running.wait()
            raise NotificationFailure

        async def pending():
            running.set()
            try:
                await asyncio.Event().wait()
            finally:
                closed.set()

        with contextlib.redirect_stdout(io.StringIO()):
            result = await asyncio.wait_for(supervise({
                Vendor.COSTCO: notification_failed, Vendor.BESTBUY: pending}), 1)
        self.assertEqual(result, 1)
        self.assertTrue(closed.is_set())

    async def test_failed_shared_delivery_never_sends_second_request(self):
        client = SimpleNamespace(send=AsyncMock(return_value=DeliveryResult(DeliveryStatus.UNCERTAIN)))
        wrapper = StopOnFailedDelivery(client)
        message = PushoverMessage(title="test", message="test")
        with contextlib.redirect_stdout(io.StringIO()):
            results = await asyncio.gather(wrapper.send(message), wrapper.send(message), return_exceptions=True)
        self.assertTrue(all(isinstance(r, NotificationFailure) for r in results))
        client.send.assert_awaited_once()

    async def test_successful_shared_delivery_remains_usable(self):
        client = SimpleNamespace(send=AsyncMock(return_value=DeliveryResult(DeliveryStatus.QUEUED)))
        wrapper = StopOnFailedDelivery(client)
        message = PushoverMessage(title="test", message="test")
        self.assertTrue((await wrapper.send(message)).accepted)
        self.assertTrue((await wrapper.send(message)).accepted)
        self.assertEqual(client.send.await_count, 2)

    async def test_cancel_application_closes_tasks_and_shared_client(self):
        started = asyncio.Event()
        closed = set()
        notifiers = []
        plans = [SourcePlan(Vendor.COSTCO, 60), SourcePlan(Vendor.PLAYSTATION, 60)]
        http = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: self.fail("Unexpected request")))

        async def run(plan, notifier, **kwargs):
            notifiers.append(notifier)
            if len(notifiers) == 2:
                started.set()
            try:
                await asyncio.Event().wait()
            finally:
                closed.add(plan.vendor)

        with (patch("stock_monitor.application.httpx.AsyncClient", return_value=http) as client,
              patch("stock_monitor.application.run_source", side_effect=run),
              contextlib.redirect_stdout(io.StringIO())):
            task = asyncio.create_task(run_watch(plans, CREDS))
            await asyncio.wait_for(started.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(closed, {p.vendor for p in plans})
        self.assertIs(notifiers[0], notifiers[1])
        self.assertTrue(http.is_closed)
        client.assert_called_once()

    async def test_bestbuy_contexts_are_independent_and_closed_on_cancellation(self):
        for mode in (False, True):
            with self.subTest(headless=mode):
                await self.check_bestbuy_contexts(mode)

    async def check_bestbuy_contexts(self, headless):
        contexts = [SimpleNamespace(close=AsyncMock()) for _ in range(2)]
        browser = SimpleNamespace(new_context=AsyncMock(side_effect=contexts), close=AsyncMock())
        started = asyncio.Event()
        seen = []

        async def watch(adapters, notifier, **kwargs):
            seen.extend(adapters)
            started.set()
            await asyncio.Event().wait()

        plan = SourcePlan(Vendor.BESTBUY, 60, zip_codes=("00001", "00002"), headless=headless)
        with (fake_playwright(browser) as manager,
              patch("stock_monitor.application.watch_bestbuy_regions", side_effect=watch),
              contextlib.redirect_stdout(io.StringIO())):
            task = asyncio.create_task(run_bestbuy(plan, object()))
            await asyncio.wait_for(started.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        manager.__aenter__.return_value.firefox.launch.assert_awaited_once_with(
            headless=headless, firefox_user_prefs={"permissions.default.geo": 2},
        )
        self.assertEqual(browser.new_context.await_count, 2)
        self.assertEqual([a.zip_code for a in seen], ["00001", "00002"])
        self.assertIs(seen[0]._context, contexts[0])
        self.assertIs(seen[1]._context, contexts[1])
        self.assertIsNone(seen[0]._requested_store)
        self.assertIsNone(seen[1]._requested_store)
        for ctx in contexts:
            ctx.close.assert_awaited_once()
        browser.close.assert_awaited_once()
        manager.__aexit__.assert_awaited_once()

    async def test_headless_launch_failure_does_not_retry_or_fallback(self):
        plan = SourcePlan(Vendor.BESTBUY, 60, zip_codes=("00001",), headless=True)
        with fake_playwright() as manager, contextlib.redirect_stdout(io.StringIO()):
            launch = manager.__aenter__.return_value.firefox.launch
            launch.side_effect = sys.modules["playwright.async_api"].Error("Browser denied")
            self.assertEqual(await run_bestbuy(plan, None), 1)
            launch.assert_awaited_once_with(headless=True, firefox_user_prefs={"permissions.default.geo": 2})
