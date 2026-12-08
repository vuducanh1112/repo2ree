from __future__ import annotations

import html
import re
import subprocess
import sys
from collections import Counter

import pytest

from repo2ree_repoview.overview.contract_trees import JUDGE, read
from repo2ree_repoview.overview.pages.contracts import FILL, Reach, anchor, page_contracts

TREES = read()
DECLARED = subprocess.run(
    [sys.executable, str(JUDGE), "--declared"], capture_output=True, text=True, check=True
).stdout.split()
UNREACHED = DECLARED[0]
REACH = Reach(
    gated=True,
    gate=Counter({claim: 2 for claim in DECLARED if claim != UNREACHED}),
    exercises={DECLARED[1]: ("0" * 16,)},
)


@pytest.fixture(scope="module")
def page() -> str:
    return html.unescape(page_contracts(TREES, REACH).body)


def test_every_claim_the_judge_declares_is_drawn_and_nothing_else() -> None:
    assert set(TREES.judged()) == set(DECLARED)


def test_every_link_on_the_page_lands_on_an_anchor(page: str) -> None:
    anchors = set(re.findall(r"""id=["']([^"']+)["']""", page))
    linked = set(re.findall(r'href="#([^"]+)"', page))
    assert linked
    assert linked <= anchors


def test_every_check_the_judge_calls_leads_to_its_tree(page: str) -> None:
    called = set(re.findall(r'href="#(tree-check_[a-z_]+)"', page))
    assert called == {f"tree-{tree.name}" for invariant in TREES.invariants for tree in invariant.trees}


def test_a_claim_no_test_reaches_is_marked_unreached(page: str) -> None:
    row = re.search(rf'<a xlink:href="#{re.escape(anchor(UNREACHED))}"[^>]*>\s*<polygon fill="([^"]+)"', page)
    assert row is not None
    assert row.group(1) == FILL["none"]
    assert re.search(r'<div class="k">Unreached</div><div class="v">1</div>', page)


def test_a_failed_attempt_reads_as_a_question(page: str) -> None:
    assert "the attempt failed?" in page
    assert "attempt.result.status" not in re.sub(r'(tooltip|title)="[^"]*"', "", page)


def test_without_gate_runs_the_page_says_so() -> None:
    body = html.unescape(page_contracts(TREES, Reach(gated=False, gate=Counter(), exercises={})).body)
    assert "no gate runs here" in body
