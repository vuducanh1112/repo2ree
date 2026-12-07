from __future__ import annotations

from collections.abc import Mapping
from typing import get_args

from evidence_invariants import Held

from repo2ree_ree.review import (
    ExperimentComparison,
    ExperimentEnvironmentComparison,
    ExperimentVerification,
    ReviewRecord,
    ReviewStatus,
    ReviewStepKey,
    SourceComparison,
)
from repo2ree_ree.signature import REVIEW_PREDICATE_TYPE, review_signature_path, signed_statement


def a_review_stands_as_its_least_settled_step(review: ReviewRecord) -> bool:
    present = {step.status for step in review.steps}
    least_settled: tuple[ReviewStatus, ...] = ("running", "failed", "canceled", "completed")
    return review.status == next((status for status in least_settled if status in present), "running")


def a_review_reports_its_latest_failure(review: ReviewRecord) -> bool:
    failed = [step for step in review.steps if step.failure]
    if not failed:
        return review.failure is None
    return review.failure == max(failed, key=lambda step: step.updated_at).failure


def every_step_is_recorded_once_in_order(review: ReviewRecord) -> bool:
    order = get_args(ReviewStepKey)
    recorded = [step.step for step in review.steps]
    return recorded == sorted(set(recorded), key=order.index)


def every_verdict_has_its_receipt(review: ReviewRecord) -> bool:
    receipts = review.receipts
    return (
        (review.source_comparison is None) == (receipts.acquire_source is None)
        and (review.experiment_environment_comparison is None) == (receipts.build_experiment_environment is None)
        and (review.activation_outcome is None) == (receipts.activate_experiment_environment is None)
        and [comparison.experiment_name for comparison in review.experiment_comparisons]
        == sorted(
            {receipt.experiment_name for receipt in receipts.experiments}
            | {receipt.experiment_name for receipt in receipts.verifications}
        )
    )


def the_source_is_identical_only_when_observed_as_expected(comparison: SourceComparison | None) -> bool:
    if comparison is None:
        return True
    expected, observed = comparison.expected_swhid, comparison.observed_swhid
    commit_differs = comparison.expected_revision is not None and (
        comparison.history_failure is not None or comparison.observed_revision != comparison.expected_revision
    )
    if comparison.lfs_failure is not None:
        judged = "different"
    elif expected is None or observed is None:
        judged = "inconclusive"
    elif expected != observed or commit_differs:
        judged = "different"
    else:
        judged = "identical"
    return comparison.verdict == judged


def the_environment_is_judged_by_its_digest_then_by_its_packages(
    comparison: ExperimentEnvironmentComparison | None,
) -> bool:
    if comparison is None:
        return True
    expected = comparison.expected_artifact_digest
    decisive = comparison.missing_count + comparison.extra_count + comparison.version_mismatch_count
    if expected and expected == comparison.observed_artifact_digest:
        judged = "identical"
    elif comparison.expected_package_total == 0 or comparison.observed_package_total == 0:
        judged = "inconclusive"
    elif decisive == 0:
        judged = "equivalent"
    else:
        judged = "different"
    return comparison.verdict == judged


def every_package_count_counts_its_packages(comparison: ExperimentEnvironmentComparison | None) -> bool:
    if comparison is None:
        return True
    return (
        comparison.missing_count == len(comparison.missing)
        and comparison.extra_count == len(comparison.extra)
        and comparison.version_mismatch_count == len(comparison.version_mismatches)
        and comparison.advisory_count == len(comparison.advisory)
    )


def a_verification_holds_only_when_the_authors_script_accepts_the_authors_claim(
    verification: ExperimentVerification,
) -> bool:
    claimed = verification.expected_verify_script_digest
    if (
        claimed is None
        or claimed != verification.verify_script_digest
        or verification.expected_output_digest is None
        or (
            verification.outputs_basis == "bundled"
            and verification.expected_output_digest != verification.verified_output_digest
        )
    ):
        judged = "inconclusive"
    elif verification.exit_code == 0:
        judged = "holds"
    else:
        judged = "fails"
    return verification.verdict == judged


def an_experiment_is_judged_by_its_run_then_by_its_verification(comparison: ExperimentComparison) -> bool:
    activation, verification = (
        comparison.expected_activate_experiment_environment_script_digest,
        comparison.verification,
    )
    same_outputs = (
        comparison.expected_output_digest is not None
        and comparison.expected_output_digest == comparison.observed_output_digest
    )
    if (
        activation is None
        or activation != comparison.activate_experiment_environment_script_digest
        or comparison.run_exit_code is None
    ):
        judged = "inconclusive"
    elif comparison.run_exit_code != 0:
        judged = "different"
    elif (verification is None or verification.outputs_basis != "independent") and same_outputs:
        judged = "identical"
    elif verification is None or verification.outputs_basis != "independent":
        judged = "unverified"
    elif verification.verdict == "fails":
        judged = "different"
    elif same_outputs:
        judged = "identical"
    elif verification.verdict == "holds":
        judged = "reproduced"
    else:
        judged = "inconclusive"
    return comparison.verdict == judged


def check_review(review: ReviewRecord) -> None:
    assert a_review_stands_as_its_least_settled_step(review)
    assert a_review_reports_its_latest_failure(review)
    assert every_step_is_recorded_once_in_order(review)
    assert every_verdict_has_its_receipt(review)
    assert the_source_is_identical_only_when_observed_as_expected(review.source_comparison)
    assert the_environment_is_judged_by_its_digest_then_by_its_packages(review.experiment_environment_comparison)
    assert every_package_count_counts_its_packages(review.experiment_environment_comparison)
    for comparison in review.experiment_comparisons:
        assert an_experiment_is_judged_by_its_run_then_by_its_verification(comparison)
        if comparison.verification is not None:
            assert a_verification_holds_only_when_the_authors_script_accepts_the_authors_claim(comparison.verification)


def a_review_signature_is_committed_to_git(signature: Held) -> bool:
    return signature.content is not None


def the_review_signature_signs_the_review_of_its_seal(review: ReviewRecord, content: bytes) -> bool:
    statement = signed_statement(content)
    return (
        review.subject.ree_digest is not None
        and str(review.subject.ree_digest) in statement.digests
        and statement.predicate_type == REVIEW_PREDICATE_TYPE
        and ReviewRecord.model_validate(statement.predicate) == review
    )


def check_review_evidence(review: ReviewRecord, files: Mapping[str, Held]) -> None:
    signature = files.get(review_signature_path())
    if signature is None:
        return
    assert a_review_signature_is_committed_to_git(signature)
    if signature.content is not None:
        assert the_review_signature_signs_the_review_of_its_seal(review, signature.content)
