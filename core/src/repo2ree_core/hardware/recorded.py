from __future__ import annotations

import os
import shlex
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from repo2ree_core.hardware.gpu_profiler import LSPCI, NVIDIA_QUERIES
from repo2ree_core.hardware.memory_profiler import DMIDECODE
from repo2ree_core.hardware.observe import observe_hardware
from repo2ree_core.hardware.profiler_utils import Machine
from repo2ree_protocol.tools import ToolRun
from repo2ree_ree.hardware import HardwareObservation

LARGEST_RECORD = 32 * 1024 * 1024
_CONTAINER_VARIABLES = ("APPTAINER_CONTAINER", "SINGULARITY_CONTAINER")
_READABLE = ("/proc/", "/sys/", "/etc/os-release", "/.dockerenv", "/run/.containerenv")
_FIELDS = {"F": 2, "D": 1, "E": 1, "L": 2, "S": 2, "V": 2, "C": 4}
_LIMIT_FILES = "cpu.max memory.max cpu.cfs_quota_us cpu.cfs_period_us memory.limit_in_bytes"

_BODY = rf"""
h() {{ printf '%s\0' "$@"; }}
f() {{ [ -f "$1" ] || return 0; v=; IFS= read -r v < "$1" || [ -n "$v" ] || return 0; h F "$1" "$v"; }}
r() {{ v=; IFS= read -r v < "$1"; printf '%s' "$v"; }}
m() {{
  [ -f "$1" ] && [ -r "$1" ] || return 0
  printf 'F\0%s\0' "$1"
  if command -v cat >/dev/null; then cat "$1"
  else while IFS= read -r v || [ -n "$v" ]; do printf '%s\n' "$v"; done < "$1"
  fi
  printf '\0'
}}
d() {{ [ -d "$1" ] && h D "$1"; return 0; }}
e() {{ [ -e "$1" ] && h E "$1"; return 0; }}
l() {{ [ -e "$1" ] || return 0; t=$(readlink -f "$1") && [ -n "$t" ] && h L "$1" "${{t##*/}}"; return 0; }}
T=; command -v timeout >/dev/null && T="timeout 10"
c() {{
  command -v "$1" >/dev/null || return 127
  printf 'C\0%s\0' "$*"
  err=$( {{ $T "$@" </dev/null >&3; }} 2>&1 ); r=$?
  printf '\0%s\0%s\0' "$r" "$err"
  return $r
}}
exec 3>&1
h S hostname "$(uname -n || r /proc/sys/kernel/hostname)" S kernel "$(uname -r || r /proc/sys/kernel/osrelease)"
h S architecture "$(uname -m)"
h S workspace "$(pwd -P)" S statvfs "$(stat -f -c '%S %b %a' .)"
for n in {" ".join(_CONTAINER_VARIABLES)}; do eval "[ -n \"\${{$n+x}}\" ] && h V $n \"\$$n\""; done
m /proc/cpuinfo; m /proc/meminfo; m /proc/self/status; m /proc/self/cgroup; m /proc/self/mountinfo; m /etc/os-release
e /.dockerenv; e /run/.containerenv
f /sys/class/dmi/id/sys_vendor; f /sys/class/dmi/id/product_name
d /sys/devices/system/cpu
for p in /sys/devices/system/cpu/cpu[0-9]*; do
  d "$p"; f "$p/topology/physical_package_id"; f "$p/topology/core_id"; f "$p/cpufreq/cpuinfo_max_freq"
  for i in "$p"/cache/index[0-9]*; do f "$i/level"; f "$i/type"; f "$i/size"; f "$i/shared_cpu_list"; done
done
d /sys/devices/system/node
for p in /sys/devices/system/node/node[0-9]*; do d "$p"; done
d /sys/fs/cgroup
while IFS=: read -r _ _ g; do
  for b in /sys/fs/cgroup /sys/fs/cgroup/cpu,cpuacct /sys/fs/cgroup/cpu /sys/fs/cgroup/memory; do
    [ -d "$b" ] || continue
    d "$b"; p=${{g%/}}
    while :; do
      d "$b$p"; for x in {_LIMIT_FILES}; do f "$b$p/$x"; done
      [ -z "$p" ] && break; p=${{p%/*}}
    done
  done
done < /proc/self/cgroup
d /sys/bus/pci/devices; displays=
for p in /sys/bus/pci/devices/*; do
  k=; IFS= read -r k < "$p/class" || continue
  case $k in 0x03*) displays=1; d "$p"; f "$p/class"; f "$p/vendor"; f "$p/device"; l "$p/driver";; esac
done
d /sys/class/net
for p in /sys/class/net/*; do
  [ -e "$p/device" ] || continue
  d "$p"; d "$p/device"; f "$p/speed"; f "$p/type"; e "$p/wireless"; e "$p/phy80211"; l "$p/device/driver"
done
d /sys/block
for p in /sys/block/*; do
  [ -e "$p/device" ] || continue
  d "$p"; d "$p/device"; f "$p/size"; f "$p/queue/rotational"; f "$p/device/model"; f "$p/device/vendor"
done
[ -n "$displays" ] && c {shlex.join(LSPCI)}
c {shlex.join(NVIDIA_QUERIES[0])} || [ $? = 127 ] || c {shlex.join(NVIDIA_QUERIES[1])}
c {shlex.join(DMIDECODE)}
exec 3>&-
"""

RECORDER = "{ { " + _BODY + '\n} > "$0"; } 2>/dev/null; exec "$@"'


def recording(record: Path, command: list[str]) -> list[str]:
    return ["sh", "-c", RECORDER, record.name, *command]


