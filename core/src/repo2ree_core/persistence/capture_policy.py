from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from repo2ree_core.persistence.files import write_atomic
from repo2ree_core.persistence.layout import ReeLayout, ReviewLayout
from repo2ree_ree import layout as tree
from repo2ree_ree.model import Ree


class CaptureEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    path: str
    storage: Literal["git", "lfs"] = "git"

    @field_validator("path")
    @classmethod
    def safe_path(cls, value: str) -> str:
        if "\\" in value or any(part in {"", ".", "..", ".git"} for part in value.split("/")):
            raise ValueError("Capture path must be a safe canonical relative path")
        return value


class CapturePlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    entries: tuple[CaptureEntry, ...]

    @model_validator(mode="after")
    def ordered_paths(self) -> CapturePlan:
        paths = [entry.path for entry in self.entries]
        if paths != sorted(set(paths)):
            raise ValueError("Capture entries must be unique and sorted")
        return self


def capture_plan(layout: ReeLayout, lfs: frozenset[str]) -> CapturePlan:
    paths: set[Path] = set()
    fixed = [*layout.history_files, layout.sbom, layout.reproducibility_report, layout.root_manifest]
    controls = (tree.GIT_ATTRIBUTES, tree.GIT_IGNORE, tree.REPRODUCER_SCRIPT, tree.REPRODUCER_README)
    fixed.extend(layout.root / name for name in controls)
    for path in fixed:
        if path.exists() or path.is_symlink():
            paths.add(path)
    for kept in (layout.environment_sboms, layout.file_access_listings):
        if kept.is_dir():
            paths.update(path for path in kept.iterdir() if path.is_file())
    for root in layout.history_trees:
        if root.is_symlink():
            paths.add(root)
        elif root.exists():
            for directory, _dirs, files in root.walk(on_error=lambda error: _raise(error)):
                paths.update(directory / name for name in files)
    if isinstance(layout, ReviewLayout) and layout.runs.exists():
        paths.update(layout.runs.glob("*.receipt.json"))
    paths.update(layout.root / path for path in lfs)
    entries = []
    for path in sorted(paths):
        relative = path.relative_to(layout.root).as_posix()
        if ".git" in path.relative_to(layout.root).parts or any(
            parent.is_symlink() for parent in path.parents if parent != layout.root and layout.root in parent.parents
        ):
            raise ValueError(f"Unsafe capture path: {relative}")
        entries.append(CaptureEntry(path=relative, storage="lfs" if relative in lfs else "git"))
    return CapturePlan(entries=tuple(entries))


def _raise(error: OSError) -> None:
    raise error


def write_capture_controls(layout: ReeLayout, ree: Ree) -> None:
    paths = ree.subject.capture.lfs_paths
    attributes = "".join(f"{json.dumps('/' + str(path))} filter=lfs diff=lfs merge=lfs -text\n" for path in paths)
    write_atomic(layout.root / tree.GIT_ATTRIBUTES, attributes.encode())
    ignored = (
        "/upstream/\n/workspace/\n/results/\n/artifacts/*\n/snapshot.tar.gz\n/upload-staging/\n/reviews/\n/runs/\n"
    )
    kept = (layout.sbom, layout.environment_sboms, layout.file_access_listings, layout.reproducibility_report)
    for path in (*kept, layout.root_manifest):
        ignored += f"!/{path.relative_to(layout.root).as_posix()}\n"
    write_atomic(layout.root / tree.GIT_IGNORE, ignored.encode())
