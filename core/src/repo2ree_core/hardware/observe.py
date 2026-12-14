from __future__ import annotations

from pathlib import Path

from repo2ree_core.hardware.cpu_profiler import profile_cpu
from repo2ree_core.hardware.gpu_profiler import profile_gpus
from repo2ree_core.hardware.host_profiler import profile_host
from repo2ree_core.hardware.limits_profiler import profile_limits
from repo2ree_core.hardware.memory_profiler import profile_memory
from repo2ree_core.hardware.network_profiler import profile_network
from repo2ree_core.hardware.profiler_utils import Machine
from repo2ree_core.hardware.storage_profiler import profile_disks, profile_filesystem
from repo2ree_ree.hardware import HardwareObservation
from repo2ree_telemetry.bootstrap import get_tracer

tracer = get_tracer(__name__)


def observe_hardware(workspace: Path, machine: Machine | None = None) -> HardwareObservation:
    machine = machine or Machine()
    with tracer.start_as_current_span("hbom.observe"):
        cpu, cpu_probe = profile_cpu(machine)
        host, host_probe = profile_host(machine, cpu.flags if cpu else None)
        limits, limits_probe = profile_limits(machine)
        memory, memory_probes = profile_memory(machine)
        with tracer.start_as_current_span("hbom.profile_gpu"):
            gpus, display_adapters, gpus_probe = profile_gpus(machine)
        disks, disks_probe = profile_disks(machine)
        filesystem, filesystem_probe = profile_filesystem(machine, workspace)
        network, network_probe = profile_network(machine)

    return HardwareObservation(
        host=host,
        cpu=cpu,
        limits=limits,
        memory=memory,
        gpus=gpus,
        display_adapters=display_adapters,
        disks=disks,
        filesystem=filesystem,
        network=network,
        probes=(
            host_probe,
            cpu_probe,
            limits_probe,
            *memory_probes,
            gpus_probe,
            disks_probe,
            filesystem_probe,
            network_probe,
        ),
    )
