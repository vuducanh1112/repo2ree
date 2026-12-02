from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import get_args

from repo2ree_core.analysis.hbom.cpu_profiler import profile_cpu
from repo2ree_core.analysis.hbom.cyclonedx import hbom_document
from repo2ree_core.analysis.hbom.generate_hbom import observe_hardware
from repo2ree_core.analysis.hbom.gpu_profiler import profile_gpus
from repo2ree_core.analysis.hbom.host_profiler import profile_host
from repo2ree_core.analysis.hbom.limits_profiler import profile_limits
from repo2ree_core.analysis.hbom.memory_profiler import parse_dmidecode_memory, profile_memory
from repo2ree_core.analysis.hbom.network_profiler import profile_network
from repo2ree_core.analysis.hbom.profiler_utils import Machine, read_optional_int, read_optional_text, run_command
from repo2ree_core.analysis.hbom.storage_profiler import profile_disks, profile_filesystem
from repo2ree_ree.hardware import HardwareObservation, ObservedCache, ProbeName

Commands = dict[tuple[str, ...], tuple[int, str, str]]

_X86_CPUINFO = """\
processor\t: 0
vendor_id\t: GenuineIntel
cpu family\t: 6
model\t\t: 85
model name\t: Intel(R) Xeon(R) Gold 6248 CPU @ 2.50GHz
stepping\t: 7
microcode\t: 0x5003604
flags\t\t: fpu sse2 avx2 avx512f hypervisor

processor\t: 1
vendor_id\t: GenuineIntel
model name\t: Intel(R) Xeon(R) Gold 6248 CPU @ 2.50GHz
"""

_ARM_CPUINFO = """\
processor\t: 0
Features\t: fp asimd sve2
CPU implementer\t: 0x61
CPU architecture: 8
CPU variant\t: 0x1
CPU part\t: 0x022
CPU revision\t: 2

processor\t: 1
Features\t: fp asimd sve2
"""

_DMIDECODE = """\
# dmidecode 3.5

Handle 0x0040, DMI type 17, 92 bytes
Memory Device
\tSize: 32 GB
\tLocator: DIMM_A1
\tType: DDR4
\tSpeed: 3200 MT/s
\tManufacturer: Samsung
\tPart Number: M393A4K40DB3-CWE
\tConfigured Memory Speed: 2933 MT/s

Handle 0x0041, DMI type 17, 92 bytes
Memory Device
\tSize: No Module Installed
\tLocator: DIMM_A2
\tType: Unknown

Handle 0x0042, DMI type 17, 92 bytes
Memory Device
\tSize: 16384 MB
\tLocator: DIMM_B1
\tType: Other
\tSpeed: Unknown
\tManufacturer: Not Specified
\tPart Number: Not Specified
"""


