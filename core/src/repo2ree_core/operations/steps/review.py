from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from repo2ree_core.digests import digest_file, digest_tree
from repo2ree_core.domain.ree.transitions import ReePreconditionError
from repo2ree_core.evidence.review.records import AttemptBases, attempt_bases, step_state, with_step
from repo2ree_core.evidence.review.store import read_review_record, write_review_record
from repo2ree_core.execution.capture import CapturePolicy
from repo2ree_core.execution.experiment.run import ExperimentRunOutcome, run_runnable
from repo2ree_core.execution.experiment.spec import RunnableSpec
from repo2ree_core.execution.hardware import described_comparison
from repo2ree_core.execution.launch import Launch, declared_launch
from repo2ree_core.execution.tracing import described_traced
from repo2ree_core.execution.variables import described
from repo2ree_core.freezing.boot import frozen_launch
from repo2ree_core.freezing.kernels import CurlArchive
from repo2ree_core.operations.steps.source_repository import lay_review_repository
from repo2ree_core.operations.steps.working_environment import (
    OBSERVING_BOTH,
    discard,
    observed_environment,
    scan_excludes,
    tell,
)
from repo2ree_core.persistence.directory import UNREADABLE_DOCUMENT, ReeDirectory
from repo2ree_core.persistence.layout import ReeLayout, ReviewLayout
from repo2ree_core.processes import CancelCheck
from repo2ree_core.source_repo import LfsPayloadError, lfs_pointers
from repo2ree_core.source_repo.swhid import directory_swhid
from repo2ree_core.time_utils import OperationTimer, OperationTiming, format_duration_ms
from repo2ree_core.workspace.attempt import environment_in_workspace, fresh, overlay_onto
from repo2ree_protocol.frames import LogSink
from repo2ree_protocol.result import ActionResult
from repo2ree_ree.capture import Capture, OptInCapture
from repo2ree_ree.digest import Digest
from repo2ree_ree.environment import EnvironmentObservation
from repo2ree_ree.frozen import PublishedKernel
from repo2ree_ree.hardware import HardwareComparison
from repo2ree_ree.model import Ree, ReeDefinition
from repo2ree_ree.primitives import VariableName
from repo2ree_ree.review import (
    ActivationVerdict,
    ComparisonVerdict,
    EvidenceBasis,
    ExperimentEnvironmentVerdict,
    ExperimentVerdict,
    ReviewBuildExperimentEnvironmentReceipt,
    ReviewLaunch,
    ReviewRecord,
    ReviewStatus,
    ReviewStepKey,
    VerificationVerdict,
)
from repo2ree_ree.signature import review_signature_path
from repo2ree_ree.tracing import TracedComparison
from repo2ree_ree.variables import VariableComparison
from repo2ree_telemetry.spans import ReviewStepAttrs

ReviewHalt = Callable[[ReviewStatus, str], ActionResult]

ReviewVerdict = (
    ComparisonVerdict | ExperimentEnvironmentVerdict | ActivationVerdict | ExperimentVerdict | VerificationVerdict
)


class ReviewSettle(Protocol):
    def __call__(
        self,
        record: ReviewRecord,
        timing: OperationTiming,
        *,
        verdict: ReviewVerdict | None = None,
        source_basis: EvidenceBasis | None = None,
        experiment_environment_basis: EvidenceBasis | None = None,
        experiment_environment_digest: str | None = None,
    ) -> None: ...


@dataclass(frozen=True)
class ReviewStep:
    record: ReviewRecord
    stop: ReviewHalt
    settle: ReviewSettle


def require_ree_baseline(ree_layout: ReeLayout, *, log: LogSink) -> Ree | ActionResult:
    store = ReeDirectory(ree_layout)
    if not store.manifest_exists():
        message = "This workbench holds no REE to review"
        log("system", "error", message)
        return ActionResult.failed("precondition", message)
    try:
        ree = store.read_ree()
    except UNREADABLE_DOCUMENT as exc:
        message = f"The REE under review has unreadable metadata: {exc}"
        log("system", "error", message)
        return ActionResult.failed("precondition", message)
    if ree.seal is None:
        message = "The REE is a draft: only a sealed REE is reviewed"
        log("system", "error", message)
        return ActionResult.failed("precondition", message)
    return ree


