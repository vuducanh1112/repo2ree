from __future__ import annotations

import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from attempt_invariants import check_every_attempt
from evidence_invariants import EVIDENCE, check_evidence
from operation_contracts import OPERATION_CONTRACTS, REVIEW_OPERATION_CONTRACTS
from pydantic import TypeAdapter
from ree_invariants import check_ree
from review_attempt_invariants import check_every_review_attempt
from review_invariants import check_review
from sealed_ree_invariants import check_sealed_ree

from repo2ree_protocol.command import Command
from repo2ree_protocol.history import CompletedOperation, OperationCommit, read_history_commit
from repo2ree_ree.layout import REVIEW_RECORD, REVIEWS
from repo2ree_ree.model import Ree
from repo2ree_ree.review import ReviewRecord
from repo2ree_ree.signature import review_signature_path
from repo2ree_testbed.artifacts import run_dir
from repo2ree_testbed.runs.assess import gate_runs

COMMANDS: TypeAdapter[Command] = TypeAdapter(Command)


def holds_a_ree(repository: Path) -> bool:
    found = subprocess.run(
        ["git", "-C", str(repository), "cat-file", "-e", "ree-history:ree.json"], check=False, capture_output=True
    )
    return found.returncode == 0


def rees() -> list[Path]:
    histories = (history.parents[3] for run in gate_runs() for history in run.rglob(".git/refs/heads/ree-history"))
    return sorted(repository for repository in histories if holds_a_ree(repository))


def attempts(ree: Path) -> Iterator[tuple[CompletedOperation, Ree, Ree, frozenset[str], dict[str, bytes]]]:
    def git(*args: str) -> bytes:
        return subprocess.run(["git", "-C", str(ree), *args], check=True, capture_output=True).stdout

    for commit in git("log", "--reverse", "--format=%H", "refs/heads/ree-history").decode().split():
        recorded = read_history_commit(git("log", "-1", "--format=%B", commit).decode())
        if isinstance(recorded, OperationCommit):
            attempt = recorded.record
            before, after = (
                Ree.model_validate_json(git("show", f"{at}:ree.json")) for at in (attempt.before_snapshot_id, commit)
            )
            held = git("ls-tree", "-r", "--name-only", commit, "--", *EVIDENCE).decode().split()
            yield (
                attempt,
                before,
                after,
                frozenset(git("diff", "--name-only", attempt.before_snapshot_id, commit).decode().split()),
                {path: git("show", f"{commit}:{path}") for path in held},
            )


@pytest.mark.parametrize("ree", rees(), ids=lambda ree: str(ree.relative_to(run_dir() / "e2e")))
def test_every_attempt_keeps_its_contract(ree: Path) -> None:
    for attempt, before, after, changed, files in attempts(ree):
        for ree_state in (before, after):
            check_ree(ree_state)
            if ree_state.seal is not None:
                check_sealed_ree(ree_state)
        check_evidence(after, files)
        check_every_attempt(attempt, before, after, changed)
        OPERATION_CONTRACTS[COMMANDS.validate_python(attempt.command).operation](attempt, before, after, changed)


def reviews() -> list[Path]:
    histories = (history.parents[3] for run in gate_runs() for history in run.rglob(".git/refs/heads/ree-history"))
    return sorted(repository for repository in histories if repository.parent.name == REVIEWS)


def review_attempts(
    review: Path,
) -> Iterator[tuple[CompletedOperation, ReviewRecord | None, ReviewRecord | None, frozenset[str], Ree, bool]]:
    def git(repository: Path, *args: str) -> bytes:
        return subprocess.run(["git", "-C", str(repository), *args], check=True, capture_output=True).stdout

    def holds(commit: str, path: str) -> bool:
        found = subprocess.run(
            ["git", "-C", str(review), "cat-file", "-e", f"{commit}:{path}"], check=False, capture_output=True
        )
        return found.returncode == 0

    def record_at(commit: str) -> ReviewRecord | None:
        held = holds(commit, REVIEW_RECORD)
        return ReviewRecord.model_validate_json(git(review, "show", f"{commit}:{REVIEW_RECORD}")) if held else None

    reviewed_ree = review.parents[1]
    for commit in git(review, "log", "--reverse", "--format=%H", "refs/heads/ree-history").decode().split():
        recorded = read_history_commit(git(review, "log", "-1", "--format=%B", commit).decode())
        if isinstance(recorded, OperationCommit):
            attempt = recorded.record
            assert attempt.ree_head is not None
            yield (
                attempt,
                record_at(attempt.before_snapshot_id),
                record_at(commit),
                frozenset(git(review, "diff", "--name-only", attempt.before_snapshot_id, commit).decode().split()),
                Ree.model_validate_json(git(reviewed_ree, "show", f"{attempt.ree_head}:ree.json")),
                holds(attempt.before_snapshot_id, review_signature_path()),
            )


@pytest.mark.parametrize("review", reviews(), ids=lambda review: str(review.relative_to(run_dir() / "e2e")))
def test_every_review_attempt_keeps_its_contract(review: Path) -> None:
    for attempt, before, after, changed, reviewed, signed in review_attempts(review):
        for record in (before, after):
            if record is not None:
                check_review(record)
        check_every_review_attempt(attempt, before, after, changed, reviewed, signed)
        operation = COMMANDS.validate_python(attempt.command).operation
        REVIEW_OPERATION_CONTRACTS[operation](attempt, before, after, changed, reviewed)
