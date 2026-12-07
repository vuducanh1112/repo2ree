from __future__ import annotations

from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import SignReviewOutputs
from repo2ree_ree.model import Ree
from repo2ree_ree.review import ReviewRecord
from repo2ree_ree.signature import review_signature_path


def a_signature_is_refused_unless_a_settled_review_of_a_seal_exists(
    before: ReviewRecord | None, attempt: CompletedOperation
) -> bool:
    settled = before is not None and before.status != "running" and before.subject.ree_digest is not None
    if settled:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition")


def a_failed_signature_changes_nothing(changed: frozenset[str]) -> bool:
    return not changed


def a_signature_leaves_the_review_as_it_is(before: ReviewRecord | None, after: ReviewRecord | None) -> bool:
    return after == before


def changes_no_file_but_the_reviews_signature(changed: frozenset[str]) -> bool:
    return changed == {review_signature_path()}


def the_result_reports_the_signature_of_the_reviewed_seal(after: ReviewRecord, outputs: SignReviewOutputs) -> bool:
    return after.subject.ree_digest is not None and outputs == SignReviewOutputs(
        review_id=after.review_id, path=review_signature_path(), ree_digest=after.subject.ree_digest
    )


def check(
    attempt: CompletedOperation,
    before: ReviewRecord | None,
    after: ReviewRecord | None,
    changed: frozenset[str],
    reviewed: Ree,
) -> None:
    if attempt.result.status != "succeeded":
        assert a_signature_is_refused_unless_a_settled_review_of_a_seal_exists(before, attempt)
        assert a_failed_signature_changes_nothing(changed)
        return
    outputs = SignReviewOutputs.model_validate(attempt.result.outputs)
    assert after is not None
    assert a_signature_leaves_the_review_as_it_is(before, after)
    assert changes_no_file_but_the_reviews_signature(changed)
    assert the_result_reports_the_signature_of_the_reviewed_seal(after, outputs)
