from __future__ import annotations

from repo2ree_protocol.command import GenerateSbomArgs, GenerateSbomCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import GenerateSbomOutputs
from repo2ree_ree.layout import ARTIFACTS, SBOM
from repo2ree_ree.model import Ree
from repo2ree_ree.receipt import GenerateSbomReceipt

SBOM_FILE = f"{ARTIFACTS}/{SBOM}"


def an_sbom_is_refused_unless_a_draft_has_a_current_build(before: Ree, attempt: CompletedOperation) -> bool:
    declared, receipts = before.subject.definition, before.subject.receipts
    acquired, build = receipts.acquire_source, receipts.build_experiment_environment
    environment = declared.experiment_environment
    build_current = (
        build is not None
        and acquired is not None
        and build.snapshot_digest == acquired.snapshot_digest
        and build.build_experiment_environment_script_digest == environment.build_experiment_environment_script_digest
        and build.artifact_path == environment.artifact_path
        and build.launch_script_digest == declared.launch.launch_script_digest
    )
    unmet = before.seal is not None or environment.artifact_path is None or not build_current
    if not unmet:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition")


def a_failed_sbom_changes_nothing(changed: frozenset[str]) -> bool:
    return not changed


def the_sbom_is_current(ree: Ree) -> bool:
    sbom, build = ree.subject.receipts.generate_sbom, ree.subject.receipts.build_experiment_environment
    environment = ree.subject.definition.experiment_environment.artifact_path
    return (
        sbom is not None
        and build is not None
        and environment is not None
        and sbom.experiment_environment_path == environment
        and sbom.experiment_environment_digest == build.produced_artifact_digest
        and sbom.sbom_path == SBOM_FILE
    )


def an_sbom_is_left_as_it_is_only_when_current_and_not_asked_again(before: Ree, args: GenerateSbomArgs) -> bool:
    return not args.again and the_sbom_is_current(before)


def the_receipt_is_this_attempts(receipt: GenerateSbomReceipt, attempt: CompletedOperation) -> bool:
    return receipt.run_id == attempt.run_id


def changes_no_file_but_ree_json_and_the_sbom(changed: frozenset[str]) -> bool:
    return "ree.json" in changed and changed <= {"ree.json", SBOM_FILE}


def changes_only_the_sbom_receipt(before: Ree, after: Ree) -> bool:
    sbom = {"receipts": {"generate_sbom"}}
    return after.subject.model_dump(exclude=sbom) == before.subject.model_dump(exclude=sbom)


def the_result_reports_the_receipt(receipt: GenerateSbomReceipt, outputs: GenerateSbomOutputs) -> bool:
    return outputs == GenerateSbomOutputs(
        sbom_relative_path=SBOM_FILE,
        experiment_environment_relative_path=str(receipt.experiment_environment_path),
        format=receipt.sbom_format,
        receipt=receipt,
    )


def check(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    args = GenerateSbomCommand.model_validate(attempt.command).args
    if attempt.result.status != "succeeded":
        assert an_sbom_is_refused_unless_a_draft_has_a_current_build(before, attempt)
        assert a_failed_sbom_changes_nothing(changed)
        return
    outputs = GenerateSbomOutputs.model_validate(attempt.result.outputs)
    receipt = after.subject.receipts.generate_sbom
    assert receipt is not None
    if not changed:
        assert an_sbom_is_left_as_it_is_only_when_current_and_not_asked_again(before, args)
    else:
        assert the_receipt_is_this_attempts(receipt, attempt)
        assert changes_no_file_but_ree_json_and_the_sbom(changed)
        assert changes_only_the_sbom_receipt(before, after)
    assert the_sbom_is_current(after)
    assert the_result_reports_the_receipt(receipt, outputs)