_LSPCI = (
    '0000:00:02.0 "VGA compatible controller" "Intel Corporation" "UHD Graphics 630" -r02 "" ""\n'
    '0000:01:00.0 "VGA compatible controller" "NVIDIA Corporation" "GA102" -ra1 "" ""\n'
)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _link(path: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(target)


def _runner(commands: Commands) -> object:
    def run(*args: str, timeout: int = 10) -> subprocess.CompletedProcess[str] | None:
        if args not in commands:
            return None
        code, stdout, stderr = commands[args]
        return subprocess.CompletedProcess(args=list(args), returncode=code, stdout=stdout, stderr=stderr)

    return run


def _machine(tmp_path: Path, commands: Commands | None = None, **overrides: object) -> Machine:
    settings: dict[str, object] = {
        "proc": tmp_path / "proc",
        "sys": tmp_path / "sys",
        "root": tmp_path / "root",
        "run": _runner(commands or {}),
        "environ": {},
        "usable_cpus": lambda: 4,
        "hostname": lambda: "node-1",
        "kernel": lambda: "6.1.0",
        "architecture": lambda: "x86_64",
    }
    settings.update(overrides)
    return Machine(**settings)  # type: ignore[arg-type]


def _cpu(sys: Path, index: int, package: int, core: int) -> Path:
    cpu = sys / "devices" / "system" / "cpu" / f"cpu{index}"
    _write(cpu / "topology" / "physical_package_id", f"{package}\n")
    _write(cpu / "topology" / "core_id", f"{core}\n")
    return cpu


def _cache(cpu: Path, index: int, level: int, kind: str, size: str | None, shared: str) -> None:
    directory = cpu / "cache" / f"index{index}"
    _write(directory / "level", f"{level}\n")
    _write(directory / "type", f"{kind}\n")
    _write(directory / "shared_cpu_list", f"{shared}\n")
    if size is not None:
        _write(directory / "size", f"{size}\n")


class TestReadHelpers:
    def test_read_optional_text_missing(self, tmp_path: Path) -> None:
        assert read_optional_text(tmp_path / "nope") == ""

    def test_read_optional_text_strips(self, tmp_path: Path) -> None:
        _write(tmp_path / "v", "  hello \n")
        assert read_optional_text(tmp_path / "v") == "hello"

    def test_read_optional_int(self, tmp_path: Path) -> None:
        _write(tmp_path / "speed", "10000\n")
        _write(tmp_path / "bad", "unknown")
        assert read_optional_int(tmp_path / "speed") == 10000
        assert read_optional_int(tmp_path / "bad") is None
        assert read_optional_int(tmp_path / "nope") is None

    def test_run_command(self) -> None:
        assert run_command("definitely-not-a-real-binary-xyz") is None
        completed = run_command("echo", "hi")
        assert completed is not None
        assert completed.stdout.strip() == "hi"


class TestCpu:
    def test_sysfs_topology_caches_and_identity(self, tmp_path: Path) -> None:
        machine = _machine(tmp_path)
        _write(machine.proc / "cpuinfo", _X86_CPUINFO)
        for index, (package, core) in enumerate([(0, 0), (0, 0), (0, 1), (0, 1), (1, 0), (1, 0), (1, 1), (1, 1)]):
            directory = _cpu(machine.sys, index, package, core)
            _cache(directory, 0, 1, "Data", "32K", f"{index - index % 2}-{index - index % 2 + 1}")
            _cache(directory, 1, 3, "Unified", "36608K", "0-3" if package == 0 else "4-7")
            _write(directory / "cpufreq" / "cpuinfo_max_freq", "3900000\n")
        for node in (0, 1):
            (machine.sys / "devices" / "system" / "node" / f"node{node}").mkdir(parents=True)

        cpu, probe = profile_cpu(machine)

        assert probe.status == "observed"
        assert cpu is not None
        assert (cpu.sockets, cpu.cores, cpu.logical_cpus) == (2, 4, 8)
        assert cpu.model == "Intel(R) Xeon(R) Gold 6248 CPU @ 2.50GHz"
        assert cpu.vendor == "GenuineIntel"
        assert cpu.identification == "6/85/7"
        assert cpu.microcode == "0x5003604"
        assert cpu.flags == ("avx2", "avx512f", "fpu", "hypervisor", "sse2")
        assert cpu.numa_nodes == 2
        assert cpu.max_frequency_khz == 3900000
        assert cpu.caches == (
            ObservedCache(level=1, kind="data", size_bytes=32 * 1024, instances=4),
            ObservedCache(level=3, kind="unified", size_bytes=36608 * 1024, instances=2),
        )

    def test_arm_without_sysfs_names_the_implementer_and_counts_threads_as_cores(self, tmp_path: Path) -> None:
        machine = _machine(tmp_path, architecture=lambda: "aarch64")
        _write(machine.proc / "cpuinfo", _ARM_CPUINFO)

        cpu, _probe = profile_cpu(machine)

        assert cpu is not None
        assert cpu.model is None
        assert cpu.vendor == "Apple"
        assert cpu.identification == "0x61:0x022:r1p2"
        assert (cpu.sockets, cpu.cores, cpu.logical_cpus) == (1, 2, 2)
        assert cpu.flags == ("asimd", "fp", "sve2")
        assert cpu.numa_nodes is None

    def test_a_cache_without_a_size_keeps_an_unknown_size(self, tmp_path: Path) -> None:
        machine = _machine(tmp_path)
        _cache(_cpu(machine.sys, 0, 0, 0), 0, 2, "Unified", None, "0")

        cpu, _probe = profile_cpu(machine)

        assert cpu is not None
        assert cpu.caches == (ObservedCache(level=2, kind="unified", size_bytes=None, instances=1),)

    def test_nothing_readable_is_unavailable_not_invented(self, tmp_path: Path) -> None:
        cpu, probe = profile_cpu(_machine(tmp_path))

        assert cpu is None
        assert probe.status == "unavailable"


class TestHost:
    def test_reads_os_firmware_and_container(self, tmp_path: Path) -> None:
        machine = _machine(tmp_path)
        _write(machine.root / "etc" / "os-release", 'NAME="Rocky"\nPRETTY_NAME="Rocky Linux 9.4"\n')
        _write(machine.sys / "class" / "dmi" / "id" / "sys_vendor", "Supermicro\n")
        _write(machine.sys / "class" / "dmi" / "id" / "product_name", "SYS-1029\n")
        _write(machine.root / ".dockerenv", "")

        host, _probe = profile_host(machine, ("avx2", "hypervisor"))

        assert host.os == "Rocky Linux 9.4"
        assert (host.system_vendor, host.system_product) == ("Supermicro", "SYS-1029")
        assert host.hypervisor is True
        assert host.container == "docker"

    def test_hypervisor_is_unknown_where_the_cpu_does_not_say(self, tmp_path: Path) -> None:
        machine = _machine(tmp_path, architecture=lambda: "aarch64", environ={"APPTAINER_CONTAINER": "/x.sif"})

        host, _probe = profile_host(machine, ("fp", "asimd"))

        assert host.hypervisor is None
        assert host.os is None
        assert host.container == "apptainer"


class TestLimits:
    def test_cgroup_v2_takes_the_tightest_limit_on_the_way_up(self, tmp_path: Path) -> None:
        machine = _machine(tmp_path)
        _write(machine.proc / "self" / "cgroup", "0::/slice/job\n")
        mount = machine.sys / "fs" / "cgroup"
        _write(mount / "slice" / "job" / "cpu.max", "max 100000\n")
        _write(mount / "slice" / "job" / "memory.max", "8589934592\n")
        _write(mount / "slice" / "cpu.max", "250000 100000\n")
        _write(mount / "slice" / "memory.max", "max\n")

        limits, probe = profile_limits(machine)

        assert probe.status == "observed"
        assert limits.usable_cpus == 4
        assert limits.cpu_quota_millicpus == 2500
        assert limits.memory_limit_bytes == 8589934592

    def test_cgroup_v1_reads_quota_and_ignores_the_unlimited_sentinel(self, tmp_path: Path) -> None:
        machine = _machine(tmp_path)
        _write(machine.proc / "self" / "cgroup", "4:memory:/docker/abc\n3:cpu,cpuacct:/docker/abc\n")
        mount = machine.sys / "fs" / "cgroup"
        _write(mount / "cpu,cpuacct" / "docker" / "abc" / "cpu.cfs_quota_us", "50000\n")
        _write(mount / "cpu,cpuacct" / "docker" / "abc" / "cpu.cfs_period_us", "100000\n")
        _write(mount / "memory" / "docker" / "abc" / "memory.limit_in_bytes", "9223372036854771712\n")

        limits, _probe = profile_limits(machine)

        assert limits.cpu_quota_millicpus == 500
        assert limits.memory_limit_bytes is None

    def test_no_control_group_is_unavailable(self, tmp_path: Path) -> None:
        limits, probe = profile_limits(_machine(tmp_path))

        assert probe.status == "unavailable"
        assert (limits.cpu_quota_millicpus, limits.memory_limit_bytes) == (None, None)


class TestMemory:
    def test_modules_from_dmidecode(self, tmp_path: Path) -> None:
        machine = _machine(tmp_path, {("dmidecode", "--type", "17"): (0, _DMIDECODE, "")})
        _write(machine.proc / "meminfo", "MemTotal:       16384 kB\nSwapTotal:    2048 kB\n")

        memory, probes = profile_memory(machine)

        assert [probe.status for probe in probes] == ["observed", "observed"]
        assert memory is not None
        assert (memory.total_bytes, memory.swap_bytes) == (16384 * 1024, 2048 * 1024)
        first, second = memory.modules
        assert (first.locator, first.size_bytes, first.memory_type) == ("DIMM_A1", 32 * 1024**3, "DDR4")
        assert (first.speed_mt_s, first.manufacturer, first.part_number) == (2933, "Samsung", "M393A4K40DB3-CWE")
        assert (second.locator, second.size_bytes) == ("DIMM_B1", 16384 * 1024**2)
        assert (second.memory_type, second.speed_mt_s, second.manufacturer, second.part_number) == (
            None,
            None,
            None,
            None,
        )

    def test_without_firmware_tables_the_modules_are_unavailable_and_nothing_is_guessed(self, tmp_path: Path) -> None:
        stderr = "/sys/firmware/dmi/tables/smbios_entry_point: Permission denied\n"
        machine = _machine(tmp_path, {("dmidecode", "--type", "17"): (1, "", stderr)})
        _write(machine.proc / "meminfo", "MemTotal:       1024 kB\n")

        memory, probes = profile_memory(machine)

        assert memory is not None
        assert memory.modules == ()
        assert probes[1].status == "unavailable"
        assert "Permission denied" in probes[1].detail

    def test_no_meminfo_is_unavailable(self, tmp_path: Path) -> None:
        memory, probes = profile_memory(_machine(tmp_path))

        assert memory is None
        assert [(probe.name, probe.status) for probe in probes] == [
            ("memory", "unavailable"),
            ("memory_modules", "unavailable"),
        ]

    def test_parse_ignores_other_tables(self) -> None:
        assert parse_dmidecode_memory("Handle 0x1\nSystem Information\n\tSize: 1 GB\n") == ()


class TestGpus:
    def _display(self, sys: Path, address: str, vendor: str, device: str, driver: str) -> None:
        directory = sys / "bus" / "pci" / "devices" / address
        _write(directory / "class", "0x030000\n")
        _write(directory / "vendor", f"0x{vendor}\n")
        _write(directory / "device", f"0x{device}\n")
        _link(directory / "driver", sys / "bus" / "pci" / "drivers" / driver)

    def test_pci_names_and_nvidia_details_are_merged_by_address(self, tmp_path: Path) -> None:
        nvidia_query = (
            "nvidia-smi",
            "--query-gpu=pci.bus_id,pci.device_id,name,memory.total,driver_version,compute_cap",
            "--format=csv,noheader,nounits",
        )
        machine = _machine(
            tmp_path,
            {
                ("lspci", "-mm", "-D"): (0, _LSPCI, ""),
                nvidia_query: (0, "00000000:01:00.0, 0x220410DE, NVIDIA GeForce RTX 3090, 24576, 550.54, 8.6\n", ""),
            },
        )
        self._display(machine.sys, "0000:00:02.0", "8086", "3e92", "i915")
        self._display(machine.sys, "0000:01:00.0", "10de", "2204", "nvidia")
        _write(machine.sys / "bus" / "pci" / "devices" / "0000:00:1f.0" / "class", "0x060100\n")

        gpus, probe = profile_gpus(machine)

        assert probe.status == "observed"
        intel, nvidia = gpus
        assert (intel.vendor, intel.model, intel.driver, intel.memory_bytes) == (
            "Intel Corporation",
            "UHD Graphics 630",
            "i915",
            None,
        )
        assert (nvidia.vendor_id, nvidia.device_id, nvidia.vendor) == ("10de", "2204", "NVIDIA Corporation")
        assert (nvidia.model, nvidia.driver, nvidia.memory_bytes) == ("NVIDIA GeForce RTX 3090", "nvidia", 24 * 1024**3)
        assert (nvidia.driver_version, nvidia.compute_capability) == ("550.54", "8.6")

    def test_an_older_driver_without_compute_capability_is_asked_again_without_it(self, tmp_path: Path) -> None:
        fields = "pci.bus_id,pci.device_id,name,memory.total,driver_version"
        machine = _machine(
            tmp_path,
            {
                ("nvidia-smi", f"--query-gpu={fields},compute_cap", "--format=csv,noheader,nounits"): (2, "", "bad"),
                ("nvidia-smi", f"--query-gpu={fields}", "--format=csv,noheader,nounits"): (
                    0,
                    "00000000:3B:00.0, 0x1DB610DE, Tesla V100, [N/A], 470.1\n",
                    "",
                ),
            },
        )

        (gpu,), probe = profile_gpus(machine)

        assert probe.status == "observed"
        assert (gpu.pci_address, gpu.model, gpu.vendor) == ("0000:3b:00.0", "Tesla V100", "NVIDIA")
        assert (gpu.memory_bytes, gpu.compute_capability) == (None, None)

    def test_no_pci_bus_and_no_driver_tool_is_unavailable(self, tmp_path: Path) -> None:
        gpus, probe = profile_gpus(_machine(tmp_path))

        assert gpus == ()
        assert probe.status == "unavailable"


class TestStorage:
    def test_only_devices_with_hardware_behind_them_are_disks(self, tmp_path: Path) -> None:
        machine = _machine(tmp_path)
        block = machine.sys / "block"
        _write(block / "nvme0n1" / "size", "1000215216\n")
        _write(block / "nvme0n1" / "queue" / "rotational", "0\n")
        _write(block / "nvme0n1" / "device" / "model", "Samsung SSD 980 PRO 1TB   \n")
        _write(block / "vda" / "size", "2048\n")
        _write(block / "vda" / "queue" / "rotational", "1\n")
        _write(block / "vda" / "device" / "vendor", "0x1af4\n")
        _write(block / "loop0" / "size", "100\n")

        disks, probe = profile_disks(machine)

        assert probe.status == "observed"
        nvme, virtio = disks
        assert (nvme.model, nvme.size_bytes, nvme.rotational, nvme.transport) == (
            "Samsung SSD 980 PRO 1TB",
            1000215216 * 512,
            False,
            "nvme",
        )
        assert (virtio.vendor, virtio.rotational, virtio.transport) == (None, True, "virtio")

    def test_the_filesystem_holding_the_ree_is_the_deepest_mount_above_it(self, tmp_path: Path) -> None:
        workspace = tmp_path / "data dir" / "ree"
        workspace.mkdir(parents=True)
        mounted = str(tmp_path / "data dir").replace(" ", "\\040")
        statvfs = os.statvfs(tmp_path)
        machine = _machine(tmp_path, statvfs=lambda _path: statvfs)
        _write(
            machine.proc / "self" / "mountinfo",
            f"22 1 8:1 / / rw - ext4 /dev/sda1 rw\n40 22 0:50 / {mounted} rw shared:1 - lustre fs@tcp:/x rw\n",
        )

        filesystem, probe = profile_filesystem(machine, workspace)

        assert probe.status == "observed"
        assert filesystem is not None
        assert (filesystem.mount_point, filesystem.filesystem_type) == (str(tmp_path / "data dir"), "lustre")
        assert filesystem.total_bytes == statvfs.f_blocks * statvfs.f_frsize


class TestNetwork:
    def test_physical_interfaces_and_their_kinds(self, tmp_path: Path) -> None:
        machine = _machine(tmp_path)
        net = machine.sys / "class" / "net"
        _write(net / "eno1" / "type", "1\n")
        _write(net / "eno1" / "speed", "10000\n")
        _link(net / "eno1" / "device" / "driver", tmp_path / "drivers" / "ixgbe")
        _write(net / "ib0" / "type", "32\n")
        _write(net / "ib0" / "speed", "-1\n")
        (net / "ib0" / "device").mkdir(parents=True)
        _write(net / "wlp2s0" / "type", "1\n")
        (net / "wlp2s0" / "wireless").mkdir(parents=True)
        (net / "wlp2s0" / "device").mkdir(parents=True)
        _write(net / "veth0" / "type", "1\n")
        _write(net / "lo" / "type", "772\n")

        interfaces, _probe = profile_network(machine)

        assert [(link.name, link.kind, link.speed_mbps, link.driver) for link in interfaces] == [
            ("eno1", "ethernet", 10000, "ixgbe"),
            ("ib0", "infiniband", None, None),
            ("wlp2s0", "wifi", None, None),
        ]


class TestObservation:
    def test_every_probe_reports_once_even_on_an_empty_machine(self, tmp_path: Path) -> None:
        observation = observe_hardware(tmp_path, _machine(tmp_path))

        assert sorted(probe.name for probe in observation.probes) == sorted(get_args(ProbeName))
        assert observation.cpu is None
        assert observation.memory is None

    def test_the_real_machine_yields_a_valid_observation(self, tmp_path: Path) -> None:
        observation = observe_hardware(tmp_path)

        assert HardwareObservation.model_validate_json(observation.model_dump_json()) == observation
        assert observation.limits.usable_cpus >= 1


class TestCycloneDx:
    _AT = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

    def _observation(self, tmp_path: Path) -> HardwareObservation:
        machine = _machine(tmp_path, {("dmidecode", "--type", "17"): (0, _DMIDECODE, "")})
        _write(machine.proc / "cpuinfo", _X86_CPUINFO)
        _write(machine.proc / "meminfo", "MemTotal: 1024 kB\n")
        return observe_hardware(tmp_path, machine)

    def test_the_document_is_the_observation_as_device_components(self, tmp_path: Path) -> None:
        document = json.loads(hbom_document(self._observation(tmp_path), observed_at=self._AT))

        assert (document["bomFormat"], document["specVersion"]) == ("CycloneDX", "1.6")
        assert document["metadata"]["timestamp"] == "2026-01-02T03:04:05Z"
        assert document["metadata"]["component"]["bom-ref"] == "host"
        refs = [component["bom-ref"] for component in document["components"]]
        assert refs == ["cpu", "memory", "memory:0", "memory:1"]
        assert all(component["type"] == "device" for component in document["components"])
        cpu = document["components"][0]
        assert cpu["manufacturer"] == {"name": "GenuineIntel"}
        properties = {entry["name"]: entry["value"] for entry in cpu["properties"]}
        assert properties["cdx:device:quantity"] == "1"
        assert properties["repo2ree:hbom:cpu:flags"] == "avx2 avx512f fpu hypervisor sse2"
        assert "repo2ree:hbom:cpu:numa_nodes" not in properties
        host = {entry["name"]: entry["value"] for entry in document["metadata"]["component"]["properties"]}
        assert host["repo2ree:hbom:probe:gpus"].startswith("unavailable: ")

    def test_the_same_observation_yields_the_same_bytes(self, tmp_path: Path) -> None:
        observation = self._observation(tmp_path)

        assert hbom_document(observation, observed_at=self._AT) == hbom_document(observation, observed_at=self._AT)
