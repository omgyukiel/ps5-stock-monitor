"""Bounded, strict JSON retrieval for explicitly permitted inventory sources."""

import json
from dataclasses import dataclass, field

import httpx

from .public_page import ProbeStatus


@dataclass(frozen=True)
class JsonResponse:
    status: ProbeStatus
    http_status: int | None = None
    payload: object = field(default=None, repr=False)


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("Nonstandard JSON constant")


async def fetch_inventory_json(client: httpx.AsyncClient, url: str, *, params: dict[str, str],
                               max_bytes: int, allow_html_label: bool = False) -> JsonResponse:
    try:
        async with client.stream(
            "GET", url, params=params,
            headers={"Accept": "application/json", "User-Agent": "ps5-stock-monitor/0.1"},
            follow_redirects=False, timeout=httpx.Timeout(15.0, connect=5.0),
        ) as response:
            code = response.status_code
            if code != 200:
                return JsonResponse(ProbeStatus.HTTP_ERROR, code)
            media_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if (media_type != "application/json" and not media_type.endswith("+json")
                    and not (allow_html_label and media_type == "text/html")):
                return JsonResponse(ProbeStatus.NON_JSON, code)
            body = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=65536):
                if len(body) + len(chunk) > max_bytes:
                    return JsonResponse(ProbeStatus.RESPONSE_TOO_LARGE, code)
                body.extend(chunk)
    except httpx.RequestError:
        return JsonResponse(ProbeStatus.REQUEST_FAILED)
    try:
        payload = json.loads(body, object_pairs_hook=_unique_keys, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        return JsonResponse(ProbeStatus.INVALID_JSON, code)
    return JsonResponse(ProbeStatus.PARSED, code, payload)
