from __future__ import annotations

from repo2ree_protocol.command import ReviewVerifyExperimentArgs, ReviewVerifyExperimentCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import ReviewVerifyExperimentOutputs
from repo2ree_ree.layout import (
    ARTIFACTS,
    COMPARISONS,
    ENVIRONMENT_SBOMS,
    EXPERIMENTS,
    RECEIPTS,
    RESULTS,
    REVIEW_RECORD,
    RUNS,
    VERIFICATIONS,
)
from repo2ree_ree.model import Ree
from repo2ree_ree.reserved_paths import experiment_slug
from repo2ree_ree.review import ExperimentComparison, ReviewRecord, ReviewStepState, ReviewVerifyExperimentReceipt

ENVIRONMENT_SBOMS_DIR = f"{ARTIFACTS}/{ENVIRONMENT_SBOMS}/"


def a_check_is_refused_unless_the_outputs_asked_for_are_kept(
    before: ReviewRecord | None, reviewed: Ree, args: ReviewVerifyExperimentArgs, attempt: CompletedOperation
) -> bool:
    name = args.experiment_name
    experiment = next((e for e in reviewed.subject.definition.experiments if e.name == name), None)
    if before is not None:
        earlier = next((c for c in before.experiment_comparisons if c.experiment_name == name), None)
    else:
        earlier = None
    reproduced = earlier is not None and earlier.run_exit_code is not None
    shipped = any(entry.path.startswith(f"{RESULTS}/{name}/") for entry in reviewed.subject.contents.entries)
    if args.outputs == "bundled":
        kept = not reproduced and shipped
    else:
        kept = earlier is not None and earlier.run_exit_code == 0 and earlier.observed_output_digest is not None
    admitted = (
        before is not None
        and any(step.step == "acquire_source" and step.status == "completed" for step in before.steps)
        and experiment is not None
        and bool(experiment.output_paths)
        and bool(kept)
    )
    if admitted:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition")


def the_receipt_is_this_attempts(receipt: ReviewVerifyExperimentReceipt, attempt: CompletedOperation) -> bool:
    return receipt.run_id == attempt.run_id


def the_check_runs_the_declared_verify_script_on_the_outputs_asked_for(
    reviewed: Ree, args: ReviewVerifyExperimentArgs, receipt: ReviewVerifyExperimentReceipt
) -> bool:
    experiment = next(e for e in reviewed.subject.definition.experiments if e.name == receipt.experiment_name)
    return receipt.outputs_basis == args.outputs and receipt.verify_script_path == experiment.verify_script_path


def an_independent_check_verifies_the_outputs_the_review_kept(
    before: ReviewRecord, args: ReviewVerifyExperimentArgs, receipt: ReviewVerifyExperimentReceipt
) -> bool:
    if args.outputs == "bundled":
        return True
    earlier = next((c for c in before.experiment_comparisons if c.experiment_name == receipt.experiment_name), None)
    return earlier is not None and receipt.verified_output_digest == earlier.observed_output_digest


def the_review_expects_the_verification_the_author_kept(
    reviewed: Ree, receipt: ReviewVerifyExperimentReceipt, comparison: ExperimentComparison
) -> bool:
    author = reviewed.subject.receipts.verifications.get(receipt.experiment_name)
    verification = comparison.verification
    if author is None:
        return verification is not None and (
            verification.expected_verify_script_digest,
            verification.expected_output_digest,
        ) == (None, None)
    return verification is not None and (
        verification.expected_verify_script_digest,
        verification.expected_output_digest,
    ) == (author.verify_script_digest, author.verified_output_digest)


def the_comparison_records_the_check(receipt: ReviewVerifyExperimentReceipt, comparison: ExperimentComparison) -> bool:
    verification = comparison.verification
    return (
        verification is not None
        and verification.outputs_basis == receipt.outputs_basis
        and verification.verify_script_path == receipt.verify_script_path
        and verification.verify_script_digest == receipt.verify_script_digest
        and verification.verified_output_digest == receipt.verified_output_digest
        and verification.exit_code == receipt.exit_code
    )


