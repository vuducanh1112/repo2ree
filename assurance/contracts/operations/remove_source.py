from __future__ import annotations

from evidence_invariants import evidence_dropped_with_their_receipts

from repo2ree_protocol.history import CompletedOperation
from repo2ree_ree.layout import (
    ACQUIRE_SCRIPT,
    ARTIFACTS,
    REE_MANIFEST,
    REPRODUCIBILITY_REPORT,
    SBOM,
    SOURCE_HISTORY,
)
from repo2ree_ree.model import Ree, ReeReceipts


def a_removal_is_refused_unless_the_ree_is_a_draft(before: Ree, attempt: CompletedOperation) -> bool:
    if before.seal is None:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition")


def a_failed_removal_changes_nothing(changed: frozenset[str]) -> bool:
    return not changed


def undeclares_the_source(after: Ree) -> bool:
    return after.subject.definition.source is None


def keeps_only_the_check_of_the_working_environment(before: Ree, after: Ree) -> bool:
    check = before.subject.receipts.check_working_environment
    return after.subject.receipts == ReeReceipts(check_working_environment=check)


def changes_no_other_part_of_the_definition(before: Ree, after: Ree) -> bool:
    return after.subject.definition.model_dump(exclude={"source"}) == before.subject.definition.model_dump(
        exclude={"source"}
    )


def changes_no_file_but_ree_json_and_what_came_from_the_source(changed: frozenset[str]) -> bool:
    from_the_source = {
        REE_MANIFEST,
        ACQUIRE_SCRIPT,
        SOURCE_HISTORY,
        f"{ARTIFACTS}/{REPRODUCIBILITY_REPORT}",
        f"{ARTIFACTS}/{SBOM}",
    }
    return changed <= from_the_source


def check(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    if attempt.result.status != "succeeded":
        assert a_removal_is_refused_unless_the_ree_is_a_draft(before, attempt)
        assert a_failed_removal_changes_nothing(changed)
        return
    assert undeclares_the_source(after)
    assert keeps_only_the_check_of_the_working_environment(before, after)
    assert changes_no_other_part_of_the_definition(before, after)
    assert changes_no_file_but_ree_json_and_what_came_from_the_source(
        changed - evidence_dropped_with_their_receipts(before, after)
    )
