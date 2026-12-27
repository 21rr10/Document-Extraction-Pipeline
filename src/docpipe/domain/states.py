"""Document lifecycle state machine and legal transition table."""

from __future__ import annotations

from enum import StrEnum

from docpipe.domain.errors import IllegalStateTransitionError


class DocumentState(StrEnum):
    """Canonical lifecycle states for a document run."""

    RECEIVED = "RECEIVED"
    QUARANTINED = "QUARANTINED"
    DEDUPED = "DEDUPED"
    PREFLIGHT = "PREFLIGHT"
    PARSED = "PARSED"
    EXTRACTING = "EXTRACTING"
    VALIDATING = "VALIDATING"
    RETRYING = "RETRYING"
    GROUNDING = "GROUNDING"
    AUTO_APPROVED = "AUTO_APPROVED"
    HITL_PENDING = "HITL_PENDING"
    HITL_IN_REVIEW = "HITL_IN_REVIEW"
    HITL_APPROVED = "HITL_APPROVED"
    HITL_REJECTED = "HITL_REJECTED"
    DEAD_LETTER = "DEAD_LETTER"
    EXPORTED = "EXPORTED"


TERMINAL_STATES: frozenset[DocumentState] = frozenset(
    {
        DocumentState.QUARANTINED,
        DocumentState.DEDUPED,
        DocumentState.HITL_REJECTED,
        DocumentState.DEAD_LETTER,
        DocumentState.EXPORTED,
    }
)

ALLOWED_TRANSITIONS: dict[DocumentState, frozenset[DocumentState]] = {
    DocumentState.RECEIVED: frozenset(
        {
            DocumentState.QUARANTINED,
            DocumentState.DEDUPED,
            DocumentState.PREFLIGHT,
        }
    ),
    DocumentState.PREFLIGHT: frozenset(
        {
            DocumentState.PARSED,
            DocumentState.EXTRACTING,
            DocumentState.DEAD_LETTER,
        }
    ),
    DocumentState.PARSED: frozenset(
        {
            DocumentState.EXTRACTING,
            DocumentState.DEAD_LETTER,
        }
    ),
    DocumentState.EXTRACTING: frozenset(
        {
            DocumentState.VALIDATING,
            DocumentState.DEAD_LETTER,
        }
    ),
    DocumentState.VALIDATING: frozenset(
        {
            DocumentState.GROUNDING,
            DocumentState.RETRYING,
            DocumentState.HITL_PENDING,
        }
    ),
    DocumentState.RETRYING: frozenset(
        {
            DocumentState.EXTRACTING,
            DocumentState.DEAD_LETTER,
        }
    ),
    DocumentState.GROUNDING: frozenset(
        {
            DocumentState.AUTO_APPROVED,
            DocumentState.HITL_PENDING,
        }
    ),
    DocumentState.AUTO_APPROVED: frozenset({DocumentState.EXPORTED}),
    DocumentState.HITL_PENDING: frozenset({DocumentState.HITL_IN_REVIEW}),
    DocumentState.HITL_IN_REVIEW: frozenset(
        {
            DocumentState.HITL_APPROVED,
            DocumentState.HITL_REJECTED,
            DocumentState.HITL_PENDING,
        }
    ),
    DocumentState.HITL_APPROVED: frozenset({DocumentState.EXPORTED}),
    DocumentState.QUARANTINED: frozenset(),
    DocumentState.DEDUPED: frozenset(),
    DocumentState.HITL_REJECTED: frozenset(),
    DocumentState.DEAD_LETTER: frozenset(),
    DocumentState.EXPORTED: frozenset(),
}


def can_transition(current: DocumentState, target: DocumentState) -> bool:
    """Return True if transitioning from ``current`` to ``target`` is legal."""
    return target in ALLOWED_TRANSITIONS[current]


def assert_transition(current: DocumentState, target: DocumentState) -> None:
    """Raise ``IllegalStateTransitionError`` if the transition is forbidden."""
    if not can_transition(current, target):
        raise IllegalStateTransitionError(
            f"Illegal state transition: {current.value} -> {target.value}.",
            context={"current_state": current.value, "target_state": target.value},
        )
