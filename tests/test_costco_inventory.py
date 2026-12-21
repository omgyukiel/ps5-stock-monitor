"""Offline transport, validation, stock episodes, and CLI safety checks."""

import contextlib
import json
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs

import httpx

from stock_monitor.adapters.costco_inventory import (
    INVENTORY_URL, LISTING, MAX_JSON_BYTES, CostcoInventoryAdapter,
)
from stock_monitor.adapters.public_page import PageSignal, ProbeStatus
from stock_monitor.cli import main
from stock_monitor.config import PushoverCredentials
from stock_monitor.costco_inventory_watch import watch_costco_inventory
from stock_monitor.listing_watch import ListingEpisode
from stock_monitor.models import Availability
from stock_monitor.notifications import PUSHOVER_MESSAGES_URL, PushoverClient
from test_costco_sample_analysis import specimen


CLIENT_ID = "test-client-id"


class InventoryTests(unittest.IsolatedAsyncioTestCase):
    async def probe(self, handler):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await CostcoInventoryAdapter(http, CLIENT_ID).probe()

    async def test_exact_request_and_strict_boolean_stock(self):
        for value, expected in ((True, Availability.IN_STOCK), (False, Availability.OUT_OF_STOCK)):
            def handler(request):
                self.assertEqual(request.method, "GET")
                self.assertEqual(str(request.url.copy_with(query=None)), INVENTORY_URL)
                self.assertEqual(dict(request.url.params), {
                    "itemNumber": "1792105", "warehouseNo": "847", "clientId": CLIENT_ID,
                })
                self.assertEqual(request.headers["Accept"], "application/json")
                self.assertNotIn("cookie", request.headers)
                return httpx.Response(200, json=specimen(available=value))
            result = await self.probe(handler)
            self.assertEqual(result.status, ProbeStatus.PARSED)
            self.assertEqual(result.availability, expected)
            self.assertNotIn(CLIENT_ID, repr(result))

    async def test_json_labeled_html_matches_observed_costco_response(self):
        for value, expected in ((True, Availability.IN_STOCK), (False, Availability.OUT_OF_STOCK)):
            result = await self.probe(lambda _: httpx.Response(
                200, content=json.dumps(specimen(available=value), indent=4),
                headers={"Content-Type": "text/html;charset=UTF-8"},
            ))
            self.assertEqual(result.status, ProbeStatus.PARSED)
            self.assertEqual(result.availability, expected)
        result = await self.probe(lambda _: httpx.Response(
            200, content=json.dumps(specimen(available="false")),
            headers={"Content-Type": "text/html;charset=UTF-8"},
        ))
        self.assertEqual(result.status, ProbeStatus.INVALID_INVENTORY)
        self.assertEqual(result.availability, Availability.UNKNOWN)

    async def test_invalid_response_never_becomes_stock_evidence(self):
        cases = [
            None, [], {}, specimen(item="other", available=True),
            *[specimen(available=value) for value in ("true", "false", 1, 0, None)],
            *[{**specimen(available=True), "errorParam": value} for value in ({"error": "blocked"}, [], None)],
            {**specimen(available=True), "viewTaskName": "unexpected"},
            {**specimen(available=True), "inventoryFlag": "1"},
            {**specimen(available=False), "backorderType": "1"},
            {key: value for key, value in specimen().items() if key != "errorParam"},
            {key: value for key, value in specimen().items() if key != "isAvailable"},
        ]
        for data in cases:
            with self.subTest(data=data):
                result = await self.probe(lambda _: httpx.Response(
                    200, content=b"null", headers={"Content-Type": "application/json"}
                ) if data is None else httpx.Response(200, json=data))
                self.assertEqual(result.status, ProbeStatus.INVALID_INVENTORY)
                self.assertEqual(result.availability, Availability.UNKNOWN)
                self.assertEqual(result.page_signal, PageSignal.UNKNOWN)

    async def test_transport_failures_are_unknown(self):
        cases = [
            (httpx.Response(403), ProbeStatus.HTTP_ERROR),
            (httpx.Response(401), ProbeStatus.HTTP_ERROR),
            (httpx.Response(429), ProbeStatus.HTTP_ERROR),
            (httpx.Response(302, headers={"Location": "https://example.com/"}), ProbeStatus.HTTP_ERROR),
            (httpx.Response(500), ProbeStatus.HTTP_ERROR),
            (httpx.Response(200, text="<html>Access denied</html>",
                            headers={"Content-Type": "text/html;charset=UTF-8"}), ProbeStatus.INVALID_JSON),
            (httpx.Response(200, text="unexpected response"), ProbeStatus.NON_JSON),
            (httpx.Response(200, content=b"{", headers={"Content-Type": "application/json"}), ProbeStatus.INVALID_JSON),
            (httpx.Response(200, content=b'{"isAvailable": true, "isAvailable": false}',
                            headers={"Content-Type": "application/json"}), ProbeStatus.INVALID_JSON),
            (httpx.Response(200, content=b"NaN", headers={"Content-Type": "application/json"}), ProbeStatus.INVALID_JSON),
            (httpx.Response(200, content=b" " * (MAX_JSON_BYTES + 1),
                            headers={"Content-Type": "application/json"}), ProbeStatus.RESPONSE_TOO_LARGE),
        ]
        for response, status in cases:
            with self.subTest(status=status, code=response.status_code):
                calls = []
                def handler(request):
                    calls.append(request)
                    return response
                result = await self.probe(handler)
                self.assertEqual(result.status, status)
                self.assertEqual(result.availability, Availability.UNKNOWN)
                self.assertEqual(result.page_signal, PageSignal.UNKNOWN)
                self.assertEqual(len(calls), 1)

        def timeout(request):
            raise httpx.ReadTimeout("private URL", request=request)
        result = await self.probe(timeout)
        self.assertEqual(result.status, ProbeStatus.REQUEST_FAILED)
        self.assertEqual(result.availability, Availability.UNKNOWN)
        self.assertNotIn("private URL", repr(result))

    async def test_unknown_does_not_rearm_existing_episode(self):
        gate = ListingEpisode()
        for payload, expected in (
            (specimen(available=True), True),
            (specimen(available=True), False),
            (specimen(available="false"), False),
            (specimen(available=True), False),
            (specimen(available=False), False),
            (specimen(available=True), True),
        ):
            result = await self.probe(lambda _: httpx.Response(200, json=payload))
            self.assertEqual(gate.observe(result.page_signal), expected)


