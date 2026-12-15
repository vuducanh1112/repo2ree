from __future__ import annotations

from basis import activation_basis_now, activation_basis_of, build_basis_now, build_basis_of

from repo2ree_protocol.command import ActivateExperimentEnvironmentCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import RunnableOperationOutputs
from repo2ree_ree.layout import ARTIFACTS, ENVIRONMENT_SBOMS, FILE_ACCESSES
from repo2ree_ree.model import Ree
from repo2ree_ree.receipt import ActivateExperimentEnvironmentReceipt

ENVIRONMENT_SBOMS_DIR = f"{ARTIFACTS}/{ENVIRONMENT_SBOMS}/"
FILE_ACCESSES_DIR = f"{ARTIFACTS}/{FILE_ACCESSES}/"


def an_activation_is_refused_unless_a_draft_has_its_source_and_a_current_build(
    before: Ree, attempt: CompletedOperation
) -> bool:
    build = before.subject.receipts.build_experiment_environment
    build_current = build is not None and build_basis_of(build) == build_basis_now(before)
    unmet = (
        before.seal is not None
        or before.subject.receipts.acquire_source is None
        or (before.subject.definition.experiment_environment.artifact_path is not None and not build_current)
    )
    if not unmet:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition")


def a_failed_activation_changes_nothing(changed: frozenset[str]) -> bool:
    return not changed


def the_activation_is_current(ree: Ree) -> bool:
    activation = ree.subject.receipts.activate_experiment_environment
    return activation is not None and activation_basis_of(activation) == activation_basis_now(ree)


def a_current_activation_is_left_as_it_is(changed: frozenset[str]) -> bool:
    return not changed


def the_receipt_is_this_attempts(receipt: ActivateExperimentEnvironmentReceipt, attempt: CompletedOperation) -> bool:
    return receipt.run_id == attempt.run_id


def changes_ree_json(changed: frozenset[str]) -> bool:
    return "ree.json" in changed


def a_changed_file_is_ree_json_or_observed_evidence(path: str) -> bool:
    if path == "ree.json":
        return True
    return path.startswith((ENVIRONMENT_SBOMS_DIR, FILE_ACCESSES_DIR))


def changes_only_the_activation_receipt(before: Ree, after: Ree) -> bool:
    activation = {"receipts": {"activate_experiment_environment"}}
    return after.subject.model_dump(exclude=activation) == before.subject.model_dump(exclude=activation)


def the_result_reports_the_receipt(
    receipt: ActivateExperimentEnvironmentReceipt, outputs: RunnableOperationOutputs
) -> bool:
    reported = RunnableOperationOutputs(
        subject_name="activation", exit_code=0, experiment_environment_path="", receipt=receipt
    )
    if receipt.activation.experiment_environment_path is None:
        return outputs == reported
    return outputs == reported.model_copy(
        update={"experiment_environment_path": str(receipt.activation.experiment_environment_path)}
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
        assert changes_ree_json(changed)
        for path in changed:
            assert a_changed_file_is_ree_json_or_observed_evidence(path)
        assert changes_only_the_activation_receipt(before, after)
    assert the_activation_is_current(after)
    assert the_result_reports_the_receipt(receipt, outputs)
