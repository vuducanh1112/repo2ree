from __future__ import annotations

from repo2ree_core.analysis.hbom.profiler_utils import Machine, present, read_optional_text
from repo2ree_ree.hardware import ContainerMarker, ObservedHost, Probe

_X86 = frozenset({"x86_64", "amd64", "i386", "i686"})


def profile_host(machine: Machine, cpu_flags: tuple[str, ...] | None) -> tuple[ObservedHost, Probe]:
    architecture = machine.architecture()
    dmi = machine.sys / "class" / "dmi" / "id"
    host = ObservedHost(
        hostname=machine.hostname(),
        os=_os_name(machine),
        kernel=machine.kernel(),
        architecture=architecture or "unknown",
        system_vendor=present(read_optional_text(dmi / "sys_vendor")),
        system_product=present(read_optional_text(dmi / "product_name")),
        hypervisor="hypervisor" in cpu_flags if cpu_flags is not None and architecture in _X86 else None,
        container=_container(machine),
    )
    return host, Probe(name="host", status="observed", source=f"uname, /etc/os-release, {dmi}")


def _os_name(machine: Machine) -> str | None:
    for line in read_optional_text(machine.root / "etc" / "os-release").splitlines():
        if line.startswith("PRETTY_NAME="):
            return present(line.partition("=")[2].strip().strip('"'))
    return None


def _container(machine: Machine) -> ContainerMarker | None:
    if "APPTAINER_CONTAINER" in machine.environ or "SINGULARITY_CONTAINER" in machine.environ:
        return "apptainer"
    if (machine.root / "run" / ".containerenv").exists():
        return "podman"
    if (machine.root / ".dockerenv").exists():
        return "docker"
    return None
