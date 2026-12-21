"""Synthetic configuration and domain tests; no actual locations or provider data."""

import contextlib
import io
import os
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError

from stock_monitor.cli import main
from stock_monitor.config import ConfigError, MonitorConfig, PushoverCredentials, load_config, load_pushover_credentials
from stock_monitor.models import Availability, Fulfillment, InventoryKey, StockObservation, Vendor
from stock_monitor.policy import AlertDecision, evaluate_alert, LISTINGS


def config_data():
    return {
        "locations": {"zip_codes": ["00001", "00002", "00003"], "pickup_radius_miles": 25},
        "price_policy": {"currency": "USD", "standalone_msrp": "649.99", "max_markup": 100},
        "retailers": {
            "bestbuy": {"shipping": True, "pickup": True, "first_party_only": True},
            "target": {"shipping": True, "pickup": True, "first_party_only": True},
            "costco": {"shipping": True, "pickup": False},
            "playstation": {"shipping": True, "pickup": False},
        },
    }


def observation(**overrides):
    data = {
        "key": {
            "vendor": Vendor.BESTBUY, "product_id": LISTINGS[Vendor.BESTBUY].product_id,
            "fulfillment": Fulfillment.SHIPPING, "location_id": "00001",
        },
        "availability": Availability.IN_STOCK,
        "observed_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "correct_product": True, "first_party": True, "new_condition": True,
        "fulfillment_verified": True, "price": "649.99",
    }
    return StockObservation.model_validate({**data, **overrides})


