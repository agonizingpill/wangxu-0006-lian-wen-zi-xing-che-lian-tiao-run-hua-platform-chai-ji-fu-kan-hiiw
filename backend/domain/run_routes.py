"""Record and retrieve no-load test runs through the calibration gate."""
from fastapi import APIRouter, Depends, Query

from core.access import allow
from core.db import transaction
from domain.bench_policy import Phase
from domain.torque_log import ObservedRun, queue_run, run_record

router = APIRouter(prefix="/runs", tags=["空转力矩"])


@router.post("", status_code=202)
def measure(data: ObservedRun, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return queue_run(conn, data, actor["username"])


@router.get("")
def recent_runs(phase: Phase | None = None, limit: int = Query(30, ge=1, le=100), _actor=Depends(allow())):
    with transaction() as conn:
        return {"runs": conn.execute(
            """
            SELECT r.code,r.bench_code,r.revision,r.lubricant_batch,r.phase,r.job_id,r.recorded_at,
                   f.revoked_at IS NOT NULL AS finding_suspended,
                   COALESCE(p.revoked_at IS NOT NULL, false) AS bag_suspended
            FROM torque_runs r
            LEFT JOIN torque_findings f ON f.run_code=r.code
            LEFT JOIN sealed_run_packets p ON p.run_code=r.code
            WHERE (%s::text IS NULL OR r.phase=%s)
            ORDER BY r.recorded_at DESC,r.code LIMIT %s
            """,
            (phase, phase, limit),
        ).fetchall()}


@router.get("/{code}")
def run_detail(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        observed = run_record(conn, code)
        finding = conn.execute("SELECT * FROM torque_findings WHERE run_code=%s", (code,)).fetchone()
        packet = conn.execute(
            "SELECT bag_serial,sealed_by,sealed_at,revoked_at FROM sealed_run_packets WHERE run_code=%s",
            (code,),
        ).fetchone()
        recalls = conn.execute(
            """
            SELECT o.id,o.batch_code,o.status,orr.bag_serial
            FROM recall_order_runs orr
            JOIN recall_orders o ON o.id=orr.order_id
            WHERE orr.run_code=%s ORDER BY o.id
            """,
            (code,),
        ).fetchall()
        return {
            "measurement": observed,
            "novelty": finding,
            "packet": packet,
            "recall_orders": recalls,
            "scoring_suspended": finding is not None and finding["revoked_at"] is not None,
        }
