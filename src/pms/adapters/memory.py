"""Thread-safe in-memory unit of work; process-local, not durable."""
from copy import deepcopy
from threading import RLock


class InMemoryParkingStore:
    def __init__(self, bays=()):
        self.bays = {b.bay_id: deepcopy(b) for b in bays}
        self.sessions = {}
        self.idempotency = {}
        self.payments = {}
        self.ledger = []
        self._lock = RLock()

    def __enter__(self):
        self._lock.acquire()
        self._snapshot = (deepcopy(self.bays), deepcopy(self.sessions), deepcopy(self.idempotency), deepcopy(self.payments), deepcopy(self.ledger))
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None:
            self.bays, self.sessions, self.idempotency, self.payments, self.ledger = self._snapshot
        self._lock.release()

