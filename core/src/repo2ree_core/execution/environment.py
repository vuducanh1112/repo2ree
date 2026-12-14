from __future__ import annotations

import json
import os
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal
from uuid import uuid4

from repo2ree_core.execution.hardware import read_hardware
from repo2ree_core.execution.tools import InjectedTools, picked
from repo2ree_core.hardware.recorded import recording as recording_hardware
from repo2ree_ree.capture import NotCaptured
from repo2ree_ree.digest import Digest
from repo2ree_ree.environment import ObservedKernel
from repo2ree_ree.hardware import HardwareObservation

if TYPE_CHECKING:
    from repo2ree_core.execution.scripts import Observations

RECORD_PREFIX = ".workspace-environment-"
EnvironmentPlace = Literal["working", "experiment"]
ALWAYS_EXCLUDED = ("/dev", "/proc", "/run", "/sys", "/tmp", "/var/lib/containers", "/var/lib/docker")  # noqa: S108
LARGEST_KERNEL_RECORD = 64 * 1024
SCAN_BUDGET_VARIABLE: Final = "REPO2REE_SCAN_BUDGET_S"
DEFAULT_SCAN_BUDGET_S: Final = 120
OVER_BUDGET: Final = (
    f"the scan took longer than %ss, the time it has: give it more with {SCAN_BUDGET_VARIABLE}=<seconds> where ree runs"
)

PROBE = rf"""
r=$0; n=$1; b=$2; k=$3; shift 3
{{ uname -r; printf '\0'; cat /proc/version; printf '\0'; cat /proc/cmdline; }} > "$r.kernel" 2>/dev/null
a=$(uname -m); s={picked("syft")}
{{ printf '%s\n' "$a" > "$r.arch"; }} 2>/dev/null
if [ ! -x "$s" ]; then
  {{ printf 'syft is not available for %s where the script ran\n' "$a" > "$r.unavailable"; }} 2>/dev/null
else (
  nl='
'; o=$IFS; entered=
  if [ "$k" = 1 ]; then
    for d in "${{VIRTUAL_ENV-}}" "${{CONDA_PREFIX-}}"; do
      case $d in /*) [ -d "$d" ] && entered="$entered$d$nl";; esac
    done
    IFS=:
    for d in $PATH; do case $d in /?*/bin) [ -d "${{d%/bin}}" ] && entered="$entered${{d%/bin}}$nl";; esac; done
    IFS=$o
  fi
  on_way() {{ IFS=$nl; for y in $entered; do IFS=$o; case $y in "$1"|"$1"/*) return 0;; esac; done; IFS=$o; return 1; }}
  flags=; i=0
  for p do
    shift
    if [ "$i" -lt "$n" ]; then
      if ! on_way "$p"; then flags="$flags--exclude$nl.$p/**$nl"
      else
        IFS=$nl
        for e in $entered; do
          IFS=$o
          case $e in "$p"|"$p"/*) printf '%s\n' "$e" >> "$r.entered";; *) continue;; esac
          c=$p; rest=; case $e in "$p"/*) rest=${{e#"$p"/}};; esac
          while [ -n "$rest" ]; do
            for x in "$c"/* "$c"/.[!.]* "$c"/..?*; do
              [ -e "$x" ] || [ -L "$x" ] || continue
              on_way "$x" || flags="$flags--exclude$nl.$x$nl--exclude$nl.$x/**$nl"
            done
            c=$c/${{rest%%/*}}; case $rest in */*) rest=${{rest#*/}};; *) rest=;; esac
          done
        done
        IFS=$o
      fi
    fi
    i=$((i + 1))
  done
  set -f; IFS=$nl; set -- $flags; IFS=$o; set +f
  "$s" scan dir:/ -q "$@" -o "syft-json=$r.sbom" </dev/null >/dev/null 2>"$r.stderr" &
  w=$!; t=0
  while kill -0 "$w" 2>/dev/null; do
    if [ "$t" -ge "$b" ]; then
      kill "$w" 2>/dev/null; sleep 2
      if kill -0 "$w" 2>/dev/null; then kill -9 "$w" 2>/dev/null; fi
      wait "$w" 2>/dev/null; rm -f "$r.sbom"
      {{ printf '{OVER_BUDGET}\n' "$b" > "$r.unavailable"; }} 2>/dev/null
      exit 0
    fi
    sleep 1; t=$((t + 1))
    if [ $((t % 10)) -eq 0 ]; then printf 'observing the software where the script runs: %ss\n' "$t" >&2; fi
  done
  wait "$w" || {{
    {{ printf 'syft exited with %s\n' "$?" > "$r.unavailable"; }} 2>/dev/null; }}
) fi
shift "$n"
exec "$@"
"""

_UNWRITTEN = (
    "the record was not written: the workspace may not be writable where the script ran, or the launch did not "
    'hand over with exec "$@"'
)


@dataclass(frozen=True)
class SeenSoftware:
    document: Path
    tool_version: str
    tool_digest: Digest
    packages: int
    excluded: tuple[str, ...]
    entered: tuple[str, ...] = ()


@dataclass(frozen=True)
class SeenEnvironment:
    hardware: HardwareObservation | NotCaptured
    kernel: ObservedKernel | NotCaptured
    software: SeenSoftware | NotCaptured


