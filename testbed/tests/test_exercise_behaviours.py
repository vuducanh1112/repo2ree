import json
from pathlib import Path
from typing import get_args

from pydantic import JsonValue

from repo2ree_testbed.exercise import Exercise, InitializeRee
from repo2ree_testbed.exercise_behaviours import (
    ActionStatus,
    Claim,
    FailureCategory,
    Outcome,
    Verdict,
    declared,
    from_report,
    outcomes,
)
from repo2ree_testbed.exercise_case import HandWritten, case_of, cases, write
from repo2ree_testbed.exercise_cli import Ran, Replayed
from repo2ree_testbed.exercise_verdict import CLI_SCHEMA, Trace, schema_command

REPORT = {
    "rules": [
        {"rule": "machine:Attempt", "triggered": 2, "findings": [{"verdict": "violated", "subject": "Attempt a"}]},
        {"rule": "evidence", "triggered": 1, "findings": []},
        {"rule": "machine:Execution", "triggered": 0, "findings": []},
    ],
}
CONTRACTS = {
    "rules": [
        {
            "rule": "seal_ree.a_repeat_changes_nothing",
            "verdict": "violated",
            "findings": [{"subject": "author@abc", "reason": "violated"}],
        }
    ],
    "claims": {"seal_ree.changes_only_the_seal": 2, "seal_ree.a_repeat_changes_nothing": 1, "sign_ree.x": 0},
}
SEAL_CHANGED = Claim(claim="seal_ree.changes_only_the_seal")
REPEATED = Claim(claim="seal_ree.a_repeat_changes_nothing")


def test_the_cli_answers_behaviours_name_are_those_its_schema_declares() -> None:
    schema = json.loads(CLI_SCHEMA.read_text())["$defs"]
    assert set(get_args(ActionStatus.__value__)) == set(schema["ActionResult"]["properties"]["status"]["enum"])
    assert set(get_args(FailureCategory.__value__)) == set(schema["Failure"]["properties"]["category"]["enum"])


def test_the_reports_give_each_rules_verdicts_and_each_contract_claim_judged() -> None:
    assert set(from_report(REPORT, CONTRACTS)) == {
        Verdict(rule="machine:Attempt", verdict="violated"),
        Verdict(rule="machine:Attempt", verdict="held"),
        Verdict(rule="evidence", verdict="held"),
        Verdict(rule="seal_ree.a_repeat_changes_nothing", verdict="violated"),
        SEAL_CHANGED,
        REPEATED,
    }


def test_the_specification_declares_each_cli_core_rule_held_and_each_contract_claim() -> None:
    spec = {"cli_core": {"entities": ["Attempt"], "rules": ["evidence", "machine:Attempt"]}}

    assert set(declared(spec, ["seal_ree.changes_only_the_seal", "seal_ree.a_repeat_changes_nothing"])) == {
        Verdict(rule="evidence", verdict="held"),
        Verdict(rule="machine:Attempt", verdict="held"),
        SEAL_CHANGED,
        REPEATED,
    }


def test_each_command_answers_with_its_status_and_failure_category_or_no_result() -> None:
    failed: JsonValue = {"status": "failed", "failure": {"category": "precondition", "message": "seal it first"}}
    replayed = (
        Replayed(step=0, ree="author", operation="initialize_ree", ran=Ran(words=("initialize-ree",), exit=0)),
        Replayed(step=1, ree="author", operation="sign_ree", ran=Ran(words=("sign-ree",), exit=2, result=failed)),
    )

    assert set(outcomes(replayed, schema_command)) == {
        Outcome(command="initialize-ree", status=None, category=None),
        Outcome(command="sign-ree", status="failed", category="precondition"),
    }


def test_asking_for_help_answers_with_no_outcome_of_a_command() -> None:
    replayed = (
        Replayed(step=0, ree="author", operation="help", ran=Ran(words=("--help",), exit=0)),
        Replayed(step=1, ree="author", operation="help", ran=Ran(words=("review", "--help"), exit=0)),
        Replayed(step=2, ree="author", operation="initialize_ree", ran=Ran(words=("initialize-ree",), exit=0)),
    )

    assert set(outcomes(replayed, schema_command)) == {Outcome(command="initialize-ree", status=None, category=None)}


def test_a_case_is_read_back_with_every_behaviour_it_was_written_with(tmp_path: Path) -> None:
    behaviours = (
        Outcome(command="initialize-ree"),
        *from_report(REPORT, CONTRACTS),
    )
    exercise = Exercise(rees=("author",), steps=(InitializeRee(ree="author", name="x"),))
    trace = Trace(exercise=exercise, replayed=(), problems=(), behaviours=behaviours, spec_digest="sha256:spec")
    write(case_of(trace, HandWritten()), tmp_path)

    [case] = cases(tmp_path)

    assert set(case.behaviours.behaviours) == set(behaviours)
