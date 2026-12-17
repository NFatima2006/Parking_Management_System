# Parking Management System

Python 3.13 parking backend with a framework-free domain, application use cases, WSGI REST adapter, in-memory adapter, and PostgreSQL transaction primitives.

## Correctness model

- A bay is claimed/released only through owner-checked state transitions. The in-memory unit of work serializes threads and rolls back failed commands; it is process-local and not durable.
- Entry, exit quote, settlement, and refund commands use request-fingerprinted idempotency keys. Reusing a key with a different intent returns a conflict.
- Tariffs apply free grace, round billable time up to configured increments, apply progressive rate bands and a cap per elapsed 24-hour period. Lost tickets use a configurable flat fee (default `50.00`).
- Charges/payments/refunds are appended as ledger events. Refunds are negative compensating entries; the SQL schema blocks ledger updates/deletes.
- PostgreSQL allocation and settlement primitives use transactions and row locks. The adapter is not yet a drop-in implementation of the in-memory store used by `ParkingService`; live DB tests exercise its explicit methods.

## REST routes (`/api/v1`)

- `GET /bays` — bay totals by type and occupancy.
- `POST /sessions` — allocate a bay and create a session; requires `Idempotency-Key` and `vehicle_id`.
- `GET /sessions/{id}` and `GET /sessions/{id}/ledger` — session and ordered audit entries.
- `POST /sessions/{id}/exit` and `/lost-ticket` — create a tariff or lost-ticket quote; requires `Idempotency-Key`.
- `POST /sessions/{id}/settlement` — body `{ "outcome": "approved|declined|pending" }`; requires `Idempotency-Key`.
- `POST /payments/{id}/refunds` — body `{ "amount": "12.34" }`; requires `Idempotency-Key`.

Errors use `{ "error_code", "message", "details" }`. The current WSGI adapter is a callable for embedding/testing; a production server and authentication are not included.

## Tests

Run fast tests with `.venv\\Scripts\\pytest.exe`. Optional PostgreSQL tests are marked `integration` and require `PMS_TEST_DATABASE_URL` plus `psycopg` installed in `.venv`; they create and drop an isolated schema. The SQL schema is `sql/001_initial_schema.sql`.