def require_review_record(review_layout: ReviewLayout, review_id: str, log: LogSink) -> ReviewRecord | ActionResult:
    record = read_review_record(review_layout)
    if record is None:
        message = f"No review attempt named {review_id}"
        log("system", "error", message)
        return ActionResult.failed("precondition", message)
    if (refused := refuse_signed_review(review_layout, review_id, log)) is not None:
        return refused
    return record


def refuse_signed_review(review_layout: ReviewLayout, review_id: str, log: LogSink) -> ActionResult | None:
    if not (review_layout.root / review_signature_path()).is_file():
        return None
    message = f"Review {review_id} is signed, and a signed review changes no more: open a new review"
    log("system", "error", message)
    return ActionResult.failed("precondition", message)


def begin_review_step(
    review_layout: ReviewLayout,
    record: ReviewRecord,
    step: ReviewStepKey,
    *,
    review_id: str,
    timer: OperationTimer,
    log: LogSink,
    noun: str,
) -> ReviewStep:
    started = with_step(record, step, status="running", at=timer.started_at)
    write_review_record(review_layout, started)
    ReviewStepAttrs(review_id=review_id, step=step).apply_current()
    return ReviewStep(
        record=started,
        stop=_review_step_halt(
            review_layout=review_layout,
            record=started,
            step=step,
            review_id=review_id,
            timer=timer,
            log=log,
            noun=noun,
        ),
        settle=_review_step_settle(
            review_layout=review_layout,
            step=step,
            log=log,
            noun=noun,
        ),
    )


def _review_step_halt(
    *,
    review_layout: ReviewLayout,
    record: ReviewRecord,
    step: ReviewStepKey,
    review_id: str,
    timer: OperationTimer,
    log: LogSink,
    noun: str,
) -> ReviewHalt:
    def halt(status: ReviewStatus, message: str) -> ActionResult:
        timing = timer.finish()
        write_review_record(
            review_layout,
            with_step(record, step, status=status, at=timing.finished_at, failure=message),
        )
        ReviewStepAttrs(step=step, status=status).apply_current()
        log("system", "warn" if status == "canceled" else "error", f"{noun} {status}: {message}")
        if status == "canceled":
            return ActionResult(status="canceled", outputs={"review_id": review_id})
        return ActionResult.failed("precondition", message)

    return halt


def _review_step_settle(
    *,
    review_layout: ReviewLayout,
    step: ReviewStepKey,
    log: LogSink,
    noun: str,
) -> ReviewSettle:
    def settle(
        record: ReviewRecord,
        timing: OperationTiming,
        *,
        verdict: ReviewVerdict | None = None,
        source_basis: EvidenceBasis | None = None,
        experiment_environment_basis: EvidenceBasis | None = None,
        experiment_environment_digest: str | None = None,
    ) -> None:
        write_review_record(
            review_layout,
            with_step(record, step, status="completed", at=timing.finished_at),
        )
        ReviewStepAttrs(
            step=step,
            status="completed",
            verdict=verdict,
            source_basis=source_basis,
            experiment_environment_basis=experiment_environment_basis,
            experiment_environment_digest=experiment_environment_digest,
        ).apply_current()
        log(
            "system",
            "info",
            f"{noun} completed in {format_duration_ms(timing.duration_ms)} (duration_ms={timing.duration_ms})",
        )

    return settle


def require_completed_step(
    record: ReviewRecord,
    step: ReviewStepKey,
    *,
    stop: ReviewHalt,
    message: str,
) -> ActionResult | None:
    state = step_state(record, step)
    if state is None or state.status != "completed":
        return stop("failed", message)
    return None


@dataclass(frozen=True)
class CertifiedExperimentEnvironment:
    bases: AttemptBases
    experiment_environment_receipt: ReviewBuildExperimentEnvironmentReceipt
    experiment_environment_path: str
    experiment_environment_digest: Digest


