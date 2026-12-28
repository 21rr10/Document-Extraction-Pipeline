"""Decoupled FastAPI service layer exposing HITL queue and health endpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from docpipe.adapters.persistence.sqlite_repo import verify_database_integrity
from docpipe.domain.errors import DomainValidationError, StateConflictError
from docpipe.domain.models import ReviewDecision
from docpipe.services.review_service import ReviewService


def create_app(db_path: Path | None = None) -> Any:
    """Build and return a configured FastAPI application.

    Requires optional dependency extra ``api`` (``uv sync --extra api``).
    Binds to ``127.0.0.1`` by default when launched via uvicorn.
    """
    try:
        from fastapi import FastAPI, HTTPException, Query
    except ImportError as exc:
        raise RuntimeError("FastAPI is not installed. Install with `uv sync --extra api`.") from exc

    resolved_db = db_path or Path("data/docpipe.db")
    review_service = ReviewService(resolved_db)
    api = FastAPI(title="DocPipe HITL API", version="0.1.0")

    def index() -> dict[str, object]:
        return {
            "service": "DocPipe Enterprise AI Document Extraction API",
            "version": "1.0.0",
            "status": "running",
            "endpoints": {
                "docs": "/docs",
                "healthz": "/healthz",
                "readyz": "/readyz",
                "queue": "/queue",
                "claim": "POST /queue/claim?reviewer_id=<id>",
                "resolve": "POST /queue/{review_id}/resolve",
            },
        }

    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    def readyz() -> dict[str, object]:
        db_ok = resolved_db.is_file() and verify_database_integrity(resolved_db)
        if not db_ok:
            raise HTTPException(status_code=503, detail="Database not ready")
        return {"status": "ready", "database": "ok"}

    def list_queue(
        status: str | None = Query(default=None),
    ) -> list[dict[str, object]]:
        items = review_service.list_queue(status=status)
        return [item.model_dump(mode="json") for item in items]

    def claim_next(reviewer_id: str) -> dict[str, object]:
        item = review_service.claim_next(reviewer_id)
        if item is None:
            raise HTTPException(status_code=404, detail="No pending review items")
        return item.model_dump(mode="json")

    def resolve_item(review_id: str, payload: dict[str, Any]) -> dict[str, str]:
        try:
            decision = ReviewDecision.model_validate({**payload, "review_id": review_id})
            review_service.resolve(decision)
        except StateConflictError as exc:
            raise HTTPException(status_code=409, detail=exc.message) from exc
        except DomainValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.message) from exc
        return {"status": "resolved", "review_id": review_id}

    api.add_api_route("/", index, methods=["GET"])
    api.add_api_route("/healthz", healthz, methods=["GET"])
    api.add_api_route("/readyz", readyz, methods=["GET"])
    api.add_api_route("/queue", list_queue, methods=["GET"])
    api.add_api_route("/queue/claim", claim_next, methods=["POST"])
    api.add_api_route("/queue/{review_id}/resolve", resolve_item, methods=["POST"])

    return api
