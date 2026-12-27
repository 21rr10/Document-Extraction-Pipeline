"""Human-in-the-Loop review queue port."""

from __future__ import annotations

from typing import Protocol

from docpipe.domain.models import ReviewDecision, ReviewItem


class ReviewQueuePort(Protocol):
    """Port for prioritizing, claiming, and resolving HITL review items."""

    def enqueue(self, item: ReviewItem) -> None:
        """Add a document to the review queue."""

    def claim_next(self, reviewer_id: str) -> ReviewItem | None:
        """Claim the highest-priority available review item for ``reviewer_id``."""

    def resolve(self, decision: ReviewDecision) -> None:
        """Persist a reviewer's resolution decision."""
