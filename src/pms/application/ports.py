"""Ports required by application use cases."""
from datetime import datetime
from decimal import Decimal
from pms.domain.models import PaymentOutcome
from typing import Protocol
from pms.domain.models import Bay, ParkingSession


class ParkingUnitOfWork(Protocol):
    bays: dict[str, Bay]
    sessions: dict[str, ParkingSession]
    idempotency: dict[str, tuple[str, object]]
    def __enter__(self): ...
    def __exit__(self, exc_type, exc, tb): ...


class TariffPolicy(Protocol):
    """Pure, deterministic time-to-charge policy."""
    def quote(self, entered_at: datetime, exited_at: datetime) -> Decimal: ...