def require_certified_experiment_environment(
    record: ReviewRecord,
    *,
    stop: ReviewHalt,
    purpose: str,
) -> CertifiedExperimentEnvironment | ActionResult:
    bases = attempt_bases(record)
    receipt = record.receipts.build_experiment_environment
    if bases is None or receipt is None:
        return stop("failed", f"This attempt has recorded no experiment environment {purpose}")
    return CertifiedExperimentEnvironment(
        bases=bases,
        experiment_environment_receipt=receipt,
        experiment_environment_path=str(receipt.artifact_path),
        experiment_environment_digest=receipt.produced_artifact_digest,
    )


def _review_source(review: ReviewLayout, record: ReviewRecord, workspace: Path) -> None:
    receipt = record.receipts.acquire_source
    if receipt is None or receipt.observed_swhid is None:
        raise ReePreconditionError("this review has recorded no source it acquired")
    try:
        held = review.upstream.is_dir() and (
            directory_swhid(review.upstream, lfs=lfs_pointers(receipt.lfs_files)) == receipt.observed_swhid
        )
    except LfsPayloadError:
        held = False
    if not held:
        raise ReePreconditionError("the source in this review is not the one its acquisition observed")
    shutil.copytree(review.upstream, workspace, symlinks=True, dirs_exist_ok=True)
    lay_review_repository(review, record, workspace)


def _review_overlay(review: ReviewLayout, record: ReviewRecord) -> None:
    build = record.receipts.build_experiment_environment
    if build is None:
        raise ReePreconditionError("this review has certified no experiment environment")
    if digest_tree(review.overlay) != build.overlay_digest:
        raise ReePreconditionError("the overlay in this review is not the one its build copied")


def _review_environment(review: ReviewLayout, record: ReviewRecord, workspace: Path) -> None:
    build = record.receipts.build_experiment_environment
    if build is None:
        raise ReePreconditionError("this review has certified no experiment environment")
    declared = str(build.artifact_path)
    kept = review.kept_environment(declared)
    if not kept.is_file():
        raise ReePreconditionError(f"the experiment environment this review certified is missing: {declared}")
    if digest_file(kept) != build.produced_artifact_digest:
        raise ReePreconditionError(f"the experiment environment at {declared} is not the one this review certified")
    target = environment_in_workspace(workspace, declared)[-1]
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(kept, target)


def stage_author_overlay(ree_layout: ReeLayout, review_layout: ReviewLayout) -> None:
    if review_layout.overlay.exists():
        shutil.rmtree(review_layout.overlay)
    review_layout.root.mkdir(parents=True, exist_ok=True)
    if ree_layout.overlay.is_dir():
        shutil.copytree(ree_layout.overlay, review_layout.overlay)
    else:
        review_layout.overlay.mkdir()


def lay_out_scripts(layout: ReeLayout, review: ReviewLayout, record: ReviewRecord, run_id: str) -> Path:
    if record.receipts.build_experiment_environment is None:
        stage_author_overlay(layout, review)
    else:
        _review_overlay(review, record)
    return lay_out_review(review, record, run_id, after_build=False)


def lay_out_review(review: ReviewLayout, record: ReviewRecord, run_id: str, *, after_build: bool) -> Path:
    workspace = fresh(review, run_id)
    _review_source(review, record, workspace)
    if after_build:
        _review_overlay(review, record)
    overlay_onto(review, workspace)
    if after_build:
        _review_environment(review, record, workspace)
    return workspace


ReviewAdmission = Callable[[ReviewRecord, CertifiedExperimentEnvironment], str | None]


def review_launch(
    record: ReviewRecord, ree: Ree, workspace: Path, *, layout: ReeLayout, review: ReviewLayout
) -> Launch | None:
    if record.launch.mode == "native":
        return None
    if record.launch.mode == "author":
        return declared_launch(ree.subject.definition.launch, workspace, record.launch.options)
    receipt = ree.subject.receipts.freeze_working_environment
    if receipt is None:
        raise ReePreconditionError("the REE holds no frozen working environment to boot")
    return frozen_launch(receipt, layout.root_manifest, layout.root_archive, review.runs, archive=CurlArchive())


