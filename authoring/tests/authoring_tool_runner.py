from __future__ import annotations

import subprocess
from collections.abc import Sequence

from repo2ree_protocol.tools import ToolRun


def run_subprocess(argv: Sequence[str], *, stdin: bytes | None = None, timeout: float | None = None) -> ToolRun:
    try:
        done = subprocess.run(list(argv), input=stdin, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return ToolRun(None)
    return ToolRun(done.returncode, done.stdout, done.stderr)


def no_tools(argv: Sequence[str], *, stdin: bytes | None = None, timeout: float | None = None) -> ToolRun:
    raise AssertionError(f"a contract-only lint started {argv[0]}")
