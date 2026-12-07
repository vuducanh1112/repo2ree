#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scripts.gates import receipts
from scripts.gates.receipts import AssuranceGateReceipt, Coverage, TestVerdict

ROOT = Path(__file__).resolve().parents[2]
EXPECTATIONS = ROOT / "assurance/checker/expected-verdicts.toml"
CASES = ROOT / "exercises"
CASE_TEST = "testbed/suites/exercise/test_cases.py::test_a_case_shows_what_it_expects[{digest}]"
RECEIPT = receipts.path(ROOT, "assurance-gate")
RUNS = Path(os.environ.get("REPO2REE_TEST_RUN_DIR") or ROOT / "test-artifacts") / "e2e"
REPORTS = ROOT / "reports" / "behaviour"
TIERS = ("e2e-system", "e2e-gui-instant", "e2e-faults", "e2e-cli")
ACCEPTED_OUTCOMES = {"passed", "xfailed"}
NON_PASSING = ("violated", "inconclusive")


@dataclass(frozen=True)
class Expectation:
    test: str
    violated: frozenset[str]
    inconclusive: frozenset[str]
    reason: str
    source: str = "expected-verdicts.toml"


@dataclass
class Judgement:
    run: str
    test: str
    outcome: str
    behaviour: str
    rules: dict[str, frozenset[str]] = field(default_factory=dict)
    declared: frozenset[str] = frozenset()
    reached: frozenset[str] = frozenset()
    problems: list[str] = field(default_factory=list)
    excused_by: str = ""

    @property
    def accepted(self) -> bool:
        return not self.problems


def load_expectations(path: Path = EXPECTATIONS) -> dict[str, Expectation]:
    entries = tomllib.loads(path.read_text()).get("expected", [])
    expectations: dict[str, Expectation] = {}
    for entry in entries:
        unknown = set(entry) - {"test", "violated", "inconclusive", "reason"}
        if unknown or not entry.get("test") or not str(entry.get("reason", "")).strip():
            raise ValueError(f"{path}: an expectation needs a test and a reason, and nothing else: {entry}")
        if entry["test"] in expectations:
            raise ValueError(f"{path}: {entry['test']} is expected twice")
        expectations[entry["test"]] = Expectation(
            entry["test"],
            frozenset(entry.get("violated", [])),
            frozenset(entry.get("inconclusive", [])),
            entry["reason"],
        )
    return expectations


def load_case_expectations(directory: Path = CASES) -> dict[str, Expectation]:
    expectations: dict[str, Expectation] = {}
    for path in sorted(directory.glob("*.json")):
        expects = json.loads(path.read_text())["expects"]
        if expects["kind"] != "shows":
            continue
        violated, inconclusive = (
            frozenset(problem["rule"] for problem in expects["problems"] if problem["kind"] == kind)
            for kind in ("violated", "inconclusive")
        )
        if not violated and not inconclusive:
            continue
        test = CASE_TEST.format(digest=path.stem)
        shown = [
            f"{', '.join(sorted(rules))} {kind}"
            for kind, rules in (("violated", violated), ("inconclusive", inconclusive))
            if rules
        ]
        reason = f"the exercise case expects its exercise to show {' and '.join(shown)}"
        expectations[test] = Expectation(test, violated, inconclusive, reason, f"exercises/{path.name}")
    return expectations


def all_expectations(path: Path = EXPECTATIONS, cases: Path = CASES) -> dict[str, Expectation]:
    declared, kept = load_expectations(path), load_case_expectations(cases)
    if twice := sorted(declared.keys() & kept.keys()):
        raise ValueError(f"excused by both {path.name} and an exercise case: {', '.join(twice)}")
    return declared | kept


def load_unreached(path: Path = EXPECTATIONS) -> dict[str, str]:
    unreached: dict[str, str] = {}
    for entry in tomllib.loads(path.read_text()).get("unreached", []):
        unknown = set(entry) - {"items", "reason"}
        if unknown or not entry.get("items") or not str(entry.get("reason", "")).strip():
            raise ValueError(f"{path}: an unreached entry needs items and a reason, and nothing else: {entry}")
        for item in entry["items"]:
            if item in unreached:
                raise ValueError(f"{path}: {item} is declared unreached twice")
            unreached[item] = entry["reason"]
    return unreached


