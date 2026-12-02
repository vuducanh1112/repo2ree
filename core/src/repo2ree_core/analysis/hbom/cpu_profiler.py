from __future__ import annotations

import re
from pathlib import Path

from repo2ree_core.analysis.hbom.profiler_utils import Machine, present, read_optional_int, read_optional_text
from repo2ree_ree.hardware import CacheKind, ObservedCache, ObservedCpu, Probe

_CPU_DIR = re.compile(r"^cpu\d+$")
_NODE_DIR = re.compile(r"^node\d+$")
_SIZE = re.compile(r"^(\d+)\s*([KMG]?)$", re.IGNORECASE)
_UNITS = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3}
_ARM_IMPLEMENTERS = {
    "0x41": "Arm",
    "0x42": "Broadcom",
    "0x43": "Cavium",
    "0x46": "Fujitsu",
    "0x48": "HiSilicon",
    "0x4e": "NVIDIA",
    "0x50": "Applied Micro",
    "0x51": "Qualcomm",
    "0x53": "Samsung",
    "0x56": "Marvell",
    "0x61": "Apple",
    "0x69": "Intel",
    "0x6d": "Microsoft",
    "0x70": "Phytium",
    "0xc0": "Ampere",
}
_CACHE_KINDS: dict[str, CacheKind] = {"Data": "data", "Instruction": "instruction", "Unified": "unified"}


def parse_cpuinfo(text: str) -> list[dict[str, str]]:
    processors: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            if current:
                processors.append(current)
                current = {}
            continue
        key, separator, value = line.partition(":")
        if separator:
            current[key.strip()] = value.strip()
    if current:
        processors.append(current)
    return processors


def profile_cpu(machine: Machine) -> tuple[ObservedCpu | None, Probe]:
    cpuinfo = machine.proc / "cpuinfo"
    blocks = parse_cpuinfo(read_optional_text(cpuinfo))
    processors = [block for block in blocks if "processor" in block]
    described = next((block for block in processors if "model name" in block), processors[0] if processors else {})
    cpu_root = machine.sys / "devices" / "system" / "cpu"
    cpus = _cpu_dirs(cpu_root)
    topology = _topology(cpus)
    sources = f"{cpuinfo}, {cpu_root}"

    if topology is not None:
        sockets, cores, logical = topology
    elif processors:
        sockets, cores, logical = _cpuinfo_topology(processors)
    else:
        return None, Probe(name="cpu", status="unavailable", source=sources, detail="neither lists a processor")

    flags = described.get("flags") or described.get("Features") or ""
    return ObservedCpu(
        model=present(described.get("model name")),
        vendor=present(described.get("vendor_id"))
        or _ARM_IMPLEMENTERS.get(described.get("CPU implementer", "").lower()),
        identification=_identification(described),
        sockets=sockets,
        cores=cores,
        logical_cpus=logical,
        numa_nodes=_numa_nodes(machine.sys / "devices" / "system" / "node"),
        max_frequency_khz=_max_frequency(cpus),
        microcode=present(described.get("microcode")),
        flags=tuple(sorted(set(flags.split()))),
        caches=_caches(cpus),
    ), Probe(name="cpu", status="observed", source=sources)


def _identification(described: dict[str, str]) -> str | None:
    x86 = [described.get(key, "") for key in ("cpu family", "model", "stepping")]
    if all(part.isdigit() for part in x86):
        return "/".join(x86)
    arm = [described.get(key, "") for key in ("CPU implementer", "CPU part", "CPU variant", "CPU revision")]
    if all(arm):
        implementer, part, variant, revision = arm
        return f"{implementer.lower()}:{part.lower()}:r{int(variant, 0)}p{revision}" if _is_int(variant) else None
    return None


def _is_int(text: str) -> bool:
    try:
        int(text, 0)
    except ValueError:
        return False
    return True


def _cpu_dirs(cpu_root: Path) -> list[Path]:
    try:
        entries = [entry for entry in cpu_root.iterdir() if _CPU_DIR.match(entry.name)]
    except OSError:
        return []
    return sorted(entries, key=lambda entry: int(entry.name[3:]))


def _topology(cpus: list[Path]) -> tuple[int, int, int] | None:
    packages: set[int] = set()
    cores: set[tuple[int, int]] = set()
    logical = 0
    for cpu in cpus:
        package = read_optional_int(cpu / "topology" / "physical_package_id")
        core = read_optional_int(cpu / "topology" / "core_id")
        if package is None or core is None:
            continue
        logical += 1
        packages.add(package)
        cores.add((package, core))
    if not logical:
        return None
    return len(packages), len(cores), logical


def _cpuinfo_topology(processors: list[dict[str, str]]) -> tuple[int, int, int]:
    logical = len(processors)
    sockets = len({block["physical id"] for block in processors if block.get("physical id")}) or 1
    per_socket = processors[0].get("cpu cores", "")
    cores = sockets * int(per_socket) if per_socket.isdigit() and int(per_socket) > 0 else logical
    return sockets, min(cores, logical), logical


def _numa_nodes(node_root: Path) -> int | None:
    try:
        count = sum(1 for entry in node_root.iterdir() if _NODE_DIR.match(entry.name))
    except OSError:
        return None
    return count or None


def _max_frequency(cpus: list[Path]) -> int | None:
    frequencies = [read_optional_int(cpu / "cpufreq" / "cpuinfo_max_freq") for cpu in cpus]
    return max((frequency for frequency in frequencies if frequency and frequency > 0), default=None)


def parse_cache_size(text: str) -> int | None:
    match = _SIZE.match(text.strip())
    return int(match.group(1)) * _UNITS[match.group(2).upper()] if match else None


def _caches(cpus: list[Path]) -> tuple[ObservedCache, ...]:
    found: dict[tuple[int, CacheKind], tuple[int | None, set[str]]] = {}
    for cpu in cpus:
        try:
            indexes = sorted((cpu / "cache").glob("index*"))
        except OSError:
            continue
        for index in indexes:
            level = read_optional_int(index / "level")
            kind = _CACHE_KINDS.get(read_optional_text(index / "type"))
            size = parse_cache_size(read_optional_text(index / "size"))
            shared = read_optional_text(index / "shared_cpu_list") or cpu.name
            if level is None or level < 1 or kind is None:
                continue
            _size, sharing = found.setdefault((level, kind), (size, set()))
            sharing.add(shared)
    return tuple(
        ObservedCache(level=level, kind=kind, size_bytes=size, instances=len(sharing))
        for (level, kind), (size, sharing) in sorted(found.items())
    )
