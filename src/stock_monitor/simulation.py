"""A deterministic offline exercise of the decision pipeline."""

from datetime import datetime, timedelta, timezone

from .config import MonitorConfig
from .models import Availability, Fulfillment, InventoryKey, StockObservation, Vendor
from .policy import LISTINGS
from .transitions import Transition, TransitionGate


def run_simulation() -> None:
    # Deliberately independent of real configuration, sources and credentials.
    config = MonitorConfig.model_validate({
        "locations": {"zip_codes": ["00001"], "pickup_radius_miles": 25},
        "price_policy": {"standalone_msrp": "649.99", "max_markup": 100},
        "retailers": {
            vendor.value: {
                "shipping": True, "pickup": vendor in (Vendor.BESTBUY, Vendor.TARGET)
            }
            for vendor in Vendor
        },
    })
    gate = TransitionGate(config)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    key = InventoryKey(
        vendor=Vendor.BESTBUY, product_id=LISTINGS[Vendor.BESTBUY].product_id,
        fulfillment=Fulfillment.SHIPPING, location_id="00001",
    )
    cases = (
        ("Initially unavailable", {"availability": Availability.OUT_OF_STOCK}),
        ("First eligible offer", {}),
        ("Same offer again", {}),
        ("Source timeout / unknown", {"availability": Availability.UNKNOWN}),
        ("Still eligible", {}),
        ("Verified sold out", {"availability": Availability.OUT_OF_STOCK}),
        ("Marketplace offer", {"first_party": False}),
        ("Above price ceiling", {"price": "750.00"}),
        ("Eligible again", {}),
    )
    print("SIMULATION ONLY - invented observations, no retailer requests or phone alerts.")
    candidates = 0
    for index, (label, overrides) in enumerate(cases):
        timestamp = start + timedelta(seconds=index * 30)
        fields = {
            "key": key, "observed_at": timestamp, "availability": Availability.IN_STOCK,
            "correct_product": True, "first_party": True, "new_condition": True,
            "fulfillment_verified": True, "price": "649.99",
        }
        observation = StockObservation.model_validate({**fields, **overrides})
        result = gate.observe(observation, now=timestamp)
        candidates += result.transition is Transition.NEW_CANDIDATE
        print(f"{label:27} {result.decision.value:23} {result.transition.value}")
    print(f"Simulated alert candidates: {candidates}; real alerts sent: 0.")
