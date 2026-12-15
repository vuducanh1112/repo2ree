from __future__ import annotations

from pathlib import Path

from repo2ree_core.digests import digest_file_if_exists
from repo2ree_core.domain.ree.transitions import ReePreconditionError
from repo2ree_core.evidence.review.comparison import (
    compare_experiment_results,
    compare_verification,
    compared_hardware_of,
    compared_traces_of,
    compared_variables,
    settled,
)
from repo2ree_core.evidence.review.records import (
    experiment_comparison,
    review_receipt_envelope,
    with_verification,
)
from repo2ree_core.evidence.review.store import write_review_verification_evidence
from repo2ree_core.execution.experiment.outputs import lay_back_outputs
from repo2ree_core.execution.experiment.run import run_verification
from repo2ree_core.operations.steps.review import (
    begin_review_step,
    launch_digest,
    lay_out_scripts,
    require_completed_step,
    require_ree_baseline,
    require_review_record,
    review_capture,
    review_launch,
    tell_hardware,
    tell_traced,
    tell_variables,
)
from repo2ree_core.operations.steps.working_environment import (
    OBSERVING,
    discard,
    observed_environment,
    prune_review_sboms,
    scan_excludes,
    tell,
)
from repo2ree_core.persistence.layout import ReeLayout, ReviewLayout
from repo2ree_core.processes import CancelCheck
from repo2ree_core.time_utils import OperationTimer
from repo2ree_protocol.command import ReviewVerifyExperimentArgs
from repo2ree_protocol.frames import LogSink
from repo2ree_protocol.outputs import ReviewVerifyExperimentOutputs
from repo2ree_protocol.result import ActionResult
from repo2ree_ree.capture import observed_variables
from repo2ree_ree.model import ExperimentDefinition, Ree
from repo2ree_ree.primitives import ReePath
from repo2ree_ree.review import (
    EvidenceBasis,
    ExperimentComparison,
    ExperimentVerification,
    ReviewRecord,
    ReviewVerifyExperimentReceipt,
)

_OUTPUTS: dict[EvidenceBasis, str] = {
    "independent": "this review's own",
    "bundled": "the author's, as the REE ships them",
}


def handle_review_verify_experiment(
    args: ReviewVerifyExperimentArgs,
    *,
    layout: ReeLayout,
    run_id: str,
    log: LogSink,
    is_canceled: CancelCheck,
) -> ActionResult:
    review_layout = layout.review(args.review_id)
    timer = OperationTimer.start()
    ree = require_ree_baseline(layout, log=log)
    if isinstance(ree, ActionResult):
        return ree
    record = require_review_record(review_layout, args.review_id, log)
    if isinstance(record, ActionResult):
        return record

    step = begin_review_step(
        review_layout,
        record,
        "verifications",
        review_id=args.review_id,
        timer=timer,
        log=log,
        noun="review verification",
    )
    if is_canceled():
        return step.stop("canceled", "canceled before the verification")
    halted = require_completed_step(
        step.record, "acquire_source", stop=step.stop, message="Acquire the source before checking outputs in it"
    )
    if halted is not None:
        return halted

    try:
        experiment = _declared(ree, args.experiment_name)
        earlier = experiment_comparison(step.record, experiment.name)
        store = _kept(layout, review_layout, earlier, experiment.name, args.outputs)
        workspace = lay_out_scripts(layout, review_layout, step.record, run_id)
        outputs = [str(path) for path in experiment.output_paths]
        verified = lay_back_outputs(store, workspace, outputs)
        if verified is None:
            raise ReePreconditionError(f"no declared output of {experiment.name!r} is kept in {store}")
        launch = review_launch(step.record, ree, workspace, layout=layout, review=review_layout)
    except ReePreconditionError as exc:
        return step.stop("failed", str(exc))

    log("system", "info", f"checking the outputs of {experiment.name!r}, {_OUTPUTS[args.outputs]}: {verified}")
    log("system", "info", OBSERVING)
    script = str(experiment.verify_script_path)
    outcome = run_verification(
        workspace=workspace,
        verify_script=script,
        launch=launch,
        capture=review_capture(step.record, ree),
        log=log,
        is_canceled=is_canceled,
        observed_environment=scan_excludes(layout),
    )
    if outcome.status == "canceled" or is_canceled():
        discard(outcome.environment)
        return step.stop("canceled", "the verification was canceled")
    script_digest = digest_file_if_exists(workspace / script)
    if script_digest is None:
        discard(outcome.environment)
        return step.stop("failed", "the verify script disappeared after it ran")
    try:
        working = observed_environment(outcome.environment, review_layout)
    except OSError as exc:
        discard(outcome.environment)
        return step.stop("failed", f"failed to keep the working environment's SBOM: {exc}")
    tell(working, log)

    author = ree.subject.receipts.verifications.get(experiment.name)
    theirs = author.captured if author is not None else None
    verification = compare_verification(
        outputs_basis=args.outputs,
        verify_script_path=script,
        expected_verify_script_digest=author.verify_script_digest if author is not None else None,
        verify_script_digest=script_digest,
        expected_output_digest=author.verified_output_digest if author is not None else None,
        verified_output_digest=verified,
        exit_code=outcome.exit_code,
        variables=compared_variables(observed_variables(theirs), observed_variables(outcome.captured)),
        hardware=compared_hardware_of(author.working_environment if author is not None else None, working),
        traced=compared_traces_of(theirs, outcome.captured),
    )
    comparison = _compared(ree, step.record, earlier, experiment.name, verification)

    timing = timer.finish()
    receipt = ReviewVerifyExperimentReceipt(
        **review_receipt_envelope(run_id, timing, "succeeded" if outcome.status == "succeeded" else "failed"),
        experiment_name=experiment.name,
        outputs_basis=args.outputs,
        verify_script_path=ReePath(script),
        verify_script_digest=script_digest,
        exit_code=outcome.exit_code,
        verified_output_digest=verified,
        launch_script_digest=launch_digest(ree, launch),
        launched=outcome.launched,
        working_environment=working,
        captured=outcome.captured,
    )
    write_review_verification_evidence(review_layout, receipt, comparison)
    _log_verification(verification, comparison, log=log)
    tell_variables(verification.variables, log=log)
    tell_hardware(verification.hardware, log=log)
    tell_traced(verification.traced, log=log)
    settled = with_verification(step.record, receipt, comparison)
    step.settle(settled, timing, verdict=verification.verdict)
    prune_review_sboms(review_layout, settled)
    result = ReviewVerifyExperimentOutputs(
        review_id=args.review_id, experiment_name=experiment.name, receipt=receipt, comparison=comparison
    )
    return ActionResult(status="succeeded", exit_code=0, outputs=result.model_dump(mode="json"))


