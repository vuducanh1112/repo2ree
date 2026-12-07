from __future__ import annotations

from repo2ree_protocol.command import ActivateExperimentEnvironmentCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import RunnableOperationOutputs
from repo2ree_ree.digest import Digest
from repo2ree_ree.model import Ree
from repo2ree_ree.receipt import ActivateExperimentEnvironmentReceipt


def an_activation_is_refused_unless_a_draft_has_its_source_and_a_current_build(
    before: Ree, attempt: CompletedOperation
) -> bool:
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
    unmet = before.seal is not None or acquired is None or (environment.artifact_path is not None and not build_current)
    if not unmet:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition")


def a_failed_activation_changes_nothing(changed: frozenset[str]) -> bool:
    return not changed


def the_activation_is_current(ree: Ree) -> bool:
    declared, receipts = ree.subject.definition, ree.subject.receipts
    activation, acquired, build = (
        receipts.activate_experiment_environment,
        receipts.acquire_source,
        receipts.build_experiment_environment,
    )
    environment = declared.experiment_environment.artifact_path
    if environment is not None and build is not None:
        built: Digest | None = build.produced_artifact_digest
    else:
        built = None
    return (
        activation is not None
        and acquired is not None
        and activation.snapshot_digest == acquired.snapshot_digest
        and activation.activate_experiment_environment_script_digest
        == declared.activate_experiment_environment.activate_experiment_environment_script_digest
        and activation.launch_script_digest == declared.launch.launch_script_digest
        and activation.experiment_environment_path == environment
        and activation.experiment_environment_digest == built
    )


def a_current_activation_is_left_as_it_is(changed: frozenset[str]) -> bool:
    return not changed


def the_receipt_is_this_attempts(receipt: ActivateExperimentEnvironmentReceipt, attempt: CompletedOperation) -> bool:
    return receipt.run_id == attempt.run_id


def changes_no_file_but_ree_json(changed: frozenset[str]) -> bool:
    return changed == {"ree.json"}


def changes_only_the_activation_receipt(before: Ree, after: Ree) -> bool:
    activation = {"receipts": {"activate_experiment_environment"}}
    return after.subject.model_dump(exclude=activation) == before.subject.model_dump(exclude=activation)


def the_result_reports_the_receipt(
    receipt: ActivateExperimentEnvironmentReceipt, outputs: RunnableOperationOutputs
) -> bool:
    reported = RunnableOperationOutputs(
        subject_name="activation", exit_code=0, experiment_environment_path="", receipt=receipt
    )
    if receipt.experiment_environment_path is None:
        return outputs == reported
    return outputs == reported.model_copy(
        update={"experiment_environment_path": str(receipt.experiment_environment_path)}
    )


def check(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    args = ActivateExperimentEnvironmentCommand.model_validate(attempt.command).args
    if attempt.result.status != "succeeded":
        assert an_activation_is_refused_unless_a_draft_has_its_source_and_a_current_build(before, attempt)
        assert a_failed_activation_changes_nothing(changed)
        return
    outputs = RunnableOperationOutputs.model_validate(attempt.result.outputs)
    receipt = after.subject.receipts.activate_experiment_environment
    assert receipt is not None
    if not args.again and the_activation_is_current(before):
        assert a_current_activation_is_left_as_it_is(changed)
    else:
        assert the_receipt_is_this_attempts(receipt, attempt)
        assert changes_no_file_but_ree_json(changed)
        assert changes_only_the_activation_receipt(before, after)
    assert the_activation_is_current(after)
    assert the_result_reports_the_receipt(receipt, outputs)
