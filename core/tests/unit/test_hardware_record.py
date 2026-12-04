from __future__ import annotations

from pathlib import Path

import pytest

from repo2ree_core.execution.hardware import described_comparison, read_hardware
from repo2ree_core.hardware.gpu_profiler import NVIDIA_QUERIES
from repo2ree_core.hardware.recorded import RecordError, observed_from_record, parse_record
from repo2ree_ree.capture import NotCaptured
from repo2ree_ree.hardware import HardwareComparison, HardwareDifference

GPU = "/sys/bus/pci/devices/0000:17:00.0"
NVIDIA = b"00000000:17:00.0, 0x233010DE, NVIDIA H100 80GB HBM3, 81559, 550.54.15, 9.0\n"


def _record(*fields: tuple[str | bytes, ...]) -> bytes:
    return b"".join(
        b"".join((part if isinstance(part, bytes) else part.encode()) + b"\0" for part in field) for field in fields
    )


def _node() -> bytes:
    return _record(
        ("S", "hostname", "gpu042", "S", "kernel", "5.14.0", "S", "architecture", "x86_64"),
        ("S", "workspace", "/scratch/run", "S", "statvfs", "4096 1000 250"),
        ("F", "/proc/self/status", "Name:\tsh\nCpus_allowed_list:\t0-7,16-23\n"),
        ("V", "APPTAINER_CONTAINER", "/images/experiment.sif"),
        ("F", "/proc/cpuinfo", "processor\t: 0\nvendor_id\t: GenuineIntel\nmodel name\t: Xeon\n\n"),
        ("F", "/proc/meminfo", "MemTotal:       1024 kB\nSwapTotal:       0 kB\n"),
        ("F", "/proc/self/cgroup", "0::/job_7\n"),
        ("F", "/proc/self/mountinfo", "1 0 0:1 / /scratch rw - lustre scratch rw\n"),
        ("D", "/sys/fs/cgroup", "D", "/sys/fs/cgroup/job_7"),
        ("F", "/sys/fs/cgroup/job_7/cpu.max", "800000 100000", "F", "/sys/fs/cgroup/job_7/memory.max", "4096"),
        ("D", "/sys/bus/pci/devices", "D", GPU, "F", f"{GPU}/class", "0x030200"),
        ("F", f"{GPU}/vendor", "0x10de", "F", f"{GPU}/device", "0x2330", "L", f"{GPU}/driver", "nvidia"),
        ("C", " ".join(NVIDIA_QUERIES[0]), NVIDIA, "0", ""),
    )


def test_a_record_from_another_machine_is_profiled_as_that_machine() -> None:
    observed = observed_from_record(_node())

    assert (observed.host.hostname, observed.host.kernel, observed.host.container) == ("gpu042", "5.14.0", "apptainer")
    assert (observed.limits.usable_cpus, observed.limits.cpu_quota_millicpus) == (16, 8000)
    assert observed.limits.memory_limit_bytes == 4096
    assert observed.memory is not None
    assert observed.memory.total_bytes == 1024 * 1024
    assert observed.filesystem is not None
    assert (observed.filesystem.mount_point, observed.filesystem.filesystem_type) == ("/scratch", "lustre")
    assert observed.filesystem.available_bytes == 250 * 4096
    [gpu] = observed.gpus
    assert (gpu.model, gpu.driver, gpu.compute_capability) == ("NVIDIA H100 80GB HBM3", "nvidia", "9.0")
    assert all("ree-hardware-" not in probe.source for probe in observed.probes)
    assert next(probe for probe in observed.probes if probe.name == "cpu").source.startswith("/proc/cpuinfo")


def test_a_command_the_recorder_did_not_find_is_one_the_profiler_could_not_run() -> None:
    observed = observed_from_record(
        _record(("S", "workspace", "/w", "S", "hostname", "n"), ("F", "/proc/self/status", "Cpus_allowed_list:\t3\n"))
    )

    modules = next(probe for probe in observed.probes if probe.name == "memory_modules")
    assert "not installed" in modules.detail
    assert observed.gpus == ()
    assert observed.limits.usable_cpus == 1


def test_a_record_that_does_not_say_which_cpus_the_script_could_use_is_refused() -> None:
    with pytest.raises(RecordError, match="which CPUs"):
        observed_from_record(_record(("S", "workspace", "/w")))


@pytest.mark.parametrize(
    ("record", "refused"),
    [
        (_record(("F", "/home/author/.ssh/id_ed25519", "key")), "a path the recorder does not read"),
        (_record(("F", "/sys/../home/x", "key")), "a path the recorder does not read"),
        (_record(("L", "/sys/class/net/eth0/device/driver", "../../etc")), "not a name"),
        (_record(("F", "/proc/cpuinfo")), "cut short"),
        (_record(("X", "anything")), "garbled"),
    ],
)
def test_a_record_that_names_what_the_recorder_never_writes_is_refused(record: bytes, refused: str) -> None:
    with pytest.raises(RecordError, match=refused):
        parse_record(record)


def test_a_record_that_cannot_be_read_fails_only_the_capture_and_is_removed(tmp_path: Path) -> None:
    record = tmp_path / ".workspace-hardware-garbled"
    record.write_bytes(_record(("F", "/etc/shadow", "x")))

    hardware = read_hardware(record)

    assert isinstance(hardware, NotCaptured)
    assert hardware.reason == "failed"
    assert "/etc/shadow" in (hardware.detail or "")
    assert not record.exists()
    missing = read_hardware(record)
    assert isinstance(missing, NotCaptured)
    assert 'exec "$@"' in (missing.detail or "")


def test_a_comparison_is_told_in_the_units_people_read() -> None:
    comparison = HardwareComparison(
        author_host="author",
        reviewer_host="reviewer",
        differences=(
            HardwareDifference(aspect="memory_bytes", author=64 * 1024**3, reviewer=None),
            HardwareDifference(aspect="cpu_quota_millicpus", author=None, reviewer=2500),
        ),
        cpu_flags_only_author=("avx512f",),
    )

    assert described_comparison(comparison) == (
        "2 differ from the author's (author → reviewer): memory 64.0 GiB → unknown, "
        "cpu quota unknown → 2.5 CPUs; the reviewer's CPU lacks avx512f"
    )
    assert described_comparison(None) == "not compared, one side recorded none"


def test_a_comparison_of_cpus_alike_but_for_their_flags_says_only_the_flags_differ() -> None:
    comparison = HardwareComparison(author_host="a", reviewer_host="b", cpu_flags_only_reviewer=("sha_ni",))

    assert (
        described_comparison(comparison)
        == "only the CPU flags differ from the author's (a → b); the author's CPU lacks sha_ni"
    )
