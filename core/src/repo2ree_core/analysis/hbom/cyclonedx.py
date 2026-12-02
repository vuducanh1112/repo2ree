from __future__ import annotations

import json
import uuid
from importlib.metadata import PackageNotFoundError, version
from typing import Any

from repo2ree_ree.hardware import HardwareObservation, ObservedCache
from repo2ree_ree.primitives import UtcInstant

HBOM_FORMAT = "cyclonedx-json"
SPEC_VERSION = "1.6"
_NAMESPACE = "repo2ree:hbom"
_SERIAL_NAMESPACE = uuid.UUID("5b0f2f4e-6c39-4d38-9a43-2f1d8f7e6a10")

Property = tuple[str, object]


def hbom_document(observation: HardwareObservation, *, observed_at: UtcInstant) -> bytes:
    timestamp = observed_at.isoformat().replace("+00:00", "Z")
    body = observation.model_dump_json()
    document: dict[str, Any] = {
        "bomFormat": "CycloneDX",
        "specVersion": SPEC_VERSION,
        "serialNumber": f"urn:uuid:{uuid.uuid5(_SERIAL_NAMESPACE, timestamp + body)}",
        "version": 1,
        "metadata": {
            "timestamp": timestamp,
            "tools": {"components": [{"type": "application", "name": "repo2ree", "version": _tool_version()}]},
            "component": _host(observation),
        },
        "components": [
            *_cpu(observation),
            *_memory(observation),
            *_gpus(observation),
            *_disks(observation),
            *_network(observation),
        ],
    }
    return (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode()


def _tool_version() -> str:
    try:
        return version("repo2ree-core")
    except PackageNotFoundError:
        return "unknown"


def _component(ref: str, name: str, manufacturer: str | None, properties: list[Property]) -> dict[str, Any]:
    component: dict[str, Any] = {"type": "device", "bom-ref": ref, "name": name}
    if manufacturer:
        component["manufacturer"] = {"name": manufacturer}
    rendered = [{"name": key, "value": _value(value)} for key, value in properties if value is not None]
    if rendered:
        component["properties"] = rendered
    return component


def _value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, tuple):
        return " ".join(str(item) for item in value)
    return str(value)


def _host(observation: HardwareObservation) -> dict[str, Any]:
    host, limits, filesystem = observation.host, observation.limits, observation.filesystem
    properties: list[Property] = [
        (f"{_NAMESPACE}:host:hostname", host.hostname),
        (f"{_NAMESPACE}:host:os", host.os),
        (f"{_NAMESPACE}:host:kernel", host.kernel),
        (f"{_NAMESPACE}:host:architecture", host.architecture),
        (f"{_NAMESPACE}:host:hypervisor", host.hypervisor),
        (f"{_NAMESPACE}:host:container", host.container),
        (f"{_NAMESPACE}:limits:usable_cpus", limits.usable_cpus),
        (f"{_NAMESPACE}:limits:cpu_quota_millicpus", limits.cpu_quota_millicpus),
        (f"{_NAMESPACE}:limits:memory_limit_bytes", limits.memory_limit_bytes),
    ]
    if filesystem is not None:
        properties += [
            (f"{_NAMESPACE}:filesystem:mount_point", filesystem.mount_point),
            (f"{_NAMESPACE}:filesystem:type", filesystem.filesystem_type),
            (f"{_NAMESPACE}:filesystem:total_bytes", filesystem.total_bytes),
            (f"{_NAMESPACE}:filesystem:available_bytes", filesystem.available_bytes),
        ]
    properties += [
        (f"{_NAMESPACE}:probe:{probe.name}", f"{probe.status}: {probe.detail}" if probe.detail else probe.status)
        for probe in observation.probes
    ]
    return _component("host", host.system_product or host.hostname or "host", host.system_vendor, properties)