class InventoryWatchTests(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, sequence, *, push_status=200, interval_range=None):
        calls, messages = [], []
        queue = iter(sequence)

        def retailer(request):
            calls.append(request)
            value = next(queue)
            if isinstance(value, Exception):
                raise value
            if isinstance(value, httpx.Response):
                return value
            return httpx.Response(200, json=specimen(available=value))

        def push(request):
            self.assertEqual(str(request.url), PUSHOVER_MESSAGES_URL)
            messages.append(parse_qs(request.content.decode()))
            return httpx.Response(push_status, json={"status": int(push_status == 200)})

        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(retailer)) as http,
            httpx.AsyncClient(transport=httpx.MockTransport(push)) as push_http,
        ):
            notifier = PushoverClient(push_http, PushoverCredentials(app_token="test-app", user_key="test-user"))
            with patch("stock_monitor.listing_watch.asyncio.sleep", new_callable=AsyncMock) as sleep:
                with contextlib.redirect_stdout(io.StringIO()):
                    code = await watch_costco_inventory(
                        CostcoInventoryAdapter(http, CLIENT_ID), notifier,
                        checks=len(sequence), interval_seconds=30, high_priority=True,
                        interval_range=interval_range,
                    )
        return code, calls, messages, sleep

    async def test_one_notification_per_episode_including_initial_positive(self):
        code, calls, messages, sleep = await self.exercise([True, True, False, False, True, True])
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 6)
        self.assertEqual(len(messages), 2)
        self.assertEqual(sleep.await_count, 5)
        sleep.assert_awaited_with(30)
        self.assertEqual(messages[0]["title"], ["Costco"])
        self.assertEqual(messages[0]["message"], [f"{LISTING.url}\nStatus updated to: in_stock (isAvailable=true)"])
        self.assertEqual(messages[0]["priority"], ["1"])

    async def test_failure_stops_without_notification_or_retry(self):
        for failure in (httpx.Response(403), httpx.Response(429), httpx.Response(302),
                        httpx.Response(200, content=b"<html>Access denied</html>", headers={"Content-Type": "text/html"}),
                        httpx.ReadTimeout("test"), "false"):
            with self.subTest(failure=failure):
                code, calls, messages, sleep = await self.exercise([True, failure, True])
                self.assertEqual(code, 1)
                self.assertEqual(len(calls), 2)
                self.assertEqual(len(messages), 1)
                self.assertEqual(sleep.await_count, 1)
                code, calls, messages, sleep = await self.exercise([failure, True])
                self.assertEqual(code, 1)
                self.assertEqual(len(calls), 1)
                self.assertFalse(messages)
                self.assertEqual(sleep.await_count, 0)

    async def test_notification_failure_stops_without_retry(self):
        code, calls, messages, sleep = await self.exercise([True, True], push_status=500)
        self.assertEqual(code, 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(messages), 1)
        self.assertEqual(sleep.await_count, 0)

    async def test_authorized_random_interval_is_sampled_after_each_check(self):
        with patch("stock_monitor.costco_inventory_watch.random.randint", side_effect=[20, 25, 22]) as draw:
            code, calls, messages, sleep = await self.exercise([False, True, True, False], interval_range=(20, 25))
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 4)
        self.assertEqual(len(messages), 1)
        self.assertEqual([call.args[0] for call in sleep.await_args_list], [20, 25, 22])
        self.assertEqual([call.args for call in draw.call_args_list], [(20, 25)] * 3)


