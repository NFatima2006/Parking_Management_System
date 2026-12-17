"""Application use cases. Storage is supplied through a unit-of-work port."""
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from uuid import uuid4

from pms.domain.models import (
    BayState, LedgerEntry, LedgerKind, ParkingSession, Payment, PaymentOutcome,
    SessionState, TariffPolicy, InvalidTransition,
)


class IdempotencyConflict(ValueError):
    """Idempotency key was reused for a different command."""


class ResourceNotFound(ValueError):
    """Requested domain object does not exist."""


class CapacityUnavailable(ValueError):
    """No eligible capacity is currently available."""


@dataclass(frozen=True)
class AllocationResult:
    session_id: str
    bay_id: str
    replayed: bool = False


def _fingerprint(body: dict) -> str:
    return sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _key(key: str) -> None:
    if not key or not key.strip():
        raise ValueError("idempotency key is required")


class ParkingService:
    def __init__(self, store, tariff: TariffPolicy):
        self.store, self.tariff = store, tariff

    def enter(self, vehicle_id: str, idempotency_key: str, *, bay_type="standard", at=None) -> AllocationResult:
        _key(idempotency_key)
        if not isinstance(vehicle_id, str) or not isinstance(bay_type, str) or not vehicle_id.strip() or not bay_type.strip():
            raise ValueError("vehicle id and bay type are required")
        supplied_at = at is not None
        at = _now(at)
        intent = {"op": "enter", "vehicle": vehicle_id.strip(), "type": bay_type}
        if supplied_at:
            intent["at"] = at.isoformat()
        fp = _fingerprint(intent)
        with self.store as tx:
            found, replay = _replay(tx, idempotency_key, fp)
            if found:
                return AllocationResult(replay.session_id, replay.bay_id, True)
            bay = next((b for b in tx.bays.values() if b.state is BayState.AVAILABLE and b.bay_type == bay_type), None)
            if bay is None:
                raise CapacityUnavailable("no eligible bay available")
            sid = str(uuid4())
            bay.occupy(sid)
            tx.sessions[sid] = ParkingSession(sid, bay.bay_id, vehicle_id.strip(), at)
            result = AllocationResult(sid, bay.bay_id)
            tx.idempotency[idempotency_key] = (fp, result)
            return result

    def get_session(self, session_id: str) -> dict:
        with self.store as tx:
            session = tx.sessions.get(session_id)
            if session is None:
                raise ResourceNotFound("session not found")
            return {"session": deepcopy(session), "bay": deepcopy(tx.bays[session.bay_id]),
                    "payments": deepcopy([p for p in tx.payments.values() if p.session_id == session_id]),
                    "ledger": deepcopy([e for e in tx.ledger if e.session_id == session_id])}

    def bay_availability(self) -> list[dict]:
        with self.store as tx:
            counts = {}
            for bay in tx.bays.values():
                row = counts.setdefault(bay.bay_type, {"bay_type": bay.bay_type, "total": 0, "available": 0, "occupied": 0})
                row["total"] += 1
                row[bay.state.value] += 1
            return [counts[key] for key in sorted(counts)]

    def ledger_for_session(self, session_id: str):
        with self.store as tx:
            if session_id not in tx.sessions:
                raise ResourceNotFound("session not found")
            return deepcopy([e for e in tx.ledger if e.session_id == session_id])

    def quote_exit(self, session_id: str, idempotency_key: str, *, at=None) -> ParkingSession:
        supplied_at = at is not None
        at = _now(at); _key(idempotency_key)
        intent = {"op": "quote", "session": session_id}
        if supplied_at:
            intent["at"] = at.isoformat()
        fp = _fingerprint(intent)
        with self.store as tx:
            found, replay = _replay(tx, idempotency_key, fp)
            if found:
                return replay
            s = _session(tx, session_id)
            amount = self.tariff.quote(s.entered_at, at)
            s.request_exit(at, str(uuid4()), amount, self.tariff.exit_grace)
            tx.ledger.append(LedgerEntry(str(uuid4()), LedgerKind.CHARGE, session_id, amount, at, s.quote_id, f"charge:{idempotency_key}"))
            tx.idempotency[idempotency_key] = (fp, deepcopy(s))
            return deepcopy(s)

    def request_exit(self, session_id: str, idempotency_key: str, *, at=None) -> ParkingSession:
        return self.quote_exit(session_id, idempotency_key, at=at)

    def quote_lost_ticket(self, session_id: str, idempotency_key: str, *, at=None) -> ParkingSession:
        supplied_at = at is not None
        at = _now(at); _key(idempotency_key)
        intent = {"op": "lost_ticket", "session": session_id}
        if supplied_at:
            intent["at"] = at.isoformat()
        fp = _fingerprint(intent)
        with self.store as tx:
            found, replay = _replay(tx, idempotency_key, fp)
            if found:
                return replay
            session = _session(tx, session_id)
            session.request_exit(at, str(uuid4()), self.tariff.lost_ticket_fee, self.tariff.exit_grace)
            session.lost_ticket = True
            tx.ledger.append(LedgerEntry(str(uuid4()), LedgerKind.CHARGE, session_id, self.tariff.lost_ticket_fee, at, session.quote_id, f"charge:{idempotency_key}"))
            tx.idempotency[idempotency_key] = (fp, deepcopy(session))
            return deepcopy(session)

    def settle(self, session_id: str, idempotency_key: str, outcome: PaymentOutcome, *, at=None) -> Payment | None:
        supplied_at = at is not None
        at = _now(at); _key(idempotency_key)
        outcome = PaymentOutcome(outcome)
        intent = {"op": "settle", "session": session_id, "outcome": outcome.value}
        if supplied_at:
            intent["at"] = at.isoformat()
        fp = _fingerprint(intent)
        with self.store as tx:
            found, replay = _replay(tx, idempotency_key, fp)
            if found:
                return replay
            s = _session(tx, session_id)
            if s.state is not SessionState.EXIT_PENDING or s.quote_amount is None or s.quote_expires_at is None:
                raise InvalidTransition("session has no payable exit quote")
            amount = s.quote_amount
            if at > s.quote_expires_at:
                amount = max(self.tariff.quote(s.entered_at, at) - s.quote_amount, Decimal("0"))
            if outcome is PaymentOutcome.DECLINED:
                tx.idempotency[idempotency_key] = (fp, None)
                return None
            if outcome is PaymentOutcome.PENDING:
                payment = Payment(str(uuid4()), session_id, amount, outcome, at)
                tx.payments[payment.payment_id] = payment
                tx.idempotency[idempotency_key] = (fp, deepcopy(payment))
                return deepcopy(payment)
            payment = Payment(str(uuid4()), session_id, amount, outcome, at)
            tx.payments[payment.payment_id] = payment
            if amount > 0 and at > s.quote_expires_at:
                tx.ledger.append(LedgerEntry(str(uuid4()), LedgerKind.CHARGE, session_id, amount, at, s.quote_id, f"overstay-charge:{idempotency_key}"))
            tx.ledger.append(LedgerEntry(str(uuid4()), LedgerKind.PAYMENT, session_id, amount, at, payment.payment_id, idempotency_key))
            s.settle(at)
            s.close()
            tx.bays[s.bay_id].release(session_id)
            tx.idempotency[idempotency_key] = (fp, deepcopy(payment))
            return deepcopy(payment)

    def settle_exit(self, session_id: str, idempotency_key: str, *, outcome: PaymentOutcome, at=None):
        return self.settle(session_id, idempotency_key, outcome, at=at)

    def refund(self, payment_id: str, amount: Decimal, idempotency_key: str, *, at=None) -> LedgerEntry:
        supplied_at = at is not None
        at = _now(at); _key(idempotency_key)
        try:
            amount = Decimal(str(amount))
        except Exception as exc:
            raise ValueError("refund amount must be a finite decimal") from exc
        if not amount.is_finite() or amount <= 0:
            raise ValueError("refund amount must be positive")
        intent = {"op": "refund", "payment": payment_id, "amount": str(amount)}
        if supplied_at:
            intent["at"] = at.isoformat()
        fp = _fingerprint(intent)
        with self.store as tx:
            found, replay = _replay(tx, idempotency_key, fp)
            if found:
                return replay
            payment = tx.payments.get(payment_id)
            if payment is None or payment.outcome is not PaymentOutcome.APPROVED:
                raise ValueError("approved payment not found")
            if payment.refunded + amount > payment.amount:
                raise ValueError("refund exceeds captured amount")
            payment.refunded += amount
            entry = LedgerEntry(str(uuid4()), LedgerKind.REFUND, payment.session_id, -amount, at, payment_id, idempotency_key)
            tx.ledger.append(entry)
            tx.idempotency[idempotency_key] = (fp, entry)
            return entry


def _now(at):
    at = at or datetime.now(timezone.utc)
    if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware")
    return at.astimezone(timezone.utc)


def _session(tx, sid):
    if sid not in tx.sessions:
        raise ResourceNotFound("session not found")
    return tx.sessions[sid]


def _replay(tx, key, fp):
    if key not in tx.idempotency:
        return False, None
    old, result = tx.idempotency[key]
    if old != fp:
        raise IdempotencyConflict("idempotency key reused with different request")
    return True, deepcopy(result)
