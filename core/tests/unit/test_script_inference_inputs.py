from __future__ import annotations

from pathlib import Path

from ree_definitions import fixed_declarations, ree_definition
from scriptinfer_helpers import venv_archive

from repo2ree_core.author_recipes.inference.artifact_inspection import (
    VenvArchiveInspection,
    inspect_experiment_environment_artifact,
)
from repo2ree_core.operations.handlers.author._script_inference_inputs import build_experiment_environment_inputs
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_ree.model import ReeDefinition

DECLARED = "source/runtime-venv.tar.gz"
BUILT = venv_archive(top_dir="ree-venv-demo", command="/usr/bin/python3 -m venv /tmp/ree-venv-demo")


def declaring(path: str) -> ReeDefinition:
    declarations = fixed_declarations()
    environment = declarations["experiment_environment"].model_copy(update={"artifact_path": path})
    definition: ReeDefinition = ree_definition(experiment_environment=environment)
    return definition


def kept(layout: ReeLayout, content: bytes) -> None:
    target = layout.kept_environment(DECLARED)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)


def test_inference_reads_the_experiment_environment_the_build_kept(tmp_path: Path) -> None:
    layout = ReeLayout(root=tmp_path)
    kept(layout, BUILT)

    accessor = build_experiment_environment_inputs(layout, declaring(DECLARED)).accessor

    found = accessor.stat(DECLARED)
    assert (found.exists, found.is_file, found.size) == (True, True, len(BUILT))
    stream = accessor.open(DECLARED)
    assert stream is not None
    with stream:
        inspection = inspect_experiment_environment_artifact(stream)
    assert inspection == VenvArchiveInspection(restore_dir="/tmp/ree-venv-demo")  # noqa: S108


def test_the_kept_experiment_environment_stands_over_a_file_of_that_name_in_the_source(tmp_path: Path) -> None:
    layout = ReeLayout(root=tmp_path)
    stale = layout.upstream / DECLARED
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"an archive the source shipped")
    kept(layout, BUILT)

    accessor = build_experiment_environment_inputs(layout, declaring(DECLARED)).accessor

    assert accessor.read(DECLARED, max_bytes=1 << 20) == BUILT


def test_before_any_build_the_declared_path_is_read_from_the_source(tmp_path: Path) -> None:
    layout = ReeLayout(root=tmp_path)
    shipped = layout.upstream / DECLARED
    shipped.parent.mkdir(parents=True)
    shipped.write_bytes(BUILT)

    accessor = build_experiment_environment_inputs(layout, declaring(DECLARED)).accessor

    assert accessor.read(DECLARED, max_bytes=1 << 20) == BUILT
