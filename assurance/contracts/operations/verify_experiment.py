from __future__ import annotations

from repo2ree_protocol.command import VerifyExperimentArgs, VerifyExperimentCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import VerifyExperimentOutputs
from repo2ree_ree.model import Ree
from repo2ree_ree.receipt import VerifyExperimentReceipt


def a_verification_is_refused_unless_a_draft_has_outputs_kept_by_a_run(
    before: Ree, args: VerifyExperimentArgs, attempt: CompletedOperation
) -> bool:
    experiment = next((e for e in before.subject.definition.experiments if e.name == args.experiment_name), None)
    run = before.subject.receipts.experiments.get(args.experiment_name)
    unmet = (
        before.seal is not None
        or experiment is None
        or not experiment.output_paths
        or run is None
        or run.produced_output_digest is None
    )
    if not unmet:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition")


def a_failed_verification_changes_nothing(changed: frozenset[str]) -> bool:
    return not changed


def a_failed_verification_reports_a_fail_without_a_receipt(
    args: VerifyExperimentArgs, attempt: CompletedOperation
) -> bool:
    if not attempt.result.outputs:
        return True
    outputs = VerifyExperimentOutputs.model_validate(attempt.result.outputs)
    return outputs.experiment_name == args.experiment_name and outputs.verdict == "fail" and outputs.receipt is None


def the_verification_is_current(ree: Ree, name: str) -> bool:
    declared, receipts = ree.subject.definition, ree.subject.receipts
    verification, run, acquired = (
        receipts.verifications.get(name),
        receipts.experiments.get(name),
        receipts.acquire_source,
    )
    experiment = next((experiment for experiment in declared.experiments if experiment.name == name), None)
    return (
        verification is not None
        and run is not None
        and acquired is not None
        and experiment is not None
        and verification.experiment_name == name
        and verification.snapshot_digest == acquired.snapshot_digest
        and verification.verified_output_digest == run.produced_output_digest
        and verification.verify_script_digest == experiment.verify_script_digest
        and verification.launch_script_digest == declared.launch.launch_script_digest
    )


def a_verification_is_left_as_it_is_only_when_current_and_not_asked_again(
    before: Ree, args: VerifyExperimentArgs
) -> bool:
    return not args.again and the_verification_is_current(before, args.experiment_name)


def the_receipt_is_this_attempts(receipt: VerifyExperimentReceipt, attempt: CompletedOperation) -> bool:
    return receipt.run_id == attempt.run_id


def changes_no_file_but_ree_json(changed: frozenset[str]) -> bool:
    return changed == {"ree.json"}


def changes_only_this_experiments_verification(before: Ree, after: Ree, args: VerifyExperimentArgs) -> bool:
    verification = {"receipts": {"verifications": {args.experiment_name}}}
    return after.subject.model_dump(exclude=verification) == before.subject.model_dump(exclude=verification)


def the_result_reports_a_pass_and_the_receipt(
    receipt: VerifyExperimentReceipt, outputs: VerifyExperimentOutputs
) -> bool:
    return outputs == VerifyExperimentOutputs(
        experiment_name=receipt.experiment_name, exit_code=0, verdict="pass", receipt=receipt
    )


def check(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    args = VerifyExperimentCommand.model_validate(attempt.command).args
    if attempt.result.status != "succeeded":
        assert a_verification_is_refused_unless_a_draft_has_outputs_kept_by_a_run(before, args, attempt)
        assert a_failed_verification_changes_nothing(changed)
        assert a_failed_verification_reports_a_fail_without_a_receipt(args, attempt)
        return
    outputs = VerifyExperimentOutputs.model_validate(attempt.result.outputs)
    receipt = after.subject.receipts.verifications.get(args.experiment_name)
    assert receipt is not None
    if not changed:
        assert a_verification_is_left_as_it_is_only_when_current_and_not_asked_again(before, args)
    else:
        assert the_receipt_is_this_attempts(receipt, attempt)
        assert changes_no_file_but_ree_json(changed)
        assert changes_only_this_experiments_verification(before, after, args)
    assert the_verification_is_current(after, args.experiment_name)
    assert the_result_reports_a_pass_and_the_receipt(receipt, outputs)
