from __future__ import annotations

import platform
import socket
from pathlib import Path

from repo2ree_core.digests import digest_file
from repo2ree_core.domain.ree.audit import audit
from repo2ree_core.domain.ree.envelope import receipt_envelope
from repo2ree_core.domain.ree.transitions import ReePreconditionError, commit_receipt, revision_of
from repo2ree_core.execution.capture import author_capture
from repo2ree_core.execution.launch import declared_launch
from repo2ree_core.execution.scripts import ScriptRun, run_script
from repo2ree_core.failures import failed_from_exception
from repo2ree_core.operations.steps.source_repository import lay_out_run
from repo2ree_core.operations.steps.working_environment import (
    OBSERVING,
    discard,
    observed_environment,
    prune_sboms,
    scan_excludes,
    tell,
)
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_core.persistence.repository import ReeRevisionConflictError, load_ree, save_ree
from repo2ree_core.processes import CancelCheck
from repo2ree_core.time_utils import OperationTimer
from repo2ree_protocol.command import CheckWorkingEnvironmentArgs
from repo2ree_protocol.frames import LogSink
from repo2ree_protocol.outputs import RunnableOperationOutputs
from repo2ree_protocol.result import ActionResult
from repo2ree_ree.environment import EnvironmentObservation, ObservedKernel
from repo2ree_ree.hardware import HardwareObservation
from repo2ree_ree.model import CheckWorkingEnvironmentDefinition, Ree
from repo2ree_ree.receipt import CheckWorkingEnvironmentReceipt

_LABEL = "check_working_environment"


def declared_check(ree: Ree, workspace: Path) -> CheckWorkingEnvironmentDefinition:
    declared = ree.subject.definition.check_working_environment
    path = workspace / str(declared.check_working_environment_script_path)
    if not path.is_file():
        raise ReePreconditionError(f"the check script is missing: {declared.check_working_environment_script_path}")
    if digest_file(path) != declared.check_working_environment_script_digest:
        raise ReePreconditionError("the check script does not match its definition")
    return declared


def _current_receipt(ree: Ree) -> CheckWorkingEnvironmentReceipt | None:
    receipt = ree.subject.receipts.check_working_environment
    if receipt is None or audit(ree).check_working_environment.evidence != "current":
        return None
    return receipt if _observed_here(receipt.working_environment) else None


def _observed_here(observed: EnvironmentObservation) -> bool:
    hardware, kernel = observed.hardware, observed.kernel
    return (
        isinstance(hardware, HardwareObservation)
        and isinstance(kernel, ObservedKernel)
        and hardware.host.hostname == socket.gethostname()
        and kernel.release == platform.release()
    )


def handle_check_working_environment(
    args: CheckWorkingEnvironmentArgs = CheckWorkingEnvironmentArgs(),  # noqa: B008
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
        if ree.seal is not None:
            raise ReePreconditionError("a sealed REE cannot run author operations")
        if not args.again and (current := _current_receipt(ree)) is not None:
            log("system", "info", "the working environment passed its check on this host: nothing to do")
            outputs = RunnableOperationOutputs(subject_name="working environment", exit_code=0, receipt=current)
            return ActionResult(
                status="succeeded", exit_code=0, outputs=outputs.model_dump(mode="json", exclude_none=True)
            )
        workspace = lay_out_run(layout, ree, run_id, environment=False)
        declared = declared_check(ree, workspace)
        launch = declared_launch(ree.subject.definition.launch, workspace)
    except ReePreconditionError as exc:
        log("system", "error", f"cannot {_LABEL}: {exc}")
        return ActionResult.failed("precondition", f"cannot {_LABEL}: {exc}")
    except Exception as exc:
        return failed_from_exception(exc, f"failed to load {_LABEL} inputs: {exc}")

    before_revision = revision_of(ree)
    script = str(declared.check_working_environment_script_path)
    timer = OperationTimer.start()
    excluded = scan_excludes(layout)
    log("system", "info", OBSERVING)
    outcome = run_script(
        ScriptRun(
            workspace,
            "working",
            script=script,
            launch=launch,
            capture=author_capture(ree),
            observed_environment=excluded,
        ),
        log=log,
        is_canceled=is_canceled,
    )
    outputs = RunnableOperationOutputs(subject_name="working environment", exit_code=outcome.exit_code)
    if outcome.status != "succeeded":
        discard(outcome.environment)
    if outcome.status == "canceled":
        log("system", "warn", f"{_LABEL} canceled")
        return ActionResult(status="canceled", outputs=outputs.model_dump(mode="json", exclude_none=True))
    if outcome.status != "succeeded":
        exit_code = outcome.exit_code or 1
        log("system", "error", f"the working environment does not pass its check (exit code {exit_code})")
        return ActionResult.failed(
            "execution",
            f"{_LABEL} failed",
            exit_code=exit_code,
            outputs=outputs.model_dump(mode="json", exclude_none=True),
        )
    try:
        observed = observed_environment(outcome.environment, layout)
    except OSError as exc:
        discard(outcome.environment)
        return failed_from_exception(exc, f"failed to keep the working environment's SBOM: {exc}")
    tell(observed, log)
    timing = timer.finish()
    receipt = CheckWorkingEnvironmentReceipt(
        **receipt_envelope(run_id, timing),
        check_working_environment_script_digest=declared.check_working_environment_script_digest,
        exit_code=0,
        working_environment=observed,
        launch_script_digest=ree.subject.definition.launch.launch_script_digest,
        launched=outcome.launched,
        captured=outcome.captured,
    )
    committed = commit_receipt(ree, receipt)
    try:
        save_ree(layout, store, committed, expected_revision=before_revision)
        prune_sboms(layout, committed)
    except ReeRevisionConflictError as exc:
        log("system", "error", str(exc))
        return ActionResult.failed("conflict", str(exc), retryable=True)
    except Exception as exc:
        log("system", "error", f"failed to commit {_LABEL} receipt: {exc}")
        return failed_from_exception(exc, f"failed to commit {_LABEL} receipt: {exc}")
    outputs.receipt = receipt
    log("system", "info", "the working environment passes its check")
    return ActionResult(status="succeeded", exit_code=0, outputs=outputs.model_dump(mode="json", exclude_none=True))
