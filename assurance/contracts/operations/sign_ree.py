from __future__ import annotations

from repo2ree_protocol.command import SignReeArgs, SignReeCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import SignOutputs
from repo2ree_ree.model import Ree, ReeSeal
from repo2ree_ree.signature import signature_path


def a_signature_is_refused_unless_the_ree_is_sealed(before: Ree, attempt: CompletedOperation) -> bool:
    if before.seal is not None:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition")


def a_failed_signature_changes_nothing(changed: frozenset[str]) -> bool:
    return not changed


def a_signature_leaves_the_ree_as_it_is(before: Ree, after: Ree) -> bool:
    return after == before


def changes_no_file_but_the_claims_signature(args: SignReeArgs, changed: frozenset[str]) -> bool:
    return changed <= {signature_path(args.claim)}


def the_result_reports_the_signature(seal: ReeSeal, args: SignReeArgs, outputs: SignOutputs) -> bool:
    return outputs == SignOutputs(claim=args.claim, path=signature_path(args.claim), ree_digest=seal.ree_digest)


def check(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    args = SignReeCommand.model_validate(attempt.command).args
    if attempt.result.status != "succeeded":
        assert a_signature_is_refused_unless_the_ree_is_sealed(before, attempt)
        assert a_failed_signature_changes_nothing(changed)
        return
    outputs = SignOutputs.model_validate(attempt.result.outputs)
    assert after.seal is not None
    assert a_signature_leaves_the_ree_as_it_is(before, after)
    assert changes_no_file_but_the_claims_signature(args, changed)
    assert the_result_reports_the_signature(after.seal, args, outputs)
