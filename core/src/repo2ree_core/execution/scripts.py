from __future__ import annotations

import socket
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, Protocol

from opentelemetry.trace import Span

from repo2ree_core.execution.capture import CapturePolicy
from repo2ree_core.execution.environment import RECORD_PREFIX as ENVIRONMENT_RECORD_PREFIX
from repo2ree_core.execution.environment import EnvironmentSeen, SeenEnvironment
from repo2ree_core.execution.environment import new_record as new_environment_record
from repo2ree_core.execution.hardware import RECORD_PREFIX as HARDWARE_RECORD_PREFIX
from repo2ree_core.execution.hardware import described as described_hardware
from repo2ree_core.execution.hardware import new_record as new_hardware_record
from repo2ree_core.execution.hardware import read_hardware
from repo2ree_core.execution.launch import RECORD_PREFIX as LAUNCHED_RECORD_PREFIX
from repo2ree_core.execution.launch import Launch, launched_command, read_launched
from repo2ree_core.execution.tools import TOOLS_DIR, InjectedTool, InjectedTools, inject_tools
from repo2ree_core.execution.tracing import RECORD_PREFIX as TRACE_RECORD_PREFIX
from repo2ree_core.execution.tracing import (
    TraceRecord,
    described_traces,
    file_access_of,
    network_of,
    processes_of,
    read_trace,
    traced_calls,
    tracing,
)
from repo2ree_core.execution.tracing import new_record as new_trace_record
from repo2ree_core.execution.variables import RECORD_PREFIX as VARIABLES_RECORD_PREFIX
from repo2ree_core.execution.variables import new_record, observed, read_snapshot, recording
from repo2ree_core.execution.workspace_writes import WorkspaceState, workspace_state, workspace_writes
from repo2ree_core.execution.workspace_writes import described as described_writes
from repo2ree_core.hardware.recorded import recording as recording_hardware
from repo2ree_core.processes import CancelCheck, format_argv, run_streaming_process
from repo2ree_protocol.frames import LogSink
from repo2ree_protocol.result import ActionStatus
from repo2ree_ree.capture import Capture, NotCaptured, RunCaptures, WorkspaceWrites
from repo2ree_ree.hardware import HardwareObservation
from repo2ree_ree.paths import resolve_within, validate_relative_path
from repo2ree_ree.primitives import VariableName
from repo2ree_ree.receipt import Launched
from repo2ree_ree.tracing import FileAccess, NetworkAccess, ProcessesStarted
from repo2ree_ree.variables import ObservedVariables
from repo2ree_telemetry.bootstrap import get_tracer
from repo2ree_telemetry.spans import ScriptSpanAttrs, record_command_status, record_span_facts

tracer = get_tracer(__name__)

ScriptEnvironment = Literal["working", "experiment"]
NOTHING = ("true",)
REE_RECORDS = (
    LAUNCHED_RECORD_PREFIX,
    VARIABLES_RECORD_PREFIX,
    HARDWARE_RECORD_PREFIX,
    TRACE_RECORD_PREFIX,
    ENVIRONMENT_RECORD_PREFIX,
    TOOLS_DIR,
)
TURNED_OFF = NotCaptured(reason="turned_off")
_NAMED: dict[Capture, str] = {
    "hardware": "hardware",
    "processes": "processes",
    "network": "network",
    "file_access": "file access",
    "variables": "variables",
    "workspace_writes": "workspace writes",
}
_TRACED: tuple[Capture, ...] = ("processes", "network", "file_access")


@dataclass(frozen=True)
class ScriptRun:
    workspace: Path
    environment: ScriptEnvironment
    script: str | None = None
    activation: str | None = None
    launch: Launch | None = None
    capture: CapturePolicy = field(default_factory=CapturePolicy)
    observed_environment: tuple[str, ...] | None = None
    observed_experiment_environment: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if self.environment == "experiment" and self.activation is None:
            raise ValueError("a run in the experiment environment enters it through its activation")
        if self.environment == "working" and self.activation is not None:
            raise ValueError("a run in the working environment has no activation")
        if self.observed_experiment_environment is not None and self.activation is None:
            raise ValueError("only a run in the experiment environment observes it")
        if self.environment == "working" and self.script is None:
            raise ValueError("nothing to run: no script and no activation")
        for path in (self.script, self.activation):
            if path is not None:
                validate_relative_path(path)


