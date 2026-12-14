from __future__ import annotations

import shlex
from dataclasses import dataclass

from repo2ree_core.hardware.profiler_utils import Machine, link_name, present, read_optional_text
from repo2ree_ree.hardware import ObservedDisplayAdapter, ObservedGpu, Probe

_DISPLAY_CLASS = "0x03"
_SCREEN_ONLY_VENDORS = frozenset({"1234", "1013", "1b36", "1af4", "15ad", "80ee", "1414", "5333", "1a03", "102b"})
_NVIDIA_FIELDS = ("pci.bus_id", "pci.device_id", "name", "memory.total", "driver_version")
LSPCI = ("lspci", "-mm", "-D")
NVIDIA_QUERIES = tuple(
    ("nvidia-smi", f"--query-gpu={','.join(fields)}", "--format=csv,noheader,nounits")
    for fields in ((*_NVIDIA_FIELDS, "compute_cap"), _NVIDIA_FIELDS)
)


@dataclass(frozen=True)
class _NvidiaGpu:
    pci_address: str
    vendor_id: str
    device_id: str
    name: str | None
    memory_bytes: int | None
    driver_version: str | None
    compute_capability: str | None


def profile_gpus(machine: Machine) -> tuple[tuple[ObservedGpu, ...], tuple[ObservedDisplayAdapter, ...], Probe]:
    pci = machine.sys / "bus" / "pci" / "devices"
    source = f"{pci}, lspci, nvidia-smi"
    found = _pci_displays(machine)
    names = _lspci_names(machine) if found else {}
    for address, (vendor, model) in names.items():
        if address in found:
            found[address] = _named(found[address], vendor, model)
    for gpu in _nvidia(machine):
        known = found.get(gpu.pci_address)
        found[gpu.pci_address] = ObservedGpu(
            pci_address=gpu.pci_address,
            vendor_id=gpu.vendor_id,
            device_id=gpu.device_id,
            vendor=known.vendor if known and known.vendor else "NVIDIA",
            model=gpu.name or (known.model if known else None),
            driver=known.driver if known else None,
            memory_bytes=gpu.memory_bytes,
            driver_version=gpu.driver_version,
            compute_capability=gpu.compute_capability,
        )
    computing = {
        address for address, gpu in found.items() if gpu.driver_version or gpu.vendor_id not in _SCREEN_ONLY_VENDORS
    }
    gpus = tuple(found[address] for address in sorted(computing))
    adapters = tuple(_adapter(found[address]) for address in sorted(found.keys() - computing))
    if not pci.is_dir() and not found:
        return (), (), Probe(name="gpus", status="unavailable", source=source, detail="no PCI devices are visible")
    return gpus, adapters, Probe(name="gpus", status="observed", source=source)


def _adapter(gpu: ObservedGpu) -> ObservedDisplayAdapter:
    return ObservedDisplayAdapter(
        pci_address=gpu.pci_address,
        vendor_id=gpu.vendor_id,
        device_id=gpu.device_id,
        vendor=gpu.vendor,
        model=gpu.model,
        driver=gpu.driver,
    )


def _named(gpu: ObservedGpu, vendor: str | None, model: str | None) -> ObservedGpu:
    return gpu.model_copy(update={"vendor": vendor or gpu.vendor, "model": model or gpu.model})


def _pci_displays(machine: Machine) -> dict[str, ObservedGpu]:
    root = machine.sys / "bus" / "pci" / "devices"
    try:
        devices = sorted(root.iterdir())
    except OSError:
        return {}
    found: dict[str, ObservedGpu] = {}
    for device in devices:
        if not read_optional_text(device / "class").startswith(_DISPLAY_CLASS):
            continue
        vendor_id = _hex_id(read_optional_text(device / "vendor"))
        device_id = _hex_id(read_optional_text(device / "device"))
        if vendor_id is None or device_id is None:
            continue
        found[device.name] = ObservedGpu(
            pci_address=device.name,
            vendor_id=vendor_id,
            device_id=device_id,
            driver=link_name(device / "driver"),
        )
    return found


def _hex_id(text: str) -> str | None:
    value = text.lower().removeprefix("0x")
    return value if len(value) == 4 and all(char in "0123456789abcdef" for char in value) else None


def _lspci_names(machine: Machine) -> dict[str, tuple[str | None, str | None]]:
    completed = machine.run(*LSPCI)
    if completed is None or completed.returncode != 0:
        return {}
    return parse_lspci_mm(completed.out)


def parse_lspci_mm(stdout: str) -> dict[str, tuple[str | None, str | None]]:
    names: dict[str, tuple[str | None, str | None]] = {}
    for line in stdout.splitlines():
        try:
            fields = shlex.split(line)
        except ValueError:
            continue
        if len(fields) >= 4:
            names[fields[0].lower()] = (present(fields[2]), present(fields[3]))
    return names


def _nvidia(machine: Machine) -> list[_NvidiaGpu]:
    for query in NVIDIA_QUERIES:
        completed = machine.run(*query)
        if completed is None:
            return []
        if completed.returncode == 0:
            return parse_nvidia_smi(completed.out)
    return []


def parse_nvidia_smi(stdout: str) -> list[_NvidiaGpu]:
    gpus: list[_NvidiaGpu] = []
    for line in stdout.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < len(_NVIDIA_FIELDS):
            continue
        bus_id, pci_id, name, memory_mib, driver = parts[:5]
        combined = pci_id.lower().removeprefix("0x")
        if len(combined) != 8 or len(bus_id) < 12:
            continue
        gpus.append(
            _NvidiaGpu(
                pci_address=bus_id.lower()[-12:],
                device_id=combined[:4],
                vendor_id=combined[4:],
                name=_known(name),
                memory_bytes=int(memory_mib) * 1024 * 1024 if memory_mib.isdigit() else None,
                driver_version=_known(driver),
                compute_capability=_known(parts[5]) if len(parts) > 5 else None,
            )
        )
    return gpus


def _known(value: str) -> str | None:
    return None if value.strip() in ("", "[N/A]", "N/A", "[Not Supported]") else value.strip()
