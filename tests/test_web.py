from datetime import datetime, timedelta, timezone
from decimal import Decimal
from io import BytesIO
import json

from pms.adapters.memory import InMemoryParkingStore
from pms.application.services import ParkingService
from pms.domain.models import Bay, RateTier, TariffPolicy
from pms.web.server import build_app, demo_bays, demo_tariff


def call(app, method, path, body=None, idem=None):
    raw = json.dumps(body).encode() if body is not None else b""
    env = {"REQUEST_METHOD": method, "PATH_INFO": path, "CONTENT_LENGTH": str(len(raw)), "wsgi.input": BytesIO(raw)}
    if idem:
        env["HTTP_IDEMPOTENCY_KEY"] = idem
    captured = {}

    def start_response(status, headers):
        captured["status"] = status
        captured["headers"] = dict(headers)

    body_bytes = b"".join(app(env, start_response))
    return captured["status"], captured["headers"], body_bytes


def test_root_serves_the_gui_page():
    status, headers, body = call(build_app(), "GET", "/")
    assert status == "200 OK"
    assert headers["Content-Type"].startswith("text/html")
    assert b"Parking Management" in body and b'src="/app.js"' in body


def test_static_assets_have_correct_content_types():
    app = build_app()
    status, headers, body = call(app, "GET", "/app.js")
    assert status == "200 OK" and headers["Content-Type"].startswith("text/javascript")
    assert b"fetch(API" in body or b"const API" in body
    status, headers, _ = call(app, "GET", "/styles.css")
    assert status == "200 OK" and headers["Content-Type"].startswith("text/css")


def test_unknown_and_traversal_paths_are_not_served():
    app = build_app()
    assert call(app, "GET", "/nope")[0] == "404 Not Found"
    assert call(app, "GET", "/../server.py")[0] == "404 Not Found"
    assert call(app, "GET", "/web/server.py")[0] == "404 Not Found"


def test_static_routes_reject_writes():
    assert call(build_app(), "POST", "/")[0] == "405 Method Not Allowed"


def test_api_is_mounted_under_the_same_app():
    app = build_app()
    status, _, body = call(app, "GET", "/api/v1/bays")
    assert status == "200 OK"
    rows = json.loads(body)["availability"]
    assert [(r["bay_type"], r["total"], r["available"]) for r in rows] == [("accessible", 2, 2), ("standard", 6, 6)]


def test_entry_and_exit_flow_works_through_combined_app():
    app = build_app()
    status, _, body = call(app, "POST", "/api/v1/sessions", {"vehicle_id": "KHI-123", "bay_type": "standard"}, "k1")
    assert status == "201 Created"
    sid = json.loads(body)["session_id"]
    status, _, body = call(app, "POST", f"/api/v1/sessions/{sid}/exit", {}, "k2")
    assert status == "200 OK" and json.loads(body)["state"] == "exit_pending"
    status, _, body = call(app, "POST", f"/api/v1/sessions/{sid}/settlement", {"outcome": "approved"}, "k3")
    assert status == "200 OK" and json.loads(body)["outcome"] == "approved"


def test_declined_payment_keeps_bay_occupied_and_reports_402():
    app = build_app()
    _, _, body = call(app, "POST", "/api/v1/sessions", {"vehicle_id": "car", "bay_type": "accessible"}, "k1")
    sid = json.loads(body)["session_id"]
    call(app, "POST", f"/api/v1/sessions/{sid}/exit", {}, "k2")
    status, _, _ = call(app, "POST", f"/api/v1/sessions/{sid}/settlement", {"outcome": "declined"}, "k3")
    assert status == "402 Payment Required"
    status, _, body = call(app, "GET", f"/api/v1/sessions/{sid}")
    assert json.loads(body)["bay"]["state"] == "occupied"


def test_demo_configuration_is_valid_and_has_both_bay_types():
    assert {b.bay_type for b in demo_bays()} == {"standard", "accessible"}
    assert len({b.bay_id for b in demo_bays()}) == len(demo_bays())
    entered = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)
    assert demo_tariff().quote(entered, entered + timedelta(hours=1)) > 0


def test_custom_service_can_be_injected():
    tariff = TariffPolicy(timedelta(0), timedelta(minutes=15), (RateTier(None, Decimal("1")),), Decimal("10"))
    service = ParkingService(InMemoryParkingStore([Bay("Z1")]), tariff)
    status, _, body = call(build_app(service), "GET", "/api/v1/bays")
    assert status == "200 OK" and json.loads(body)["availability"][0]["total"] == 1