class RecordError(ValueError):
    pass


@dataclass
class _Recorded:
    files: dict[str, bytes] = field(default_factory=dict)
    directories: set[str] = field(default_factory=set)
    present: set[str] = field(default_factory=set)
    links: dict[str, str] = field(default_factory=dict)
    scalars: dict[str, str] = field(default_factory=dict)
    environ: dict[str, str] = field(default_factory=dict)
    commands: dict[tuple[str, ...], ToolRun] = field(default_factory=dict)


def parse_record(raw: bytes) -> _Recorded:
    if len(raw) > LARGEST_RECORD:
        raise RecordError(f"the record is larger than {LARGEST_RECORD} bytes")
    fields = raw.split(b"\0")
    if fields[-1:] == [b""]:
        fields.pop()
    recorded = _Recorded()
    at = 0
    while at < len(fields):
        kind = fields[at].decode(errors="replace")
        width = _FIELDS.get(kind)
        if width is None or at + width >= len(fields):
            raise RecordError(f"the record is cut short or garbled at field {at}")
        values = fields[at + 1 : at + 1 + width]
        at += 1 + width
        text = values[0].decode(errors="replace")
        if kind == "C":
            status = values[2].decode(errors="replace")
            recorded.commands[tuple(shlex.split(text))] = ToolRun(
                returncode=int(status) if status.isdigit() else None, stdout=values[1], stderr=values[3]
            )
        elif kind == "S":
            recorded.scalars[text] = values[1].decode(errors="replace").strip()
        elif kind == "V":
            recorded.environ[text] = values[1].decode(errors="replace")
        else:
            path = _readable(text)
            if kind == "F":
                recorded.files[path] = values[1]
            elif kind == "D":
                recorded.directories.add(path)
            elif kind == "E":
                recorded.present.add(path)
            else:
                recorded.links[path] = _name(values[1].decode(errors="replace"))
    return recorded


def _readable(text: str) -> str:
    path = PurePosixPath(text)
    if not path.is_absolute() or ".." in path.parts or not str(path).startswith(_READABLE):
        raise RecordError(f"the record names a path the recorder does not read: {text}")
    return str(path)


def _name(text: str) -> str:
    if not text or "/" in text or text in (".", ".."):
        raise RecordError(f"the record names a link target that is not a name: {text}")
    return text


def observed_from_record(raw: bytes) -> HardwareObservation:
    recorded = parse_record(raw)
    workspace = recorded.scalars.get("workspace", "")
    if not workspace.startswith("/"):
        raise RecordError("the record does not say where the script ran")
    with _replayed(recorded) as (machine, tree):
        observation = observe_hardware(Path(workspace), machine)
    prefix = str(tree)
    probes = tuple(
        probe.model_copy(update={"source": probe.source.replace(prefix, "")}) for probe in observation.probes
    )
    return observation.model_copy(update={"probes": probes})


@contextmanager
def _replayed(recorded: _Recorded) -> Iterator[tuple[Machine, Path]]:
    with TemporaryDirectory(prefix="ree-hardware-") as directory:
        tree = Path(directory)
        for path in sorted(recorded.directories):
            _inside(tree, path).mkdir(parents=True, exist_ok=True)
        for path in sorted(recorded.present):
            placed = _inside(tree, path)
            placed.parent.mkdir(parents=True, exist_ok=True)
            if not placed.exists():
                placed.touch()
        for path, content in recorded.files.items():
            placed = _inside(tree, path)
            placed.parent.mkdir(parents=True, exist_ok=True)
            placed.write_bytes(content)
        for index, (path, name) in enumerate(sorted(recorded.links.items())):
            target = tree / ".targets" / str(index) / name
            target.mkdir(parents=True)
            placed = _inside(tree, path)
            placed.parent.mkdir(parents=True, exist_ok=True)
            if not placed.exists() and not placed.is_symlink():
                placed.symlink_to(target)
        yield _machine(recorded, tree), tree


def _inside(tree: Path, path: str) -> Path:
    return tree / path.lstrip("/")


def _allowed_cpus(status: bytes) -> int:
    for line in status.decode(errors="replace").splitlines():
        key, _, value = line.partition(":")
        if key.strip() != "Cpus_allowed_list":
            continue
        count = 0
        for span in value.strip().split(","):
            first, _, last = span.partition("-")
            if first.isdigit() and (not last or last.isdigit()):
                count += int(last or first) - int(first) + 1
        if count:
            return count
    raise RecordError("the record does not say which CPUs the script could run on")


def _machine(recorded: _Recorded, tree: Path) -> Machine:
    scalars = recorded.scalars

    def run(*args: str, timeout: int = 10) -> ToolRun | None:
        del timeout
        return recorded.commands.get(args)

    def statvfs(_path: Path) -> os.statvfs_result:
        parts = scalars.get("statvfs", "").split()
        if len(parts) != 3 or not all(part.isdigit() for part in parts):
            raise OSError("stat -f did not report the workspace's filesystem where the script ran")
        block, blocks, available = (int(part) for part in parts)
        return os.statvfs_result((block, block, blocks, 0, available, 0, 0, 0, 0, 0))

    usable = _allowed_cpus(recorded.files.get("/proc/self/status", b""))
    return Machine(
        proc=tree / "proc",
        sys=tree / "sys",
        root=tree,
        run=run,
        environ=dict(recorded.environ),
        usable_cpus=lambda: usable,
        statvfs=statvfs,
        hostname=lambda: scalars.get("hostname", ""),
        kernel=lambda: scalars.get("kernel", ""),
        architecture=lambda: scalars.get("architecture", ""),
        realpath=lambda path: path,
    )
