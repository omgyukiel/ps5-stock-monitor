"""One-shot developer API feasibility probe, not a restock monitor."""

import asyncio
import json
import logging
import os
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from time import perf_counter

import httpx
import yaml
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
SKU = 6646419
MODEL = "1000049888"
BASE_URL = "https://api.bestbuy.com/v1/"
FIELDS = ",".join(
    (
        "sku", "modelNumber", "active", "preowned", "salePrice",
        "onlineAvailability", "onlineAvailabilityUpdateDate",
        "inStorePickup", "inStoreAvailability", "orderable",
    )
)


def as_decimal(value):
    """Accept finite JSON/YAML numbers only, not bools or arbitrary strings."""
    if type(value) not in (int, float, Decimal):
        return None
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        return None
    return result if result.is_finite() else None


def bool_field(data, key):
    value = data.get(key)
    return value if type(value) is bool else None


def load_settings(path):
    with path.open(encoding="utf-8") as file:
        settings = yaml.safe_load(file)

    locations = settings["locations"]
    zip_codes = locations["zip_codes"]
    if not isinstance(zip_codes, list) or not 1 <= len(zip_codes) <= 3:
        raise ValueError("Expected one to three ZIP codes")
    if any(
        not isinstance(code, str) or re.fullmatch(r"[0-9]{5}", code) is None
        for code in zip_codes
    ):
        raise ValueError("ZIP codes must be quoted five-digit strings")
    zip_codes = list(dict.fromkeys(zip_codes))
    radius = as_decimal(locations["pickup_radius_miles"])
    if radius is None or not 0 < radius <= 250:
        raise ValueError("Pickup radius must be positive and at most 250 miles")

    policy = settings["price_policy"]
    if policy.get("currency") != "USD":
        raise ValueError("Expected USD")
    msrp = as_decimal(policy["standalone_msrp"])
    markup = as_decimal(policy["max_markup"])
    if markup is None or markup < 0:
        raise ValueError("Expected non-negative markup")
    if policy["standalone_msrp"] is not None and (msrp is None or msrp <= 0):
        raise ValueError("Expected a positive MSRP or null")
    ceiling = msrp + markup if msrp is not None else None
    return zip_codes, radius, ceiling


async def get_json(client, path, params):
    """Return bounded diagnostics; never log URLs, exceptions, or raw payloads."""
    start = perf_counter()
    try:
        response = await client.get(path, params=params)
    except httpx.RequestError as exc:
        return {
            "http_status": None,
            "elapsed_ms": round((perf_counter() - start) * 1000),
            "error": type(exc).__name__,
        }, None

    info = {
        "http_status": response.status_code,
        "elapsed_ms": round((perf_counter() - start) * 1000),
    }
    if response.status_code != 200:
        info["error"] = "http_failure"
        info["retry_after_present"] = "retry-after" in response.headers
        return info, None
    content_type = response.headers.get("content-type", "").split(";", 1)[0].lower().strip()
    if content_type != "application/json" and not content_type.endswith("+json"):
        info["error"] = "unexpected_content_type"
        return info, None
    try:
        data = response.json(parse_float=Decimal)
    except ValueError:
        info["error"] = "invalid_json"
        return info, None
    if not isinstance(data, dict):
        info["error"] = "unexpected_json_shape"
        return info, None
    return info, data


def summarize_product(data, ceiling):
    price = as_decimal(data.get("salePrice"))
    valid_price = price is not None and price > 0
    return {
        "sku_matches": type(data.get("sku")) is int and data["sku"] == SKU,
        "model_matches": data.get("modelNumber") == MODEL,
        "active": bool_field(data, "active"),
        "preowned": bool_field(data, "preowned"),
        "price_present": valid_price,
        "price_within_ceiling": (
            price <= ceiling if valid_price and ceiling is not None else None
        ),
        "online_available": bool_field(data, "onlineAvailability"),
        "online_availability_timestamp_present": bool(data.get("onlineAvailabilityUpdateDate")),
        "in_store_pickup_flag": bool_field(data, "inStorePickup"),
        "orderable_field_present": "orderable" in data,
        "first_party_verified": None,
        "zip_specific_shipping_verified": None,
    }


