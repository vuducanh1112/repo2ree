from __future__ import annotations

from pathlib import Path

import pytest

from repo2ree_core.execution.launch import RECORD_PREFIX, Launch
from repo2ree_core.execution.scripts import ScriptRun, run_script
from repo2ree_ree.primitives import LaunchOption
from repo2ree_ree.reserved_paths import RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT, RESERVED_LAUNCH_SCRIPT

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
