from __future__ import annotations

import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol


def tool_env_var(name: str) -> str:
    return f"REPO2REE_TOOL_{name.upper().replace('-', '_')}"


def resolve_tool(name: str) -> str:
    return os.environ.get(tool_env_var(name)) or name


def find_tool(name: str) -> str | None:
    advertised = os.environ.get(tool_env_var(name))
    if advertised:
        return advertised if os.access(advertised, os.X_OK) else None
    return shutil.which(name)


@dataclass(frozen=True)
class ToolRun:
    returncode: int | None
    stdout: bytes = b""
    stderr: bytes = b""

    @property
    def out(self) -> str:
        return self.stdout.decode(errors="replace")

    @property
    def err(self) -> str:
        return self.stderr.decode(errors="replace")


class ToolRunner(Protocol):
    def __call__(self, argv: Sequence[str], *, stdin: bytes | None = None, timeout: float | None = None) -> ToolRun: ...
