import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from scripts.gates import assurance_gate as gate

HEAD = "a" * 40


def write_run(
    root: Path,
    tier: str,
    tests: dict[str, tuple[str, dict[str, Any] | None]],
    revision: str = HEAD,
    selected: tuple[str, ...] = (),
    assessed_tree: str = "tree",
    contracts: dict[str, dict[str, Any] | None] | None = None,
) -> Path:
    reported = gate.REPORTS / root.name
    root.mkdir(parents=True)
    entries = []
    for index, (name, (outcome, report)) in enumerate(tests.items()):
        directory = f"tests/t{index}"
        (reported / directory / "verification").mkdir(parents=True)
        entry = {"name": name, "outcome": outcome, "directory": directory, "behaviour": "missing"}
        if report is not None:
            (reported / directory / "verification/assurance.json").write_text(json.dumps(report))
            entry["behaviour"] = report["verdict"]
        judged_by_contracts = (contracts or {}).get(name, contracts_report())
        if judged_by_contracts is not None:
            (reported / directory / "verification/contracts.json").write_text(json.dumps(judged_by_contracts))
        entries.append(entry)
    record = {"tier": tier, "build_revision": revision, "selected": list(selected), "tests": entries}
    (root / "run.json").write_text(json.dumps({**record, "tests": [{**e, "behaviour": None} for e in entries]}))
    (reported / "run.json").write_text(json.dumps({**record, "assessed_tree": assessed_tree}))
    return root


def checker_report(**rules: str) -> dict[str, Any]:
    verdicts = set(rules.values())
    verdict = "violated" if "violated" in verdicts else "inconclusive" if "inconclusive" in verdicts else "passed"
    return {"verdict": verdict, "rules": [{"rule": rule, "verdict": value} for rule, value in rules.items()]}


def contracts_report(violated: tuple[str, ...] = (), claims: dict[str, int] | None = None) -> dict[str, Any]:
    rules = [
        {"rule": rule, "verdict": "violated", "findings": [{"subject": "ree", "reason": "violated"}]}
        for rule in violated
    ]
    return {"verdict": "violated" if violated else "held", "rules": rules, "claims": claims or {}}