@dataclass(frozen=True)
class Observations:
    launched: Launched | None = None
    variables: ObservedVariables | NotCaptured = TURNED_OFF
    hardware: HardwareObservation | NotCaptured = TURNED_OFF
    processes: ProcessesStarted | NotCaptured = TURNED_OFF
    network: NetworkAccess | NotCaptured = TURNED_OFF
    file_access: FileAccess | NotCaptured = TURNED_OFF
    environment: SeenEnvironment | None = None
    experiment_environment: SeenEnvironment | None = None


@dataclass(frozen=True)
class ScriptOutcome:
    status: ActionStatus
    exit_code: int | None = None
    captured_stdout: str = ""
    captured_stderr: str = ""
    launched: Launched | None = None
    captured: RunCaptures | None = None
    environment: SeenEnvironment | None = None
    experiment_environment: SeenEnvironment | None = None

    @property
    def variables(self) -> ObservedVariables | None:
        return self.captured.observed_variables() if self.captured is not None else None


class Layer(Protocol):
    def wrap(self, command: list[str]) -> list[str]: ...

    def described(self) -> str | None: ...

    def observe(self, observations: Observations) -> Observations: ...


@dataclass(frozen=True)
class Activation:
    script: str
    alone: bool = False

    def wrap(self, command: list[str]) -> list[str]:
        return ["sh", self.script, *command]

    def described(self) -> str | None:
        return None if self.alone else f"in the experiment environment, entered through {self.script}"

    def observe(self, observations: Observations) -> Observations:
        return observations


@dataclass
class Launching:
    launch: Launch
    workspace: Path
    record: Path | None = None

    def wrap(self, command: list[str]) -> list[str]:
        wrapped, self.record = launched_command(self.workspace, self.launch, command)
        return wrapped

    def described(self) -> str | None:
        if not self.launch.options:
            return None
        return f"launched through {self.launch.script} with {' '.join(self.launch.options)}"

    def observe(self, observations: Observations) -> Observations:
        if self.record is None:
            return observations
        return replace(observations, launched=read_launched(self.record))


@dataclass(frozen=True)
class VariableSnapshot:
    record: Path

    def wrap(self, command: list[str]) -> list[str]:
        return recording(self.record, command)

    def described(self) -> str | None:
        return None

    def observe(self, observations: Observations) -> Observations:
        return observations


@dataclass(frozen=True)
class VariablesSeen:
    record: Path
    before_activation: VariableSnapshot | None
    recorded: tuple[VariableName, ...]

    def wrap(self, command: list[str]) -> list[str]:
        return recording(self.record, command)

    def described(self) -> str | None:
        return None

    def observe(self, observations: Observations) -> Observations:
        inside = read_snapshot(self.record)
        outside = read_snapshot(self.before_activation.record) if self.before_activation is not None else None
        if inside is None:
            return replace(observations, variables=_failed(_UNWRITTEN))
        if inside.snapshot is None:
            return replace(observations, variables=_failed("env -0 is not available where the script ran"))
        try:
            seen = observed(inside.snapshot, outside.snapshot if outside is not None else None, self.recorded)
        except ValueError as exc:
            return replace(observations, variables=_failed(f"the snapshot could not be read: {exc}"))
        return replace(observations, variables=seen if seen is not None else _failed(_UNWRITTEN))


@dataclass(frozen=True)
class HardwareSeen:
    record: Path

    def wrap(self, command: list[str]) -> list[str]:
        return recording_hardware(self.record, command)

    def described(self) -> str | None:
        return None

    def observe(self, observations: Observations) -> Observations:
        return replace(observations, hardware=read_hardware(self.record))


