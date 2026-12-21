"""Sanitized synthetic fixtures; no captured identifiers or network calls."""

import unittest

from stock_monitor.adapters.costco_inventory import SampleReason, SampleSignal, analyze_sample


PS5 = "1792105"
CONTROL_ITEM = "example-control-item"


def specimen(item=PS5, available=False):
    # The observed shape is preserved while internal and regional IDs are
    # replaced with placeholders. They cannot establish delivery coverage.
    return {
        "isAvailable": available,
        "itemNumber": item,
        "backorderType": "0",
        "inventoryFlag": "0",
        "catentryId": "example-entry",
        "ffmCenter": "example-center",
        "viewTaskName": "AjaxActionResponse",
        "storeId": "example-store",
        "errorParam": {},
    }


class CostcoSampleAnalysisTests(unittest.TestCase):
    def test_observed_comparison_is_reported_only(self):
        for payload, expected, signal in (
            (specimen(CONTROL_ITEM, True), CONTROL_ITEM, SampleSignal.REPORTED_AVAILABLE),
            (specimen(PS5, False), PS5, SampleSignal.REPORTED_UNAVAILABLE),
            # Hypothetical positive PS5 sample, not observed in production.
            (specimen(PS5, True), PS5, SampleSignal.REPORTED_AVAILABLE),
        ):
            with self.subTest(signal=signal, expected=expected):
                result = analyze_sample(payload, expected_item=expected)
                self.assertEqual(result.signal, signal)
                self.assertEqual(result.reason, SampleReason.REPORTED_BOOLEAN_ONLY)
                self.assertFalse(result.location_verified)
                self.assertFalse(result.standard_delivery_verified)

    def test_control_product_cannot_be_mistaken_for_ps5(self):
        result = analyze_sample(specimen(CONTROL_ITEM, True))
        self.assertEqual(result.signal, SampleSignal.UNKNOWN)
        self.assertEqual(result.reason, SampleReason.WRONG_ITEM)

    def test_missing_error_field_or_nonempty_errors_override_boolean(self):
        for errors in (None, {"error": "example"}, [], ""):
            with self.subTest(errors=errors):
                result = analyze_sample({**specimen(available=True), "errorParam": errors})
                self.assertEqual(result.signal, SampleSignal.UNKNOWN)
                self.assertEqual(result.reason, SampleReason.ERROR_OR_MISSING_ERROR_FIELD)
        payload = specimen(available=False)
        del payload["errorParam"]
        self.assertEqual(analyze_sample(payload).signal, SampleSignal.UNKNOWN)

    def test_nonbooleans_and_unvalidated_flags_are_unknown(self):
        for value in ("true", "false", 1, 0, None):
            with self.subTest(value=value):
                self.assertEqual(analyze_sample(specimen(available=value)).reason, SampleReason.INVALID_BOOLEAN)
        for flag in ("backorderType", "inventoryFlag"):
            self.assertEqual(analyze_sample({**specimen(available=True), flag: "1"}).reason,
                             SampleReason.UNVALIDATED_FLAGS)

    def test_unrecognized_shape_and_private_metadata_not_retained(self):
        for payload in (None, [], {}, {**specimen(), "viewTaskName": "unknown"}):
            self.assertEqual(analyze_sample(payload).signal, SampleSignal.UNKNOWN)
        result = analyze_sample({**specimen(), "ffmCenter": "private-location-marker"})
        self.assertNotIn("private-location-marker", repr(result))
        self.assertFalse(result.location_verified)


if __name__ == "__main__":
    unittest.main()
