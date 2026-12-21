"""CLI entry points with explicit, safe side effects."""

import argparse
import asyncio
import logging
from contextlib import AsyncExitStack
from pathlib import Path

import httpx

from .adapters.bestbuy_browser import BestBuyBrowserAdapter
from .bestbuy_browser_watch import BestBuyRegionalBrowserAdapter, watch_bestbuy_regions
from .adapters.costco import CostcoAdapter, CostcoProbeResult
from .adapters.costco_browser import CostcoBrowserAdapter, ZipSelection, ready
from .adapters.costco_inventory import CostcoInventoryAdapter
from .adapters.playstation import PlayStationAdapter, ProbeStatus
from .adapters.playstation_inventory import PlayStationInventoryAdapter
from .adapters.target_inventory import TargetInventoryAdapter
from .config import ConfigError, load_bestbuy_browser_stores, load_config, load_costco_inventory_client_id, load_pushover_credentials, load_target_inventory_settings
from .costco_watch import CostcoRegionMonitor, watch_costco, watch_costco_regions
from .costco_inventory_watch import validate_inventory_interval_range, watch_costco_inventory
from .models import Vendor
from .notifications import DeliveryStatus, PushoverClient, PushoverMessage
from .playstation_watch import watch_playstation
from .playstation_inventory_watch import watch_playstation_inventory
from .polling import DEFAULT_INTERVAL_SECONDS, MIN_INTERVAL_SECONDS, validate_interval
from .simulation import run_simulation
from .target_inventory_watch import watch_target_inventory


def add_interval_argument(parser: argparse.ArgumentParser, vendor: Vendor) -> None:
    parser.add_argument("--interval", type=int, default=None,
                        help=f"Seconds between completed retailer checks (minimum {MIN_INTERVAL_SECONDS[vendor]}); "
                             "overrides the local YAML setting")


