"""Render Costco's public listing in a fresh, user-configured browser context.

No login, private endpoints, transferred cookies, stealth settings or challenge
solving. Delivery ZIP selection uses only the normal visible public form.
"""

import asyncio
import re
from dataclasses import replace
from enum import StrEnum
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from .costco import (
    LISTING, MAX_HTML_BYTES, CostcoProbeResult, DeliveryClue, LocationMatch, parse_listing,
)
from .public_page import ProbeStatus

if TYPE_CHECKING:
    from playwright.async_api import Page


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
        and result.location_match is LocationMatch.CONFIGURED
        and result.delivery_clue in (DeliveryClue.AVAILABLE, DeliveryClue.UNAVAILABLE)
    )


class ZipSelection(StrEnum):
    ALREADY_MATCHED = "already_matched"
    SUBMITTED = "submitted"
    MANUAL_REQUIRED = "manual_required"
    STOPPED = "stopped"


class CostcoBrowserAdapter:
    def __init__(self, page: "Page", zip_code: str):
        self._page = page
        self._zip_code = zip_code
        self._http_status: int | None = None
        self._initial: CostcoProbeResult | None = None

    def _failure(self, status: ProbeStatus) -> CostcoProbeResult:
        return replace(parse_listing(""), status=status, http_status=self._http_status)

    async def _navigate(self, *, reload: bool) -> CostcoProbeResult | None:
        self._http_status = None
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
            return replace(parse_listing(html, (self._zip_code,)), http_status=self._http_status)
        except Exception:
            return self._failure(ProbeStatus.REQUEST_FAILED)

    async def select_zip(self, *, attempts: int = 10) -> ZipSelection:
        """Try the user-verified public ZIP form once, otherwise hand off.

        Use exact accessible text or the visible ZIP link/control. Ambiguous
        selectors never cause an arbitrary click. Do not submit twice.
        """
        if attempts < 1:
            raise ValueError("At least one snapshot is required")
        try:
            for attempt in range(attempts):
                result = await self._snapshot()
                if ready(result):
                    return ZipSelection.ALREADY_MATCHED
                if (
                    result.status not in (ProbeStatus.PARSED, ProbeStatus.UNRECOGNIZED_PRODUCT)
                    or not is_listing_url(self._page.url)
                ):
                    return ZipSelection.STOPPED
                if result.status is ProbeStatus.PARSED and result.product_section_matched:
                    opener = self._page.get_by_role(
                        "button", name="Change ZIP Code", exact=True,
                    ).filter(visible=True)
                    count = await opener.count()
                    if count > 1:
                        return ZipSelection.MANUAL_REQUIRED
                    if count == 0:
                        # A page with available inventory may not have the
                        # separate change button. The visible delivery ZIP is
                        # also a public opener, but only use it if unique.
                        zip_name = re.compile(r"^[0-9]{5}(?:-[0-9]{4})?$")
                        opener = self._page.get_by_role("link", name=zip_name).or_(
                            self._page.get_by_role("button", name=zip_name)
                        ).filter(visible=True)
                        count = await opener.count()
                        if count > 1:
                            return ZipSelection.MANUAL_REQUIRED
                    if count == 1:
                        await opener.click(timeout=5_000)
                        break
                if attempt + 1 < attempts:
                    await asyncio.sleep(1)
            else:
                return ZipSelection.MANUAL_REQUIRED

            field = self._page.get_by_placeholder("ZIP Code", exact=True).filter(visible=True)
            submit = self._page.get_by_role(
                "button", name="Change Delivery Location", exact=True
            ).filter(visible=True)
            await field.wait_for(state="visible", timeout=5_000)
            await submit.wait_for(state="visible", timeout=5_000)
            if await field.count() != 1 or await submit.count() != 1:
                return ZipSelection.MANUAL_REQUIRED
            status = await self._snapshot()
            if status.status is not ProbeStatus.PARSED or not is_listing_url(self._page.url):
                return ZipSelection.STOPPED
            await field.fill(self._zip_code, timeout=5_000)
            await submit.click(timeout=5_000)
            return ZipSelection.SUBMITTED
        except Exception:
            # No error details (the field can contain a private ZIP). Do not
            # attempt to submit again; let the user inspect the normal form.
            status = await self._snapshot()
            if status.status not in (ProbeStatus.PARSED, ProbeStatus.UNRECOGNIZED_PRODUCT):
                return ZipSelection.STOPPED
            if not is_listing_url(self._page.url):
                return ZipSelection.STOPPED
            return ZipSelection.MANUAL_REQUIRED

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
