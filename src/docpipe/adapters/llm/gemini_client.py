"""Hardened Gemini API structured extractor adapter implementing StructuredExtractorPort."""

from __future__ import annotations

import hashlib
import json
import os
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from docpipe.adapters.llm.budget_guard import BudgetGuard
from docpipe.adapters.llm.circuit_breaker import CircuitBreaker
from docpipe.adapters.llm.prompt_registry import PromptRegistry
from docpipe.adapters.llm.rate_limiter import RateLimiter
from docpipe.adapters.llm.response_cache import (
    CachedResponse,
    SqliteResponseCache,
    build_cache_key,
)
from docpipe.domain.errors import ExtractionError, SchemaValidationError
from docpipe.domain.models import ExtractionAttempt, ExtractionInput, ModelTier

SchemaT = TypeVar("SchemaT", bound=BaseModel)

DEFAULT_MODEL_MAP: dict[ModelTier, str] = {
    ModelTier.TIER_1: "gemini-helium",
    ModelTier.TIER_2: "gemini-4-hydrogen",
    ModelTier.TIER_3: "gemini-4-neon",
}

_TRANSIENT_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
_NON_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({400, 401, 403})


@dataclass(frozen=True)
class ProviderCallRequest:
    """Normalized request passed to the provider transport callable."""

    model_id: str
    system_instruction: str
    prompt_text: str
    response_schema_json: str
    page_image_uris: tuple[str, ...]
    temperature: float


class ProviderCallError(Exception):
    """Transport-layer error carrying optional HTTP status code."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


ProviderTransportFn = Callable[[ProviderCallRequest], CachedResponse]


def _default_gemini_transport(request: ProviderCallRequest) -> CachedResponse:
    """Invoke the optional ``google-genai`` SDK lazily using ``GEMINI_API_KEY``."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise ExtractionError(
            "GEMINI_API_KEY environment variable is not set.",
            context={"env_var": "GEMINI_API_KEY"},
        )
    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        raise ExtractionError(
            "google-genai is not installed. Install with `uv sync --extra llm`.",
            context={"missing_package": "google-genai"},
        ) from exc

    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=request.model_id,
        contents=request.prompt_text,
        config=types.GenerateContentConfig(
            system_instruction=request.system_instruction,
            response_mime_type="application/json",
            response_json_schema=json.loads(request.response_schema_json),
            temperature=request.temperature,
        ),
    )
    text = response.text or ""
    usage = getattr(response, "usage_metadata", None)
    in_tok = int(getattr(usage, "prompt_token_count", 0) or 0)
    out_tok = int(getattr(usage, "candidates_token_count", 0) or 0)
    finish = "STOP"
    candidates = getattr(response, "candidates", None) or []
    if candidates:
        finish = str(getattr(candidates[0], "finish_reason", "STOP"))
    return CachedResponse(
        raw_json=text,
        finish_reason=finish,
        input_tokens=in_tok,
        output_tokens=out_tok,
        model_id=request.model_id,
    )


