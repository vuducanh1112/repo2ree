from __future__ import annotations

from pathlib import PurePosixPath

from repo2ree_protocol.command import SealReeArgs, SealReeCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import SealOutputs
from repo2ree_ree.digest import Digest
from repo2ree_ree.layout import ARTIFACTS, RESULTS, ROOT_ARCHIVE, SNAPSHOT, SOURCE_HISTORY, WORKING_ENVIRONMENT
from repo2ree_ree.model import Ree, ReeSeal

FROZEN_ROOT = f"{ARTIFACTS}/{WORKING_ENVIRONMENT}/{ROOT_ARCHIVE}"


def listed(ree: Ree, path: str) -> Digest | None:
    return next((entry.digest for entry in ree.subject.contents.entries if entry.path == path), None)


def a_seal_lists_the_snapshot_acquired_if_the_source_is_included(ree: Ree, args: SealReeArgs) -> bool:
    receipt = ree.subject.receipts.acquire_source
    if not args.source_included or receipt is None:
        return listed(ree, SNAPSHOT) is None
    return listed(ree, SNAPSHOT) == receipt.snapshot_digest


def a_seal_lists_the_source_history_acquired_if_the_source_is_included(ree: Ree, args: SealReeArgs) -> bool:
    receipt = ree.subject.receipts.acquire_source
    if not args.source_included or receipt is None:
        return listed(ree, SOURCE_HISTORY) is None
    return listed(ree, SOURCE_HISTORY) == receipt.history_digest


def a_seal_lists_the_declared_environment_if_it_is_included(ree: Ree, args: SealReeArgs) -> bool:
    declared = ree.subject.definition.experiment_environment.artifact_path
    if declared is None:
        return True
    artifact = f"{ARTIFACTS}/{PurePosixPath(declared).name}"
    return (listed(ree, artifact) is not None) == args.experiment_environment_included


def a_seal_lists_results_only_if_they_are_included(ree: Ree, args: SealReeArgs) -> bool:
    if args.results_included:
        return True
    results = [entry for entry in ree.subject.contents.entries if entry.path.startswith(f"{RESULTS}/")]
    return results == []


def a_seal_lists_the_frozen_root_if_the_working_environment_is_included(ree: Ree, args: SealReeArgs) -> bool:
    receipt = ree.subject.receipts.freeze_working_environment
    if not args.working_environment_included or receipt is None:
        return listed(ree, FROZEN_ROOT) is None
    return listed(ree, FROZEN_ROOT) == receipt.root_digest


def sealed_as_asked(ree: Ree, args: SealReeArgs) -> bool:
    return (
        a_seal_lists_the_frozen_root_if_the_working_environment_is_included(ree, args)
        and a_seal_lists_the_snapshot_acquired_if_the_source_is_included(ree, args)
        and a_seal_lists_the_source_history_acquired_if_the_source_is_included(ree, args)
        and a_seal_lists_the_declared_environment_if_it_is_included(ree, args)
        and a_seal_lists_results_only_if_they_are_included(ree, args)
    )


def a_seal_otherwise_than_asked_is_refused(before: Ree, args: SealReeArgs, attempt: CompletedOperation) -> bool:
    if before.seal is None or sealed_as_asked(before, args):
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category == "precondition"


def the_capture_stores_exactly_the_listed_payloads(ree: Ree) -> bool:
    declared = ree.subject.definition.experiment_environment.artifact_path
    if declared is not None:
        environment: str | None = f"{ARTIFACTS}/{PurePosixPath(declared).name}"
    else:
        environment = None
    payloads = {
        str(entry.path)
        for entry in ree.subject.contents.entries
        if entry.path in (SNAPSHOT, SOURCE_HISTORY, FROZEN_ROOT, environment) or entry.path.startswith(f"{RESULTS}/")
    }
    return {str(path) for path in ree.subject.capture.lfs_paths} == payloads


def changes_only_the_seal(before: Ree, after: Ree) -> bool:
    sealed = {"contents", "capture"}
    return after.subject.model_dump(exclude=sealed) == before.subject.model_dump(exclude=sealed)


def a_repeat_changes_nothing(before: Ree, changed: frozenset[str]) -> bool:
    if before.seal is None:
        return True
    return not changed


def the_result_reports_the_seal(ree: Ree, seal: ReeSeal, outputs: SealOutputs) -> bool:
    entries = ree.subject.contents.entries
    return outputs == SealOutputs(
        sealed_at=seal.sealed_at,
        ree_digest=seal.ree_digest,
        input_bytes=sum(entry.size for entry in entries),
        entry_count=len(entries),
    )


def check(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    args = SealReeCommand.model_validate(attempt.command).args
    if attempt.result.status != "succeeded":
        assert a_seal_otherwise_than_asked_is_refused(before, args, attempt)
        return
    outputs = SealOutputs.model_validate(attempt.result.outputs)
    assert after.seal is not None
    assert a_repeat_changes_nothing(before, changed)
    assert changes_only_the_seal(before, after)
    assert sealed_as_asked(after, args)
    assert the_capture_stores_exactly_the_listed_payloads(after)
    assert the_result_reports_the_seal(after, after.seal, outputs)
