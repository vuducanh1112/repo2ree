from __future__ import annotations

import hashlib
from pathlib import Path
from typing import BinaryIO

from repo2ree_core.author_recipes.inference.experiment_environment_inputs import (
    ArtifactFile,
    ExperimentEnvironmentInputs,
)
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_ree.model import ReeDefinition
from repo2ree_ree.paths import resolve_within

_DIGEST_CHUNK = 1024 * 1024


class LayoutArtifactAccessor:
    def __init__(self, layout: ReeLayout, declared_environment: str | None = None) -> None:
        self._layout = layout
        self._declared_environment = declared_environment
        self._digests: dict[str, str | None] = {}

    def _resolve(self, rel_path: str) -> Path | None:
        if rel_path == self._declared_environment:
            kept = self._layout.kept_environment(rel_path)
            if kept.is_file():
                return kept
        for base in (self._layout.overlay, self._layout.upstream):
            candidate = resolve_within(base, rel_path)
            if candidate is not None and candidate.exists():
                return candidate
        return None

    def stat(self, rel_path: str) -> ArtifactFile:
        path = self._resolve(rel_path)
        if path is None or not path.exists():
            return ArtifactFile()
        if not path.is_file():
            return ArtifactFile(exists=True, is_file=False)
        return ArtifactFile(
            exists=True,
            is_file=True,
            size=path.stat().st_size,
            digest=self._digest(rel_path, path),
        )

    def read(self, rel_path: str, *, max_bytes: int) -> bytes | None:
        path = self._resolve(rel_path)
        if path is None or not path.is_file() or path.stat().st_size > max_bytes:
            return None
        try:
            return path.read_bytes()
        except OSError:
            return None

    def open(self, rel_path: str) -> BinaryIO | None:
        path = self._resolve(rel_path)
        if path is None or not path.is_file():
            return None
        try:
            return path.open("rb")
        except OSError:
            return None

    def _digest(self, rel_path: str, path: Path) -> str | None:
        if rel_path in self._digests:
            return self._digests[rel_path]
        hasher = hashlib.sha256()
        try:
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(_DIGEST_CHUNK), b""):
                    hasher.update(chunk)
        except OSError:
            self._digests[rel_path] = None
            return None
        digest = f"sha256:{hasher.hexdigest()}"
        self._digests[rel_path] = digest
        return digest


def _declared_experiment_environment_path(definition: ReeDefinition | None) -> str | None:
    build = definition.experiment_environment if definition else None
    return str(build.artifact_path) if build and build.artifact_path else None


def build_experiment_environment_inputs(
    layout: ReeLayout, definition: ReeDefinition | None
) -> ExperimentEnvironmentInputs:
    declared = _declared_experiment_environment_path(definition)
    return ExperimentEnvironmentInputs(
        declared_experiment_environment_path=declared,
        experiments=list(definition.experiments) if definition else [],
        accessor=LayoutArtifactAccessor(layout, declared),
    )
