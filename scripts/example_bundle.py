#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from repo2ree_assurance_checker.check import check as judge
from repo2ree_assurance_checker.files import load_spec
from repo2ree_assurance_checker.sources import read_git_history

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "test-artifacts" / "e2e"
STAGED = ROOT / "test-artifacts" / "example-bundle" / "ree-hello-world.zip"
EXAMPLE = ROOT / "examples" / "rees" / "ree-hello-world.zip"
TEST = "test-showcase-cases--test-showcase-python-docker-example"
NAME = "ree-hello-world"
CONTRACTS = ROOT / "assurance" / "contracts" / "judge.py"


def authored(runs: Path = RUNS) -> Path:
    found = sorted(
        runs.glob(f"showcase-cli-*/tests/{TEST}*/artifacts/archives/sealed-*.zip"),
        key=lambda path: path.stat().st_mtime,
    )
    if not found:
        raise SystemExit(f"no command-line showcase run under {runs} sealed the Python Docker REE")
    return found[-1]


def named(bundle: Path) -> str | None:
    with zipfile.ZipFile(bundle) as archive:
        document = json.loads(archive.read("ree/ree.json"))
    name = document.get("subject", {}).get("definition", {}).get("name")
    return name if isinstance(name, str) else None


def stage(runs: Path = RUNS, staged: Path = STAGED) -> Path:
    bundle = authored(runs)
    if (name := named(bundle)) != NAME:
        raise SystemExit(f"{bundle} is the REE {name!r}, not {NAME!r}")
    staged.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(bundle, staged)
    print(f">> staged {bundle.relative_to(runs)} as {staged}")
    return staged


def check(bundle: Path) -> list[str]:
    spec = load_spec()
    with tempfile.TemporaryDirectory(prefix="repo2ree-example-") as directory:
        with zipfile.ZipFile(bundle) as archive:
            archive.extractall(directory)
        root = Path(directory) / "ree"
        result = judge(spec, read_git_history(root, NAME, ree=NAME))
        judged = subprocess.run(
            [sys.executable, str(CONTRACTS), str(root), "-o", directory], capture_output=True, text=True, check=False
        )
        contracts = (
            json.loads((Path(directory) / "contracts.json").read_text()) if judged.returncode in (0, 1, 2) else {}
        )
    problems = [
        f"{rule.rule} {rule.verdict}: "
        + "; ".join(f"{finding.subject} {finding.reason}" for finding in rule.findings[:3])
        for rule in result.rules
        if rule.verdict in {"violated", "inconclusive"}
    ]
    if not contracts:
        return [*problems, f"the contracts judged nothing: {judged.stderr.strip()}"]
    problems += [
        f"{rule['rule']} {rule['verdict']}: "
        + "; ".join(f"{finding['subject']} {finding['reason']}" for finding in rule["findings"][:3])
        for rule in contracts["rules"]
    ]
    if not contracts["histories"]:
        problems.append("the contracts judged nothing: the bundle holds no REE history")
    return problems


def adopt(staged: Path = STAGED, example: Path = EXAMPLE) -> None:
    if not staged.is_file():
        raise SystemExit(f"nothing is staged at {staged}: run `just author-example-bundle` first")
    if problems := check(staged):
        raise SystemExit(
            "the staged bundle breaks the specification; the example is unchanged:\n" + "\n".join(problems)
        )
    shutil.copyfile(staged, example)
    print(f">> {example} is the bundle the showcase sealed")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("stage", "adopt"))
    args = parser.parse_args(argv)
    if args.command == "stage":
        stage()
    else:
        adopt()
    return 0


if __name__ == "__main__":
    sys.exit(main())
