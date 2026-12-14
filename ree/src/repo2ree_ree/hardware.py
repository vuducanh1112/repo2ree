from __future__ import annotations

from typing import Annotated, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

ProbeName = Literal["host", "cpu", "limits", "memory", "memory_modules", "gpus", "disks", "filesystem", "network"]
ProbeStatus = Literal["observed", "unavailable", "failed"]
ContainerMarker = Literal["docker", "podman", "apptainer"]
CacheKind = Literal["data", "instruction", "unified"]
NetworkKind = Literal["ethernet", "wifi", "infiniband", "other"]
MemoryType = Literal[
    "DRAM",
    "EDRAM",
    "VRAM",
    "SRAM",
    "RAM",
    "ROM",
    "Flash",
    "EEPROM",
    "FEPROM",
    "EPROM",
    "CDRAM",
    "3DRAM",
    "SDRAM",
    "SGRAM",
    "RDRAM",
    "DDR",
    "DDR2",
    "DDR2 FB-DIMM",
    "DDR3",
    "FBD2",
    "DDR4",
    "LPDDR",
    "LPDDR2",
    "LPDDR3",
    "LPDDR4",
    "Logical non-volatile device",
    "HBM",
    "HBM2",
    "DDR5",
    "LPDDR5",
    "HBM3",
]


class _Observed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Probe(_Observed):
    name: ProbeName
    status: ProbeStatus
    source: Text = Field(description="What the probe read or ran.")
    detail: str = Field(default="", description="Why the probe saw nothing, or how it failed.")


class ObservedHost(_Observed):
    hostname: str
    os: Text | None = None
    kernel: str
    architecture: Text
    system_vendor: Text | None = Field(default=None, description="The machine's maker, as its firmware names it.")
    system_product: Text | None = Field(default=None, description="The machine's model, as its firmware names it.")
    hypervisor: bool | None = Field(
        default=None, description="Whether the CPU reports running under a hypervisor; unknown where it does not say."
    )
    container: ContainerMarker | None = Field(
        default=None, description="The container runtime whose marker is present."
    )


class ObservedCache(_Observed):
    level: int = Field(ge=1)
    kind: CacheKind
    size_bytes: int | None = Field(default=None, ge=0)
    instances: int = Field(ge=1, description="How many separate caches of this kind the machine has.")


class ObservedCpu(_Observed):
    model: Text | None = None
    vendor: Text | None = None
    identification: Text | None = Field(
        default=None,
        description="What names the microarchitecture: family/model/stepping on x86, "
        "implementer:part:rVARIANTpREVISION on Arm.",
    )
    sockets: int = Field(ge=1)
    cores: int = Field(ge=1, description="Physical cores across every socket.")
    logical_cpus: int = Field(ge=1, description="Hardware threads across every socket.")
    numa_nodes: int | None = Field(default=None, ge=1)
    max_frequency_khz: int | None = Field(default=None, ge=1)
    microcode: Text | None = None
    flags: tuple[Text, ...] = Field(default=(), description="The instruction set extensions the CPU reports.")
    caches: tuple[ObservedCache, ...] = ()


class ObservedLimits(_Observed):
    usable_cpus: int = Field(ge=1, description="The CPUs this process may be scheduled on.")
    cpu_quota_millicpus: int | None = Field(
        default=None, ge=1, description="The control group's CPU quota in thousandths of a CPU; none when unlimited."
    )
    memory_limit_bytes: int | None = Field(
        default=None, ge=0, description="The control group's memory limit; none when unlimited."
    )


class ObservedMemoryModule(_Observed):
    locator: Text
    size_bytes: int = Field(ge=1)
    memory_type: MemoryType | None = None
    speed_mt_s: int | None = Field(default=None, ge=1, description="The configured speed, else the rated one.")
    manufacturer: Text | None = None
    part_number: Text | None = None


class ObservedMemory(_Observed):
    total_bytes: int = Field(ge=0)
    swap_bytes: int = Field(ge=0)
    modules: tuple[ObservedMemoryModule, ...] = Field(
        default=(), description="The installed modules, where the firmware tables could be read."
    )


class ObservedGpu(_Observed):
    pci_address: Text
    vendor_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{4}$")]
    device_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{4}$")]
    vendor: Text | None = None
    model: Text | None = None
    driver: Text | None = None
    memory_bytes: int | None = Field(default=None, ge=0)
    driver_version: Text | None = None
    compute_capability: Text | None = None


class ObservedDisplayAdapter(_Observed):
    pci_address: Text
    vendor_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{4}$")]
    device_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{4}$")]
    vendor: Text | None = None
    model: Text | None = None
    driver: Text | None = None


