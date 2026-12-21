"""In-memory stock episode detection; no I/O or delivery guarantees."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from .config import MonitorConfig
from .models import InventoryKey, StockObservation
from .policy import AlertDecision, evaluate_alert, evaluate_scope


class Transition(StrEnum):
    NEW_CANDIDATE = "new_candidate"
    DUPLICATE = "duplicate"
    REARMED = "rearmed"
    NO_CANDIDATE = "no_candidate"
    STALE = "stale"
    FUTURE = "future"
    OUT_OF_ORDER = "out_of_order"


@dataclass(frozen=True)
class TransitionResult:
    transition: Transition
    decision: AlertDecision | None = None


@dataclass(frozen=True)
class _Episode:
    last_observed_at: datetime
    candidate_emitted: bool


class TransitionGate:
    """Process evidence in timestamp order, once per eligible episode and key.

    A candidate is not a dispatched message. This single-process prototype
    forgets episodes on restart. Future durable delivery must record candidate
    creation and enqueueing atomically; do not put a network send inside this gate.
    """

    def __init__(self, config: MonitorConfig, max_age: timedelta = timedelta(minutes=2)):
        if max_age <= timedelta(0):
            raise ValueError("Maximum observation age must be positive")
        self._config = config
        self._max_age = max_age
        self._episodes: dict[InventoryKey, _Episode] = {}

    def observe(self, observation: StockObservation, *, now: datetime) -> TransitionResult:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Current time must be timezone-aware")
        age = now - observation.observed_at
        if age < timedelta(0):
            return TransitionResult(Transition.FUTURE)
        if age > self._max_age:
            return TransitionResult(Transition.STALE)

        previous = self._episodes.get(observation.key)
        if previous is not None and observation.observed_at <= previous.last_observed_at:
            return TransitionResult(Transition.OUT_OF_ORDER)

        emitted = previous.candidate_emitted if previous is not None else False
        decision = evaluate_alert(observation, self._config)

        if decision is AlertDecision.ELIGIBLE:
            transition = Transition.DUPLICATE if emitted else Transition.NEW_CANDIDATE
            emitted = True
        elif (
            decision is AlertDecision.PRICE_ABOVE_CEILING
            or (
                decision is AlertDecision.OUT_OF_STOCK
                and evaluate_scope(observation, self._config) is AlertDecision.ELIGIBLE
            )
        ):
            transition = Transition.REARMED if emitted else Transition.NO_CANDIDATE
            emitted = False
        else:
            # Missing or ambiguous evidence cannot prove the episode ended.
            transition = Transition.NO_CANDIDATE

        self._episodes[observation.key] = _Episode(observation.observed_at, emitted)
        return TransitionResult(transition, decision)
