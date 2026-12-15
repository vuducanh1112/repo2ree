from __future__ import annotations

from basis import freeze_basis_now, freeze_basis_of
from evidence_invariants import FROZEN_MANIFEST, FROZEN_ROOT

from repo2ree_protocol.command import FreezeWorkingEnvironmentArgs, FreezeWorkingEnvironmentCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import FreezeWorkingEnvironmentOutputs
from repo2ree_ree.model import Ree
from repo2ree_ree.receipt import FreezeWorkingEnvironmentReceipt


def a_freeze_is_refused_unless_a_draft_has_a_list_to_take(before: Ree, attempt: CompletedOperation) -> bool:
    if before.seal is None and freeze_basis_now(before):
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category == "precondition"


def a_failed_freeze_changes_nothing(changed: frozenset[str]) -> bool:
    return not changed


def the_freeze_took_every_list_the_steps_kept(ree: Ree) -> bool:
    receipt = ree.subject.receipts.freeze_working_environment
    return receipt is not None and freeze_basis_of(receipt) == freeze_basis_now(ree)


def a_freeze_is_left_as_it_is_only_when_current_and_not_asked_again(
    before: Ree, args: FreezeWorkingEnvironmentArgs
) -> bool:
    return not args.again and the_freeze_took_every_list_the_steps_kept(before)


def the_receipt_is_this_attempts(receipt: FreezeWorkingEnvironmentReceipt, attempt: CompletedOperation) -> bool:
    return receipt.run_id == attempt.run_id


def changes_no_file_but_ree_json_and_the_frozen_root(changed: frozenset[str]) -> bool:
    return "ree.json" in changed and changed <= {"ree.json", FROZEN_MANIFEST, FROZEN_ROOT}


def changes_only_the_freeze_receipt(before: Ree, after: Ree) -> bool:
    frozen = {"receipts": {"freeze_working_environment"}}
    return after.subject.model_dump(exclude=frozen) == before.subject.model_dump(exclude=frozen)


def the_result_reports_the_receipt(
    receipt: FreezeWorkingEnvironmentReceipt, outputs: FreezeWorkingEnvironmentOutputs
) -> bool:
    return outputs == FreezeWorkingEnvironmentOutputs(
        root_relative_path=FROZEN_ROOT, manifest_relative_path=FROZEN_MANIFEST, receipt=receipt
    )


def check(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    args = FreezeWorkingEnvironmentCommand.model_validate(attempt.command).args
    if attempt.result.status != "succeeded":
        assert a_freeze_is_refused_unless_a_draft_has_a_list_to_take(before, attempt)
        assert a_failed_freeze_changes_nothing(changed)
        return
    outputs = FreezeWorkingEnvironmentOutputs.model_validate(attempt.result.outputs)
    receipt = after.subject.receipts.freeze_working_environment
    assert receipt is not None
    if not changed:
        assert a_freeze_is_left_as_it_is_only_when_current_and_not_asked_again(before, args)
    else:
        assert the_receipt_is_this_attempts(receipt, attempt)
        assert changes_no_file_but_ree_json_and_the_frozen_root(changed)
        assert changes_only_the_freeze_receipt(before, after)
    assert the_freeze_took_every_list_the_steps_kept(after)
    assert the_result_reports_the_receipt(receipt, outputs)