def valid_interval_override(vendor: Vendor, override: int | None) -> bool:
    if override is None:
        return True
    try:
        validate_interval(vendor, override)
        return True
    except ValueError as exc:
        print(str(exc))
        return False


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="stock-monitor", description="PS5 stock monitor (development foundation)"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    config = sub.add_parser("check-config", help="Validate private YAML without network access")
    config.add_argument("--config", type=Path, default=Path("config/monitor.local.yaml"))
    test = sub.add_parser("notify-test", help="Send one explicitly labeled Pushover test message")
    test.add_argument("--env-file", type=Path, default=Path(".env"))
    test.add_argument(
        "--high-priority", action="store_true",
        help="Intentionally test a high-priority message that bypasses Pushover quiet hours",
    )
    sub.add_parser("simulate", help="Exercise stock transitions with invented data, offline")
    probe = sub.add_parser("probe-playstation", help="One experimental public listing request; no alerts")
    probe.add_argument(
        "--acknowledge-site-terms", action="store_true",
        help="Acknowledge the retailer restricts automated access; no bypass or retries",
    )
    watch = sub.add_parser("watch-playstation", help="Foreground possible-restock alerts (experimental)")
    watch.add_argument("--acknowledge-site-terms", action="store_true")
    add_interval_argument(watch, Vendor.PLAYSTATION)
    watch.add_argument("--config", type=Path, default=None,
                       help="Private YAML (defaults to config/monitor.local.yaml if present)")
    watch.add_argument("--env-file", type=Path, default=Path(".env"))
    watch.add_argument("--high-priority", action="store_true",
                       help="Explicitly allow Pushover quiet-hour override")
    for command, description in (
        ("probe-playstation-inventory", "Check PlayStation Direct JSON inventory once; no alerts"),
        ("watch-playstation-inventory", "Watch PlayStation Direct JSON inventory and send status alerts"),
    ):
        ps_inventory = sub.add_parser(command, help=description)
        ps_inventory.add_argument("--confirm-permitted-access", action="store_true",
                                  help="Confirm permission for this source and automated usage")
        if command.startswith("watch"):
            add_interval_argument(ps_inventory, Vendor.PLAYSTATION)
            ps_inventory.add_argument("--config", type=Path, default=None)
            ps_inventory.add_argument("--env-file", type=Path, default=Path(".env"))
            ps_inventory.add_argument("--high-priority", action="store_true")
    costco_probe = sub.add_parser("probe-costco", help="One experimental Costco bundle request; no alerts")
    costco_probe.add_argument("--acknowledge-site-terms", action="store_true")
    costco_probe.add_argument("--config", type=Path, default=Path("config/monitor.local.yaml"))
    costco_watch = sub.add_parser("watch-costco", help="Foreground possible-delivery-restock alerts")
    costco_watch.add_argument("--acknowledge-site-terms", action="store_true")
    costco_watch.add_argument("--config", type=Path, default=Path("config/monitor.local.yaml"))
    add_interval_argument(costco_watch, Vendor.COSTCO)
    costco_watch.add_argument("--env-file", type=Path, default=Path(".env"))
    costco_watch.add_argument("--high-priority", action="store_true")
    for command, help_text in (
        ("probe-costco-inventory", "Check the experimental JSON inventory signal once; no alerts"),
        ("watch-costco-inventory", "Watch the experimental JSON inventory signal and send stock alerts"),
    ):
        inventory = sub.add_parser(command, help=help_text)
        inventory.add_argument("--confirm-permitted-access", action="store_true",
                               help="Confirm Costco permits automated access to this source and your usage")
        inventory.add_argument("--env-file", type=Path, default=Path(".env"))
        if command.startswith("watch"):
            cadence = inventory.add_mutually_exclusive_group()
            add_interval_argument(cadence, Vendor.COSTCO)
            cadence.add_argument("--interval-range", nargs=2, type=int, metavar=("MIN", "MAX"),
                                 help="Permitted random seconds between completed checks (minimum 20)")
            inventory.add_argument("--config", type=Path, default=None,
                                   help="Optional existing YAML for the polling interval")
            inventory.add_argument("--high-priority", action="store_true")
    inventory_test = sub.add_parser("test-costco-inventory-notification",
                                    help="Send one labeled TEST phone alert using synthetic Costco inventory")
    inventory_test.add_argument("--env-file", type=Path, default=Path(".env"))
    inventory_test.add_argument("--high-priority", action="store_true")
    bestbuy_browser = sub.add_parser("probe-bestbuy-browser", help="One visible Firefox Best Buy product-page diagnostic")
    bestbuy_browser.add_argument("--confirm-permitted-access", action="store_true",
                                 help="Confirm permission for automated browser access to the listing")
    bestbuy_browser.add_argument("--hold-open", action="store_true",
                                 help="Keep the diagnostic window open for inspection until Enter (including regional failures)")
    bestbuy_browser.add_argument("--regional", action="store_true", help="Select configured stores and check SKU-specific markers")
    bestbuy_watch = sub.add_parser("watch-bestbuy-browser", help="Watch Best Buy SKU markers across configured stores")
    bestbuy_watch.add_argument("--confirm-permitted-access", action="store_true")
    bestbuy_watch.add_argument("--high-priority", action="store_true")
    for command in (bestbuy_browser, bestbuy_watch):
        command.add_argument("--env-file", type=Path, default=Path(".env"))
        command.add_argument("--config", type=Path, default=None)
        add_interval_argument(command, Vendor.BESTBUY)
    for command, description in (
        ("probe-target-inventory", "Check Target pickup-search inventory once per configured ZIP; no alerts"),
        ("watch-target-inventory", "Watch Target pickup-search inventory across configured ZIPs"),
    ):
        target = sub.add_parser(command, help=description)
        target.add_argument("--confirm-permitted-access", action="store_true",
                            help="Confirm permission for this exact automated source and cadence")
        target.add_argument("--env-file", type=Path, default=Path(".env"))
        add_interval_argument(target, Vendor.TARGET)
        target.add_argument("--config", type=Path, default=None)
        if command.startswith("watch"):
            target.add_argument("--high-priority", action="store_true")
    for command, help_text in (
        ("probe-costco-browser", "Render a signed-out Costco page and check one selected delivery region"),
        ("watch-costco-browser", "Watch one user-selected Costco delivery region in a dedicated browser"),
    ):
        browser = sub.add_parser(command, help=help_text)
        browser.add_argument("--acknowledge-site-terms", action="store_true")
        browser.add_argument("--config", type=Path, default=Path("config/monitor.local.yaml"))
        region_selection = browser.add_mutually_exclusive_group()
        region_selection.add_argument("--region", type=int, default=1,
                                      help="1-based index in the private ZIP list (default: 1)")
        modes = browser.add_mutually_exclusive_group()
        modes.add_argument("--auto-zip", action="store_true",
                             help="Try the normal public ZIP form; fall back to manual selection")
        if command.startswith("probe"):
            modes.add_argument("--initial-only", action="store_true",
                               help="Observe initial page for up to 15 seconds; do not select a ZIP or reload")
        if command.startswith("watch"):
            region_selection.add_argument("--all-regions", action="store_true",
                                          help="One isolated context per configured ZIP, serial checks")
            add_interval_argument(browser, Vendor.COSTCO)
            browser.add_argument("--env-file", type=Path, default=Path(".env"))
            browser.add_argument("--high-priority", action="store_true")
    return parser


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


