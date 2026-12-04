from __future__ import annotations

import shutil
from collections.abc import Sequence
from pathlib import Path

from repo2ree_core.digests import digest_output_paths
from repo2ree_protocol.frames import LogSink
from repo2ree_ree.digest import Digest


def keep_outputs(store: Path, workspace: Path, output_paths: Sequence[str], log: LogSink) -> Digest | None:
    if store.exists():
        shutil.rmtree(store)
    for relative in output_paths:
        source = workspace / relative
        if source.is_dir():
            shutil.copytree(source, store / relative, dirs_exist_ok=True)
        elif source.is_file():
            destination = store / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
        else:
            log("system", "warn", f"declared output not found, skipping capture: {relative}")
    return digest_output_paths(workspace, list(output_paths))


def lay_back_outputs(store: Path, workspace: Path, output_paths: Sequence[str]) -> Digest | None:
    for relative in output_paths:
        kept, target = store / relative, workspace / relative
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        elif target.exists() or target.is_symlink():
            target.unlink()
        if kept.is_dir():
            shutil.copytree(kept, target)
        elif kept.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(kept, target)
    return digest_output_paths(workspace, list(output_paths))
