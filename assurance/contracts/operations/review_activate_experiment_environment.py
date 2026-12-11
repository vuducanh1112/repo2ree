from __future__ import annotations

from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import ReviewActivateExperimentEnvironmentOutputs
from repo2ree_ree.layout import ARTIFACTS, COMPARISONS, ENVIRONMENT_SBOMS, RECEIPTS, REVIEW_RECORD, RUNS
from repo2ree_ree.model import Ree
from repo2ree_ree.review import (
    ActivationOutcome,
    ReviewActivateExperimentEnvironmentReceipt,
    ReviewRecord,
    ReviewStepState,
)

ENVIRONMENT_SBOMS_DIR = f"{ARTIFACTS}/{ENVIRONMENT_SBOMS}/"


def an_activation_is_refused_unless_the_environment_is_certified(
    before: ReviewRecord | None, attempt: CompletedOperation
) -> bool:
    certified = (
        before is not None
        and before.receipts.build_experiment_environment is not None
        and any(step.step == "build_experiment_environment" and step.status == "completed" for step in before.steps)
    )
    if certified:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition")


def the_receipt_is_this_attempts(
    receipt: ReviewActivateExperimentEnvironmentReceipt, attempt: CompletedOperation
) -> bool:
    return receipt.run_id == attempt.run_id


def the_activation_runs_the_declared_script_in_the_certified_environment(
    before: ReviewRecord, reviewed: Ree, receipt: ReviewActivateExperimentEnvironmentReceipt
) -> bool:
    certified = before.receipts.build_experiment_environment
    declared = reviewed.subject.definition.activate_experiment_environment
    return (
        certified is not None
        and receipt.activation.activate_experiment_environment_script_digest
        == declared.activate_experiment_environment_script_digest
        and receipt.activation.experiment_environment_path == certified.artifact_path
        and receipt.activation.experiment_environment_digest == certified.produced_artifact_digest
    )


def the_activation_passes_only_when_its_script_succeeds(
    receipt: ReviewActivateExperimentEnvironmentReceipt, outcome: ActivationOutcome
) -> bool:
    if receipt.status == "succeeded":
        return outcome.verdict == "passed"
    return outcome.verdict == "failed"


def the_outcome_records_the_activation_on_the_reviews_bases(
    before: ReviewRecord, receipt: ReviewActivateExperimentEnvironmentReceipt, outcome: ActivationOutcome
) -> bool:
    source, environment = before.source_comparison, before.experiment_environment_comparison
    return (
        source is not None
        and environment is not None
        and outcome.exit_code == receipt.exit_code
        and outcome.experiment_environment_digest == receipt.activation.experiment_environment_digest
        and (outcome.source_basis, outcome.experiment_environment_basis) == (source.basis, environment.basis)
    )


def changes_only_the_activation(
    before: ReviewRecord, after: ReviewRecord, receipt: ReviewActivateExperimentEnvironmentReceipt
) -> bool:
    unchanged = {"receipts", "activation_outcome", "steps", "status", "failure", "updated_at"}
    activated = ReviewStepState(
        step="activate_experiment_environment",
        status="completed",
        started_at=receipt.started_at,
        updated_at=receipt.finished_at,
    )
    return (
        after.model_dump(exclude=unchanged) == before.model_dump(exclude=unchanged)
        and after.receipts.model_dump(exclude={"activate_experiment_environment"})
        == before.receipts.model_dump(exclude={"activate_experiment_environment"})
        and activated in after.steps
        and [step for step in after.steps if step != activated]
        == [step for step in before.steps if step.step != "activate_experiment_environment"]
    )


def a_changed_file_is_the_activations_evidence_or_an_environment_sbom(
    receipt: ReviewActivateExperimentEnvironmentReceipt, path: str
) -> bool:
    if path.startswith(ENVIRONMENT_SBOMS_DIR):
        return True
    return path in {
        REVIEW_RECORD,
        f"{RECEIPTS}/activate_experiment_environment.json",
        f"{COMPARISONS}/activate_experiment_environment.json",
        f"{RUNS}/{receipt.run_id}.receipt.json",
    }


def the_result_reports_the_receipt_and_the_outcome(
    after: ReviewRecord,
    receipt: ReviewActivateExperimentEnvironmentReceipt,
    outcome: ActivationOutcome,
    outputs: ReviewActivateExperimentEnvironmentOutputs,
) -> bool:
    return outputs == ReviewActivateExperimentEnvironmentOutputs(
        review_id=after.review_id, receipt=receipt, outcome=outcome
    )


def check(
    attempt: CompletedOperation,
    before: ReviewRecord | None,
    after: ReviewRecord | None,
    changed: frozenset[str],
    reviewed: Ree,
) -> None:
    if attempt.result.status != "succeeded":
        assert an_activation_is_refused_unless_the_environment_is_certified(before, attempt)
        return
    outputs = ReviewActivateExperimentEnvironmentOutputs.model_validate(attempt.result.outputs)
    assert before is not None
    assert after is not None
    receipt, outcome = after.receipts.activate_experiment_environment, after.activation_outcome
    assert receipt is not None
    assert outcome is not None
    assert the_receipt_is_this_attempts(receipt, attempt)
    assert the_activation_runs_the_declared_script_in_the_certified_environment(before, reviewed, receipt)
    assert the_activation_passes_only_when_its_script_succeeds(receipt, outcome)
    assert the_outcome_records_the_activation_on_the_reviews_bases(before, receipt, outcome)
    assert changes_only_the_activation(before, after, receipt)
    for path in changed:
        assert a_changed_file_is_the_activations_evidence_or_an_environment_sbom(receipt, path)
    assert the_result_reports_the_receipt_and_the_outcome(after, receipt, outcome, outputs)
