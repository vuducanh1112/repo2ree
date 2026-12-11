from __future__ import annotations

import json
import tarfile
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result

import repo2ree_core.operations.session as session_module
from repo2ree_authoring.templates import experiment_run_templates, experiment_verify_templates
from repo2ree_cli.cli import REFUSED, cli
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_protocol.document import ReeStatusReport
from repo2ree_protocol.result import ActionResult
from repo2ree_ree.digest import digest_bytes
from repo2ree_ree.environment import ObservedSoftware
from repo2ree_ree.reserved_paths import (
    RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT,
    RESERVED_BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT,
)

BUILD_SCRIPT = RESERVED_BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT
PROJECT = Path(__file__).resolve().parents[3] / "examples/projects/instant/source"
runner = CliRunner()


def ree(root: Path, *words: str, input: str | None = None) -> Result:  # noqa: A002
    return runner.invoke(cli, ["-C", str(root), *words], input=input)


def outputs(result: Result) -> dict[str, Any]:
    answered = ActionResult.model_validate_json(result.stdout)
    assert answered.status == "succeeded", result.output
    return answered.outputs


@pytest.fixture
def root(tmp_path: Path) -> Path:
    root = tmp_path / "ree"
    assert ree(root, "initialize-ree", "--name", "demo").exit_code == 0
    return root


@pytest.fixture
def acquired(root: Path, tmp_path: Path) -> Path:
    archive = tmp_path / "project.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for path in PROJECT.iterdir():
            tar.add(path, arcname=path.name)
    result = ree(root, "acquire-source", "--archive", str(archive))
    assert result.exit_code == 0, result.output
    return root


def status(root: Path) -> ReeStatusReport:
    return ReeStatusReport.model_validate(outputs(ree(root, "--json", "status")))


def test_status_tells_a_person_what_to_run_next(root: Path) -> None:
    result = ree(root, "status")

    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("demo (draft, revision sha256:")
    assert "→  1 Acquire source" in result.stdout
    assert "(needs Build experiment environment)" in result.stdout
    assert result.stdout.rstrip().endswith(
        "next: Acquire source: ree acquire-source --archive PATH, or ree acquire-source --origin-url URL"
    )


def test_a_sealed_ree_names_no_next_step_and_says_what_its_seal_leaves_open(acquired: Path) -> None:
    assert ree(acquired, "seal-ree", "--no-experiment-environment-included").exit_code == 0

    result = ree(acquired, "status")

    assert status(acquired).steps.next is None
    assert "sealed: the open steps above are what its seal does not attest" in result.stdout
    assert result.stdout.rstrip().endswith(
        "next: ree review all reproduces it from its bundle; ree sign-ree signs it; ree bundle > FILE writes it to "
        "hand on"
    )


def test_status_gives_an_agent_the_revision_and_the_digest_of_each_script(root: Path) -> None:
    report = status(root)

    assert report.steps.next == "acquire_source"
    assert report.running is None
    build = next(script for script in report.scripts if script.kind == "build_experiment_environment")
    assert build.path == BUILD_SCRIPT
    assert build.etag is not None
    assert build.etag.startswith("sha256:")
    assert all(script.etag is not None for script in report.scripts if script.kind != "experiment_verify")


def test_a_hand_edit_is_pending_in_status_and_recorded_by_the_next_command(root: Path) -> None:
    layout = ReeLayout(root=root)
    layout.overlay_file(BUILD_SCRIPT).write_text("echo edited\n")

    pending = ree(root, "status")
    assert "next: ree update records your changes" in pending.stdout

    assert ree(root, "patch-ree-definition", "--version", "2").exit_code == 0
    definition = ReeDirectory(layout).read_ree().subject.definition
    assert definition.experiment_environment.build_experiment_environment_script_digest == digest_bytes(
        b"echo edited\n"
    )
    assert "records your changes" not in ree(root, "status").stdout


