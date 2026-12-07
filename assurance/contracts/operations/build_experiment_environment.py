from __future__ import annotations

from repo2ree_protocol.command import BuildExperimentEnvironmentArgs, BuildExperimentEnvironmentCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import BuildExperimentEnvironmentFailureOutputs, BuildExperimentEnvironmentOutputs
from repo2ree_ree.model import Ree
from repo2ree_ree.receipt import BuildExperimentEnvironmentReceipt


def a_build_is_refused_unless_a_draft_has_its_source_and_declares_an_environment(
    before: Ree, attempt: CompletedOperation
) -> bool:
    unmet = (
        before.seal is not None
        or before.subject.receipts.acquire_source is None
        or before.subject.definition.experiment_environment.artifact_path is None
    )
    if not unmet:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition")


def a_failed_build_changes_nothing(changed: frozenset[str]) -> bool:
    return not changed


def a_failed_script_reports_the_declared_script(before: Ree, attempt: CompletedOperation) -> bool:
    if not attempt.result.outputs:
        return True
    outputs = BuildExperimentEnvironmentFailureOutputs.model_validate(attempt.result.outputs)
    declared = before.subject.definition.experiment_environment.build_experiment_environment_script_path
    return outputs.build_experiment_environment_script_path == str(declared)


def the_build_is_current(ree: Ree) -> bool:
    declared, receipts = ree.subject.definition, ree.subject.receipts
    build, acquired = receipts.build_experiment_environment, receipts.acquire_source
    environment = declared.experiment_environment
    return (
        build is not None
        and acquired is not None
        and build.snapshot_digest == acquired.snapshot_digest
        and build.build_experiment_environment_script_path == environment.build_experiment_environment_script_path
        and build.build_experiment_environment_script_digest == environment.build_experiment_environment_script_digest
        and build.artifact_path == environment.artifact_path
        and build.launch_script_digest == declared.launch.launch_script_digest
    )


def a_build_is_left_as_it_is_only_when_current_and_not_asked_again(
    before: Ree, args: BuildExperimentEnvironmentArgs
) -> bool:
    return not args.again and the_build_is_current(before)


def the_receipt_is_this_attempts(receipt: BuildExperimentEnvironmentReceipt, attempt: CompletedOperation) -> bool:
    return receipt.run_id == attempt.run_id


def changes_no_file_but_ree_json(changed: frozenset[str]) -> bool:
    return changed == {"ree.json"}


def changes_only_the_build_receipt(before: Ree, after: Ree) -> bool:
    build = {"receipts": {"build_experiment_environment"}}
    return after.subject.model_dump(exclude=build) == before.subject.model_dump(exclude=build)


def the_result_reports_the_receipt(
    after: Ree, receipt: BuildExperimentEnvironmentReceipt, outputs: BuildExperimentEnvironmentOutputs
) -> bool:
    declared = after.subject.definition.experiment_environment.build_experiment_environment_script_path
    return outputs == BuildExperimentEnvironmentOutputs(
        build_experiment_environment_script_path=str(declared),
        container_exit_code=0,
        receipt=receipt,
    )


def check(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    args = BuildExperimentEnvironmentCommand.model_validate(attempt.command).args
    if attempt.result.status != "succeeded":
        assert a_build_is_refused_unless_a_draft_has_its_source_and_declares_an_environment(before, attempt)
        assert a_failed_build_changes_nothing(changed)
        assert a_failed_script_reports_the_declared_script(before, attempt)
        return
    outputs = BuildExperimentEnvironmentOutputs.model_validate(attempt.result.outputs)
    receipt = after.subject.receipts.build_experiment_environment
    assert receipt is not None
    if not changed:
        assert a_build_is_left_as_it_is_only_when_current_and_not_asked_again(before, args)
    else:
        assert the_receipt_is_this_attempts(receipt, attempt)
        assert changes_no_file_but_ree_json(changed)
        assert changes_only_the_build_receipt(before, after)
    assert the_build_is_current(after)
    assert the_result_reports_the_receipt(after, receipt, outputs)
