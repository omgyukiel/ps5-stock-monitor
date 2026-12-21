"""Compose validated sources, long-lived transports, and independent vendor tasks."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field

import httpx

from .adapters.bestbuy_browser import BestBuyBrowserAdapter, BestBuyRegionalBrowserAdapter
from .adapters.costco_inventory import CostcoInventoryAdapter
from .adapters.playstation_inventory import PlayStationInventoryAdapter
from .adapters.target_inventory import TargetInventoryAdapter
from .bestbuy_browser_watch import watch_bestbuy_regions
from .config import ConfigError, MonitorConfig, RegionalSettings, required_env
from .costco_inventory_watch import watch_costco_inventory
from .models import Vendor
from .monitor_status import MonitorStatus
from .notifications import DeliveryResult, PushoverClient, PushoverMessage
from .playstation_inventory_watch import watch_playstation_inventory
from .polling import DEFAULT_INTERVAL_SECONDS, validate_interval, validate_inventory_interval_range
from .signals import ProbeStatus
from .target_inventory_watch import watch_target_inventory


@dataclass(frozen=True)
class SourcePlan:
    vendor: Vendor
    interval: int
    interval_range: tuple[int, int] | None = None
    zip_codes: tuple[str, ...] = field(default=(), repr=False)
    client_id: str = field(default="", repr=False)
    key: str = field(default="", repr=False)
    visitor_id: str = field(default="", repr=False)
    page_only: bool = False
    headless: bool = False


def prepare_sources(
    config: MonitorConfig, vendors: tuple[Vendor, ...], env: dict[str, str], *,
    interval: int | None = None,
    interval_range: tuple[int, int] | None = None, page_only: bool = False,
    watch: bool = True, headless: bool | None = None,
) -> tuple[SourcePlan, ...]:
    """Validate every selected source before opening any network client."""
    if not vendors or len(set(vendors)) != len(vendors):
        raise ConfigError("Select at least one distinct vendor.")
    if (interval is not None or interval_range is not None) and len(vendors) != 1:
        raise ConfigError("An interval override requires one selected vendor.")
    if interval_range is not None and (vendors != (Vendor.COSTCO,) or not watch):
        raise ConfigError("A random interval range applies only to Costco watch.")
    if interval is not None and interval_range is not None:
        raise ConfigError("Use either a fixed interval or an interval range.")
    if page_only and (watch or vendors != (Vendor.BESTBUY,)):
        raise ConfigError("Page-only mode applies only to a Best Buy probe.")
    if headless is not None and Vendor.BESTBUY not in vendors:
        raise ConfigError("Browser mode applies only to Best Buy.")
    plans = []
    for vendor in vendors:
        settings = config.retailers.source(vendor)
        if watch and not settings.enabled:
            raise ConfigError(f"{vendor.value} is disabled in private configuration.")
        cadence = settings.poll_interval_seconds
        if interval is not None:
            cadence = interval
        elif interval_range is not None:
            cadence = interval_range
        try:
            bounds = validate_inventory_interval_range(cadence) if isinstance(cadence, tuple) else None
            seconds = DEFAULT_INTERVAL_SECONDS if bounds else validate_interval(vendor, cadence)
        except ValueError as exc:
            raise ConfigError(str(exc)) from None
        zips = ()
        if isinstance(settings, RegionalSettings) and not page_only:
            zips = settings.zip_codes
            if not zips:
                raise ConfigError(f"{vendor.value}: set private zip_codes in monitor.local.yaml.")
        fields = {}
        if vendor is Vendor.COSTCO:
            fields["client_id"] = required_env(env, "COSTCO_INVENTORY_CLIENT_ID")
        elif vendor is Vendor.TARGET:
            fields["key"] = required_env(env, "TARGET_INVENTORY_KEY")
            fields["visitor_id"] = required_env(env, "TARGET_INVENTORY_VISITOR_ID")
        elif vendor is Vendor.BESTBUY:
            fields["headless"] = settings.headless if headless is None else headless
            try:
                from playwright.async_api import async_playwright  # noqa: F401
            except ImportError:
                raise ConfigError("Install Firefox support: uv sync --locked --extra browser") from None
        plans.append(SourcePlan(vendor, seconds, bounds, zips, page_only=page_only, **fields))
    return tuple(plans)


class NotificationFailure(Exception):
    """A stock-message delivery was rejected or uncertain."""


class StopOnFailedDelivery:
    """Prevent additional deliveries after any shared Pushover failure."""

    def __init__(self, client: PushoverClient):
        self._client = client
        self._lock = asyncio.Lock()
        self._failed = False

    async def send(self, message: PushoverMessage) -> DeliveryResult:
        async with self._lock:
            if self._failed:
                raise NotificationFailure
            try:
                result = await self._client.send(message)
            except Exception:
                self._failed = True
                raise NotificationFailure from None
            if not result.accepted:
                self._failed = True
                print(f"Pushover delivery not confirmed: {result.status.value}. No automatic retry.", flush=True)
                raise NotificationFailure
            return result


async def supervise(jobs: dict[Vendor, Callable[[], Awaitable[int]]],
                    monitor: MonitorStatus | None = None) -> int:
    """Keep other vendors running on a source failure; cancel all on alert failure."""
    results = {}

    async def run(vendor, job):
        if monitor is not None:
            monitor.lifecycle(vendor, "running")
        print(f"{vendor.value}: RUNNING", flush=True)
        try:
            code = await job()
        except NotificationFailure:
            if monitor is not None:
                monitor.lifecycle(vendor, "failed")
                monitor.notification_failed()
            raise
        except asyncio.CancelledError:
            if monitor is not None:
                monitor.lifecycle(vendor, "cancelled")
            raise
        except Exception as exc:
            # Raw exceptions may contain request URLs, credentials or ZIPs.
            print(f"{vendor.value}: {type(exc).__name__} during monitoring.", flush=True)
            code = 1
        results[vendor] = code
        if monitor is not None:
            monitor.lifecycle(vendor, "failed" if code else "stopped")
        print(f"{vendor.value}: {'STOPPED — failed; no automatic restart' if code else 'STOPPED — completed'}",
              flush=True)

    notification_failed = False
    try:
        async with asyncio.TaskGroup() as group:
            for vendor, job in jobs.items():
                group.create_task(run(vendor, job), name=vendor.value)
    except* NotificationFailure:
        notification_failed = True
        print("Shared notification delivery failed. All vendor tasks stopped; inspect your phone before restarting.",
              flush=True)
    return int(notification_failed or any(results.values()))


def quiet_http_logging():
    # HTTPX logs include query strings. Never emit retailer credential-bearing URLs.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.CRITICAL)


async def run_watch(plans, credentials, *, high_priority=False, monitor: MonitorStatus | None = None) -> int:
    quiet_http_logging()
    async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=False) as http:
        notifier = StopOnFailedDelivery(PushoverClient(http, credentials))
        return await supervise({
            plan.vendor: lambda plan=plan: run_source(plan, notifier, high_priority=high_priority, monitor=monitor)
            for plan in plans
        }, monitor=monitor)


async def run_source(plan: SourcePlan, notifier=None, *, high_priority=False, hold_open=False,
                     monitor: MonitorStatus | None = None) -> int:
    """Use the same adapter for probes and watchers. None means no notifications."""
    quiet_http_logging()
    if plan.vendor is Vendor.BESTBUY:
        return await run_bestbuy(plan, notifier, high_priority=high_priority, hold_open=hold_open, monitor=monitor)

    interval = plan.interval
    cadence = f"{plan.interval_range[0]}–{plan.interval_range[1]}s (random)" if plan.interval_range else f"{interval}s"
    if notifier is not None:
        print(f"{plan.vendor.value}: {cadence} after completed checks; no automatic retry.", flush=True)
    async with httpx.AsyncClient(follow_redirects=False) as http:
        if plan.vendor is Vendor.COSTCO:
            adapter = CostcoInventoryAdapter(http, plan.client_id)
            if notifier is not None:
                return await watch_costco_inventory(adapter, notifier, interval_seconds=interval,
                    interval_range=plan.interval_range, high_priority=high_priority, monitor=monitor)
            result = await adapter.probe()
            print(f"Costco: request: {result.status.value}; HTTP: {result.http_status or 'n/a'}")
            print(f"Availability: {result.availability.value}")
            if result.reason is not None:
                print(f"Validation: {result.reason.value}")
            print("Delivery eligibility is unverified. No notification.")
            return int(result.status is not ProbeStatus.PARSED)

        if plan.vendor is Vendor.PLAYSTATION:
            adapter = PlayStationInventoryAdapter(http)
            if notifier is not None:
                return await watch_playstation_inventory(adapter, notifier, interval_seconds=interval,
                                                         high_priority=high_priority, monitor=monitor)
            result = await adapter.probe()
            print(f"PlayStation Direct: request: {result.status.value}; HTTP: {result.http_status or 'n/a'}")
            print(f"Availability: {result.availability.value}")
            if result.stock_status is not None:
                print(f"Stock status: {result.stock_status}")
            print("Delivery eligibility is unverified. No notification.")
            return int(result.status is not ProbeStatus.PARSED)

        if plan.vendor is Vendor.TARGET:
            adapter = TargetInventoryAdapter(http, plan.key, plan.visitor_id)
            if notifier is not None:
                return await watch_target_inventory(adapter, notifier, search_zips=plan.zip_codes,
                    interval_seconds=interval, high_priority=high_priority, monitor=monitor)
            for index, zip_code in enumerate(plan.zip_codes):
                if index:
                    await asyncio.sleep(interval)
                result = await adapter.probe(zip_code)
                print(f"Target ZIP {zip_code}: {result.status.value}; HTTP: {result.http_status or 'n/a'}; "
                      f"availability: {result.availability.value}; available locations: {result.location_count}")
                if result.status is not ProbeStatus.PARSED:
                    print("Stopped; no automatic retry or alternate endpoint.")
                    return 1
            print("Pickup eligibility is unverified. No notification.")
            return 0
    raise ValueError("Unknown source")


async def run_bestbuy(plan: SourcePlan, notifier, *, high_priority=False, hold_open=False,
                      monitor: MonitorStatus | None = None) -> int:
    if hold_open and plan.headless:
        raise ConfigError("--hold-open requires headed Firefox; use --headed.")
    from playwright.async_api import Error, async_playwright

    try:
        async with async_playwright() as playwright, AsyncExitStack() as stack:
            # Location is chosen through the explicit ZIP form. Decline device
            # location requests in the temporary browser; do not spoof a location.
            mode = "headless" if plan.headless else "headed"
            print(f"Best Buy: launching Firefox ({mode}).", flush=True)
            browser = await playwright.firefox.launch(
                headless=plan.headless, firefox_user_prefs={"permissions.default.geo": 2},
            )
            stack.push_async_callback(browser.close)
            if plan.page_only:
                context = await browser.new_context(accept_downloads=False)
                stack.push_async_callback(context.close)
                result = await BestBuyBrowserAdapter(await context.new_page()).probe()
                print(f"Request result: {result.status.value}; HTTP: {result.http_status or 'n/a'}")
                print(f"First-party access/throttling statuses: {result.blocked_response_statuses or 'none observed'}")
                print(f"PS5 product heading matched: {result.product_heading}")
                print(f"Sold-by-Best-Buy text marker: {result.first_party_marker}")
                print(f"Price text present: {result.price_marker}")
                print(f"Add to Cart controls on page: {result.add_to_cart_controls}")
                print(f"Unavailable text present: {result.unavailable_marker}")
                print(f"Shipping / pickup / location text: {result.shipping_marker} / {result.pickup_marker} / {result.location_marker}")
                print("Page-wide clues only; no verified location or notification.")
                code = int(result.status is not ProbeStatus.PARSED)
            else:
                adapters = []
                for zip_code in plan.zip_codes:
                    context = await browser.new_context(accept_downloads=False)
                    stack.push_async_callback(context.close)
                    adapters.append(BestBuyRegionalBrowserAdapter(None, zip_code, context=context))
                print(f"Best Buy: {len(adapters)} isolated contexts, checked concurrently; "
                      f"{plan.interval}s between completed cycles. Remain signed out.", flush=True)
                code = await watch_bestbuy_regions(adapters, notifier, interval_seconds=plan.interval,
                    high_priority=high_priority, checks=len(adapters) if notifier is None else None, monitor=monitor)
            if hold_open and notifier is None:
                print("Browser paused for visual inspection only. Remain signed out; do not solve challenges.")
                try:
                    await asyncio.to_thread(input, "Press Enter to close Firefox. ")
                except EOFError:
                    pass
            return code
    except Error:
        print("Best Buy Firefox startup/navigation failed; no automatic retry. "
              "Install Firefox with: uv run --locked --extra browser playwright install firefox")
        return 1