def summarize_pickup(data, radius):
    """Return counts and private, in-memory IDs for deduplication only."""
    rows = data.get("stores")
    eligible = bool_field(data, "ispuEligible")
    if not isinstance(rows, list):
        return {"pickup_eligible_flag": eligible, "error": "missing_stores_list"}, set()

    valid_ids = set()
    invalid_rows = 0
    for row in rows:
        if not isinstance(row, dict):
            invalid_rows += 1
            continue
        raw_id = row.get("storeID")
        distance = as_decimal(row.get("distance"))
        if (
            type(raw_id) not in (str, int)
            or re.fullmatch(r"[0-9]{1,12}", str(raw_id)) is None
            or distance is None
            or distance < 0
        ):
            invalid_rows += 1
            continue
        if distance <= radius:
            valid_ids.add(str(raw_id).lstrip("0") or "0")

    return {
        "pickup_eligible_flag": eligible,
        "returned_rows": len(rows),
        "invalid_rows": invalid_rows,
        "observed_stores_within_radius": len(valid_ids),
    }, valid_ids


async def probe(client, key, zip_codes, radius, ceiling):
    """Perform at most four sequential GETs; stop after the first failure."""
    report = {
        "mode": "diagnostics_only",
        "all_requests_completed": False,
        "price_ceiling_configured": ceiling is not None,
        "product": {},
        "pickup": [],
        "observed_unique_stores_within_radius": None,
    }
    info, data = await get_json(
        client, f"products/{SKU}.json", {"apiKey": key, "show": FIELDS}
    )
    report["product"] = info
    if data is None:
        return report

    product = summarize_product(data, ceiling)
    info.update(product)
    if not product["sku_matches"] or not product["model_matches"]:
        info["error"] = "product_identity_unverified"
        return report

    seen = set()
    for index, zip_code in enumerate(zip_codes, start=1):
        info, data = await get_json(
            client, f"products/{SKU}/stores.json",
            {"apiKey": key, "postalCode": zip_code},
        )
        info["region_index"] = index
        report["pickup"].append(info)
        if data is None:
            return report
        summary, ids = summarize_pickup(data, radius)
        info.update(summary)
        if "error" in summary or summary["invalid_rows"] > 0:
            info["error"] = "store_response_incomplete"
            return report
        seen.update(ids)
        report["observed_unique_stores_within_radius"] = len(seen)

    report["all_requests_completed"] = True
    return report


async def main():
    # The API uses a query parameter for its key. Never enable HTTP request logs.
    logging.getLogger("httpx").setLevel(logging.CRITICAL)
    logging.getLogger("httpcore").setLevel(logging.CRITICAL)
    try:
        zip_codes, radius, ceiling = load_settings(ROOT / "config" / "monitor.local.yaml")
    except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError):
        print("Invalid or missing config/monitor.local.yaml. Check locations and price policy.")
        return 2

    key = (os.getenv("BESTBUY_API_KEY") or "").strip()
    if not key:
        try:
            key = (dotenv_values(ROOT / ".env", interpolate=False).get("BESTBUY_API_KEY") or "").strip()
        except OSError:
            print("Unable to read the local .env file.")
            return 2
    if not key:
        print("BESTBUY_API_KEY is missing. Activate a developer key and put it in .env.")
        return 2

    async with httpx.AsyncClient(
        base_url=BASE_URL,
        timeout=httpx.Timeout(10.0, connect=5.0),
        follow_redirects=False,
        headers={"Accept": "application/json", "User-Agent": "ps5-stock-monitor/0.1 (feasibility probe)"},
    ) as client:
        report = await probe(client, key, zip_codes, radius, ceiling)

    print(json.dumps(report, indent=2))
    return 0 if report["all_requests_completed"] else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
