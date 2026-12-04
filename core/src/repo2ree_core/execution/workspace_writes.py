from __future__ import annotations

import os
import stat
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from repo2ree_core.digests import digest_file
from repo2ree_ree.capture import WorkspaceChange, WorkspaceEntry, WorkspaceWrite, WorkspaceWrites
from repo2ree_ree.primitives import WorkspacePath

LISTED = 500
_LEFT_OUT = ".git"


@dataclass(frozen=True)
class _Entry:
    entry: WorkspaceEntry
    inode: int
    size: int
    mtime_ns: int
    ctime_ns: int


@dataclass(frozen=True)
class WorkspaceState:
    entries: dict[str, _Entry]
    unreadable: frozenset[str]


def workspace_state(workspace: Path, *, ree_records: Collection[str] = ()) -> WorkspaceState:
    entries: dict[str, _Entry] = {}
    unreadable: set[str] = set()
    pending = [""]
    while pending:
        relative = pending.pop()
        try:
            with os.scandir(workspace / relative) as listing:
                found = list(listing)
        except OSError:
            unreadable.add(relative)
            continue
        for item in found:
            path = f"{relative}/{item.name}" if relative else item.name
            if not relative and (item.name == _LEFT_OUT or item.name.startswith(tuple(ree_records))):
                continue
            try:
                seen = item.stat(follow_symlinks=False)
            except OSError:
                unreadable.add(path)
                continue
            if stat.S_ISDIR(seen.st_mode):
                pending.append(path)
            elif stat.S_ISREG(seen.st_mode) or stat.S_ISLNK(seen.st_mode):
                entries[path] = _Entry(
                    entry="file" if stat.S_ISREG(seen.st_mode) else "symlink",
                    inode=seen.st_ino,
                    size=seen.st_size,
                    mtime_ns=seen.st_mtime_ns,
                    ctime_ns=seen.st_ctime_ns,
                )
    return WorkspaceState(entries=entries, unreadable=frozenset(unreadable))


def workspace_writes(before: WorkspaceState, after: WorkspaceState, workspace: Path) -> WorkspaceWrites:
    changes: dict[str, WorkspaceChange] = {}
    for path, entry in after.entries.items():
        earlier = before.entries.get(path)
        if earlier is None:
            changes[path] = "created"
        elif earlier != entry:
            changes[path] = "modified"
    for path in before.entries.keys() - after.entries.keys():
        changes[path] = "deleted"
    unreadable = set(before.unreadable | after.unreadable)
    listed: list[WorkspaceWrite] = []
    for path in sorted(changes)[:LISTED]:
        change = changes[path]
        if change == "deleted":
            listed.append(WorkspaceWrite(path=WorkspacePath(path), change=change, entry=before.entries[path].entry))
            continue
        entry = after.entries[path]
        digest = None
        if entry.entry == "file":
            try:
                digest = digest_file(workspace / path)
            except OSError:
                unreadable.add(path)
        listed.append(
            WorkspaceWrite(path=WorkspacePath(path), change=change, entry=entry.entry, size=entry.size, digest=digest)
        )
    counted = list(changes.values())
    return WorkspaceWrites(
        created=counted.count("created"),
        modified=counted.count("modified"),
        deleted=counted.count("deleted"),
        written_bytes=sum(after.entries[path].size for path, change in changes.items() if change != "deleted"),
        listed=tuple(listed),
        unreadable=tuple(WorkspacePath(path) for path in sorted(unreadable) if path),
    )


def described(writes: WorkspaceWrites) -> str:
    if writes.total == 0:
        told = "the script changed no file in the workspace"
    else:
        told = (
            f"the script created {writes.created}, modified {writes.modified} and deleted {writes.deleted} "
            f"files in the workspace ({_size(writes.written_bytes)} written)"
        )
    if writes.total > len(writes.listed):
        told += f"; the first {len(writes.listed)} by path are listed"
    if writes.unreadable:
        told += f"; {len(writes.unreadable)} paths could not be read"
    return told


def _size(count: int) -> str:
    amount = float(count)
    for unit in ("B", "KB", "MB", "GB"):
        if amount < 1000 or unit == "GB":
            return f"{amount:.0f} {unit}" if unit == "B" else f"{amount:.1f} {unit}"
        amount /= 1000
    return f"{amount:.1f} GB"
