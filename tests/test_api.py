from datetime import datetime, timedelta, timezone
from decimal import Decimal
from io import BytesIO
import json

from pms.adapters.memory import InMemoryParkingStore
from pms.api.app import create_app
from pms.application.services import ParkingService
from pms.domain.models import Bay, RateTier, TariffPolicy


def setup_app():
    t = TariffPolicy(timedelta(minutes=15), timedelta(minutes=15), (RateTier(None, Decimal("12")),), Decimal("100"))
    return create_app(ParkingService(InMemoryParkingStore([Bay("A")]), t))


def request(app, method, path, body=None, idem=None):
    raw = json.dumps(body or {}).encode()
    env = {"REQUEST_METHOD": method, "PATH_INFO": path, "CONTENT_LENGTH": str(len(raw)), "wsgi.input": BytesIO(raw)}
    if idem:
        env["HTTP_IDEMPOTENCY_KEY"] = idem
    status = []
    result = b"".join(app(env, lambda s, h: status.append(s)))
    return status[0], json.loads(result)


def test_session_entry_lookup_quote_and_settlement_happy_path():
    app = setup_app()
    status, created = request(app, "POST", "/api/v1/sessions", {"vehicle_id": "car"}, "entry")
    assert status == "201 Created"
    sid = created["session_id"]
    status, session = request(app, "GET", f"/api/v1/sessions/{sid}")
    assert status == "200 OK" and session["session"]["state"] == "active"
    status, quote = request(app, "POST", f"/api/v1/sessions/{sid}/exit", {}, "quote")
    assert status == "200 OK" and quote["quote_id"]
    status, payment = request(app, "POST", f"/api/v1/sessions/{sid}/settlement", {"outcome": "approved"}, "pay")
    assert status == "200 OK" and payment["outcome"] == "approved"


def test_missing_idempotency_and_unknown_session_errors():
    app = setup_app()
    status, error = request(app, "POST", "/api/v1/sessions", {"vehicle_id": "car"})
    assert status == "400 Bad Request" and error["error_code"] == "VALIDATION_ERROR"
    status, error = request(app, "GET", "/api/v1/sessions/missing")
    assert status == "404 Not Found" and error["error_code"] == "RESOURCE_NOT_FOUND"


def test_bay_availability_lost_ticket_and_ledger_read():
    app = setup_app()
    status, created = request(app, "POST", "/api/v1/sessions", {"vehicle_id": "car"}, "entry")
    sid = created["session_id"]
    status, availability = request(app, "GET", "/api/v1/bays")
    assert status == "200 OK"
    assert availability["availability"] == [{"bay_type": "standard", "total": 1, "available": 0, "occupied": 1}]
    status, quote = request(app, "POST", f"/api/v1/sessions/{sid}/lost-ticket", {}, "lost")
    assert status == "200 OK" and quote["lost_ticket"] and quote["quote_amount"] == "50.00"
    status, _ = request(app, "POST", f"/api/v1/sessions/{sid}/settlement", {"outcome": "approved"}, "lost-payment")
    assert status == "200 OK"
    status, audit = request(app, "GET", f"/api/v1/sessions/{sid}/ledger")
    assert status == "200 OK" and [e["kind"] for e in audit["entries"]] == ["charge", "payment"]


def test_idempotency_conflict_has_structured_error():
    app = setup_app()
    request(app, "POST", "/api/v1/sessions", {"vehicle_id": "car"}, "entry")
    status, error = request(app, "POST", "/api/v1/sessions", {"vehicle_id": "other"}, "entry")
    assert status == "409 Conflict"
    assert error["error_code"] == "IDEMPOTENCY_CONFLICT"
    assert error["details"] == {}


def test_capacity_and_invalid_transition_use_conflict_envelope():
    app = setup_app()
    _, first = request(app, "POST", "/api/v1/sessions", {"vehicle_id": "car"}, "entry")
    status, unavailable = request(app, "POST", "/api/v1/sessions", {"vehicle_id": "other"}, "entry-2")
    assert status == "409 Conflict" and unavailable["error_code"] == "CAPACITY_UNAVAILABLE"
    status, invalid = request(app, "POST", f"/api/v1/sessions/{first['session_id']}/settlement", {"outcome": "approved"}, "settle-early")
    assert status == "409 Conflict" and invalid["error_code"] == "INVALID_STATE"
