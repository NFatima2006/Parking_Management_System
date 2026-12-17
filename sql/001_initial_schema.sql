CREATE TABLE facilities (
    facility_id text PRIMARY KEY,
    name text NOT NULL
);
CREATE TABLE bays (
    bay_id text PRIMARY KEY,
    facility_id text NOT NULL REFERENCES facilities(facility_id),
    bay_type text NOT NULL,
    state text NOT NULL CHECK (state IN ('available','occupied')),
    session_id uuid UNIQUE
);
CREATE TABLE parking_sessions (
    session_id uuid PRIMARY KEY,
    bay_id text NOT NULL REFERENCES bays(bay_id),
    vehicle_id text NOT NULL,
    state text NOT NULL CHECK (state IN ('active','exit_pending','settled','closed')),
    entered_at timestamptz NOT NULL,
    exited_at timestamptz,
    quote_id uuid,
    quote_amount numeric(12,2),
    quote_expires_at timestamptz,
    lost_ticket boolean NOT NULL DEFAULT false,
    CHECK ((state IN ('active','exit_pending') AND exited_at IS NULL) OR (state IN ('settled','closed') AND exited_at IS NOT NULL))
);
ALTER TABLE bays ADD CONSTRAINT bays_session_fk FOREIGN KEY (session_id) REFERENCES parking_sessions(session_id) DEFERRABLE INITIALLY DEFERRED;
CREATE TABLE idempotency_records (
    scope text NOT NULL,
    idem_key text NOT NULL,
    fingerprint char(64) NOT NULL,
    result jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (scope, idem_key)
);
CREATE TABLE payments (
    payment_id uuid PRIMARY KEY,
    session_id uuid NOT NULL REFERENCES parking_sessions(session_id),
    amount numeric(12,2) NOT NULL CHECK (amount >= 0),
    refunded numeric(12,2) NOT NULL DEFAULT 0 CHECK (refunded >= 0 AND refunded <= amount),
    outcome text NOT NULL CHECK (outcome IN ('approved','declined','pending')),
    created_at timestamptz NOT NULL
);
CREATE TABLE ledger_entries (
    entry_id uuid PRIMARY KEY,
    session_id uuid NOT NULL REFERENCES parking_sessions(session_id),
    payment_id uuid REFERENCES payments(payment_id),
    kind text NOT NULL CHECK (kind IN ('charge','payment','refund')),
    amount numeric(12,2) NOT NULL,
    idempotency_key text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL
);
CREATE FUNCTION reject_ledger_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'ledger_entries is append-only'; END; $$;
CREATE TRIGGER ledger_no_update BEFORE UPDATE OR DELETE ON ledger_entries FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();
CREATE INDEX sessions_active_by_bay ON parking_sessions (bay_id) WHERE state IN ('active','exit_pending');
