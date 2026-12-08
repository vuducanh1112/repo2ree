from __future__ import annotations

import platform
from collections.abc import Collection
from dataclasses import dataclass
from typing import TypedDict, get_args

from repo2ree_core.time_utils import OperationTiming
from repo2ree_protocol.command import ReviewBasis
from repo2ree_ree.capture import Capture, OptInCapture
from repo2ree_ree.model import Ree
from repo2ree_ree.primitives import RunId, UtcInstant, VariableName
from repo2ree_ree.review import (
    EvidenceBasis,
    ExperimentComparison,
    ReviewExecutionStatus,
    ReviewLaunch,
    ReviewMachine,
    ReviewRecord,
    ReviewRunExperimentReceipt,
    ReviewStatus,
    ReviewStepKey,
    ReviewStepState,
    ReviewSubject,
    ReviewVerifyExperimentReceipt,
)

_STATUS_PRECEDENCE: tuple[ReviewStatus, ...] = ("running", "failed", "canceled", "completed")


class ReviewReceiptEnvelopeFields(TypedDict):
    run_id: RunId
    started_at: UtcInstant
    finished_at: UtcInstant
    duration_ms: int
    recorded_at: UtcInstant
    status: ReviewExecutionStatus


def review_receipt_envelope(
    run_id: str,
    timing: OperationTiming,
    status: ReviewExecutionStatus,
) -> ReviewReceiptEnvelopeFields:
    return ReviewReceiptEnvelopeFields(
        run_id=RunId(run_id),
        started_at=timing.started_at,
        finished_at=timing.finished_at,
        duration_ms=timing.duration_ms,
        recorded_at=timing.finished_at,
        status=status,
    )


def new_review_record(
    review_id: str,
    *,
    subject: ReviewSubject,
    at: UtcInstant,
    launch: ReviewLaunch | None = None,
    recorded_variables: tuple[VariableName, ...] = (),
    turned_off_captures: tuple[Capture, ...] = (),
    turned_on_captures: tuple[OptInCapture, ...] = (),
) -> ReviewRecord:
    return ReviewRecord(
        review_id=review_id,
        subject=subject,
        machine=ReviewMachine(system=platform.system(), architecture=platform.machine()),
        created_at=at,
        updated_at=at,
        status="running",
        launch=launch or ReviewLaunch(),
        recorded_variables=recorded_variables,
        turned_off_captures=turned_off_captures,
        turned_on_captures=turned_on_captures,
    )


def review_subject(ree: Ree) -> ReviewSubject:
    definition = ree.subject.definition
    if ree.seal is None:
        raise ValueError("only a sealed REE is reviewed")
    return ReviewSubject(
        name=definition.name,
        version=definition.catalog.version,
        ree_digest=ree.seal.ree_digest,
        experiments=tuple(experiment.name for experiment in definition.experiments),
    )


def with_step(
    record: ReviewRecord,
    step: ReviewStepKey,
    *,
    status: ReviewStatus,
    at: UtcInstant,
    failure: str | None = None,
) -> ReviewRecord:
    existing = step_state(record, step)
    state = ReviewStepState(
        step=step,
        status=status,
        started_at=at if existing is None or status == "running" else existing.started_at,
        updated_at=at,
        failure=failure,
    )
    steps = [other for other in record.steps if other.step != step] + [state]
    steps.sort(key=_step_order)
    return record.model_copy(
        update={
            "steps": steps,
            "updated_at": at,
            "status": derive_attempt_status(steps),
            "failure": _latest_failure(steps),
        }
    )


def with_experiment(
    record: ReviewRecord,
    receipt: ReviewRunExperimentReceipt,
    comparison: ExperimentComparison,
) -> ReviewRecord:
    name = comparison.experiment_name
    receipts = [other for other in record.receipts.experiments if other.experiment_name != name] + [receipt]
    comparisons = [other for other in record.experiment_comparisons if other.experiment_name != name] + [comparison]
    receipts.sort(key=lambda entry: entry.experiment_name)
    comparisons.sort(key=lambda entry: entry.experiment_name)
    return record.model_copy(
        update={
            "receipts": record.receipts.model_copy(update={"experiments": receipts}),
            "experiment_comparisons": comparisons,
        }
    )


def with_verification(
    record: ReviewRecord,
    receipt: ReviewVerifyExperimentReceipt,
    comparison: ExperimentComparison,
) -> ReviewRecord:
    name = comparison.experiment_name
    receipts = [other for other in record.receipts.verifications if other.experiment_name != name] + [receipt]
    comparisons = [other for other in record.experiment_comparisons if other.experiment_name != name] + [comparison]
    receipts.sort(key=lambda entry: entry.experiment_name)
    comparisons.sort(key=lambda entry: entry.experiment_name)
    return record.model_copy(
        update={
            "receipts": record.receipts.model_copy(update={"verifications": receipts}),
            "experiment_comparisons": comparisons,
        }
    )


def experiment_comparison(record: ReviewRecord, experiment_name: str) -> ExperimentComparison | None:
    for comparison in record.experiment_comparisons:
        if comparison.experiment_name == experiment_name:
            return comparison
    return None


def resolve_basis(requested: ReviewBasis, *, available: Collection[EvidenceBasis]) -> EvidenceBasis | None:
    if requested != "auto":
        return requested if requested in available else None
    if "independent" in available:
        return "independent"
    return "bundled" if "bundled" in available else None


@dataclass(frozen=True)
class AttemptBases:
    source: EvidenceBasis
    experiment_environment: EvidenceBasis

    @property
    def phrase(self) -> str:
        source = "source from its origin" if self.source == "independent" else "source from the bundle"
        environment = (
            "environment rebuilt" if self.experiment_environment == "independent" else ("environment from the bundle")
        )
        return f"{source}, {environment}"


def attempt_bases(record: ReviewRecord) -> AttemptBases | None:
    source, environment = record.source_comparison, record.experiment_environment_comparison
    if source is None or environment is None:
        return None
    return AttemptBases(source=source.basis, experiment_environment=environment.basis)


def bundled_caveat(bases: AttemptBases, *, claim: str) -> str | None:
    if bases.source == "bundled" and bases.experiment_environment == "bundled":
        return (
            f"the source and the experiment environment both came from the bundle: this says {claim} with what the "
            "REE ships, an integrity check rather than an independent reproduction"
        )
    if bases.source == "bundled":
        return (
            f"the source came from the bundle, not from its origin, and the experiment environment was rebuilt: "
            f"this says {claim} with the shipped source, not that the origin still holds it"
        )
    if bases.experiment_environment == "bundled":
        return (
            f"the experiment environment is the one the REE ships, not rebuilt, and the source was fetched from its "
            f"origin: this says {claim} in the shipped environment, not that the recipe still builds one that does"
        )
    return None


def step_state(record: ReviewRecord, step: ReviewStepKey) -> ReviewStepState | None:
    for state in record.steps:
        if state.step == step:
            return state
    return None


def derive_attempt_status(steps: list[ReviewStepState]) -> ReviewStatus:
    present = {state.status for state in steps}
    for status in _STATUS_PRECEDENCE:
        if status in present:
            return status
    return "running"


def _latest_failure(steps: list[ReviewStepState]) -> str | None:
    unsuccessful = [state for state in steps if state.failure]
    if not unsuccessful:
        return None
    return max(unsuccessful, key=lambda state: state.updated_at).failure


def _step_order(state: ReviewStepState) -> int:
    return get_args(ReviewStepKey).index(state.step)
