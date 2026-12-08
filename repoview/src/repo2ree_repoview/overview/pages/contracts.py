from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from pydantic import Field

from repo2ree_repoview.documents import Document
from repo2ree_repoview.graphviz import inline_svg
from repo2ree_repoview.overview.contract_trees import (
    FAILED,
    Branch,
    Call,
    Claim,
    ContractTrees,
    Dispatch,
    Flow,
    FlowName,
    Judged,
    Loop,
    Node,
    Start,
    Tree,
)
from repo2ree_repoview.overview.exports import Claim as ClaimBehaviour
from repo2ree_repoview.overview.exports import Exercises
from repo2ree_repoview.overview.html import Page, esc, filter_box, section, table
from repo2ree_repoview.overview.pages.exercises import case_link
from repo2ree_repoview.overview.receipt import Evidence

CONTRACTS = "contracts"
type Tone = Literal["gate", "exercises", "none"]
FILL: dict[Tone, str] = {"gate": "#dcfce7", "exercises": "#fef9c3", "none": "#fee2e2"}
HEADER, NAMED = "#f1f5f9", "#f8fafc"
FLOW_CAPTIONS: dict[FlowName, str] = {
    "judge_history": "every commit of an REE or a review history",
    "judge_ree": "each commit an operation wrote on an REE",
    "judge_review": "each commit an operation wrote on a review",
}
SHOWN_CASES = 8
COLUMNS = ["Claim", "Case", "Judged in", "Source", "Gate tests", "Exercise cases"]


class _ContractsReport(Document):
    claims: dict[str, int] = Field(default_factory=dict)


@dataclass(frozen=True)
class Reach:
    gated: bool
    gate: Counter[str]
    exercises: dict[str, tuple[str, ...]]

    @classmethod
    def over(cls, evidence: Evidence, exercises: Exercises) -> Reach:
        gate: Counter[str] = Counter()
        for run in evidence.runs:
            for path in sorted(run.glob("tests/*/verification/contracts.json")):
                report = _ContractsReport.model_validate_json(path.read_bytes())
                gate.update(claim for claim, count in report.claims.items() if count)
        cases: dict[str, list[str]] = {}
        for case in exercises.cases:
            for behaviour in case.behaviours.behaviours:
                if isinstance(behaviour, ClaimBehaviour):
                    cases.setdefault(behaviour.claim, []).append(case.digest)
        return cls(bool(evidence.runs), gate, {claim: tuple(found) for claim, found in cases.items()})

    def tone(self, claim: str) -> Tone:
        if self.gate[claim]:
            return "gate"
        return "exercises" if self.exercises.get(claim) else "none"

    def gate_count(self, claim: str) -> str:
        return str(self.gate[claim]) if self.gated else "&#8211;"


def anchor(claim: str) -> str:
    return "claim-" + claim.replace("#", "-")


def tree_anchor(tree: Tree) -> str:
    return f"op-{tree.name}" if tree.path.startswith("assurance/contracts/operations/") else f"tree-{tree.name}"


