from __future__ import annotations

from pathlib import Path

import pytest

from repo2ree_core.execution import working_environment as we
from repo2ree_core.execution.launch import Launch
from repo2ree_core.execution.scripts import ScriptRun, run_script
from repo2ree_ree.reserved_paths import RESERVED_LAUNCH_SCRIPT


def test_the_machine_facts_name_its_architecture() -> None:
    assert we.machine_facts().arch


def test_a_step_knows_it_runs_in_a_container_as_the_engine_marks_one(monkeypatch: pytest.MonkeyPatch) -> None:
    marks = {"/.dockerenv"}
    monkeypatch.setattr(we, "Path", lambda path: type("P", (), {"exists": lambda self: path in marks})())
    assert we.in_container()
    marks.clear()
    assert not we.in_container()


def test_a_probe_reports_what_it_printed_and_none_when_it_ran_out_of_time(tmp_path: Path) -> None:
    done = we.probe(tmp_path, ["sh", "-c", "echo here; echo there >&2; exit 3"], seconds=10)
    assert (done.returncode, done.stdout, done.stderr) == (3, "here\n", "there\n")
    assert we.probe(tmp_path, ["sleep", "5"], seconds=0.2).returncode is None


def test_the_launch_wraps_the_script_and_the_recorder_runs_first(tmp_path: Path) -> None:
    (tmp_path / ".ree").mkdir()
    (tmp_path / RESERVED_LAUNCH_SCRIPT).write_text('printf "%s\\n" "$@" > launched.txt\n')
    (tmp_path / ".ree" / "step.sh").write_text("true\n")
    run_script(
        ScriptRun(
            tmp_path,
            "working",
            script=".ree/step.sh",
            launch=Launch(script=RESERVED_LAUNCH_SCRIPT),
        ),
        log=lambda *_: None,
    )
    launched = (tmp_path / "launched.txt").read_text().splitlines()
    assert launched[:2] == ["sh", "-c"]
    assert launched[-2:] == ["sh", ".ree/step.sh"]
