"""CLI entry points; all monitoring resources are owned by the application."""

import argparse
import asyncio
import logging
import sys
from pathlib import Path

import httpx

from .adapters.costco_inventory import CostcoInventoryAdapter
from .application import prepare_sources, run_source, run_watch
from .config import DEFAULT_CONFIG, ConfigError, MonitorConfig, RegionalSettings, load_config, load_env, load_pushover_credentials
from .costco_inventory_watch import watch_costco_inventory
from .models import Vendor
from .notifications import DeliveryStatus, PushoverClient, PushoverMessage


# Compatibility spellings; all aliases use the same preflight and runtime.
ALIASES = {
    f"{action}-{suffix}": (action, vendor)
    for action in ("watch", "probe")
    for suffix, vendor in (
        ("costco-inventory", Vendor.COSTCO),
        ("playstation-inventory", Vendor.PLAYSTATION),
        ("target-inventory", Vendor.TARGET),
        ("bestbuy-browser", Vendor.BESTBUY),
    )
}


def normalize_legacy(argv):
    if not argv or argv[0] not in ALIASES:
        return argv
    command, vendor = ALIASES[argv[0]]
    rest = list(argv[1:])
    if command == "probe" and vendor is Vendor.BESTBUY:
        if "--regional" in rest:
            rest.remove("--regional")
        else:
            rest.append("--page-only")
    return [command, "--vendor", vendor.value, *rest]


def build_parser():
    parser = argparse.ArgumentParser(prog="stock-monitor", description="PS5 inventory monitor")
    sub = parser.add_subparsers(dest="command", required=True)
    for action in ("watch", "probe"):
        command = sub.add_parser(action, help="Monitor selected vendors" if action == "watch" else
                                 "Check one vendor without notifications")
        command.add_argument("--vendor", action="append", type=Vendor, choices=list(Vendor),
                             required=action == "probe", help="Repeat for multiple watch vendors")
        command.add_argument("--config", type=Path, default=None)
        command.add_argument("--env-file", type=Path, default=Path(".env"))
        browser_mode = command.add_mutually_exclusive_group()
        browser_mode.add_argument("--headless", dest="headless", action="store_const", const=True,
                                  default=None, help="Run Best Buy Firefox without visible windows")
        browser_mode.add_argument("--headed", dest="headless", action="store_const", const=False,
                                  help="Show Best Buy Firefox windows for debugging")
        cadence = command.add_mutually_exclusive_group()
        cadence.add_argument("--interval", type=int)
        if action == "watch":
            cadence.add_argument("--interval-range", type=int, nargs=2, metavar=("MIN", "MAX"))
            command.add_argument("--high-priority", action="store_true")
            command.add_argument("--dashboard", action="store_true", help="Open a read-only local monitoring dashboard")
        else:
            command.add_argument("--hold-open", action="store_true", help="Best Buy diagnostic only")
            command.add_argument("--page-only", action="store_true", help="Best Buy page-wide diagnostic only")
    check = sub.add_parser("check-config", help="Validate private YAML offline; never print ZIP values")
    check.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    for name in ("notify-test", "test-costco-inventory-notification"):
        test = sub.add_parser(name, help="Send a labeled synthetic Pushover test; no retailer requests")
        test.add_argument("--env-file", type=Path, default=Path(".env"))
        test.add_argument("--high-priority", action="store_true")
    return parser


def check_config(path):
    config = load_config(path)
    for vendor in Vendor:
        source = config.retailers.source(vendor)
        if source.enabled and isinstance(source, RegionalSettings) and not source.zip_codes:
            raise ConfigError(f"{vendor.value}: set private zip_codes for the enabled vendor.")
        cadence = source.poll_interval_seconds
        label = f"{cadence[0]}–{cadence[1]}s (random)" if isinstance(cadence, tuple) else f"{cadence}s"
        extra = f"; {len(source.zip_codes)} ZIPs (values hidden)" if isinstance(source, RegionalSettings) else ""
        if vendor is Vendor.BESTBUY:
            extra += "; Firefox " + ("headless" if source.headless else "headed")
        print(f"{vendor.value}: {'enabled' if source.enabled else 'disabled'}; {label}{extra}")
    print("Configuration valid. No credentials or live inventory checked.")
    return 0


