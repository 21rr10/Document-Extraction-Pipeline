"""Cloud Run ASGI entrypoint for the DocPipe HITL & Validation API.

Uses an in-memory store on minimal serverless base images that omit ``libsqlite3.so.0``
while reusing the exact ``docpipe.domain`` contracts and ``ValidationService`` rules.
For persistent SQLite WAL deployments, run via ``docker compose up --build``.
"""

from __future__ import annotations

import json
import sys
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_SRC = Path(__file__).resolve().parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from fastapi import FastAPI, File, Form, Header, HTTPException, Query, UploadFile  # noqa: E402
from fastapi.responses import HTMLResponse  # noqa: E402
from pydantic import ValidationError  # noqa: E402

from docpipe.adapters.parsers.pypdfium_fast import PyPdfiumFastParser  # noqa: E402
from docpipe.adapters.storage.local_fs import LocalFsArtifactStore  # noqa: E402
from docpipe.domain.models import (  # noqa: E402
    ModelTier,
    ParseOptions,
    ReviewDecision,
    ReviewItem,
)
from docpipe.domain.provenance import (  # noqa: E402
    compute_ir_sha256,
    compute_provenance_sha256,
    compute_validation_sha256,
    sha256_text,
)
from docpipe.domain.schemas.financial_statement_v1 import FinancialStatementV1  # noqa: E402
from docpipe.domain.schemas.invoice_v1 import InvoiceDocumentV1  # noqa: E402
from docpipe.domain.states import DocumentState  # noqa: E402
from docpipe.services.confidence import ConfidenceScorer  # noqa: E402
from docpipe.services.extraction import ExtractionMode, ExtractionService  # noqa: E402
from docpipe.services.grounding import GroundingService  # noqa: E402
from docpipe.services.ingestion import IngestionService  # noqa: E402
from docpipe.services.preflight import PreFlightService  # noqa: E402
from docpipe.services.triage import TriageRouter  # noqa: E402
from docpipe.services.validation import ValidationService  # noqa: E402

_MIN_OVERRIDE_LEN = 15
_SCHEMA_MAP = {
    "invoice_v1": InvoiceDocumentV1,
    "financial_statement_v1": FinancialStatementV1,
}


