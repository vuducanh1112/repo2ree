from __future__ import annotations

import json
from pathlib import Path

import pytest

from repo2ree_ree.reserved_paths import (
    RESERVED_EXPERIMENT_SCRIPT_DIR,
    experiment_run_script_path,
    experiment_slug,
    experiment_verify_script_path,
    is_overlay_path,
)

_FIXTURE = Path(__file__).resolve().parents[2] / "schemas/ree/fixtures/experiment-slugs.json"
_CASES = json.loads(_FIXTURE.read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("case", _CASES, ids=[repr(case["name"]) for case in _CASES])
def test_experiment_slug_matches_the_shared_fixture(case: dict[str, str]) -> None:
    assert experiment_slug(case["name"]) == case["slug"]


@pytest.mark.parametrize("case", _CASES, ids=[repr(case["name"]) for case in _CASES])
def test_reserved_script_paths_are_built_from_the_slug(case: dict[str, str]) -> None:
    slug = case["slug"]
    assert experiment_run_script_path(case["name"]) == f"{RESERVED_EXPERIMENT_SCRIPT_DIR}/{slug}.sh"
    assert experiment_verify_script_path(case["name"]) == f"{RESERVED_EXPERIMENT_SCRIPT_DIR}/{slug}.verify.sh"


@pytest.mark.parametrize(
    ("path", "allowed"),
    [
        (".ree/build_experiment_environment.sh", True),
        (".ree/experiments/train-model.sh", True),
        (".ree/experiments/train-model.verify.sh", True),
        (".ree/helper.sh", True),
        (".ree/Dockerfile", True),
        (".ree/experiments/notes.txt", True),
        (".ree/experiments/nested/train.sh", True),
        (".ree/experiments/.sh", False),
        (".ree/experiments/.verify.sh", False),
        (".ree/../project/main.py", False),
        ("ree-scripts/build_experiment_environment.sh", False),
        ("project/requirements-extra.txt", False),
    ],
)
def test_the_overlay_holds_only_files_under_ree(path: str, allowed: bool) -> None:
    assert is_overlay_path(path) is allowed


@pytest.mark.parametrize("case", _CASES, ids=[repr(case["name"]) for case in _CASES])
def test_every_experiments_scripts_belong_in_the_overlay(case: dict[str, str]) -> None:
    assert is_overlay_path(experiment_run_script_path(case["name"]))
    assert is_overlay_path(experiment_verify_script_path(case["name"]))
