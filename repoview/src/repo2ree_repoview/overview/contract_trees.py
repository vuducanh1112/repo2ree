from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from repo2ree_repoview.repository import ROOT

CONTRACTS_DIR = ROOT / "assurance" / "contracts"
JUDGE = CONTRACTS_DIR / "judge.py"
DISPATCH = CONTRACTS_DIR / "operation_contracts.py"
FAILED = "attempt.result.status != 'succeeded'"

type Edge = Literal["", "yes", "no", "each", "either way", "after the loop"]
type Table = Literal["OPERATION_CONTRACTS", "REVIEW_OPERATION_CONTRACTS"]
type FlowName = Literal["judge_history", "judge_ree", "judge_review"]
FLOWS: tuple[FlowName, ...] = ("judge_history", "judge_ree", "judge_review")


@dataclass(frozen=True)
class Case:
    claim: str
    number: int
    guard: str
    requires: str
    line: int


@dataclass(frozen=True)
class Claim:
    name: str
    path: str
    line: int
    cases: tuple[Case, ...]
    parts: tuple[Claim, ...]

    @property
    def rule(self) -> str:
        return self.name.split(".", 1)[1]

    def judged(self) -> Iterator[str]:
        yield from (case.claim for case in self.cases) if self.cases else (self.name,)
        for part in self.parts:
            yield from part.judged()


@dataclass(frozen=True)
class Start:
    title: str


@dataclass(frozen=True)
class Judged:
    claims: tuple[Claim, ...]


@dataclass(frozen=True)
class Branch:
    condition: str


@dataclass(frozen=True)
class Loop:
    target: str
    over: str


@dataclass(frozen=True)
class Call:
    function: str
    arguments: str


@dataclass(frozen=True)
class Dispatch:
    table: Table


type Step = Start | Judged | Branch | Loop | Call | Dispatch


@dataclass
class Node:
    step: Step
    children: list[tuple[Edge, Node]] = field(default_factory=list)

    def nodes(self) -> Iterator[Node]:
        yield self
        for _edge, child in self.children:
            yield from child.nodes()

    def claims(self) -> Iterator[Claim]:
        for node in self.nodes():
            if isinstance(node.step, Judged):
                yield from node.step.claims


@dataclass(frozen=True)
class Tree:
    name: str
    path: str
    line: int
    root: Node

    def judged(self) -> Iterator[str]:
        for claim in self.root.claims():
            yield from claim.judged()


@dataclass(frozen=True)
class InvariantFile:
    stem: str
    path: str
    trees: tuple[Tree, ...]


@dataclass(frozen=True)
class Flow:
    name: FlowName
    root: Node


@dataclass(frozen=True)
class ContractTrees:
    flows: tuple[Flow, ...]
    invariants: tuple[InvariantFile, ...]
    operations: tuple[Tree, ...]
    review_operations: tuple[Tree, ...]

    def trees(self) -> Iterator[Tree]:
        for invariant in self.invariants:
            yield from invariant.trees
        yield from self.operations
        yield from self.review_operations

    def judged(self) -> Iterator[str]:
        for tree in self.trees():
            yield from tree.judged()


def _relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _is_rule(function: ast.FunctionDef) -> bool:
    return isinstance(function.returns, ast.Name) and function.returns.id == "bool"


def _is_premise(node: ast.Return) -> bool:
    return isinstance(node.value, ast.Constant) and node.value.value is True


def _parents(function: ast.FunctionDef) -> dict[ast.AST, tuple[ast.AST, str]]:
    found: dict[ast.AST, tuple[ast.AST, str]] = {}
    for node in ast.walk(function):
        for name in ("body", "orelse"):
            children = getattr(node, name, None)
            if isinstance(children, list):
                found |= dict.fromkeys(children, (node, name))
    return found


def _guard(node: ast.Return, parents: dict[ast.AST, tuple[ast.AST, str]]) -> str:
    guards: list[str] = []
    at: ast.AST = node
    while at in parents:
        parent, branch = parents[at]
        if isinstance(parent, ast.If):
            test = ast.unparse(parent.test)
            guards.append(test if branch == "body" else f"not ({test})")
        at = parent
    return " and ".join(reversed(guards)) or "otherwise"


class _Source:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.relative = _relative(path)
        self.module = ast.parse(path.read_text(encoding="utf-8"))
        self.functions = {node.name: node for node in self.module.body if isinstance(node, ast.FunctionDef)}
        self.rules = {name: function for name, function in self.functions.items() if _is_rule(function)}

    def claim(self, rule: str) -> Claim:
        function = self.rules[rule]
        name = f"{self.path.stem}.{rule}"
        returns = sorted(
            (node for node in ast.walk(function) if isinstance(node, ast.Return) and not _is_premise(node)),
            key=lambda node: node.lineno,
        )
        parents = _parents(function)
        cases = (
            tuple(
                Case(
                    claim=f"{name}#{number}",
                    number=number,
                    guard=_guard(node, parents),
                    requires=ast.unparse(node.value) if node.value is not None else "",
                    line=node.lineno,
                )
                for number, node in enumerate(returns, start=1)
            )
            if len(returns) > 1
            else ()
        )
        called = [
            node.func.id
            for node in ast.walk(function)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in self.rules
        ]
        parts = tuple(self.claim(part) for part in dict.fromkeys(called) if part != rule)
        return Claim(name=name, path=self.relative, line=function.lineno, cases=cases, parts=parts)

    def claims_in(self, statement: ast.Assert) -> list[Claim]:
        return [
            self.claim(node.func.id)
            for node in ast.walk(statement.test)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in self.rules
        ]

    def tree(self, function: str, name: str) -> Tree:
        entry = self.functions[function]
        root = Node(Start(name))
        _ContractWalk(self).walk(entry.body, root, "")
        return Tree(name=name, path=self.relative, line=entry.lineno, root=root)