def test_a_refused_command_tells_a_person_what_to_run_next(root: Path) -> None:
    result = ree(root, "evaluate-reproducibility")

    assert result.exit_code == REFUSED
    assert "next: Acquire source: ree acquire-source" in result.stderr


def test_define_changes_the_fields_it_is_given_and_keeps_the_rest(root: Path) -> None:
    assert ree(root, "patch-ree-definition", "--version", "1.0", "--description", "A hello world.").exit_code == 0

    result = ree(root, "patch-ree-definition", "--version", "1.1", "--keyword", "hello", "--keyword", "world")

    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("revision sha256:")
    catalog = ReeDirectory(ReeLayout(root=root)).read_ree().subject.definition.catalog
    assert (catalog.version, catalog.description, list(catalog.keywords)) == (
        "1.1",
        "A hello world.",
        ["hello", "world"],
    )


def test_a_script_is_named_by_its_kind_and_a_wrong_name_is_told_what_is_right(root: Path) -> None:
    declared = ree(root, "patch-ree-definition", "--experiment", "fig")
    assert "declared experiment_run:fig at overlay/.ree/experiments/fig.sh" in declared.stderr

    assert ree(root, "lint-scripts", "--target", "experiment_run:fig").exit_code == 0

    mistyped = ree(root, "lint-scripts", "--target", "build_env")
    assert mistyped.exit_code == REFUSED
    assert "'build_env' is no script kind; one of build_experiment_environment" in mistyped.stderr

    unnamed = ree(root, "lint-scripts", "--target", "experiment_run")
    assert unnamed.exit_code == REFUSED
    assert "experiment_run names an experiment: experiment_run:EXPERIMENT" in unnamed.stderr


def test_define_declares_an_experiment_with_its_scripts_and_removes_them_with_it(root: Path) -> None:
    layout = ReeLayout(root=root)
    run, verify = (
        layout.overlay_file(".ree/experiments/fig.sh"),
        layout.overlay_file(".ree/experiments/fig.verify.sh"),
    )
    assert ree(root, "patch-ree-definition", "--experiment", "fig", "--output", "out.txt").exit_code == 0
    assert (run.read_text(), verify.read_text()) == (
        experiment_run_templates()[0].body,
        experiment_verify_templates()[0].body,
    )
    run.write_text("echo hi > out.txt\n")
    assert ree(root, "patch-ree-definition", "--experiment", "fig=out.csv").exit_code == 0

    [experiment] = ReeDirectory(layout).read_ree().subject.definition.experiments
    assert (experiment.name, [str(path) for path in experiment.output_paths]) == ("fig", ["out.csv"])
    assert experiment.verify_script_path == ".ree/experiments/fig.verify.sh"
    assert run.read_text() == "echo hi > out.txt\n"
    assert ree(root, "patch-ree-definition", "--remove-experiment", "fig").exit_code == 0
    assert not ReeDirectory(layout).read_ree().subject.definition.experiments
    assert not run.exists()
    assert not verify.exists()


def test_define_still_takes_a_json_patch_on_stdin(root: Path) -> None:
    result = ree(root, "patch-ree-definition", input=json.dumps({"name": "renamed"}))

    assert result.exit_code == 0, result.output
    assert ReeDirectory(ReeLayout(root=root)).read_ree().subject.definition.name == "renamed"


def test_an_output_names_the_experiment_it_follows(root: Path) -> None:
    result = ree(root, "patch-ree-definition", "--output", "out.txt")

    assert result.exit_code == REFUSED
    assert "--output names a path of the one --experiment NAME it comes with" in result.stderr


def test_infer_shows_each_proposal_against_the_script_as_written(acquired: Path) -> None:
    result = ree(acquired, "suggest-scripts", "--target", "build_experiment_environment")

    assert result.exit_code == 0, result.output
    assert f"{BUILD_SCRIPT}: needs input" in result.stdout
    assert "rule root-pip-requirements-v1" in result.stdout
    assert "--- written" in result.stdout


