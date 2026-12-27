# Upgrade Guide: Zero-Cost Stack → Paid Enterprise APIs

Because every external dependency sits behind a typed `typing.Protocol` port in `src/docpipe/ports/`, upgrading any single bottleneck to a managed enterprise service leaves **zero domain or validation code modified**.

| Bottleneck / Trigger | Current `$0` Adapter | Paid Drop-In Target | Required Change |
| :--- | :--- | :--- | :--- |
| Complex tables/scans exceed `10%` HITL rate | `DoclingParser` (`adapters/parsers/docling_parser.py`) | **Reducto `r-1`** / **Google Document AI** / **Azure Document Intelligence** (`~$10 / 1k pages`) | Implement `DocumentParserPort.parse(artifact, options) -> ParsedDocument` and register it in `parsers` dict passed to `PipelineRunner`. |
| Free Tier RPD consistently exhausted | `BillingMode.FREE_TIER` (`gemini-helium`, `gemini-4-hydrogen`) | **Mode B (`$10/mo` AI Pro credits / `gemini-4-neon`)** or **Vertex AI ZDR** | Set `DOCPIPE_BILLING_MODE=ai_pro_credits`, `DOCPIPE_MAX_MONTHLY_USD=9.00`, link Cloud Billing (note: initial Prepay activation deposit may apply), and enable `tier_3_enabled=True`. |
| `>5` concurrent HITL reviewers hit SQLite write contention | `SqliteDocumentRepository` (`adapters/persistence/sqlite_repo.py`) | **PostgreSQL / Cloud SQL** (`~$25–$150+/mo`) | Implement `DocumentRepositoryPort` + `AuditLogPort` using `psycopg` with identical `idempotency_key` unique constraint and optimistic state `WHERE state = %s` clause. |
| Need SSO/RBAC or high-volume reviewer UI | `src/docpipe/hitl/app.py` (Streamlit) | **React / Retool / Label Studio Enterprise** | Point the new frontend at the existing FastAPI contract in `src/docpipe/api/app.py` (`/queue`, `/queue/claim`, `/queue/{id}/resolve`). |
| Multi-TB historical analytics / live BI | `duckdb_analytics.py` (Parquet/JSON) | **BigQuery / Snowflake / ClickHouse** | Sync exported Parquet files from `docpipe export -o runs.parquet` directly into the cloud warehouse. |
