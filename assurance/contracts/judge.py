from __future__ import annotations

import argparse
import ast
import hashlib
import subprocess
import sys
import traceback
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from types import CodeType, FrameType
from typing import Literal

from attempt_invariants import check_every_attempt
from evidence_invariants import Held, check_evidence, check_sealed_evidence, held
from history_invariants import check_history
from operation_contracts import OPERATION_CONTRACTS, REVIEW_OPERATION_CONTRACTS
from pydantic import BaseModel, ConfigDict, TypeAdapter
from ree_invariants import check_ree
from review_attempt_invariants import check_every_review_attempt
from review_invariants import check_review, check_review_evidence
from sealed_ree_invariants import check_sealed_ree
from standing_invariants import check_standings

from repo2ree_protocol.command import Command
from repo2ree_protocol.history import OperationCommit, read_history_commit
from repo2ree_ree.layout import REE_MANIFEST, REVIEW_RECORD, REVIEWS
from repo2ree_ree.model import Ree
from repo2ree_ree.review import ReviewRecord
from repo2ree_ree.signature import review_signature_path

HERE = Path(__file__).resolve().parent
HISTORY = "refs/heads/ree-history"
INFRASTRUCTURE = frozenset({"judge.py"})
COMMANDS: TypeAdapter[Command] = TypeAdapter(Command)
EXIT: dict[str, int] = {"held": 0, "violated": 1, "inconclusive": 2}

type Verdict = Literal["held", "violated", "inconclusive"]


class _Report(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Finding(_Report):
    subject: str
    reason: str


class ContractRule(_Report):
    rule: str
    verdict: Verdict
    findings: tuple[Finding, ...] = ()


class ContractsReport(_Report):
    contracts_digest: str
    verdict: Verdict
    histories: tuple[str, ...]
    rules: tuple[ContractRule, ...]
    claims: dict[str, int]


def contract_files() -> list[Path]:
    files = [*HERE.glob("*.py"), *HERE.glob("operations/*.py")]
    return sorted(path for path in files if not path.name.startswith("test_") and path.name not in INFRASTRUCTURE)


def contracts_digest() -> str:
    hasher = hashlib.sha256()
    for path in contract_files():
        hasher.update(path.relative_to(HERE).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return f"sha256:{hasher.hexdigest()}"


def is_a_rule(function: ast.FunctionDef) -> bool:
    return isinstance(function.returns, ast.Name) and function.returns.id == "bool"


def is_a_premise(statement: ast.Return) -> bool:
    return isinstance(statement.value, ast.Constant) and statement.value.value is True


class Claim(_Report):
    claim: str
    first: int
    last: int


def claims_of(path: Path) -> dict[int, tuple[Claim, ...]]:
    found: dict[int, tuple[Claim, ...]] = {}
    for function in ast.parse(path.read_text(encoding="utf-8")).body:
        if not isinstance(function, ast.FunctionDef) or not is_a_rule(function):
            continue
        returns = [node for node in ast.walk(function) if isinstance(node, ast.Return) and not is_a_premise(node)]
        returns.sort(key=lambda node: node.lineno)
        named = f"{path.stem}.{function.name}"
        found[function.lineno] = tuple(
            Claim(
                claim=named if len(returns) == 1 else f"{named}#{index}", first=node.lineno, last=node.end_lineno or 0
            )
            for index, node in enumerate(returns, start=1)
        )
    return found


def declared_claims() -> tuple[str, ...]:
    return tuple(
        sorted(claim.claim for path in contract_files() for claims in claims_of(path).values() for claim in claims)
    )


def asserted(path: Path) -> dict[int, str]:
    found: dict[int, str] = {}
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for function in tree.body:
        if not isinstance(function, ast.FunctionDef):
            continue
        for node in ast.walk(function):
            if not isinstance(node, ast.Assert):
                continue
            test = node.test
            if isinstance(test, ast.Call) and isinstance(test.func, ast.Name):
                rule = f"{path.stem}.{test.func.id}"
            else:
                rule = f"{path.stem}.{function.name}: {ast.unparse(test)}"
            for line in range(node.lineno, (node.end_lineno or node.lineno) + 1):
                found[line] = rule
    return found


class Judging:
    def __init__(self) -> None:
        files = contract_files()
        self.claims = {str(path): claims_of(path) for path in files}
        self.asserts = {str(path): asserted(path) for path in files}
        self.reached: Counter[str] = Counter()
        self.findings: dict[str, list[Finding]] = {}
        self.errors: list[Finding] = []
        self._codes: dict[tuple[str, int], tuple[Claim, ...]] = {}

    def _claims_of(self, code: CodeType) -> tuple[Claim, ...]:
        key = (code.co_filename, code.co_firstlineno)
        if key not in self._codes:
            by_line = self.claims.get(str(Path(code.co_filename).resolve()), {})
            self._codes[key] = by_line.get(code.co_firstlineno, ())
        return self._codes[key]

    def _profile(self, frame: FrameType, event: str, _arg: object) -> None:
        if event != "return":
            return
        for claim in self._claims_of(frame.f_code):
            if claim.first <= frame.f_lineno <= claim.last:
                self.reached[claim.claim] += 1
                return

    def judge(self, subject: str, checks: Callable[[], None]) -> None:
        sys.setprofile(self._profile)
        try:
            checks()
        except AssertionError as error:
            self.findings.setdefault(self._violated(error), []).append(Finding(subject=subject, reason="violated"))
        except Exception as error:  # noqa: BLE001
            self.errors.append(Finding(subject=subject, reason="".join(traceback.format_exception_only(error)).strip()))
        finally:
            sys.setprofile(None)

    def _violated(self, error: AssertionError) -> str:
        for frame in reversed(traceback.extract_tb(error.__traceback__)):
            rule = self.asserts.get(str(Path(frame.filename).resolve()), {}).get(frame.lineno or 0)
            if rule is not None:
                return rule
        return "unattributed"

    def report(self, histories: Sequence[str]) -> ContractsReport:
        rules = [
            ContractRule(rule=rule, verdict="violated", findings=tuple(found))
            for rule, found in sorted(self.findings.items())
        ]
        if self.errors:
            rules.append(ContractRule(rule="judging", verdict="inconclusive", findings=tuple(self.errors)))
        verdict: Verdict = "held"
        if self.errors:
            verdict = "inconclusive"
        if self.findings:
            verdict = "violated"
        return ContractsReport(
            contracts_digest=contracts_digest(),
            verdict=verdict,
            histories=tuple(histories),
            rules=tuple(rules),
            claims={claim: self.reached[claim] for claim in declared_claims()},
        )


def git(repository: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repository), *args], check=True, capture_output=True).stdout


