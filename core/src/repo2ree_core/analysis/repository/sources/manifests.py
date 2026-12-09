from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

from repo2ree_ree.dependency import Dependency, DependencyInventory, normalize_package_name

from . import conda, npm, oci, pypi
from .base import SourceParser

_REGISTRY: tuple[SourceParser, ...] = (*pypi.PARSERS, *conda.PARSERS, *npm.PARSERS, *oci.PARSERS)

if len({parser.format_id for parser in _REGISTRY}) != len(_REGISTRY):
    raise AssertionError("registry format_ids must be unique")

_SKIPPED_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__"})


def scan_manifest_files(repo_path: Path) -> DependencyInventory:
    if not repo_path.is_dir():
        raise ValueError(f"repo_path must be an existing directory: {repo_path}")

    declared: list[Dependency] = []
    locked: list[Dependency] = []
    for file_path, relative in iter_workspace_files(repo_path):
        parser = next((p for p in _REGISTRY if p.matches(file_path.name.lower())), None)
        if parser is None:
            continue
        text = _read_text(file_path)
        if text is None:
            continue
        rows = parser.parse(text, relative)
        for row in rows:
            if parser.side == "declared" and (not row.direct or row.declared_in != relative):
                raise AssertionError(f"{parser.format_id}: declared rows must be direct and cite {relative!r}")
            if parser.side == "locked" and row.direct:
                raise AssertionError(f"{parser.format_id}: lock rows are closure facts and must be direct=False")
        (declared if parser.side == "declared" else locked).extend(rows)

    merged = merge_locked(locked_elsewhere(declared), locked)
    for dep in merged:
        if dep.name != normalize_package_name(dep.ecosystem, dep.name):
            raise AssertionError(f"dependency name not normalized: {dep.name!r}")
        if dep.ecosystem == "oci" and dep.locked_version is not None:
            raise AssertionError("oci deps lock via locked_hashes, never locked_version")
        if dep.declared_in is None and dep.locked_in is None:
            raise AssertionError("every dependency must cite a source file")

    return DependencyInventory(dependencies=merged)


def locked_elsewhere(declared: list[Dependency]) -> list[Dependency]:
    locks: dict[tuple[str, str], Dependency] = {}
    for dep in declared:
        if dep.locked_version is not None and dep.locked_hashes:
            locks.setdefault((dep.ecosystem, dep.name), dep)
    covered = []
    for dep in declared:
        lock = locks.get((dep.ecosystem, dep.name))
        if lock is not None and dep.locked_version is None:
            dep = dep.model_copy(
                update={
                    "locked_version": lock.locked_version,
                    "locked_hashes": lock.locked_hashes,
                    "locked_in": lock.locked_in,
                }
            )
        covered.append(dep)
    return covered


def merge_locked(declared: list[Dependency], locked: list[Dependency]) -> list[Dependency]:
    if any(lock.direct for lock in locked):
        raise AssertionError("lock rows are closure facts and must arrive with direct=False")

    by_identity: dict[tuple[str, str], list[Dependency]] = {}
    for lock in locked:
        by_identity.setdefault((lock.ecosystem, lock.name), []).append(lock)

    matched: set[tuple[str, str]] = set()
    merged: list[Dependency] = []
    for dep in declared:
        forks = by_identity.get((dep.ecosystem, dep.name))
        if forks:
            all_hashes = [h for fork in forks for h in fork.locked_hashes]
            dep = dep.model_copy(
                update={
                    "locked_version": forks[0].locked_version,
                    "locked_hashes": list(dict.fromkeys(all_hashes)),
                    "locked_in": forks[0].locked_in,
                }
            )
            matched.add((dep.ecosystem, dep.name))
        merged.append(dep)
    merged.extend(lock for lock in locked if (lock.ecosystem, lock.name) not in matched)

    if [(d.ecosystem, d.name) for d in merged[: len(declared)]] != [(d.ecosystem, d.name) for d in declared]:
        raise AssertionError("merge must preserve every declared row, in order")
    if {(d.ecosystem, d.name) for d in merged} != {(d.ecosystem, d.name) for d in [*declared, *locked]}:
        raise AssertionError("merge must neither invent nor drop identities")

    return merged


def iter_workspace_files(repo_path: Path) -> Iterator[tuple[Path, str]]:
    root = str(repo_path)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIPPED_DIRS)
        rel_dir = os.path.relpath(dirpath, root)
        prefix = "" if rel_dir == "." else rel_dir.replace(os.sep, "/") + "/"
        for name in sorted(filenames):
            yield Path(dirpath) / name, prefix + name


def _read_text(file_path: Path) -> str | None:
    try:
        return file_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
