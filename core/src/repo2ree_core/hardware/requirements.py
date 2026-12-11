from __future__ import annotations

from repo2ree_protocol.frames import LogSink
from repo2ree_ree.environment import EnvironmentObservation
from repo2ree_ree.hardware import (
    Architecture,
    ArchitectureCheck,
    CpuFlagsCheck,
    CpusCheck,
    FreeDiskCheck,
    GpuRequirement,
    GpusCheck,
    GpuVendor,
    HardwareObservation,
    HardwareRequirements,
    MemoryCheck,
    NetworkCheck,
    ObservedGpu,
    RequirementCheck,
    RequirementVerdict,
)

_ARCHITECTURE_ALIASES: dict[str, Architecture] = {"amd64": "x86_64", "arm64": "aarch64"}
_GPU_VENDORS: dict[str, GpuVendor] = {"10de": "nvidia", "1002": "amd", "8086": "intel"}


def check_requirements(
    requirements: HardwareRequirements, observation: HardwareObservation
) -> tuple[RequirementCheck, ...]:
    checks: list[RequirementCheck | None] = [
        _architecture(requirements, observation),
        _cpu_flags(requirements, observation),
        _cpus(requirements, observation),
        _memory(requirements, observation),
        _gpus(requirements.gpus, observation),
        _free_disk(requirements, observation),
        _network(requirements, observation),
    ]
    return tuple(check for check in checks if check is not None)


def describe_check(check: RequirementCheck) -> str:
    match check:
        case ArchitectureCheck():
            return f"needs {' or '.join(check.required)}; runs on {check.observed}"
        case CpuFlagsCheck():
            found = "the CPU reported no flags" if check.observed is None else f"has {_listed(check.observed)}"
            return f"needs {' '.join(check.required)}; {found}"
        case CpusCheck():
            return f"needs {_cpus_text(check.required_millicpus)}; can use {_cpus_text(check.observed_millicpus)}"
        case MemoryCheck():
            return f"needs {_size(check.required_bytes)}; {_found_size(check.observed_bytes, 'can use')}"
        case GpusCheck():
            if check.observed is None:
                return f"needs {_describe_gpus(check.required)}; GPUs were not observed"
            unsure = f", {check.undetermined} could not be told" if check.undetermined else ""
            return f"needs {_describe_gpus(check.required)}; {check.observed} fit{unsure}"
        case FreeDiskCheck():
            return f"needs {_size(check.required_bytes)} free; {_found_size(check.observed_bytes, 'has', ' free')}"
        case NetworkCheck():
            found = "the network was not observed" if check.observed is None else f"has {_listed(check.observed)}"
            return f"needs {' and '.join(check.required)}; {found}"


def _observed(observation: HardwareObservation, probe: str) -> bool:
    return any(entry.name == probe and entry.status == "observed" for entry in observation.probes)


def _architecture(requirements: HardwareRequirements, observation: HardwareObservation) -> ArchitectureCheck | None:
    if not requirements.architectures:
        return None
    observed = observation.host.architecture
    normalized = _ARCHITECTURE_ALIASES.get(observed, observed)
    return ArchitectureCheck(
        verdict="met" if normalized in requirements.architectures else "unmet",
        required=requirements.architectures,
        observed=observed,
    )


def _cpu_flags(requirements: HardwareRequirements, observation: HardwareObservation) -> CpuFlagsCheck | None:
    if not requirements.cpu_flags:
        return None
    if observation.cpu is None or not observation.cpu.flags:
        return CpuFlagsCheck(verdict="unknown", required=requirements.cpu_flags, observed=None)
    present = tuple(flag for flag in requirements.cpu_flags if flag in observation.cpu.flags)
    return CpuFlagsCheck(
        verdict="met" if len(present) == len(requirements.cpu_flags) else "unmet",
        required=requirements.cpu_flags,
        observed=present,
    )


def _cpus(requirements: HardwareRequirements, observation: HardwareObservation) -> CpusCheck | None:
    if requirements.cpus is None:
        return None
    limits = observation.limits
    usable = limits.usable_cpus * 1000
    quota = limits.cpu_quota_millicpus
    effective = min(usable, quota) if quota is not None else usable
    required = requirements.cpus * 1000
    return CpusCheck(
        verdict="met" if effective >= required else "unmet",
        required_millicpus=required,
        observed_millicpus=effective,
    )


def _memory(requirements: HardwareRequirements, observation: HardwareObservation) -> MemoryCheck | None:
    needed = requirements.memory_bytes
    if needed is None:
        return None
    if observation.memory is None:
        return MemoryCheck(verdict="unknown", required_bytes=needed, observed_bytes=None)
    total = observation.memory.total_bytes
    limit = observation.limits.memory_limit_bytes
    effective = min(total, limit) if limit is not None else total
    return MemoryCheck(
        verdict="met" if effective >= needed else "unmet", required_bytes=needed, observed_bytes=effective
    )


