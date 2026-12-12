from __future__ import annotations

import json
import platform
from pathlib import Path

import pytest

from repo2ree_core.domain.ree.audit import audit
from repo2ree_core.domain.ree.steps import ree_steps
from repo2ree_core.execution.environment import (
    DEFAULT_SCAN_BUDGET_S,
    SCAN_BUDGET_VARIABLE,
    SeenEnvironment,
    SeenSoftware,
    scan_budget,
)
from repo2ree_core.execution.scripts import ScriptRun, run_script
from repo2ree_core.execution.tools import TOOLS_DIR, Arch
from repo2ree_core.operations.dispatch import run_command
from repo2ree_core.operations.initialize import initialize_ree
from repo2ree_core.persistence.capture_policy import capture_plan
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_protocol.command import (
    CheckWorkingEnvironmentArgs,
    CheckWorkingEnvironmentCommand,
    Command,
    PatchReeDefinitionArgs,
    PatchReeDefinitionCommand,
    RemoveSourceCommand,
    WriteScriptArgs,
    WriteScriptCommand,
)
from repo2ree_protocol.result import ActionResult
from repo2ree_protocol.tools import tool_env_var
from repo2ree_ree.capture import NotCaptured
from repo2ree_ree.digest import digest_bytes
from repo2ree_ree.environment import ObservedKernel, ObservedSoftware
from repo2ree_ree.hardware import HardwareObservation
from repo2ree_ree.reserved_paths import RESERVED_CHECK_WORKING_ENVIRONMENT_SCRIPT

PASSES = '#!/usr/bin/env sh\nset -eu\necho "checked in $(pwd)"\n'
FAILS = '#!/usr/bin/env sh\nset -eu\necho "cuda is missing" >&2\nexit 1\n'
FAKE_SYFT = """#!/bin/sh
printf '%s\\n' "$@" > "$FAKE_SYFT_ARGS"
for a do case $a in syft-json=*) out=${a#syft-json=};; esac; done
printf '{"descriptor":{"name":"syft","version":"9.9.9"},"artifacts":[{"name":"a"},{"name":"b"}]}' > "$out"
"""
BROKEN_SYFT = "#!/bin/sh\necho 'could not read the root' >&2\nexit 3\n"


