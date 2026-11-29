"""Revoke contaminated reference batches and freeze every dependent profile and run."""
import hashlib
import json

from typing import Annotated

from pydantic import BaseModel, StringConstraints

from core.errors import DomainError
from domain.bench_policy import Code
from domain.reference_state import batch_revoked


class RecallRequest(BaseModel):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=4, max_length=300)]


def run_under_recall(conn, run_code) -> dict | None:
    """Return the recall order tied to a run when its reference batch has been revoked."""
    return conn.execute(
        """
        SELECT o.id,o.batch_code,o.status
        FROM recall_order_runs orr
        JOIN recall_orders o ON o.id=orr.order_id
        WHERE orr.run_code=%s
        ORDER BY o.id LIMIT 1
        """,
        (run_code,),
    ).fetchone()


# ---------- recall order -------------------------------------------------

def request_digest(batch_code, reason) -> str:
    payload = json.dumps(
        {"batch_code": batch_code, "reason": reason}, sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _order_payload(conn, order):
    runs = conn.execute(
        "SELECT run_code,bag_serial,phase_snapshot,sealed_snapshot FROM recall_order_runs "
        "WHERE order_id=%s ORDER BY run_code",
        (order["id"],),
    ).fetchall()
    return {**order, "runs": runs}


def get_order(conn, order_id):
    order = conn.execute("SELECT * FROM recall_orders WHERE id=%s", (order_id,)).fetchone()
    if order is None:
        raise DomainError(404, "Recall order not found")
    return _order_payload(conn, order)


def list_orders(conn):
    orders = conn.execute("SELECT * FROM recall_orders ORDER BY id DESC").fetchall()
    return {"orders": [_order_payload(conn, order) for order in orders]}


def _freeze_batch_traces(conn, batch_code):
    conn.execute(
        """
        INSERT INTO recalled_reference_traces(bench_code,revision,trace_code,batch_code)
        SELECT t.bench_code,t.revision,t.trace_code,t.batch_code
        FROM reference_traces t
        WHERE t.batch_code=%s
          AND NOT EXISTS (
              SELECT 1 FROM recalled_reference_traces r
              WHERE (r.bench_code,r.revision,r.trace_code)
                  = (t.bench_code,t.revision,t.trace_code)
          )
        """,
        (batch_code,),
    )


def _affected_codes(conn, batch_code):
    affected = conn.execute(
        """
        SELECT r.code
        FROM torque_runs r
        JOIN recalled_reference_traces t
          ON t.bench_code=r.bench_code AND t.revision=r.revision
        WHERE t.batch_code=%s
        ORDER BY r.code
        FOR UPDATE OF r
        """,
        (batch_code,),
    ).fetchall()
    return [row["code"] for row in affected]


def _apply_run_effects(conn, order_id, codes):
    if not codes:
        return
    # Queued runs stop being judged; readings stay, no new score is produced.
    conn.execute(
        "UPDATE jobs SET status='failed',error='Halted by reference batch recall',completed_at=now() "
        "WHERE id IN (SELECT job_id FROM torque_runs WHERE code = ANY(%s)) AND status='queued'",
        (codes,),
    )
    # Issued scores are deactivated but retained for the original dossier.
    conn.execute(
        "UPDATE torque_findings SET revoked_at=now() "
        "WHERE run_code = ANY(%s) AND revoked_at IS NULL",
        (codes,),
    )
    # Sealed bag labels are suspended; the physical evidence stays in place.
    conn.execute(
        "UPDATE sealed_run_packets SET revoked_at=now() "
        "WHERE run_code = ANY(%s) AND revoked_at IS NULL",
        (codes,),
    )
    # Snapshot the affected run codes and bag labels for the maintenance tally.
    conn.execute(
        """
        INSERT INTO recall_order_runs(order_id,run_code,bag_serial,phase_snapshot,sealed_snapshot)
        SELECT %s,r.code,p.bag_serial,r.phase,(p.bag_serial IS NOT NULL)
        FROM torque_runs r
        LEFT JOIN sealed_run_packets p ON p.run_code=r.code
        WHERE r.code = ANY(%s)
        ON CONFLICT (order_id,run_code) DO NOTHING
        """,
        (order_id, codes),
    )


def _refresh_tally(conn, order_id):
    run_count = conn.execute(
        "SELECT count(*) AS n FROM recall_order_runs WHERE order_id=%s", (order_id,),
    ).fetchone()["n"]
    bag_count = conn.execute(
        "SELECT count(DISTINCT bag_serial) AS n FROM recall_order_runs "
        "WHERE order_id=%s AND bag_serial IS NOT NULL",
        (order_id,),
    ).fetchone()["n"]
    conn.execute(
        "UPDATE recall_orders SET affected_run_count=%s,affected_bag_count=%s WHERE id=%s",
        (run_count, bag_count, order_id),
    )


def recall_batch(conn, body: RecallRequest, batch_code: Code, actor):
    """Revoke the batch and freeze its traces/runs atomically; replay resumes the same order."""
    digest = request_digest(batch_code, body.reason)

    known = conn.execute(
        "SELECT 1 FROM reference_traces WHERE batch_code=%s LIMIT 1", (batch_code,),
    ).fetchone()
    if known is None and batch_revoked(conn, batch_code) is None:
        raise DomainError(404, "Reference batch has no recorded traces to recall")

    prior = conn.execute(
        "SELECT * FROM recall_orders WHERE batch_code=%s ORDER BY id LIMIT 1", (batch_code,),
    ).fetchone()
    if prior is not None and prior["request_digest"] != digest:
        raise DomainError(409, "Batch already recalled; replay the original recall order instead of changing it")
    existing = conn.execute(
        "SELECT * FROM recall_orders WHERE batch_code=%s AND request_digest=%s",
        (batch_code, digest),
    ).fetchone()
    if existing is not None:
        # 清点中断后从原单恢复：重试不新增召回单。
        return _resume(conn, existing)

    if batch_revoked(conn, batch_code) is None:
        conn.execute(
            """
            INSERT INTO revoked_reference_batches(batch_code,revoked_by,reason,request_digest)
            VALUES (%s,%s,%s,%s)
            """,
            (batch_code, actor, body.reason, digest),
        )

    order = conn.execute(
        """
        INSERT INTO recall_orders(batch_code,request_digest,reason,created_by)
        VALUES (%s,%s,%s,%s) RETURNING *
        """,
        (batch_code, digest, body.reason, actor),
    ).fetchone()

    # 撤销批号与冻谱、冻跑次在同一事务内提交。
    _freeze_batch_traces(conn, batch_code)
    codes = _affected_codes(conn, batch_code)
    _apply_run_effects(conn, order["id"], codes)
    _refresh_tally(conn, order["id"])
    return get_order(conn, order["id"])


def _resume(conn, order):
    """Replay an interrupted recall from the original order; no new order is created."""
    _freeze_batch_traces(conn, order["batch_code"])
    codes = _affected_codes(conn, order["batch_code"])
    _apply_run_effects(conn, order["id"], codes)
    _refresh_tally(conn, order["id"])
    return get_order(conn, order["id"])


def deliver_order(conn, order_id, actor):
    """Hand the counted recall result to maintenance only after the run/bag tally is complete."""
    order = conn.execute("SELECT * FROM recall_orders WHERE id=%s FOR UPDATE", (order_id,)).fetchone()
    if order is None:
        raise DomainError(404, "Recall order not found")
    if order["status"] == "delivered":
        raise DomainError(409, "Recall order has already been delivered to maintenance")
    runs = conn.execute(
        "SELECT count(*) AS n, count(DISTINCT bag_serial) FILTER (WHERE bag_serial IS NOT NULL) AS bags "
        "FROM recall_order_runs WHERE order_id=%s",
        (order_id,),
    ).fetchone()
    if runs["n"] != order["affected_run_count"] or runs["bags"] != order["affected_bag_count"]:
        raise DomainError(409, "Recall tally is incomplete; finish counting before delivery")
    return conn.execute(
        """
        UPDATE recall_orders
        SET status='delivered',delivered_at=now(),delivered_by=%s
        WHERE id=%s RETURNING *
        """,
        (actor, order_id),
    ).fetchone()