@dataclass(frozen=True)
class Traced:
    record: TraceRecord
    root: tuple[str, ...] | None
    capture: CapturePolicy

    def wrap(self, command: list[str]) -> list[str]:
        calls = traced_calls(network=self.capture.captures("network"), file_access=self.capture.captures("file_access"))
        return tracing(self.record, calls, command)

    def described(self) -> str | None:
        return None

    def observe(self, observations: Observations) -> Observations:
        tally, why = read_trace(self.record, self.root)
        if tally is None:
            return self.failed(observations, why or "the trace could not be read")
        captures = self.capture.captures
        return replace(
            observations,
            processes=processes_of(tally) if captures("processes") else TURNED_OFF,
            network=network_of(tally) if captures("network") else TURNED_OFF,
            file_access=file_access_of(tally) if captures("file_access") else TURNED_OFF,
        )

    def failed(self, observations: Observations, detail: str) -> Observations:
        self.record.remove()

        def gap(capture: Capture) -> NotCaptured:
            return _failed(detail) if self.capture.captures(capture) else TURNED_OFF

        return replace(observations, processes=gap("processes"), network=gap("network"), file_access=gap("file_access"))


_UNWRITTEN = (
    "the snapshot was not written: the workspace may not be writable where the script ran, the script may have "
    'removed it, or the activation or the launch did not hand over with exec "$@"'
)


def _failed(detail: str) -> NotCaptured:
    return NotCaptured(reason="failed", detail=detail)


def injected_for(run: ScriptRun) -> tuple[InjectedTool, ...]:
    observes = run.observed_environment is not None or run.observed_experiment_environment is not None
    traces = any(run.capture.captures(capture) for capture in _TRACED)
    return (*(("syft",) if observes else ()), *(("strace",) if traces else ()))


def layers_of(run: ScriptRun, tools: InjectedTools) -> tuple[Layer, ...]:
    workspace = run.workspace.resolve()
    layers: list[Layer] = []
    if run.capture.captures("hardware") and _observed_where(run) is None:
        layers.append(HardwareSeen(new_hardware_record(workspace)))
    before_activation = None
    if run.capture.captures("variables"):
        before_activation = VariableSnapshot(new_record(workspace)) if run.activation is not None else None
        layers.append(VariablesSeen(new_record(workspace), before_activation, run.capture.recorded_variables))
    if run.observed_experiment_environment is not None:
        record = new_environment_record(workspace)
        layers.append(EnvironmentSeen(record, run.observed_experiment_environment, tools, place="experiment"))
    if run.activation is not None:
        layers.append(Activation(run.activation, alone=run.script is None))
    if any(run.capture.captures(capture) for capture in _TRACED):
        root = ("sh", run.script) if run.script is not None else None
        layers.append(Traced(new_trace_record(workspace), root, run.capture))
    if before_activation is not None:
        layers.append(before_activation)
    if run.observed_environment is not None:
        layers.append(EnvironmentSeen(new_environment_record(workspace), run.observed_environment, tools))
    if run.launch is not None:
        layers.append(Launching(run.launch, workspace))
    return tuple(layers)


def run_script(run: ScriptRun, *, log: LogSink, is_canceled: CancelCheck = lambda: False) -> ScriptOutcome:
    workspace = run.workspace.resolve()
    with tracer.start_as_current_span("script.run") as span:
        ScriptSpanAttrs(path=run.script or run.activation or "").apply(span)
        missing = _missing(workspace, run)
        if missing is not None:
            log("system", "error", missing)
            record_span_facts(span, {"script.error": missing})
            return ScriptOutcome("failed", 1)
        command = ["sh", run.script] if run.script is not None else list(NOTHING)
        log("system", "info", f"$ {format_argv(['sh', run.script or run.activation or ''])}")
        if run.environment == "working":
            log("system", "info", "  in the working environment")
        elif run.script is None:
            log("system", "info", "  the activation alone: it enters the experiment environment and runs nothing there")
        tools = inject_tools(workspace, injected_for(run))
        try:
            return _run_with(run, workspace, tools, command, span, log, is_canceled)
        finally:
            tools.remove()


