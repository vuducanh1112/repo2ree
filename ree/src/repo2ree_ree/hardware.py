from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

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
