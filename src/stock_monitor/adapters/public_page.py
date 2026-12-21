"""Shared read-only HTML transport for explicit public listing diagnostics."""

from dataclasses import dataclass
from enum import StrEnum

import httpx


class ProbeStatus(StrEnum):
    PARSED = "parsed"
    HTTP_ERROR = "http_error"
    REQUEST_FAILED = "request_failed"
    NON_HTML = "non_html"
    NON_JSON = "non_json"
    INVALID_JSON = "invalid_json"
    INVALID_INVENTORY = "invalid_inventory"
    RESPONSE_TOO_LARGE = "response_too_large"
    UNRECOGNIZED_PRODUCT = "unrecognized_product"


class PageSignal(StrEnum):
    POSSIBLE_RESTOCK = "possible_restock"
    UNAVAILABLE_INDICATOR = "unavailable_indicator"
    CONFLICTING = "conflicting"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class HtmlResponse:
    status: ProbeStatus
    http_status: int | None = None
    html: str | None = None


async def fetch_public_html(
    client: httpx.AsyncClient, url: str, *, user_agent: str, max_bytes: int,
) -> HtmlResponse:
    """One bounded GET; never follow redirects, retry, or switch endpoints."""
    try:
        async with client.stream(
            "GET", url, follow_redirects=False,
            headers={"User-Agent": user_agent, "Accept": "text/html"},
            timeout=httpx.Timeout(15.0, connect=5.0),
        ) as response:
            code = response.status_code
            if code != 200:
                return HtmlResponse(ProbeStatus.HTTP_ERROR, code)
            content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if content_type != "text/html":
                return HtmlResponse(ProbeStatus.NON_HTML, code)
            body = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=65536):
                if len(body) + len(chunk) > max_bytes:
                    return HtmlResponse(ProbeStatus.RESPONSE_TOO_LARGE, code)
                body.extend(chunk)
            return HtmlResponse(ProbeStatus.PARSED, code, body.decode("utf-8", errors="replace"))
    except httpx.RequestError:
        return HtmlResponse(ProbeStatus.REQUEST_FAILED)
