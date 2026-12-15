from __future__ import annotations

from pathlib import Path

from repo2ree_core.digests import digest_file
from repo2ree_core.domain.ree.audit import audit
from repo2ree_core.domain.ree.envelope import receipt_envelope
from repo2ree_core.domain.ree.transitions import ReePreconditionError, commit_receipt, revision_of
from repo2ree_core.execution.capture import author_capture
from repo2ree_core.execution.experiment.outputs import lay_back_outputs
from repo2ree_core.execution.experiment.run import run_verification
from repo2ree_core.execution.launch import declared_launch
from repo2ree_core.failures import failed_from_exception
from repo2ree_core.operations.steps.source_repository import lay_out_run
from repo2ree_core.operations.steps.working_environment import (
    OBSERVING,
    discard,
    kept_captures,
    observed_environment,
    scan_excludes,
    tell,
)
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_core.persistence.repository import ReeRevisionConflictError, load_ree, save_ree
from repo2ree_core.processes import CancelCheck
from repo2ree_core.time_utils import OperationTimer, format_duration_ms
from repo2ree_protocol.command import VerifyExperimentArgs
from repo2ree_protocol.frames import LogSink
from repo2ree_protocol.outputs import VerifyExperimentOutputs
from repo2ree_protocol.result import ActionResult
from repo2ree_ree.digest import Digest
from repo2ree_ree.model import ExperimentDefinition, Ree
from repo2ree_ree.receipt import RunExperimentReceipt, VerifyExperimentReceipt


def handle_verify_experiment(
    args: VerifyExperimentArgs,
    *,
    layout: ReeLayout,
    run_id: str,
    log: LogSink,
    is_canceled: CancelCheck,
) -> ActionResult:
    store = ReeDirectory(layout)
    if not store.manifest_exists():
        return ActionResult.failed("precondition", "no REE here: run `ree initialize-ree` first")
    try:
        ree = load_ree(layout, store)
        experiment, run = verified_run(ree, args.experiment_name)
        if not args.again and (current := _current(ree, experiment.name)) is not None:
            log("system", "info", f"{experiment.name} is verified: nothing to do (--again verifies it anyway)")
            return _succeeded(experiment.name, current)
        workspace = lay_out_run(layout, ree, run_id, environment=False)
        _check_verify_script(experiment, workspace)
        outputs_digest = _laid_back(layout, experiment, workspace, run)
        launch = declared_launch(ree.subject.definition.launch, workspace)
    except ReePreconditionError as exc:
        log("system", "error", f"cannot verify_experiment: {exc}")
        return ActionResult.failed("precondition", f"cannot verify_experiment: {exc}")
    except Exception as exc:
        return failed_from_exception(exc, f"failed to load verify_experiment inputs: {exc}")

    log("system", "info", f"checking the outputs of run {run.run_id}: {outputs_digest}")
    before_revision = revision_of(ree)
    timer = OperationTimer.start()
    log("system", "info", OBSERVING)
    outcome = run_verification(
        workspace=workspace,
        verify_script=str(experiment.verify_script_path),
        launch=launch,
        capture=author_capture(ree),
        log=log,
        is_canceled=is_canceled,
        observed_environment=scan_excludes(layout),
    )
    if outcome.status != "succeeded":
        discard(outcome.environment)
    if outcome.status == "canceled":
        return ActionResult(status="canceled")
    if outcome.status != "succeeded":
        failed = VerifyExperimentOutputs(experiment_name=experiment.name, exit_code=outcome.exit_code, verdict="fail")
        return ActionResult.failed(
            "execution",
            f"the verify script of {experiment.name} did not accept the outputs of run {run.run_id}",
            exit_code=outcome.exit_code or 1,
            outputs=failed.model_dump(mode="json", exclude_none=True),
        )

    try:
        observed = observed_environment(outcome.environment, layout)
    except OSError as exc:
        discard(outcome.environment)
        return failed_from_exception(exc, f"failed to keep the working environment's SBOM: {exc}")
    tell(observed, log)
    timing = timer.finish()
    receipt = VerifyExperimentReceipt(
        **receipt_envelope(run_id, timing),
        experiment_name=experiment.name,
        snapshot_digest=run.snapshot_digest,
        verify_script_digest=experiment.verify_script_digest,
        verified_run_id=run.run_id,
        verified_output_digest=outputs_digest,
        working_environment=observed,
        launch_script_digest=ree.subject.definition.launch.launch_script_digest,
        extra_files_digest=ree.subject.definition.extra_files_digest,
        launched=outcome.launched,
        captured=kept_captures(outcome.captured, outcome.listing, layout),
    )
    committed = commit_receipt(ree, receipt)
    try:
        save_ree(layout, store, committed, expected_revision=before_revision)
    except ReeRevisionConflictError as exc:
        log("system", "error", str(exc))
        return ActionResult.failed("conflict", str(exc), retryable=True)
    except Exception as exc:
        log("system", "error", f"failed to commit verify_experiment receipt: {exc}")
        return failed_from_exception(exc, f"failed to commit verify_experiment receipt: {exc}")
    log(
        "system",
        "info",
        f"verify_experiment succeeded in {format_duration_ms(timing.duration_ms)} (duration_ms={timing.duration_ms})",
    )
    return _succeeded(experiment.name, receipt)


