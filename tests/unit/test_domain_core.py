"""Unit tests for domain errors, Money, and state machine transitions."""

from __future__ import annotations

from decimal import Decimal

import pytest

from docpipe.domain.errors import (
    CurrencyMismatchError,
    DocPipeError,
    DomainValidationError,
    IllegalStateTransitionError,
)
from docpipe.domain.money import Money, parse_strict_decimal
from docpipe.domain.states import (
    ALLOWED_TRANSITIONS,
    TERMINAL_STATES,
    DocumentState,
    assert_transition,
    can_transition,
)


def test_docpipe_error_to_dict() -> None:
    err = CurrencyMismatchError("USD vs EUR", context={"doc_id": "d1"})
    payload = err.to_dict()
    assert payload == {
        "error_code": "CURRENCY_MISMATCH",
        "message": "USD vs EUR",
        "retryable": False,
        "http_status_hint": 422,
        "context": {"doc_id": "d1"},
    }
    base = DocPipeError("base")
    assert base.context == {}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (Decimal("12.3400"), Decimal("12.3400")),
        ("  42.50  ", Decimal("42.50")),
        (100, Decimal("100")),
    ],
)
def test_parse_strict_decimal_valid(raw: object, expected: Decimal) -> None:
    assert parse_strict_decimal(raw) == expected


@pytest.mark.parametrize(
    "bad_value",
    [
        True,
        False,
        1.5,
        "",
        "   ",
        "abc",
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        [],
    ],
)
def test_parse_strict_decimal_rejects_invalid(bad_value: object) -> None:
    with pytest.raises(DomainValidationError):
        parse_strict_decimal(bad_value)


def test_money_validation_and_arithmetic() -> None:
    a = Money(amount=Decimal("10.25"), currency="usd")
    b = Money(amount="5.75", currency="USD")
    assert a.currency == "USD"
    assert (a + b) == Money(amount=Decimal("16.00"), currency="USD")
    assert (a - b) == Money(amount=Decimal("4.50"), currency="USD")
    assert (-a) == Money(amount=Decimal("-10.25"), currency="USD")
    assert abs(-a) == a
    assert a.multiply("2") == Money(amount=Decimal("20.50"), currency="USD")
    assert Money(amount=Decimal("1.005"), currency="USD").quantize() == Money(
        amount=Decimal("1.01"), currency="USD"
    )
    assert Money.zero("EUR") == Money(amount=Decimal("0.00"), currency="EUR")


def test_money_rejects_bad_currency_and_mismatch() -> None:
    with pytest.raises(DomainValidationError):
        Money(amount="10.00", currency=123)  # type: ignore[arg-type]
    with pytest.raises(DomainValidationError):
        Money(amount="10.00", currency="ZZZ")
    usd = Money(amount="10.00", currency="USD")
    eur = Money(amount="10.00", currency="EUR")
    with pytest.raises(CurrencyMismatchError):
        _ = usd + eur
    with pytest.raises(CurrencyMismatchError):
        _ = usd - eur


def test_state_machine_transitions() -> None:
    assert set(ALLOWED_TRANSITIONS.keys()) == set(DocumentState)
    for terminal in TERMINAL_STATES:
        assert ALLOWED_TRANSITIONS[terminal] == frozenset()

    assert can_transition(DocumentState.RECEIVED, DocumentState.PREFLIGHT)
    assert_transition(DocumentState.RECEIVED, DocumentState.PREFLIGHT)
    assert not can_transition(DocumentState.EXPORTED, DocumentState.PARSED)

    with pytest.raises(IllegalStateTransitionError):
        assert_transition(DocumentState.EXPORTED, DocumentState.PARSED)