class InventoryCliTests(unittest.TestCase):
    def test_no_permission_missing_id_or_invalid_interval_never_opens_client(self):
        for args, env in (
            (["probe-costco-inventory"], {"COSTCO_INVENTORY_CLIENT_ID": CLIENT_ID}),
            (["watch-costco-inventory"], {"COSTCO_INVENTORY_CLIENT_ID": CLIENT_ID}),
            (["probe-costco-inventory", "--confirm-permitted-access", "--env-file", "nonexistent-test.env"], {}),
            (["watch-costco-inventory", "--confirm-permitted-access", "--interval", "29"],
             {"COSTCO_INVENTORY_CLIENT_ID": CLIENT_ID}),
            (["watch-costco-inventory", "--confirm-permitted-access", "--interval-range", "19", "25"],
             {"COSTCO_INVENTORY_CLIENT_ID": CLIENT_ID}),
            (["watch-costco-inventory", "--confirm-permitted-access", "--interval-range", "25", "20"],
             {"COSTCO_INVENTORY_CLIENT_ID": CLIENT_ID}),
        ):
            with patch.dict(os.environ, env, clear=True), patch("stock_monitor.cli.httpx.AsyncClient") as client:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main(args), 2)
                client.assert_not_called()

    def test_probe_does_not_load_credentials_or_yaml(self):
        calls = []
        def handler(request):
            calls.append(request)
            return httpx.Response(200, json=specimen(available=True))
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with (patch.dict(os.environ, {"COSTCO_INVENTORY_CLIENT_ID": CLIENT_ID}),
              patch("stock_monitor.cli.httpx.AsyncClient", return_value=http),
              patch("stock_monitor.cli.load_pushover_credentials") as credentials,
              patch("stock_monitor.cli.load_config") as config,
              contextlib.redirect_stdout(io.StringIO()) as output):
            self.assertEqual(main(["probe-costco-inventory", "--confirm-permitted-access"]), 0)
        credentials.assert_not_called()
        config.assert_not_called()
        self.assertEqual(len(calls), 1)
        self.assertIn("Availability: in_stock", output.getvalue())
        self.assertNotIn(CLIENT_ID, output.getvalue())

    def test_probe_reads_local_env_file_and_environment_overrides(self):
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            env_file.write_text(f"COSTCO_INVENTORY_CLIENT_ID={CLIENT_ID}\n", encoding="utf-8")
            for env, expected in (({}, CLIENT_ID), ({"COSTCO_INVENTORY_CLIENT_ID": "override"}, "override")):
                def handler(request):
                    self.assertEqual(request.url.params["clientId"], expected)
                    return httpx.Response(200, json=specimen(available=False))
                http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
                with (patch.dict(os.environ, env, clear=True),
                      patch("stock_monitor.cli.httpx.AsyncClient", return_value=http),
                      contextlib.redirect_stdout(io.StringIO()) as output):
                    self.assertEqual(main(["probe-costco-inventory", "--confirm-permitted-access",
                                           "--env-file", str(env_file)]), 0)
                self.assertNotIn(expected, output.getvalue())

    def test_watch_reuses_yaml_interval_and_override(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "monitor.yaml"
            config = Path("config/monitor.example.yaml").read_text(encoding="utf-8")
            config = config.replace("zip_codes: []", 'zip_codes: ["12345"]')
            config = config.replace("poll_interval_seconds: 60} # minimum 30", "poll_interval_seconds: 75}")
            config_path.write_text(config, encoding="utf-8")
            real_client = httpx.AsyncClient
            def mock_client():
                return real_client(transport=httpx.MockTransport(lambda request: self.fail("Unexpected request")))
            for override, expected in (([], 75), (["--interval", "30"], 30)):
                with (patch.dict(os.environ, {"COSTCO_INVENTORY_CLIENT_ID": CLIENT_ID}),
                      patch("stock_monitor.cli.load_pushover_credentials"),
                      patch("stock_monitor.cli.httpx.AsyncClient", side_effect=lambda **kw: mock_client()),
                      patch("stock_monitor.cli.watch_costco_inventory", new_callable=AsyncMock) as watch,
                      contextlib.redirect_stdout(io.StringIO())):
                    watch.return_value = 0
                    self.assertEqual(main(["watch-costco-inventory", "--confirm-permitted-access",
                                           "--config", str(config_path), *override]), 0)
                    self.assertEqual(watch.await_args.kwargs["interval_seconds"], expected)

    def test_test_notification_uses_mock_retailer_and_labeled_push_message(self):
        messages = []
        def push(request):
            self.assertEqual(str(request.url), PUSHOVER_MESSAGES_URL)
            messages.append(parse_qs(request.content.decode()))
            return httpx.Response(200, json={"status": 1})

        real_client = httpx.AsyncClient
        def make_client(**kwargs):
            if "transport" not in kwargs:
                kwargs["transport"] = httpx.MockTransport(push)
            return real_client(**kwargs)

        with (patch("stock_monitor.cli.httpx.AsyncClient", side_effect=make_client),
              patch("stock_monitor.cli.load_pushover_credentials", return_value=PushoverCredentials(
                  app_token="test-app", user_key="test-user")),
              patch("stock_monitor.cli.load_costco_inventory_client_id") as client_id,
              contextlib.redirect_stdout(io.StringIO())):
            self.assertEqual(main(["test-costco-inventory-notification"]), 0)
        client_id.assert_not_called()
        self.assertEqual(len(messages), 1)
        self.assertIn("TEST", messages[0]["title"][0])
        self.assertIn("Synthetic", messages[0]["message"][0])