def _text(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def _short(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _words(rule: str) -> str:
    return rule.replace("_", " ")


class _Drawing:
    def __init__(self, reach: Reach) -> None:
        self.reach = reach
        self.lines = [
            "digraph contract {",
            '  rankdir=LR; bgcolor="transparent"; pad=0.1; nodesep=0.15; ranksep=0.35;',
            '  node [fontname="Helvetica", fontsize=10, color="#64748b"];',
            '  edge [fontname="Helvetica", fontsize=9, color="#64748b", fontcolor="#334155"];',
        ]
        self.count = 0

    def node(self, attributes: str) -> str:
        self.count += 1
        self.lines.append(f"  n{self.count} [{attributes}];")
        return f"n{self.count}"

    def row(self, claim: str, text: str, tooltip: str) -> str:
        fill = FILL[self.reach.tone(claim)]
        cases = len(self.reach.exercises.get(claim, ()))
        link = f'HREF="#{anchor(claim)}" TITLE="{_text(tooltip)}"'
        return (
            f'<tr><td align="left" bgcolor="{fill}" {link}>{text}</td>'
            f'<td align="right" bgcolor="{fill}" {link}>{self.reach.gate_count(claim)}</td>'
            f'<td align="right" bgcolor="{fill}" {link}>{cases}</td></tr>'
        )

    def rows(self, claim: Claim, depth: int) -> Iterator[str]:
        indent = "&#160;&#160;&#160;&#8627; " * depth
        where = f"{claim.path}:{claim.line}"
        if not claim.cases:
            yield self.row(claim.name, indent + _text(_words(claim.rule)), where)
        else:
            yield (
                f'<tr><td align="left" bgcolor="{NAMED}">{indent}{_text(_words(claim.rule))}</td>'
                f'<td bgcolor="{NAMED}"></td><td bgcolor="{NAMED}"></td></tr>'
            )
            for case in claim.cases:
                shown = f"{_short(case.guard, 70)}  →  {_short(case.requires, 50)}"
                text = (
                    f'{indent}&#160;&#160;&#160;&#160;<font color="#64748b">#{case.number}</font> '
                    f'<font face="Courier" point-size="9">{_text(shown)}</font>'
                )
                tooltip = f"{claim.path}:{case.line}  {case.guard} → {case.requires}"
                yield self.row(case.claim, text, tooltip)
        for part in claim.parts:
            yield from self.rows(part, depth + 1)

    def judged(self, step: Judged) -> str:
        head = (
            f'<tr><td align="left" bgcolor="{HEADER}"><font color="#64748b" point-size="8">claim</font></td>'
            f'<td bgcolor="{HEADER}"><font color="#64748b" point-size="8">gate</font></td>'
            f'<td bgcolor="{HEADER}"><font color="#64748b" point-size="8">cases</font></td></tr>'
        )
        body = "".join(row for claim in step.claims for row in self.rows(claim, 0))
        table_ = f'<table border="0" cellborder="1" cellspacing="0" cellpadding="3">{head}{body}</table>'
        return self.node(f"shape=plain, label=<{table_}>")

    def step(self, step: object) -> str:
        match step:
            case Start(title=title):
                return self.node(f'shape=box, style="rounded,filled", fillcolor="#e2e8f0", label="{_text(title)}"')
            case Judged():
                return self.judged(step)
            case Branch(condition=condition):
                shown = "the attempt failed?" if condition == FAILED else _short(condition, 60)
                return self.node(
                    f'shape=diamond, style=filled, fillcolor="#e0f2fe", label="{_text(shown)}", '
                    f'tooltip="{_text(condition)}"'
                )
            case Loop(target=target, over=over):
                shown = _short(f"for each {target} in {over}", 70)
                return self.node(f'shape=box, style="rounded,filled", fillcolor="#fef3c7", label="{_text(shown)}"')
            case Call(function=function, arguments=arguments):
                return self.node(
                    f'shape=box, style=filled, fillcolor="#ecfdf5", href="#tree-{function}", '
                    f'label=<<b>{_text(function)}</b><br/><font point-size="8" color="#475569">'
                    f"({_text(_short(arguments, 60))})</font>>"
                )
            case Dispatch(table=table_name):
                target = "operations" if table_name == "OPERATION_CONTRACTS" else "review-operations"
                return self.node(
                    f'shape=box, style="filled,bold", fillcolor="#ecfdf5", href="#{target}", '
                    f'label=<<b>the contract of its operation</b><br/><font point-size="8" color="#475569">'
                    f"{table_name}[operation]</font>>"
                )
        raise TypeError(step)

    def tree(self, node: Node) -> str:
        name = self.step(node.step)
        for edge, child in node.children:
            drawn = self.tree(child)
            dashed = ', style=dashed, color="#94a3b8"' if edge in ("either way", "after the loop") else ""
            self.lines.append(f'  {name} -> {drawn} [label="{edge}"{dashed}];')
        return name

    def svg(self) -> str:
        self.lines.append("}")
        return inline_svg("\n".join(self.lines))


def drawn_tree(tree: Tree, reach: Reach) -> str:
    drawing = _Drawing(reach)
    drawing.tree(tree.root)
    return drawing.svg()


def drawn_pipeline(flows: tuple[Flow, ...], reach: Reach) -> str:
    drawing = _Drawing(reach)
    drawing.lines[1] = '  rankdir=LR; bgcolor="transparent"; pad=0.1; nodesep=0.2; ranksep=0.3;'
    for index, flow in reversed(list(enumerate(flows))):
        drawing.lines.append(
            f'  subgraph cluster_{index} {{ label="{flow.name}: {FLOW_CAPTIONS[flow.name]}"; '
            'fontname="Helvetica"; fontsize=11; style=rounded; color="#cbd5e1";'
        )
        start = drawing.node('shape=circle, label="", width=0.15, style=filled, fillcolor="#475569"')
        for edge, child in flow.root.children:
            drawing.lines.append(f'  {start} -> {drawing.tree(child)} [label="{edge}"];')
        drawing.lines.append("  }")
    return drawing.svg()


def _distinct(tree: Tree) -> list[str]:
    return list(dict.fromkeys(tree.judged()))


def _badge(claims: list[str], reach: Reach) -> str:
    tones = Counter(reach.tone(claim) for claim in claims)
    parts = [f"{len(claims)} claims"]
    if reach.gated:
        parts.append(f"{tones['gate']} reached by the gate")
    if tones["exercises"]:
        parts.append(f"{tones['exercises']} only by exercises")
    if tones["none"]:
        parts.append(f'<span class="ex">{tones["none"]} unreached</span>')
    return " &middot; ".join(parts)


def _tree(tree: Tree, reach: Reach, title: str) -> str:
    source = f"{tree.path}:{tree.line}"
    summary = f"<code>{esc(title)}</code> {_badge(_distinct(tree), reach)} &middot; <code>{esc(source)}</code>"
    return (
        f'<details id="{esc(tree_anchor(tree))}"><summary>{summary}</summary>'
        f'<div class="diagram full contract-tree">{drawn_tree(tree, reach)}</div></details>'
    )


def _all_claims(trees: ContractTrees, reach: Reach) -> str:
    rows: dict[str, list[str]] = {}

    def add(claim: Claim, contract: str) -> None:
        cells = [(c.claim, f"{c.guard} → {c.requires}", c.line) for c in claim.cases] or [(claim.name, "", claim.line)]
        for name, case, line in cells:
            if name in rows:
                continue
            found = reach.exercises.get(name, ())
            shown = " ".join(case_link(digest) for digest in found[:SHOWN_CASES])
            if len(found) > SHOWN_CASES:
                shown += f' <span class="muted">+{len(found) - SHOWN_CASES}</span>'
            tone = {"gate": "ok", "exercises": "", "none": "ex"}[reach.tone(name)]
            rows[name] = [
                f'<code id="{esc(anchor(name))}" class="{tone}">{esc(name)}</code>',
                f"<code>{esc(case)}</code>" if case else "",
                f"<code>{esc(contract)}</code>",
                f"<code>{esc(claim.path)}:{line}</code>",
                reach.gate_count(name),
                shown or "&#8211;",
            ]
        for part in claim.parts:
            add(part, contract)

    for tree in trees.trees():
        for claim in tree.root.claims():
            add(claim, tree.name)
    return (
        "<h3 id='claims'>Every claim</h3>"
        '<p class="lede">Each claim and each of its cases once, where it is declared, with the gated tests and the '
        "exercise cases that reach it.</p>"
        + filter_box("claims-table", "filter claims")
        + table(COLUMNS, list(rows.values()), "claims-table")
    )


def page_contracts(trees: ContractTrees, reach: Reach) -> Page:
    declared = list(dict.fromkeys(trees.judged()))
    tones = Counter(reach.tone(claim) for claim in declared)
    gate = f"{tones['gate']} of {len(declared)}" if reach.gated else "no gate runs here"
    cards = (
        '<div class="cards">'
        f'<div class="card"><div class="k">Claims</div><div class="v">{len(declared)}</div>'
        f'<div class="muted">in {sum(1 for _ in trees.trees())} contracts</div></div>'
        f'<div class="card"><div class="k">Reached by the gate</div><div class="v">{gate}</div>'
        '<div class="muted">a gated test judged it</div></div>'
        f'<div class="card"><div class="k">Only by exercises</div><div class="v">{tones["exercises"]}</div>'
        '<div class="muted">an exercise case judged it, no gated test</div></div>'
        f'<div class="card"><div class="k">Unreached</div><div class="v">{tones["none"]}</div>'
        '<div class="muted">neither judged it</div></div>'
        "</div>"
    )
    legend = (
        '<p class="muted">Each tree is the contract\'s function drawn from its source: diamonds are the branches it '
        "takes, amber boxes its loops, and the rows the claims it judges there, in order. A solid <em>no</em> "
        "continues only when the branch was not taken, because the branch ends the check; a dashed <em>either "
        "way</em> or <em>after the loop</em> continues whichever way it went. A claim that returns from several "
        "places is judged case by case: its cases are numbered in source order, each with the condition that leads "
        "to it and what it then requires. The columns count the gated tests and the exercise cases that reached "
        f'the claim: <span class="swatch" style="background:{FILL["gate"]}">reached by the gate</span> '
        f'<span class="swatch" style="background:{FILL["exercises"]}">only by exercises</span> '
        f'<span class="swatch" style="background:{FILL["none"]}">unreached</span>. A row links to the claim in '
        '<a href="#claims">Every claim</a>.</p>'
    )
    pipeline = (
        "<h3 id='pipeline'>How the contracts are judged</h3>"
        '<p class="lede">What <code>assurance/contracts/judge.py</code> applies, in order, to each commit of the '
        "histories a test leaves; a box leads to its tree below.</p>"
        f'<div class="diagram svgwrap contract-tree">{drawn_pipeline(trees.flows, reach)}</div>'
    )
    invariants = "<h3 id='invariants'>Invariants</h3>" + "".join(
        f"<h4><code>{esc(invariant.path)}</code></h4>" + "".join(_tree(t, reach, t.name) for t in invariant.trees)
        for invariant in trees.invariants
    )
    operations = (
        "<h3 id='operations'>Operation contracts</h3>"
        '<p class="lede">Judged on the commit an operation of that name wrote on an REE, in the order '
        "<code>OPERATION_CONTRACTS</code> lists them.</p>" + "".join(_tree(t, reach, t.name) for t in trees.operations)
    )
    reviews = (
        "<h3 id='review-operations'>Review operation contracts</h3>"
        '<p class="lede">Judged on the commit an operation of that name wrote on a review.</p>'
        + "".join(_tree(t, reach, t.name) for t in trees.review_operations)
    )
    lede = (
        "What every operation must do, and what holds of every REE, review and history, as "
        "<code>assurance/contracts/</code> states it: each function that returns a <code>bool</code> is a claim, "
        "judged on the histories the gated tests and the exercise cases leave. The data the operations exchange is "
        'on the <a href="schemas.html">Schemas</a> page.'
    )
    body = cards + legend + pipeline + invariants + operations + reviews + _all_claims(trees, reach)
    teaser = f"{len(declared)} claims in {sum(1 for _ in trees.trees())} contracts; " + (
        f"{tones['gate']} reached by the gate, {tones['none']} unreached"
        if reach.gated
        else f"{len(declared) - tones['none']} reached by exercises"
    )
    return Page(CONTRACTS, "Contracts", teaser, section(CONTRACTS, "Contracts", lede, body))
