from __future__ import annotations

import json
from pathlib import Path
from typing import Final, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from repo2ree_ree.review import ComparisonVerdict, ExperimentEnvironmentVerdict
from repo2ree_testbed.artifacts import ROOT
from repo2ree_testbed.exercise import EditFile, Exercise, ExperimentName, Label, PublishUpstream
from repo2ree_testbed.exercise_case import CASES
from repo2ree_testbed.exercise_cli import Replayed
from repo2ree_testbed.exercise_verdict import Trace
from repo2ree_testbed.showcases import (
    API_FEATURES,
    FEATURES_ENVIRONMENT,
    REAL_WORLD,
    ExpectedVerdict,
    ProjectName,
    ShowcaseName,
)
from repo2ree_testbed.stack.environments import EnvironmentName

SHOWCASE_CASES: Final = CASES / "showcases"
REAL_WORLD_CASES: Final = CASES / "real_world"
UNCOMMANDED: Final = (EditFile, PublishUpstream)


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ReviewExpected(_Model):
    ree: Label
    review: Label
    experiments: dict[ExperimentName, ExpectedVerdict] = Field(min_length=1)
    experiment_environment: ExperimentEnvironmentVerdict | None = None
    source: ComparisonVerdict | None = None


class ShowcaseCase(_Model):
    summary: str = Field(min_length=1)
    showcase: ShowcaseName | ProjectName
    machine: EnvironmentName
    apart: tuple[Label, ...] = ()
    terminal: bool = False
    exercise: Exercise
    reviews: tuple[ReviewExpected, ...] = ()

    @model_validator(mode="after")
    def _a_showcase_and_rees_of_its_own(self) -> Self:
        if not isinstance(self.showcase, ShowcaseName) and self.showcase not in REAL_WORLD:
            raise ValueError(f"{self.showcase} is neither a showcase nor a real-world project")
        if not set(self.apart) < set(self.exercise.rees):
            raise ValueError("only some of the exercise's REEs run on a machine of their own")
        return self


def showcase_cases(directory: Path = SHOWCASE_CASES) -> dict[str, ShowcaseCase]:
    return {path.stem: ShowcaseCase.model_validate_json(path.read_text()) for path in sorted(directory.glob("*.json"))}


def real_world_cases() -> dict[str, ShowcaseCase]:
    return showcase_cases(REAL_WORLD_CASES)


def _step_problems(case: ShowcaseCase, replayed: tuple[Replayed, ...]) -> list[str]:
    problems = []
    for done in replayed:
        step = case.exercise.steps[done.step]
        if done.ran is None:
            if not isinstance(step, UNCOMMANDED):
                problems.append(f"step {done.step} {done.operation}: ran no command")
            continue
        failed = done.ran.exit != 0
        if failed != step.fails:
            said = "ree " + " ".join(done.ran.words)
            expected = "fail" if step.fails else "succeed"
            log = "\n    ".join(done.ran.log)
            problems.append(f"step {done.step} {said}: exited {done.ran.exit}, expected to {expected}\n    {log}")
    return problems


def _review_problems(expected: ReviewExpected, root: Path) -> list[str]:
    record = root / "reviews" / expected.review / "review.json"
    where = f"{expected.ree}'s review {expected.review}"
    if not record.is_file():
        return [f"{where}: no review record"]
    review = json.loads(record.read_text())
    found = {item["experiment_name"]: item["verdict"] for item in review.get("experiment_comparisons", [])}
    problems = [
        f"{where}: {name} is {found.get(name, 'not compared')}, expected {verdict}"
        for name, verdict in expected.experiments.items()
        if found.get(name) != verdict
    ]
    if expected.source is not None:
        source = (review.get("source_comparison") or {}).get("verdict")
        if source != expected.source:
            problems.append(f"{where}: the source is {source}, expected {expected.source}")
    if expected.experiment_environment is not None:
        environment = (review.get("experiment_environment_comparison") or {}).get("verdict")
        if environment != expected.experiment_environment:
            problems.append(
                f"{where}: the experiment environment is {environment}, expected {expected.experiment_environment}"
            )
    return problems


def showcase_problems(case: ShowcaseCase, trace: Trace, roots: dict[Label, Path]) -> list[str]:
    problems = _step_problems(case, trace.replayed)
    problems += [problem for expected in case.reviews for problem in _review_problems(expected, roots[expected.ree])]
    return problems + [f"shown, though a showcase conforms: {problem}" for problem in trace.problems]


CASE_SUITE: Final = ROOT / "testbed/suites/showcase_cases"
CLI_SHOWCASE_SUITES: Final = (API_FEATURES, CASE_SUITE)
CASE_TEST: Final = "test_showcase"


def case_named(node: str) -> str:
    return node.rsplit("[", 1)[-1].rstrip("]")


def cli_machine_of(node: str) -> str:
    if node.startswith(str(CASE_SUITE.relative_to(ROOT))):
        return showcase_cases()[case_named(node)].machine
    return FEATURES_ENVIRONMENT


def real_world_machine_of(node: str) -> str:
    return real_world_cases()[case_named(node)].machine
