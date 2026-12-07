from __future__ import annotations

from repo2ree_protocol.command import RunExperimentArgs, RunExperimentCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import RunnableOperationOutputs
from repo2ree_ree.digest import Digest
from repo2ree_ree.model import Ree
from repo2ree_ree.receipt import RunExperimentReceipt


def a_run_is_refused_unless_a_draft_has_the_experiment_its_source_and_a_current_activation(
    before: Ree, args: RunExperimentArgs, attempt: CompletedOperation
) -> bool:
    declared, receipts = before.subject.definition, before.subject.receipts
    acquired, build, activation = (
        receipts.acquire_source,
        receipts.build_experiment_environment,
        receipts.activate_experiment_environment,
    )
    environment = declared.experiment_environment
    if build is not None:
        built: Digest | None = build.produced_artifact_digest
    else:
        built = None
    build_current = (
        build is not None
        and acquired is not None
        and build.snapshot_digest == acquired.snapshot_digest
        and build.build_experiment_environment_script_digest == environment.build_experiment_environment_script_digest
        and build.artifact_path == environment.artifact_path
        and build.launch_script_digest == declared.launch.launch_script_digest
    )
    activation_current = (
        activation is not None
        and acquired is not None
        and activation.snapshot_digest == acquired.snapshot_digest
        and activation.activate_experiment_environment_script_digest
        == declared.activate_experiment_environment.activate_experiment_environment_script_digest
        and activation.launch_script_digest == declared.launch.launch_script_digest
        and activation.experiment_environment_digest == built
    )
    unmet = (
        before.seal is not None
        or args.experiment_name not in {experiment.name for experiment in declared.experiments}
        or acquired is None
        or not activation_current
        or (environment.artifact_path is not None and not build_current)
    )
    if not unmet:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition")


def a_failed_run_changes_nothing(changed: frozenset[str]) -> bool:
    return not changed


def a_failed_run_reports_no_receipt(args: RunExperimentArgs, attempt: CompletedOperation) -> bool:
    if not attempt.result.outputs:
        return True
    outputs = RunnableOperationOutputs.model_validate(attempt.result.outputs)
    return outputs.subject_name == args.experiment_name and outputs.receipt is None


def the_run_is_current(ree: Ree, name: str) -> bool:
    declared, receipts = ree.subject.definition, ree.subject.receipts
    run, acquired, build, activation = (
        receipts.experiments.get(name),
        receipts.acquire_source,
        receipts.build_experiment_environment,
        receipts.activate_experiment_environment,
    )
    experiment = next((experiment for experiment in declared.experiments if experiment.name == name), None)
    if declared.experiment_environment.artifact_path is not None and build is not None:
        built: Digest | None = build.produced_artifact_digest
    else:
        built = None
    return (
        run is not None
        and experiment is not None
        and acquired is not None
        and activation is not None
        and run.experiment_name == name
        and run.snapshot_digest == acquired.snapshot_digest
        and run.run_script_digest == experiment.run_script_digest
        and run.activate_experiment_environment_script_digest
        == declared.activate_experiment_environment.activate_experiment_environment_script_digest
        and run.activate_experiment_environment_script_digest
        == activation.activate_experiment_environment_script_digest
        and run.launch_script_digest == declared.launch.launch_script_digest
        and run.experiment_environment_digest == built
        and run.experiment_environment_digest == activation.experiment_environment_digest
    )


def a_run_is_left_as_it_is_only_when_current_and_not_asked_again(before: Ree, args: RunExperimentArgs) -> bool:
    return not args.again and the_run_is_current(before, args.experiment_name)


def the_receipt_is_this_attempts(receipt: RunExperimentReceipt, attempt: CompletedOperation) -> bool:
    return receipt.run_id == attempt.run_id


def changes_no_file_but_ree_json(changed: frozenset[str]) -> bool:
    return changed == {"ree.json"}


def changes_only_this_experiments_run(before: Ree, after: Ree, args: RunExperimentArgs) -> bool:
    run = {"receipts": {"experiments": {args.experiment_name}}}
    return after.subject.model_dump(exclude=run) == before.subject.model_dump(exclude=run)


def a_run_keeps_outputs_exactly_when_its_experiment_declares_them(after: Ree, receipt: RunExperimentReceipt) -> bool:
    experiment = next(e for e in after.subject.definition.experiments if e.name == receipt.experiment_name)
    return (receipt.produced_output_digest is not None) == bool(experiment.output_paths)


def the_result_reports_the_receipt(
    after: Ree, receipt: RunExperimentReceipt, outputs: RunnableOperationOutputs
) -> bool:
    environment = after.subject.definition.experiment_environment.artifact_path
    reported = RunnableOperationOutputs(
        subject_name=receipt.experiment_name, exit_code=0, experiment_environment_path="", receipt=receipt
    )
    if environment is None:
        return outputs == reported
    return outputs == reported.model_copy(update={"experiment_environment_path": str(environment)})


def check(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    args = RunExperimentCommand.model_validate(attempt.command).args
    if attempt.result.status != "succeeded":
        assert a_run_is_refused_unless_a_draft_has_the_experiment_its_source_and_a_current_activation(
            before, args, attempt
        )
        assert a_failed_run_changes_nothing(changed)
        assert a_failed_run_reports_no_receipt(args, attempt)
        return
    outputs = RunnableOperationOutputs.model_validate(attempt.result.outputs)
    receipt = after.subject.receipts.experiments.get(args.experiment_name)
    assert receipt is not None
    if not changed:
        assert a_run_is_left_as_it_is_only_when_current_and_not_asked_again(before, args)
    else:
        assert the_receipt_is_this_attempts(receipt, attempt)
        assert changes_no_file_but_ree_json(changed)
        assert changes_only_this_experiments_run(before, after, args)
    assert the_run_is_current(after, args.experiment_name)
    assert a_run_keeps_outputs_exactly_when_its_experiment_declares_them(after, receipt)
    assert the_result_reports_the_receipt(after, receipt, outputs)
