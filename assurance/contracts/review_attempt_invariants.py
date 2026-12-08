from __future__ import annotations

from typing import Annotated

from pydantic import Field, TypeAdapter

from repo2ree_protocol.command import (
    ReviewAcquireSourceCommand,
    ReviewActivateExperimentEnvironmentCommand,
    ReviewBuildExperimentEnvironmentCommand,
    ReviewRunExperimentCommand,
    ReviewVerifyExperimentCommand,
    SignReviewCommand,
)
from repo2ree_protocol.history import CompletedOperation
from repo2ree_ree.layout import REVIEW_RECORD, REVIEWS
from repo2ree_ree.model import Ree
from repo2ree_ree.review import ReviewRecord

ReviewCommand = (
    ReviewAcquireSourceCommand
    | ReviewBuildExperimentEnvironmentCommand
    | ReviewActivateExperimentEnvironmentCommand
    | ReviewRunExperimentCommand
    | ReviewVerifyExperimentCommand
    | SignReviewCommand
)
REVIEW_COMMANDS: TypeAdapter[ReviewCommand] = TypeAdapter(Annotated[ReviewCommand, Field(discriminator="operation")])


def the_record_says_whether_the_attempt_changed_the_review(
    attempt: CompletedOperation, changed: frozenset[str]
) -> bool:
    return attempt.changed == bool(changed)


def the_attempt_is_scoped_to_its_review(attempt: CompletedOperation, review_id: str) -> bool:
    return attempt.scope == f"{REVIEWS}/{review_id}"


def the_attempt_names_the_seal_it_reviews(attempt: CompletedOperation, reviewed: Ree) -> bool:
    if reviewed.seal is None:
        return attempt.author_seal_digest is None
    return attempt.author_seal_digest == str(reviewed.seal.ree_digest)


def a_review_of_a_draft_is_refused(attempt: CompletedOperation, reviewed: Ree) -> bool:
    if reviewed.seal is not None:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition")


def a_refused_attempt_records_at_most_its_failure(
    attempt: CompletedOperation, after: ReviewRecord | None, changed: frozenset[str]
) -> bool:
    failure = attempt.result.failure
    if failure is None or failure.category not in ("validation", "precondition") or not changed:
        return True
    return changed == {REVIEW_RECORD} and after is not None and after.failure == failure.message


def a_review_keeps_its_id_subject_and_machine(before: ReviewRecord | None, after: ReviewRecord | None) -> bool:
    if before is None:
        return True
    return after is not None and (after.review_id, after.subject, after.machine) == (
        before.review_id,
        before.subject,
        before.machine,
    )


def a_review_is_the_one_its_attempt_names(after: ReviewRecord | None, review_id: str) -> bool:
    if after is None:
        return True
    return after.review_id == review_id


def a_step_succeeds_only_on_the_seal_its_review_names(
    attempt: CompletedOperation, after: ReviewRecord | None, reviewed: Ree
) -> bool:
    if attempt.result.status != "succeeded":
        return True
    return after is not None and reviewed.seal is not None and after.subject.ree_digest == reviewed.seal.ree_digest


def a_signed_review_changes_no_more(signed: bool, changed: frozenset[str]) -> bool:
    if not signed:
        return True
    return not changed


def check_every_review_attempt(
    attempt: CompletedOperation,
    before: ReviewRecord | None,
    after: ReviewRecord | None,
    changed: frozenset[str],
    reviewed: Ree,
    signed: bool,
) -> None:
    review_id = REVIEW_COMMANDS.validate_python(attempt.command).args.review_id
    assert the_record_says_whether_the_attempt_changed_the_review(attempt, changed)
    assert the_attempt_is_scoped_to_its_review(attempt, review_id)
    assert the_attempt_names_the_seal_it_reviews(attempt, reviewed)
    assert a_review_of_a_draft_is_refused(attempt, reviewed)
    assert a_refused_attempt_records_at_most_its_failure(attempt, after, changed)
    assert a_review_keeps_its_id_subject_and_machine(before, after)
    assert a_review_is_the_one_its_attempt_names(after, review_id)
    assert a_step_succeeds_only_on_the_seal_its_review_names(attempt, after, reviewed)
    assert a_signed_review_changes_no_more(signed, changed)
