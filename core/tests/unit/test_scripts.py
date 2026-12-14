from __future__ import annotations

from pathlib import Path

import pytest

from repo2ree_core.digests import digest_file
from repo2ree_core.execution import scripts
from repo2ree_core.execution import workspace_writes as workspace_writes_module
from repo2ree_core.execution.capture import CapturePolicy
from repo2ree_core.execution.environment import SeenEnvironment
from repo2ree_core.execution.hardware import RECORD_PREFIX as HARDWARE_RECORD_PREFIX
from repo2ree_core.execution.launch import RECORD_PREFIX, Launch, read_launched
from repo2ree_core.execution.scripts import ScriptRun, run_script
from repo2ree_core.execution.variables import RECORD_PREFIX as VARIABLES_RECORD_PREFIX
from repo2ree_core.execution.variables import read_snapshot
from repo2ree_core.hardware.observe import observe_hardware
from repo2ree_ree.capture import NotCaptured, WorkspaceWrites
from repo2ree_ree.hardware import HardwareObservation
from repo2ree_ree.primitives import LaunchOption, VariableName
from repo2ree_ree.reserved_paths import RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT, RESERVED_LAUNCH_SCRIPT
from repo2ree_ree.variables import ObservedVariable

STEP = ".ree/step.sh"


def _workspace(root: Path) -> Path:
    (root / ".ree").mkdir(parents=True)
    (root / STEP).write_text('printf "%s\\n" "${ENTERED:-outside}" > step.txt\n')
    (root / RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT).write_text(
        'printf "activation\\n" >> order.txt\nENTERED=inside\nexport ENTERED\nexec "$@"\n'
    )
    (root / RESERVED_LAUNCH_SCRIPT).write_text('printf "launch\\n" >> order.txt\nexec "$@"\n')
    return root


@pytest.mark.parametrize(
    ("environment", "script", "activation", "refused"),
    [
        ("experiment", STEP, None, "enters it through its activation"),
        ("working", STEP, RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT, "has no activation"),
        ("working", None, None, "nothing to run"),
    ],
)
def test_a_run_is_in_the_environment_it_names_and_only_the_experiments_has_an_activation(
    environment: str, script: str | None, activation: str | None, refused: str
) -> None:
    with pytest.raises(ValueError, match=refused):
        ScriptRun(Path(), environment, script=script, activation=activation)  # type: ignore[arg-type]


