"""PostgreSQL transaction primitives. Requires a psycopg connection factory."""
from contextlib import contextmanager
import json


class PostgresUnitOfWork:
    """Small explicit SQL UoW; allocate/release lock rows in a single transaction."""
    def __init__(self, connection_factory):
        self.connection_factory = connection_factory

    @contextmanager
    def transaction(self):
        conn = self.connection_factory()
        try:
            with conn:
                with conn.cursor() as cur:
                    yield cur
        finally:
            conn.close()

    def allocate(self, facility_id, bay_type, session_id, vehicle_id, entered_at):
        with self.transaction() as cur:
            cur.execute("""SELECT bay_id FROM bays WHERE facility_id=%s AND bay_type=%s AND state='available'
                          ORDER BY bay_id LIMIT 1 FOR UPDATE SKIP LOCKED""", (facility_id, bay_type))
            row = cur.fetchone()
            if row is None:
                raise ValueError("no eligible bay available")
            bay_id = row[0]
            cur.execute("INSERT INTO parking_sessions(session_id,bay_id,vehicle_id,state,entered_at) VALUES (%s,%s,%s,'active',%s)",
                        (session_id, bay_id, vehicle_id, entered_at))
            cur.execute("UPDATE bays SET state='occupied',session_id=%s WHERE bay_id=%s AND state='available'", (session_id, bay_id))
            if cur.rowcount != 1:
                raise RuntimeError("atomic bay claim lost")
            return bay_id

    def get_session(self, session_id):
        with self.transaction() as cur:
            cur.execute("""SELECT s.session_id,s.bay_id,s.vehicle_id,s.state,s.entered_at,s.exited_at,
                              s.quote_id,s.quote_amount,s.quote_expires_at,b.state
                           FROM parking_sessions s JOIN bays b USING (bay_id) WHERE s.session_id=%s""", (session_id,))
            row = cur.fetchone()
            if row is None:
                raise ValueError("session not found")
            return row

    def quote_exit(self, session_id, quote_id, amount, quoted_at, expires_at, idem_key, fingerprint, lost_ticket=False):
        with self.transaction() as cur:
            cur.execute("INSERT INTO idempotency_records(scope,idem_key,fingerprint) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING idem_key",
                        ("exit_quote", idem_key, fingerprint))
            if cur.fetchone() is None:
                cur.execute("SELECT fingerprint,result FROM idempotency_records WHERE scope=%s AND idem_key=%s FOR UPDATE", ("exit_quote", idem_key))
                fp, result = cur.fetchone()
                if fp != fingerprint:
                    raise ValueError("idempotency key reused with different request")
                return result
            cur.execute("INSERT INTO ledger_entries(entry_id,session_id,kind,amount,idempotency_key,created_at) VALUES (%s,%s,'charge',%s,%s,%s)",
                        (quote_id, session_id, amount, "charge:" + idem_key, quoted_at))
            cur.execute("UPDATE parking_sessions SET state='exit_pending',exited_at=%s,quote_id=%s,quote_amount=%s,quote_expires_at=%s,lost_ticket=%s WHERE session_id=%s AND state='active' RETURNING session_id",
                        (quoted_at, quote_id, amount, expires_at, lost_ticket, session_id))
            if cur.fetchone() is None:
                raise ValueError("session is not active")
            result = {"session_id": str(session_id), "quote_id": str(quote_id), "amount": str(amount), "expires_at": expires_at.isoformat()}
            cur.execute("UPDATE idempotency_records SET result=%s::jsonb WHERE scope='exit_quote' AND idem_key=%s", (json.dumps(result), idem_key))
            return result

    def settle_and_release(self, session_id, exited_at, payment_id, amount, outcome, idem_key, fingerprint):
        with self.transaction() as cur:
            cur.execute("INSERT INTO idempotency_records(scope,idem_key,fingerprint) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING idem_key",
                        ("settlement", idem_key, fingerprint))
            if cur.fetchone() is None:
                cur.execute("SELECT fingerprint,result FROM idempotency_records WHERE scope=%s AND idem_key=%s FOR UPDATE", ("settlement", idem_key))
                prior = cur.fetchone()
                if prior[0] != fingerprint:
                    raise ValueError("idempotency key reused with different request")
                return prior[1]
            cur.execute("SELECT bay_id,state FROM parking_sessions WHERE session_id=%s FOR UPDATE", (session_id,))
            row = cur.fetchone()
            if row is None or row[1] != "exit_pending":
                raise ValueError("session has no payable exit quote")
            bay_id = row[0]
            cur.execute("SELECT state,session_id FROM bays WHERE bay_id=%s FOR UPDATE", (bay_id,))
            if cur.fetchone() != ("occupied", session_id):
                raise ValueError("bay occupancy does not match session")
            cur.execute("INSERT INTO payments(payment_id,session_id,amount,outcome,created_at) VALUES (%s,%s,%s,%s,%s)",
                        (payment_id, session_id, amount, outcome, exited_at))
            if outcome == "approved":
                cur.execute("INSERT INTO ledger_entries(entry_id,session_id,payment_id,kind,amount,idempotency_key,created_at) VALUES (gen_random_uuid(),%s,%s,'payment',%s,%s,%s)",
                            (session_id, payment_id, amount, idem_key, exited_at))
                cur.execute("UPDATE parking_sessions SET state='closed',exited_at=%s WHERE session_id=%s", (exited_at, session_id))
                cur.execute("UPDATE bays SET state='available',session_id=NULL WHERE bay_id=%s AND session_id=%s", (bay_id, session_id))
            cur.execute("UPDATE idempotency_records SET result=%s::jsonb WHERE scope='settlement' AND idem_key=%s", ('{"payment_id":"'+str(payment_id)+'"}', idem_key))
            return {"payment_id": str(payment_id), "outcome": outcome}

    def refund(self, payment_id, refund_id, amount, refunded_at, idem_key, fingerprint):
        with self.transaction() as cur:
            cur.execute("INSERT INTO idempotency_records(scope,idem_key,fingerprint) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING idem_key",
                        ("refund", idem_key, fingerprint))
            if cur.fetchone() is None:
                cur.execute("SELECT fingerprint,result FROM idempotency_records WHERE scope='refund' AND idem_key=%s FOR UPDATE", (idem_key,))
                fp, result = cur.fetchone()
                if fp != fingerprint:
                    raise ValueError("idempotency key reused with different request")
                return result
            cur.execute("UPDATE payments SET refunded=refunded+%s WHERE payment_id=%s AND outcome='approved' AND refunded+%s<=amount RETURNING session_id",
                        (amount, payment_id, amount))
            row = cur.fetchone()
            if row is None:
                raise ValueError("refund exceeds approved payment or payment not found")
            cur.execute("INSERT INTO ledger_entries(entry_id,session_id,payment_id,kind,amount,idempotency_key,created_at) VALUES (%s,%s,%s,'refund',%s,%s,%s)",
                        (refund_id, row[0], payment_id, -amount, idem_key, refunded_at))
            result = {"refund_id": str(refund_id), "payment_id": str(payment_id), "amount": str(amount)}
            cur.execute("UPDATE idempotency_records SET result=%s::jsonb WHERE scope='refund' AND idem_key=%s", (json.dumps(result), idem_key))
            return result
