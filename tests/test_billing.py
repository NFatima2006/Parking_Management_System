from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from pms.adapters.memory import InMemoryParkingStore
from pms.application.services import IdempotencyConflict, ParkingService
from pms.domain.models import Bay, LedgerKind, PaymentOutcome, RateTier, TariffPolicy


T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def tariff(cap=Decimal("100")):
    return TariffPolicy(timedelta(minutes=15), timedelta(minutes=15), (RateTier(None, Decimal("12")),), cap)


def test_grace_and_increment_rounding():
    p = tariff()
    assert p.quote(T0, T0 + timedelta(minutes=15)) == Decimal("0.00")
    assert p.quote(T0, T0 + timedelta(minutes=16)) == Decimal("3.00")
    assert p.quote(T0, T0 + timedelta(minutes=31)) == Decimal("6.00")


def test_daily_cap_applies_per_started_24h_period():
    p = tariff(Decimal("50"))
    assert p.quote(T0, T0 + timedelta(hours=24)) == Decimal("50.00")
    assert p.quote(T0, T0 + timedelta(hours=25)) == Decimal("62.00")


def test_late_settlement_charges_only_incremental_overstay():
    svc = ParkingService(InMemoryParkingStore([Bay("A")]), tariff())
    session = svc.enter("car", "entry", at=T0)
    quote_at = T0 + timedelta(minutes=30)
    quote = svc.quote_exit(session.session_id, "quote", at=quote_at)
    assert quote.quote_amount == Decimal("3.00")
    paid_at = quote_at + timedelta(minutes=16)
    payment = svc.settle(session.session_id, "pay", PaymentOutcome.APPROVED, at=paid_at)
    assert payment.amount == Decimal("6.00")  # full rounded charge less the earlier quote amount
    ledger = svc.get_session(session.session_id)["ledger"]
    assert [x.kind for x in ledger] == [LedgerKind.CHARGE, LedgerKind.CHARGE, LedgerKind.PAYMENT]


def test_partial_refunds_are_compensating_and_cannot_exceed_capture():
    svc = ParkingService(InMemoryParkingStore([Bay("A")]), tariff())
    session = svc.enter("car", "entry", at=T0)
    svc.quote_exit(session.session_id, "quote", at=T0 + timedelta(hours=1))
    payment = svc.settle(session.session_id, "pay", PaymentOutcome.APPROVED, at=T0 + timedelta(hours=1))
    original = tuple(svc.get_session(session.session_id)["ledger"])
    refund1 = svc.refund(payment.payment_id, Decimal("2.00"), "refund-1", at=T0 + timedelta(hours=2))
    svc.refund(payment.payment_id, Decimal("1.00"), "refund-2", at=T0 + timedelta(hours=3))
    with pytest.raises(ValueError, match="exceeds"):
        svc.refund(payment.payment_id, Decimal("100"), "refund-3", at=T0 + timedelta(hours=4))
    entries = svc.get_session(session.session_id)["ledger"]
    assert tuple(entries[:len(original)]) == original
    assert refund1.amount == Decimal("-2.00")
    with pytest.raises(IdempotencyConflict):
        svc.refund(payment.payment_id, Decimal("2.50"), "refund-1", at=T0 + timedelta(hours=2))


def test_declined_or_pending_payment_does_not_release_capacity():
    store = InMemoryParkingStore([Bay("A")])
    svc = ParkingService(store, tariff())
    session = svc.enter("car", "entry", at=T0)
    svc.quote_exit(session.session_id, "quote", at=T0 + timedelta(hours=1))
    assert svc.settle(session.session_id, "decline", PaymentOutcome.DECLINED, at=T0 + timedelta(hours=1)) is None
    assert store.bays["A"].state.value == "occupied"
    pending = svc.settle(session.session_id, "pending", PaymentOutcome.PENDING, at=T0 + timedelta(hours=1))
    assert pending.outcome is PaymentOutcome.PENDING
    assert store.bays["A"].state.value == "occupied"
