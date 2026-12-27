"""Content-addressed SQLite LLM response cache supporting offline CI replay."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from docpipe.domain.errors import ExtractionError


class CacheMode(StrEnum):
    """Operating mode for the LLM response cache."""

    OFF = "OFF"
    READ_WRITE = "READ_WRITE"
    REPLAY_ONLY = "REPLAY_ONLY"


@dataclass(frozen=True)
class CachedResponse:
    """Cached raw model response and usage metadata."""

    raw_json: str
    finish_reason: str
    input_tokens: int
    output_tokens: int
    model_id: str


def build_cache_key(
    *,
    model_id: str,
    prompt_version: str,
    schema_hash: str,
    input_sha256: str,
    temperature: float = 0.0,
) -> str:
    """Compute deterministic SHA-256 cache key across all request parameters."""
    canonical = json.dumps(
        {
            "model_id": model_id,
            "prompt_version": prompt_version,
            "schema_hash": schema_hash,
            "input_sha256": input_sha256,
            "temperature": temperature,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class SqliteResponseCache:
    """Durable SQLite-backed cache enabling zero-cost deterministic CI replay."""

    def __init__(self, db_path: Path, *, mode: CacheMode = CacheMode.READ_WRITE) -> None:
        self._db_path = db_path
        self._mode = mode
        if self._mode != CacheMode.OFF:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            with self._connect() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS llm_response_cache (
                        cache_key TEXT PRIMARY KEY,
                        model_id TEXT NOT NULL,
                        raw_json TEXT NOT NULL,
                        finish_reason TEXT NOT NULL,
                        input_tokens INTEGER NOT NULL,
                        output_tokens INTEGER NOT NULL
                    )
                    """
                )

    @property
    def mode(self) -> CacheMode:
        return self._mode

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def get(self, cache_key: str) -> CachedResponse | None:
        """Fetch cached response or raise in ``REPLAY_ONLY`` mode on cache miss."""
        if self._mode == CacheMode.OFF:
            return None
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT raw_json, finish_reason, input_tokens, output_tokens, model_id
                FROM llm_response_cache
                WHERE cache_key = ?
                """,
                (cache_key,),
            ).fetchone()
        if row is None:
            if self._mode == CacheMode.REPLAY_ONLY:
                raise ExtractionError(
                    f"Cache miss in REPLAY_ONLY mode for key {cache_key[:12]}...",
                    context={"cache_key": cache_key},
                )
            return None
        return CachedResponse(
            raw_json=str(row[0]),
            finish_reason=str(row[1]),
            input_tokens=int(row[2]),
            output_tokens=int(row[3]),
            model_id=str(row[4]),
        )

    def put(self, cache_key: str, response: CachedResponse) -> None:
        """Persist a provider response when cache mode is ``READ_WRITE``."""
        if self._mode != CacheMode.READ_WRITE:
            return
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO llm_response_cache (
                    cache_key, model_id, raw_json, finish_reason, input_tokens, output_tokens
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    cache_key,
                    response.model_id,
                    response.raw_json,
                    response.finish_reason,
                    response.input_tokens,
                    response.output_tokens,
                ),
            )