def a_check_changes_no_part_of_the_reproduction(before: ReviewRecord, comparison: ExperimentComparison) -> bool:
    earlier = next((c for c in before.experiment_comparisons if c.experiment_name == comparison.experiment_name), None)
    if earlier is None:
        return True
    unjudged = {"verdict", "verification"}
    return comparison.model_dump(exclude=unjudged) == earlier.model_dump(exclude=unjudged)


def changes_only_this_experiments_verification(
    before: ReviewRecord, after: ReviewRecord, receipt: ReviewVerifyExperimentReceipt
) -> bool:
    name = receipt.experiment_name
    unchanged = {"receipts", "experiment_comparisons", "steps", "status", "failure", "updated_at"}
    verified = ReviewStepState(
        step="verifications", status="completed", started_at=receipt.started_at, updated_at=receipt.finished_at
    )
    return (
        after.model_dump(exclude=unchanged) == before.model_dump(exclude=unchanged)
        and after.receipts.model_dump(exclude={"verifications"})
        == before.receipts.model_dump(exclude={"verifications"})
        and [r for r in after.receipts.verifications if r.experiment_name != name]
        == [r for r in before.receipts.verifications if r.experiment_name != name]
        and [c for c in after.experiment_comparisons if c.experiment_name != name]
        == [c for c in before.experiment_comparisons if c.experiment_name != name]
        and verified in after.steps
        and [step for step in after.steps if step != verified]
        == [step for step in before.steps if step.step != "verifications"]
    )


def a_changed_file_is_this_experiments_verification_or_an_environment_sbom(
    receipt: ReviewVerifyExperimentReceipt, path: str
) -> bool:
    if path.startswith(ENVIRONMENT_SBOMS_DIR):
        return True
    slug = experiment_slug(receipt.experiment_name)
    return path in {
        REVIEW_RECORD,
        f"{RECEIPTS}/{VERIFICATIONS}/{slug}.json",
        f"{COMPARISONS}/{EXPERIMENTS}/{slug}.json",
        f"{RUNS}/{receipt.run_id}.receipt.json",
    }


def the_result_reports_the_receipt_and_the_comparison(
    after: ReviewRecord,
    receipt: ReviewVerifyExperimentReceipt,
    comparison: ExperimentComparison,
    outputs: ReviewVerifyExperimentOutputs,
) -> bool:
    return outputs == ReviewVerifyExperimentOutputs(
        review_id=after.review_id, experiment_name=receipt.experiment_name, receipt=receipt, comparison=comparison
    )


def check(
    attempt: CompletedOperation,
    before: ReviewRecord | None,
    after: ReviewRecord | None,
    changed: frozenset[str],
    reviewed: Ree,
) -> None:
    args = ReviewVerifyExperimentCommand.model_validate(attempt.command).args
    if attempt.result.status != "succeeded":
        assert a_check_is_refused_unless_the_outputs_asked_for_are_kept(before, reviewed, args, attempt)
        return
    outputs = ReviewVerifyExperimentOutputs.model_validate(attempt.result.outputs)
    assert before is not None
    assert after is not None
    receipt = next((r for r in after.receipts.verifications if r.experiment_name == args.experiment_name), None)
    comparison = next((c for c in after.experiment_comparisons if c.experiment_name == args.experiment_name), None)
    assert receipt is not None
    assert comparison is not None
    assert the_receipt_is_this_attempts(receipt, attempt)
    assert the_check_runs_the_declared_verify_script_on_the_outputs_asked_for(reviewed, args, receipt)
    assert an_independent_check_verifies_the_outputs_the_review_kept(before, args, receipt)
    assert the_comparison_records_the_check(receipt, comparison)
    assert the_review_expects_the_verification_the_author_kept(reviewed, receipt, comparison)
    assert a_check_changes_no_part_of_the_reproduction(before, comparison)
    assert changes_only_this_experiments_verification(before, after, receipt)
    for path in changed:
        assert a_changed_file_is_this_experiments_verification_or_an_environment_sbom(receipt, path)
    assert the_result_reports_the_receipt_and_the_comparison(after, receipt, comparison, outputs)
