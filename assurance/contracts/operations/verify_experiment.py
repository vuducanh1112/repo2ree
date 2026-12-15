from __future__ import annotations

from basis import verification_basis_now, verification_basis_of

from repo2ree_protocol.command import VerifyExperimentArgs, VerifyExperimentCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import VerifyExperimentOutputs
from repo2ree_ree.layout import ARTIFACTS, ENVIRONMENT_SBOMS, FILE_ACCESSES
from repo2ree_ree.model import Ree
from repo2ree_ree.receipt import VerifyExperimentReceipt

ENVIRONMENT_SBOMS_DIR = f"{ARTIFACTS}/{ENVIRONMENT_SBOMS}/"
FILE_ACCESSES_DIR = f"{ARTIFACTS}/{FILE_ACCESSES}/"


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
        or run.run.produced_output_digest is None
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
    verification = ree.subject.receipts.verifications.get(name)
    return (
        verification is not None
        and verification.experiment_name == name
        and verification_basis_of(verification) == verification_basis_now(ree, name)
    )


def a_verification_is_left_as_it_is_only_when_current_and_not_asked_again(
    before: Ree, args: VerifyExperimentArgs
) -> bool:
    return not args.again and the_verification_is_current(before, args.experiment_name)


def the_receipt_is_this_attempts(receipt: VerifyExperimentReceipt, attempt: CompletedOperation) -> bool:
    return receipt.run_id == attempt.run_id


def changes_ree_json(changed: frozenset[str]) -> bool:
    return "ree.json" in changed


def a_changed_file_is_ree_json_or_observed_evidence(path: str) -> bool:
    if path == "ree.json":
        return True
    return path.startswith((ENVIRONMENT_SBOMS_DIR, FILE_ACCESSES_DIR))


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
        assert changes_ree_json(changed)
        for path in changed:
            assert a_changed_file_is_ree_json_or_observed_evidence(path)
        assert changes_only_this_experiments_verification(before, after, args)
    assert the_verification_is_current(after, args.experiment_name)
    assert the_result_reports_a_pass_and_the_receipt(receipt, outputs)
