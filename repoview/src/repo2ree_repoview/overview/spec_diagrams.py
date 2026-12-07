from __future__ import annotations

import argparse
from pathlib import Path

from repo2ree_repoview.overview.drawing import machine_svg, system_svg
from repo2ree_repoview.overview.exports import EXPORTS, ShowcaseRuns, Spec
from repo2ree_repoview.overview.figures import DIAGRAMS
from repo2ree_repoview.overview.receipt import (
    REPORTS,
    Evidence,
    Exercised,
    gate_runs,
    read_receipt,
    unreached,
)

SYSTEM = "spec/system.svg"


def machine_drawing(entity: str) -> str:
    return f"spec/machines/{entity}.svg"


def coverage_drawing(entity: str) -> str:
    return f"spec/coverage/{entity}.svg"


def showcase_coverage_drawing(entity: str) -> str:
    return f"spec/showcase-coverage/{entity}.svg"


def drawings(spec: Spec, evidence: Evidence, excused: dict[str, str], showcases: Evidence) -> dict[str, str]:
    edges = Exercised.over(evidence).edges
    showcase_edges = Exercised.over(showcases).edges
    drawn = {SYSTEM: system_svg(spec)}
    for name, entity in spec.entities.items():
        if entity.constrained:
            drawn[machine_drawing(name)] = machine_svg(spec, name)
            drawn[coverage_drawing(name)] = machine_svg(spec, name, edges, excused)
            drawn[showcase_coverage_drawing(name)] = machine_svg(spec, name, showcase_edges, {})
    return drawn


def main() -> int:
    parser = argparse.ArgumentParser(formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--spec", type=Path, default=EXPORTS / "spec.json", help="the specification as exported")
    parser.add_argument(
        "--showcases", type=Path, default=EXPORTS / "showcases.json", help="the showcase runs, as exported"
    )
    parser.add_argument("-o", "--output", type=Path, default=DIAGRAMS / "spec", help="where the drawings go")
    args = parser.parse_args()
    spec = Spec.model_validate_json(args.spec.read_text(encoding="utf-8"))
    evidence = Evidence(runs=tuple(REPORTS / run.name for run, _ in gate_runs(read_receipt())))
    showcases = ShowcaseRuns.model_validate_json(args.showcases.read_text(encoding="utf-8"))
    showcase_evidence = Evidence(runs=tuple(REPORTS / Path(run).name for run in showcases.runs()))
    drawn = drawings(spec, evidence, unreached(), showcase_evidence)
    for stale in args.output.rglob("*.svg") if args.output.is_dir() else ():
        stale.unlink()
    for relative, svg in drawn.items():
        path = args.output / Path(relative).relative_to("spec")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(svg, encoding="utf-8")
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