def unfrozen(ree: Ree, layout: ReeLayout, launch: ReviewLaunch) -> str | None:
    if launch.mode != "frozen":
        return None
    if ree.subject.receipts.freeze_working_environment is None:
        return "the REE holds no frozen working environment to review in: review with another launch"
    freeze = ree.subject.receipts.freeze_working_environment
    if not layout.root_manifest.is_file():
        return "the REE holds no root manifest of its frozen working environment: review with another launch"
    if freeze.copied and not layout.root_archive.is_file():
        return (
            f"the REE was sealed without its frozen working environment, and {freeze.copied} of its files were copied "
            "from the author's machine: review with another launch"
        )
    kernel = freeze.kernel
    if not isinstance(kernel, PublishedKernel):
        return f"the freeze found no published kernel to boot ({kernel.reason}): review with another launch"
    return None


def launch_digest(ree: Ree, launch: Launch | None) -> Digest | None:
    if launch is None or launch.kind == "frozen":
        return None
    return ree.subject.definition.launch.launch_script_digest


@dataclass(frozen=True)
class ReviewRunnableStep:
    step: ReviewStepKey
    noun: str
    subject: str
    requires: ReviewStepKey
    requires_message: str
    experiment_environment_purpose: str
    admit: ReviewAdmission
    select: Callable[[ReeDefinition], tuple[RunnableSpec, str]]
    unresolvable: str
    script_noun: str


@dataclass(frozen=True)
class ReviewRun:
    ree_layout: ReeLayout
    review_layout: ReviewLayout
    workspace: Path
    step: ReviewStep
    timer: OperationTimer
    certified: CertifiedExperimentEnvironment
    runnable: RunnableSpec
    label: str
    outcome: ExperimentRunOutcome
    launch_script_digest: Digest | None
    working_environment: EnvironmentObservation
    experiment_environment: EnvironmentObservation


def open_review_run(
    step: ReviewRunnableStep,
    *,
    layout: ReeLayout,
    review_id: str,
    run_id: str,
    log: LogSink,
    is_canceled: CancelCheck,
) -> ReviewRun | ActionResult:
    review_layout = layout.review(review_id)
    timer = OperationTimer.start()

    ree = require_ree_baseline(layout, log=log)
    if isinstance(ree, ActionResult):
        return ree

    record = require_review_record(review_layout, review_id, log)
    if isinstance(record, ActionResult):
        return record

    started = begin_review_step(
        review_layout,
        record,
        step.step,
        review_id=review_id,
        timer=timer,
        log=log,
        noun=step.noun,
    )

    if is_canceled():
        return started.stop("canceled", f"canceled before {step.subject}")

    halted = require_completed_step(started.record, step.requires, stop=started.stop, message=step.requires_message)
    if halted is not None:
        return halted

    certified = require_certified_experiment_environment(
        started.record,
        stop=started.stop,
        purpose=step.experiment_environment_purpose,
    )
    if isinstance(certified, ActionResult):
        return certified

    refusal = step.admit(started.record, certified)
    if refusal is not None:
        return started.stop("failed", refusal)

    try:
        runnable, label = step.select(ree.subject.definition)
    except ValueError as exc:
        return started.stop("failed", f"{step.unresolvable}: {exc}")

    try:
        workspace = lay_out_review(review_layout, started.record, run_id, after_build=True)
    except ReePreconditionError as exc:
        return started.stop("failed", f"cannot lay out a workspace {step.experiment_environment_purpose}: {exc}")

    script = runnable.run_script or runnable.activate_script
    if not (workspace / script).is_file():
        return started.stop(
            "failed",
            f"the author baseline declares {step.script_noun} that is not there: {script}",
        )

    try:
        launch = review_launch(started.record, ree, workspace, layout=layout, review=review_layout)
    except ReePreconditionError as exc:
        return started.stop("failed", f"cannot launch the author's scripts: {exc}")
    excluded = scan_excludes(layout)
    runnable = replace(
        runnable,
        launch=launch,
        capture=review_capture(started.record, ree),
        observed_environment=excluded,
        observed_experiment_environment=excluded,
    )

    log("system", "info", OBSERVING_BOTH)
    outcome = run_runnable(
        workspace=workspace.resolve(),
        runnable=runnable,
        label=label,
        run_id=run_id,
        log=log,
        is_canceled=is_canceled,
    )
    if outcome.status == "canceled" or is_canceled():
        discard(outcome.environment, outcome.experiment_environment)
        return started.stop("canceled", f"{step.subject} was canceled")
    try:
        working = observed_environment(outcome.environment, review_layout)
        entered = observed_environment(outcome.experiment_environment, review_layout)
    except OSError as exc:
        discard(outcome.environment, outcome.experiment_environment)
        return started.stop("failed", f"failed to keep the working environment's SBOM: {exc}")
    tell(working, log)
    tell(entered, log, where="the experiment environment")

    return ReviewRun(
        ree_layout=layout,
        review_layout=review_layout,
        workspace=workspace,
        step=started,
        timer=timer,
        certified=certified,
        runnable=runnable,
        label=label,
        outcome=outcome,
        launch_script_digest=launch_digest(ree, launch),
        working_environment=working,
        experiment_environment=entered,
    )