@pytest.fixture(autouse=True)
def _no_syft(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("REPO2REE_TOOL_SYFT", str(tmp_path / "no-syft-here"))


def _syft(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, body: str) -> Path:
    syft = tmp_path / "syft"
    syft.write_text(body, encoding="utf-8")
    syft.chmod(0o755)
    monkeypatch.setenv("REPO2REE_TOOL_SYFT", str(syft))
    monkeypatch.setenv("FAKE_SYFT_ARGS", str(tmp_path / "syft-args"))
    return tmp_path / "syft-args"


def _run(layout: ReeLayout, command: Command) -> ActionResult:
    return run_command(command, log=lambda *_: None, layout=layout)


def _declared(tmp_path: Path, body: str = PASSES) -> ReeLayout:
    layout = ReeLayout(root=tmp_path / "ree")
    initialize_ree(layout, name="checked")
    written = _run(
        layout, WriteScriptCommand(args=WriteScriptArgs(path=RESERVED_CHECK_WORKING_ENVIRONMENT_SCRIPT, content=body))
    )
    assert written.status == "succeeded", written
    declared = _run(
        layout, PatchReeDefinitionCommand(args=PatchReeDefinitionArgs(patch={"check_working_environment": {}}))
    )
    assert declared.status == "succeeded", declared
    return layout


def _check(layout: ReeLayout, *, again: bool = False) -> ActionResult:
    return _run(layout, CheckWorkingEnvironmentCommand(args=CheckWorkingEnvironmentArgs(again=again)))


def _sboms(layout: ReeLayout) -> list[Path]:
    kept = layout.environment_sboms
    return sorted(kept.iterdir()) if kept.is_dir() else []


def test_a_passing_check_is_recorded_where_it_ran_and_completes_its_step(tmp_path: Path) -> None:
    layout = _declared(tmp_path)
    ree = ReeDirectory(layout).read_ree()
    assert audit(ree).check_working_environment.evidence == "missing"

    result = _check(layout)

    assert result.status == "succeeded", result
    ree = ReeDirectory(layout).read_ree()
    receipt = ree.subject.receipts.check_working_environment
    assert receipt is not None
    observed = receipt.working_environment
    assert isinstance(observed.hardware, HardwareObservation)
    assert isinstance(observed.kernel, ObservedKernel)
    assert observed.kernel.release == platform.release()
    assert observed.kernel.version
    assert receipt.check_working_environment_script_digest == (
        ree.subject.definition.check_working_environment.check_working_environment_script_digest
    )
    steps = {step.key: step.status for step in ree_steps(ree, audit(ree)).steps}
    assert steps["check_working_environment"] == "complete"


def test_a_failing_check_records_nothing_and_says_why(tmp_path: Path) -> None:
    layout = _declared(tmp_path, FAILS)
    lines: list[str] = []

    result = run_command(
        CheckWorkingEnvironmentCommand(),
        log=lambda _stream, _level, message: lines.append(message),
        layout=layout,
    )

    assert result.status == "failed"
    assert result.exit_code == 1
    assert "cuda is missing" in "\n".join(lines)
    assert ReeDirectory(layout).read_ree().subject.receipts.check_working_environment is None


def test_every_ree_starts_with_a_check_that_passes_and_its_step_still_to_do(tmp_path: Path) -> None:
    layout = ReeLayout(root=tmp_path / "ree")
    initialize_ree(layout, name="fresh")
    ree = ReeDirectory(layout).read_ree()
    assert ree.subject.definition.check_working_environment is not None
    assert audit(ree).check_working_environment.evidence == "missing"
    assert {step.key: step.status for step in ree_steps(ree, audit(ree)).steps}["check_working_environment"] == "ready"

    assert _check(layout).status == "succeeded"


def test_editing_the_check_leaves_it_stale_and_removing_the_source_keeps_it(tmp_path: Path) -> None:
    layout = _declared(tmp_path)
    assert _check(layout).status == "succeeded"

    assert _run(layout, RemoveSourceCommand()).status in ("succeeded", "failed")
    assert ReeDirectory(layout).read_ree().subject.receipts.check_working_environment is not None

    edited = PASSES + "command -v sh >/dev/null\n"
    _run(
        layout, WriteScriptCommand(args=WriteScriptArgs(path=RESERVED_CHECK_WORKING_ENVIRONMENT_SCRIPT, content=edited))
    )
    ree = ReeDirectory(layout).read_ree()
    assert audit(ree).check_working_environment.reasons == ("check script changed",)


def test_the_declared_check_cannot_be_undeclared(tmp_path: Path) -> None:
    layout = _declared(tmp_path)

    result = _run(
        layout, PatchReeDefinitionCommand(args=PatchReeDefinitionArgs(patch={"check_working_environment": None}))
    )

    assert result.status == "failed"
    assert result.failure is not None
    assert "every REE declares check_working_environment" in result.failure.message
    assert ReeDirectory(layout).read_ree().subject.definition.check_working_environment is not None


def test_without_syft_where_the_check_runs_the_software_is_not_observed_and_says_why(tmp_path: Path) -> None:
    layout = _declared(tmp_path)

    assert _check(layout).status == "succeeded"

    receipt = ReeDirectory(layout).read_ree().subject.receipts.check_working_environment
    assert receipt is not None
    assert receipt.working_environment.software == NotCaptured(
        reason="failed", detail=f"syft is not available for {platform.machine()} where the script ran"
    )
    assert not _sboms(layout)


def test_the_sbom_of_the_working_environment_is_kept_by_its_digest_with_what_the_scan_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = _declared(tmp_path)
    arguments = _syft(monkeypatch, tmp_path, FAKE_SYFT)

    assert _check(layout).status == "succeeded"

    receipt = ReeDirectory(layout).read_ree().subject.receipts.check_working_environment
    assert receipt is not None
    software = receipt.working_environment.software
    assert isinstance(software, ObservedSoftware)
    assert software.tool_version == "9.9.9"
    assert software.tool_digest == digest_bytes(FAKE_SYFT.encode())
    assert software.packages == 2
    kept = layout.environment_sbom(software.sbom_digest)
    assert _sboms(layout) == [kept]
    assert software.sbom_digest == digest_bytes(kept.read_bytes())
    assert json.loads(kept.read_text())["descriptor"]["version"] == "9.9.9"
    root = str(layout.root.resolve())
    assert root in software.excluded
    assert not any(path.startswith(f"{root}/") for path in software.excluded)
    assert "/proc" in software.excluded
    assert list(software.excluded) == sorted(software.excluded)
    given = arguments.read_text().splitlines()
    assert given[:3] == ["scan", "dir:/", "-q"]
    assert f".{root}/**" in given
    assert not list(layout.root.rglob(".workspace-environment-*"))
    committed = {entry.path for entry in capture_plan(layout, frozenset()).entries}
    assert kept.relative_to(layout.root).as_posix() in committed


def test_a_scan_that_fails_leaves_the_check_passing_and_says_what_syft_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = _declared(tmp_path)
    _syft(monkeypatch, tmp_path, BROKEN_SYFT)

    assert _check(layout).status == "succeeded"

    receipt = ReeDirectory(layout).read_ree().subject.receipts.check_working_environment
    assert receipt is not None
    software = receipt.working_environment.software
    assert software == NotCaptured(reason="failed", detail="syft exited with 3: could not read the root")


def test_a_failing_check_keeps_no_sbom(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _declared(tmp_path, FAILS)
    _syft(monkeypatch, tmp_path, FAKE_SYFT)

    assert _check(layout).status == "failed"

    assert not _sboms(layout)
    assert not list(layout.root.rglob(".workspace-environment-*"))


def test_a_check_again_without_syft_keeps_no_sbom_its_receipt_no_longer_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = _declared(tmp_path)
    _syft(monkeypatch, tmp_path, FAKE_SYFT)
    assert _check(layout).status == "succeeded"
    assert len(_sboms(layout)) == 1

    monkeypatch.setenv("REPO2REE_TOOL_SYFT", str(tmp_path / "no-syft-here"))
    assert _check(layout, again=True).status == "succeeded"

    assert not _sboms(layout)


def test_ree_puts_a_syft_for_each_architecture_next_to_the_script_and_the_probe_takes_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _syft(monkeypatch, tmp_path, FAKE_SYFT)
    other: Arch = "aarch64" if platform.machine() == "x86_64" else "x86_64"
    foreign = tmp_path / "foreign-syft"
    foreign.write_text("#!/bin/sh\nexit 9\n", encoding="utf-8")
    foreign.chmod(0o755)
    monkeypatch.setenv(tool_env_var(f"syft_{other}"), str(foreign))
    workspace = tmp_path / "workspace"
    (workspace / ".ree").mkdir(parents=True)
    (workspace / ".ree" / "step.sh").write_text(f"ls {TOOLS_DIR} > arches.txt\n", encoding="utf-8")

    outcome = run_script(
        ScriptRun(workspace, "working", script=".ree/step.sh", observed_environment=()), log=lambda *_: None
    )

    assert outcome.status == "succeeded"
    assert sorted((workspace / "arches.txt").read_text().split()) == sorted([platform.machine(), other])
    assert outcome.environment is not None
    software = outcome.environment.software
    assert isinstance(software, SeenSoftware)
    assert software.tool_digest == digest_bytes(FAKE_SYFT.encode())
    assert not (workspace / TOOLS_DIR).exists(), "ree takes back the tools it put next to the script"


SLOW_SYFT = "#!/bin/sh\nexec sleep 60\n"


def _observed_step(tmp_path: Path) -> SeenEnvironment | None:
    workspace = tmp_path / "workspace"
    (workspace / ".ree").mkdir(parents=True, exist_ok=True)
    (workspace / ".ree" / "step.sh").write_text("echo ran > ran.txt\n", encoding="utf-8")
    outcome = run_script(
        ScriptRun(workspace, "working", script=".ree/step.sh", observed_environment=()), log=lambda *_: None
    )
    assert outcome.status == "succeeded", "the budget stops the scan, never the script"
    assert (workspace / "ran.txt").read_text() == "ran\n"
    return outcome.environment


def test_a_scan_past_its_budget_is_stopped_and_says_how_to_give_it_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _syft(monkeypatch, tmp_path, SLOW_SYFT)
    monkeypatch.setenv(SCAN_BUDGET_VARIABLE, "2")

    seen = _observed_step(tmp_path)

    assert seen is not None
    assert isinstance(seen.software, NotCaptured)
    assert seen.software.detail is not None
    assert seen.software.detail.startswith("the scan took longer than 2s")
    assert f"{SCAN_BUDGET_VARIABLE}=<seconds>" in seen.software.detail
    assert isinstance(seen.kernel, ObservedKernel), "the budget stops only the scan"
    assert not list((tmp_path / "workspace").glob(".workspace-environment-*")), "no partial SBOM is left behind"


def test_the_scan_budget_is_read_from_its_variable_and_a_value_that_is_no_count_of_seconds_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(SCAN_BUDGET_VARIABLE, raising=False)
    assert scan_budget() == DEFAULT_SCAN_BUDGET_S
    monkeypatch.setenv(SCAN_BUDGET_VARIABLE, "300")
    assert scan_budget() == 300
    for told in ("0", "-5", "ten", "1.5"):
        monkeypatch.setenv(SCAN_BUDGET_VARIABLE, told)
        assert scan_budget() == DEFAULT_SCAN_BUDGET_S