async def probe_playstation(acknowledged: bool) -> int:
    if not acknowledged:
        print("The retailer restricts automated monitoring. Review its terms before proceeding.")
        print("This experimental one-shot probe requires --acknowledge-site-terms.")
        return 2
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    async with httpx.AsyncClient(follow_redirects=False) as client:
        result = await PlayStationAdapter(client).probe()
    print("PlayStation Direct public listing diagnostic (no stock alert).")
    print(f"Request result: {result.status.value}")
    if result.http_status is not None:
        print(f"HTTP status: {result.http_status}")
    print(f"Product page identity matched: {result.observation.correct_product is True}")
    print(f"Matching structured offers: {result.structured_offer_count}")
    print(f"Restock wording present in HTML: {result.restock_marker}")
    print(f"Add-to-cart button markup present: {result.cart_button_marker}")
    print(f"Product section matched: {result.product_section_matched}")
    print(f"Unavailable wording within product section: {result.scoped_unavailable_marker}")
    print(f"Cart control within product section: {result.scoped_cart_marker}")
    print(f"Listing page signal: {result.page_signal.value}")
    print(f"Online availability evidence: {result.observation.availability.value}")
    print("Delivery availability is not verified. No ZIPs, credentials, or notifications used.")
    if result.status is not ProbeStatus.PARSED:
        print("Stopped after one attempt; no retry or alternate endpoint.")
        return 1
    return 0


async def probe_playstation_inventory(confirmed: bool) -> int:
    if not confirmed:
        print("Established permission is required; use --confirm-permitted-access only if authorized.")
        return 2
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    async with httpx.AsyncClient(follow_redirects=False) as client:
        result = await PlayStationInventoryAdapter(client).probe()
    print("PlayStation Direct experimental inventory diagnostic (no notification).")
    print(f"Request result: {result.status.value}")
    print(f"Availability: {result.availability.value}")
    if result.stock_status is not None:
        print(f"Stock status: {result.stock_status}")
    if result.http_status is not None:
        print(f"HTTP status: {result.http_status}")
    print("Delivery eligibility is unverified. No retries or alternate endpoints.")
    return int(result.status is not ProbeStatus.PARSED)


async def run_playstation_watch(args: argparse.Namespace, *, inventory: bool = False) -> int:
    if inventory and not args.confirm_permitted_access:
        print("Established permission is required; use --confirm-permitted-access only if authorized.")
        return 2
    if not inventory and not args.acknowledge_site_terms:
        print("The retailer restricts automated monitoring; --acknowledge-site-terms is required.")
        return 2
    if not valid_interval_override(Vendor.PLAYSTATION, args.interval):
        return 2
    try:
        config_path = args.config or Path("config/monitor.local.yaml")
        # Preserve standalone PlayStation usage without a private locations file.
        if args.config is not None or config_path.exists():
            interval = load_config(config_path).poll_interval(Vendor.PLAYSTATION, args.interval)
        else:
            interval = args.interval if args.interval is not None else DEFAULT_INTERVAL_SECONDS
        credentials = load_pushover_credentials(args.env_file)
    except ConfigError as exc:
        print(f"Configuration error: {exc}")
        return 2
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    print(f"Experimental PlayStation {'inventory' if inventory else 'listing'} watcher. Possible-restock alerts; "
          f"shipping is unverified. Interval: {interval}s after completion. Press Ctrl+C to stop.", flush=True)
    async with (
        httpx.AsyncClient(follow_redirects=False) as retailer_http,
        httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=False) as push_http,
    ):
        if inventory:
            return await watch_playstation_inventory(
                PlayStationInventoryAdapter(retailer_http), PushoverClient(push_http, credentials),
                interval_seconds=interval, high_priority=args.high_priority,
            )
        return await watch_playstation(
            PlayStationAdapter(retailer_http), PushoverClient(push_http, credentials),
            interval_seconds=interval, high_priority=args.high_priority,
        )


