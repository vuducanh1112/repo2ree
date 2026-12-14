from __future__ import annotations

import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

TOOLS_BIN_VARIABLE = "REPO2REE_TOOLS_BIN"
TOOLS_CA_BUNDLE_VARIABLE = "REPO2REE_TOOLS_CA_BUNDLE"
CA_BUNDLE_VARIABLES = ("SSL_CERT_FILE", "CURL_CA_BUNDLE", "GIT_SSL_CAINFO")

_started_with: dict[str, str] | None = None


def take_up_tools() -> None:
    global _started_with
    _started_with = dict(os.environ)
    if tools_bin := os.environ.get(TOOLS_BIN_VARIABLE):
        os.environ["PATH"] = f"{tools_bin}{os.pathsep}{os.environ.get('PATH', '')}"
    if ca_bundle := os.environ.get(TOOLS_CA_BUNDLE_VARIABLE):
        for variable in CA_BUNDLE_VARIABLES:
            os.environ.setdefault(variable, ca_bundle)


def started_environment() -> dict[str, str]:
    return dict(_started_with if _started_with is not None else os.environ)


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
