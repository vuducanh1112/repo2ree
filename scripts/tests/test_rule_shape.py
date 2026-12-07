from __future__ import annotations

from pathlib import Path

import pytest
from scripts.rule_shape import CONTRACTS, contract_files, problems


def found(tmp_path: Path, source: str) -> list[str]:
    path = tmp_path / "rules.py"
    path.write_text(source, encoding="utf-8")
    return [problem for _line, _function, problem in problems(path)]


def test_a_rule_of_early_returns_and_one_claim_is_in_its_shape(tmp_path: Path) -> None:
    source = (
        "def a_rule(ree, path) -> bool:\n"
        "    if ree.seal is None:\n"
        "        return True\n"
        "    if path in ('ree.json',):\n"
        "        return True\n"
        "    return path.startswith('signatures/') and ree.seal.ree_digest is not None\n"
    )
    assert found(tmp_path, source) == []


@pytest.mark.parametrize(
    ("source", "problem"),
    [
        ("def r(a, b) -> bool:\n    return a or b\n", "an `or` in a returned claim"),
        ("def r(xs) -> bool:\n    return all(x for x in xs)\n", "`all()` in a returned claim"),
        ("def r(xs) -> bool:\n    return not any(x for x in xs)\n", "`any()` in a returned claim"),
        ("def r(a) -> bool:\n    value = 1 if a else 2\n    return value == 1\n", "a ternary"),
        ("def r(xs) -> bool:\n    for x in xs:\n        pass\n    return True\n", "a loop"),
        ("def r(a) -> bool:\n    if a:\n        return False\n    return True\n", "`return False`"),
    ],
)
def test_a_rule_out_of_its_shape_is_named(tmp_path: Path, source: str, problem: str) -> None:
    named = found(tmp_path, source)
    assert len(named) == 1
    assert named[0].startswith(problem)


def test_only_a_function_that_returns_a_verdict_is_a_rule(tmp_path: Path) -> None:
    source = "def digest_of(files) -> str:\n    for path in files:\n        return path\n    return ''\n"
    assert found(tmp_path, source) == []


def test_a_check_may_loop_but_holds_no_ternary(tmp_path: Path) -> None:
    source = (
        "def check(ree, changed):\n"
        "    for path in changed:\n"
        "        assert a_rule(ree, path)\n"
        "    label = 'a' if ree else 'b'\n"
    )
    assert [problem.split(":")[0] for problem in found(tmp_path, source)] == ["a ternary"]


def test_every_contract_rule_is_in_its_shape() -> None:
    assert contract_files(CONTRACTS)
    assert [problem for path in contract_files(CONTRACTS) for problem in problems(path)] == []