async def run_costco(args: argparse.Namespace, *, watch: bool) -> int:
    if not args.acknowledge_site_terms:
        print("Costco restricts automated monitoring; --acknowledge-site-terms is required.")
        return 2
    if watch and not valid_interval_override(Vendor.COSTCO, args.interval):
        return 2
    try:
        config = load_config(args.config)
        interval = config.poll_interval(Vendor.COSTCO, args.interval) if watch else None
        credentials = load_pushover_credentials(args.env_file) if watch else None
    except ConfigError as exc:
        print(f"Configuration error: {exc}")
        return 2
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    async with httpx.AsyncClient(follow_redirects=False) as retailer_http:
        adapter = CostcoAdapter(retailer_http, config.locations.zip_codes)
        if watch:
            print("Experimental Costco bundle watcher. Delivery clues only; no ZIPs sent. "
                  f"Interval: {interval}s after completion. Press Ctrl+C to stop.", flush=True)
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=False
            ) as push_http:
                return await watch_costco(
                    adapter, PushoverClient(push_http, credentials),
                    interval_seconds=interval, high_priority=args.high_priority,
                )
        result = await adapter.probe()

    print_costco_diagnostic(result)
    if result.status is not ProbeStatus.PARSED:
        print("Stopped after one attempt; no retry or alternate endpoint.")
        return 1
    return 0


async def run_costco_inventory(args: argparse.Namespace, *, watch: bool) -> int:
    if not args.confirm_permitted_access:
        print("This experimental source requires established permission for automated access. "
              "Use --confirm-permitted-access only after obtaining it.")
        return 2
    try:
        client_id = load_costco_inventory_client_id(args.env_file)
    except ConfigError as exc:
        print(f"Configuration error: {exc}")
        return 2
    if watch:
        if not valid_interval_override(Vendor.COSTCO, args.interval):
            return 2
        interval_range = None
        if args.interval_range is not None:
            try:
                interval_range = validate_inventory_interval_range(tuple(args.interval_range))
            except ValueError as exc:
                print(str(exc))
                return 2
        try:
            config_path = args.config or Path("config/monitor.local.yaml")
            if args.config is not None or config_path.exists():
                interval = load_config(config_path).poll_interval(Vendor.COSTCO, args.interval)
            else:
                interval = args.interval if args.interval is not None else DEFAULT_INTERVAL_SECONDS
            credentials = load_pushover_credentials(args.env_file)
        except ConfigError as exc:
            print(f"Configuration error: {exc}")
            return 2
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.CRITICAL)

    async with httpx.AsyncClient(follow_redirects=False) as retailer_http:
        adapter = CostcoInventoryAdapter(retailer_http, client_id)
        if watch:
            cadence_label = f"{interval_range[0]}–{interval_range[1]}s (random)" if interval_range else f"{interval}s"
            print("Experimental Costco inventory stock alerts. Delivery eligibility is unverified. "
                  f"Interval: {cadence_label} after completion. Press Ctrl+C to stop.", flush=True)
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=False,
            ) as push_http:
                return await watch_costco_inventory(
                    adapter, PushoverClient(push_http, credentials),
                    interval_seconds=interval, interval_range=interval_range, high_priority=args.high_priority,
                )
        result = await adapter.probe()

    print("Costco experimental inventory diagnostic (no notification).")
    print(f"Request result: {result.status.value}")
    print(f"Availability: {result.availability.value}")
    if result.http_status is not None:
        print(f"HTTP status: {result.http_status}")
    if result.reason is not None:
        print(f"Validation: {result.reason.value}")
    print("No ZIP or delivery eligibility verified. No retries or alternate endpoints.")
    return int(result.status is not ProbeStatus.PARSED)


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


