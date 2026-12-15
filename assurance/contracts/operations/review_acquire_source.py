from __future__ import annotations

from repo2ree_protocol.command import ReviewAcquireSourceArgs, ReviewAcquireSourceCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import ReviewAcquireSourceOutputs
from repo2ree_ree.frozen import PublishedKernel
from repo2ree_ree.layout import (
    ACQUIRE_SCRIPT,
    ARTIFACTS,
    COMPARISONS,
    RECEIPTS,
    REVIEW_RECORD,
    ROOT_ARCHIVE,
    RUNS,
    SNAPSHOT,
    WORKING_ENVIRONMENT,
)
from repo2ree_ree.model import Ree
from repo2ree_ree.receipt import AcquireSourceReceipt
from repo2ree_ree.review import (
    EvidenceBasis,
    ReviewAcquireSourceReceipt,
    ReviewReceipts,
    ReviewRecord,
    ReviewStepState,
    ReviewSubject,
    SourceComparison,
)


def bases_the_ree_holds(reviewed: Ree) -> set[EvidenceBasis]:
    source = reviewed.subject.definition.source
    fetchable = source is not None and bool(source.origin_url) and source.source_type in ("git", "tarball", "zip")
    bundled = SNAPSHOT in {entry.path for entry in reviewed.subject.contents.entries}
    held: set[EvidenceBasis] = set()
    if fetchable:
        held.add("independent")
    if bundled:
        held.add("bundled")
    return held


def an_opening_is_refused_unless_the_ree_holds_its_source_on_the_basis_asked(
    reviewed: Ree, args: ReviewAcquireSourceArgs, attempt: CompletedOperation
) -> bool:
    held = bases_the_ree_holds(reviewed)
    if args.basis == "auto":
        unmet = not held
    else:
        unmet = args.basis not in held
    if not unmet:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition")


def the_source_is_acquired_on_the_basis_asked(
    reviewed: Ree, args: ReviewAcquireSourceArgs, comparison: SourceComparison
) -> bool:
    if args.basis != "auto":
        return comparison.basis == args.basis
    if "independent" in bases_the_ree_holds(reviewed):
        return comparison.basis == "independent"
    return comparison.basis == "bundled"


def the_review_is_opened_as_asked(after: ReviewRecord, args: ReviewAcquireSourceArgs) -> bool:
    return (
        after.launch == args.launch
        and after.recorded_variables == tuple(sorted(set(args.record_value_of)))
        and after.turned_off_captures == tuple(sorted(set(args.turn_off_capture)))
        and after.turned_on_captures == tuple(sorted(set(args.turn_on_capture)))
    )


def a_frozen_review_opens_only_on_a_frozen_root_with_a_published_kernel(
    reviewed: Ree, args: ReviewAcquireSourceArgs
) -> bool:
    if args.launch.mode != "frozen":
        return True
    carried = f"{ARTIFACTS}/{WORKING_ENVIRONMENT}/{ROOT_ARCHIVE}" in {
        entry.path for entry in reviewed.subject.contents.entries
    }
    freeze = reviewed.subject.receipts.freeze_working_environment
    published = freeze is not None and isinstance(freeze.kernel, PublishedKernel)
    copied = freeze is not None and freeze.copied > 0
    copies_held = carried or not copied
    return published and copies_held


def the_review_names_the_ree_it_reviews(after: ReviewRecord, reviewed: Ree) -> bool:
    definition, seal = reviewed.subject.definition, reviewed.seal
    return seal is not None and after.subject == ReviewSubject(
        name=definition.name,
        version=definition.catalog.version,
        ree_digest=seal.ree_digest,
        experiments=tuple(experiment.name for experiment in definition.experiments),
    )


def an_acquisition_starts_the_review_afresh(after: ReviewRecord, receipt: ReviewAcquireSourceReceipt) -> bool:
    return (
        after.created_at == receipt.started_at
        and after.steps
        == [
            ReviewStepState(
                step="acquire_source",
                status="completed",
                started_at=receipt.started_at,
                updated_at=receipt.finished_at,
            )
        ]
        and after.receipts == ReviewReceipts(acquire_source=receipt)
        and after.experiment_environment_comparison is None
        and after.activation_outcome is None
        and after.experiment_comparisons == []
    )


