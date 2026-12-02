from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

Runner = Callable[..., "subprocess.CompletedProcess[str] | None"]


def read_text(path: str | Path) -> str:
    return Path(path).read_text(encoding="utf-8").strip()


def read_optional_text(path: str | Path) -> str:
    try:
        return read_text(path)
    except (OSError, UnicodeDecodeError):
        return ""


def read_optional_int(path: str | Path) -> int | None:
    value = read_optional_text(path)
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def link_name(path: Path) -> str | None:
    try:
        return path.resolve(strict=True).name or None
    except OSError:
        return None


def present(value: str | None) -> str | None:
    stripped = (value or "").strip()
    return stripped or None


def run_command(*args: str, timeout: int = 10) -> subprocess.CompletedProcess[str] | None:
    if not shutil.which(args[0]):
        return None
    try:
        return subprocess.run(
            list(args),
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def first_line(text: str) -> str:
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def _usable_cpus() -> int:
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count() or 1


@dataclass(frozen=True)
class Machine:
    proc: Path = Path("/proc")
    sys: Path = Path("/sys")
    root: Path = Path("/")
    run: Runner = run_command
    environ: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))
    usable_cpus: Callable[[], int] = _usable_cpus
    statvfs: Callable[[Path], os.statvfs_result] = os.statvfs
    hostname: Callable[[], str] = field(default=lambda: os.uname().nodename)
    kernel: Callable[[], str] = field(default=lambda: os.uname().release)
    architecture: Callable[[], str] = field(default=lambda: os.uname().machine)
