from __future__ import annotations

from repo2ree_protocol.command import LintScriptsArgs, LintScriptsCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import LintScriptsOutputs
from repo2ree_ree.model import Ree


def a_lint_changes_nothing(changed: frozenset[str]) -> bool:
    return not changed


def a_failed_lint_is_refused_as_invalid(attempt: CompletedOperation) -> bool:
    failure = attempt.result.failure
    if failure is None:
        return True
    return failure.category == "validation"


def every_target_is_reported_or_missing(args: LintScriptsArgs, outputs: LintScriptsOutputs) -> bool:
    if not args.targets:
        return not outputs.missing_scripts
    return len(outputs.reports) + len(outputs.missing_scripts) == len(args.targets)


def check(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    args = LintScriptsCommand.model_validate(attempt.command).args
    assert a_lint_changes_nothing(changed)
    if attempt.result.status != "succeeded":
        assert a_failed_lint_is_refused_as_invalid(attempt)
        return
    outputs = LintScriptsOutputs.model_validate(attempt.result.outputs)
    assert every_target_is_reported_or_missing(args, outputs)
