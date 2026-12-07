from __future__ import annotations

from repo2ree_protocol.history import CompletedOperation
from repo2ree_ree.model import Ree


def the_record_says_whether_the_attempt_changed_the_ree(attempt: CompletedOperation, changed: frozenset[str]) -> bool:
    return attempt.changed == bool(changed)


def a_refused_attempt_changes_nothing(attempt: CompletedOperation, changed: frozenset[str]) -> bool:
    failure = attempt.result.failure
    if failure is None or failure.category not in ("validation", "precondition"):
        return True
    return not changed


def a_canceled_or_interrupted_attempt_changes_nothing(attempt: CompletedOperation, changed: frozenset[str]) -> bool:
    if attempt.operation_status not in ("canceled", "interrupted"):
        return True
    return not changed


def a_sealed_ree_is_left_as_it_is(before: Ree, after: Ree) -> bool:
    if before.seal is None:
        return True
    return after == before


def a_sealed_ree_gains_only_signatures(before: Ree, path: str) -> bool:
    if before.seal is None:
        return True
    return path.startswith("signatures/")


def check_every_attempt(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    assert the_record_says_whether_the_attempt_changed_the_ree(attempt, changed)
    assert a_refused_attempt_changes_nothing(attempt, changed)
    assert a_canceled_or_interrupted_attempt_changes_nothing(attempt, changed)
    assert a_sealed_ree_is_left_as_it_is(before, after)
    for path in changed:
        assert a_sealed_ree_gains_only_signatures(before, path)
