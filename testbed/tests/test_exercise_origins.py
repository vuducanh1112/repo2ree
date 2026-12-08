from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from pydantic import JsonValue

from repo2ree_testbed.exercise import AcquireSource, Exercise, Fetched, InitializeRee
from repo2ree_testbed.exercise_behaviours import Claim
from repo2ree_testbed.exercise_origins import build
from repo2ree_testbed.exercise_verdict import Trace, judge

AUTHOR = "author"
GIT = shutil.which("git")


def fetching(source: Fetched) -> Exercise:
    return Exercise(rees=(AUTHOR,), steps=(InitializeRee(ree=AUTHOR), AcquireSource(ree=AUTHOR, source=source)))


def receipt(trace: Trace) -> dict[str, JsonValue]:
    ran = trace.replayed[1].ran
    assert ran is not None
    assert ran.exit == 0, ran.log
    assert isinstance(ran.result, dict)
    outputs = ran.result["outputs"]
    assert isinstance(outputs, dict)
    return outputs


@pytest.mark.skipif(GIT is None, reason="needs git")
def test_the_origins_are_built_the_same_every_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert build(Path("one")) == build(tmp_path / "two")


@pytest.mark.skipif(GIT is None, reason="needs git")
def test_a_git_origin_is_fetched_at_the_commit_it_pins_with_the_commit_alone(tmp_path: Path) -> None:
    first = build(tmp_path / "built")
    trace = judge(fetching(Fetched(origin="git", pinned=True, history="tip")), tmp_path / "replay")

    fetched = receipt(trace)
    assert (fetched["resolved_revision"], fetched["history"]) == (first, "tip")
    assert not trace.problems
    assert Claim(claim="acquire_source.a_pinned_commit_is_the_one_acquired") in trace.behaviours
    assert Claim(claim="acquire_source.a_tip_request_records_the_tip") in trace.behaviours


@pytest.mark.skipif(GIT is None, reason="needs git")
def test_a_tarball_origin_is_fetched(tmp_path: Path) -> None:
    trace = judge(fetching(Fetched(origin="tarball")), tmp_path)

    assert receipt(trace)["source_type"] == "tarball"
    assert not trace.problems
