from __future__ import annotations

from repo2ree_core.analysis.hbom.requirements import check_requirements, describe_check
from repo2ree_ree.hardware import (
    CpuFlagsCheck,
    CpusCheck,
    FreeDiskCheck,
    GpuRequirement,
    GpusCheck,
    HardwareObservation,
    HardwareRequirements,
    MemoryCheck,
    NetworkCheck,
    ObservedCpu,
    ObservedFilesystem,
    ObservedGpu,
    ObservedHost,
    ObservedLimits,
    ObservedMemory,
    ObservedNetworkInterface,
    Probe,
    ProbeName,
)
from repo2ree_ree.receipt import requirements_verdict

GiB = 1 << 30


def _observed(*names: ProbeName) -> tuple[Probe, ...]:
    return tuple(Probe(name=name, status="observed", source="test") for name in names)


def _machine(**changes: object) -> HardwareObservation:
    machine = HardwareObservation(
        host=ObservedHost(hostname="node", kernel="6.1", architecture="x86_64"),
        cpu=ObservedCpu(sockets=1, cores=8, logical_cpus=16, flags=("avx2", "fma", "sse4_2")),
        limits=ObservedLimits(usable_cpus=16, cpu_quota_millicpus=4000, memory_limit_bytes=16 * GiB),
        memory=ObservedMemory(total_bytes=64 * GiB, swap_bytes=0),
        gpus=(
            ObservedGpu(
                pci_address="0000:01:00.0",
                vendor_id="10de",
                device_id="2204",
                memory_bytes=24 * GiB,
                compute_capability="8.6",
            ),
            ObservedGpu(pci_address="0000:02:00.0", vendor_id="10de", device_id="2204"),
        ),
        filesystem=ObservedFilesystem(
            mount_point="/scratch", filesystem_type="ext4", total_bytes=100 * GiB, available_bytes=10 * GiB
        ),
        network=(ObservedNetworkInterface(name="eno1", kind="ethernet"),),
        probes=_observed("gpus", "network"),
    )
    return machine.model_copy(update=changes)


def _verdicts(requirements: HardwareRequirements, machine: HardwareObservation | None = None) -> dict[str, str]:
    checks = check_requirements(requirements, machine or _machine())
    return {check.requirement: check.verdict for check in checks}


def test_no_requirement_declared_is_no_check() -> None:
    assert check_requirements(HardwareRequirements(), _machine()) == ()
    assert requirements_verdict(()) is None


def test_architecture_aliases_are_the_same_machine() -> None:
    arm = _machine(host=ObservedHost(hostname="mac", kernel="23", architecture="arm64"))

    assert _verdicts(HardwareRequirements(architectures=("aarch64",)), arm) == {"architecture": "met"}
    assert _verdicts(HardwareRequirements(architectures=("aarch64",))) == {"architecture": "unmet"}


def test_cpu_flags_name_what_is_missing() -> None:
    (check,) = check_requirements(HardwareRequirements(cpu_flags=("avx2", "avx512f")), _machine())

    assert check == CpuFlagsCheck(verdict="unmet", required=("avx2", "avx512f"), observed=("avx2",))
    assert describe_check(check) == "needs avx2 avx512f; has avx2"
    assert _verdicts(HardwareRequirements(cpu_flags=("avx2",)), _machine(cpu=None)) == {"cpu_flags": "unknown"}


def test_the_control_group_caps_cpus_and_memory_below_what_is_installed() -> None:
    requirements = HardwareRequirements(cpus=8, memory_bytes=32 * GiB)

    assert check_requirements(requirements, _machine()) == (
        CpusCheck(verdict="unmet", required_millicpus=8000, observed_millicpus=4000),
        MemoryCheck(verdict="unmet", required_bytes=32 * GiB, observed_bytes=16 * GiB),
    )
    unlimited = _machine(limits=ObservedLimits(usable_cpus=16))
    assert _verdicts(requirements, unlimited) == {"cpus": "met", "memory": "met"}
    assert _verdicts(HardwareRequirements(memory_bytes=1), _machine(memory=None)) == {"memory": "unknown"}


def test_a_gpu_whose_details_were_not_read_is_unknown_not_absent() -> None:
    one = GpuRequirement(count=1, vendor="nvidia", min_memory_bytes=16 * GiB, min_compute_capability="8.0")
    two = one.model_copy(update={"count": 2})
    three = one.model_copy(update={"count": 3})

    assert _verdicts(HardwareRequirements(gpus=one)) == {"gpus": "met"}
    assert check_requirements(HardwareRequirements(gpus=two), _machine()) == (
        GpusCheck(verdict="unknown", required=two, observed=1, undetermined=1),
    )
    assert _verdicts(HardwareRequirements(gpus=three)) == {"gpus": "unmet"}
    assert _verdicts(HardwareRequirements(gpus=GpuRequirement(vendor="amd"))) == {"gpus": "unmet"}
    newer = GpuRequirement(min_compute_capability="9.0")
    assert _verdicts(HardwareRequirements(gpus=newer)) == {"gpus": "unknown"}
    (unseen,) = check_requirements(HardwareRequirements(gpus=one), _machine(probes=()))
    assert unseen == GpusCheck(verdict="unknown", required=one, observed=None)
    assert describe_check(unseen).endswith("GPUs were not observed")


def test_free_disk_and_network() -> None:
    requirements = HardwareRequirements(free_disk_bytes=20 * GiB, network=("ethernet", "infiniband"))

    checks = check_requirements(requirements, _machine())

    assert checks == (
        FreeDiskCheck(verdict="unmet", required_bytes=20 * GiB, observed_bytes=10 * GiB),
        NetworkCheck(verdict="unmet", required=("ethernet", "infiniband"), observed=("ethernet",)),
    )
    assert describe_check(checks[1]) == "needs ethernet and infiniband; has ethernet"
    assert requirements_verdict(checks) == "unmet"


def test_the_verdict_is_unmet_over_unknown_over_met() -> None:
    checks = check_requirements(HardwareRequirements(architectures=("x86_64",), cpu_flags=("avx2",)), _machine())
    assert requirements_verdict(checks) == "met"
    unknown = check_requirements(HardwareRequirements(architectures=("x86_64",), memory_bytes=1), _machine(memory=None))
    assert requirements_verdict(unknown) == "unknown"