@dataclass(frozen=True)
class EnvironmentRecord:
    path: Path

    def part(self, suffix: str) -> Path:
        return self.path.with_name(f"{self.path.name}.{suffix}")

    def remove(self, *, keep_sbom: bool = False) -> None:
        for suffix in (
            "kernel",
            "hardware",
            "arch",
            "entered",
            "unavailable",
            "stderr",
            *(() if keep_sbom else ("sbom",)),
        ):
            with suppress(OSError):
                self.part(suffix).unlink(missing_ok=True)


def new_record(workspace: Path) -> EnvironmentRecord:
    return EnvironmentRecord(workspace / f"{RECORD_PREFIX}{uuid4().hex}")


def excluded_from_scan(*kept_out: Path) -> tuple[str, ...]:
    return tuple(sorted({*ALWAYS_EXCLUDED, *(str(path.resolve()) for path in kept_out)}))


@dataclass(frozen=True)
class EnvironmentSeen:
    record: EnvironmentRecord
    excluded: tuple[str, ...]
    tools: InjectedTools
    place: EnvironmentPlace = "working"
    budget_s: int = DEFAULT_SCAN_BUDGET_S

    def wrap(self, command: list[str]) -> list[str]:
        hardware = recording_hardware(self.record.part("hardware"), command)
        entering = "1" if self.place == "experiment" else "0"
        probe = [self.record.path.name, str(len(self.excluded)), str(self.budget_s), entering, *self.excluded]
        return ["sh", "-c", PROBE, *probe, *hardware]

    def described(self) -> str | None:
        return None

    def observe(self, observations: Observations) -> Observations:
        seen = read_environment(self.record, self.excluded, self.tools)
        if self.place == "experiment":
            return replace(observations, experiment_environment=seen)
        return replace(observations, environment=seen)


def scan_budget() -> int:
    told = os.environ.get(SCAN_BUDGET_VARIABLE, "").strip()
    return int(told) if told.isdecimal() and int(told) > 0 else DEFAULT_SCAN_BUDGET_S


def read_environment(record: EnvironmentRecord, excluded: tuple[str, ...], tools: InjectedTools) -> SeenEnvironment:
    try:
        return SeenEnvironment(
            hardware=read_hardware(record.part("hardware")),
            kernel=_kernel(record),
            software=_software(record, excluded, tools),
        )
    finally:
        record.remove(keep_sbom=True)


def _kernel(record: EnvironmentRecord) -> ObservedKernel | NotCaptured:
    try:
        with record.part("kernel").open("rb") as handle:
            raw = handle.read(LARGEST_KERNEL_RECORD)
    except OSError:
        return NotCaptured(reason="failed", detail=_UNWRITTEN)
    release, version, command_line = (*(field.decode(errors="replace").strip() for field in raw.split(b"\0")), "", "")[
        :3
    ]
    if not release:
        return NotCaptured(reason="failed", detail="uname -r reported no release where the script ran")
    return ObservedKernel(release=release, version=version or None, command_line=command_line or None)


def _software(record: EnvironmentRecord, excluded: tuple[str, ...], tools: InjectedTools) -> SeenSoftware | NotCaptured:
    unavailable = record.part("unavailable")
    if unavailable.exists():
        told = unavailable.read_text(errors="replace").strip()
        complaint = _last_line(record.part("stderr"))
        record.part("sbom").unlink(missing_ok=True)
        return NotCaptured(reason="failed", detail=f"{told}: {complaint}" if complaint else told)
    document = record.part("sbom")
    try:
        with document.open("rb") as handle:
            parsed = json.load(handle)
    except FileNotFoundError:
        return NotCaptured(reason="failed", detail=_UNWRITTEN)
    except (OSError, ValueError) as exc:
        document.unlink(missing_ok=True)
        return NotCaptured(reason="failed", detail=f"the SBOM could not be read: {exc}")
    version = (parsed.get("descriptor") or {}).get("version") if isinstance(parsed, dict) else None
    artifacts = parsed.get("artifacts") if isinstance(parsed, dict) else None
    if not isinstance(version, str) or not version.strip() or not isinstance(artifacts, list):
        document.unlink(missing_ok=True)
        return NotCaptured(reason="failed", detail="the SBOM is not a syft-json document")
    injected = tools.chosen("syft", _last_line(record.part("arch")))
    if injected is None:
        document.unlink(missing_ok=True)
        return NotCaptured(reason="failed", detail="ree put no syft for the architecture where the script ran")
    return SeenSoftware(
        document=document,
        tool_version=version.strip(),
        tool_digest=injected.digest,
        packages=len(artifacts),
        excluded=excluded,
        entered=_entered(record),
    )


def _entered(record: EnvironmentRecord) -> tuple[str, ...]:
    try:
        listed = record.part("entered").read_text(errors="replace").splitlines()
    except OSError:
        return ()
    return tuple(sorted({line for line in listed if line.startswith("/")}))


def _last_line(path: Path) -> str:
    try:
        lines = path.read_text(errors="replace").strip().splitlines()
    except OSError:
        return ""
    return lines[-1].strip() if lines else ""