class _InMemoryReviewState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._validator = ValidationService()
        self.items: dict[str, dict[str, Any]] = {}
        self.audit: list[dict[str, Any]] = []
        self._seed()

    def _seed(self) -> None:
        inv_json = json.dumps(
            {
                "schema_version": "invoice_v1",
                "document_kind": "INVOICE",
                "document_number": "INV-DEMO-001",
                "vendor_name": "Northwind Logistics Ltd",
                "issue_date": "2026-12-01",
                "currency": "USD",
                "line_items": [],
                "subtotal": {"amount": "1000.00", "currency": "USD"},
                "tax_total": {"amount": "100.00", "currency": "USD"},
                "grand_total": {"amount": "1105.00", "currency": "USD"},
            }
        )
        stmt_json = json.dumps(
            {
                "schema_version": "financial_statement_v1",
                "statement_type": "BALANCE_SHEET",
                "entity_name": "Contoso Holdings Group",
                "period_end": "2026-09-30",
                "currency": "USD",
                "scale_unit": "THOUSANDS",
                "line_items": [],
                "total_assets": {"amount": "1001", "currency": "USD"},
                "total_liabilities": {"amount": "400", "currency": "USD"},
                "total_equity": {"amount": "600", "currency": "USD"},
                "page_count": 3,
            }
        )
        self.items["rev-demo-001"] = {
            "item": ReviewItem(
                review_id="rev-demo-001",
                document_id="demo-inv-001",
                priority=10,
                reason_codes=("VALIDATION_BLOCKER", "INV_GRAND_TOTAL_MATCH"),
            ),
            "status": "PENDING",
            "schema_version": "invoice_v1",
            "result_json": inv_json,
        }
        self.items["rev-demo-002"] = {
            "item": ReviewItem(
                review_id="rev-demo-002",
                document_id="demo-stmt-002",
                priority=30,
                reason_codes=("VALIDATION_WARNING", "STMT_BALANCE_SHEET_EQUATION"),
            ),
            "status": "PENDING",
            "schema_version": "financial_statement_v1",
            "result_json": stmt_json,
        }

    def list_queue(self, status: str | None) -> list[dict[str, object]]:
        with self._lock:
            records = sorted(
                self.items.values(),
                key=lambda r: r["item"].priority,
            )
            if status is not None:
                records = [r for r in records if r["status"] == status]
            return [
                {
                    **r["item"].model_dump(mode="json"),
                    "status": r["status"],
                    "schema_version": r["schema_version"],
                }
                for r in records
            ]

    def claim_next(self, reviewer_id: str) -> dict[str, object] | None:
        with self._lock:
            pending = sorted(
                (r for r in self.items.values() if r["status"] == "PENDING"),
                key=lambda r: r["item"].priority,
            )
            if not pending:
                return None
            rec = pending[0]
            updated = rec["item"].model_copy(
                update={"claimed_by": reviewer_id, "claimed_at": datetime.now(UTC)}
            )
            rec["item"] = updated
            rec["status"] = "IN_REVIEW"
            self.audit.append(
                {
                    "event_id": f"evt_{uuid.uuid4().hex[:12]}",
                    "review_id": updated.review_id,
                    "actor": reviewer_id,
                    "action": "hitl_claimed",
                }
            )
            return {**updated.model_dump(mode="json"), "status": rec["status"]}

    def resolve(self, review_id: str, payload: dict[str, Any]) -> dict[str, object]:
        try:
            decision = ReviewDecision.model_validate({**payload, "review_id": review_id})
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        with self._lock:
            rec = self.items.get(review_id)
            if rec is None:
                raise HTTPException(status_code=404, detail=f"Review item not found: {review_id}")
            if rec["status"] == "RESOLVED":
                raise HTTPException(status_code=409, detail="Review item already resolved")
            if (
                rec["item"].claimed_by is not None
                and rec["item"].claimed_by != decision.reviewer_id
            ):
                raise HTTPException(
                    status_code=409,
                    detail=f"Review item claimed by {rec['item'].claimed_by}",
                )

            final_json = (
                decision.corrected_json
                if decision.corrected_json is not None
                else rec["result_json"]
            )
            if decision.resolution in {"APPROVED", "CORRECTED_AND_APPROVED"}:
                schema_cls = _SCHEMA_MAP[rec["schema_version"]]
                try:
                    parsed = schema_cls.model_validate_json(final_json)
                except ValidationError as exc:
                    raise HTTPException(status_code=422, detail=str(exc)) from exc
                report = self._validator.validate(parsed)
                if report.has_blockers and len((decision.override_reason or "").strip()) < (
                    _MIN_OVERRIDE_LEN
                ):
                    raise HTTPException(
                        status_code=422,
                        detail="BLOCKER validation issues remain. Fix errors or supply "
                        f"override_reason >= {_MIN_OVERRIDE_LEN} chars.",
                    )

            rec["result_json"] = final_json
            rec["status"] = "RESOLVED"
            self.audit.append(
                {
                    "event_id": f"evt_{uuid.uuid4().hex[:12]}",
                    "review_id": review_id,
                    "actor": decision.reviewer_id,
                    "action": f"hitl_{decision.resolution.lower()}",
                }
            )
            return {"status": "resolved", "review_id": review_id}


_state = _InMemoryReviewState()
_cas_store = LocalFsArtifactStore(Path("/tmp/docpipe_cas"))  # noqa: S108
_ingestion = IngestionService(_cas_store)
_preflight = PreFlightService()
_triage = TriageRouter()
_fast_parser = PyPdfiumFastParser(_cas_store)
app = FastAPI(title="DocPipe Enterprise Extraction & HITL API", version="1.0.0")


_DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>DocPipe — Enterprise AI Document Extraction Workbench</title>
  <style>
    :root {
      --bg: #0b1020; --card: #121a2e; --border: #23304f;
      --text: #e6edf7; --muted: #93a4c3; --accent: #4f8cff;
      --ok: #22c55e; --warn: #f59e0b; --err: #ef4444;
    }
    * { box-sizing: border-box; }
    body { margin: 0; font-family: Inter, system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); }
    header { padding: 18px 28px; border-bottom: 1px solid var(--border); display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; }
    header h1 { margin: 0; font-size: 1.25rem; }
    .badge { background: rgba(79,140,255,.15); color: #8ab4ff; border: 1px solid rgba(79,140,255,.35); padding: 4px 10px; border-radius: 999px; font-size: 0.78rem; }
    .container { max-width: 1180px; margin: 24px auto; padding: 0 20px; display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }
    @media (max-width: 900px) { .container { grid-template-columns: 1fr; } }
    .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 18px; }
    .card h2 { margin: 0 0 12px; font-size: 1.05rem; }
    .muted { color: var(--muted); font-size: 0.88rem; }
    .row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin-bottom: 12px; }
    button { background: var(--accent); color: #fff; border: 0; padding: 8px 14px; border-radius: 8px; cursor: pointer; font-weight: 600; font-size: 0.85rem; }
    button.secondary { background: #1e2944; border: 1px solid var(--border); }
    button.ok { background: #16a34a; }
    button.warn { background: #d97706; }
    button.err { background: #dc2626; }
    input, textarea, select { width: 100%; background: #0b1224; color: var(--text); border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; font-family: ui-monospace, SFMono-Regular, monospace; font-size: 0.82rem; }
    textarea { min-height: 170px; resize: vertical; }
    .item { border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; margin-bottom: 10px; background: #0e1629; }
    .pill { display: inline-block; padding: 2px 8px; border-radius: 6px; font-size: 0.72rem; font-weight: 600; margin-right: 6px; }
    .pill.PENDING { background: rgba(245,158,11,.15); color: var(--warn); }
    .pill.IN_REVIEW { background: rgba(79,140,255,.15); color: #8ab4ff; }
    .pill.RESOLVED { background: rgba(34,197,94,.15); color: var(--ok); }
    .pill.BLOCKER { background: rgba(239,68,68,.15); color: var(--err); }
    .pill.WARNING { background: rgba(245,158,11,.15); color: var(--warn); }
    pre { background: #090f1d; border: 1px solid var(--border); border-radius: 8px; padding: 10px; overflow-x: auto; font-size: 0.78rem; margin: 8px 0 0; }
    a { color: #8ab4ff; text-decoration: none; }
    .full { grid-column: 1 / -1; }
  </style>
</head>
<body>
  <header>
    <div>
      <h1>DocPipe — Enterprise AI Document Extraction Workbench</h1>
      <div class="muted">Hexagonal Architecture · Strict Decimal Verification · HITL Review</div>
    </div>
    <div class="row" style="margin:0">
      <span class="badge">v1.0.0 · Cloud Run Starter Tier</span>
      <a class="badge" href="/docs" target="_blank">OpenAPI /docs</a>
    </div>
  </header>

  <main class="container">
    <section class="card full">
      <h2>Upload &amp; Parse Document (PDF, PNG, JPG, TIFF, DOCX, PPTX)</h2>
      <div class="row">
        <input id="fileInput" type="file" accept=".pdf,.png,.jpg,.jpeg,.tiff,.tif,.docx,.pptx" style="max-width:380px" />
        <button onclick="uploadDoc()">Upload &amp; Parse</button>
      </div>
      <div class="muted">Runs magic-byte quarantine, SHA-256 CAS deduplication, pre-flight profiling, triage routing, and fast PDF text/bbox extraction.</div>
      <pre id="uploadOut" style="display:none;"></pre>
    </section>

    <section class="card">
      <h2>1. Human-in-the-Loop (HITL) Review Queue</h2>
      <div class="row">
        <input id="reviewerId" value="reviewer-1" style="max-width:170px" placeholder="Reviewer ID" />
        <button onclick="claimNext()">Claim Top Priority</button>
        <button class="secondary" onclick="loadQueue()">Refresh</button>
      </div>
      <div id="queueList" class="muted">Loading queue...</div>
      <div id="claimBox" style="display:none; margin-top:12px;">
        <div class="muted" id="claimLabel"></div>
        <label class="muted" style="display:block;margin:8px 0 4px;">Corrected JSON (optional — fix <code>grand_total</code> to <code>1100.00</code> to pass):</label>
        <textarea id="correctedJson"></textarea>
        <div class="row" style="margin-top:10px;">
          <button class="ok" onclick="resolveClaim('CORRECTED_AND_APPROVED')">Approve / Save Fix</button>
          <button class="err" onclick="resolveClaim('REJECTED_UNREADABLE')">Reject Unreadable</button>
        </div>
        <pre id="resolveOut" style="display:none;"></pre>
      </div>
    </section>

    <section class="card">
      <h2>2. Deterministic Decimal Validator</h2>
      <div class="row">
        <button class="secondary" onclick="loadSample('valid')">Valid Invoice</button>
        <button class="secondary" onclick="loadSample('penny')">Penny Off (WARNING)</button>
        <button class="secondary" onclick="loadSample('broken')">Math Error (BLOCKER)</button>
        <button onclick="runValidate()">Validate JSON</button>
      </div>
      <textarea id="valInput"></textarea>
      <pre id="valOutput">Click "Validate JSON" to run pure Decimal rules.</pre>
    </section>

    <section class="card full">
      <h2>3. Immutable Audit Trail</h2>
      <div class="row">
        <button class="secondary" onclick="loadAudit()">Refresh Audit Log</button>
      </div>
      <pre id="auditOut">Loading...</pre>
    </section>
  </main>

  <script>
    let activeReviewId = null;

    const SAMPLES = {
      valid: {
        schema_version: "invoice_v1", document_kind: "INVOICE", document_number: "INV-1001",
        vendor_name: "Northwind Logistics Ltd", issue_date: "2026-12-01", currency: "USD",
        line_items: [], subtotal: { amount: "1000.00", currency: "USD" },
        tax_total: { amount: "100.00", currency: "USD" }, grand_total: { amount: "1100.00", currency: "USD" }
      },
      penny: {
        schema_version: "invoice_v1", document_kind: "INVOICE", document_number: "INV-1002",
        vendor_name: "Northwind Logistics Ltd", issue_date: "2026-12-01", currency: "USD",
        line_items: [], subtotal: { amount: "1000.00", currency: "USD" },
        tax_total: { amount: "100.00", currency: "USD" }, grand_total: { amount: "1100.01", currency: "USD" }
      },
      broken: {
        schema_version: "invoice_v1", document_kind: "INVOICE", document_number: "INV-1003",
        vendor_name: "Northwind Logistics Ltd", issue_date: "2026-12-01", currency: "USD",
        line_items: [], subtotal: { amount: "1000.00", currency: "USD" },
        tax_total: { amount: "100.00", currency: "USD" }, grand_total: { amount: "1150.00", currency: "USD" }
      }
    };

    function loadSample(key) {
      document.getElementById("valInput").value = JSON.stringify(SAMPLES[key], null, 2);
    }

    async function runValidate() {
      const out = document.getElementById("valOutput");
      try {
        const body = JSON.parse(document.getElementById("valInput").value);
        const res = await fetch("/validate/invoice", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
        });
        out.textContent = JSON.stringify(await res.json(), null, 2);
      } catch (e) {
        out.textContent = "Error: " + e.message;
      }
    }

    async function loadQueue() {
      const res = await fetch("/queue");
      const items = await res.json();
      const el = document.getElementById("queueList");
      if (!items.length) { el.innerHTML = "Queue is empty."; return; }
      el.innerHTML = items.map(it => `
        <div class="item">
          <div>
            <span class="pill ${it.status}">${it.status}</span>
            <strong>${it.review_id}</strong> · doc: <code>${it.document_id}</code> · priority: ${it.priority}
          </div>
          <div class="muted" style="margin-top:4px;">Reasons: ${(it.reason_codes || []).join(", ")}</div>
        </div>
      `).join("");
    }

    async function claimNext() {
      const reviewer = document.getElementById("reviewerId").value || "reviewer-1";
      const res = await fetch("/queue/claim?reviewer_id=" + encodeURIComponent(reviewer), { method: "POST" });
      const data = await res.json();
      if (!res.ok) { alert(data.detail || "No pending items"); return; }
      activeReviewId = data.review_id;
      document.getElementById("claimBox").style.display = "block";
      document.getElementById("claimLabel").textContent = "Claimed: " + activeReviewId + " (" + data.document_id + ")";
      document.getElementById("correctedJson").value = JSON.stringify(SAMPLES.valid, null, 2);
      loadQueue();
      loadAudit();
    }

    async function resolveClaim(resolution) {
      if (!activeReviewId) return;
      const reviewer = document.getElementById("reviewerId").value || "reviewer-1";
      const payload = {
        reviewer_id: reviewer,
        resolution,
        corrected_json: resolution === "CORRECTED_AND_APPROVED" ? document.getElementById("correctedJson").value : null
      };
      const res = await fetch("/queue/" + encodeURIComponent(activeReviewId) + "/resolve", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload)
      });
      const out = document.getElementById("resolveOut");
      out.style.display = "block";
      out.textContent = JSON.stringify(await res.json(), null, 2);
      loadQueue();
      loadAudit();
    }

    async function loadAudit() {
      const res = await fetch("/audit");
      document.getElementById("auditOut").textContent = JSON.stringify(await res.json(), null, 2);
    }

    async function uploadDoc() {
      const input = document.getElementById("fileInput");
      const out = document.getElementById("uploadOut");
      if (!input.files || !input.files.length) {
        alert("Please select a PDF or document file first.");
        return;
      }
      out.style.display = "block";
      out.textContent = "Running pipeline...";
      const form = new FormData();
      form.append("file", input.files[0]);
      form.append("schema_name", document.getElementById("schemaSelect").value);
      form.append("model_tier", document.getElementById("tierSelect").value);
      const headers = {};
      const key = (document.getElementById("geminiKey").value || "").trim();
      if (key) headers["X-Gemini-Api-Key"] = key;
      try {
        const res = await fetch("/extract", { method: "POST", body: form, headers });
        const data = await res.json();
        out.textContent = JSON.stringify(data, null, 2);
        if (window._saveRunToFirestore) {
          await window._saveRunToFirestore(data);
        }
        loadAudit();
      } catch (e) {
        out.textContent = "Error: " + e.message;
      }
    }

    loadSample("broken");
    loadQueue();
    loadAudit();
  </script>
  <script type="module">
    import { initializeApp } from "https://www.gstatic.com/firebasejs/11.0.2/firebase-app.js";
    import { getAuth, GoogleAuthProvider, signInWithPopup, signOut, onAuthStateChanged } from "https://www.gstatic.com/firebasejs/11.0.2/firebase-auth.js";
    import { getFirestore, doc, setDoc } from "https://www.gstatic.com/firebasejs/11.0.2/firebase-firestore.js";

    let auth = null;
    let db = null;
    let currentUser = null;

    async function initFirebase() {
      try {
        const res = await fetch("/firebase-config");
        const cfg = await res.json();
        if (!cfg || !cfg.apiKey) return;
        const fbApp = initializeApp(cfg);
        auth = getAuth(fbApp);
        db = cfg.firestoreDatabaseId ? getFirestore(fbApp, cfg.firestoreDatabaseId) : getFirestore(fbApp);
        onAuthStateChanged(auth, (user) => {
          currentUser = user;
          const btn = document.getElementById("authBtn");
          btn.textContent = user ? ("Signed in: " + (user.email || "Google")) : "Sign in with Google";
        });
      } catch (_) {}
    }

    window.toggleAuth = async function() {
      if (!auth) { alert("Firebase Auth is initializing..."); return; }
      if (currentUser) {
        await signOut(auth);
      } else {
        await signInWithPopup(auth, new GoogleAuthProvider());
      }
    };

    window._saveRunToFirestore = async function(runData) {
      if (!db || !currentUser || !runData || !runData.sha256) return;
      const docId = "run_" + runData.sha256.slice(0, 16) + "_" + Date.now();
      await setDoc(doc(db, "document_runs", docId), {
        documentId: docId,
        ownerUid: currentUser.uid,
        sha256: runData.sha256,
        filename: runData.filename || "unknown",
        status: runData.status || "RECEIVED",
        compositeConfidence: runData.composite_confidence ?? null,
        provenanceSha256: runData.provenance_sha256 ?? null,
        createdAt: new Date().toISOString()
      });
    };

    initFirebase();
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return _DASHBOARD_HTML


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
def readyz() -> dict[str, str]:
    return {"status": "ready", "storage": "in_memory_demo"}


def _load_firebase_config() -> dict[str, object]:
    cfg_path = Path(__file__).resolve().parent / "firebase-applet-config.json"
    if cfg_path.is_file():
        return dict(json.loads(cfg_path.read_text(encoding="utf-8")))
    return {}


@app.get("/firebase-config")
def firebase_config() -> dict[str, object]:
    return _load_firebase_config()


@app.post("/extract")
async def extract_document(
    file: UploadFile = File(...),
    schema_name: str = Form(default="invoice_v1"),
    model_tier: str = Form(default="TIER_1"),
    x_gemini_api_key: str | None = Header(default=None),
) -> dict[str, object]:
    raw_bytes = await file.read()
    filename = file.filename or "uploaded_document"
    intake = _ingestion.ingest_bytes(raw_bytes, filename)

    if intake.state == DocumentState.QUARANTINED or intake.artifact is None:
        return {
            "status": intake.state.value,
            "sha256": intake.sha256,
            "filename": intake.original_filename,
            "reason_code": intake.reason_code,
        }

    profile = _preflight.profile_bytes(raw_bytes, intake.artifact.mime_type)
    plan = _triage.route(profile)

    if intake.artifact.mime_type != "application/pdf":
        return {
            "status": "PARSED_METADATA_ONLY",
            "sha256": intake.sha256,
            "filename": intake.original_filename,
            "document_class": profile.document_class.value,
            "routing_plan": {
                "parser": plan.parser.value,
                "model_tier": plan.model_tier.value,
            },
        }

    parsed = _fast_parser.parse(intake.artifact, ParseOptions())
    api_key = (x_gemini_api_key or "").strip()
    if not api_key:
        return {
            "status": "PARSED_ONLY",
            "note": "Provide X-Gemini-Api-Key in the UI to run Gemini structured extraction.",
            "sha256": intake.sha256,
            "filename": intake.original_filename,
            "document_class": profile.document_class.value,
            "page_count": parsed.page_count,
            "text_blocks_count": len(parsed.text_blocks),
            "markdown_preview": parsed.markdown[:2500],
        }

    schema_cls = _SCHEMA_MAP.get(schema_name, InvoiceDocumentV1)
    tier = ModelTier(model_tier) if model_tier in {"TIER_1", "TIER_2"} else ModelTier.TIER_1
    model_id = "gemini-helium" if tier == ModelTier.TIER_1 else "gemini-4-hydrogen"

    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    resp = client.models.generate_content(
        model=model_id,
        contents=f"Extract strictly matching {schema_name}:\n\n{parsed.markdown[:120000]}",
        config=types.GenerateContentConfig(
            system_instruction=(
                "You are a precision financial document extraction engine. "
                "Extract strictly according to the provided JSON schema."
            ),
            response_mime_type="application/json",
            response_json_schema=schema_cls.model_json_schema(),
            temperature=0.0,
        ),
    )
    extracted = schema_cls.model_validate_json(resp.text or "{}")
    val_report = ValidationService().validate(extracted)
    field_meta = GroundingService().ground(extracted, parsed)
    conf_report = ConfidenceScorer().score(
        validation_report=val_report,
        field_metadata=field_meta,
        attempt_count=1,
    )
    result_json = extracted.model_dump_json()
    prov_sha = compute_provenance_sha256(
        raw_artifact_sha256=intake.sha256,
        ir_sha256=compute_ir_sha256(parsed),
        prompt_sha256=sha256_text(schema_name),
        model_id=model_id,
        output_json_sha256=sha256_text(result_json),
        validation_sha256=compute_validation_sha256(val_report.issues),
    )

    return {
        "status": conf_report.recommended_state.value,
        "sha256": intake.sha256,
        "filename": intake.original_filename,
        "schema_version": schema_name,
        "model_tier": tier.value,
        "composite_confidence": conf_report.composite_confidence,
        "critical_grounding_ratio": conf_report.critical_grounding_ratio,
        "gate_reasons": list(conf_report.gate_reasons),
        "provenance_sha256": prov_sha,
        "validation_issues": [i.model_dump(mode="json") for i in val_report.issues],
        "extracted_data": json.loads(result_json),
    }


@app.post("/upload")
async def upload_and_parse(file: UploadFile = File(...)) -> dict[str, object]:
    raw_bytes = await file.read()
    filename = file.filename or "uploaded_document"
    intake = _ingestion.ingest_bytes(raw_bytes, filename)

    if intake.state == DocumentState.QUARANTINED or intake.artifact is None:
        _state.audit.append(
            {
                "event_id": f"evt_{uuid.uuid4().hex[:12]}",
                "filename": intake.original_filename,
                "action": "quarantined",
                "reason_code": intake.reason_code,
            }
        )
        return {
            "status": intake.state.value,
            "sha256": intake.sha256,
            "filename": intake.original_filename,
            "reason_code": intake.reason_code,
            "warnings": list(intake.warnings),
        }

    profile = _preflight.profile_bytes(raw_bytes, intake.artifact.mime_type)
    plan = _triage.route(profile)

    parsed_summary: dict[str, object] = {}
    if intake.artifact.mime_type == "application/pdf":
        parsed = _fast_parser.parse(intake.artifact, ParseOptions())
        parsed_summary = {
            "parser": parsed.parser_name,
            "page_count": parsed.page_count,
            "text_blocks_count": len(parsed.text_blocks),
            "markdown_preview": parsed.markdown[:3000],
        }

    _state.audit.append(
        {
            "event_id": f"evt_{uuid.uuid4().hex[:12]}",
            "filename": intake.original_filename,
            "sha256": intake.sha256[:12],
            "action": "uploaded_and_parsed",
            "document_class": profile.document_class.value,
            "routed_parser": plan.parser.value,
        }
    )

    return {
        "status": intake.state.value,
        "sha256": intake.sha256,
        "filename": intake.original_filename,
        "mime_type": intake.artifact.mime_type,
        "size_bytes": intake.artifact.size_bytes,
        "document_class": profile.document_class.value,
        "routing_plan": {
            "parser": plan.parser.value,
            "model_tier": plan.model_tier.value,
            "chunking": plan.chunking.value,
            "enable_deskew": plan.enable_deskew,
            "reason_codes": list(plan.reason_codes),
        },
        "parsed": parsed_summary,
    }


@app.get("/queue")
def list_queue(status: str | None = Query(default=None)) -> list[dict[str, object]]:
    return _state.list_queue(status=status)


@app.post("/queue/claim")
def claim_next(reviewer_id: str) -> dict[str, object]:
    item = _state.claim_next(reviewer_id)
    if item is None:
        raise HTTPException(status_code=404, detail="No pending review items")
    return item


@app.post("/queue/{review_id}/resolve")
def resolve_item(review_id: str, payload: dict[str, Any]) -> dict[str, object]:
    return _state.resolve(review_id, payload)


@app.get("/audit")
def list_audit() -> list[dict[str, Any]]:
    return list(_state.audit)


@app.post("/validate/invoice")
def validate_invoice_endpoint(payload: dict[str, Any]) -> dict[str, object]:
    try:
        inv = InvoiceDocumentV1.model_validate(payload)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=json.loads(exc.json())) from exc
    report = ValidationService().validate(inv)
    return {
        "policy_name": report.policy_name,
        "is_clean": report.is_clean,
        "has_blockers": report.has_blockers,
        "issue_signature": report.issue_signature,
        "issues": [i.model_dump(mode="json") for i in report.issues],
    }


@app.post("/validate/statement")
def validate_statement_endpoint(payload: dict[str, Any]) -> dict[str, object]:
    try:
        stmt = FinancialStatementV1.model_validate(payload)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=json.loads(exc.json())) from exc
    report = ValidationService().validate(stmt)
    return {
        "policy_name": report.policy_name,
        "is_clean": report.is_clean,
        "has_blockers": report.has_blockers,
        "issue_signature": report.issue_signature,
        "issues": [i.model_dump(mode="json") for i in report.issues],
    }
