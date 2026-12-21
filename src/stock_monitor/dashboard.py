"""Optional loopback-only, read-only dashboard served alongside the watcher."""

import json
import threading
import webbrowser
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files

from .config import ConfigError
from .monitor_status import MonitorStatus

HOST = "127.0.0.1"
PORT = 8765


def dashboard_handler(monitor: MonitorStatus):
    page = files("stock_monitor").joinpath("dashboard.html").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(5)
            super().setup()

        def log_message(self, *_args):
            # URLs and regional data should not be written to access logs.
            pass

        def respond(self, status, body, content_type):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                             "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            # Refuse noncanonical Host values (including DNS rebinding) and
            # cross-origin browser requests. There is no CORS or mutation API.
            authority = f"{HOST}:{self.server.server_port}"
            if (self.headers.get_all("Host") != [authority]
                    or self.headers.get("Origin") not in (None, f"http://{authority}")
                    or self.headers.get("Sec-Fetch-Site") == "cross-site"):
                self.respond(403, b"Forbidden", "text/plain")
            elif self.path == "/":
                self.respond(200, page, "text/html; charset=utf-8")
            elif self.path == "/api/status":
                body = json.dumps(monitor.snapshot(), ensure_ascii=False).encode("utf-8")
                self.respond(200, body, "application/json; charset=utf-8")
            else:
                self.respond(404, b"Not found", "text/plain")

    return Handler


def open_browser(url):
    try:
        webbrowser.open(url)
    except Exception:
        # A missing desktop/browser must not interrupt inventory monitoring.
        pass


@contextmanager
def serve_dashboard(monitor: MonitorStatus, *, port=PORT, launch_browser=True):
    handler = dashboard_handler(monitor)
    try:
        server = ThreadingHTTPServer((HOST, port), handler)
    except OSError:
        raise ConfigError(f"Cannot bind local dashboard to {HOST}:{port}. Close the other dashboard or run without --dashboard.") from None
    with server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2},
                                  name="dashboard-http", daemon=True)
        thread.start()
        url = f"http://{HOST}:{server.server_port}/"
        print(f"Dashboard: {url} (local only)", flush=True)
        try:
            if launch_browser:
                threading.Thread(target=open_browser, args=(url,), daemon=True).start()
            yield url
        finally:
            server.shutdown()
            thread.join()