def _estimate_tokens(text: str) -> int:
    """Conservative heuristic (~4 chars/token) for pre-flight rate/budget checks."""
    return max(1, len(text) // 4 + 64)


class GeminiStructuredExtractor:
    """Production-hardened Gemini adapter with retries, cache, limiter, and budget guard."""

    def __init__(
        self,
        *,
        model_map: dict[ModelTier, str] | None = None,
        rate_limiter: RateLimiter | None = None,
        budget_guard: BudgetGuard | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        cache: SqliteResponseCache | None = None,
        prompt_registry: PromptRegistry | None = None,
        transport_fn: ProviderTransportFn | None = None,
        max_retries: int = 3,
        base_backoff_seconds: float = 0.5,
        max_backoff_seconds: float = 16.0,
        temperature: float = 0.0,
        sleep_fn: Callable[[float], None] | None = None,
        jitter_fn: Callable[[float, float], float] | None = None,
    ) -> None:
        self._model_map = model_map or dict(DEFAULT_MODEL_MAP)
        self._rate_limiter = rate_limiter or RateLimiter()
        self._budget_guard = budget_guard or BudgetGuard()
        self._circuit_breaker = circuit_breaker or CircuitBreaker()
        self._cache = cache
        self._prompt_registry = prompt_registry or PromptRegistry()
        self._transport = transport_fn or _default_gemini_transport
        self._max_retries = max_retries
        self._base_backoff = base_backoff_seconds
        self._max_backoff = max_backoff_seconds
        self._temperature = temperature
        self._sleep = sleep_fn or time.sleep
        self._jitter = jitter_fn or random.uniform

    def _call_with_retry(
        self, request: ProviderCallRequest, tier: ModelTier, est_tok: int
    ) -> CachedResponse:
        last_exc: Exception | None = None
        for retry_idx in range(self._max_retries + 1):
            self._circuit_breaker.before_call()
            self._rate_limiter.acquire(tier, estimated_tokens=est_tok)
            try:
                response = self._transport(request)
                self._circuit_breaker.record_success()
                return response
            except ProviderCallError as exc:
                last_exc = exc
                status = exc.status_code
                if status in _NON_RETRYABLE_STATUS_CODES:
                    raise ExtractionError(
                        f"Non-retryable provider error ({status}): {exc}",
                        context={"model_id": request.model_id, "status_code": str(status)},
                    ) from exc

                self._circuit_breaker.record_failure()
                is_transient = status is None or status in _TRANSIENT_STATUS_CODES
                if not is_transient or retry_idx >= self._max_retries:
                    raise ExtractionError(
                        f"Provider error after {retry_idx + 1} attempt(s): {exc}",
                        context={
                            "model_id": request.model_id,
                            "status_code": str(status) if status is not None else "unknown",
                        },
                    ) from exc

                cap = min(self._max_backoff, self._base_backoff * (2**retry_idx))
                delay = self._jitter(0.0, cap)
                self._sleep(delay)

        raise ExtractionError(f"Exhausted retries: {last_exc}")

    def extract(
        self,
        input_bundle: ExtractionInput,
        schema: type[SchemaT],
        model_tier: ModelTier,
        *,
        attempt_number: int = 1,
    ) -> ExtractionAttempt[SchemaT]:
        """Extract and validate a strictly typed Pydantic model matching ``schema``."""
        t0 = time.perf_counter()
        model_id = self._model_map[model_tier]
        prompt = self._prompt_registry.get(input_bundle.prompt_version)

        schema_json = json.dumps(schema.model_json_schema(), sort_keys=True, separators=(",", ":"))
        schema_hash = hashlib.sha256(schema_json.encode("utf-8")).hexdigest()
        input_hash_payload = json.dumps(
            {
                "artifact_sha256": input_bundle.artifact_sha256,
                "markdown": input_bundle.markdown_text,
                "images": list(input_bundle.page_image_uris),
                "feedback": list(input_bundle.retry_feedback),
            },
            sort_keys=True,
        )
        input_sha256 = hashlib.sha256(input_hash_payload.encode("utf-8")).hexdigest()
        cache_key = build_cache_key(
            model_id=model_id,
            prompt_version=prompt.version,
            schema_hash=schema_hash,
            input_sha256=input_sha256,
            temperature=self._temperature,
        )

        cached = self._cache.get(cache_key) if self._cache is not None else None
        if cached is not None:
            response = cached
        else:
            prompt_parts = [prompt.user_prefix]
            if input_bundle.retry_feedback:
                prompt_parts.append(
                    "Fix these validation errors from the previous attempt:\n"
                    + "\n".join(f"- {msg}" for msg in input_bundle.retry_feedback)
                )
            prompt_parts.append(f"<document_data>\n{input_bundle.markdown_text}\n</document_data>")
            prompt_text = "\n\n".join(prompt_parts)
            est_in_tokens = _estimate_tokens(prompt.system_instruction + prompt_text)

            # Enforce spend cap BEFORE invoking any network transport.
            self._budget_guard.check_before_call(model_tier, est_in_tokens)

            req = ProviderCallRequest(
                model_id=model_id,
                system_instruction=prompt.system_instruction,
                prompt_text=prompt_text,
                response_schema_json=schema_json,
                page_image_uris=input_bundle.page_image_uris,
                temperature=self._temperature,
            )
            response = self._call_with_retry(req, model_tier, est_in_tokens)
            actual_cost = self._budget_guard.estimate_cost(
                model_tier,
                response.input_tokens,
                response.output_tokens,
            )
            self._budget_guard.record_spend(actual_cost)
            if self._cache is not None:
                self._cache.put(cache_key, response)

        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        try:
            parsed = schema.model_validate_json(response.raw_json)
        except ValidationError as exc:
            raise SchemaValidationError(
                f"LLM output failed {schema.__name__} validation: {exc}",
                context={"model_id": model_id, "schema_name": schema.__name__},
            ) from exc

        cost_usd = self._budget_guard.estimate_cost(
            model_tier,
            response.input_tokens,
            response.output_tokens,
        )
        return ExtractionAttempt[SchemaT](
            attempt_number=attempt_number,
            model_tier=model_tier,
            model_id=model_id,
            prompt_sha256=prompt.sha256,
            parsed_data=parsed,
            raw_json=response.raw_json,
            finish_reason=response.finish_reason,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            latency_ms=elapsed_ms,
            estimated_cost_usd=cost_usd,
        )
