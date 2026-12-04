from __future__ import annotations

from pathlib import Path
from typing import Any

from repo2ree_core.execution.capture import CapturePolicy
from repo2ree_core.execution.experiment.run import run_runnable, run_verification
from repo2ree_core.execution.experiment.spec import RunnableSpec
from repo2ree_core.execution.scripts import ScriptOutcome

VERIFY = "ree-scripts/experiments/test-exp.verify.sh"


def _log() -> tuple[list[tuple[str, str, str]], Any]:
    msgs: list[tuple[str, str, str]] = []
    return msgs, lambda stream, level, msg: msgs.append((stream, level, msg))


def _write_script(workspace: Path, rel: str, body: str) -> str:
    script = workspace / rel
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(body)
    return rel


def _experiment(
    body: str = "echo hello",
    *,
    workspace: Path,
    script_rel: str = "ree-scripts/experiments/test-exp.sh",
) -> RunnableSpec:
    _write_script(workspace, script_rel, body)
    activate = _write_script(workspace, "ree-scripts/activate_experiment_environment.sh", 'exec "$@"\n')
    return RunnableSpec(run_script=script_rel, activate_script=activate)


def _run(workspace: Path, runnable: RunnableSpec, *, run_id: str = "r1"):
    msgs, log = _log()
    outcome = run_runnable(
        workspace=workspace,
        runnable=runnable,
        label="test",
        run_id=run_id,
        log=log,
        is_canceled=lambda: False,
    )
    return outcome, msgs


def _verify(workspace: Path, body: str | None = None) -> ScriptOutcome:
    if body is not None:
        _write_script(workspace, VERIFY, body)
    _msgs, log = _log()
    return run_verification(
        workspace=workspace,
        verify_script=VERIFY,
        launch=None,
        capture=CapturePolicy(),
        log=log,
        is_canceled=lambda: False,
    )


def test_script_runs_and_succeeds(tmp_path):
    out_file = tmp_path / "out.txt"
    exp = _experiment(body=f"echo experiment_ran > {out_file}", workspace=tmp_path)
    outcome, _ = _run(tmp_path, exp)
    assert outcome.status == "succeeded"
    assert outcome.run_outputs.exit_code == 0
    assert out_file.read_text().strip() == "experiment_ran"


def test_missing_script_fails(tmp_path):
    exp = RunnableSpec(
        run_script="ree-scripts/experiments/nope.sh", activate_script="ree-scripts/activate_experiment_environment.sh"
    )
    outcome, _ = _run(tmp_path, exp)
    assert outcome.status == "failed"


def test_script_runs_from_workspace_root(tmp_path, monkeypatch):
    monkeypatch.chdir("/")
    exp = _experiment(body="pwd > cwd.txt", workspace=tmp_path)
    outcome, _ = _run(tmp_path, exp)
    assert outcome.status == "succeeded"
    assert (tmp_path / "cwd.txt").read_text().strip() == str(tmp_path.resolve())


def test_nonzero_exit_fails(tmp_path):
    exp = _experiment(body="exit 2", workspace=tmp_path)
    outcome, _ = _run(tmp_path, exp)
    assert outcome.status == "failed"
    assert outcome.run_outputs.exit_code == 2


def test_a_run_runs_no_verify_script(tmp_path):
    exp = _experiment(body="echo hello", workspace=tmp_path)
    _write_script(tmp_path, VERIFY, "touch verified.txt\n")
    outcome, _ = _run(tmp_path, exp)
    assert outcome.status == "succeeded"
    assert not (tmp_path / "verified.txt").exists()


def test_verify_script_runs_from_workspace_root(tmp_path, monkeypatch):
    monkeypatch.chdir("/")
    outcome = _verify(tmp_path, "pwd > verify-cwd.txt")
    assert (outcome.status, outcome.exit_code) == ("succeeded", 0)
    assert (tmp_path / "verify-cwd.txt").read_text().strip() == str(tmp_path.resolve())


def test_verify_script_reads_file_outputs_from_workspace(tmp_path):
    (tmp_path / "results").mkdir()
    (tmp_path / "results" / "out.txt").write_text("expected\n")
    assert _verify(tmp_path, "grep -q expected results/out.txt").status == "succeeded"


def test_verify_script_failure_fails_the_verification(tmp_path):
    (tmp_path / "run.log").write_text("hello\n")
    outcome = _verify(tmp_path, "grep -q NOTHERE run.log")
    assert (outcome.status, outcome.exit_code) == ("failed", 1)


def test_no_injected_environment_for_verify_script(tmp_path):
    assert _verify(tmp_path, '[ -n "${R2R_RUN_STDOUT:-}" ]').status == "failed"


def test_missing_verify_script_fails(tmp_path):
    assert _verify(tmp_path).status == "failed"


def test_the_verify_script_runs_outside_the_activation(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.delenv("ACTIVATED", raising=False)
    exp = _experiment('echo "$ACTIVATED" > run.txt', workspace=tmp_path)
    _write_script(tmp_path, exp.activate_script, 'ACTIVATED=inside\nexport ACTIVATED\nexec "$@"\n')

    run, _ = _run(tmp_path, exp)
    verified = _verify(tmp_path, 'grep -qx inside run.txt && [ -z "${ACTIVATED:-}" ]')

    assert (run.status, verified.status) == ("succeeded", "succeeded")


def test_a_missing_activate_script_fails_the_run_before_it_starts(tmp_path: Path) -> None:
    exp = _experiment("touch ran.txt", workspace=tmp_path)
    (tmp_path / exp.activate_script).unlink()

    outcome, _ = _run(tmp_path, exp)

    assert outcome.status == "failed"
    assert not (tmp_path / "ran.txt").exists()
