"""Adaptation shims for A6.1-R1/R2 interfaces (TEST_ONLY, NOT integrated).

These shims mirror call shapes only.  No production Gate, CLI or service is
modified or imported.  Nothing here enables production acceptance.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .challenge_store import ChallengeRecord, PersistentChallengeStore
from .common import now_ms
from .errors import DurableCoreError, INVALID_ARGUMENT
from .outbox import DurableObservationOutbox, OutboxRecord
from .receipt_store import AcceptanceReceiptStore, ReceiptRecord


@dataclass(frozen=True)
class R1ChallengeView:
    """Shape-compatible with A6.1-R1 ``os_identity.verifier.ChallengeRecord``."""

    challenge: str
    purpose: str
    binding: str
    state: str = "ISSUED"
    consumer: str | None = None


class BoundChallengeStoreAdapter:
    """R1-shaped ChallengeStore whose three bindings are fixed at construction.

    ``consume(challenge)`` is intentionally unbound in R1, so the adapter
    refuses to work without a caller-supplied consumer/purpose/submission
    binding.  Do not replace it with a global default: that would reintroduce
    the self-asserted binding defect.
    """

    def __init__(self, store: PersistentChallengeStore, *, consumer_id: str,
                 purpose: str, submission_binding: str):
        self.store = store
        self.consumer_id = consumer_id
        self.purpose = purpose
        self.submission_binding = submission_binding

    @classmethod
    def from_verification_context(cls, store: PersistentChallengeStore,
                                  context: Any, *, submission_binding: str,
                                  consumer_id: str | None = None):
        """Build a bound adapter from a VerificationContext-like object.

        R1's context has ``operation`` and ``authoritative``; a caller must
        still supply the consumer identity from trusted state, never from an
        envelope field.
        """
        if consumer_id is None:
            raise DurableCoreError(INVALID_ARGUMENT,
                                   "consumer_id must come from authoritative state")
        purpose = getattr(context, "operation", None)
        return cls(store, consumer_id=consumer_id, purpose=purpose,
                   submission_binding=submission_binding)

    def issue(self, *, purpose: str, binding: str) -> R1ChallengeView:
        record: ChallengeRecord = self.store.issue(
            purpose=purpose, submission_binding=binding, consumer_id=self.consumer_id)
        return R1ChallengeView(record.challenge, record.purpose,
                               record.submission_binding, record.state, record.consumer_id)

    def lookup(self, challenge: str) -> R1ChallengeView | None:
        record = self.store.lookup(challenge)
        if record is None:
            return None
        state = "CONSUMED" if record.state == "CONSUMED" else "ISSUED"
        return R1ChallengeView(record.challenge, record.purpose,
                               record.submission_binding, state, record.consumer_id)

    def consume(self, challenge: str) -> R1ChallengeView:
        record = self.store.consume(
            challenge, purpose=self.purpose, submission_binding=self.submission_binding,
            consumer_id=self.consumer_id)
        return R1ChallengeView(record.challenge, record.purpose,
                               record.submission_binding, record.state, record.consumer_id)

    def is_consumed(self, challenge: str) -> bool:
        return self.store.is_consumed(challenge)


class OutboxGateBridge:
    """Example call shape for the A6.0 D8 ``accept_step`` repair.

    The caller supplies a ``mutate(conn)`` callback that writes the business
    row directly on the same connection used by the outbox insert.  This class
    does not know about Gate/PlanStore and performs no Gate integration.
    """

    def __init__(self, outbox: DurableObservationOutbox):
        self.outbox = outbox

    def accept_with_observation(self, *, business_state_key: str,
                                business_state: dict, event_id: str,
                                idempotency_key: str, payload: dict) -> dict:
        record, duplicate = self.outbox.commit_business_and_outbox(
            business_state_key=business_state_key, business_state=business_state,
            event_id=event_id, idempotency_key=idempotency_key, payload=payload)
        return {
            "result": "ACCEPTED_PENDING_OBSERVATION" if not duplicate else "ALREADY_APPLIED",
            "observation_id": record.observation_id,
            "duplicate": duplicate,
        }

    def reconcile_to_leader(self, consumer_id: str,
                            sync_plan_review: Callable[[OutboxRecord], Any]) -> list[dict]:
        """Leader's sync must return ALREADY_APPLIED for a repeated observation_id."""
        return self.outbox.reconcile(consumer_id, sync_plan_review)


def receipt_production_guard(store: AcceptanceReceiptStore, receipt_id: str) -> bool:
    """Return True only for a non-TEST_ONLY ACCEPTED receipt.

    This is a negative guard, not an acceptance decision.  Production
    acceptance itself remains absent and disabled.
    """
    try:
        store.require_production_dependency(receipt_id)
    except DurableCoreError:
        return False
    return True