class ObservedDisk(_Observed):
    name: Text
    model: Text | None = None
    vendor: Text | None = None
    size_bytes: int = Field(ge=0)
    rotational: bool | None = None
    transport: Text | None = None


class ObservedFilesystem(_Observed):
    mount_point: Text
    filesystem_type: Text
    total_bytes: int = Field(ge=0)
    available_bytes: int = Field(ge=0)


class ObservedNetworkInterface(_Observed):
    name: Text
    kind: NetworkKind
    speed_mbps: int | None = Field(default=None, ge=1)
    driver: Text | None = None


class HardwareObservation(_Observed):
    host: ObservedHost
    cpu: ObservedCpu | None = None
    limits: ObservedLimits
    memory: ObservedMemory | None = None
    gpus: tuple[ObservedGpu, ...] = ()
    display_adapters: tuple[ObservedDisplayAdapter, ...] = Field(
        default=(),
        description=(
            "Display controllers that compute nothing: the screen a virtual machine emulates, the chip a server's "
            "management controller draws its console with. Not GPUs."
        ),
    )
    disks: tuple[ObservedDisk, ...] = ()
    filesystem: ObservedFilesystem | None = Field(default=None, description="The filesystem holding the REE.")
    network: tuple[ObservedNetworkInterface, ...] = ()
    probes: tuple[Probe, ...] = Field(description="Every probe, what it read, and whether it saw anything.")


Architecture = Literal["x86_64", "aarch64", "ppc64le", "riscv64", "s390x"]
GpuVendor = Literal["nvidia", "amd", "intel"]
RequirementVerdict = Literal["met", "unmet", "unknown"]


class GpuRequirement(_Observed):
    count: int = Field(default=1, ge=1, description="How many GPUs meeting the rest are needed.")
    vendor: GpuVendor | None = None
    min_memory_bytes: int | None = Field(default=None, ge=1, description="The memory each GPU needs at least.")
    min_compute_capability: Annotated[str, StringConstraints(pattern=r"^\d+\.\d+$")] | None = Field(
        default=None, description="The CUDA compute capability each GPU needs at least, e.g. 8.0."
    )


class HardwareRequirements(_Observed):
    architectures: tuple[Architecture, ...] = Field(default=(), description="The REE runs on any of these.")
    cpu_flags: tuple[Text, ...] = Field(default=(), description="The instruction set extensions the REE needs.")
    cpus: int | None = Field(default=None, ge=1, description="The CPUs the REE needs at least.")
    memory_bytes: int | None = Field(default=None, ge=1, description="The memory the REE needs at least.")
    gpus: GpuRequirement | None = None
    free_disk_bytes: int | None = Field(
        default=None, ge=1, description="The free space the REE needs at least where it lives."
    )
    network: tuple[NetworkKind, ...] = Field(default=(), description="The kinds of network the REE needs.")


class _Check(_Observed):
    verdict: RequirementVerdict


class ArchitectureCheck(_Check):
    requirement: Literal["architecture"] = "architecture"
    required: tuple[Architecture, ...]
    observed: Text = Field(description="The architecture the machine runs.")


class CpuFlagsCheck(_Check):
    requirement: Literal["cpu_flags"] = "cpu_flags"
    required: tuple[Text, ...]
    observed: tuple[Text, ...] | None = Field(
        description="The required flags the CPU reports; none when it reported no flags."
    )


class CpusCheck(_Check):
    requirement: Literal["cpus"] = "cpus"
    required_millicpus: int = Field(ge=1)
    observed_millicpus: int = Field(
        ge=1, description="The CPUs the process may use, capped by the control group's quota, in thousandths."
    )


class MemoryCheck(_Check):
    requirement: Literal["memory"] = "memory"
    required_bytes: int = Field(ge=1)
    observed_bytes: int | None = Field(
        ge=0, description="The memory installed, capped by the control group's limit; none when not observed."
    )


class GpusCheck(_Check):
    requirement: Literal["gpus"] = "gpus"
    required: GpuRequirement
    observed: int | None = Field(ge=0, description="The GPUs that fit; none when GPUs were not observed.")
    undetermined: int = Field(
        default=0, ge=0, description="The GPUs that might fit, whose memory or compute capability was not read."
    )


class FreeDiskCheck(_Check):
    requirement: Literal["free_disk"] = "free_disk"
    required_bytes: int = Field(ge=1)
    observed_bytes: int | None = Field(ge=0, description="The free space where the REE lives; none when not observed.")


