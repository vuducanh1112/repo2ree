from __future__ import annotations

import re

from repo2ree_protocol.command import AcquireSourceArgs, AcquireSourceCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import AcquireSourceOutputs
from repo2ree_ree.model import Ree, SourceDefinition
from repo2ree_ree.primitives import SourceHistory
from repo2ree_ree.receipt import AcquireSourceReceipt


def an_acquisition_is_refused_unless_a_draft_asks_for_its_declared_source_once(
    before: Ree, args: AcquireSourceArgs, attempt: CompletedOperation
) -> bool:
    declared, held = before.subject.definition.source, before.subject.receipts.acquire_source
    unmet = (
        before.seal is not None
        or (held is not None and args.mode != "download")
        or (declared is not None and not declares_the_requested_source(declared, args))
    )
    if not unmet:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition")


def the_ree_is_a_draft(ree: Ree) -> bool:
    return ree.seal is None


def a_repeat_is_a_download(args: AcquireSourceArgs) -> bool:
    return args.mode == "download"


def a_repeat_changes_nothing(changed: frozenset[str]) -> bool:
    return not changed


def changes_no_file_but_ree_json_and_the_acquire_script(changed: frozenset[str]) -> bool:
    return changed <= {"ree.json", "acquire_source.sh"}


def changes_only_the_source(before: Ree, after: Ree) -> bool:
    source = {"subject": {"definition": {"source"}, "receipts": {"acquire_source"}}}
    return after.model_dump(exclude=source) == before.model_dump(exclude=source)


def declares_the_requested_source(source: SourceDefinition, args: AcquireSourceArgs) -> bool:
    if args.mode == "upload":
        return source.origin_url is None and source.history is None
    if args.revision:
        requested_ref: str | None = args.revision
    else:
        requested_ref = None
    if args.source_type != "git":
        history: SourceHistory | None = None
    elif args.history is None:
        history = "full"
    else:
        history = args.history
    return (source.origin_url, source.source_type, source.requested_ref, source.history) == (
        args.origin_url,
        args.source_type,
        requested_ref,
        history,
    )


def keeps_a_declared_source(before: Ree, source: SourceDefinition) -> bool:
    return before.subject.definition.source in (None, source)


def the_receipt_is_this_attempts(receipt: AcquireSourceReceipt, attempt: CompletedOperation) -> bool:
    return receipt.run_id == attempt.run_id


def a_pinned_commit_is_the_one_acquired(receipt: AcquireSourceReceipt, args: AcquireSourceArgs) -> bool:
    pinned = args.revision.lower()
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", pinned):
        return True
    return receipt.resolved_revision == pinned


def a_tip_request_records_the_tip(receipt: AcquireSourceReceipt, args: AcquireSourceArgs) -> bool:
    if args.history != "tip":
        return True
    return receipt.history == "tip"


def the_result_reports_the_receipt(
    receipt: AcquireSourceReceipt, args: AcquireSourceArgs, outputs: AcquireSourceOutputs
) -> bool:
    acquired = AcquireSourceOutputs(
        mode=args.mode,
        origin_url=receipt.origin_url,
        source_type=receipt.source_type,
        requested_ref=receipt.requested_ref,
        resolved_revision=receipt.resolved_revision,
        history=receipt.history,
        snapshot_digest=receipt.snapshot_digest,
        swhid=receipt.observed_swhid,
    )
    if args.mode == "download":
        return outputs == acquired
    return outputs == acquired.model_copy(update={"upload_token": args.upload_token, "archive_name": args.archive_name})


def check(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    args = AcquireSourceCommand.model_validate(attempt.command).args
    if attempt.result.status != "succeeded":
        assert an_acquisition_is_refused_unless_a_draft_asks_for_its_declared_source_once(before, args, attempt)
        return
    outputs = AcquireSourceOutputs.model_validate(attempt.result.outputs)
    assert the_ree_is_a_draft(before)
    if before.subject.receipts.acquire_source is not None:
        assert a_repeat_is_a_download(args)
        assert a_repeat_changes_nothing(changed)
        return
    source, receipt = after.subject.definition.source, after.subject.receipts.acquire_source
    assert source is not None
    assert receipt is not None
    assert changes_no_file_but_ree_json_and_the_acquire_script(changed)
    assert changes_only_the_source(before, after)
    assert declares_the_requested_source(source, args)
    assert keeps_a_declared_source(before, source)
    assert the_receipt_is_this_attempts(receipt, attempt)
    assert a_pinned_commit_is_the_one_acquired(receipt, args)
    assert a_tip_request_records_the_tip(receipt, args)
    assert the_result_reports_the_receipt(receipt, args, outputs)
