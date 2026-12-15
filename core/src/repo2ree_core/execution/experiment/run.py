from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from repo2ree_core.execution.capture import CapturePolicy
from repo2ree_core.execution.environment import SeenEnvironment
from repo2ree_core.execution.experiment.spec import RunnableSpec
from repo2ree_core.execution.launch import Launch
from repo2ree_core.execution.scripts import ScriptOutcome, ScriptRun, run_script
from repo2ree_core.processes import CancelCheck
from repo2ree_protocol.frames import LogSink
from repo2ree_protocol.result import ActionStatus
from repo2ree_ree.capture import RunCaptures
from repo2ree_ree.receipt import Launched
from repo2ree_ree.tracing import FileAccessListing
from repo2ree_telemetry.bootstrap import get_tracer
from repo2ree_telemetry.spans import ScriptSpanAttrs, record_current_span_facts, record_exit_code

tracer = get_tracer(__name__)


class RunnableRunOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject_name: str
    exit_code: int | None = None


@dataclass
class ExperimentRunOutcome:
    status: ActionStatus
    run_outputs: RunnableRunOutputs
    launched: Launched | None = None
    captured: RunCaptures | None = None
    environment: SeenEnvironment | None = None
    experiment_environment: SeenEnvironment | None = None
    listing: FileAccessListing | None = None


def run_runnable(
    *,
    workspace: Path,
    runnable: RunnableSpec,
    label: str,
    run_id: str,
    log: LogSink,
    is_canceled: CancelCheck,
) -> ExperimentRunOutcome:
    workspace = workspace.resolve()
    outputs = RunnableRunOutputs(subject_name=label)
    record_current_span_facts({"runnable.subject": label, "runnable.run_id": run_id})
    try:
        with tracer.start_as_current_span("runnable.run") as span:
            ScriptSpanAttrs(path=runnable.run_script or runnable.activate_script).apply(span)
            outcome = run_script(
                ScriptRun(
                    workspace,
                    "experiment",
                    script=runnable.run_script or None,
                    activation=runnable.activate_script,
                    launch=runnable.launch,
                    capture=runnable.capture,
                    observed_environment=runnable.observed_environment,
                    observed_experiment_environment=runnable.observed_experiment_environment,
                ),
                log=log,
                is_canceled=is_canceled,
            )
            record_exit_code(span, outcome.exit_code)
    except Exception as exc:  # noqa: BLE001
        log("system", "error", f"Run failed: {exc}")
        return ExperimentRunOutcome(status="failed", run_outputs=outputs)

    log(
        "system",
        "info" if outcome.status == "succeeded" else "error",
        f"Run {outcome.status} (exit code {outcome.exit_code})",
    )
    outputs.exit_code = outcome.exit_code
    return ExperimentRunOutcome(
        status=outcome.status,
        run_outputs=outputs,
        launched=outcome.launched,
        captured=outcome.captured,
        environment=outcome.environment,
        experiment_environment=outcome.experiment_environment,
        listing=outcome.listing,
    )


def run_verification(
    *,
    workspace: Path,
    verify_script: str,
    launch: Launch | None,
    capture: CapturePolicy,
    log: LogSink,
    is_canceled: CancelCheck,
    observed_environment: tuple[str, ...] | None = None,
) -> ScriptOutcome:
    with tracer.start_as_current_span("runnable.verify") as span:
        ScriptSpanAttrs(path=verify_script).apply(span)
        outcome = run_script(
            ScriptRun(
                workspace.resolve(),
                "working",
                script=verify_script,
                launch=launch,
                capture=capture,
                observed_environment=observed_environment,
            ),
            log=log,
            is_canceled=is_canceled,
        )
        record_exit_code(span, outcome.exit_code)
    verdict = "PASS" if outcome.status == "succeeded" else outcome.status.upper()
    log("system", "info" if outcome.status == "succeeded" else "error", f"Verdict: {verdict}")
    return outcome
