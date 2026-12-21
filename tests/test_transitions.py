"""Verify episode and freshness handling using synthetic evidence only."""

import contextlib
import io
import unittest
from datetime import datetime, timedelta, timezone

from stock_monitor.cli import main
from stock_monitor.config import MonitorConfig
from stock_monitor.models import Availability
from stock_monitor.transitions import Transition, TransitionGate

from test_domain import config_data, observation


class TransitionTests(unittest.TestCase):
    def setUp(self):
        self.gate = TransitionGate(MonitorConfig.model_validate(config_data()))
        self.start = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def observe(self, seconds, **fields):
        instant = self.start + timedelta(seconds=seconds)
        return self.gate.observe(observation(observed_at=instant, **fields), now=instant).transition

    def test_initial_stock_duplicate_and_verified_restock(self):
        self.assertEqual(self.observe(0), Transition.NEW_CANDIDATE)
        self.assertEqual(self.observe(1), Transition.DUPLICATE)
        self.assertEqual(self.observe(2, availability=Availability.OUT_OF_STOCK), Transition.REARMED)
        self.assertEqual(self.observe(3), Transition.NEW_CANDIDATE)

    def test_uncertainty_does_not_rearm(self):
        self.assertEqual(self.observe(0), Transition.NEW_CANDIDATE)
        self.assertEqual(self.observe(1, availability=Availability.UNKNOWN), Transition.NO_CANDIDATE)
        self.assertEqual(self.observe(2, availability=Availability.OUT_OF_STOCK, fulfillment_verified=False), Transition.NO_CANDIDATE)
        self.assertEqual(self.observe(3, first_party=None), Transition.NO_CANDIDATE)
        self.assertEqual(self.observe(4, price=None), Transition.NO_CANDIDATE)
        self.assertEqual(self.observe(5), Transition.DUPLICATE)

    def test_price_change_can_rearm_only_with_verified_offer(self):
        self.assertEqual(self.observe(0), Transition.NEW_CANDIDATE)
        self.assertEqual(self.observe(1, price="999", first_party=False), Transition.NO_CANDIDATE)
        self.assertEqual(self.observe(2), Transition.DUPLICATE)
        self.assertEqual(self.observe(3, price="750"), Transition.REARMED)
        self.assertEqual(self.observe(4, price="749.99"), Transition.NEW_CANDIDATE)

    def test_stale_future_and_out_of_order_cannot_mutate_state(self):
        self.assertEqual(self.observe(20), Transition.NEW_CANDIDATE)
        negative = observation(
            observed_at=self.start + timedelta(seconds=21),
            availability=Availability.OUT_OF_STOCK,
        )
        self.assertEqual(self.gate.observe(negative, now=self.start).transition, Transition.FUTURE)
        self.assertEqual(self.gate.observe(negative, now=self.start + timedelta(minutes=5)).transition, Transition.STALE)
        self.assertEqual(self.observe(19, availability=Availability.OUT_OF_STOCK), Transition.OUT_OF_ORDER)
        self.assertEqual(self.observe(20), Transition.OUT_OF_ORDER)
        self.assertEqual(self.observe(21), Transition.DUPLICATE)

    def test_freshness_boundary_and_naive_clock(self):
        original = observation(observed_at=self.start)
        with self.assertRaises(ValueError):
            self.gate.observe(original, now=datetime(2026, 1, 1))
        self.assertEqual(self.gate.observe(original, now=self.start + timedelta(minutes=2)).transition,
                         Transition.NEW_CANDIDATE)

    def test_keys_are_independent(self):
        self.assertEqual(self.observe(0), Transition.NEW_CANDIDATE)
        other = observation().key.model_copy(update={"location_id": "00002"})
        self.assertEqual(self.observe(1, key=other), Transition.NEW_CANDIDATE)
        self.assertEqual(self.observe(2), Transition.DUPLICATE)
        self.assertEqual(self.observe(3, key=other), Transition.DUPLICATE)

    def test_simulation_cli_is_explicitly_offline(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(["simulate"]), 0)
        self.assertIn("SIMULATION ONLY", output.getvalue())
        self.assertIn("Simulated alert candidates: 2; real alerts sent: 0.", output.getvalue())


if __name__ == "__main__":
    unittest.main()