def coverage(report: dict[str, Any]) -> tuple[frozenset[str], frozenset[str]]:
    counts: dict[str, int] = {
        f"rule:{rule['rule']}": int(rule["triggered"]) for rule in report["rules"] if "triggered" in rule
    }
    exercised = report.get("coverage", {})
    for machine, edges in exercised.get("transitions", {}).items():
        counts |= {f"{machine} {edge}": count for edge, count in edges.items()}
    for boundary, messages in exercised.get("messages", {}).items():
        counts |= {f"{boundary}: {message}": count for message, count in messages.items()}
    counts |= {f"claim:{claim}": count for claim, count in report.get("claims", {}).items()}
    return frozenset(counts), frozenset(item for item, count in counts.items() if count)


def coverage_problems(judgements: list[Judgement], unreached: dict[str, str]) -> list[str]:
    declared = frozenset().union(*(item.declared for item in judgements))
    reached = frozenset().union(*(item.reached for item in judgements))
    excused = frozenset(unreached)
    problems = [f"no gated test reaches {item}" for item in sorted(declared - reached - excused)]
    problems += [
        f"expected-verdicts.toml declares {item} unreached, but a test reached it: remove it"
        for item in sorted(excused & reached)
    ]
    if declared:
        problems += [
            f"expected-verdicts.toml declares {item} unreached, which the specification does not declare"
            for item in sorted(excused - declared)
        ]
    return problems


def check_dossier(directory: Path, test: dict[str, Any]) -> dict[str, Any] | None:
    checked_path, contracts_path = directory / "verification/assurance.json", directory / "verification/contracts.json"
    if test.get("behaviour") not in {"passed", *NON_PASSING} or not checked_path.is_file():
        return None
    if not contracts_path.is_file():
        return None
    checked: dict[str, Any] = json.loads(checked_path.read_text())
    contracts: dict[str, Any] = json.loads(contracts_path.read_text())
    verdicts = [str(checked["verdict"]), "passed" if contracts["verdict"] == "held" else str(contracts["verdict"])]
    return checked | {
        "verdict": next((verdict for verdict in NON_PASSING if verdict in verdicts), "passed"),
        "rules": [*checked["rules"], *contracts["rules"]],
        "claims": contracts["claims"],
    }


def judge_test(run: str, directory: Path, test: dict[str, Any], expectations: dict[str, Expectation]) -> Judgement:
    name = str(test["name"])
    judgement = Judgement(run, name, str(test["outcome"]), "missing")
    if judgement.outcome not in ACCEPTED_OUTCOMES:
        judgement.problems.append(f"test {judgement.outcome}")
    report = check_dossier(directory, test)
    if report is None:
        judgement.problems.append(
            "no behaviour verdict: the dossier is missing, the run is not assessed, or the checker failed"
        )
        return judgement
    judgement.behaviour = str(report["verdict"])
    judgement.declared, judgement.reached = coverage(report)
    judgement.rules = {
        verdict: frozenset(rule["rule"] for rule in report["rules"] if rule["verdict"] == verdict)
        for verdict in NON_PASSING
    }
    expected = expectations.get(name)
    if expected is None:
        if judgement.outcome == "xfailed":
            judgement.problems.append("xfailed, and nothing excuses it")
        if judgement.behaviour != "passed":
            judgement.problems.append(f"behaviour {judgement.behaviour}: {describe(judgement.rules)}")
        return judgement
    wanted = {"violated": expected.violated, "inconclusive": expected.inconclusive}
    if judgement.rules != wanted:
        judgement.problems.append(
            f"behaviour {judgement.behaviour}: {describe(judgement.rules)}; {expected.source} excuses "
            f"{describe(wanted)}"
        )
    else:
        judgement.excused_by = expected.reason
    return judgement


def describe(rules: dict[str, frozenset[str]]) -> str:
    parts = [f"{verdict} {', '.join(sorted(names))}" for verdict, names in rules.items() if names]
    return "; ".join(parts) or "no rule open"


def assessed(root: Path) -> dict[str, Any]:
    report = REPORTS / root.name / "run.json"
    record: dict[str, Any] = json.loads((report if report.is_file() else root / "run.json").read_text())
    return record


def judge_runs(runs: list[Path], expectations: dict[str, Expectation]) -> list[Judgement]:
    return [
        judge_test(root.name, REPORTS / root.name / test["directory"], test, expectations)
        for root in runs
        for test in assessed(root)["tests"]
    ]


def report(judgements: list[Judgement], problems: list[str]) -> None:
    for item in judgements:
        mark = "ok  " if item.accepted else "FAIL"
        excused = "  (excused)" if item.excused_by else ""
        print(f"{mark} {item.outcome:<8} behaviour {item.behaviour:<13} {item.test}{excused}")
        for problem in item.problems:
            print(f"       {problem}")
    for problem in problems:
        print(f"FAIL {problem}")
    accepted = sum(item.accepted for item in judgements)
    print(f">> assurance gate: {accepted}/{len(judgements)} tests accepted, {len(problems)} other problems")


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()