def tell_variables(comparison: VariableComparison | None, *, log: LogSink) -> None:
    log("system", "info", f"variables: {described(comparison)}")


def tell_hardware(comparison: HardwareComparison | None, *, log: LogSink) -> None:
    log("system", "info", f"hardware: {described_comparison(comparison)}")


def tell_traced(comparison: TracedComparison | None, *, log: LogSink) -> None:
    for line in described_traced(comparison):
        log("system", "info", line)


def review_capture(record: ReviewRecord, ree: Ree) -> CapturePolicy:
    declared = set(ree.subject.definition.recorded_variables or ())
    return CapturePolicy(
        recorded_variables=tuple(name for name in record.recorded_variables if name in declared),
        turned_off=frozenset(record.turned_off_captures),
        turned_on=frozenset(record.turned_on_captures),
    )


def values_without_variables(asked: tuple[VariableName, ...], turned_off: tuple[Capture, ...]) -> str | None:
    if asked and "variables" in turned_off:
        return "--record-value-of records a variable's value, and this review turns off capturing variables"
    return None


def tell_turned_off(turned_off: tuple[Capture, ...], *, log: LogSink) -> None:
    if turned_off:
        named = ", ".join(capture.replace("_", " ") for capture in turned_off)
        log("system", "info", f"this review does not capture {named}: its receipts say they were turned off")


def tell_turned_on(turned_on: tuple[OptInCapture, ...], *, log: LogSink) -> None:
    if turned_on:
        named = ", ".join(capture.replace("_", " ") for capture in turned_on)
        log("system", "info", f"this review also captures {named}, which runs do not capture by default")


def on_and_off(turned_on: tuple[OptInCapture, ...], turned_off: tuple[Capture, ...]) -> str | None:
    both = sorted(set(turned_on) & set(turned_off))
    return f"a capture is turned both on and off: {', '.join(both)}" if both else None


def undeclared_values(ree: Ree, asked: tuple[VariableName, ...]) -> str | None:
    declared = ree.subject.definition.recorded_variables or ()
    stray = [name for name in asked if name not in declared]
    if not stray:
        return None
    offered = ", ".join(declared) or "none"
    return f"the author declared no {', '.join(stray)}: a review records values only of those declared ({offered})"


def tell_recorded_variables(
    ree: Ree, recorded: tuple[VariableName, ...], *, log: LogSink, turned_off: tuple[Capture, ...] = ()
) -> None:
    if "variables" in turned_off:
        return
    declared = ree.subject.definition.recorded_variables or ()
    if not declared:
        log("system", "info", "variables: this review records the names of the variables its scripts see, no values")
        return
    withheld = [name for name in declared if name not in recorded]
    if recorded:
        log(
            "system",
            "warn",
            f"variables: this review records your values of {', '.join(recorded)} in clear, in the review and in "
            "any bundle of it",
        )
    if withheld:
        log(
            "system",
            "info",
            f"variables: the author recorded the values of {', '.join(withheld)}; this review records their names "
            "only (--record-value-of NAME records yours too, to compare it)",
        )
    log("system", "info", "variables: of every other variable, this review records the name only")
