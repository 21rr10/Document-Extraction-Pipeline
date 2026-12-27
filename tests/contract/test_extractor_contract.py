"""Contract and chaos tests for LLM client, rate limiter, budget guard, cache, and breaker."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import TypeVar

import pytest
from pydantic import BaseModel

from docpipe.adapters.llm.budget_guard import BillingMode, BudgetGuard
from docpipe.adapters.llm.circuit_breaker import CircuitBreaker, CircuitState
from docpipe.adapters.llm.gemini_client import (
    GeminiStructuredExtractor,
    ProviderCallError,
    ProviderCallRequest,
)
from docpipe.adapters.llm.prompt_registry import PromptRegistry
from docpipe.adapters.llm.rate_limiter import RateLimiter, RateLimitQuota
from docpipe.adapters.llm.response_cache import CachedResponse, CacheMode, SqliteResponseCache
from docpipe.domain.errors import (
    BudgetExceededError,
    DomainValidationError,
    ExtractionError,
    QuotaExhaustedError,
    SchemaValidationError,
)
from docpipe.domain.models import ExtractionAttempt, ExtractionInput, ModelTier
from docpipe.domain.schemas.generic_form_v1 import FormField, GenericFormV1
from docpipe.ports.extractor import StructuredExtractorPort

SchemaT = TypeVar("SchemaT", bound=BaseModel)


def _sample_form() -> GenericFormV1:
    return GenericFormV1(
        form_title="Vendor Onboarding",
        page_count=1,
        fields=(FormField(key="vendor", value="Acme Corp", page_number=1),),
    )


def _sample_input() -> ExtractionInput:
    return ExtractionInput(
        artifact_sha256="a" * 64,
        prompt_version="generic_form_v1",
        schema_name="generic_form_v1",
        markdown_text="Vendor: Acme Corp",
    )


class FakeExtractor:
    """Reference in-memory implementation of StructuredExtractorPort."""

    def extract(
        self,
        input_bundle: ExtractionInput,
        schema: type[SchemaT],
        model_tier: ModelTier,
        *,
        attempt_number: int = 1,
    ) -> ExtractionAttempt[SchemaT]:
        payload = _sample_form().model_dump_json()
        parsed = schema.model_validate_json(payload)
        return ExtractionAttempt[SchemaT](
            attempt_number=attempt_number,
            model_tier=model_tier,
            model_id="fake-llm",
            prompt_sha256="b" * 64,
            parsed_data=parsed,
            raw_json=payload,
            finish_reason="STOP",
            input_tokens=50,
            output_tokens=20,
            latency_ms=5,
            estimated_cost_usd="0.00",
        )


def _ok_transport(req: ProviderCallRequest) -> CachedResponse:
    return CachedResponse(
        raw_json=_sample_form().model_dump_json(),
        finish_reason="STOP",
        input_tokens=100,
        output_tokens=40,
        model_id=req.model_id,
    )


@pytest.fixture(params=["fake", "gemini_stub"])
def extractor(request: pytest.FixtureRequest, tmp_path: Path) -> StructuredExtractorPort:
    if request.param == "fake":
        return FakeExtractor()
    cache = SqliteResponseCache(tmp_path / "cache.db", mode=CacheMode.READ_WRITE)
    return GeminiStructuredExtractor(cache=cache, transport_fn=_ok_transport)


def test_extractor_port_contract(extractor: StructuredExtractorPort) -> None:
    attempt = extractor.extract(_sample_input(), GenericFormV1, ModelTier.TIER_1)
    assert attempt.attempt_number == 1
    assert attempt.parsed_data.form_title == "Vendor Onboarding"
    assert attempt.estimated_cost_usd >= Decimal("0")
    assert len(attempt.prompt_sha256) == 64


def test_rate_limiter_rpm_tpm_rpd_and_wait() -> None:
    now = [100.0]
    slept: list[float] = []

    def fake_clock() -> float:
        return now[0]

    def fake_sleep(sec: float) -> None:
        slept.append(sec)
        now[0] += sec

    limiter = RateLimiter(
        {
            ModelTier.TIER_1: RateLimitQuota(
                requests_per_minute=2,
                tokens_per_minute=100,
                requests_per_day=3,
            )
        },
        clock=fake_clock,
        sleep_fn=fake_sleep,
    )
    assert limiter.acquire(ModelTier.TIER_1, estimated_tokens=40) == 0.0
    assert limiter.acquire(ModelTier.TIER_1, estimated_tokens=40) == 0.0

    # RPM full with wait=False raises immediately
    with pytest.raises(QuotaExhaustedError, match="RPM"):
        limiter.acquire(ModelTier.TIER_1, estimated_tokens=10, wait=False)

    # RPM full with wait=True sleeps until window slides
    waited = limiter.acquire(ModelTier.TIER_1, estimated_tokens=10, wait=True)
    assert waited >= 59.0
    assert slept

    # RPD exhausted on 4th request
    with pytest.raises(QuotaExhaustedError, match="Daily request quota"):
        limiter.acquire(ModelTier.TIER_1, estimated_tokens=10, wait=False)

    # TPM check on fresh limiter
    tpm_limiter = RateLimiter(
        {
            ModelTier.TIER_1: RateLimitQuota(
                requests_per_minute=10,
                tokens_per_minute=50,
                requests_per_day=100,
            )
        }
    )
    with pytest.raises(QuotaExhaustedError, match="TPM"):
        tpm_limiter.acquire(ModelTier.TIER_1, estimated_tokens=80)


def test_budget_guard_blocks_before_network_call() -> None:
    free_guard = BudgetGuard(billing_mode=BillingMode.FREE_TIER, tier_3_enabled=False)
    with pytest.raises(BudgetExceededError, match="disabled"):
        free_guard.check_before_call(ModelTier.TIER_3, 1000)

    paid_guard = BudgetGuard(
        billing_mode=BillingMode.AI_PRO_CREDITS,
        max_daily_usd=Decimal("0.01"),
        max_monthly_usd=Decimal("0.01"),
        tier_3_enabled=True,
    )
    calls = 0

    def counting_transport(req: ProviderCallRequest) -> CachedResponse:
        nonlocal calls
        calls += 1
        return CachedResponse(
            raw_json=_sample_form().model_dump_json(),
            finish_reason="STOP",
            input_tokens=1000,
            output_tokens=2000,  # ~$0.01125 -> exceeds $0.01 cap after first call
            model_id=req.model_id,
        )

    ext = GeminiStructuredExtractor(budget_guard=paid_guard, transport_fn=counting_transport)
    ext.extract(_sample_input(), GenericFormV1, ModelTier.TIER_3)
    assert calls == 1
    assert paid_guard.monthly_spent_usd > Decimal("0.01")

    with pytest.raises(BudgetExceededError, match="budget cap"):
        ext.extract(_sample_input(), GenericFormV1, ModelTier.TIER_3)
    assert calls == 1  # Blocked BEFORE invoking network transport


def test_circuit_breaker_lifecycle() -> None:
    now = [0.0]
    cb = CircuitBreaker(failure_threshold=2, recovery_timeout_seconds=30.0, clock=lambda: now[0])
    assert cb.state == CircuitState.CLOSED
    cb.record_failure()
    assert cb.state == CircuitState.CLOSED
    cb.record_failure()
    assert cb.state == CircuitState.OPEN
    with pytest.raises(ExtractionError, match="OPEN"):
        cb.before_call()

    now[0] = 31.0
    assert cb.state == CircuitState.HALF_OPEN
    cb.record_success()
    assert cb.state == CircuitState.CLOSED


def test_retry_storm_fail_fast_and_replay_cache(tmp_path: Path) -> None:
    sleeps: list[float] = []
    attempts = 0

    def flaky_429(req: ProviderCallRequest) -> CachedResponse:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise ProviderCallError("rate limited", status_code=429)
        return _ok_transport(req)

    cache_db = tmp_path / "replay.db"
    rw_cache = SqliteResponseCache(cache_db, mode=CacheMode.READ_WRITE)
    ext = GeminiStructuredExtractor(
        cache=rw_cache,
        transport_fn=flaky_429,
        max_retries=3,
        sleep_fn=sleeps.append,
        jitter_fn=lambda lo, hi: hi / 2.0,
    )
    res = ext.extract(_sample_input(), GenericFormV1, ModelTier.TIER_1)
    assert res.parsed_data.form_title == "Vendor Onboarding"
    assert attempts == 3
    assert len(sleeps) == 2

    # Replay mode hits cache with zero transport calls
    def forbid_network(req: ProviderCallRequest) -> CachedResponse:
        raise AssertionError("Transport must not be called in REPLAY_ONLY mode")

    replay_ext = GeminiStructuredExtractor(
        cache=SqliteResponseCache(cache_db, mode=CacheMode.REPLAY_ONLY),
        transport_fn=forbid_network,
    )
    replayed = replay_ext.extract(_sample_input(), GenericFormV1, ModelTier.TIER_1)
    assert replayed.raw_json == res.raw_json

    # Replay mode cache miss raises loudly
    with pytest.raises(ExtractionError, match="REPLAY_ONLY"):
        replay_ext.extract(
            ExtractionInput(
                artifact_sha256="c" * 64,
                prompt_version="generic_form_v1",
                schema_name="generic_form_v1",
                markdown_text="unseen doc",
            ),
            GenericFormV1,
            ModelTier.TIER_1,
        )

    # Non-retryable 401 fails fast without retrying
    auth_calls = 0

    def fail_401(req: ProviderCallRequest) -> CachedResponse:
        nonlocal auth_calls
        auth_calls += 1
        raise ProviderCallError("unauthorized", status_code=401)

    auth_ext = GeminiStructuredExtractor(transport_fn=fail_401, max_retries=3)
    with pytest.raises(ExtractionError, match="Non-retryable"):
        auth_ext.extract(_sample_input(), GenericFormV1, ModelTier.TIER_1)
    assert auth_calls == 1

    # Invalid JSON payload raises SchemaValidationError
    bad_json_ext = GeminiStructuredExtractor(
        transport_fn=lambda req: CachedResponse(
            raw_json=json.dumps({"wrong": "shape"}),
            finish_reason="STOP",
            input_tokens=1,
            output_tokens=1,
            model_id=req.model_id,
        )
    )
    with pytest.raises(SchemaValidationError):
        bad_json_ext.extract(_sample_input(), GenericFormV1, ModelTier.TIER_1)

    # Unknown prompt version raises DomainValidationError
    with pytest.raises(DomainValidationError, match="Unknown prompt version"):
        PromptRegistry().get("does_not_exist")