async def run_target_inventory(args: argparse.Namespace, *, watch: bool) -> int:
    if not args.confirm_permitted_access:
        print("Established permission is required; use --confirm-permitted-access only if authorized.")
        return 2
    if not valid_interval_override(Vendor.TARGET, args.interval):
        return 2
    try:
        key, visitor, zip_codes = load_target_inventory_settings(args.env_file)
        config_path = args.config or Path("config/monitor.local.yaml")
        if args.config is not None or config_path.exists():
            interval = load_config(config_path).poll_interval(Vendor.TARGET, args.interval)
        else:
            interval = args.interval if args.interval is not None else 30
        credentials = load_pushover_credentials(args.env_file) if watch else None
    except ConfigError as exc:
        print(f"Configuration error: {exc}")
        return 2
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    async with httpx.AsyncClient(follow_redirects=False) as retailer_http:
        adapter = TargetInventoryAdapter(retailer_http, key, visitor)
        if watch:
            print(f"Target pickup-search watcher: {len(zip_codes)} ZIPs, 50-mile radius, "
                  f"one request every {interval}s after completion, round-robin. Ctrl+C to stop.", flush=True)
            async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=False) as push_http:
                return await watch_target_inventory(adapter, PushoverClient(push_http, credentials),
                    search_zips=zip_codes, interval_seconds=interval, high_priority=args.high_priority)
        for index, zip_code in enumerate(zip_codes):
            if index:
                await asyncio.sleep(interval)
            result = await adapter.probe(zip_code)
            print(f"Target ZIP: {zip_code}; request: {result.status.value}; HTTP: {result.http_status or 'n/a'}; "
                  f"availability: {result.availability.value}; available locations: {result.location_count}")
            if result.status is not ProbeStatus.PARSED:
                print("Stopped; no automatic retry or alternate endpoint.")
                return 1
    print("No pickup eligibility verification or notification.")
    return 0


def print_costco_diagnostic(result: CostcoProbeResult, *, browser: bool = False) -> None:
    source = "rendered browser" if browser else "public"
    print(f"Costco {source} bundle listing diagnostic (no stock alert).")
    print(f"Request result: {result.status.value}")
    if result.http_status is not None:
        print(f"HTTP status: {result.http_status}")
    print(f"Product page identity matched: {result.observation.correct_product is True}")
    print(f"How-to-get-it product section matched: {result.product_section_matched}")
    print(f"Delivery clue: {result.delivery_clue.value}")
    print(f"Delivery context present: {result.delivery_context_seen}")
    print(f"Delivery ZIP control found: {result.delivery_zip_control_seen}")
    print(f"Standard-delivery tile status found: {result.delivery_tile_status_seen}")
    print(f"Delivery out-of-stock banner found: {result.delivery_unavailable_banner_seen}")
    print(f"Shipping availability lookup error found: {result.delivery_lookup_error_seen}")
    if browser:
        statuses = ", ".join(map(str, result.browser_fetch_error_statuses)) or "none observed"
        print(f"First-party browser fetch/XHR error statuses: {statuses} (endpoint not identified)")
        print(f"First-party fetch/XHR responses observed: {result.browser_fetch_response_count}")
        print(f"First-party fetch/XHR 429 responses observed: {result.browser_throttle_count}")
        if result.browser_first_throttle_elapsed is not None:
            print(f"First 429 received: +{result.browser_first_throttle_elapsed:.2f}s after navigation start "
                  f"(phase: {result.browser_first_throttle_phase})")
        if result.browser_throttle_count or result.http_status == 429:
            cooldown = (f"{result.browser_retry_after_seconds} seconds"
                        if result.browser_retry_after_seconds is not None else "not specified or unparseable")
            print(f"Retry-After cooldown: {cooldown}; no automatic retry.")
    print(f"Displayed ZIP match: {result.location_match.value}")
    print(f"Warehouse context present (ignored for shipping): {result.warehouse_status_seen}")
    print(f"Cart control within product section: {result.cart_control_seen}")
    print(f"Listing page signal: {result.page_signal.value}")
    if browser:
        print("No ZIP values printed or delivery guarantee. Displayed region may be unverified.")
    else:
        print("Configured ZIPs were not sent or printed. No delivery guarantee or notification.")


