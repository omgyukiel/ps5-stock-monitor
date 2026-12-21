"""Read-only dashboard routes, lifecycle and CLI wiring without live network."""

import io
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from stock_monitor.application import SourcePlan
from stock_monitor.cli import main
from stock_monitor.config import ConfigError, MonitorConfig, PushoverCredentials
from stock_monitor.dashboard import dashboard_handler, serve_dashboard
from stock_monitor.models import Vendor
from stock_monitor.monitor_status import MonitorStatus


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.monitor = MonitorStatus([SourcePlan(Vendor.COSTCO, 60, client_id="PRIVATE_TOKEN")])

    def request(self, route, *, method="GET", host="127.0.0.1:8765", extra=""):
        # Exercise the actual HTTP handler with in-memory socket streams.
        request = MagicMock()
        request.makefile.return_value = io.BytesIO(
            f"{method} {route} HTTP/1.1\r\nHost: {host}\r\n{extra}\r\n".encode())
        dashboard_handler(self.monitor)(request, ("127.0.0.1", 12345), SimpleNamespace(server_port=8765))
        response = b"".join(call.args[0] for call in request.sendall.call_args_list)
        return response.split(b"\r\n\r\n", 1)

    def test_page_and_json_status(self):
        header, body = self.request("/")
        self.assertIn(b"200 OK", header)
        self.assertIn(b"Cache-Control: no-store", header)
        self.assertIn(b"frame-ancestors 'none'", header)
        self.assertIn(b"PS5 Stock Monitor", body)
        header, body = self.request("/api/status")
        self.assertIn(b"200 OK", header)
        self.assertEqual(json.loads(body), self.monitor.snapshot())
        self.assertNotIn(b"PRIVATE_TOKEN", body)

    def test_reject_noncanonical_host_and_cross_origin(self):
        for kwargs in (
            {"host": "attacker.example:8765"},
            {"extra": "Origin: https://example.org\r\n"},
            {"extra": "Sec-Fetch-Site: cross-site\r\n"},
            {"extra": "Host: attacker.example\r\n"},
        ):
            with self.subTest(kwargs=kwargs):
                header, body = self.request("/api/status", **kwargs)
                self.assertIn(b"403 Forbidden", header)
                self.assertNotIn(b"vendors", body)

    def test_no_file_or_mutation_routes(self):
        for route in ("/.env", "/config/monitor.local.yaml", "/api/status?token=x"):
            with self.subTest(route=route):
                self.assertIn(b"404 Not Found", self.request(route)[0])
        self.assertIn(b"501 Unsupported method", self.request("/api/status", method="POST")[0])

    def test_bind_failure_is_clear_and_safe(self):
        with patch("stock_monitor.dashboard.ThreadingHTTPServer", side_effect=OSError("private path")):
            with self.assertRaisesRegex(ConfigError, "Cannot bind local dashboard"):
                with serve_dashboard(self.monitor, launch_browser=False):
                    self.fail("Should not start watch")

    def test_server_closes_on_exit(self):
        server = MagicMock()
        server.server_port = 8765
        server.__enter__.return_value = server
        with (patch("stock_monitor.dashboard.ThreadingHTTPServer", return_value=server) as factory,
              patch("stock_monitor.dashboard.threading.Thread") as thread):
            with self.assertRaises(KeyboardInterrupt):
                with serve_dashboard(self.monitor, launch_browser=False) as url:
                    self.assertEqual(url, "http://127.0.0.1:8765/")
                    raise KeyboardInterrupt
        self.assertEqual(factory.call_args.args[0], ("127.0.0.1", 8765))
        server.shutdown.assert_called_once()
        thread.return_value.join.assert_called_once()
        server.__exit__.assert_called_once()

    def test_cli_starts_dashboard_and_same_monitor(self):
        config = MonitorConfig.model_validate({"retailers": {
            "costco": {"enabled": False}, "target": {"enabled": False},
            "bestbuy": {"enabled": False}, "playstation": {}
        }})
        credentials = PushoverCredentials(app_token="test_app", user_key="test_user")
        with (patch("stock_monitor.cli.load_config", return_value=config),
              patch("stock_monitor.cli.load_env", return_value={}),
              patch("stock_monitor.cli.load_pushover_credentials", return_value=credentials),
              patch("stock_monitor.dashboard.serve_dashboard") as serve,
              patch("stock_monitor.cli.run_watch", new_callable=AsyncMock, return_value=0) as run):
            self.assertEqual(main(["watch", "--dashboard", "--config", "private.yaml"]), 0)
        monitor = serve.call_args.args[0]
        self.assertIs(run.await_args.kwargs["monitor"], monitor)
        self.assertEqual(monitor.snapshot()["vendors"][0]["id"], "playstation")
        serve.return_value.__exit__.assert_called_once()