def _run_with(
    run: ScriptRun,
    workspace: Path,
    tools: InjectedTools,
    command: list[str],
    span: Span,
    log: LogSink,
    is_canceled: CancelCheck,
) -> ScriptOutcome:
    layers = layers_of(run, tools)
    for layer in layers:
        command = layer.wrap(command)
        if (line := layer.described()) is not None:
            log("system", "info", f"  {line}")
    before = _state_before(workspace, run.capture)
    result = run_streaming_process(command, log=log, cwd=workspace, is_canceled=is_canceled)
    observations = _observed(layers, log)
    _log_where(observations.launched, log)
    captured = RunCaptures(
        hardware=_hardware(run, observations),
        processes=observations.processes,
        network=observations.network,
        file_access=observations.file_access,
        variables=observations.variables,
        workspace_writes=_writes_after(before, workspace),
    )
    _tell_captured(captured, log)
    status: ActionStatus = (
        "canceled" if result.canceled or is_canceled() else "succeeded" if result.returncode == 0 else "failed"
    )
    record_command_status(span, status)
    return ScriptOutcome(
        status,
        result.returncode,
        result.stdout,
        result.stderr,
        observations.launched,
        captured,
        observations.environment,
        observations.experiment_environment,
    )


def _observed_where(run: ScriptRun) -> Literal["working", "experiment"] | None:
    if run.observed_experiment_environment is not None:
        return "experiment"
    if run.observed_environment is not None:
        return "working"
    return None


def _hardware(run: ScriptRun, observations: Observations) -> HardwareObservation | NotCaptured:
    where = _observed_where(run)
    if where is None or not run.capture.captures("hardware"):
        return observations.hardware
    seen = observations.experiment_environment if where == "experiment" else observations.environment
    return seen.hardware if seen is not None else _failed("what the run observed could not be read")


def _state_before(workspace: Path, capture: CapturePolicy) -> WorkspaceState | NotCaptured:
    if not capture.captures("workspace_writes"):
        return TURNED_OFF
    try:
        return workspace_state(workspace, ree_records=REE_RECORDS)
    except Exception as exc:  # noqa: BLE001
        return _failed(f"the workspace could not be read before the run: {exc}")


def _writes_after(before: WorkspaceState | NotCaptured, workspace: Path) -> WorkspaceWrites | NotCaptured:
    if isinstance(before, NotCaptured):
        return before
    try:
        return workspace_writes(before, workspace_state(workspace, ree_records=REE_RECORDS), workspace)
    except Exception as exc:  # noqa: BLE001
        return _failed(f"the workspace could not be read after the run: {exc}")


def _observed(layers: tuple[Layer, ...], log: LogSink) -> Observations:
    observations = Observations()
    for layer in layers:
        try:
            observations = layer.observe(observations)
        except Exception as exc:  # noqa: BLE001
            log("system", "warn", f"what the run recorded could not be read: {exc}")
            if isinstance(layer, VariablesSeen):
                observations = replace(observations, variables=_failed(f"the snapshot could not be read: {exc}"))
            if isinstance(layer, HardwareSeen):
                observations = replace(observations, hardware=_failed(f"the record could not be read: {exc}"))
            if isinstance(layer, Traced):
                observations = layer.failed(observations, f"the trace could not be read: {exc}")
    return observations


def _tell_captured(captured: RunCaptures, log: LogSink) -> None:
    for line in described_traces(captured):
        log("system", "info", line)
    if isinstance(captured.hardware, HardwareObservation):
        log("system", "info", f"ran on {described_hardware(captured.hardware)}")
    if isinstance(captured.workspace_writes, WorkspaceWrites):
        log("system", "info", described_writes(captured.workspace_writes))
    for capture in _NAMED:
        outcome = getattr(captured, capture)
        if isinstance(outcome, NotCaptured) and outcome.reason == "failed":
            log("system", "warn", f"{_NAMED[capture]} not captured: {outcome.detail}")


def _missing(workspace: Path, run: ScriptRun) -> str | None:
    checks: Sequence[tuple[str | None, str]] = (
        (run.script, "script"),
        (run.activation, "activate experiment environment script"),
    )
    for path, label in checks:
        if path is None:
            continue
        resolved = resolve_within(workspace, path)
        if resolved is None:
            return f"{label} escapes workspace: {path}"
        if not resolved.is_file():
            return f"{label} not found: {path}"
    return None


def _log_where(launched: Launched | None, log: LogSink) -> None:
    if launched is None:
        return
    if launched.slurm_job_id:
        log("system", "info", f"launched on {launched.node}, Slurm job {launched.slurm_job_id}")
    elif launched.node != socket.gethostname():
        log("system", "info", f"launched on {launched.node}")