def clean_head() -> tuple[str, str, list[str]]:
    problems = ["the working tree is not clean; commit first"] if git("status", "--porcelain") else []
    return git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}"), problems


def runs_of(invocation: str, directory: Path = RUNS) -> list[Path]:
    found = []
    for record in sorted(directory.glob("*/run.json")):
        try:
            named = json.loads(record.read_text()).get("invocation")
        except (OSError, ValueError):
            continue
        if named == invocation:
            found.append(record.parent)
    return found


def certification_problems(
    runs: list[Path], judgements: list[Judgement], expectations: dict[str, Expectation]
) -> list[str]:
    revision, tree, problems = clean_head()
    tiers: dict[str, Path] = {}
    for root in runs:
        run = assessed(root)
        built = run.get("build_revision") or "an unknown build"
        if built != revision:
            problems.append(f"{root.name} ran on {built}, not HEAD {revision}")
        if run.get("assessed_tree") != tree:
            problems.append(
                f"{root.name} was not assessed by HEAD's tree; run: python -m repo2ree_testbed assess {root}"
            )
        if selected := run.get("selected"):
            problems.append(f"{root.name} ran only the tests matching {' or '.join(selected)}, not its whole tier")
        if run["tier"] in tiers:
            problems.append(f"{root.name} and {tiers[run['tier']].name} are both {run['tier']} runs")
        tiers[run["tier"]] = root
    problems += [f"no {tier} run among the runs certified" for tier in TIERS if tier not in tiers]
    seen = {item.test for item in judgements}
    unused = [expectation for name, expectation in expectations.items() if name not in seen]
    problems += [f"{expectation.source} excuses {expectation.test}, which no run ran" for expectation in unused]
    return problems


def write_receipt(judgements: list[Judgement], runs: list[Path], unreached: dict[str, str]) -> None:
    revision, tree, _ = clean_head()
    receipt = AssuranceGateReceipt(
        revision=revision,
        tree=tree,
        written=receipts.now(),
        runs=tuple(str(root.relative_to(ROOT)) if root.is_relative_to(ROOT) else str(root) for root in runs),
        tests=tuple(
            TestVerdict(
                run=item.run,
                test=item.test,
                outcome=item.outcome,
                behaviour=item.behaviour,
                excused=item.excused_by or None,
            )
            for item in judgements
        ),
        coverage=Coverage(
            declared=len(frozenset().union(*(item.declared for item in judgements))),
            reached=len(frozenset().union(*(item.reached for item in judgements))),
            unreached=tuple(sorted(unreached)),
        ),
    )
    receipts.write(RECEIPT, receipt)


def verify() -> list[str]:
    _, tree, problems = clean_head()
    receipt = receipts.read(AssuranceGateReceipt, RECEIPT)
    if receipt is None:
        return [*problems, "no assurance-gate receipt for this clone; run: just assurance-gate"]
    if receipt.tree != tree:
        problems.append(f"the assurance-gate receipt covers {receipt.revision}, not HEAD; run: just assurance-gate")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("judge", "certify", "verify"))
    parser.add_argument("runs", nargs="*", type=Path, help="run directories `repo2ree_testbed e2e --per-test` wrote")
    parser.add_argument("--invocation", help="also every run that names this invocation (REPO2REE_TEST_RUN_ID)")
    args = parser.parse_args()
    if args.command == "verify":
        try:
            problems = verify()
        except receipts.ReceiptError as error:
            problems = [str(error)]
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1 if problems else 0
    runs = [root.resolve() for root in args.runs]
    if args.invocation:
        runs += [root for root in runs_of(args.invocation) if root not in runs]
    if not runs:
        parser.error(f"{args.command} needs at least one run directory, or an invocation that left some")
    expectations = all_expectations()
    unreached = load_unreached()
    judgements = judge_runs(runs, expectations)
    gaps = coverage_problems(judgements, unreached)
    problems = certification_problems(runs, judgements, expectations) + gaps if args.command == "certify" else []
    report(judgements, problems)
    if args.command == "judge":
        for gap in gaps:
            print(f"note {gap}")
    if problems or not all(item.accepted for item in judgements):
        return 1
    if args.command == "certify":
        write_receipt(judgements, runs, unreached)
        print(f">> assurance-gate receipt written for {clean_head()[0]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
