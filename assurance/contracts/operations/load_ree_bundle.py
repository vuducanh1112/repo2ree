from __future__ import annotations

from repo2ree_protocol.command import LoadReeBundleArgs, LoadReeBundleCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import LoadReeBundleOutputs
from repo2ree_ree.layout import SNAPSHOT
from repo2ree_ree.model import Ree


def a_load_is_refused_unless_the_ree_is_a_draft(before: Ree, attempt: CompletedOperation) -> bool:
    if before.seal is None:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition")


def a_failed_load_changes_nothing(changed: frozenset[str]) -> bool:
    return not changed


def the_result_reports_the_ree_loaded(after: Ree, args: LoadReeBundleArgs, outputs: LoadReeBundleOutputs) -> bool:
    loaded = outputs.loaded
    named = outputs.archive_name == args.archive_name and loaded.name == after.subject.definition.name
    if after.seal is None:
        return named and not loaded.sealed and loaded.ree_digest is None
    return named and loaded.sealed and loaded.ree_digest == str(after.seal.ree_digest)


def a_sealed_load_restores_the_source_its_seal_lists(after: Ree, outputs: LoadReeBundleOutputs) -> bool:
    if after.seal is None:
        return True
    listed = any(entry.path == SNAPSHOT for entry in after.subject.contents.entries)
    return outputs.loaded.source_restored == listed


def check(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    args = LoadReeBundleCommand.model_validate(attempt.command).args
    if attempt.result.status != "succeeded":
        assert a_load_is_refused_unless_the_ree_is_a_draft(before, attempt)
        assert a_failed_load_changes_nothing(changed)
        return
    outputs = LoadReeBundleOutputs.model_validate(attempt.result.outputs)
    assert the_result_reports_the_ree_loaded(after, args, outputs)
    assert a_sealed_load_restores_the_source_its_seal_lists(after, outputs)
