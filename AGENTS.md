# Engineering rules

- Keep domain logic independent of HTTP, database, and hardware packages. Adapters implement application ports.
- Allocation, session transition, bay release, and ledger posting must be atomic at the enforcing persistence boundary; availability reads do not reserve capacity.
- Use timezone-aware UTC timestamps, decimal-safe money, explicit transitions, request-fingerprinted idempotency, and append-only financial events.
- PostgreSQL is the production target. SQLite is suitable for local experiments only; its locking behavior does not prove PostgreSQL race safety. Alembic is proposed. Local PostgreSQL setup (Compose or test harness) is pending approval.
- Keep skills canonical under `docs/skills/`. No duplicate `.agents/skills` copies.
- Use `.venv\\Scripts\\python.exe` and `.venv\\Scripts\\pytest.exe`; run tests and report exact results. Do not claim the in-memory adapter proves cross-process or durable guarantees.
- Ask before changing tariff/payment/refund semantics, selecting migration or local database infrastructure, adding heavy dependencies or external integrations, changing the approved `/api/v1` contract, or pushing/rewriting Git history.
- Present endpoint/schema draft for review before implementing the full REST surface.
