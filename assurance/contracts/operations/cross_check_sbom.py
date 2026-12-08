from __future__ import annotations

from basis import evaluation_basis_now, evaluation_basis_of, sbom_basis_now, sbom_basis_of

from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import CrossCheckSbomOutputs
from repo2ree_ree.layout import ARTIFACTS, REPRODUCIBILITY_REPORT, SBOM
from repo2ree_ree.model import Ree
from repo2ree_ree.receipt import CrossCheckSbomReceipt
from repo2ree_ree.reproducibility import SbomCrossCheckSummary


def a_cross_check_is_refused_unless_a_draft_has_a_current_evaluation_and_sbom(
    before: Ree, attempt: CompletedOperation
) -> bool:
    evaluation, sbom = before.subject.receipts.evaluate_reproducibility, before.subject.receipts.generate_sbom
    evaluation_current = evaluation is not None and evaluation_basis_of(evaluation) == evaluation_basis_now(before)
    sbom_current = sbom is not None and sbom_basis_of(sbom) == sbom_basis_now(before)
    unmet = before.seal is not None or not evaluation_current or not sbom_current
    if not unmet:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition")


def a_failed_cross_check_changes_nothing(changed: frozenset[str]) -> bool:
    return not changed


def the_receipt_is_this_attempts(receipt: CrossCheckSbomReceipt, attempt: CompletedOperation) -> bool:
    return receipt.run_id == attempt.run_id


def changes_no_file_but_ree_json(changed: frozenset[str]) -> bool:
    return changed == {"ree.json"}


def changes_only_the_cross_check_receipt(before: Ree, after: Ree) -> bool:
    cross_check = {"receipts": {"cross_check_sbom"}}
    return after.subject.model_dump(exclude=cross_check) == before.subject.model_dump(exclude=cross_check)


def the_cross_check_checked_the_current_sbom_and_report(after: Ree, receipt: CrossCheckSbomReceipt) -> bool:
    sbom, evaluation = after.subject.receipts.generate_sbom, after.subject.receipts.evaluate_reproducibility
    return (
        sbom is not None
        and evaluation is not None
        and receipt.sbom_digest == sbom.sbom_digest
        and receipt.report_digest == evaluation.report_digest
    )


def the_result_reports_the_receipt(receipt: CrossCheckSbomReceipt, outputs: CrossCheckSbomOutputs) -> bool:
    summary = SbomCrossCheckSummary.model_validate(outputs.cross_check)
    return (
        outputs.report_relative_path == REPRODUCIBILITY_REPORT
        and outputs.sbom_relative_path == f"{ARTIFACTS}/{SBOM}"
        and outputs.receipt == receipt
        and summary.sbom_digest == receipt.sbom_digest
        and summary.declared_direct_total == receipt.declared_direct_total
        and summary.observed_matched == receipt.observed_matched
        and summary.version_mismatches == receipt.version_mismatches
        and summary.undeclared_same_ecosystem == receipt.undeclared_same_ecosystem
        and summary.observed_total == receipt.observed_total
    )


def check(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    if attempt.result.status != "succeeded":
        assert a_cross_check_is_refused_unless_a_draft_has_a_current_evaluation_and_sbom(before, attempt)
        assert a_failed_cross_check_changes_nothing(changed)
        return
    outputs = CrossCheckSbomOutputs.model_validate(attempt.result.outputs)
    receipt = after.subject.receipts.cross_check_sbom
    assert receipt is not None
    assert the_receipt_is_this_attempts(receipt, attempt)
    assert changes_no_file_but_ree_json(changed)
    assert changes_only_the_cross_check_receipt(before, after)
    assert the_cross_check_checked_the_current_sbom_and_report(after, receipt)
    assert the_result_reports_the_receipt(receipt, outputs)
