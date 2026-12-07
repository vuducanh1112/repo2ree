from __future__ import annotations

import re
from collections import Counter, defaultdict

from repo2ree_repoview.graphviz import inline_svg
from repo2ree_repoview.graphviz import quote as q
from repo2ree_repoview.overview.exports import Spec
from repo2ree_repoview.overview.html import esc
from repo2ree_repoview.overview.showcase_ree import Decision, Node, StrategyOutcome

TAKEN = 'color="#0f766e", fontcolor="#0f766e", penwidth=1.5'
NEVER = 'style=dashed, color="#dc2626"'
DISALLOWED = 'color="#7c3aed", fontcolor="#7c3aed", penwidth=1.5'
UNWALKED = 'color="#cbd5e1", fontcolor="#94a3b8"'
LEAF_TONE: dict[StrategyOutcome, str] = {
    "complete": "#15803d",
    "candidate": "#0f766e",
    "blocked": "#dc2626",
    "not_applicable": "#64748b",
}
SHAPE = {"check": "box", "fork": "invtrapezium", "strategy_leaf": "box", "resolve": "trapezium", "result": "box"}


def dot_svg(source: str) -> str:
    return re.sub(r'font-family="[^"]*"', 'font-family="system-ui,sans-serif"', inline_svg(source))


def machine_svg(
    spec: Spec, name: str, edges: Counter[str] | None = None, unreached: dict[str, str] | None = None
) -> str:
    entity = spec.entities[name]
    why = {(t.source, target): t.why for t in entity.transitions for target in t.targets if t.why}
    lines = [
        "digraph machine {",
        '  rankdir=LR; bgcolor="transparent"; pad=0.2;',
        '  node [shape=box, style="rounded,filled", fillcolor="#eef2f7", color="#64748b", fontsize=10];',
        '  edge [fontsize=9, color="#64748b", fontcolor="#334155"];',
        '  "(none)" [shape=point, width=0.12, color="#334155"];',
    ]
    for state in entity.states:
        terminal = state in entity.terminal
        lines.append(f'  {q(state)} [peripheries={2 if terminal else 1}, tooltip="{esc(entity.states[state])}"];')
    pairs = [("(none)", state) for state in entity.initial] + [
        (source, target) for source, targets in entity.edges.items() for target in sorted(targets)
    ]
    for source, target in pairs:
        key = f"{name} {source} -> {target}"
        if edges is None:
            tip = f', tooltip="{esc(why[(source, target)])}"' if (source, target) in why else ""
            lines.append(f'  {q(source)} -> {q(target)} [color="#475569"{tip}];')
            continue
        count = edges.get(key, 0)
        if count:
            style = f'label="{count}", color="#0f766e", fontcolor="#0f766e", penwidth=1.6'
        elif unreached and key in unreached:
            style = (
                f'label="excused", style=dashed, color="#b45309", fontcolor="#b45309", tooltip="{esc(unreached[key])}"'
            )
        else:
            style = 'label="0", style=dashed, color="#dc2626", fontcolor="#dc2626"'
        lines.append(f"  {q(source)} -> {q(target)} [{style}];")
    lines.append("}")
    return dot_svg("\n".join(lines))


def system_svg(spec: Spec) -> str:
    lines = [
        "digraph system {",
        '  rankdir=LR; compound=true; bgcolor="transparent"; pad=0.2;',
        "  node [fontsize=10];",
        '  edge [fontsize=9, color="#64748b"];',
    ]
    processes: dict[str, list[str]] = defaultdict(list)
    for name, component in spec.components.items():
        processes[component.process].append(name)
    for process, members in processes.items():
        lines.append(
            f"  subgraph {q(f'cluster_p_{process}')} {{ label={q(f'{process} process')}; "
            'style="rounded"; color="#94a3b8";'
        )
        for member in members:
            lines.append(
                f"    subgraph {q(f'cluster_c_{member}')} {{ label={q(member)}; "
                'style="rounded,filled"; fillcolor="#f1f5f9"; color="#cbd5e1";'
            )
            owned = [e.name for e in spec.entities.values() if e.owner == member]
            entity_style = 'shape=ellipse, style=filled, fillcolor="#dbeafe", color="#3b82f6"'
            lines.extend(f"      {q(entity)} [{entity_style}];" for entity in owned)
            if not owned:
                lines.append(f"      {q(f'anchor_{member}')} [shape=point, style=invis];")
            lines.append("    }")
        lines.append("  }")
    for boundary in spec.boundaries.values():
        node = q(f"b_{boundary.name}")
        lines.append(
            f'  {node} [label={q(boundary.name)}, shape=hexagon, style=filled, fillcolor="#fef3c7", color="#d97706"];'
        )
        sender = next(
            (e.name for e in spec.entities.values() if e.owner == boundary.sender), f"anchor_{boundary.sender}"
        )
        receiver = next(
            (e.name for e in spec.entities.values() if e.owner == boundary.receiver), f"anchor_{boundary.receiver}"
        )
        lines.append(f"  {q(sender)} -> {node} [ltail={q(f'cluster_c_{boundary.sender}')}];")
        lines.append(f"  {node} -> {q(receiver)} [lhead={q(f'cluster_c_{boundary.receiver}')}];")
    lines.append("}")
    return dot_svg("\n".join(lines))


def _node_label(node: Node) -> str:
    match node.kind:
        case "strategy_leaf":
            return f"{node.id}\n{node.outcome}" + (f"\n{node.rule}" if node.rule else "")
        case "result":
            return f"{node.id}\n{node.status}"
        case _:
            return node.id


def decision_svg(decision: Decision) -> str:
    steps = {step.node_id: step for step in decision.trace.steps}
    walked = {(edge.source, edge.branch, edge.target) for edge in decision.trace.edges}
    lines = [
        "digraph decision {",
        '  rankdir=TB; bgcolor="transparent"; pad=0.1; nodesep=0.25; ranksep=0.35;',
        '  node [style="rounded,filled", fontsize=10, height=0.3];',
        "  edge [fontsize=9, arrowsize=0.6];",
    ]
    for node in decision.dag.nodes:
        step = steps.get(node.id)
        peripheries = 2 if node.kind == "result" else 1
        style = "filled" if node.kind == "strategy_leaf" else "rounded,filled"
        if step is None:
            look = f'fillcolor="#f8fafc", {UNWALKED}'
        else:
            tone = LEAF_TONE[node.outcome] if node.kind == "strategy_leaf" else "#0f766e"
            width = 2.2 if node.id == decision.trace.result_node else 1.4
            look = f'fillcolor="#e6f4f1", color="{tone}", fontcolor="#0f172a", penwidth={width}'
        what = node.check if node.kind == "check" else node.kind
        tip = what + (f": {step.summary()}" if step and step.summary() else "")
        lines.append(
            f"  {q(node.id)} [label={q(_node_label(node))}, shape={SHAPE[node.kind]}, style={q(style)}, "
            f"peripheries={peripheries}, tooltip={q(tip)}, {look}];"
        )
    for node in decision.dag.nodes:
        for branch, target in node.edges():
            label = "" if branch == "join" else branch
            style = TAKEN if (node.id, branch, target) in walked else UNWALKED
            lines.append(f"  {q(node.id)} -> {q(target)} [label={q(label)}, {style}];")
    lines.append("}")
    return dot_svg("\n".join(lines))
