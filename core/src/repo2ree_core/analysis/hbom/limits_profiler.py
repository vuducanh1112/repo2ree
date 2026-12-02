from __future__ import annotations

from pathlib import Path, PurePosixPath

from repo2ree_core.analysis.hbom.profiler_utils import Machine, read_optional_text
from repo2ree_ree.hardware import ObservedLimits, Probe

_V1_UNLIMITED = 1 << 60


def profile_limits(machine: Machine) -> tuple[ObservedLimits, Probe]:
    usable = max(machine.usable_cpus(), 1)
    membership = machine.proc / "self" / "cgroup"
    groups = _groups(read_optional_text(membership))
    mount = machine.sys / "fs" / "cgroup"
    source = f"sched_getaffinity, {membership}, {mount}"
    if not groups:
        limits = ObservedLimits(usable_cpus=usable)
        return limits, Probe(name="limits", status="unavailable", source=source, detail="no control group listed")

    if "" in groups:
        directories = _chain(mount, groups[""])
        quotas = [_v2_cpu(directory / "cpu.max") for directory in directories]
        memories = [_v2_memory(directory / "memory.max") for directory in directories]
    else:
        cpu_path = groups.get("cpu,cpuacct") or groups.get("cpu", "/")
        memory_path = groups.get("memory", "/")
        cpu_mount = next((mount / name for name in ("cpu,cpuacct", "cpu") if (mount / name).is_dir()), mount / "cpu")
        quotas = [_v1_cpu(directory) for directory in _chain(cpu_mount, cpu_path)]
        memories = [_v1_memory(directory) for directory in _chain(mount / "memory", memory_path)]

    known_quotas = [quota for quota in quotas if quota is not None]
    known_memories = [memory for memory in memories if memory is not None]
    limits = ObservedLimits(
        usable_cpus=usable,
        cpu_quota_millicpus=min(known_quotas, default=None),
        memory_limit_bytes=min(known_memories, default=None),
    )
    return limits, Probe(name="limits", status="observed", source=source)


def _groups(text: str) -> dict[str, str]:
    groups: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split(":", 2)
        if len(parts) == 3:
            groups[parts[1]] = parts[2]
    return groups


def _chain(mount: Path, group: str) -> list[Path]:
    relative = PurePosixPath(group.strip().lstrip("/") or ".")
    directories = [mount / relative, *(mount / parent for parent in relative.parents)]
    return [directory for directory in directories if directory.is_dir()]


def _v2_cpu(path: Path) -> int | None:
    quota, _, period = read_optional_text(path).partition(" ")
    if not quota.isdigit() or not period.isdigit() or int(period) == 0 or int(quota) == 0:
        return None
    return max(int(quota) * 1000 // int(period), 1)


def _v2_memory(path: Path) -> int | None:
    value = read_optional_text(path)
    return int(value) if value.isdigit() else None


def _v1_cpu(directory: Path) -> int | None:
    quota = read_optional_text(directory / "cpu.cfs_quota_us")
    period = read_optional_text(directory / "cpu.cfs_period_us")
    if not quota.isdigit() or not period.isdigit() or int(period) == 0 or int(quota) == 0:
        return None
    return max(int(quota) * 1000 // int(period), 1)


def _v1_memory(directory: Path) -> int | None:
    value = read_optional_text(directory / "memory.limit_in_bytes")
    return int(value) if value.isdigit() and int(value) < _V1_UNLIMITED else None
