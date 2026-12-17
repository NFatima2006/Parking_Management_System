"""Pure PMS entities and policies. No adapter or framework dependencies."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING
from enum import Enum


class BayState(str, Enum):
    AVAILABLE = "available"
    OCCUPIED = "occupied"


class SessionState(str, Enum):
    ACTIVE = "active"
    EXIT_PENDING = "exit_pending"
    SETTLED = "settled"
    CLOSED = "closed"


class PaymentOutcome(str, Enum):
    APPROVED = "approved"
    DECLINED = "declined"
    PENDING = "pending"


class LedgerKind(str, Enum):
    CHARGE = "charge"
    PAYMENT = "payment"
    REFUND = "refund"


class InvalidTransition(ValueError):
    """Command is incompatible with the entity's current state."""


@dataclass
class Bay:
    bay_id: str
    bay_type: str = "standard"
    state: BayState = BayState.AVAILABLE
    session_id: str | None = None

    def occupy(self, session_id: str) -> None:
        if self.state is not BayState.AVAILABLE or self.session_id is not None:
            raise InvalidTransition("bay is not available")
        self.state, self.session_id = BayState.OCCUPIED, session_id

    def release(self, session_id: str) -> None:
        if self.state is not BayState.OCCUPIED or self.session_id != session_id:
            raise InvalidTransition("bay occupancy does not match session")
        self.state, self.session_id = BayState.AVAILABLE, None


@dataclass
class ParkingSession:
    session_id: str
    bay_id: str
    vehicle_id: str
    entered_at: datetime
    state: SessionState = SessionState.ACTIVE
    exited_at: datetime | None = None
    quote_id: str | None = None
    quote_amount: Decimal | None = None
    quote_expires_at: datetime | None = None
    lost_ticket: bool = False

    def request_exit(self, at: datetime, quote_id: str, amount: Decimal, payment_grace: timedelta) -> None:
        _aware(at)
        if self.state not in (SessionState.ACTIVE, SessionState.EXIT_PENDING):
            raise InvalidTransition(f"cannot quote exit from {self.state.value}")
        if at.astimezone(timezone.utc) < self.entered_at.astimezone(timezone.utc):
            raise ValueError("exit time cannot precede entry")
        if amount < 0 or payment_grace < timedelta(0):
            raise ValueError("invalid quote amount or grace")
        self.state = SessionState.EXIT_PENDING
        self.exited_at = at.astimezone(timezone.utc)
        self.quote_id, self.quote_amount = quote_id, amount
        self.quote_expires_at = self.exited_at + payment_grace

    def settle(self, at: datetime) -> None:
        _aware(at)
        if self.state is not SessionState.EXIT_PENDING or self.quote_expires_at is None:
            raise InvalidTransition(f"cannot settle from {self.state.value}")
        if at.astimezone(timezone.utc) < self.entered_at.astimezone(timezone.utc):
            raise ValueError("settlement time cannot precede entry")
        self.state = SessionState.SETTLED

    def close(self) -> None:
        if self.state is not SessionState.SETTLED:
            raise InvalidTransition(f"cannot close from {self.state.value}")
        self.state = SessionState.CLOSED


def _aware(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware")


@dataclass(frozen=True)
class RateTier:
    """Progressive tier: rate applies to billable duration within its band."""
    up_to: timedelta | None
    hourly_rate: Decimal


@dataclass(frozen=True)
class TariffPolicy:
    free_grace: timedelta
    increment: timedelta
    tiers: tuple[RateTier, ...]
    daily_cap: Decimal
    exit_grace: timedelta = timedelta(minutes=15)
    lost_ticket_fee: Decimal = Decimal("50.00")

    def __post_init__(self):
        if self.free_grace < timedelta(0) or self.increment <= timedelta(0) or not self.daily_cap.is_finite() or not self.lost_ticket_fee.is_finite() or self.daily_cap < 0 or self.lost_ticket_fee < 0:
            raise ValueError("invalid tariff durations or cap")
        if not self.tiers or any(not t.hourly_rate.is_finite() or t.hourly_rate < 0 for t in self.tiers):
            raise ValueError("tariff requires non-negative rate tiers")
        limits = [t.up_to for t in self.tiers]
        if limits[-1] is not None or any(v is None for v in limits[:-1]) or any(a >= b for a, b in zip(limits, limits[1:])):
            raise ValueError("tiers must have increasing finite bounds and one unbounded final tier")

    def quote(self, entered_at: datetime, exited_at: datetime) -> Decimal:
        _aware(entered_at); _aware(exited_at)
        duration = exited_at.astimezone(timezone.utc) - entered_at.astimezone(timezone.utc)
        if duration < timedelta(0):
            raise ValueError("exit precedes entry")
        total = Decimal("0")
        remaining = duration
        grace_left = self.free_grace
        while remaining > timedelta(0):
            elapsed_day = min(remaining, timedelta(hours=24))
            billable_day = max(elapsed_day - grace_left, timedelta(0))
            grace_left = max(grace_left - elapsed_day, timedelta(0))
            if billable_day <= timedelta(0):
                remaining -= elapsed_day
                continue
            blocks = int((Decimal(str(billable_day.total_seconds())) / Decimal(str(self.increment.total_seconds()))).to_integral_value(rounding=ROUND_CEILING))
            chargeable = self.increment * blocks
            day_total = Decimal("0")
            previous = timedelta(0)
            for tier in self.tiers:
                span = chargeable - previous if tier.up_to is None else min(chargeable, tier.up_to) - previous
                if span > timedelta(0):
                    day_total += Decimal(str(span.total_seconds())) / Decimal(3600) * tier.hourly_rate
                if tier.up_to is not None:
                    previous = tier.up_to
            total += min(day_total, self.daily_cap)
            remaining -= elapsed_day
        return total.quantize(Decimal("0.01"), rounding=ROUND_CEILING)


@dataclass(frozen=True)
class LedgerEntry:
    entry_id: str
    kind: LedgerKind
    session_id: str
    amount: Decimal
    created_at: datetime
    reference_id: str | None = None
    idempotency_key: str = ""


@dataclass
class Payment:
    payment_id: str
    session_id: str
    amount: Decimal
    outcome: PaymentOutcome
    created_at: datetime
    refunded: Decimal = Decimal("0")


@dataclass
class IdempotencyRecord:
    fingerprint: str
    result: object = field(repr=False)
