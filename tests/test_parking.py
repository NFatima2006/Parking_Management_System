from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from threading import Barrier

import pytest

from pms.adapters.memory import InMemoryParkingStore
from pms.application.services import IdempotencyConflict, ParkingService
from pms.domain.models import Bay, BayState, SessionState, TariffPolicy, RateTier, PaymentOutcome


NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def service(count=1):
    store = InMemoryParkingStore(Bay(f"B{i}") for i in range(count))
    tariff = TariffPolicy(timedelta(minutes=15), timedelta(minutes=15), (RateTier(None, Decimal("12")),), Decimal("100"))
    return ParkingService(store, tariff), store


def test_last_bay_race_has_exactly_one_winner():
    svc, store = service()
    gate = Barrier(16)

    def contend(i):
        gate.wait()
        try:
            return svc.enter(f"car-{i}", f"key-{i}", at=NOW)
        except ValueError as exc:
            assert str(exc) == "no eligible bay available"
            return None

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(contend, range(16)))
    assert sum(r is not None for r in results) == 1
    assert len(store.sessions) == 1
    assert sum(b.state is BayState.OCCUPIED for b in store.bays.values()) == 1


def test_concurrent_same_key_replays_one_allocation():
    svc, store = service()
    gate = Barrier(12)

    def call(_):
        gate.wait()
        return svc.enter("car-1", "same-key", at=NOW)

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(call, range(12)))
    assert len({r.session_id for r in results}) == 1
    assert sum(r.replayed for r in results) == 11
    assert len(store.sessions) == 1


def test_same_key_different_request_is_rejected():
    svc, _ = service(2)
    svc.enter("car-1", "key", at=NOW)
    with pytest.raises(IdempotencyConflict):
        svc.enter("car-2", "key", at=NOW)


def test_session_exit_and_settlement_release_bay_idempotently():
    svc, store = service()
    result = svc.enter("car", "enter", at=NOW)
    pending = svc.request_exit(result.session_id, "exit", at=NOW + timedelta(hours=1))
    assert pending.state is SessionState.EXIT_PENDING
    settled = svc.settle_exit(result.session_id, "settle", outcome=PaymentOutcome.APPROVED, at=NOW + timedelta(hours=1))
    assert settled.outcome is PaymentOutcome.APPROVED
    assert store.bays[result.bay_id].state is BayState.AVAILABLE
    replay = svc.settle_exit(result.session_id, "settle", outcome=PaymentOutcome.APPROVED, at=NOW + timedelta(hours=1))
    assert replay.payment_id
    new_session = svc.enter("next-car", "next", at=NOW + timedelta(hours=1))
    assert new_session.bay_id == result.bay_id


def test_failed_command_rolls_back_without_mutating_bay():
    svc, store = service()
    with pytest.raises(ValueError, match="session not found"):
        svc.request_exit("missing", "key")
    assert store.bays["B0"].state is BayState.AVAILABLE
    assert not store.idempotency


def test_invalid_session_transition_and_settlement_payload_conflict():
    svc, _ = service()
    result = svc.enter("car", "enter", at=NOW)
    with pytest.raises(ValueError, match="payable exit quote"):
        svc.settle_exit(result.session_id, "settle", outcome=PaymentOutcome.APPROVED, at=NOW + timedelta(minutes=5))
    svc.request_exit(result.session_id, "exit", at=NOW + timedelta(minutes=5))
    svc.settle_exit(result.session_id, "settle", outcome=PaymentOutcome.APPROVED, at=NOW + timedelta(minutes=5))
    with pytest.raises(IdempotencyConflict):
        svc.settle_exit(result.session_id, "settle", outcome=PaymentOutcome.APPROVED, at=NOW + timedelta(minutes=6))


def test_equivalent_utc_instants_replay_and_session_reads_are_detached():
    from datetime import timedelta

    from_zone = timezone(timedelta(hours=5))
    svc, _ = service()
    created = svc.enter("car", "key", at=NOW)
    replay = svc.enter("car", "key", at=NOW.astimezone(from_zone))
    assert replay.session_id == created.session_id
    assert replay.replayed
    session = svc.get_session(created.session_id)["session"]
    session.vehicle_id = "changed-copy"
    assert svc.get_session(created.session_id)["session"].vehicle_id == "car"