class NetworkCheck(_Check):
    requirement: Literal["network"] = "network"
    required: tuple[NetworkKind, ...]
    observed: tuple[NetworkKind, ...] | None = Field(
        description="The kinds of network present; none when the network was not observed."
    )


RequirementCheck = Annotated[
    ArchitectureCheck | CpuFlagsCheck | CpusCheck | MemoryCheck | GpusCheck | FreeDiskCheck | NetworkCheck,
    Field(discriminator="requirement"),
]


def requirements_verdict(checks: tuple[RequirementCheck, ...]) -> RequirementVerdict | None:
    verdicts = {check.verdict for check in checks}
    if not verdicts:
        return None
    return "unmet" if "unmet" in verdicts else "unknown" if "unknown" in verdicts else "met"


HardwareAspect = Literal[
    "architecture",
    "os",
    "kernel",
    "container",
    "hypervisor",
    "cpu_model",
    "cpu_identification",
    "sockets",
    "cores",
    "logical_cpus",
    "usable_cpus",
    "cpu_quota_millicpus",
    "memory_bytes",
    "memory_limit_bytes",
    "gpus",
    "gpu_models",
    "gpu_driver_versions",
    "gpu_compute_capabilities",
]
HardwareValue = str | int | bool | None


class HardwareDifference(_Observed):
    aspect: HardwareAspect
    author: HardwareValue = Field(description="The author's machine; none when it was not observed.")
    reviewer: HardwareValue = Field(description="The reviewer's machine; none when it was not observed.")

    @model_validator(mode="after")
    def _a_difference(self) -> Self:
        if self.author == self.reviewer:
            raise ValueError("a hardware difference has the two machines differ")
        return self


class HardwareComparison(_Observed):
    author_host: str = Field(description="The host the author's run recorded.")
    reviewer_host: str = Field(description="The host the reviewer's run recorded.")
    differences: tuple[HardwareDifference, ...] = ()
    cpu_flags_only_author: tuple[Text, ...] = Field(
        default=(), description="Instruction set extensions the author's CPU reports and the reviewer's does not."
    )
    cpu_flags_only_reviewer: tuple[Text, ...] = Field(
        default=(), description="Instruction set extensions the reviewer's CPU reports and the author's does not."
    )

    @property
    def same(self) -> bool:
        return not (self.differences or self.cpu_flags_only_author or self.cpu_flags_only_reviewer)


def _joined(values: set[str]) -> str | None:
    return ", ".join(sorted(values)) or None


def _aspects(observed: HardwareObservation) -> dict[HardwareAspect, HardwareValue]:
    host, cpu, memory, limits, gpus = observed.host, observed.cpu, observed.memory, observed.limits, observed.gpus
    return {
        "architecture": host.architecture,
        "os": host.os,
        "kernel": host.kernel,
        "container": host.container,
        "hypervisor": host.hypervisor,
        "cpu_model": cpu.model if cpu else None,
        "cpu_identification": cpu.identification if cpu else None,
        "sockets": cpu.sockets if cpu else None,
        "cores": cpu.cores if cpu else None,
        "logical_cpus": cpu.logical_cpus if cpu else None,
        "usable_cpus": limits.usable_cpus,
        "cpu_quota_millicpus": limits.cpu_quota_millicpus,
        "memory_bytes": memory.total_bytes if memory else None,
        "memory_limit_bytes": limits.memory_limit_bytes,
        "gpus": len(gpus),
        "gpu_models": _joined({gpu.model or f"{gpu.vendor_id}:{gpu.device_id}" for gpu in gpus}),
        "gpu_driver_versions": _joined({gpu.driver_version for gpu in gpus if gpu.driver_version}),
        "gpu_compute_capabilities": _joined({gpu.compute_capability for gpu in gpus if gpu.compute_capability}),
    }


def compared_hardware(author: HardwareObservation, reviewer: HardwareObservation) -> HardwareComparison:
    theirs, ours = _aspects(author), _aspects(reviewer)
    flags = (set(author.cpu.flags), set(reviewer.cpu.flags)) if author.cpu and reviewer.cpu else (set(), set())
    return HardwareComparison(
        author_host=author.host.hostname,
        reviewer_host=reviewer.host.hostname,
        differences=tuple(
            HardwareDifference(aspect=aspect, author=theirs[aspect], reviewer=ours[aspect])
            for aspect in get_args(HardwareAspect)
            if theirs[aspect] != ours[aspect]
        ),
        cpu_flags_only_author=tuple(sorted(flags[0] - flags[1])),
        cpu_flags_only_reviewer=tuple(sorted(flags[1] - flags[0])),
    )
