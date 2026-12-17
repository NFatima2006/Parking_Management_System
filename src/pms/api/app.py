"""Small dependency-free WSGI REST adapter for /api/v1."""
from datetime import datetime
from decimal import Decimal
import json

from pms.domain.models import PaymentOutcome
from pms.application.services import CapacityUnavailable, IdempotencyConflict, ResourceNotFound
from pms.domain.models import InvalidTransition


def create_app(service):
    def app(environ, start_response):
        method, path = environ["REQUEST_METHOD"], environ.get("PATH_INFO", "")
        headers = {k[5:].replace("_", "-").lower(): v for k, v in environ.items() if k.startswith("HTTP_")}
        try:
            length = int(environ.get("CONTENT_LENGTH") or 0)
            body = json.loads(environ["wsgi.input"].read(length) or b"{}")
            key = headers.get("idempotency-key", "")
            if method == "GET" and path == "/api/v1/bays":
                payload, status = {"availability": service.bay_availability()}, "200 OK"
            elif method == "GET" and path.startswith("/api/v1/sessions/") and path.endswith("/ledger"):
                sid = path.split("/")[-2]
                payload, status = {"entries": _jsonable(service.ledger_for_session(sid))}, "200 OK"
            elif method == "POST" and path == "/api/v1/sessions":
                result = service.enter(body["vehicle_id"], key, bay_type=body.get("bay_type", "standard"))
                payload, status = {"session_id": result.session_id, "bay_id": result.bay_id, "replayed": result.replayed}, "201 Created"
            elif method == "GET" and path.startswith("/api/v1/sessions/"):
                data = service.get_session(path.rsplit("/", 1)[-1])
                payload, status = _jsonable(data), "200 OK"
            elif method == "POST" and path.endswith("/exit"):
                sid = path.split("/")[-2]
                s = service.quote_exit(sid, key)
                payload, status = _jsonable(s), "200 OK"
            elif method == "POST" and path.endswith("/lost-ticket"):
                sid = path.split("/")[-2]
                payload, status = _jsonable(service.quote_lost_ticket(sid, key)), "200 OK"
            elif method == "POST" and path.endswith("/settlement"):
                sid = path.split("/")[-2]
                result = service.settle(sid, key, PaymentOutcome(body["outcome"]))
                payload, status = _jsonable(result), ("402 Payment Required" if result is None else "200 OK")
            elif method == "POST" and path.endswith("/refunds"):
                pid = path.split("/")[-2]
                result = service.refund(pid, Decimal(str(body["amount"])), key)
                payload, status = _jsonable(result), "201 Created"
            else:
                payload, status = _error("NOT_FOUND", "Route not found"), "404 Not Found"
        except IdempotencyConflict as exc:
            payload, status = _error("IDEMPOTENCY_CONFLICT", str(exc)), "409 Conflict"
        except ResourceNotFound as exc:
            payload, status = _error("RESOURCE_NOT_FOUND", str(exc)), "404 Not Found"
        except (CapacityUnavailable, InvalidTransition) as exc:
            code = "CAPACITY_UNAVAILABLE" if isinstance(exc, CapacityUnavailable) else "INVALID_STATE"
            payload, status = _error(code, str(exc)), "409 Conflict"
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            message = str(exc)
            payload, status = _error("VALIDATION_ERROR", message), "400 Bad Request"
        encoded = json.dumps(payload, separators=(",", ":")).encode()
        start_response(status, [("Content-Type", "application/json"), ("Content-Length", str(len(encoded)))])
        return [encoded]
    return app


def _error(code, message, details=None):
    return {"error_code": code, "message": message, "details": details or {}}


def _jsonable(obj):
    if obj is None:
        return None
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return str(obj)
    if hasattr(obj, "value"):
        return obj.value
    if hasattr(obj, "__dataclass_fields__"):
        return {name: _jsonable(getattr(obj, name)) for name in obj.__dataclass_fields__}
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    return obj