def main(argv=None):
    args = build_parser().parse_args(normalize_legacy(list(sys.argv[1:] if argv is None else argv)))
    try:
        if args.command == "check-config":
            return check_config(args.config)
        if args.command == "notify-test":
            return asyncio.run(notify_test(args.env_file, args.high_priority))
        if args.command == "test-costco-inventory-notification":
            return asyncio.run(test_costco_inventory_notification(args))

        path = args.config or DEFAULT_CONFIG
        config = load_config(path) if args.config is not None or path.exists() else MonitorConfig()
        watch = args.command == "watch"
        vendors = tuple(args.vendor or config.enabled_vendors())
        if not watch and len(vendors) != 1:
            raise ConfigError("A probe requires exactly one vendor.")
        hold_open = getattr(args, "hold_open", False)
        if hold_open and vendors != (Vendor.BESTBUY,):
            raise ConfigError("--hold-open applies only to Best Buy probes.")
        requested_range = getattr(args, "interval_range", None)
        plans = prepare_sources(config, vendors, load_env(args.env_file), watch=watch,
            interval=args.interval,
            interval_range=tuple(requested_range) if requested_range else None,
            page_only=getattr(args, "page_only", False), headless=args.headless)
        if hold_open and plans[0].headless:
            raise ConfigError("--hold-open requires headed Firefox; use --headed.")
        if watch:
            credentials = load_pushover_credentials(args.env_file)
            high_priority = args.high_priority or config.notifications.high_priority
            if args.dashboard:
                from .dashboard import serve_dashboard
                from .monitor_status import MonitorStatus

                monitor = MonitorStatus(plans)
                with serve_dashboard(monitor):
                    return asyncio.run(run_watch(plans, credentials, high_priority=high_priority, monitor=monitor))
            return asyncio.run(run_watch(plans, credentials, high_priority=high_priority))
        return asyncio.run(run_source(plans[0], hold_open=hold_open))
    except ConfigError as exc:
        print(f"Configuration error: {exc}")
        return 2
    except KeyboardInterrupt:
        print("Monitoring stopped; resources closed.")
        return 130
    except Exception as exc:
        # Do not expose raw URLs, ZIPs or secret-bearing exception metadata.
        print(f"Operation failed: {type(exc).__name__}. No automatic retry.")
        return 1


async def notify_test(env_file: Path, high_priority: bool) -> int:
    try:
        credentials = load_pushover_credentials(env_file)
    except ConfigError as exc:
        print(f"Configuration error: {exc}")
        return 2

    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    message = PushoverMessage(
        title="PS5 Stock Monitor — TEST",
        message="Notification setup test. This is not a restock alert.",
        priority=1 if high_priority else 0,
    )
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=False,
        headers={"User-Agent": "ps5-stock-monitor/0.1"},
    ) as http:
        result = await PushoverClient(http, credentials).send(message)
    if result.accepted:
        print("Pushover accepted the test notification. Confirm receipt on your phone.")
        return 0
    status = result.status.value
    if result.http_status is not None:
        status += f" (HTTP {result.http_status})"
    print(f"Pushover test not confirmed: {status}. No automatic retries were performed.")
    if result.status is DeliveryStatus.UNCERTAIN:
        print("Check your phone before retrying; the message may have been accepted.")
    return 1


async def test_costco_inventory_notification(args: argparse.Namespace) -> int:
    try:
        credentials = load_pushover_credentials(args.env_file)
    except ConfigError as exc:
        print(f"Configuration error: {exc}")
        return 2
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.CRITICAL)

    def synthetic_inventory(_request):
        return httpx.Response(200, json={
            "isAvailable": True, "itemNumber": "1792105", "viewTaskName": "AjaxActionResponse",
            "errorParam": {}, "backorderType": "0", "inventoryFlag": "0",
        }, headers={"Content-Type": "text/html;charset=UTF-8"})

    print("TEST ONLY: synthetic Costco inventory; one real Pushover test notification.", flush=True)
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(synthetic_inventory)) as retailer_http,
        httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=False) as push_http,
    ):
        return await watch_costco_inventory(
            CostcoInventoryAdapter(retailer_http, "synthetic-test-id"),
            PushoverClient(push_http, credentials), checks=1, high_priority=args.high_priority,
            test_notification=True,
        )


def entrypoint():
    raise SystemExit(main())
