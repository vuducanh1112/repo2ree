from __future__ import annotations

import socket
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, Protocol

from repo2ree_core.execution.launch import Launch, launched_command, read_launched
from repo2ree_core.execution.variables import new_record, observed, read_snapshot, recording
from repo2ree_core.processes import CancelCheck, format_argv, run_streaming_process
from repo2ree_protocol.frames import LogSink
from repo2ree_protocol.result import ActionStatus
from repo2ree_ree.model import Ree
from repo2ree_ree.paths import resolve_within, validate_relative_path
from repo2ree_ree.primitives import VariableName
from repo2ree_ree.receipt import Launched
from repo2ree_ree.variables import ObservedVariables
from repo2ree_telemetry.bootstrap import get_tracer
from repo2ree_telemetry.spans import ScriptSpanAttrs, record_command_status, record_span_facts

tracer = get_tracer(__name__)

ScriptEnvironment = Literal["working", "experiment"]
NOTHING = ("true",)


@dataclass(frozen=True)
class ScriptRun:
    workspace: Path
    environment: ScriptEnvironment
    script: str | None = None
    activation: str | None = None
    launch: Launch | None = None
    recorded_variables: tuple[VariableName, ...] = ()

    def __post_init__(self) -> None:
        if self.environment == "experiment" and self.activation is None:
            raise ValueError("a run in the experiment environment enters it through its activation")
        if self.environment == "working" and self.activation is not None:
            raise ValueError("a run in the working environment has no activation")
        if self.environment == "working" and self.script is None:
            raise ValueError("nothing to run: no script and no activation")
        for path in (self.script, self.activation):
            if path is not None:
                validate_relative_path(path)


@dataclass(frozen=True)
class Observations:
    launched: Launched | None = None
    variables: ObservedVariables | None = None
    reached_script: bool = True


@dataclass(frozen=True)
class ScriptOutcome:
    status: ActionStatus
    exit_code: int | None = None
    captured_stdout: str = ""
    captured_stderr: str = ""
    observations: Observations = field(default_factory=Observations)

    @property
    def launched(self) -> Launched | None:
        return self.observations.launched

    @property
    def variables(self) -> ObservedVariables | None:
        return self.observations.variables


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
        return replace(
            observations,
            variables=observed(
                inside.snapshot if inside is not None else None,
                outside.snapshot if outside is not None else None,
                self.recorded,
            ),
            reached_script=inside is not None,
        )


def recorded_variables(ree: Ree) -> tuple[VariableName, ...]:
    return ree.subject.definition.recorded_variables or ()


def layers_of(run: ScriptRun) -> tuple[Layer, ...]:
    workspace = run.workspace.resolve()
    before_activation = VariableSnapshot(new_record(workspace)) if run.activation is not None else None
    layers: list[Layer] = [VariablesSeen(new_record(workspace), before_activation, run.recorded_variables)]
    if run.activation is not None:
        layers.append(Activation(run.activation, alone=run.script is None))
    if before_activation is not None:
        layers.append(before_activation)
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
        layers = layers_of(run)
        for layer in layers:
            command = layer.wrap(command)
            if (line := layer.described()) is not None:
                log("system", "info", f"  {line}")
        result = run_streaming_process(command, log=log, cwd=workspace, is_canceled=is_canceled)
        observations = Observations()
        for layer in layers:
            observations = layer.observe(observations)
        _log_where(observations.launched, log)
        status: ActionStatus = (
            "canceled" if result.canceled or is_canceled() else "succeeded" if result.returncode == 0 else "failed"
        )
        if status == "succeeded" and not observations.reached_script:
            status = "failed"
            log("system", "error", _never_reached(run))
        record_command_status(span, status)
        return ScriptOutcome(status, result.returncode, result.stdout, result.stderr, observations)


def _never_reached(run: ScriptRun) -> str:
    handing = [
        *([f"the activation {run.activation}"] if run.activation is not None else []),
        *([f"the launch {run.launch.script}"] if run.launch is not None else []),
    ]
    through = " or ".join(handing) or "its shell"
    return (
        f"{run.script or 'the activation alone'} never ran: {through} exited 0 without handing over to it "
        '(an activation or a launch ends with exec "$@")'
    )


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
