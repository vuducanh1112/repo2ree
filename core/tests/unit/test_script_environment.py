from __future__ import annotations

import os
from pathlib import Path

import pytest

from repo2ree_core.execution.capture import CapturePolicy
from repo2ree_core.execution.scripts import ScriptRun, run_script
from repo2ree_protocol import tools as tools_module
from repo2ree_protocol.tools import CA_BUNDLE_VARIABLES, take_up_tools

STEP = ".ree/step.sh"
NOTHING_TRACED = CapturePolicy(turned_off=frozenset({"processes", "network", "variables", "workspace_writes"}))


def test_the_scripts_an_author_wrote_run_without_rees_tools_and_their_ca_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tools_module, "_started_with", None)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("REPO2REE_TOOLS_BIN", "/ree/tools/bin")
    monkeypatch.setenv("REPO2REE_TOOLS_CA_BUNDLE", "/ree/ca-bundle.crt")
    for variable in CA_BUNDLE_VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    (tmp_path / ".ree").mkdir()
    (tmp_path / STEP).write_text('printf "%s\\n" "$PATH" "${SSL_CERT_FILE-unset}" > seen.txt\n')

    take_up_tools()
    outcome = run_script(
        ScriptRun(tmp_path, "working", script=STEP, capture=NOTHING_TRACED), log=lambda _s, _l, _m: None
    )

    assert os.environ["PATH"] == "/ree/tools/bin:/usr/bin:/bin"
    assert all(os.environ[variable] == "/ree/ca-bundle.crt" for variable in CA_BUNDLE_VARIABLES)
    assert outcome.status == "succeeded"
    assert (tmp_path / "seen.txt").read_text().splitlines() == ["/usr/bin:/bin", "unset"]


def test_a_ca_bundle_the_machine_names_itself_is_not_replaced_by_rees(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tools_module, "_started_with", None)
    monkeypatch.setenv("REPO2REE_TOOLS_CA_BUNDLE", "/ree/ca-bundle.crt")
    monkeypatch.setenv("SSL_CERT_FILE", "/etc/ssl/own.pem")

    take_up_tools()

    assert os.environ["SSL_CERT_FILE"] == "/etc/ssl/own.pem"