async def probe_bestbuy_browser(confirmed: bool, hold_open: bool = False) -> int:
    if not confirmed:
        print("Established permission is required; use --confirm-permitted-access only if authorized.")
        return 2
    try:
        from playwright.async_api import Error, async_playwright
    except ImportError:
        print("Install the optional browser extra: uv sync --locked --extra browser")
        return 2
    try:
        async with async_playwright() as playwright, AsyncExitStack() as stack:
            browser = await playwright.firefox.launch(headless=False)
            stack.push_async_callback(browser.close)
            context = await browser.new_context(accept_downloads=False)
            stack.push_async_callback(context.close)
            print("One visible signed-out Firefox navigation. Do not sign in or solve access challenges.", flush=True)
            result = await BestBuyBrowserAdapter(await context.new_page()).probe()
            print(f"Request result: {result.status.value}; HTTP: {result.http_status or 'n/a'}")
            print(f"First-party access/throttling statuses: {result.blocked_response_statuses or 'none observed'}")
            print(f"PS5 product heading matched: {result.product_heading}")
            print(f"Sold-by-Best-Buy text marker: {result.first_party_marker}")
            print(f"Price text present: {result.price_marker}")
            print(f"Add to Cart controls on page: {result.add_to_cart_controls}")
            print(f"Unavailable text present: {result.unavailable_marker}")
            print(f"Shipping / pickup / location text: {result.shipping_marker} / {result.pickup_marker} / {result.location_marker}")
            print("Page-wide clues only; no stock alert, verified location, automatic retry or checkout.")
            if hold_open and result.status is ProbeStatus.PARSED:
                print("Firefox is open for manual inspection. Remain signed out; do not solve challenges.", flush=True)
                try:
                    await asyncio.to_thread(input, "Press Enter here to close Firefox. ")
                except EOFError:
                    pass
            return int(result.status is not ProbeStatus.PARSED)
    except Error:
        print("Firefox startup or navigation failed. Install Firefox with: uv run --locked --extra browser playwright install firefox")
        return 1


async def run_bestbuy_regions(args: argparse.Namespace, *, watch: bool) -> int:
    if not args.confirm_permitted_access:
        print("Established permission is required; use --confirm-permitted-access only if authorized.")
        return 2
    if not valid_interval_override(Vendor.BESTBUY, args.interval):
        return 2
    try:
        stores = load_bestbuy_browser_stores(args.env_file)
        config_path = args.config or Path("config/monitor.local.yaml")
        interval = (load_config(config_path).poll_interval(Vendor.BESTBUY, args.interval)
                    if args.config is not None or config_path.exists()
                    else args.interval or DEFAULT_INTERVAL_SECONDS)
        credentials = load_pushover_credentials(args.env_file) if watch else None
    except ConfigError as exc:
        print(f"Configuration error: {exc}")
        return 2
    try:
        from playwright.async_api import Error, async_playwright
    except ImportError:
        print("Install the optional browser extra: uv sync --locked --extra browser")
        return 2
    try:
        async with async_playwright() as playwright, AsyncExitStack() as stack:
            browser = await playwright.firefox.launch(headless=False)
            stack.push_async_callback(browser.close)
            adapters = []
            for zip_code, store in stores:
                context = await browser.new_context(accept_downloads=False)
                stack.push_async_callback(context.close)
                adapters.append(BestBuyRegionalBrowserAdapter(None, zip_code, store, context=context))
            print(f"Best Buy: {len(stores)} isolated store contexts, checked concurrently; "
                  f"{interval}s between completed polling cycles. Remain signed out.", flush=True)
            if watch:
                async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=False) as push_http:
                    return await watch_bestbuy_regions(adapters, PushoverClient(push_http, credentials),
                        interval_seconds=interval, high_priority=args.high_priority)
            result = await watch_bestbuy_regions(adapters, None, interval_seconds=interval, checks=len(adapters))
            if args.hold_open:
                print("Browser paused for visual inspection only. Do not sign in or solve challenges.", flush=True)
                try:
                    await asyncio.to_thread(input, "Press Enter here to close Firefox. ")
                except EOFError:
                    pass
            return result
    except Error:
        print("Firefox startup or navigation failed. Install Firefox with: uv run --locked --extra browser playwright install firefox")
        return 1