@pytest.fixture(autouse=True)
def recorded_reports(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(gate, "REPORTS", tmp_path / "reports")
    monkeypatch.setattr(gate, "clean_head", lambda: (HEAD, "tree", []))


def expectation(test: str, violated: tuple[str, ...] = (), inconclusive: tuple[str, ...] = ()) -> dict[str, Any]:
    return {test: gate.Expectation(test, frozenset(violated), frozenset(inconclusive), "known bug")}


def judged(run: Path, expectations: dict[str, Any] | None = None) -> dict[str, Any]:
    return {item.test: item for item in gate.judge_runs([run], expectations or {})}


def test_a_passing_test_with_conforming_behaviour_is_accepted(tmp_path: Path) -> None:
    run = write_run(tmp_path / "run", "e2e-system", {"t": ("passed", checker_report(a="passed", b="not_triggered"))})
    assert judged(run)["t"].accepted


def test_a_passing_test_whose_behaviour_is_violated_is_refused(tmp_path: Path) -> None:
    run = write_run(tmp_path / "run", "e2e-system", {"t": ("passed", checker_report(a="violated", b="inconclusive"))})
    (item,) = judged(run).values()
    assert not item.accepted
    assert item.problems == ["behaviour violated: violated a; inconclusive b"]


@pytest.mark.parametrize(("outcome", "report"), [("failed", checker_report(a="passed")), ("passed", None)])
def test_a_failed_test_or_one_without_a_verdict_is_refused(tmp_path: Path, outcome: str, report: Any) -> None:
    run = write_run(tmp_path / "run", "e2e-system", {"t": (outcome, report)})
    assert not judged(run)["t"].accepted


def test_a_verdict_is_read_only_where_the_assessment_reached_one(tmp_path: Path) -> None:
    run = write_run(tmp_path / "run", "e2e-system", {"t": ("passed", checker_report(a="passed"))})
    reported = gate.REPORTS / run.name / "run.json"
    record = json.loads(reported.read_text())
    record["tests"][0]["behaviour"] = "error"
    reported.write_text(json.dumps(record))
    (item,) = judged(run).values()
    assert item.behaviour == "missing"
    assert not item.accepted


def test_a_run_nothing_assessed_has_no_verdicts_and_is_not_certified(tmp_path: Path) -> None:
    run = write_run(tmp_path / "e2e-system", "e2e-system", {"t": ("passed", checker_report(a="passed"))})
    shutil.rmtree(gate.REPORTS / run.name)
    (item,) = judged(run).values()
    assert item.behaviour == "missing"
    assert "e2e-system was not assessed by HEAD's tree" in gate.certification_problems([run], [item], {})[0]


def test_certification_needs_every_run_assessed_by_heads_tree(tmp_path: Path) -> None:
    runs = [
        write_run(tmp_path / tier, tier, {f"{tier}-t": ("passed", checker_report(a="passed"))}, assessed_tree=tree)
        for tier, tree in [
            ("e2e-system", "tree"),
            ("e2e-gui-instant", "older"),
            ("e2e-faults", ""),
            ("e2e-cli", "tree"),
        ]
    ]
    problems = gate.certification_problems(runs, gate.judge_runs(runs, {}), {})
    assert [problem.split(";")[0] for problem in problems] == [
        "e2e-gui-instant was not assessed by HEAD's tree",
        "e2e-faults was not assessed by HEAD's tree",
    ]


def test_an_xfail_is_accepted_only_when_excused(tmp_path: Path) -> None:
    run = write_run(tmp_path / "run", "e2e-system", {"t": ("xfailed", checker_report(a="passed"))})
    assert judged(run)["t"].problems == ["xfailed, and nothing excuses it"]
    assert judged(run, expectation("t"))["t"].accepted


def test_an_expectation_excuses_exactly_the_rules_it_names(tmp_path: Path) -> None:
    excuse = expectation("t", violated=("a",), inconclusive=("b",))
    exact_report = checker_report(a="violated", b="inconclusive")
    exact = write_run(tmp_path / "exact", "e2e-system", {"t": ("xfailed", exact_report)})
    more = write_run(tmp_path / "more", "e2e-system", {"t": ("xfailed", checker_report(a="violated", c="violated"))})
    fixed = write_run(tmp_path / "fixed", "e2e-system", {"t": ("passed", checker_report(a="passed"))})
    assert judged(exact, excuse)["t"].excused_by == "known bug"
    assert not judged(more, excuse)["t"].accepted
    assert not judged(fixed, excuse)["t"].accepted


def test_certification_needs_every_tier_from_a_clean_head_and_no_unused_expectation(tmp_path: Path) -> None:
    system = write_run(tmp_path / "system", "e2e-system", {"t": ("passed", checker_report(a="passed"))})
    gui = write_run(tmp_path / "gui", "e2e-gui-instant", {"g": ("passed", checker_report(a="passed"))})
    faults = write_run(tmp_path / "faults", "e2e-faults", {"f": ("passed", checker_report(a="passed"))})
    cli = write_run(tmp_path / "cli", "e2e-cli", {"c": ("passed", checker_report(a="passed"))})
    stale = write_run(tmp_path / "stale", "e2e-gui-instant", {"g": ("passed", None)}, revision=HEAD + "-dirty")
    judgements = gate.judge_runs([system, gui, faults, cli], {})

    assert gate.certification_problems([system, gui, faults, cli], judgements, {}) == []
    assert gate.certification_problems([system, faults, cli], judgements, {}) == [
        "no e2e-gui-instant run among the runs certified"
    ]
    assert gate.certification_problems([system, gui, cli], judgements, {}) == [
        "no e2e-faults run among the runs certified"
    ]
    assert gate.certification_problems([system, gui, faults], judgements, {}) == [
        "no e2e-cli run among the runs certified"
    ]
    assert gate.certification_problems([system, stale, faults, cli], judgements, {}) == [
        f"stale ran on {HEAD}-dirty, not HEAD {HEAD}"
    ]
    partial = write_run(tmp_path / "partial", "e2e-faults", {"f": ("passed", None)}, selected=("test_x",))
    assert gate.certification_problems([system, gui, partial, cli], judgements, {}) == [
        "partial ran only the tests matching test_x, not its whole tier"
    ]
    assert gate.certification_problems([system, gui, faults, cli], judgements, expectation("gone")) == [
        "expected-verdicts.toml excuses gone, which no run ran"
    ]


def test_expectations_need_a_reason(tmp_path: Path) -> None:
    path = tmp_path / "expected.toml"
    path.write_text('[[expected]]\ntest = "t"\nviolated = ["a"]\n')
    with pytest.raises(ValueError, match="needs a test and a reason"):
        gate.load_expectations(path)


def test_the_committed_expectations_load() -> None:
    assert all(item.reason.strip() for item in gate.load_expectations().values())


def covering(
    report: dict[str, Any], reached: dict[str, int], triggered: dict[str, int] | None = None
) -> dict[str, Any]:
    for rule in report["rules"]:
        rule["triggered"] = (triggered or {}).get(rule["rule"], 0)
    report["coverage"] = {"transitions": {"Run": reached}, "messages": {"dispatch": {"error": 0}}}
    return report


def test_the_suite_must_reach_every_declared_item_it_does_not_excuse(tmp_path: Path) -> None:
    first = covering(
        checker_report(a="passed", b="not_triggered"), {"queued -> running": 1, "running -> failed": 0}, {"a": 1}
    )
    second = covering(checker_report(a="passed", b="not_triggered"), {"queued -> running": 0, "running -> failed": 0})
    run = write_run(tmp_path / "run", "e2e-system", {"t": ("passed", first), "u": ("passed", second)})
    judgements = gate.judge_runs([run], {})
    assert all(item.accepted for item in judgements)

    assert gate.coverage_problems(judgements, {}) == [
        "no gated test reaches Run running -> failed",
        "no gated test reaches dispatch: error",
        "no gated test reaches rule:b",
    ]
    excused = {"Run running -> failed": "r", "dispatch: error": "r", "rule:b": "r"}
    assert gate.coverage_problems(judgements, excused) == []


def test_an_unreached_item_a_test_reaches_or_the_spec_dropped_is_stale(tmp_path: Path) -> None:
    report = covering(checker_report(a="passed"), {"queued -> running": 1}, {"a": 1})
    run = write_run(tmp_path / "run", "e2e-system", {"t": ("passed", report)})
    judgements = gate.judge_runs([run], {})
    excused = {"Run queued -> running": "r", "dispatch: error": "r", "Run gone -> away": "r"}
    assert gate.coverage_problems(judgements, excused) == [
        "expected-verdicts.toml declares Run queued -> running unreached, but a test reached it: remove it",
        "expected-verdicts.toml declares Run gone -> away unreached, which the specification does not declare",
    ]


def test_unreached_entries_need_items_and_a_reason_and_name_each_item_once(tmp_path: Path) -> None:
    path = tmp_path / "expected.toml"
    path.write_text('[[unreached]]\nitems = ["rule:a"]\n')
    with pytest.raises(ValueError, match="needs items and a reason"):
        gate.load_unreached(path)
    path.write_text(
        '[[unreached]]\nitems = ["rule:a"]\nreason = "r"\n[[unreached]]\nitems = ["rule:a"]\nreason = "s"\n'
    )
    with pytest.raises(ValueError, match="rule:a is declared unreached twice"):
        gate.load_unreached(path)


def test_the_committed_unreached_items_load() -> None:
    assert all(reason.strip() for reason in gate.load_unreached().values())


def test_an_invocation_finds_the_runs_that_name_it(tmp_path: Path) -> None:
    def run(name: str, record: str) -> Path:
        (tmp_path / name).mkdir()
        (tmp_path / name / "run.json").write_text(record)
        return tmp_path / name

    system = run("e2e-system-1", json.dumps({"tier": "e2e-system", "invocation": "this"}))
    faults = run("e2e-faults-1", json.dumps({"tier": "e2e-faults", "invocation": "this"}))
    run("e2e-system-0", json.dumps({"tier": "e2e-system", "invocation": "earlier"}))
    run("e2e-gui-instant-0", json.dumps({"tier": "e2e-gui-instant"}))
    run("e2e-faults-0", "{not json")
    (tmp_path / "e2e-system-2").mkdir()

    assert gate.runs_of("this", tmp_path) == [faults, system]
    assert gate.runs_of("never", tmp_path) == []


def write_case(directory: Path, digest: str, expects: dict[str, Any]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{digest}.json").write_text(json.dumps({"exercise": {}, "expects": expects}))


def test_an_exercise_case_excuses_exactly_the_violations_it_expects_in_its_own_test(tmp_path: Path) -> None:
    cases = tmp_path / "exercises"
    violated = {"kind": "violated", "rule": "seal_ree.a_repeat_changes_nothing", "subject": "Ree reviewer"}
    answered = {"kind": "answer", "step": 3, "rule": "no_result", "subject": "ree seal-ree"}
    write_case(cases, "shows", {"kind": "shows", "problems": [violated, answered]})
    write_case(cases, "answers", {"kind": "shows", "problems": [answered]})
    write_case(cases, "conforms", {"kind": "conforms"})
    test = gate.CASE_TEST.format(digest="shows")
    excuses = gate.load_case_expectations(cases)
    assert list(excuses) == [test]
    assert excuses[test].violated == {"seal_ree.a_repeat_changes_nothing"}
    assert excuses[test].source == "exercises/shows.json"

    exact = write_run(
        tmp_path / "exact",
        "e2e-cli",
        {test: ("passed", checker_report(**{"seal_ree.a_repeat_changes_nothing": "violated"}))},
    )
    fixed = write_run(
        tmp_path / "fixed",
        "e2e-cli",
        {test: ("passed", checker_report(**{"seal_ree.a_repeat_changes_nothing": "passed"}))},
    )
    assert judged(exact, excuses)[test].accepted
    assert judged(fixed, excuses)[test].problems == [
        "behaviour passed: no rule open; exercises/shows.json excuses violated seal_ree.a_repeat_changes_nothing"
    ]


def test_an_exercise_case_excuses_the_rules_it_expects_to_leave_inconclusive(tmp_path: Path) -> None:
    cases = tmp_path / "exercises"
    unordered = {"kind": "inconclusive", "rule": "drift-is-found-by-the-next-attempt", "subject": "Drift drift-0"}
    write_case(cases, "open", {"kind": "shows", "problems": [unordered]})
    test = gate.CASE_TEST.format(digest="open")
    excuses = gate.load_case_expectations(cases)
    assert excuses[test].violated == frozenset()
    assert excuses[test].inconclusive == frozenset({"drift-is-found-by-the-next-attempt"})
    assert excuses[test].reason.endswith("drift-is-found-by-the-next-attempt inconclusive")

    left_open = write_run(
        tmp_path / "open",
        "e2e-cli",
        {test: ("passed", checker_report(**{"drift-is-found-by-the-next-attempt": "inconclusive"}))},
    )
    assert judged(left_open, excuses)[test].accepted


def test_a_test_excused_by_both_the_verdicts_and_a_case_is_refused(tmp_path: Path) -> None:
    cases = tmp_path / "exercises"
    write_case(cases, "d", {"kind": "shows", "problems": [{"kind": "violated", "rule": "r", "subject": "s"}]})
    verdicts = tmp_path / "expected.toml"
    verdicts.write_text(f'[[expected]]\ntest = "{gate.CASE_TEST.format(digest="d")}"\nviolated = ["r"]\nreason = "x"\n')
    with pytest.raises(ValueError, match="excused by both"):
        gate.all_expectations(verdicts, cases)


def test_the_committed_cases_load_as_excuses() -> None:
    assert all(item.source.startswith("exercises/") for item in gate.load_case_expectations().values())


def test_a_test_is_judged_by_its_contracts_as_well(tmp_path: Path) -> None:
    run = write_run(
        tmp_path / "run",
        "e2e-system",
        {"t": ("passed", checker_report(a="passed")), "u": ("passed", checker_report(a="passed"))},
        contracts={"u": contracts_report(violated=("seal_ree.a_repeat_changes_nothing",))},
    )
    found = judged(run)
    assert found["t"].accepted
    assert found["u"].problems == ["behaviour violated: violated seal_ree.a_repeat_changes_nothing"]
    excused = judged(run, expectation("u", violated=("seal_ree.a_repeat_changes_nothing",)))
    assert excused["u"].accepted


def test_a_test_whose_contracts_were_not_judged_has_no_verdict(tmp_path: Path) -> None:
    run = write_run(
        tmp_path / "run", "e2e-system", {"t": ("passed", checker_report(a="passed"))}, contracts={"t": None}
    )
    assert judged(run)["t"].behaviour == "missing"


def test_the_suite_must_judge_every_claim_it_does_not_excuse(tmp_path: Path) -> None:
    run = write_run(
        tmp_path / "run",
        "e2e-system",
        {"t": ("passed", checker_report(a="passed")), "u": ("passed", checker_report(a="passed"))},
        contracts={
            "t": contracts_report(claims={"seal_ree.a_repeat_changes_nothing": 0, "seal_ree.changes_only_the_seal": 2}),
            "u": contracts_report(claims={"seal_ree.a_repeat_changes_nothing": 0, "seal_ree.changes_only_the_seal": 0}),
        },
    )
    judgements = gate.judge_runs([run], {})
    assert gate.coverage_problems(judgements, {}) == ["no gated test reaches claim:seal_ree.a_repeat_changes_nothing"]
    assert gate.coverage_problems(judgements, {"claim:seal_ree.a_repeat_changes_nothing": "r"}) == []
