from __future__ import annotations

from pathlib import PurePosixPath

from repo2ree_protocol.command import ReviewBuildExperimentEnvironmentArgs, ReviewBuildExperimentEnvironmentCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import ReviewBuildExperimentEnvironmentOutputs
from repo2ree_ree.layout import ARTIFACTS, COMPARISONS, ENVIRONMENT_SBOMS, OVERLAY, RECEIPTS, REVIEW_RECORD, RUNS, SBOM
from repo2ree_ree.model import Ree
from repo2ree_ree.receipt import BuildExperimentEnvironmentReceipt
from repo2ree_ree.review import (
    ExperimentEnvironmentComparison,
    ReviewBuildExperimentEnvironmentReceipt,
    ReviewRecord,
    ReviewStepState,
)

ENVIRONMENT_SBOMS_DIR = f"{ARTIFACTS}/{ENVIRONMENT_SBOMS}/"


def a_certification_is_refused_unless_the_source_is_reproduced_and_the_environment_held_on_the_basis_asked(
    before: ReviewRecord | None,
    reviewed: Ree,
    args: ReviewBuildExperimentEnvironmentArgs,
    attempt: CompletedOperation,
) -> bool:
    declared = reviewed.subject.definition.experiment_environment.artifact_path
    bundled = declared is not None and f"{ARTIFACTS}/{PurePosixPath(declared).name}" in {
        entry.path for entry in reviewed.subject.contents.entries
    }
    acquired = before is not None and any(
        step.step == "acquire_source" and step.status == "completed" for step in before.steps
    )
    unmet = not acquired or declared is None or (args.basis == "bundled" and not bundled)
    if not unmet:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition")


def the_environment_is_certified_on_the_basis_asked(
    args: ReviewBuildExperimentEnvironmentArgs, comparison: ExperimentEnvironmentComparison
) -> bool:
    if args.basis == "bundled":
        return comparison.basis == "bundled"
    return comparison.basis == "independent"


def the_receipt_is_this_attempts(receipt: ReviewBuildExperimentEnvironmentReceipt, attempt: CompletedOperation) -> bool:
    return receipt.run_id == attempt.run_id


def the_certification_is_of_the_declared_environment(
    reviewed: Ree, receipt: ReviewBuildExperimentEnvironmentReceipt
) -> bool:
    return receipt.artifact_path == reviewed.subject.definition.experiment_environment.artifact_path


def a_rebuild_runs_the_declared_script(
    reviewed: Ree, receipt: ReviewBuildExperimentEnvironmentReceipt, comparison: ExperimentEnvironmentComparison
) -> bool:
    if comparison.basis != "independent":
        return True
    declared = reviewed.subject.definition.experiment_environment
    return (receipt.build_experiment_environment_script_path, receipt.build_experiment_environment_script_digest) == (
        declared.build_experiment_environment_script_path,
        declared.build_experiment_environment_script_digest,
    )


def the_comparison_observed_the_environment_certified(
    receipt: ReviewBuildExperimentEnvironmentReceipt, comparison: ExperimentEnvironmentComparison
) -> bool:
    return comparison.observed_artifact_digest == receipt.produced_artifact_digest


def the_reviewed_ree_built_the_environment_certified(
    reviewed: Ree, receipt: ReviewBuildExperimentEnvironmentReceipt
) -> bool:
    build = reviewed.subject.receipts.build_experiment_environment
    return build is not None and build.artifact_path == receipt.artifact_path


def the_review_expects_the_environment_the_author_built(
    build: BuildExperimentEnvironmentReceipt, comparison: ExperimentEnvironmentComparison
) -> bool:
    return comparison.expected_artifact_digest == build.produced_artifact_digest


def the_review_expects_the_sbom_the_author_generated(
    reviewed: Ree, comparison: ExperimentEnvironmentComparison
) -> bool:
    sbom = reviewed.subject.receipts.generate_sbom
    if sbom is None:
        return comparison.expected_sbom_digest is None
    return comparison.expected_sbom_digest == sbom.sbom_digest


def changes_only_the_certification(
    before: ReviewRecord, after: ReviewRecord, receipt: ReviewBuildExperimentEnvironmentReceipt
) -> bool:
    unchanged = {"receipts", "experiment_environment_comparison", "steps", "status", "failure", "updated_at"}
    certified = ReviewStepState(
        step="build_experiment_environment",
        status="completed",
        started_at=receipt.started_at,
        updated_at=receipt.finished_at,
    )
    return (
        after.model_dump(exclude=unchanged) == before.model_dump(exclude=unchanged)
        and after.receipts.model_dump(exclude={"build_experiment_environment"})
        == before.receipts.model_dump(exclude={"build_experiment_environment"})
        and certified in after.steps
        and [step for step in after.steps if step != certified]
        == [step for step in before.steps if step.step != "build_experiment_environment"]
    )


def a_certification_changes_only_its_evidence_its_environment_sboms_and_the_overlay(
    receipt: ReviewBuildExperimentEnvironmentReceipt, path: str
) -> bool:
    evidence = {
        REVIEW_RECORD,
        f"{RECEIPTS}/build_experiment_environment.json",
        f"{COMPARISONS}/build_experiment_environment.json",
        f"{RUNS}/{receipt.run_id}.receipt.json",
        f"{ARTIFACTS}/{SBOM}",
    }
    if path in evidence:
        return True
    if path.startswith(ENVIRONMENT_SBOMS_DIR):
        return True
    return path.startswith(f"{OVERLAY}/")


def the_result_reports_the_receipt_and_the_comparison(
    after: ReviewRecord,
    receipt: ReviewBuildExperimentEnvironmentReceipt,
    comparison: ExperimentEnvironmentComparison,
    outputs: ReviewBuildExperimentEnvironmentOutputs,
) -> bool:
    return outputs == ReviewBuildExperimentEnvironmentOutputs(
        review_id=after.review_id, receipt=receipt, comparison=comparison
    )


def check(
    attempt: CompletedOperation,
    before: ReviewRecord | None,
    after: ReviewRecord | None,
    changed: frozenset[str],
    reviewed: Ree,
) -> None:
    args = ReviewBuildExperimentEnvironmentCommand.model_validate(attempt.command).args
    if attempt.result.status != "succeeded":
        assert a_certification_is_refused_unless_the_source_is_reproduced_and_the_environment_held_on_the_basis_asked(
            before, reviewed, args, attempt
        )
        return
    outputs = ReviewBuildExperimentEnvironmentOutputs.model_validate(attempt.result.outputs)
    assert before is not None
    assert after is not None
    receipt, comparison = after.receipts.build_experiment_environment, after.experiment_environment_comparison
    assert receipt is not None
    assert comparison is not None
    assert the_environment_is_certified_on_the_basis_asked(args, comparison)
    assert the_receipt_is_this_attempts(receipt, attempt)
    assert the_certification_is_of_the_declared_environment(reviewed, receipt)
    assert a_rebuild_runs_the_declared_script(reviewed, receipt, comparison)
    assert the_comparison_observed_the_environment_certified(receipt, comparison)
    assert the_reviewed_ree_built_the_environment_certified(reviewed, receipt)
    build = reviewed.subject.receipts.build_experiment_environment
    assert build is not None
    assert the_review_expects_the_environment_the_author_built(build, comparison)
    assert the_review_expects_the_sbom_the_author_generated(reviewed, comparison)
    assert changes_only_the_certification(before, after, receipt)
    for path in changed:
        assert a_certification_changes_only_its_evidence_its_environment_sboms_and_the_overlay(receipt, path)
    assert the_result_reports_the_receipt_and_the_comparison(after, receipt, comparison, outputs)