def test_infer_without_a_target_proposes_every_script(acquired: Path) -> None:
    result = ree(acquired, "--json", "suggest-scripts")

    assert result.exit_code == 0, result.output
    kinds = {item["target"]["kind"] for item in outputs(result)["results"]}
    assert {"build_experiment_environment", "check_working_environment", "launch"} <= kinds


def test_infer_writes_the_proposed_script(acquired: Path) -> None:
    result = ree(acquired, "--json", "suggest-scripts", "--target", "build_experiment_environment", "--write")

    assert result.exit_code == 0, result.output
    written = outputs(result)
    assert written["path"] == BUILD_SCRIPT
    assert written["rule"] == "root-pip-requirements-v1"
    assert "Inference rule: root-pip-requirements-v1" in ReeLayout(root=acquired).overlay_file(BUILD_SCRIPT).read_text()


def test_infer_refuses_to_write_what_no_rule_proposes(acquired: Path) -> None:
    before = ReeLayout(root=acquired).overlay_file(BUILD_SCRIPT).read_text()

    result = ree(acquired, "suggest-scripts", "--target", "build_experiment_environment", "--write", "--rule", "nope")

    assert result.exit_code == REFUSED
    assert f"inference proposes no script for {BUILD_SCRIPT} by rule nope" in result.stderr
    assert ReeLayout(root=acquired).overlay_file(BUILD_SCRIPT).read_text() == before


def test_infer_writes_one_script_at_a_time(root: Path) -> None:
    result = ree(root, "suggest-scripts", "--target", "launch", "--target", "check_working_environment", "--write")

    assert result.exit_code == REFUSED
    assert "--write writes one script" in result.stderr