def the_receipt_is_this_attempts(receipt: ReviewAcquireSourceReceipt, attempt: CompletedOperation) -> bool:
    return receipt.run_id == attempt.run_id


def the_receipt_records_what_the_comparison_expected_and_observed(
    receipt: ReviewAcquireSourceReceipt, comparison: SourceComparison
) -> bool:
    return (receipt.expected_swhid, receipt.expected_revision, receipt.observed_swhid, receipt.observed_revision) == (
        comparison.expected_swhid,
        comparison.expected_revision,
        comparison.observed_swhid,
        comparison.observed_revision,
    )


def the_reviewed_ree_acquired_its_source(reviewed: Ree) -> bool:
    return reviewed.subject.receipts.acquire_source is not None


def the_review_expects_the_source_the_author_acquired(
    author: AcquireSourceReceipt, comparison: SourceComparison
) -> bool:
    if author.observed_swhid is None:
        swhid: str | None = None
    else:
        swhid = str(author.observed_swhid)
    return (comparison.expected_swhid, comparison.expected_revision) == (swhid, author.resolved_revision)


def an_independent_acquisition_records_the_declared_origin_and_a_bundled_none(
    reviewed: Ree, receipt: ReviewAcquireSourceReceipt, comparison: SourceComparison
) -> bool:
    source = reviewed.subject.definition.source
    if comparison.basis == "bundled" or source is None:
        return (receipt.origin_url, receipt.source_type, receipt.requested_ref) == (None, "", None)
    return (receipt.origin_url, receipt.source_type, receipt.requested_ref) == (
        source.origin_url,
        source.source_type,
        source.requested_ref,
    )


def changes_no_file_but_the_acquisitions(receipt: ReviewAcquireSourceReceipt, changed: frozenset[str]) -> bool:
    return changed <= {
        REVIEW_RECORD,
        ACQUIRE_SCRIPT,
        f"{RECEIPTS}/acquire_source.json",
        f"{COMPARISONS}/acquire_source.json",
        f"{RUNS}/{receipt.run_id}.receipt.json",
    }


def the_result_reports_the_receipt_and_the_comparison(
    after: ReviewRecord,
    receipt: ReviewAcquireSourceReceipt,
    comparison: SourceComparison,
    outputs: ReviewAcquireSourceOutputs,
) -> bool:
    return outputs == ReviewAcquireSourceOutputs(review_id=after.review_id, receipt=receipt, comparison=comparison)


def check(
    attempt: CompletedOperation,
    before: ReviewRecord | None,
    after: ReviewRecord | None,
    changed: frozenset[str],
    reviewed: Ree,
) -> None:
    args = ReviewAcquireSourceCommand.model_validate(attempt.command).args
    if attempt.result.status != "succeeded":
        assert an_opening_is_refused_unless_the_ree_holds_its_source_on_the_basis_asked(reviewed, args, attempt)
        return
    outputs = ReviewAcquireSourceOutputs.model_validate(attempt.result.outputs)
    assert after is not None
    receipt, comparison = after.receipts.acquire_source, after.source_comparison
    assert receipt is not None
    assert comparison is not None
    assert the_source_is_acquired_on_the_basis_asked(reviewed, args, comparison)
    assert the_review_is_opened_as_asked(after, args)
    assert a_frozen_review_opens_only_on_a_frozen_root_with_a_published_kernel(reviewed, args)
    assert the_review_names_the_ree_it_reviews(after, reviewed)
    assert an_acquisition_starts_the_review_afresh(after, receipt)
    assert the_receipt_is_this_attempts(receipt, attempt)
    assert the_receipt_records_what_the_comparison_expected_and_observed(receipt, comparison)
    assert the_reviewed_ree_acquired_its_source(reviewed)
    author = reviewed.subject.receipts.acquire_source
    assert author is not None
    assert the_review_expects_the_source_the_author_acquired(author, comparison)
    assert an_independent_acquisition_records_the_declared_origin_and_a_bundled_none(reviewed, receipt, comparison)
    assert changes_no_file_but_the_acquisitions(receipt, changed)
    assert the_result_reports_the_receipt_and_the_comparison(after, receipt, comparison, outputs)
