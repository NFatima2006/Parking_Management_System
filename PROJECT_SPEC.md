# Parking Management System

## Purpose and boundary
Track bay capacity and walk-in parking sessions, then support deterministic billing and payment recording. The framework-free domain owns eligibility, occupancy, session states, and tariff/ledger policy boundaries. HTTP, PostgreSQL, payment providers, and gates are adapters. MVP does not control hardware or move real money.

## MVP model and invariants
- `Bay`: type, available/occupied state, optional owning session. A bay is claimed once and released only by its owning session.
- `ParkingSession`: vehicle, bay, UTC entry/exit times, active → exit-pending → closed. Invalid transitions reject. Settlement and bay release are one atomic command.
- `IdempotencyRecord`: key, canonical request fingerprint, result. Same key and payload replays; same key with different payload conflicts.
- Allocation chooses one eligible available bay and commits occupancy plus session creation together. Never infer a successful claim from a prior availability read.
- Reservations, subscriptions, multi-facility administration, real payments, and hardware are later phases.

## Billing boundary
Tariff policy calculates a charge from session times and a versioned tariff; payment is a separate port. Ledger events are append-only, idempotent, and corrected with adjustments. Owner direction: hourly/tiered rates, short grace, rounded increments, explicit lost-ticket rule, and idempotent payment/refund postings. Exact cap, partial-refund, post-payment grace, and payment state semantics need confirmation before implementation.

## Runtime and quality
Python 3.13; PostgreSQL target behind repository/unit-of-work ports. In-memory tests establish process-local behavior only. REST/JSON `/api/v1/` is approved direction; review the endpoint/schema draft before implementation. Alembic is proposed; local PostgreSQL via Compose versus test harness is pending confirmation. Test transitions, rollback, retry identity, capacity races, and PostgreSQL concurrency before production claims. Scale/SLO targets remain open.
