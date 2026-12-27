-- Initial schema for DocPipe operational persistence and append-only audit ledger.

CREATE TABLE IF NOT EXISTS document_runs (
    document_id TEXT PRIMARY KEY,
    artifact_sha256 TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    schema_version TEXT NOT NULL,
    state TEXT NOT NULL,
    composite_confidence REAL,
    provenance_sha256 TEXT,
    result_json TEXT,
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_document_runs_state ON document_runs (state);
CREATE INDEX IF NOT EXISTS idx_document_runs_sha256 ON document_runs (artifact_sha256);

CREATE TABLE IF NOT EXISTS extraction_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id TEXT NOT NULL REFERENCES document_runs (document_id) ON DELETE CASCADE,
    attempt_number INTEGER NOT NULL,
    model_tier TEXT NOT NULL,
    model_id TEXT NOT NULL,
    prompt_sha256 TEXT NOT NULL,
    finish_reason TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    latency_ms INTEGER NOT NULL,
    estimated_cost_usd TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS validation_issues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id TEXT NOT NULL REFERENCES document_runs (document_id) ON DELETE CASCADE,
    rule_id TEXT NOT NULL,
    severity TEXT NOT NULL,
    field_path TEXT NOT NULL,
    message TEXT NOT NULL,
    expected TEXT,
    actual TEXT,
    delta TEXT
);

CREATE TABLE IF NOT EXISTS evidence_spans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id TEXT NOT NULL REFERENCES document_runs (document_id) ON DELETE CASCADE,
    field_path TEXT NOT NULL,
    grounding_status TEXT NOT NULL,
    confidence REAL NOT NULL,
    page_number INTEGER,
    bbox_json TEXT,
    matched_text TEXT,
    match_method TEXT,
    match_score REAL
);

CREATE TABLE IF NOT EXISTS hitl_queue (
    review_id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES document_runs (document_id) ON DELETE CASCADE,
    priority INTEGER NOT NULL DEFAULT 100,
    reason_codes_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'PENDING',
    claimed_by TEXT,
    claimed_at TEXT,
    resolution TEXT,
    corrected_json TEXT,
    override_reason TEXT,
    export_to_golden INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    resolved_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_hitl_queue_status_priority ON hitl_queue (status, priority, created_at);

CREATE TABLE IF NOT EXISTS audit_events (
    event_id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    previous_state TEXT,
    new_state TEXT,
    details_json TEXT NOT NULL DEFAULT '{}',
    occurred_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_events_document ON audit_events (document_id, occurred_at);

-- Enforce append-only immutability on audit_events at the database level.
CREATE TRIGGER IF NOT EXISTS trg_audit_events_no_update
BEFORE UPDATE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit_events is append-only; UPDATE is forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_audit_events_no_delete
BEFORE DELETE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit_events is append-only; DELETE is forbidden');
END;