def holds(repository: Path, commit: str, path: str) -> bool:
    found = subprocess.run(
        ["git", "-C", str(repository), "cat-file", "-e", f"{commit}:{path}"], check=False, capture_output=True
    )
    return found.returncode == 0


def files_at(repository: Path, commit: str) -> dict[str, Held]:
    listed = (entry.split("\t", 1) for entry in git(repository, "ls-tree", "-r", "-z", commit).decode().split("\0"))
    blobs = [(path, meta.split()[2]) for meta, path in (entry for entry in listed if len(entry) == 2)]
    batch = subprocess.run(
        ["git", "-C", str(repository), "cat-file", "--batch"],
        input="".join(f"{blob}\n" for _path, blob in blobs).encode(),
        check=True,
        capture_output=True,
    ).stdout
    files: dict[str, Held] = {}
    at = 0
    for path, _blob in blobs:
        header = batch.index(b"\n", at)
        size = int(batch[at:header].split()[2])
        files[path] = held(batch[header + 1 : header + 1 + size])
        at = header + 1 + size + 1
    return files


def history(repository: Path) -> Iterator[tuple[int, str, str | None]]:
    commits = git(repository, "log", "--reverse", "--format=%H %P", HISTORY).decode().splitlines()
    for position, line in enumerate(commits):
        commit, *parents = line.split()
        yield position, commit, parents[0] if parents else None


def histories(roots: Sequence[Path]) -> tuple[list[Path], list[Path]]:
    found = sorted({ref.parents[3] for root in roots for ref in root.rglob(f".git/{HISTORY}")})
    reviews = [repository for repository in found if repository.parent.name == REVIEWS]
    rees = [
        repository for repository in found if repository not in reviews and holds(repository, HISTORY, REE_MANIFEST)
    ]
    return rees, reviews


def judge_history(judging: Judging, repository: Path, label: str) -> None:
    for position, commit, parent in history(repository):

        def checks(position: int = position, commit: str = commit, parent: str | None = parent) -> None:
            recorded = read_history_commit(git(repository, "log", "-1", "--format=%B", commit).decode())
            changed = git(repository, "diff", "--name-only", parent, commit).decode().split() if parent else []
            check_history(position, recorded, parent, frozenset(changed))

        judging.judge(f"{label}@{commit[:12]}", checks)


