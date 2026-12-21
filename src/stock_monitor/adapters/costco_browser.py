"""Render Costco's public listing in a fresh, user-configured browser context.

No login, private endpoints, transferred cookies, stealth settings or challenge
solving. Delivery ZIP selection uses only the normal visible public form.
"""

import asyncio
import math
import re
from dataclasses import replace
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from enum import StrEnum
from time import monotonic
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from .costco import (
    LISTING, MAX_HTML_BYTES, CostcoProbeResult, DeliveryClue, LocationMatch, parse_listing,
)
from .public_page import ProbeStatus

if TYPE_CHECKING:
    from playwright.async_api import Locator, Page, Response


def is_listing_url(url: str) -> bool:
    """Accept only the pinned item on Costco's US storefront (including slug redirects)."""
    try:
        parts = urlsplit(url)
        segments = [segment for segment in parts.path.split("/") if segment]
        return (
            parts.scheme == "https" and parts.hostname == "www.costco.com"
            and parts.port in (None, 443) and not parts.username and not parts.password
            and len(segments) in (3, 4) and segments[:2] == ["p", "-"]
            and segments[-1] == LISTING.product_id
        )
    except ValueError:
        return False


def ready(result: CostcoProbeResult) -> bool:
    """Require the selected region and explicit standard delivery evidence."""
    return (
        result.status is ProbeStatus.PARSED
        and result.product_section_matched
        and not result.delivery_lookup_error_seen
        and 429 not in result.browser_fetch_error_statuses
        and result.location_match is LocationMatch.CONFIGURED
        and result.delivery_clue in (DeliveryClue.AVAILABLE, DeliveryClue.UNAVAILABLE)
    )


class ZipSelection(StrEnum):
    ALREADY_MATCHED = "already_matched"
    SUBMITTED = "submitted"
    MANUAL_REQUIRED = "manual_required"
    STOPPED = "stopped"


def retry_after_seconds(value: str | None) -> int | None:
    """Parse only the standard cooldown header; do not return raw metadata."""
    if not value or len(value) > 128:
        return None
    value = value.strip()
    if re.fullmatch(r"[0-9]{1,9}", value):
        return int(value)
    try:
        deadline = parsedate_to_datetime(value)
        if deadline.tzinfo is None:
            return None
        return max(0, math.ceil((deadline - datetime.now(timezone.utc)).total_seconds()))
    except (TypeError, ValueError, OverflowError):
        return None


def _response_cooldown(response: "Response") -> int | None:
    try:
        return retry_after_seconds(response.headers.get("retry-after"))
    except Exception:
        return None


