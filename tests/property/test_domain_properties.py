"""Property-based tests for core domain invariants using Hypothesis."""

from __future__ import annotations

from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st

from docpipe.domain.models import BoundingBox
from docpipe.domain.money import Money

money_amounts = st.decimals(
    min_value=Decimal("-1000000"),
    max_value=Decimal("1000000"),
    allow_nan=False,
    allow_infinity=False,
    places=4,
)


@given(a=money_amounts, b=money_amounts, c=money_amounts)
def test_money_addition_associative_and_commutative(a: Decimal, b: Decimal, c: Decimal) -> None:
    ma = Money(amount=a, currency="USD")
    mb = Money(amount=b, currency="USD")
    mc = Money(amount=c, currency="USD")

    assert (ma + mb) == (mb + ma)
    assert ((ma + mb) + mc) == (ma + (mb + mc))
    assert Money.model_validate_json(ma.model_dump_json()) == ma


@given(
    u=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
    v=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
    w=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
    z=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
)
def test_bounding_box_round_trip(u: float, v: float, w: float, z: float) -> None:
    x0, x1 = min(u, v), max(u, v)
    y0, y1 = min(w, z), max(w, z)
    box = BoundingBox(x0=x0, y0=y0, x1=x1, y1=y1)
    assert BoundingBox.model_validate_json(box.model_dump_json()) == box