async def run_costco_browser(args: argparse.Namespace, *, watch: bool) -> int:
    if not args.acknowledge_site_terms:
        print("Costco restricts automated monitoring; --acknowledge-site-terms is required.")
        return 2
    if watch and not valid_interval_override(Vendor.COSTCO, args.interval):
        return 2
    all_regions = watch and args.all_regions
    try:
        config = load_config(args.config)
        interval = config.poll_interval(Vendor.COSTCO, args.interval) if watch else None
        if not 1 <= args.region <= len(config.locations.zip_codes):
            print("Region number is outside the configured ZIP list.")
            return 2
        credentials = load_pushover_credentials(args.env_file) if watch else None
    except ConfigError as exc:
        print(f"Configuration error: {exc}")
        return 2
    indices = list(range(1, len(config.locations.zip_codes) + 1)) if all_regions else [args.region]
    try:
        from playwright.async_api import Error, async_playwright
    except ImportError:
        print("Install the optional browser extra: uv sync --locked --extra browser")
        return 2

    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    try:
        async with async_playwright() as playwright, AsyncExitStack() as stack:
            browser = await playwright.chromium.launch(headless=False)
            stack.push_async_callback(browser.close)
            if watch:
                push_http = await stack.enter_async_context(httpx.AsyncClient(
                    timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=False,
                ))
                notifier = PushoverClient(push_http, credentials)
            regions = []
            for index in indices:
                if regions:
                    print(f"Waiting {interval}s before opening Costco region #{index}.", flush=True)
                    await asyncio.sleep(interval)
                context = await browser.new_context(accept_downloads=False)
                stack.push_async_callback(context.close)
                page = await context.new_page()
                adapter = CostcoBrowserAdapter(page, config.locations.zip_codes[index - 1])
                failure = await adapter.open()
                if failure is not None:
                    print_costco_diagnostic(failure, browser=True)
                    print("Stopped; no retry or alternate navigation.")
                    return 1
                if not watch and args.initial_only:
                    print("Initial-load diagnostic: do not interact with the window. No ZIP selection or reload.", flush=True)
                    result = await adapter.observe_initial()
                    print_costco_diagnostic(result, browser=True)
                    print("One initial navigation completed; no automatic retry or notification.")
                    return int(result.status is not ProbeStatus.PARSED or result.delivery_lookup_error_seen
                               or 429 in result.browser_fetch_error_statuses)
                print(f"Costco region #{index}. Remain signed out; do not solve access challenges.",
                      flush=True)
                if args.auto_zip:
                    selection = await adapter.select_zip()
                    print(f"ZIP selection detail: {adapter.selection_diagnostic}", flush=True)
                    if selection is ZipSelection.STOPPED:
                        print_costco_diagnostic(await adapter.wait_for_delivery(attempts=1), browser=True)
                        print("Automatic location selection stopped on unrecognized/blocked page.")
                        return 1
                    if selection is ZipSelection.ALREADY_MATCHED:
                        print("Public page already matches the selected region.", flush=True)
                    elif selection is ZipSelection.SUBMITTED:
                        print("Submitted the normal delivery ZIP form; waiting for a match.", flush=True)
                    else:
                        adapter.begin_manual_selection()
                        print("ZIP form unavailable or ambiguous; select this region manually.",
                              flush=True)
                else:
                    adapter.begin_manual_selection()
                    print(f"Select ZIP #{index} from your private config in the new Costco window.",
                          flush=True)
                print("Waiting up to two minutes for a matching standard-delivery indicator.", flush=True)
                result = await adapter.wait_for_delivery()
                print_costco_diagnostic(result, browser=True)
                if not ready(result):
                    if result.delivery_lookup_error_seen:
                        print("Costco could not determine shipping availability; this is not out-of-stock evidence.")
                    print("Matching delivery context not established; stopped.")
                    return 1
                if not watch:
                    print("Rendered delivery evidence matched the selected region.")
                    return 0
                if not all_regions:
                    adapter.prime(result)
                    print(f"Experimental Costco browser watcher started. Interval: {interval}s after completion. "
                          "Ctrl+C to stop.", flush=True)
                    return await watch_costco(
                        adapter, notifier, interval_seconds=interval,
                        high_priority=args.high_priority, require_selected_region=True,
                        zip_code=config.locations.zip_codes[index - 1],
                    )
                # Consume the first matching observation immediately, including
                # any initial possible-restock before opening other contexts.
                region = CostcoRegionMonitor(index, adapter, zip_code=config.locations.zip_codes[index - 1])
                if not await region.consume(result, notifier, high_priority=args.high_priority):
                    return 1
                regions.append(region)
            print(f"Costco watcher started for {len(regions)} isolated regions. "
                  f"One reload every {interval}s after completion, round-robin. Ctrl+C to stop.",
                  flush=True)
            return await watch_costco_regions(
                regions, notifier, interval_seconds=interval, high_priority=args.high_priority,
            )
    except Error:
        print("Browser startup or navigation failed. Check the Chromium installation; no retry.")
        return 1


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "check-config":
        try:
            config = load_config(args.config)
        except ConfigError as exc:
            print(f"Configuration error: {exc}")
            return 2
        print("Configuration valid.")
        print(f"Pickup radius: {config.locations.pickup_radius_miles} miles")
        print(f"Configured ZIP count: {len(config.locations.zip_codes)} (values hidden)")
        ceiling = config.price_policy.ceiling
        print(f"Standalone price ceiling: ${ceiling:.2f}" if ceiling is not None else "Standalone price ceiling unset; price-filtered alerts disabled.")
        print(f"Configured retailers: {len(config.retailers)} (not live integrations)")
        for vendor in Vendor:
            print(f"{vendor.value} polling interval: {config.poll_interval(vendor)}s")
        return 0
    if args.command == "probe-playstation":
        return asyncio.run(probe_playstation(args.acknowledge_site_terms))
    if args.command in {"probe-bestbuy-browser", "watch-bestbuy-browser"}:
        try:
            if args.command == "watch-bestbuy-browser" or args.regional:
                return asyncio.run(run_bestbuy_regions(args, watch=args.command == "watch-bestbuy-browser"))
            return asyncio.run(probe_bestbuy_browser(args.confirm_permitted_access, args.hold_open))
        except KeyboardInterrupt:
            print("Best Buy diagnostic stopped.")
            return 0
    if args.command == "probe-playstation-inventory":
        return asyncio.run(probe_playstation_inventory(args.confirm_permitted_access))
    if args.command in {"watch-playstation", "watch-playstation-inventory"}:
        try:
            return asyncio.run(run_playstation_watch(args, inventory=args.command == "watch-playstation-inventory"))
        except KeyboardInterrupt:
            print("Watcher stopped.")
            return 0
    if args.command in {"probe-costco", "watch-costco"}:
        try:
            return asyncio.run(run_costco(args, watch=args.command == "watch-costco"))
        except KeyboardInterrupt:
            print("Watcher stopped.")
            return 0
    if args.command in {"probe-costco-inventory", "watch-costco-inventory"}:
        try:
            return asyncio.run(run_costco_inventory(args, watch=args.command == "watch-costco-inventory"))
        except KeyboardInterrupt:
            print("Inventory watcher stopped.")
            return 0
    if args.command == "test-costco-inventory-notification":
        return asyncio.run(test_costco_inventory_notification(args))
    if args.command in {"probe-target-inventory", "watch-target-inventory"}:
        try:
            return asyncio.run(run_target_inventory(args, watch=args.command == "watch-target-inventory"))
        except KeyboardInterrupt:
            print("Target watcher stopped.")
            return 0
    if args.command in {"probe-costco-browser", "watch-costco-browser"}:
        try:
            return asyncio.run(run_costco_browser(args, watch=args.command == "watch-costco-browser"))
        except KeyboardInterrupt:
            print("Browser watcher stopped.")
            return 0
    if args.command == "simulate":
        run_simulation()
        return 0
    if args.command == "notify-test":
        return asyncio.run(notify_test(args.env_file, args.high_priority))
    return 2


def entrypoint():
    raise SystemExit(main())
