from __future__ import annotations

from pathlib import Path

import pytest

from repo2ree_core.execution.launch import RECORD_PREFIX, Launch
from repo2ree_core.execution.scripts import ScriptRun, run_script
from repo2ree_core.execution.variables import RECORD_PREFIX as VARIABLES_RECORD_PREFIX
from repo2ree_core.execution.variables import read_snapshot
from repo2ree_ree.primitives import LaunchOption, VariableName
from repo2ree_ree.reserved_paths import RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT, RESERVED_LAUNCH_SCRIPT
from repo2ree_ree.variables import ObservedVariable

STEP = "ree-scripts/step.sh"


def _workspace(root: Path) -> Path:
    (root / "ree-scripts").mkdir(parents=True)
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
            recorded_variables=(VariableName("OMP_NUM_THREADS"),),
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


def test_an_activation_that_never_runs_the_script_fails_the_run_and_records_no_variables(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    _activation(workspace, "exit 0\n")
    logged: list[str] = []

    outcome = run_script(
        ScriptRun(workspace, "experiment", script=STEP, activation=RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT),
        log=lambda _stream, _level, message: logged.append(message),
    )

    assert (outcome.status, outcome.exit_code) == ("failed", 0)
    assert any(f"{STEP} never ran: the activation" in message for message in logged)
    assert not (workspace / "step.txt").exists()
    assert outcome.variables is None
    assert not list(workspace.glob(f"{VARIABLES_RECORD_PREFIX}*"))


def test_a_shell_without_env_0_still_marks_the_script_as_reached(tmp_path: Path) -> None:
    record = tmp_path / f"{VARIABLES_RECORD_PREFIX}empty"
    record.write_bytes(b"")

    reached = read_snapshot(record)

    assert reached is not None
    assert reached.snapshot is None
    assert read_snapshot(tmp_path / f"{VARIABLES_RECORD_PREFIX}absent") is None
