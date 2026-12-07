from __future__ import annotations

from pathlib import Path

import pytest
from judge import histories, judge

from repo2ree_testbed.artifacts import run_dir
from repo2ree_testbed.runs.assess import gate_runs

REES, REVIEWS = histories(gate_runs())


@pytest.mark.parametrize("history", [*REES, *REVIEWS], ids=lambda history: str(history.relative_to(run_dir() / "e2e")))
def test_every_history_keeps_its_contracts(history: Path) -> None:
    report = judge([history])
    assert [(rule.rule, finding.subject, finding.reason) for rule in report.rules for finding in rule.findings] == []
