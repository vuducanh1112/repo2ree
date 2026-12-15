from __future__ import annotations

import os
import platform
import shutil
from collections.abc import Collection, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Literal, get_args

from repo2ree_core.digests import digest_file
from repo2ree_protocol.tools import find_tool, tool_env_var
from repo2ree_ree.digest import Digest

InjectedTool = Literal["syft", "strace", "ree-file-access-recorder"]
Arch = Literal["x86_64", "aarch64"]
ARCHES: tuple[Arch, ...] = get_args(Arch)
TOOLS_DIR = ".workspace-tools"


@dataclass(frozen=True)
class Injected:
    tool: InjectedTool
    arch: Arch
    digest: Digest


@dataclass(frozen=True)
class InjectedTools:
    directory: Path
    injected: Mapping[tuple[InjectedTool, Arch], Injected] = field(default_factory=dict)

    def chosen(self, tool: InjectedTool, arch: str) -> Injected | None:
        return next((one for (name, at), one in self.injected.items() if name == tool and at == arch), None)

    def remove(self) -> None:
        shutil.rmtree(self.directory, ignore_errors=True)


def picked(tool: InjectedTool) -> str:
    return f"./{TOOLS_DIR}/$(uname -m)/{tool}"


def advertised(tool: InjectedTool, arch: Arch) -> str | None:
    if arch == platform.machine():
        return find_tool(tool)
    path = os.environ.get(tool_env_var(f"{tool}_{arch}"))
    return path if path and os.access(path, os.X_OK) else None


def inject_tools(workspace: Path, tools: Collection[InjectedTool]) -> InjectedTools:
    directory = workspace / TOOLS_DIR
    injected: dict[tuple[InjectedTool, Arch], Injected] = {}
    for tool in sorted(set(tools)):
        for arch in ARCHES:
            source = advertised(tool, arch)
            if source is None:
                continue
            target = directory / arch / tool
            with suppress(OSError):
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
                target.chmod(0o755)
                injected[tool, arch] = Injected(tool, arch, _digest(source, *_identity(source)))
    return InjectedTools(directory, injected)


def _identity(source: str) -> tuple[int, int]:
    seen = Path(source).stat()
    return seen.st_size, seen.st_mtime_ns


@cache
def _digest(source: str, _size: int, _mtime_ns: int) -> Digest:
    return digest_file(Path(source))
