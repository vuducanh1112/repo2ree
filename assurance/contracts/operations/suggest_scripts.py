from __future__ import annotations

from repo2ree_protocol.command import SuggestScriptsArgs, SuggestScriptsCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.inference import InferenceReport
from repo2ree_ree.model import Ree


def a_suggestion_changes_nothing(changed: frozenset[str]) -> bool:
    return not changed


def a_suggestion_without_targets_is_refused(args: SuggestScriptsArgs, attempt: CompletedOperation) -> bool:
    if len(args.targets) > 0:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category == "validation"


def every_target_is_answered(args: SuggestScriptsArgs, report: InferenceReport) -> bool:
    return len(report.results) == len(args.targets)


def the_suggestion_is_made_from_the_snapshot_acquired(before: Ree, report: InferenceReport) -> bool:
    acquired = before.subject.receipts.acquire_source
    if acquired is None:
        return report.source_snapshot_digest is None
    return report.source_snapshot_digest == str(acquired.snapshot_digest)


def check(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    args = SuggestScriptsCommand.model_validate(attempt.command).args
    assert a_suggestion_changes_nothing(changed)
    if attempt.result.status != "succeeded":
        assert a_suggestion_without_targets_is_refused(args, attempt)
        return
    report = InferenceReport.model_validate(attempt.result.outputs)
    assert every_target_is_answered(args, report)
    assert the_suggestion_is_made_from_the_snapshot_acquired(before, report)