def operation_of(repository: Path, commit: str) -> OperationCommit | None:
    try:
        recorded = read_history_commit(git(repository, "log", "-1", "--format=%B", commit).decode())
    except ValueError:
        return None
    if isinstance(recorded, OperationCommit):
        return recorded
    return None


def judge_ree(judging: Judging, ree: Path, label: str) -> None:
    judge_history(judging, ree, label)
    for _position, commit, _parent in history(ree):
        recorded = operation_of(ree, commit)
        if recorded is None:
            continue

        def checks(commit: str = commit, recorded: OperationCommit = recorded) -> None:
            attempt = recorded.record
            operation = COMMANDS.validate_python(attempt.command).operation
            before, after = (
                Ree.model_validate_json(git(ree, "show", f"{at}:{REE_MANIFEST}"))
                for at in (attempt.before_snapshot_id, commit)
            )
            changed = frozenset(git(ree, "diff", "--name-only", attempt.before_snapshot_id, commit).decode().split())
            files = files_at(ree, commit)
            for state in (before, after):
                check_ree(state)
                if state.seal is not None:
                    check_sealed_ree(state)
            check_evidence(after, files)
            if after.seal is not None:
                check_sealed_evidence(after, files)
            check_standings(attempt, after)
            check_every_attempt(attempt, before, after, changed)
            OPERATION_CONTRACTS[operation](attempt, before, after, changed)

        judging.judge(f"{label}@{commit[:12]} {recorded.record.command.get('operation')}", checks)


def judge_review(judging: Judging, review: Path, label: str) -> None:
    judge_history(judging, review, label)

    def record_at(commit: str) -> ReviewRecord | None:
        if not holds(review, commit, REVIEW_RECORD):
            return None
        return ReviewRecord.model_validate_json(git(review, "show", f"{commit}:{REVIEW_RECORD}"))

    for _position, commit, _parent in history(review):
        recorded = operation_of(review, commit)
        if recorded is None:
            continue

        def checks(commit: str = commit, recorded: OperationCommit = recorded) -> None:
            attempt = recorded.record
            operation = COMMANDS.validate_python(attempt.command).operation
            assert attempt.ree_head is not None
            before, after = record_at(attempt.before_snapshot_id), record_at(commit)
            reviewed = Ree.model_validate_json(git(review.parents[1], "show", f"{attempt.ree_head}:{REE_MANIFEST}"))
            changed = frozenset(git(review, "diff", "--name-only", attempt.before_snapshot_id, commit).decode().split())
            signed = holds(review, attempt.before_snapshot_id, review_signature_path())
            for record in (before, after):
                if record is not None:
                    check_review(record)
            if after is not None:
                check_review_evidence(after, files_at(review, commit))
            check_every_review_attempt(attempt, before, after, changed, reviewed, signed)
            REVIEW_OPERATION_CONTRACTS[operation](attempt, before, after, changed, reviewed)

        judging.judge(f"{label}@{commit[:12]} {recorded.record.command.get('operation')}", checks)


def label_of(repository: Path, roots: Sequence[Path]) -> str:
    for root in roots:
        if repository.is_relative_to(root.resolve()) and repository != root.resolve():
            return repository.relative_to(root.resolve()).as_posix()
    return repository.name


def judge(roots: Sequence[Path]) -> ContractsReport:
    judging = Judging()
    rees, reviews = histories([root.resolve() for root in roots])
    for ree in rees:
        judge_ree(judging, ree, label_of(ree, roots))
    for review in reviews:
        judge_review(judging, review, label_of(review, roots))
    return judging.report([label_of(repository, roots) for repository in (*rees, *reviews)])


def main() -> int:
    parser = argparse.ArgumentParser(description="Judge every REE and review history under the roots by its contracts.")
    parser.add_argument("roots", nargs="*", type=Path, help="a dossier, or the histories themselves")
    parser.add_argument("-o", "--output", type=Path, help="the directory to write contracts.json to")
    parser.add_argument("--declared", action="store_true", help="print every claim the contracts declare, and stop")
    args = parser.parse_args()
    if args.declared:
        sys.stdout.write("".join(f"{claim}\n" for claim in declared_claims()))
        return 0
    if args.output is None:
        parser.error("judging needs an output directory")
    report = judge(args.roots)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "contracts.json").write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    violated = sum(len(rule.findings) for rule in report.rules)
    reached = sum(1 for count in report.claims.values() if count)
    sys.stdout.write(
        f">> contracts {report.verdict}: {violated} findings, {reached}/{len(report.claims)} claims judged\n"
    )
    return EXIT[report.verdict]


if __name__ == "__main__":
    raise SystemExit(main())
