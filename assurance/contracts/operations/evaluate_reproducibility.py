from __future__ import annotations

from repo2ree_protocol.command import EvaluateReproducibilityArgs, EvaluateReproducibilityCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import EvaluateOutputs
from repo2ree_ree.layout import ARTIFACTS, REPRODUCIBILITY_REPORT
from repo2ree_ree.model import Ree
from repo2ree_ree.receipt import EvaluateReproducibilityReceipt

REPORT = f"{ARTIFACTS}/{REPRODUCIBILITY_REPORT}"


def an_evaluation_is_refused_unless_a_draft_has_its_source(before: Ree, attempt: CompletedOperation) -> bool:
    unmet = before.seal is not None or before.subject.receipts.acquire_source is None
    if not unmet:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition")


def a_failed_evaluation_changes_nothing(changed: frozenset[str]) -> bool:
    return not changed


def the_evaluation_is_current(ree: Ree, args: EvaluateReproducibilityArgs) -> bool:
    evaluation, acquired = ree.subject.receipts.evaluate_reproducibility, ree.subject.receipts.acquire_source
    return (
        evaluation is not None
        and acquired is not None
        and evaluation.snapshot_digest == acquired.snapshot_digest
        and evaluation.strict == args.strict
        and evaluation.report_path == REPORT
    )


def an_evaluation_is_left_as_it_is_only_when_current_and_not_asked_again(
    before: Ree, args: EvaluateReproducibilityArgs
) -> bool:
    return not args.again and the_evaluation_is_current(before, args)


def the_receipt_is_this_attempts(receipt: EvaluateReproducibilityReceipt, attempt: CompletedOperation) -> bool:
    return receipt.run_id == attempt.run_id


def changes_no_file_but_ree_json_and_the_report(changed: frozenset[str]) -> bool:
    return "ree.json" in changed and changed <= {"ree.json", REPORT}


def changes_only_the_evaluation_receipt(before: Ree, after: Ree) -> bool:
    evaluation = {"receipts": {"evaluate_reproducibility"}}
    return after.subject.model_dump(exclude=evaluation) == before.subject.model_dump(exclude=evaluation)


def the_result_reports_the_receipt(receipt: EvaluateReproducibilityReceipt, outputs: EvaluateOutputs) -> bool:
    return (
        outputs.dependency_count == receipt.dependency_count
        and outputs.manifest_count == receipt.manifest_count
        and outputs.dependency_level == receipt.dependency_level
        and outputs.environment_level == receipt.environment_level
        and outputs.machine_level == receipt.machine_level
    )


def check(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    args = EvaluateReproducibilityCommand.model_validate(attempt.command).args
    if attempt.result.status != "succeeded":
        assert an_evaluation_is_refused_unless_a_draft_has_its_source(before, attempt)
        assert a_failed_evaluation_changes_nothing(changed)
        return
    outputs = EvaluateOutputs.model_validate(attempt.result.outputs)
    receipt = after.subject.receipts.evaluate_reproducibility
    assert receipt is not None
    if not changed:
        assert an_evaluation_is_left_as_it_is_only_when_current_and_not_asked_again(before, args)
    else:
        assert the_receipt_is_this_attempts(receipt, attempt)
        assert changes_no_file_but_ree_json_and_the_report(changed)
        assert changes_only_the_evaluation_receipt(before, after)
    assert the_evaluation_is_current(after, args)
    assert the_result_reports_the_receipt(receipt, outputs)
