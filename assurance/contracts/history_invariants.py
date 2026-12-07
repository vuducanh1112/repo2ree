from __future__ import annotations

from repo2ree_protocol.history import OperationCommit, SnapshotCommit


def a_commit_says_what_it_records(recorded: SnapshotCommit | OperationCommit | None) -> bool:
    return recorded is not None


def the_history_changes_only_through_operations(
    position: int, recorded: SnapshotCommit | OperationCommit, changed: frozenset[str]
) -> bool:
    if position == 0 or isinstance(recorded, OperationCommit):
        return True
    return not changed


def an_attempt_starts_from_the_commit_before_it(recorded: OperationCommit, parent: str | None) -> bool:
    return recorded.parent == parent and recorded.record.before_snapshot_id == parent


def check_history(
    position: int, recorded: SnapshotCommit | OperationCommit | None, parent: str | None, changed: frozenset[str]
) -> None:
    assert a_commit_says_what_it_records(recorded)
    if recorded is None:
        return
    assert the_history_changes_only_through_operations(position, recorded, changed)
    if isinstance(recorded, OperationCommit):
        assert an_attempt_starts_from_the_commit_before_it(recorded, parent)