class CostcoBrowserAdapter:
    def __init__(self, page: "Page", zip_code: str):
        self._page = page
        self._zip_code = zip_code
        self._http_status: int | None = None
        self._initial: CostcoProbeResult | None = None
        self._fetch_errors: set[int] = set()
        self._reset_network_observation("initial_navigation")
        self._page.on("response", self._observe_response)
        self.selection_diagnostic = "not attempted"

    def _reset_network_observation(self, phase: str) -> None:
        self._fetch_errors.clear()
        self._fetch_response_count = 0
        self._throttle_count = 0
        self._first_throttle_elapsed = None
        self._first_throttle_phase = None
        self._retry_after = None
        self._phase = phase
        self._navigation_started = monotonic()

    def begin_manual_selection(self) -> None:
        self._phase = "manual_selection_window"

    def _network_details(self) -> dict:
        return {
            "browser_fetch_error_statuses": tuple(sorted(self._fetch_errors)),
            "browser_fetch_response_count": self._fetch_response_count,
            "browser_throttle_count": self._throttle_count,
            "browser_first_throttle_elapsed": self._first_throttle_elapsed,
            "browser_first_throttle_phase": self._first_throttle_phase,
            "browser_retry_after_seconds": self._retry_after,
        }

    def _observe_response(self, response: "Response") -> None:
        """Observe timing, counts, status and Retry-After from normal traffic.

        No URLs, raw headers, bodies, tokens or parameters are stored or printed.
        Codes are not attributed to a particular inventory endpoint.
        """
        try:
            parts = urlsplit(response.url)
            host = parts.hostname or ""
            if not (parts.scheme == "https" and (host == "costco.com" or host.endswith(".costco.com"))
                    and response.request.resource_type in {"fetch", "xhr"}):
                return
            self._fetch_response_count += 1
            if response.status in {403, 429, 500, 502, 503, 504}:
                self._fetch_errors.add(response.status)
            if response.status == 429:
                self._throttle_count += 1
                if self._first_throttle_elapsed is None:
                    self._first_throttle_elapsed = round(max(0, monotonic() - self._navigation_started), 2)
                    self._first_throttle_phase = self._phase
                delay = _response_cooldown(response)
                if delay is not None:
                    self._retry_after = max(delay, self._retry_after or 0)
        except Exception:
            pass

    def _failure(self, status: ProbeStatus) -> CostcoProbeResult:
        return replace(parse_listing(""), status=status, http_status=self._http_status,
                       **self._network_details())

    async def _navigate(self, *, reload: bool) -> CostcoProbeResult | None:
        self._http_status = None
        self._reset_network_observation("watch_reload" if reload else "initial_navigation")
        try:
            if reload:
                if not is_listing_url(self._page.url):
                    return self._failure(ProbeStatus.UNRECOGNIZED_PRODUCT)
                response = await self._page.reload(wait_until="domcontentloaded", timeout=30_000)
            else:
                response = await self._page.goto(
                    LISTING.url, wait_until="domcontentloaded", timeout=30_000,
                )
            if response is None:
                return self._failure(ProbeStatus.REQUEST_FAILED)
            self._http_status = response.status
            if response.status != 200:
                if response.status == 429:
                    delay = _response_cooldown(response)
                    if delay is not None:
                        self._retry_after = max(delay, self._retry_after or 0)
                return self._failure(ProbeStatus.HTTP_ERROR)
            if not is_listing_url(self._page.url):
                return self._failure(ProbeStatus.UNRECOGNIZED_PRODUCT)
            return None
        except Exception:
            # Browser transport errors may contain URL or page details. Do not
            # display them or retry. Cancellation is not caught here.
            return self._failure(ProbeStatus.REQUEST_FAILED)

    async def open(self) -> CostcoProbeResult | None:
        """One initial navigation; no interaction with checkout or login."""
        return await self._navigate(reload=False)

    async def _snapshot(self) -> CostcoProbeResult:
        try:
            if not is_listing_url(self._page.url):
                return self._failure(ProbeStatus.UNRECOGNIZED_PRODUCT)
            # A challenge page sometimes returns 200. Do not attempt to solve
            # it. This checks ordinary document metadata without interacting.
            title = (await self._page.title()).casefold()
            if any(marker in title for marker in (
                "access denied", "request blocked", "verify you are human",
                "security check", "just a moment", "captcha",
            )):
                return self._failure(ProbeStatus.HTTP_ERROR)
            html = await self._page.content()
            if len(html.encode("utf-8")) > MAX_HTML_BYTES:
                return self._failure(ProbeStatus.RESPONSE_TOO_LARGE)
            return replace(parse_listing(html, (self._zip_code,)), http_status=self._http_status,
                           **self._network_details())
        except Exception:
            return self._failure(ProbeStatus.REQUEST_FAILED)

    async def _find_zip_opener(self) -> "Locator | None":
        """Only select user-confirmed controls on the pinned listing.

        Costco can render the ZIP as a clickable text element with an
        accessible name different from its visible label. Scope a numeric
        label to the product's purchase card rather than choosing blindly
        between the header and product copies.
        """
        role_button = self._page.get_by_role(
            "button", name="Change ZIP Code", exact=True,
        ).filter(visible=True)
        role_count = await role_button.count()
        if role_count == 1:
            self.selection_diagnostic = "opener: exact accessible Change ZIP Code button"
            return role_button

        # Verified on the live public listing: the header and product card
        # expose identical accessible names. Restrict to the main landmark.
        delivery_button = self._page.get_by_role("main").get_by_role(
            "button", name=re.compile(r"^ZIP Code [0-9]{5}(?:-[0-9]{4})?, current delivery location$", re.I),
        ).filter(visible=True)
        if await delivery_button.count() == 1:
            self.selection_diagnostic = "opener: accessible delivery ZIP button in main"
            return delivery_button

        text_button = self._page.get_by_text("Change ZIP Code", exact=True).filter(visible=True)
        text_count = await text_button.count()
        if text_count == 1:
            self.selection_diagnostic = "opener: unique visible Change ZIP Code label"
            return text_button

        zip_name = re.compile(r"^[0-9]{5}(?:-[0-9]{4})?$")
        heading = self._page.get_by_text(
            re.compile(r"^How\s+To\s+Get\s+It$", re.I),
        ).filter(visible=True)
        heading_count = await heading.count()
        scoped_count = 0
        if heading_count == 1:
            scope = heading
            for _ in range(4):
                scope = scope.locator("xpath=..")
                if await scope.count() != 1:
                    break
                # Do not let the search broaden into the whole page/header.
                if await scope.evaluate("(element) => element.tagName") in {"MAIN", "BODY", "HTML"}:
                    break
                scoped_zip = scope.get_by_text(zip_name).filter(visible=True)
                scoped_count = await scoped_zip.count()
                if scoped_count == 1:
                    self.selection_diagnostic = "opener: unique ZIP label in How To Get It card"
                    return scoped_zip
                if scoped_count > 1:
                    break

        zip_role = self._page.get_by_role("link", name=zip_name).or_(
            self._page.get_by_role("button", name=zip_name),
        ).filter(visible=True)
        zip_role_count = await zip_role.count()
        if zip_role_count == 1 and role_count <= 1 and text_count <= 1 and scoped_count <= 1:
            self.selection_diagnostic = "opener: unique visible ZIP link or button"
            return zip_role

        self.selection_diagnostic = (
            f"opener not unique/present (accessible button: {role_count}, "
            f"visible label: {text_count}, purchase heading: {heading_count}, "
            f"scoped ZIP labels: {scoped_count}, ZIP links/buttons: {zip_role_count})"
        )
        return None

    async def select_zip(self, *, attempts: int = 10) -> ZipSelection:
        """Try the user-verified public ZIP form once, otherwise hand off."""
        if attempts < 1:
            raise ValueError("At least one snapshot is required")
        phase = "waiting for recognized listing"
        self.selection_diagnostic = phase
        try:
            for attempt in range(attempts):
                result = await self._snapshot()
                if 429 in result.browser_fetch_error_statuses or (
                    result.delivery_lookup_error_seen and 403 in result.browser_fetch_error_statuses
                ):
                    self.selection_diagnostic = (
                        f"site fetch denied or throttled ({result.browser_fetch_error_statuses}); stopped"
                    )
                    return ZipSelection.STOPPED
                if ready(result):
                    self.selection_diagnostic = "already matched; no form needed"
                    return ZipSelection.ALREADY_MATCHED
                if result.location_match is LocationMatch.CONFIGURED and result.delivery_lookup_error_seen:
                    self.selection_diagnostic = "ZIP already matches but shipping lookup failed; no repeat submission"
                    return ZipSelection.ALREADY_MATCHED
                if (
                    result.status not in (ProbeStatus.PARSED, ProbeStatus.UNRECOGNIZED_PRODUCT)
                    or not is_listing_url(self._page.url)
                ):
                    self.selection_diagnostic = "listing blocked or not recognized"
                    return ZipSelection.STOPPED
                if result.status is ProbeStatus.PARSED and result.product_section_matched:
                    phase = "locating ZIP opener"
                    opener = await self._find_zip_opener()
                    if opener is not None:
                        if 429 in self._fetch_errors:
                            self.selection_diagnostic = "site fetch throttled before ZIP interaction; stopped"
                            return ZipSelection.STOPPED
                        phase = "clicking ZIP opener"
                        # Retain which selector succeeded in the diagnostics.
                        phase = f"{phase} ({self.selection_diagnostic})"
                        self._phase = "automatic_zip_selection"
                        await opener.click(timeout=5_000)
                        break
                if attempt + 1 < attempts:
                    await asyncio.sleep(1)
            else:
                return ZipSelection.MANUAL_REQUIRED

            phase = "waiting for visible ZIP drawer"
            drawer = self._page.get_by_role(
                "dialog", name="Change Delivery Location", exact=True,
            ).filter(visible=True)
            await drawer.wait_for(state="visible", timeout=5_000)
            if await drawer.count() != 1:
                self.selection_diagnostic = "delivery drawer not unique"
                return ZipSelection.MANUAL_REQUIRED

            # Live DOM inspection: ZIP Code is an associated HTML label,
            # not a placeholder. Scope both controls to the named dialog.
            phase = "locating labeled ZIP textbox"
            field = drawer.get_by_role("textbox", name="ZIP Code", exact=True).filter(visible=True)
            await field.wait_for(state="visible", timeout=5_000)
            phase = "locating delivery submit button"
            submit = drawer.get_by_role(
                "button", name="Change Delivery Location", exact=True
            ).filter(visible=True)
            await submit.wait_for(state="visible", timeout=5_000)
            field_count, submit_count = await field.count(), await submit.count()
            if field_count != 1 or submit_count != 1:
                self.selection_diagnostic = (
                    f"drawer controls not unique (ZIP field: {field_count}, submit: {submit_count})"
                )
                return ZipSelection.MANUAL_REQUIRED
            status = await self._snapshot()
            # A modal may hide the underlying listing from the accessibility
            # tree. It was identified before opening; require the same URL,
            # no detected challenge/error, and the verified dialog above.
            if (status.status not in (ProbeStatus.PARSED, ProbeStatus.UNRECOGNIZED_PRODUCT)
                    or not is_listing_url(self._page.url) or 429 in status.browser_fetch_error_statuses):
                self.selection_diagnostic = "listing not recognized after opening drawer"
                return ZipSelection.STOPPED
            phase = "filling ZIP field"
            await field.fill(self._zip_code, timeout=5_000)
            phase = "verifying ZIP field value"
            if await field.input_value(timeout=5_000) != self._zip_code:
                self.selection_diagnostic = "ZIP field did not retain configured value"
                return ZipSelection.MANUAL_REQUIRED
            phase = "submitting delivery form"
            if 429 in self._fetch_errors:
                self.selection_diagnostic = "site fetch throttled before ZIP submission; stopped"
                return ZipSelection.STOPPED
            await submit.click(timeout=5_000)
            self.selection_diagnostic += "; ZIP drawer submitted"
            return ZipSelection.SUBMITTED
        except Exception as exc:
            # Never print exception content: Playwright may include the ZIP
            # or DOM values. The type and sanitized stage suffice.
            self.selection_diagnostic = f"{phase} failed ({type(exc).__name__})"
            status = await self._snapshot()
            if (status.status not in (ProbeStatus.PARSED, ProbeStatus.UNRECOGNIZED_PRODUCT)
                    or 429 in status.browser_fetch_error_statuses):
                return ZipSelection.STOPPED
            if not is_listing_url(self._page.url):
                return ZipSelection.STOPPED
            return ZipSelection.MANUAL_REQUIRED

    async def observe_initial(self, *, attempts: int = 15) -> CostcoProbeResult:
        """Observe only the initial rendered DOM; never select or send a ZIP."""
        if attempts < 1:
            raise ValueError("At least one snapshot is required")
        for attempt in range(attempts):
            result = await self._snapshot()
            if (429 in result.browser_fetch_error_statuses or
                    (result.delivery_lookup_error_seen and 403 in result.browser_fetch_error_statuses)
                    or result.status not in (ProbeStatus.PARSED, ProbeStatus.UNRECOGNIZED_PRODUCT)
                    or not is_listing_url(self._page.url)):
                return result
            if attempt + 1 < attempts:
                await asyncio.sleep(1)
        return result

    async def wait_for_delivery(self, *, attempts: int = 120) -> CostcoProbeResult:
        """Wait on the live DOM only, with no new navigation during setup.

        A valid matching region with unambiguous status ends the wait. Lack of
        markers may be due to loading or user selection; the finite deadline
        returns the last diagnostic rather than guessing.
        """
        if attempts < 1:
            raise ValueError("At least one snapshot is required")
        last = self._failure(ProbeStatus.REQUEST_FAILED)
        for attempt in range(attempts):
            last = await self._snapshot()
            if ready(last):
                return last
            if 429 in last.browser_fetch_error_statuses or (
                last.delivery_lookup_error_seen and 403 in last.browser_fetch_error_statuses
            ):
                return last
            if last.status not in (ProbeStatus.PARSED, ProbeStatus.UNRECOGNIZED_PRODUCT):
                return last
            # An ordinary page can initially be loading; an unexpected URL
            # (including a login redirect) is not part of that same page.
            if not is_listing_url(self._page.url):
                return last
            if attempt + 1 < attempts:
                await asyncio.sleep(1)
        return last

    def prime(self, result: CostcoProbeResult) -> None:
        """Reuse the successful setup observation for the watcher's first check."""
        if not ready(result):
            raise ValueError("Browser delivery context is not verified")
        self._initial = result

    async def probe(self) -> CostcoProbeResult:
        if self._initial is not None:
            result, self._initial = self._initial, None
            return result
        failure = await self._navigate(reload=True)
        if failure is not None:
            return failure
        # The user's selection should persist in this isolated context.
        # Wait briefly for ordinary client-side rendering, then stop on
        # an unresolved/changed location rather than repeatedly guessing.
        return await self.wait_for_delivery(attempts=15)