class ConfigTests(unittest.TestCase):
    def test_polling_defaults_and_costco_override(self):
        data = config_data()
        original = MonitorConfig.model_validate(data)
        for vendor in Vendor:
            self.assertEqual(original.poll_interval(vendor), 60)
        data["retailers"]["costco"]["poll_interval_seconds"] = 30
        config = MonitorConfig.model_validate(data)
        self.assertEqual(config.poll_interval(Vendor.COSTCO), 30)
        self.assertEqual(config.poll_interval(Vendor.COSTCO, 45), 45)
        self.assertEqual(config.poll_interval(Vendor.PLAYSTATION), 60)
        with self.assertRaises(ValueError):
            config.poll_interval(Vendor.COSTCO, 29)

    def test_polling_minimums_and_strict_integer(self):
        for vendor, invalid in (
            ("costco", 29), ("costco", True), ("costco", "30"), ("costco", 30.5),
            ("playstation", 59), ("bestbuy", 30), ("target", 29),
        ):
            with self.subTest(vendor=vendor, invalid=invalid):
                data = config_data()
                data["retailers"][vendor]["poll_interval_seconds"] = invalid
                with self.assertRaises(ValidationError):
                    MonitorConfig.model_validate(data)

    def test_watcher_cli_uses_yaml_and_explicit_override(self):
        data = config_data()
        data["retailers"]["costco"]["poll_interval_seconds"] = 30
        data["retailers"]["playstation"]["poll_interval_seconds"] = 90
        config = MonitorConfig.model_validate(data)
        credentials = PushoverCredentials(app_token="test-app", user_key="test-user")
        for command, watcher, expected, extra in (
            ("watch-costco", "watch_costco", 30, []),
            ("watch-costco", "watch_costco", 45, ["--interval", "45"]),
            ("watch-playstation", "watch_playstation", 90, []),
            ("watch-playstation", "watch_playstation", 120, ["--interval", "120"]),
        ):
            with (
                self.subTest(command=command, expected=expected),
                patch("stock_monitor.cli.load_config", return_value=config),
                patch("stock_monitor.cli.load_pushover_credentials", return_value=credentials),
                patch("stock_monitor.cli.httpx.AsyncClient"),
                patch(f"stock_monitor.cli.{watcher}", new_callable=AsyncMock, return_value=0) as run,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(main([command, "--acknowledge-site-terms", "--config", "test.yaml", *extra]), 0)
                self.assertEqual(run.await_args.kwargs["interval_seconds"], expected)

    def test_valid_price_policy_with_deduplicated_zips(self):
        data = config_data()
        data["locations"]["zip_codes"] = ["00001", "00002", "00001"]
        config = MonitorConfig.model_validate(data)
        self.assertEqual(config.locations.zip_codes, ("00001", "00002"))
        self.assertEqual(config.price_policy.ceiling, Decimal("749.99"))
        self.assertNotIn("00001", repr(config))

    def test_strict_values_reject_malformed_config(self):
        for field, value in [("zip_codes", [12345]), ("pickup_radius_miles", True)]:
            with self.subTest(field=field):
                data = config_data()
                data["locations"][field] = value
                with self.assertRaises(ValidationError):
                    MonitorConfig.model_validate(data)
        data = config_data()
        data["retailers"]["bestbuy"]["shipping"] = "true"
        with self.assertRaises(ValidationError):
            MonitorConfig.model_validate(data)
        data = config_data()
        data["retailers"]["target"]["first_party_only"] = False
        with self.assertRaises(ValidationError):
            MonitorConfig.model_validate(data)
        data = config_data()
        data["retailers"]["costco"]["pickup"] = True
        with self.assertRaises(ValidationError):
            MonitorConfig.model_validate(data)

    def test_bad_yaml_diagnostic_does_not_echo_private_data(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "private.yaml"
            path.write_text("locations: [private-location-marker", encoding="utf-8")
            with self.assertRaises(ConfigError) as caught:
                load_config(path)
            self.assertNotIn("private-location-marker", str(caught.exception))
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                self.assertEqual(main(["check-config", "--config", str(path)]), 2)
            self.assertNotIn("private-location-marker", buffer.getvalue())

    def test_secret_file_and_environment_precedence(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            path = Path(directory) / ".env"
            path.write_text(
                "PUSHOVER_APP_TOKEN=synthetic-token\nPUSHOVER_USER_KEY=synthetic-user\n",
                encoding="utf-8",
            )
            creds = load_pushover_credentials(path)
            self.assertEqual(creds.app_token.get_secret_value(), "synthetic-token")
            self.assertNotIn("synthetic-token", repr(creds))
            self.assertNotIn("synthetic-user", repr(creds))
            with patch.dict(os.environ, {"PUSHOVER_APP_TOKEN": "override"}):
                self.assertEqual(load_pushover_credentials(path).app_token.get_secret_value(), "override")

    def test_missing_credentials_do_not_leak_values(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"PUSHOVER_APP_TOKEN": "sensitive-marker"}, clear=True):
            with self.assertRaises(ConfigError) as caught:
                load_pushover_credentials(Path(directory) / ".env")
        self.assertNotIn("sensitive-marker", str(caught.exception))


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.config = MonitorConfig.model_validate(config_data())

    def test_shipping_passes_only_with_all_evidence_at_ceiling(self):
        self.assertEqual(evaluate_alert(observation(price="749.99"), self.config), AlertDecision.ELIGIBLE)
        self.assertEqual(evaluate_alert(observation(price="750.00"), self.config), AlertDecision.PRICE_ABOVE_CEILING)
        self.assertEqual(evaluate_alert(observation(price=None), self.config), AlertDecision.PRICE_UNVERIFIED)

    def test_unknown_is_distinct_from_out_of_stock(self):
        for state, result in [(Availability.UNKNOWN, AlertDecision.UNKNOWN), (Availability.OUT_OF_STOCK, AlertDecision.OUT_OF_STOCK)]:
            with self.subTest(state=state):
                self.assertEqual(evaluate_alert(observation(availability=state), self.config), result)

    def test_required_evidence_fails_closed(self):
        for field, result in (
            ("correct_product", AlertDecision.PRODUCT_UNVERIFIED),
            ("first_party", AlertDecision.SELLER_UNVERIFIED),
            ("new_condition", AlertDecision.CONDITION_UNVERIFIED),
            ("fulfillment_verified", AlertDecision.FULFILLMENT_UNVERIFIED),
        ):
            for value in (False, None) if field != "fulfillment_verified" else (False,):
                with self.subTest(field=field, value=value):
                    self.assertEqual(evaluate_alert(observation(**{field: value}), self.config), result)

    def test_marketplace_and_online_only_are_not_alerts(self):
        key = {"vendor": Vendor.BESTBUY, "product_id": "third-party-sku", "fulfillment": Fulfillment.SHIPPING, "location_id": "00001"}
        self.assertEqual(evaluate_alert(observation(key=key), self.config), AlertDecision.PRODUCT_UNVERIFIED)
        key = {"vendor": Vendor.BESTBUY, "product_id": LISTINGS[Vendor.BESTBUY].product_id, "fulfillment": Fulfillment.ONLINE_UNSPECIFIED}
        self.assertEqual(evaluate_alert(observation(key=key), self.config), AlertDecision.FULFILLMENT_UNVERIFIED)

    def test_pickup_radius_requires_matching_region(self):
        key = {
            "vendor": Vendor.BESTBUY, "product_id": LISTINGS[Vendor.BESTBUY].product_id,
            "fulfillment": Fulfillment.PICKUP, "location_id": "store-1",
        }
        self.assertEqual(evaluate_alert(observation(key=key, pickup_region_zip="00002", pickup_distance_miles="25"), self.config), AlertDecision.ELIGIBLE)
        for zip_code, distance in [("00002", "25.01"), ("00099", "1"), ("00002", None)]:
            with self.subTest(zip_code=zip_code, distance=distance):
                self.assertEqual(evaluate_alert(observation(key=key, pickup_region_zip=zip_code, pickup_distance_miles=distance), self.config), AlertDecision.LOCATION_OUT_OF_SCOPE)

    def test_shipping_scope_and_disabled_fulfillment(self):
        key = {"vendor": Vendor.BESTBUY, "product_id": LISTINGS[Vendor.BESTBUY].product_id, "fulfillment": Fulfillment.SHIPPING, "location_id": "00099"}
        self.assertEqual(evaluate_alert(observation(key=key), self.config), AlertDecision.LOCATION_OUT_OF_SCOPE)
        key["location_id"] = "US"
        self.assertEqual(evaluate_alert(observation(key=key), self.config), AlertDecision.ELIGIBLE)
        data = config_data()
        data["retailers"]["bestbuy"]["shipping"] = False
        self.assertEqual(evaluate_alert(observation(key=key), MonitorConfig.model_validate(data)), AlertDecision.FULFILLMENT_DISABLED)

    def test_bundle_not_subject_to_standalone_ceiling(self):
        key = {"vendor": Vendor.COSTCO, "product_id": LISTINGS[Vendor.COSTCO].product_id, "fulfillment": Fulfillment.SHIPPING, "location_id": "00002"}
        self.assertEqual(evaluate_alert(observation(key=key, price="799.99"), self.config), AlertDecision.ELIGIBLE)
        self.assertEqual(evaluate_alert(observation(key=key, first_party=None, price="799.99"), self.config), AlertDecision.SELLER_UNVERIFIED)

    def test_unset_ceiling_blocks_price_filtered_offers(self):
        data = config_data()
        data["price_policy"]["standalone_msrp"] = None
        self.assertEqual(evaluate_alert(observation(), MonitorConfig.model_validate(data)), AlertDecision.PRICE_UNVERIFIED)

    def test_observations_reject_naive_timestamps_and_truthy_strings(self):
        with self.assertRaises(ValidationError):
            observation(observed_at=datetime(2026, 1, 1))
        with self.assertRaises(ValidationError):
            observation(first_party="true")
        with self.assertRaises(ValidationError):
            observation(price=True)
        with self.assertRaises(ValidationError):
            observation(price="NaN")
        with self.assertRaises(ValidationError):
            InventoryKey(vendor=Vendor.BESTBUY, product_id="123", fulfillment=Fulfillment.PICKUP)


if __name__ == "__main__":
    unittest.main()
