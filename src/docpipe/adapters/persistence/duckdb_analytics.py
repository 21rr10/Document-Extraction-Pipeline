"""Zero-server analytics layer exporting operational summaries (DuckDB-ready)."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from docpipe.adapters.persistence.sqlite_repo import open_sqlite_connection


@dataclass(frozen=True)
class PipelineAnalyticsSummary:
    """Aggregated operational KPIs computed across all document runs."""

    total_runs: int
    state_counts: dict[str, int]
    auto_approved_count: int
    hitl_count: int
    quarantined_count: int
    dead_letter_count: int
    hitl_escalation_rate: float
    avg_confidence: float | None


def compute_analytics_summary(db_path: Path) -> PipelineAnalyticsSummary:
    """Compute operational KPIs directly from the SQLite WAL ledger."""
    conn = open_sqlite_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT state, COUNT(*) AS cnt FROM document_runs GROUP BY state"
        ).fetchall()
        state_counts = {str(r["state"]): int(r["cnt"]) for r in rows}
        total = sum(state_counts.values())
        avg_row = conn.execute(
            "SELECT AVG(composite_confidence) AS avg_conf FROM document_runs "
            "WHERE composite_confidence IS NOT NULL"
        ).fetchone()
    finally:
        conn.close()

    auto_approved = state_counts.get("AUTO_APPROVED", 0)
    hitl = (
        state_counts.get("HITL_PENDING", 0)
        + state_counts.get("HITL_IN_REVIEW", 0)
        + state_counts.get("HITL_APPROVED", 0)
        + state_counts.get("HITL_REJECTED", 0)
    )
    quarantined = state_counts.get("QUARANTINED", 0)
    dead_letter = state_counts.get("DEAD_LETTER", 0)
    eligible = auto_approved + hitl
    hitl_rate = round((hitl / eligible), 4) if eligible > 0 else 0.0
    avg_conf = round(float(avg_row["avg_conf"]), 4) if avg_row and avg_row["avg_conf"] else None

    return PipelineAnalyticsSummary(
        total_runs=total,
        state_counts=state_counts,
        auto_approved_count=auto_approved,
        hitl_count=hitl,
        quarantined_count=quarantined,
        dead_letter_count=dead_letter,
        hitl_escalation_rate=hitl_rate,
        avg_confidence=avg_conf,
    )


def export_runs_parquet_or_json(db_path: Path, output_path: Path) -> Path:
    """Export flattened document runs to Parquet (when DuckDB installed) or JSON."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.suffix.lower() == ".parquet":
        try:
            import duckdb
        except ImportError as exc:
            raise RuntimeError(
                "DuckDB is required for Parquet export. Install with `uv sync --extra analytics`."
            ) from exc
        safe_db = db_path.resolve().as_posix().replace("'", "''")
        safe_out = output_path.resolve().as_posix().replace("'", "''")
        con = duckdb.connect(":memory:")
        try:
            con.execute("INSTALL sqlite; LOAD sqlite;")
            con.execute("ATTACH '" + safe_db + "' AS op (TYPE SQLITE, READ_ONLY)")
            con.execute(
                "COPY (SELECT document_id, artifact_sha256, schema_version, state, "
                "composite_confidence, provenance_sha256, created_at "
                "FROM op.document_runs) TO '" + safe_out + "' (FORMAT PARQUET)"
            )
        finally:
            con.close()
        return output_path

    conn = sqlite3.connect(db_path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT document_id, artifact_sha256, schema_version, state,
                   composite_confidence, provenance_sha256, created_at
            FROM document_runs
            ORDER BY created_at ASC
            """
        ).fetchall()
    finally:
        conn.close()
    payload = [dict(row) for row in rows]
    output_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return output_path
