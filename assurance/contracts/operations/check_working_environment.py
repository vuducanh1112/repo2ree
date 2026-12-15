from __future__ import annotations

from basis import check_basis_now, check_basis_of

from repo2ree_protocol.command import CheckWorkingEnvironmentArgs, CheckWorkingEnvironmentCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import RunnableOperationOutputs
from repo2ree_ree.layout import ARTIFACTS, ENVIRONMENT_SBOMS, FILE_ACCESSES
from repo2ree_ree.model import Ree
from repo2ree_ree.receipt import CheckWorkingEnvironmentReceipt

ENVIRONMENT_SBOMS_DIR = f"{ARTIFACTS}/{ENVIRONMENT_SBOMS}/"
FILE_ACCESSES_DIR = f"{ARTIFACTS}/{FILE_ACCESSES}/"


def a_check_is_refused_unless_the_ree_is_a_draft(before: Ree, attempt: CompletedOperation) -> bool:
    if before.seal is None:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition")


def a_failed_check_changes_nothing(changed: frozenset[str]) -> bool:
    return not changed


def a_failed_check_reports_no_receipt(attempt: CompletedOperation) -> bool:
    if not attempt.result.outputs:
        return True
    outputs = RunnableOperationOutputs.model_validate(attempt.result.outputs)
    return outputs.subject_name == "working environment" and outputs.receipt is None


def the_check_is_current(ree: Ree) -> bool:
    check = ree.subject.receipts.check_working_environment
    return check is not None and check_basis_of(check) == check_basis_now(ree)


def a_check_is_left_as_it_is_only_when_current_and_not_asked_again(
    before: Ree, args: CheckWorkingEnvironmentArgs
) -> bool:
    return not args.again and the_check_is_current(before)


def the_receipt_is_this_attempts(receipt: CheckWorkingEnvironmentReceipt, attempt: CompletedOperation) -> bool:
    return receipt.run_id == attempt.run_id


def changes_ree_json(changed: frozenset[str]) -> bool:
    return "ree.json" in changed


def a_changed_file_is_ree_json_or_observed_evidence(path: str) -> bool:
    if path == "ree.json":
        return True
    return path.startswith((ENVIRONMENT_SBOMS_DIR, FILE_ACCESSES_DIR))


def changes_only_the_check_receipt(before: Ree, after: Ree) -> bool:
    check = {"receipts": {"check_working_environment"}}
    return after.subject.model_dump(exclude=check) == before.subject.model_dump(exclude=check)


def the_result_reports_the_receipt(receipt: CheckWorkingEnvironmentReceipt, outputs: RunnableOperationOutputs) -> bool:
    return outputs == RunnableOperationOutputs(subject_name="working environment", exit_code=0, receipt=receipt)


def check(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    args = CheckWorkingEnvironmentCommand.model_validate(attempt.command).args
    if attempt.result.status != "succeeded":
        assert a_check_is_refused_unless_the_ree_is_a_draft(before, attempt)
        assert a_failed_check_changes_nothing(changed)
        assert a_failed_check_reports_no_receipt(attempt)
        return
    outputs = RunnableOperationOutputs.model_validate(attempt.result.outputs)
    receipt = after.subject.receipts.check_working_environment
    assert receipt is not None
    if not changed:
        assert a_check_is_left_as_it_is_only_when_current_and_not_asked_again(before, args)
    else:
        assert the_receipt_is_this_attempts(receipt, attempt)
        assert changes_ree_json(changed)
        for path in changed:
            assert a_changed_file_is_ree_json_or_observed_evidence(path)
        assert changes_only_the_check_receipt(before, after)
    assert the_check_is_current(after)
    assert the_result_reports_the_receipt(receipt, outputs)
