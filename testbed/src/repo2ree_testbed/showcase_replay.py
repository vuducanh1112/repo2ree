from __future__ import annotations

import os
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path

from repo2ree_testbed.cli_cast import cast_file
from repo2ree_testbed.cli_machine import Machine, keep_histories
from repo2ree_testbed.cli_session import append, session_file
from repo2ree_testbed.cli_terminal import Terminal
from repo2ree_testbed.exercise import Label
from repo2ree_testbed.exercise_cli import Answer, CliReplay, RunRee
from repo2ree_testbed.exercise_verdict import judge, keep
from repo2ree_testbed.runs.exercise_export import entries
from repo2ree_testbed.showcase_cases import ShowcaseCase, showcase_problems
from repo2ree_testbed.stack.services import workbench_host


class NoMachineError(RuntimeError):
    pass


def _machine_of(machines: Sequence[Machine], root: Path) -> Machine:
    for machine in machines:
        if root.is_relative_to(machine.workdir):
            return machine
    raise NoMachineError(f"no machine of this test holds {root}")


def on_machines(machines: Sequence[Machine]) -> RunRee:
    def run(
        root: Path, words: Sequence[str], stdin: bytes | None, variables: Mapping[str, str] | None = None
    ) -> Answer:
        done = _machine_of(machines, root).ree(root, *words, stdin=stdin, variables=dict(variables or {}), inside=False)
        return Answer(done.status, done.stdout, done.stderr)

    return run


def _kept(case: ShowcaseCase, replay: CliReplay, run: RunRee) -> None:
    kept, archives = os.environ.get("E2E_KEPT_REE_DIR"), os.environ.get("E2E_ARCHIVE_DIR")
    for label in case.exercise.rees:
        root = replay.root(label)
        if not (root / "ree.json").is_file():
            continue
        if kept:
            keep_histories(root, Path(kept) / label)
        if archives:
            bundled = run(root, ("bundle",), None)
            if bundled.exit == 0:
                Path(archives).mkdir(parents=True, exist_ok=True)
                (Path(archives) / f"sealed-{label}.zip").write_bytes(bundled.stdout)


def places_of(case: ShowcaseCase, name: str, machines: Sequence[Machine]) -> dict[Label, Path]:
    if not case.apart:
        return {}
    if len(machines) < 2:
        raise NoMachineError(f"{', '.join(case.apart)} run on a machine of their own: run the tier with --machines 2")
    return dict.fromkeys(case.apart, machines[1].workdir / name)


def replay_showcase(name: str, case: ShowcaseCase, machines: Sequence[Machine]) -> list[str]:
    run = on_machines(machines)
    workdir = machines[0].workdir / name
    places = places_of(case, name, machines)
    for directory in {workdir, *places.values()}:
        shutil.rmtree(directory, ignore_errors=True)
    cast = cast_file() if case.terminal else None
    terminal = Terminal(machines, cast) if cast is not None else None
    trace = judge(
        case.exercise,
        workdir,
        run=terminal.run if terminal is not None else run,
        origin_host=workbench_host()[0],
        places=places,
        by_hand=terminal.edit if terminal is not None else None,
    )
    replay = CliReplay(run, workdir, places=places)
    _kept(case, replay, run)
    keep(workdir, trace)
    if (session := session_file()) is not None:
        for entry in entries(trace):
            append(session, entry)
    if test_dir := os.environ.get("E2E_TEST_DIR"):
        artifacts = Path(test_dir) / "artifacts" / "exercise"
        artifacts.mkdir(parents=True, exist_ok=True)
        shutil.copy2(workdir / "trace.json", artifacts / "trace.json")
        shutil.copytree(workdir / "check", artifacts / "check", dirs_exist_ok=True)
    problems = showcase_problems(case, trace, {label: replay.root(label) for label in case.exercise.rees})
    return [f"{case.summary}", f"kept in {workdir}:", *problems] if problems else []