def test_the_activation_runs_inside_the_launch_and_the_script_inside_the_activation(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    logged: list[str] = []

    outcome = run_script(
        ScriptRun(
            workspace,
            "experiment",
            script=STEP,
            activation=RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT,
            launch=Launch(script=RESERVED_LAUNCH_SCRIPT),
        ),
        log=lambda _stream, _level, message: logged.append(message),
    )

    assert outcome.status == "succeeded"
    assert (workspace / "order.txt").read_text().splitlines() == ["launch", "activation"]
    assert (workspace / "step.txt").read_text() == "inside\n"
    assert outcome.launched is not None
    assert not list(workspace.glob(f"{RECORD_PREFIX}*"))
    assert logged[:2] == [
        f"$ sh {STEP}",
        f"  in the experiment environment, entered through {RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT}",
    ]
    assert not any("launch.sh" in message or "printf" in message for message in logged)


def test_the_activation_alone_runs_nothing_inside_it(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)

    logged: list[str] = []
    outcome = run_script(
        ScriptRun(workspace, "experiment", activation=RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT),
        log=lambda _stream, _level, message: logged.append(message),
    )

    assert outcome.status == "succeeded"
    assert (workspace / "order.txt").read_text() == "activation\n"
    assert not (workspace / "step.txt").exists()
    assert logged[:2] == [
        f"$ sh {RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT}",
        "  the activation alone: it enters the experiment environment and runs nothing there",
    ]


def test_a_working_environment_run_is_not_activated_and_a_reviewers_options_are_said(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    logged: list[str] = []
    launch = Launch(script=RESERVED_LAUNCH_SCRIPT, options=(LaunchOption("--partition=short"),))

    outcome = run_script(
        ScriptRun(workspace, "working", script=STEP, launch=launch),
        log=lambda _stream, _level, message: logged.append(message),
    )

    assert outcome.status == "succeeded"
    assert (workspace / "step.txt").read_text() == "outside\n"
    assert logged[:3] == [
        f"$ sh {STEP}",
        "  in the working environment",
        f"  launched through {RESERVED_LAUNCH_SCRIPT} with --partition=short",
    ]


def test_a_missing_activation_is_told_before_anything_runs(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    (workspace / RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT).unlink()
    logged: list[str] = []

    outcome = run_script(
        ScriptRun(workspace, "experiment", script=STEP, activation=RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT),
        log=lambda _stream, _level, message: logged.append(message),
    )

    assert (outcome.status, outcome.exit_code) == ("failed", 1)
    assert logged == [
        f"activate experiment environment script not found: {RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT}"
    ]
    assert not (workspace / "step.txt").exists()


def test_a_scripts_output_is_echoed_line_for_line_blank_lines_included(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    (workspace / STEP).write_text('printf "first\\n\\nthird\\r\\n"\n')
    echoed: list[str] = []

    run_script(
        ScriptRun(workspace, "working", script=STEP),
        log=lambda stream, _level, message: echoed.append(message) if stream == "stdout" else None,
    )

    assert echoed == ["first", "", "third"]


def _activation(workspace: Path, body: str) -> None:
    (workspace / RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT).write_text(body)


def test_a_scripts_variables_are_recorded_by_name_and_origin_and_only_declared_ones_with_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _workspace(tmp_path)
    _activation(
        workspace,
        'PATH="/opt/venv/bin:$PATH"\nENTERED=inside\nexport PATH ENTERED\nunset LEAVING\nexec "$@"\n',
    )
    monkeypatch.setenv("CI_TOKEN", "hunter2")
    monkeypatch.setenv("OMP_NUM_THREADS", "8")
    monkeypatch.setenv("LEAVING", "soon")

    outcome = run_script(
        ScriptRun(
            workspace,
            "experiment",
            script=STEP,
            activation=RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT,
            launch=Launch(script=RESERVED_LAUNCH_SCRIPT),
            capture=CapturePolicy(recorded_variables=(VariableName("OMP_NUM_THREADS"),)),
        ),
        log=lambda *_: None,
    )

    seen = outcome.variables
    assert seen is not None
    assert seen.named("ENTERED") == ObservedVariable(name=VariableName("ENTERED"), set_by="activation")
    assert seen.named("PATH") == ObservedVariable(name=VariableName("PATH"), set_by="activation")
    assert seen.named("CI_TOKEN") == ObservedVariable(name=VariableName("CI_TOKEN"))
    assert "hunter2" not in seen.model_dump_json()
    omp = seen.named("OMP_NUM_THREADS")
    assert omp is not None
    assert (omp.value, omp.set_by) == ("8", "inherited")
    assert seen.unset_by_activation == (VariableName("LEAVING"),)
    assert not {"PWD", "SHLVL", "_", "OLDPWD"} & {variable.name for variable in seen.variables}
    assert not list(workspace.glob(f"{VARIABLES_RECORD_PREFIX}*"))


def test_a_working_environment_run_records_every_variable_as_inherited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _workspace(tmp_path)
    monkeypatch.setenv("CI_TOKEN", "hunter2")

    seen = run_script(ScriptRun(workspace, "working", script=STEP), log=lambda *_: None).variables

    assert seen is not None
    assert {variable.set_by for variable in seen.variables} == {"inherited"}
    assert all(variable.value is None for variable in seen.variables)
    assert seen.unset_by_activation == ()


def test_an_activation_that_never_runs_the_script_leaves_the_status_to_its_exit_and_says_why_nothing_was_seen(
    tmp_path: Path,
) -> None:
    workspace = _workspace(tmp_path)
    _activation(workspace, "exit 0\n")
    logged: list[tuple[str, str]] = []

    outcome = run_script(
        ScriptRun(workspace, "experiment", script=STEP, activation=RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT),
        log=lambda _stream, level, message: logged.append((level, message)),
    )

    assert (outcome.status, outcome.exit_code) == ("succeeded", 0)
    assert outcome.captured is not None
    assert isinstance(outcome.captured.variables, NotCaptured)
    assert outcome.captured.variables.reason == "failed"
    assert 'exec "$@"' in (outcome.captured.variables.detail or "")
    assert any(level == "warn" and message.startswith("variables not captured:") for level, message in logged)
    assert not list(workspace.glob(f"{VARIABLES_RECORD_PREFIX}*"))


def test_a_shell_without_env_0_still_marks_the_script_as_reached(tmp_path: Path) -> None:
    record = tmp_path / f"{VARIABLES_RECORD_PREFIX}empty"
    record.write_bytes(b"")

    reached = read_snapshot(record)

    assert reached is not None
    assert reached.snapshot is None
    assert read_snapshot(tmp_path / f"{VARIABLES_RECORD_PREFIX}absent") is None


def _writes(outcome: scripts.ScriptOutcome) -> WorkspaceWrites:
    assert outcome.captured is not None
    writes = outcome.captured.workspace_writes
    assert isinstance(writes, WorkspaceWrites), writes
    return writes


def test_a_run_reports_what_it_created_modified_and_deleted_in_the_workspace(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    (workspace / "kept.txt").write_text("kept\n")
    (workspace / "changed.txt").write_text("before\n")
    (workspace / "gone.txt").write_text("gone\n")
    (workspace / ".git").mkdir()
    (workspace / STEP).write_text(
        "mkdir -p results\nprintf 'model\\n' > results/model.txt\nprintf 'after\\n' > changed.txt\n"
        "rm gone.txt\nln -s results/model.txt latest\ntouch .git/index\n"
    )
    logged: list[str] = []

    outcome = run_script(
        ScriptRun(workspace, "working", script=STEP, launch=Launch(script=RESERVED_LAUNCH_SCRIPT)),
        log=lambda _stream, _level, message: logged.append(message),
    )

    writes = _writes(outcome)
    changes = {str(write.path): (write.change, write.entry) for write in writes.listed}
    assert changes == {
        "changed.txt": ("modified", "file"),
        "gone.txt": ("deleted", "file"),
        "latest": ("created", "symlink"),
        "order.txt": ("created", "file"),
        "results/model.txt": ("created", "file"),
    }
    model = next(write for write in writes.listed if write.path == "results/model.txt")
    assert (model.size, model.digest) == (6, digest_file(workspace / "results/model.txt"))
    assert (writes.created, writes.modified, writes.deleted) == (3, 1, 1)
    assert any(message.startswith("the script created 3, modified 1 and deleted 1 files") for message in logged)


def test_a_script_that_removes_the_records_still_succeeds(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    (workspace / STEP).write_text("rm -f .workspace-*\necho done\n")

    outcome = run_script(
        ScriptRun(
            workspace,
            "experiment",
            script=STEP,
            activation=RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT,
            launch=Launch(script=RESERVED_LAUNCH_SCRIPT),
        ),
        log=lambda *_: None,
    )

    assert outcome.status == "succeeded"
    assert outcome.captured is not None
    assert isinstance(outcome.captured.variables, NotCaptured)
    assert outcome.launched is None
    assert {str(write.path) for write in _writes(outcome).listed} == {"order.txt"}


def test_a_workspace_the_recorders_cannot_write_to_still_runs_the_script(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    (workspace / STEP).write_text("echo reached\n")
    logged: list[str] = []
    workspace.chmod(0o555)
    try:
        outcome = run_script(
            ScriptRun(workspace, "working", script=STEP, launch=Launch(script=RESERVED_LAUNCH_SCRIPT)),
            log=lambda _stream, _level, message: logged.append(message),
        )
    finally:
        workspace.chmod(0o755)

    assert (outcome.status, outcome.exit_code) == ("succeeded", 0)
    assert "reached" in logged
    assert not any(".workspace-" in message for message in logged), "the recorders fail silently"
    assert outcome.captured is not None
    assert isinstance(outcome.captured.variables, NotCaptured)
    assert _writes(outcome).total == 0


def test_turned_off_captures_record_nothing_and_say_so(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)

    outcome = run_script(
        ScriptRun(
            workspace,
            "experiment",
            script=STEP,
            activation=RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT,
            capture=CapturePolicy(turned_off=frozenset({"variables", "workspace_writes"})),
        ),
        log=lambda *_: None,
    )

    assert outcome.status == "succeeded"
    assert outcome.captured is not None
    assert outcome.captured.variables == NotCaptured(reason="turned_off")
    assert outcome.captured.workspace_writes == NotCaptured(reason="turned_off")
    assert (workspace / "step.txt").read_text() == "inside\n"


def test_a_workspace_that_cannot_be_read_fails_only_its_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _workspace(tmp_path)

    def unreadable(*_args: object, **_kwargs: object) -> None:
        raise PermissionError("no listing")

    monkeypatch.setattr(scripts, "workspace_state", unreadable)
    outcome = run_script(ScriptRun(workspace, "working", script=STEP), log=lambda *_: None)

    assert outcome.status == "succeeded"
    assert outcome.captured is not None
    assert outcome.captured.workspace_writes == NotCaptured(
        reason="failed", detail="the workspace could not be read before the run: no listing"
    )


def test_a_launch_record_that_is_not_text_is_no_launch(tmp_path: Path) -> None:
    record = tmp_path / f"{RECORD_PREFIX}garbled"
    record.write_bytes(b"\xff\xfe\n")

    assert read_launched(record) is None
    assert not record.exists()


def test_a_report_lists_the_first_writes_by_path_and_counts_them_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workspace_writes_module, "LISTED", 2)
    before = workspace_writes_module.workspace_state(tmp_path)
    for name in ("c", "a", "b"):
        (tmp_path / name).write_text(name)

    writes = workspace_writes_module.workspace_writes(
        before, workspace_writes_module.workspace_state(tmp_path), tmp_path
    )

    assert [str(write.path) for write in writes.listed] == ["a", "b"]
    assert (writes.created, writes.written_bytes) == (3, 3)
    assert "the first 2 by path are listed" in workspace_writes_module.described(writes)


def _hardware(seen: SeenEnvironment | None) -> HardwareObservation:
    assert seen is not None
    hardware = seen.hardware
    assert isinstance(hardware, HardwareObservation), hardware
    return hardware


def test_an_observed_run_records_the_hardware_the_profilers_see_where_it_ran(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REPO2REE_TOOL_SYFT", str(tmp_path / "no-syft-here"))
    workspace = _workspace(tmp_path)

    outcome = run_script(
        ScriptRun(
            workspace, "working", script=STEP, launch=Launch(script=RESERVED_LAUNCH_SCRIPT), observed_environment=()
        ),
        log=lambda *_: None,
    )

    recorded = _hardware(outcome.environment)
    here = observe_hardware(workspace)
    free_space = {"filesystem": {"available_bytes"}}
    assert recorded.model_dump(exclude=free_space) == here.model_dump(exclude=free_space)
    assert not list(workspace.glob(f"{HARDWARE_RECORD_PREFIX}*"))


def test_the_experiment_environment_hardware_is_recorded_inside_the_activation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REPO2REE_TOOL_SYFT", str(tmp_path / "no-syft-here"))
    workspace = _workspace(tmp_path)
    _activation(workspace, 'APPTAINER_CONTAINER=/images/experiment.sif\nexport APPTAINER_CONTAINER\nexec "$@"\n')

    outcome = run_script(
        ScriptRun(
            workspace,
            "experiment",
            script=STEP,
            activation=RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT,
            observed_environment=(),
            observed_experiment_environment=(),
        ),
        log=lambda *_: None,
    )

    assert _hardware(outcome.experiment_environment).host.container == "apptainer"
    assert _hardware(outcome.environment).host.container != "apptainer"


def test_the_experiment_environments_scan_enters_what_the_activation_entered_where_scans_leave_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = tmp_path / "syft-calls"
    syft = tmp_path / "syft"
    syft.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> {calls}\n'
        "for a do case $a in syft-json=*) out=${a#syft-json=};; esac; done\n"
        """printf '{"descriptor": {"version": "1.0"}, "artifacts": []}' > "$out"\n"""
    )
    syft.chmod(0o755)
    monkeypatch.setenv("REPO2REE_TOOL_SYFT", str(syft))
    scratch = tmp_path / "scratch"
    for made in ("venv/lib", "elsewhere"):
        (scratch / made).mkdir(parents=True)
    (scratch / "loose.txt").write_text("")
    workspace = _workspace(tmp_path / "workspace")
    _activation(workspace, f'VIRTUAL_ENV={scratch}/venv\nexport VIRTUAL_ENV\nexec "$@"\n')

    outcome = run_script(
        ScriptRun(
            workspace,
            "experiment",
            script=STEP,
            activation=RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT,
            observed_environment=(str(scratch),),
            observed_experiment_environment=(str(scratch),),
        ),
        log=lambda *_: None,
    )

    working, experiment = calls.read_text().splitlines()
    assert f"--exclude .{scratch}/elsewhere/**" in experiment
    assert f"--exclude .{scratch}/loose.txt" in experiment
    assert f".{scratch}/venv" not in experiment
    assert f"--exclude .{scratch}/**" not in experiment
    assert f"--exclude .{scratch}/**" in working
    assert outcome.experiment_environment is not None
    assert outcome.environment is not None
    experiment_software = outcome.experiment_environment.software
    assert not isinstance(experiment_software, NotCaptured)
    assert experiment_software.entered == (f"{scratch}/venv",)
    assert not isinstance(outcome.environment.software, NotCaptured)
    assert outcome.environment.software.entered == ()