def _cpu(observation: HardwareObservation) -> list[dict[str, Any]]:
    cpu = observation.cpu
    if cpu is None:
        return []
    properties: list[Property] = [
        ("cdx:device:quantity", cpu.sockets),
        (f"{_NAMESPACE}:cpu:identification", cpu.identification),
        (f"{_NAMESPACE}:cpu:cores", cpu.cores),
        (f"{_NAMESPACE}:cpu:logical_cpus", cpu.logical_cpus),
        (f"{_NAMESPACE}:cpu:numa_nodes", cpu.numa_nodes),
        (f"{_NAMESPACE}:cpu:max_frequency_khz", cpu.max_frequency_khz),
        (f"{_NAMESPACE}:cpu:microcode", cpu.microcode),
        (f"{_NAMESPACE}:cpu:flags", cpu.flags or None),
        *(item for cache in cpu.caches for item in _cache(cache)),
    ]
    return [_component("cpu", cpu.model or "CPU", cpu.vendor, properties)]


def _cache(cache: ObservedCache) -> list[Property]:
    prefix = f"{_NAMESPACE}:cpu:cache:l{cache.level}:{cache.kind}"
    return [(f"{prefix}:size_bytes", cache.size_bytes), (f"{prefix}:instances", cache.instances)]


def _memory(observation: HardwareObservation) -> list[dict[str, Any]]:
    memory = observation.memory
    if memory is None:
        return []
    total = _component(
        "memory",
        "memory",
        None,
        [
            (f"{_NAMESPACE}:memory:total_bytes", memory.total_bytes),
            (f"{_NAMESPACE}:memory:swap_bytes", memory.swap_bytes),
        ],
    )
    modules = [
        _component(
            f"memory:{index}",
            module.part_number or module.locator,
            module.manufacturer,
            [
                (f"{_NAMESPACE}:memory:locator", module.locator),
                (f"{_NAMESPACE}:memory:size_bytes", module.size_bytes),
                (f"{_NAMESPACE}:memory:type", module.memory_type),
                (f"{_NAMESPACE}:memory:speed_mt_s", module.speed_mt_s),
            ],
        )
        for index, module in enumerate(memory.modules)
    ]
    return [total, *modules]


def _gpus(observation: HardwareObservation) -> list[dict[str, Any]]:
    return [
        _component(
            f"gpu:{gpu.pci_address}",
            gpu.model or f"PCI {gpu.vendor_id}:{gpu.device_id}",
            gpu.vendor,
            [
                (f"{_NAMESPACE}:gpu:pci_address", gpu.pci_address),
                (f"{_NAMESPACE}:gpu:pci_id", f"{gpu.vendor_id}:{gpu.device_id}"),
                (f"{_NAMESPACE}:gpu:driver", gpu.driver),
                (f"{_NAMESPACE}:gpu:driver_version", gpu.driver_version),
                (f"{_NAMESPACE}:gpu:memory_bytes", gpu.memory_bytes),
                (f"{_NAMESPACE}:gpu:compute_capability", gpu.compute_capability),
            ],
        )
        for gpu in observation.gpus
    ]


def _disks(observation: HardwareObservation) -> list[dict[str, Any]]:
    return [
        _component(
            f"disk:{disk.name}",
            disk.model or disk.name,
            disk.vendor,
            [
                (f"{_NAMESPACE}:disk:device", disk.name),
                (f"{_NAMESPACE}:disk:size_bytes", disk.size_bytes),
                (f"{_NAMESPACE}:disk:rotational", disk.rotational),
                (f"{_NAMESPACE}:disk:transport", disk.transport),
            ],
        )
        for disk in observation.disks
    ]


def _network(observation: HardwareObservation) -> list[dict[str, Any]]:
    return [
        _component(
            f"network:{interface.name}",
            interface.name,
            None,
            [
                (f"{_NAMESPACE}:network:kind", interface.kind),
                (f"{_NAMESPACE}:network:speed_mbps", interface.speed_mbps),
                (f"{_NAMESPACE}:network:driver", interface.driver),
            ],
        )
        for interface in observation.network
    ]
