from __future__ import annotations

from evidence_invariants import evidence_dropped_with_their_receipts

from repo2ree_protocol.command import PatchReeDefinitionArgs, PatchReeDefinitionCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import PatchReeDefinitionOutputs, VersionConflictOutputs
from repo2ree_ree.layout import OVERLAY, REE_MANIFEST, REPRODUCER_SCRIPT
from repo2ree_ree.model import Ree, ReeDefinition, SourceDefinition, canonical_subject_digest
from repo2ree_ree.reserved_paths import RESERVED_EXPERIMENT_SCRIPT_DIR


def a_patch_is_refused_unless_the_ree_is_a_draft(before: Ree, attempt: CompletedOperation) -> bool:
    if before.seal is None:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition", "conflict")


def a_patch_of_another_revision_is_a_conflict(
    before: Ree, args: PatchReeDefinitionArgs, attempt: CompletedOperation
) -> bool:
    revision = str(canonical_subject_digest(before.subject))
    if not args.expected_version or args.expected_version == revision:
        return True
    failure = attempt.result.failure
    return (
        failure is not None
        and failure.category == "conflict"
        and VersionConflictOutputs.model_validate(attempt.result.outputs)
        == VersionConflictOutputs(expected_version=args.expected_version, actual_version=revision)
    )


def a_patch_of_unknown_fields_or_of_the_source_is_refused(
    before: Ree, args: PatchReeDefinitionArgs, attempt: CompletedOperation
) -> bool:
    unknown = set(args.patch) - set(ReeDefinition.model_fields)
    source = args.patch.get("source")
    if source is not None:
        patched_source: SourceDefinition | None = SourceDefinition.model_validate(source)
    else:
        patched_source = None
    changes_the_source = "source" in args.patch and patched_source != before.subject.definition.source
    if not unknown and not changes_the_source:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category == "validation"


def a_failed_patch_changes_nothing(changed: frozenset[str]) -> bool:
    return not changed


def a_patch_changes_only_ree_json_the_reproducer_and_experiment_scripts(path: str) -> bool:
    if path in (REE_MANIFEST, REPRODUCER_SCRIPT):
        return True
    return path.startswith(f"{OVERLAY}/{RESERVED_EXPERIMENT_SCRIPT_DIR}/")


def changes_only_the_fields_it_names(before: Ree, after: Ree, args: PatchReeDefinitionArgs) -> bool:
    kept = set(ReeDefinition.model_fields) - set(args.patch)
    return after.subject.definition.model_dump(include=kept) == before.subject.definition.model_dump(include=kept)


def declares_the_experiments_it_names(after: Ree, args: PatchReeDefinitionArgs) -> bool:
    if "experiments" not in args.patch:
        return True
    named = [str(entry.get("name") or "") for entry in args.patch["experiments"] or []]
    return [experiment.name for experiment in after.subject.definition.experiments] == named


def keeps_every_receipt_but_those_of_removed_experiments(before: Ree, after: Ree) -> bool:
    declared = {experiment.name for experiment in after.subject.definition.experiments}
    kept = before.subject.receipts.model_copy(
        update={
            "experiments": {
                name: receipt for name, receipt in before.subject.receipts.experiments.items() if name in declared
            },
            "verifications": {
                name: receipt for name, receipt in before.subject.receipts.verifications.items() if name in declared
            },
        }
    )
    return after.subject.receipts == kept


def changes_only_the_definition_and_receipts(before: Ree, after: Ree) -> bool:
    authored = {"definition", "receipts"}
    return after.subject.model_dump(exclude=authored) == before.subject.model_dump(exclude=authored)


def the_result_reports_the_definition(after: Ree, outputs: PatchReeDefinitionOutputs) -> bool:
    return outputs == PatchReeDefinitionOutputs(
        revision=str(canonical_subject_digest(after.subject)), definition=after.subject.definition
    )


def check(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    args = PatchReeDefinitionCommand.model_validate(attempt.command).args
    if attempt.result.status != "succeeded":
        assert a_patch_is_refused_unless_the_ree_is_a_draft(before, attempt)
        assert a_patch_of_another_revision_is_a_conflict(before, args, attempt)
        assert a_patch_of_unknown_fields_or_of_the_source_is_refused(before, args, attempt)
        assert a_failed_patch_changes_nothing(changed)
        return
    outputs = PatchReeDefinitionOutputs.model_validate(attempt.result.outputs)
    for path in changed - evidence_dropped_with_their_receipts(before, after):
        assert a_patch_changes_only_ree_json_the_reproducer_and_experiment_scripts(path)
    assert changes_only_the_fields_it_names(before, after, args)
    assert declares_the_experiments_it_names(after, args)
    assert keeps_every_receipt_but_those_of_removed_experiments(before, after)
    assert changes_only_the_definition_and_receipts(before, after)
    assert the_result_reports_the_definition(after, outputs)
