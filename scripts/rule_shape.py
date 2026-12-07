from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONTRACTS = ROOT / "assurance" / "contracts"


def contract_files(root: Path = CONTRACTS) -> list[Path]:
    files = [*root.glob("*.py"), *root.glob("operations/*.py")]
    return sorted(path for path in files if not path.name.startswith("test_") and path.name != "judge.py")


def is_a_rule(function: ast.FunctionDef) -> bool:
    return isinstance(function.returns, ast.Name) and function.returns.id == "bool"


def problems_in_a_claim(claim: ast.expr) -> Iterator[str]:
    for node in ast.walk(claim):
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            yield "an `or` in a returned claim: a premise returns early, an alternative is a branch"
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("all", "any"):
            yield f"`{node.func.id}()` in a returned claim: a rule judges one item, its check loops"


def problems_in_a_rule(function: ast.FunctionDef) -> Iterator[tuple[int, str]]:
    for node in ast.walk(function):
        if isinstance(node, ast.For | ast.While):
            yield node.lineno, "a loop: a rule judges one item, its check loops"
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Constant) and node.value.value is False:
            yield node.lineno, "`return False`: a rule ends in its claim, never in a verdict"
        if isinstance(node, ast.Return) and node.value is not None:
            for problem in problems_in_a_claim(node.value):
                yield node.lineno, problem


def problems(path: Path) -> Iterator[tuple[int, str, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for function in tree.body:
        if not isinstance(function, ast.FunctionDef):
            continue
        found: list[tuple[int, str]] = [
            (node.lineno, "a ternary: each outcome is a branch of its own")
            for node in ast.walk(function)
            if isinstance(node, ast.IfExp)
        ]
        if is_a_rule(function):
            found.extend(problems_in_a_rule(function))
        for line, problem in sorted(set(found)):
            yield line, function.name, problem


def main() -> int:
    found = [
        f"{path.relative_to(ROOT)}:{line}: {function}: {problem}"
        for path in contract_files()
        for line, function, problem in problems(path)
    ]
    for problem in found:
        print(problem, file=sys.stderr)
    if found:
        print(f">> {len(found)} contract rules are not in their shape", file=sys.stderr)
        return 1
    print(">> every contract rule is in its shape")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