class _ContractWalk:
    def __init__(self, source: _Source) -> None:
        self.source = source

    def walk(self, body: list[ast.stmt], at: Node, edge: Edge) -> tuple[Node, Edge] | None:
        pending: list[Claim] = []

        def attach(step: Step) -> Node:
            nonlocal at, edge
            node = Node(step)
            at.children.append((edge, node))
            return node

        def flush() -> None:
            nonlocal at, edge, pending
            if pending:
                at, edge, pending = attach(Judged(tuple(pending))), "", []

        for statement in body:
            if isinstance(statement, ast.Assert):
                pending += self.source.claims_in(statement)
            elif isinstance(statement, ast.If):
                flush()
                branch = attach(Branch(ast.unparse(statement.test)))
                through = self.walk(statement.body, branch, "yes")
                if statement.orelse:
                    self.walk(statement.orelse, branch, "no")
                at, edge = branch, ("no" if through is None else "either way")
            elif isinstance(statement, ast.For):
                flush()
                loop = attach(Loop(ast.unparse(statement.target), ast.unparse(statement.iter)))
                self.walk(statement.body, loop, "each")
                at, edge = loop, "after the loop"
            elif isinstance(statement, ast.Return):
                flush()
                return None
        flush()
        return at, edge


def _imported(module: ast.Module) -> dict[str, str]:
    return {
        alias.asname or alias.name: node.module
        for node in module.body
        if isinstance(node, ast.ImportFrom) and node.module is not None
        for alias in node.names
    }


def _assigned(node: ast.stmt, name: Table) -> ast.expr | None:
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == name:
        return node.value
    if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
        return node.value
    return None


def _table(module: ast.Module, name: Table) -> list[str]:
    for node in module.body:
        value = _assigned(node, name)
        if isinstance(value, ast.Dict):
            return [ast.unparse(item.value).split(".")[0] for item in value.values if isinstance(item, ast.Attribute)]
    raise ValueError(f"{_relative(DISPATCH)} declares no {name}")


def _judged_by(statement: ast.stmt) -> Call | Dispatch | None:
    if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
        return None
    call = statement.value
    if isinstance(call.func, ast.Name) and call.func.id.startswith("check_"):
        return Call(call.func.id, ", ".join(ast.unparse(argument) for argument in call.args))
    if isinstance(call.func, ast.Subscript):
        match ast.unparse(call.func.value):
            case "OPERATION_CONTRACTS":
                return Dispatch("OPERATION_CONTRACTS")
            case "REVIEW_OPERATION_CONTRACTS":
                return Dispatch("REVIEW_OPERATION_CONTRACTS")
    return None


class _JudgeWalk:
    def walk(self, body: list[ast.stmt], at: Node, edge: Edge = "") -> tuple[Node, Edge]:
        for statement in body:
            if isinstance(statement, ast.For):
                node = Node(Loop(ast.unparse(statement.target), ast.unparse(statement.iter)))
                at.children.append((edge, node))
                self.walk(statement.body, node, "each")
                at, edge = node, "after the loop"
            elif isinstance(statement, ast.If):
                node = Node(Branch(ast.unparse(statement.test)))
                at.children.append((edge, node))
                self.walk(statement.body, node, "yes")
                at, edge = node, "either way"
            elif (step := _judged_by(statement)) is not None:
                node = Node(step)
                at.children.append((edge, node))
                at, edge = node, ""
        return at, edge


def _checks(function: ast.FunctionDef) -> ast.FunctionDef:
    for node in ast.walk(function):
        if isinstance(node, ast.FunctionDef) and node.name == "checks":
            return node
    raise ValueError(f"{function.name} in {_relative(JUDGE)} judges nothing")


def read() -> ContractTrees:
    judge = ast.parse(JUDGE.read_text(encoding="utf-8"))
    functions = {node.name: node for node in judge.body if isinstance(node, ast.FunctionDef)}
    flows = []
    for name in FLOWS:
        root = Node(Start(name))
        _JudgeWalk().walk(_checks(functions[name]).body, root)
        flows.append(Flow(name, root))
    imported = _imported(judge)
    entries: dict[str, list[str]] = {}
    for flow in flows:
        for node in flow.root.nodes():
            if isinstance(node.step, Call):
                listed = entries.setdefault(imported[node.step.function], [])
                if node.step.function not in listed:
                    listed.append(node.step.function)
    invariants = []
    for stem, called in entries.items():
        source = _Source(CONTRACTS_DIR / f"{stem}.py")
        invariants.append(InvariantFile(stem, source.relative, tuple(source.tree(f, f) for f in called)))
    dispatch = ast.parse(DISPATCH.read_text(encoding="utf-8"))

    def operations(table: Table) -> tuple[Tree, ...]:
        modules = _table(dispatch, table)
        return tuple(_Source(CONTRACTS_DIR / "operations" / f"{module}.py").tree("check", module) for module in modules)

    return ContractTrees(
        flows=tuple(flows),
        invariants=tuple(invariants),
        operations=operations("OPERATION_CONTRACTS"),
        review_operations=operations("REVIEW_OPERATION_CONTRACTS"),
    )