def _declared(ree: Ree, experiment_name: str) -> ExperimentDefinition:
    experiment = next((item for item in ree.subject.definition.experiments if item.name == experiment_name), None)
    if experiment is None:
        raise ReePreconditionError(f"no experiment named {experiment_name!r} is declared")
    if not experiment.output_paths:
        raise ReePreconditionError(
            f"experiment {experiment_name!r} declares no outputs, and a verification checks the outputs a run kept"
        )
    return experiment


def _kept(
    layout: ReeLayout,
    review_layout: ReviewLayout,
    earlier: ExperimentComparison | None,
    experiment_name: str,
    outputs: EvidenceBasis,
) -> Path:
    if outputs == "bundled":
        if earlier is not None and earlier.run_exit_code is not None:
            raise ReePreconditionError(
                f"this review reproduced {experiment_name!r}: its own outputs are the ones to check "
                "(--outputs independent); the author's are checked only by a review that does not reproduce them"
            )
        store = layout.results_dir(experiment_name)
        if not store.is_dir():
            raise ReePreconditionError(f"the REE ships no outputs of {experiment_name!r} to check")
        return store
    if earlier is None or earlier.run_exit_code is None:
        raise ReePreconditionError(
            f"this review has not reproduced {experiment_name!r}: run it first, or check the author's outputs "
            "(--outputs bundled)"
        )
    if earlier.run_exit_code != 0 or earlier.observed_output_digest is None:
        raise ReePreconditionError(f"this review's run of {experiment_name!r} kept no outputs to check")
    return review_layout.results_dir(experiment_name)


def _compared(
    ree: Ree,
    record: ReviewRecord,
    earlier: ExperimentComparison | None,
    experiment_name: str,
    verification: ExperimentVerification,
) -> ExperimentComparison:
    if earlier is not None:
        return settled(earlier.model_copy(update={"verification": verification}))
    author = ree.subject.receipts.experiments.get(experiment_name)
    source = record.source_comparison.basis if record.source_comparison is not None else "bundled"
    built = record.experiment_environment_comparison
    return compare_experiment_results(
        experiment_name=experiment_name,
        source_basis=source,
        experiment_environment_basis=built.basis if built is not None else "bundled",
        expected_activate_experiment_environment_script_digest=(
            author.activation.activate_experiment_environment_script_digest if author is not None else None
        ),
        activate_experiment_environment_script_digest=None,
        run_exit_code=None,
        expected_output_digest=author.run.produced_output_digest if author is not None else None,
        expected_launch_script_digest=author.launch_script_digest if author is not None else None,
        verification=verification,
    )


def _log_verification(verification: ExperimentVerification, comparison: ExperimentComparison, *, log: LogSink) -> None:
    whose = _OUTPUTS[verification.outputs_basis]
    if verification.verdict == "holds":
        log("system", "info", f"the author's verify script accepts the outputs ({whose})")
    elif verification.verdict == "fails":
        log("system", "warn", f"the author's verify script does not accept the outputs ({whose})")
    elif verification.expected_verify_script_digest is None:
        log("system", "warn", "the author verified no outputs of this experiment, so there is no claim to check")
    elif verification.expected_verify_script_digest != verification.verify_script_digest:
        log("system", "warn", "the verify script that ran is not the one the author's verification ran")
    else:
        log("system", "warn", "the outputs checked are not the ones the author verified")
    if verification.outputs_basis == "bundled":
        log(
            "system",
            "info",
            "this checks the author's outputs on this machine; it reproduces nothing: "
            "`ree review run-experiment` reproduces them",
        )
    log("system", "info", f"experiment {comparison.experiment_name!r}: {comparison.verdict}")