def verified_run(ree: Ree, experiment_name: str) -> tuple[ExperimentDefinition, RunExperimentReceipt]:
    if ree.seal is not None:
        raise ReePreconditionError("a sealed REE cannot run author operations")
    experiment = next((item for item in ree.subject.definition.experiments if item.name == experiment_name), None)
    if experiment is None:
        raise ReePreconditionError(f"experiment {experiment_name!r} is not defined")
    if not experiment.output_paths:
        raise ReePreconditionError(
            f"experiment {experiment.name!r} declares no outputs, and a verification checks the outputs its run "
            f"kept: declare them (patch-ree-definition --experiment {experiment.name} --output PATH) and run it again"
        )
    run = ree.subject.receipts.experiments.get(experiment.name)
    if run is None or run.run.produced_output_digest is None:
        raise ReePreconditionError(f"experiment {experiment.name!r} has kept no outputs yet: run it first")
    return experiment, run


def _current(ree: Ree, experiment_name: str) -> VerifyExperimentReceipt | None:
    receipt = ree.subject.receipts.verifications.get(experiment_name)
    step = next((item.verify for item in audit(ree).experiments if item.name == experiment_name), None)
    return receipt if receipt is not None and step is not None and step.evidence == "current" else None


def _check_verify_script(experiment: ExperimentDefinition, workspace: Path) -> None:
    path = workspace / str(experiment.verify_script_path)
    if not path.is_file():
        raise ReePreconditionError("the verification script is missing")
    if digest_file(path) != experiment.verify_script_digest or path.stat().st_size != experiment.verify_script_size:
        raise ReePreconditionError("the verification script does not match its definition")


def _laid_back(
    layout: ReeLayout, experiment: ExperimentDefinition, workspace: Path, run: RunExperimentReceipt
) -> Digest:
    laid = lay_back_outputs(
        layout.results_dir(experiment.name), workspace, [str(path) for path in experiment.output_paths]
    )
    if laid is None or laid != run.run.produced_output_digest:
        raise ReePreconditionError(
            f"the outputs kept of run {run.run_id} are not the ones it recorded, or the experiment now declares "
            "others: run it again"
        )
    return laid


def _succeeded(experiment_name: str, receipt: VerifyExperimentReceipt) -> ActionResult:
    outputs = VerifyExperimentOutputs(experiment_name=experiment_name, exit_code=0, verdict="pass", receipt=receipt)
    return ActionResult(status="succeeded", exit_code=0, outputs=outputs.model_dump(mode="json", exclude_none=True))
