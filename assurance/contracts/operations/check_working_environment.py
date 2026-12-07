from __future__ import annotations

from repo2ree_protocol.command import CheckWorkingEnvironmentArgs, CheckWorkingEnvironmentCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import RunnableOperationOutputs
from repo2ree_ree.model import Ree
from repo2ree_ree.receipt import CheckWorkingEnvironmentReceipt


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
    declared, check = ree.subject.definition, ree.subject.receipts.check_working_environment
    return (
        check is not None
        and check.check_working_environment_script_digest
        == declared.check_working_environment.check_working_environment_script_digest
        and check.launch_script_digest == declared.launch.launch_script_digest
    )


def a_check_is_left_as_it_is_only_when_current_and_not_asked_again(
    before: Ree, args: CheckWorkingEnvironmentArgs
) -> bool:
    return not args.again and the_check_is_current(before)


def the_receipt_is_this_attempts(receipt: CheckWorkingEnvironmentReceipt, attempt: CompletedOperation) -> bool:
    return receipt.run_id == attempt.run_id


def changes_no_file_but_ree_json(changed: frozenset[str]) -> bool:
    return changed == {"ree.json"}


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
        assert changes_no_file_but_ree_json(changed)
        assert changes_only_the_check_receipt(before, after)
    assert the_check_is_current(after)
    assert the_result_reports_the_receipt(receipt, outputs)
