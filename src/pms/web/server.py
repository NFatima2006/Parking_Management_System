"""Runs the parking GUI and the REST API together from one process.

From the repository root:

    cd src
    python -m pms.web.server

Then open http://127.0.0.1:8000/ in a browser. Set PMS_PORT to change the port.
State is held in memory and is lost when the server stops.
"""
from datetime import timedelta
from decimal import Decimal
import os
from pathlib import Path
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIServer, make_server

from pms.adapters.memory import InMemoryParkingStore
from pms.api.app import create_app
from pms.application.services import ParkingService
from pms.domain.models import Bay, RateTier, TariffPolicy

STATIC_DIR = Path(__file__).resolve().parent / "static"

# Explicit allowlist: only these files can be served, so no path traversal is possible.
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
}


def demo_bays():
    return [Bay(f"S{i}", "standard") for i in range(1, 7)] + [Bay(f"A{i}", "accessible") for i in range(1, 3)]


def demo_tariff():
    """Demo tariff only. Replace with the facility's real policy.

    Uses a single tier: TariffPolicy's tier validation currently rejects multi-tier
    policies (see models.py), so progressive bands are not exercised here.
    """
    return TariffPolicy(
        free_grace=timedelta(minutes=10),
        increment=timedelta(minutes=15),
        tiers=(RateTier(None, Decimal("6.00")),),
        daily_cap=Decimal("40.00"),
    )


def build_app(service=None):
    """Return one WSGI app: /api/* goes to the REST adapter, everything else to static files."""
    if service is None:
        service = ParkingService(InMemoryParkingStore(demo_bays()), demo_tariff())
    api = create_app(service)

    def app(environ, start_response):
        path = environ.get("PATH_INFO", "")
        if path.startswith("/api/"):
            return api(environ, start_response)
        if environ.get("REQUEST_METHOD") not in ("GET", "HEAD"):
            return _send(start_response, "405 Method Not Allowed", b"Method not allowed", "text/plain; charset=utf-8")
        asset = ASSETS.get(path)
        if asset is None:
            return _send(start_response, "404 Not Found", b"Not found", "text/plain; charset=utf-8")
        filename, content_type = asset
        return _send(start_response, "200 OK", (STATIC_DIR / filename).read_bytes(), content_type)

    return app


def _send(start_response, status, body, content_type):
    start_response(status, [
        ("Content-Type", content_type),
        ("Content-Length", str(len(body))),
        ("Cache-Control", "no-store"),
    ])
    return [body]


class ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


def main(host="127.0.0.1", port=None):
    port = port if port is not None else int(os.environ.get("PMS_PORT", "8000"))
    with make_server(host, port, build_app(), server_class=ThreadingWSGIServer) as httpd:
        print(f"Parking GUI running at http://{host}:{port}/  (Ctrl+C to stop)")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped.")


if __name__ == "__main__":
    main()
