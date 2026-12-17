"""Opt-in PostgreSQL integration checks; never required for the fast suite."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest

pytestmark = pytest.mark.integration


@pytest.fixture
def pg_store():
    url = os.getenv("PMS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("set PMS_TEST_DATABASE_URL to enable PostgreSQL integration tests")
    psycopg = pytest.importorskip("psycopg", reason="install psycopg in .venv for PostgreSQL integration tests")
    from psycopg import sql
    from pms.adapters.postgres import PostgresUnitOfWork

    schema = f"pms_test_{uuid4().hex}"
    admin = psycopg.connect(url, autocommit=True)
    admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))

    def connect():
        conn = psycopg.connect(url)
        conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
        return conn

    try:
        conn = connect()
        with conn:
            conn.execute(Path("sql/001_initial_schema.sql").read_text(encoding="utf-8"), prepare=False)
            conn.execute("INSERT INTO facilities(facility_id,name) VALUES ('test','test')")
            conn.execute("INSERT INTO bays(bay_id,facility_id,bay_type,state) VALUES ('B1','test','standard','available')")
        conn.close()
        yield PostgresUnitOfWork(connect), connect
    finally:
        admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
        admin.close()


def test_postgres_claim_exit_settlement_and_refund(pg_store):
    store, connect = pg_store
    sid, pid, rid = uuid4(), uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    assert store.allocate("test", "standard", sid, "car", now) == "B1"
    quote_id = uuid4()
    store.quote_exit(sid, quote_id, 12, now + timedelta(hours=1), now + timedelta(hours=1, minutes=15), "q1", "f" * 64)
    store.settle_and_release(sid, now + timedelta(hours=1), pid, 12, "approved", "s1", "e" * 64)
    store.refund(pid, rid, 2, now + timedelta(hours=2), "r1", "a" * 64)
    conn = connect()
    with conn:
        state = conn.execute("SELECT state FROM parking_sessions WHERE session_id=%s", (sid,)).fetchone()[0]
        bay_state = conn.execute("SELECT state FROM bays WHERE bay_id='B1'").fetchone()[0]
        kinds = [row[0] for row in conn.execute("SELECT kind FROM ledger_entries WHERE session_id=%s ORDER BY created_at,kind", (sid,))]
    conn.close()
    assert (state, bay_state) == ("closed", "available")
    assert set(kinds) == {"charge", "payment", "refund"}


def test_postgres_last_bay_claim_race(pg_store):
    store, _ = pg_store
    barrier = Barrier(2)
    at = datetime.now(timezone.utc)

    def claim(index):
        barrier.wait()
        try:
            store.allocate("test", "standard", uuid4(), f"car-{index}", at)
            return True
        except ValueError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, range(2)))
    assert sum(results) == 1