def _gpus(requirement: GpuRequirement | None, observation: HardwareObservation) -> GpusCheck | None:
    if requirement is None:
        return None
    if not _observed(observation, "gpus"):
        return GpusCheck(verdict="unknown", required=requirement, observed=None)
    fits = [_gpu_fits(requirement, gpu) for gpu in observation.gpus]
    certain, possible = fits.count("met"), fits.count("unknown")
    verdict: RequirementVerdict = (
        "met" if certain >= requirement.count else "unknown" if certain + possible >= requirement.count else "unmet"
    )
    return GpusCheck(verdict=verdict, required=requirement, observed=certain, undetermined=possible)


def _gpu_fits(requirement: GpuRequirement, gpu: ObservedGpu) -> RequirementVerdict:
    if requirement.vendor is not None and _GPU_VENDORS.get(gpu.vendor_id) != requirement.vendor:
        return "unmet"
    verdicts: list[RequirementVerdict] = []
    if requirement.min_memory_bytes is not None:
        verdicts.append(
            "unknown"
            if gpu.memory_bytes is None
            else "met"
            if gpu.memory_bytes >= requirement.min_memory_bytes
            else "unmet"
        )
    if requirement.min_compute_capability is not None:
        observed = _capability(gpu.compute_capability)
        verdicts.append(
            "unknown"
            if observed is None
            else "met"
            if observed >= _capability_of(requirement.min_compute_capability)
            else "unmet"
        )
    return "unmet" if "unmet" in verdicts else "unknown" if "unknown" in verdicts else "met"


def _capability(text: str | None) -> tuple[int, int] | None:
    major, separator, minor = (text or "").partition(".")
    return (int(major), int(minor)) if separator and major.isdigit() and minor.isdigit() else None


def _capability_of(text: str) -> tuple[int, int]:
    major, _, minor = text.partition(".")
    return int(major), int(minor)


def _free_disk(requirements: HardwareRequirements, observation: HardwareObservation) -> FreeDiskCheck | None:
    needed = requirements.free_disk_bytes
    if needed is None:
        return None
    filesystem = observation.filesystem
    if filesystem is None:
        return FreeDiskCheck(verdict="unknown", required_bytes=needed, observed_bytes=None)
    available = filesystem.available_bytes
    return FreeDiskCheck(
        verdict="met" if available >= needed else "unmet", required_bytes=needed, observed_bytes=available
    )


def _network(requirements: HardwareRequirements, observation: HardwareObservation) -> NetworkCheck | None:
    if not requirements.network:
        return None
    if not _observed(observation, "network"):
        return NetworkCheck(verdict="unknown", required=requirements.network, observed=None)
    present = tuple(dict.fromkeys(interface.kind for interface in observation.network))
    missing = [kind for kind in requirements.network if kind not in present]
    return NetworkCheck(verdict="unmet" if missing else "met", required=requirements.network, observed=present)


def _describe_gpus(requirement: GpuRequirement) -> str:
    noun = "GPU" if requirement.count == 1 else "GPUs"
    parts = [
        " ".join(part for part in (str(requirement.count), requirement.vendor, noun) if part),
        f"each ≥ {_size(requirement.min_memory_bytes)}" if requirement.min_memory_bytes else "",
        f"compute ≥ {requirement.min_compute_capability}" if requirement.min_compute_capability else "",
    ]
    return ", ".join(part for part in parts if part)


def _listed(items: tuple[str, ...]) -> str:
    return " ".join(items) if items else "none of them"


def _cpus_text(millicpus: int) -> str:
    return f"{millicpus / 1000:g} CPU{'' if millicpus == 1000 else 's'}"


def _found_size(observed: int | None, verb: str, suffix: str = "") -> str:
    return "it was not observed" if observed is None else f"{verb} {_size(observed)}{suffix}"


def _size(size: int) -> str:
    for unit, scale in (("TiB", 1 << 40), ("GiB", 1 << 30), ("MiB", 1 << 20), ("KiB", 1 << 10)):
        if size >= scale:
            return f"{size / scale:.1f} {unit}"
    return f"{size} bytes"


def run_checks(
    requirements: HardwareRequirements | None, environment: EnvironmentObservation | None
) -> tuple[RequirementCheck, ...]:
    if requirements is None or environment is None or not isinstance(environment.hardware, HardwareObservation):
        return ()
    return check_requirements(requirements, environment.hardware)


def tell_checks(checks: tuple[RequirementCheck, ...], *, log: LogSink, whose: str) -> None:
    for check in checks:
        level = "info" if check.verdict == "met" else "warn"
        log("system", level, f"{whose} machine, {check.requirement}: {check.verdict} ({describe_check(check)})")
