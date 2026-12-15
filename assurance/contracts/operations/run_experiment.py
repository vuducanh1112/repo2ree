from __future__ import annotations

from basis import (
    activation_basis_now,
    activation_basis_of,
    build_basis_now,
    build_basis_of,
    experiment_of,
    run_basis_now,
    run_basis_of,
)

from repo2ree_protocol.command import RunExperimentArgs, RunExperimentCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import RunnableOperationOutputs
from repo2ree_ree.layout import ARTIFACTS, ENVIRONMENT_SBOMS, FILE_ACCESSES
from repo2ree_ree.model import Ree
from repo2ree_ree.receipt import RunExperimentReceipt

ENVIRONMENT_SBOMS_DIR = f"{ARTIFACTS}/{ENVIRONMENT_SBOMS}/"
FILE_ACCESSES_DIR = f"{ARTIFACTS}/{FILE_ACCESSES}/"


def a_run_is_refused_unless_a_draft_has_the_experiment_its_source_and_a_current_activation(
    before: Ree, args: RunExperimentArgs, attempt: CompletedOperation
) -> bool:
    receipts = before.subject.receipts
    build, activation = receipts.build_experiment_environment, receipts.activate_experiment_environment
    build_current = build is not None and build_basis_of(build) == build_basis_now(before)
    activation_current = activation is not None and activation_basis_of(activation) == activation_basis_now(before)
    unmet = (
        before.seal is not None
        or experiment_of(before, args.experiment_name) is None
        or receipts.acquire_source is None
        or not activation_current
        or (before.subject.definition.experiment_environment.artifact_path is not None and not build_current)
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
    run = ree.subject.receipts.experiments.get(name)
    return run is not None and run.experiment_name == name and run_basis_of(run) == run_basis_now(ree, name)


def a_run_is_left_as_it_is_only_when_current_and_not_asked_again(before: Ree, args: RunExperimentArgs) -> bool:
    return not args.again and the_run_is_current(before, args.experiment_name)


def the_receipt_is_this_attempts(receipt: RunExperimentReceipt, attempt: CompletedOperation) -> bool:
    return receipt.run_id == attempt.run_id


def changes_ree_json(changed: frozenset[str]) -> bool:
    return "ree.json" in changed


def a_changed_file_is_ree_json_or_observed_evidence(path: str) -> bool:
    if path == "ree.json":
        return True
    return path.startswith((ENVIRONMENT_SBOMS_DIR, FILE_ACCESSES_DIR))


def changes_only_this_experiments_run(before: Ree, after: Ree, args: RunExperimentArgs) -> bool:
    run = {"receipts": {"experiments": {args.experiment_name}}}
    return after.subject.model_dump(exclude=run) == before.subject.model_dump(exclude=run)


def a_run_keeps_outputs_exactly_when_its_experiment_declares_them(after: Ree, receipt: RunExperimentReceipt) -> bool:
    experiment = next(e for e in after.subject.definition.experiments if e.name == receipt.experiment_name)
    return (receipt.run.produced_output_digest is not None) == bool(experiment.output_paths)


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
        assert changes_ree_json(changed)
        for path in changed:
            assert a_changed_file_is_ree_json_or_observed_evidence(path)
        assert changes_only_this_experiments_run(before, after, args)
    assert the_run_is_current(after, args.experiment_name)
    assert a_run_keeps_outputs_exactly_when_its_experiment_declares_them(after, receipt)
    assert the_result_reports_the_receipt(after, receipt, outputs)