def _ran(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    ran: list[Any] = []

    def run_command(cmd: Any, **_kwargs: Any) -> ActionResult:
        ran.append(cmd)
        return ActionResult(status="succeeded")

    monkeypatch.setattr(session_module, "run_command", run_command)
    return ran


def test_a_review_step_without_a_review_is_refused(root: Path) -> None:
    result = ree(root, "review", "activate-experiment-environment")

    assert result.exit_code == REFUSED
    assert "no review yet: open one with `ree review acquire-source`" in result.stderr


def test_acquiring_a_review_source_opens_a_review_of_its_own(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ran = _ran(monkeypatch)

    assert ree(root, "review", "acquire-source", "--basis", "bundled").exit_code == 0

    [opened] = ran
    assert opened.operation == "review_acquire_source"
    assert opened.args.review_id.startswith("review-")
    assert opened.args.basis == "bundled"


def test_run_experiment_verifies_what_it_ran_unless_told_not_to(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ran = _ran(monkeypatch)

    chained = ree(root, "--json", "run-experiment", "fig")
    alone = ree(root, "--json", "run-experiment", "--no-verify", "--again", "fig")

    assert (chained.exit_code, alone.exit_code) == (0, 0), chained.output + alone.output
    assert [(cmd.operation, cmd.args.experiment_name) for cmd in ran] == [
        ("run_experiment", "fig"),
        ("verify_experiment", "fig"),
        ("run_experiment", "fig"),
    ]
    assert ran[2].args.again


def test_review_all_runs_every_step_in_one_review(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert ree(root, "patch-ree-definition", "--experiment", "fig").exit_code == 0
    ReeLayout(root=root).overlay_file(".ree/experiments/fig.sh").write_text("echo hi\n")
    assert ree(root, "patch-ree-definition", "--version", "1").exit_code == 0
    ran = _ran(monkeypatch)

    result = ree(root, "--json", "review", "all", "--basis", "independent")

    assert result.exit_code == 0, result.output
    assert [cmd.operation for cmd in ran] == [
        "review_acquire_source",
        "review_build_experiment_environment",
        "review_activate_experiment_environment",
        "review_run_experiment",
        "review_verify_experiment",
    ]
    assert len({cmd.args.review_id for cmd in ran}) == 1
    assert ran[1].args.basis == "independent"
    assert [step["words"] for step in outputs(result)["steps"]][-2:] == [
        ["review", "run-experiment", "fig"],
        ["review", "verify-experiment", "fig"],
    ]


def test_review_all_stops_at_the_first_step_that_fails(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[Any] = []

    def run_command(cmd: Any, **_kwargs: Any) -> ActionResult:
        ran.append(cmd)
        if cmd.operation == "review_build_experiment_environment":
            return ActionResult.failed("execution", "the build failed")
        return ActionResult(status="succeeded")

    monkeypatch.setattr(session_module, "run_command", run_command)

    result = ree(root, "--json", "review", "all")

    assert result.exit_code == 1
    assert len(ran) == 2
    answered = ActionResult.model_validate_json(result.stdout)
    assert answered.failure is not None
    assert answered.failure.message == "the build failed"
    assert [step["status"] for step in answered.outputs["steps"]] == ["succeeded", "failed"]


def test_schema_describes_every_command_a_person_sees(root: Path) -> None:
    result = ree(root, "--json", "schema")

    assert result.exit_code == 0, result.output
    described = json.loads(result.stdout)
    words = {" ".join(command["words"]) for command in described["commands"]}
    assert {
        "status",
        "update",
        "patch-ree-definition",
        "suggest-scripts",
        "review all",
        "review run-experiment",
        "seal-ree",
        "cat",
    } <= words
    assert not {"settle", "build-info", "lint-draft", "manifest", "edit"} & words
    assert described["exit_codes"]["2"].startswith("refused")
    assert "precondition" in described["failure_categories"]


def test_schema_of_one_command_says_its_stdin_options_and_outputs(root: Path) -> None:
    [update] = json.loads(ree(root, "--json", "schema", "update").stdout)["commands"]
    [review_step] = json.loads(ree(root, "--json", "schema", "review", "acquire-source").stdout)["commands"]
    [cat] = json.loads(ree(root, "--json", "schema", "cat").stdout)["commands"]

    assert update["runs"] is True
    assert update.get("stdin") is None
    basis = next(param for param in review_step["params"] if param["name"] == "--basis")
    assert basis["choices"] == ["auto", "independent", "bundled"]
    assert cat["stdout"] == "bytes"


def test_schema_of_no_command_is_refused(root: Path) -> None:
    assert ree(root, "schema", "no-such").exit_code == REFUSED


def test_completion_prints_the_shell_script() -> None:
    result = runner.invoke(cli, ["completion", "bash"])

    assert result.exit_code == 0, result.output
    assert "_REE_COMPLETE" in result.stdout


def test_the_variables_every_run_records_are_declared_by_name(root: Path) -> None:
    declared = ree(root, "patch-ree-definition", "--record-variable", "PYTHONHASHSEED", "--record-variable", "LANG")
    assert declared.exit_code == 0, declared.output
    definition = ReeDirectory(ReeLayout(root=root)).read_ree().subject.definition
    assert definition.recorded_variables == ("LANG", "PYTHONHASHSEED")

    refused = ree(root, "patch-ree-definition", "--record-variable", "NOT A NAME")
    assert refused.exit_code == REFUSED
    assert "a variable name is letters, digits and underscores" in refused.stderr


def test_the_author_turns_captures_off_and_back_on(root: Path) -> None:
    turned_off = ree(
        root, "patch-ree-definition", "--turn-off-capture", "workspace_writes", "--turn-off-capture", "variables"
    )
    assert turned_off.exit_code == 0, turned_off.output
    definition = ReeDirectory(ReeLayout(root=root)).read_ree().subject.definition
    assert definition.turned_off_captures == ("variables", "workspace_writes")
    assert "captures the author's runs turn off: variables, workspace writes" in ree(root, "show").stdout

    back_on = ree(root, "patch-ree-definition", "--capture-everything")
    assert back_on.exit_code == 0, back_on.output
    everything = ReeDirectory(ReeLayout(root=root)).read_ree().subject.definition
    assert (everything.turned_off_captures, everything.turned_on_captures) == (None, ("file_access",))
    assert "captures the author's runs turn on: file access" in ree(root, "show").stdout

    defaults = ree(root, "patch-ree-definition", "--default-captures")
    assert defaults.exit_code == 0, defaults.output
    reset = ReeDirectory(ReeLayout(root=root)).read_ree().subject.definition
    assert (reset.turned_off_captures, reset.turned_on_captures) == (None, None)

    both = ree(root, "patch-ree-definition", "--turn-off-capture", "variables", "--capture-everything")
    assert both.exit_code == REFUSED
    unknown = ree(root, "patch-ree-definition", "--turn-off-capture", "telemetry")
    assert unknown.exit_code == REFUSED
    not_opt_in = ree(root, "patch-ree-definition", "--turn-on-capture", "network")
    assert not_opt_in.exit_code == REFUSED


def test_the_author_turns_on_file_access_and_cannot_also_turn_it_off(root: Path) -> None:
    turned_on = ree(root, "patch-ree-definition", "--turn-on-capture", "file_access")
    assert turned_on.exit_code == 0, turned_on.output
    assert ReeDirectory(ReeLayout(root=root)).read_ree().subject.definition.turned_on_captures == ("file_access",)

    contradicting = ree(root, "patch-ree-definition", "--turn-off-capture", "file_access")
    assert contradicting.exit_code != 0
    assert "turned both on and off: file_access" in contradicting.output


def test_every_author_run_on_one_machine_shares_the_sbom_of_the_working_environment_it_observed(
    acquired: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    syft = tmp_path / "syft"
    syft.write_text(
        "#!/bin/sh\n"
        "for a do case $a in syft-json=*) out=${a#syft-json=};; esac; done\n"
        """printf '{"descriptor":{"name":"syft","version":"9.9.9"},"artifacts":[]}' > "$out"\n""",
        encoding="utf-8",
    )
    syft.chmod(0o755)
    monkeypatch.setenv("REPO2REE_TOOL_SYFT", str(syft))
    layout = ReeLayout(root=acquired)
    layout.overlay_file(BUILD_SCRIPT).write_text("echo built > runtime.tar\n")
    assert ree(acquired, "patch-ree-definition", "--artifact-path", "runtime.tar").exit_code == 0

    assert ree(acquired, "check-working-environment").exit_code == 0
    built = ree(acquired, "build-experiment-environment")
    assert built.exit_code == 0, built.output

    layout.overlay_file(RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT).write_text('exec "$@"\n')
    assert ree(acquired, "patch-ree-definition", "--experiment", "fig", "--output", "out.txt").exit_code == 0
    layout.overlay_file(".ree/experiments/fig.sh").write_text("echo hi > out.txt\n")
    layout.overlay_file(".ree/experiments/fig.verify.sh").write_text("test -s out.txt\n")
    assert ree(acquired, "activate-experiment-environment").exit_code == 0
    ran = ree(acquired, "run-experiment", "fig")
    assert ran.exit_code == 0, ran.output

    receipts = ReeDirectory(layout).read_ree().subject.receipts
    assert receipts.check_working_environment is not None
    checked = receipts.check_working_environment.working_environment.software
    assert isinstance(checked, ObservedSoftware)
    others = (
        receipts.build_experiment_environment,
        receipts.activate_experiment_environment,
        receipts.experiments["fig"],
        receipts.verifications["fig"],
    )
    assert [receipt.working_environment.software for receipt in others if receipt is not None] == [checked] * 4
    entered = (receipts.activate_experiment_environment, receipts.experiments["fig"])
    assert [receipt.activation.experiment_environment.software for receipt in entered if receipt is not None] == [
        checked
    ] * 2
    assert sorted(layout.environment_sboms.iterdir()) == [layout.environment_sbom(checked.sbom_digest)]
