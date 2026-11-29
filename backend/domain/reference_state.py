"""Active vs revoked state of reference traces for a fixture revision."""
from core.errors import DomainError
from domain.bench_policy import MIN_REFERENCE_BATCHES, MIN_TRACES


def batch_revoked(conn, batch_code) -> dict | None:
    return conn.execute(
        "SELECT * FROM revoked_reference_batches WHERE batch_code=%s", (batch_code,),
    ).fetchone()


def active_reference_rows(conn, bench_code, revision):
    """Reference traces still allowed for scoring (revoked batches are removed)."""
    return conn.execute(
        """
        SELECT t.trace_code,t.batch_code,t.rpm,t.tension_n,t.start_nm,t.steady_nm,t.ripple_nm
        FROM reference_traces t
        WHERE t.bench_code=%s AND t.revision=%s
          AND NOT EXISTS (
              SELECT 1 FROM recalled_reference_traces r
              WHERE (r.bench_code,r.revision,r.trace_code)
                  = (t.bench_code,t.revision,t.trace_code)
          )
        ORDER BY t.trace_code
        """,
        (bench_code, revision),
    ).fetchall()


def ensure_scorable_profile(conn, bench_code, revision):
    """A contaminated profile cannot score new or queued runs until it is recalibrated."""
    reference = active_reference_rows(conn, bench_code, revision)
    if len(reference) < MIN_TRACES:
        raise DomainError(409, "Reference profile is suspended: too few active traces after the recall")
    if len({row["batch_code"] for row in reference}) < MIN_REFERENCE_BATCHES:
        raise DomainError(409, "Reference profile is suspended: active clean batches are below two")
    if len({row["tension_n"] for row in reference}) < 4:
        raise DomainError(409, "Reference profile is suspended: active tension coverage is insufficient")
    return reference
