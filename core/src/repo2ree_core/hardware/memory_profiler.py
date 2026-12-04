from __future__ import annotations

import re
from typing import get_args

from repo2ree_core.hardware.profiler_utils import Machine, first_line, present, read_optional_text
from repo2ree_ree.hardware import MemoryType, ObservedMemory, ObservedMemoryModule, Probe

_MEMORY_TYPES: dict[str, MemoryType] = {name: name for name in get_args(MemoryType)}
_SIZE = re.compile(r"^(\d+)\s*(bytes|kB|KB|MB|GB|TB)$")
_SPEED = re.compile(r"^(\d+)\s*(MT/s|MHz)$")
_UNITS = {"bytes": 1, "kB": 1024, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}
_PLACEHOLDERS = frozenset({"", "unknown", "not specified", "not provided", "none", "undefined"})
DMIDECODE = ("dmidecode", "--type", "17")


def profile_memory(machine: Machine) -> tuple[ObservedMemory | None, list[Probe]]:
    meminfo = machine.proc / "meminfo"
    fields = _meminfo(read_optional_text(meminfo))
    modules, modules_probe = _modules(machine)
    if "MemTotal" not in fields:
        probe = Probe(name="memory", status="unavailable", source=str(meminfo), detail="no MemTotal line")
        return None, [probe, modules_probe]
    memory = ObservedMemory(
        total_bytes=fields["MemTotal"],
        swap_bytes=fields.get("SwapTotal", 0),
        modules=modules,
    )
    return memory, [Probe(name="memory", status="observed", source=str(meminfo)), modules_probe]


def _meminfo(text: str) -> dict[str, int]:
    fields: dict[str, int] = {}
    for line in text.splitlines():
        key, _, value = line.partition(":")
        parts = value.split()
        if parts and parts[0].isdigit():
            fields[key.strip()] = int(parts[0]) * (1024 if parts[1:] == ["kB"] else 1)
    return fields


def _modules(machine: Machine) -> tuple[tuple[ObservedMemoryModule, ...], Probe]:
    source = " ".join(DMIDECODE)
    completed = machine.run(*DMIDECODE)
    if completed is None:
        return (), Probe(
            name="memory_modules",
            status="unavailable",
            source=source,
            detail="dmidecode is not installed or did not start",
        )
    if completed.returncode != 0:
        detail = first_line(completed.err) or f"exit {completed.returncode}"
        return (), Probe(name="memory_modules", status="unavailable", source=source, detail=detail)
    return parse_dmidecode_memory(completed.out), Probe(name="memory_modules", status="observed", source=source)


def parse_dmidecode_memory(text: str) -> tuple[ObservedMemoryModule, ...]:
    modules: list[ObservedMemoryModule] = []
    for block in text.split("\n\n"):
        lines = [line.strip() for line in block.splitlines()]
        if "Memory Device" not in lines:
            continue
        fields = {key.strip(): value.strip() for key, _, value in (line.partition(":") for line in lines) if value}
        size = _size(fields.get("Size", ""))
        if size is None:
            continue
        modules.append(
            ObservedMemoryModule(
                locator=present(fields.get("Locator")) or f"module {len(modules)}",
                size_bytes=size,
                memory_type=_MEMORY_TYPES.get(fields.get("Type", "")),
                speed_mt_s=_speed(fields.get("Configured Memory Speed") or fields.get("Configured Clock Speed"))
                or _speed(fields.get("Speed")),
                manufacturer=_named(fields.get("Manufacturer")),
                part_number=_named(fields.get("Part Number")),
            )
        )
    return tuple(modules)


def _size(text: str) -> int | None:
    match = _SIZE.match(text)
    if match is None or int(match.group(1)) == 0:
        return None
    return int(match.group(1)) * _UNITS[match.group(2)]


def _speed(text: str | None) -> int | None:
    match = _SPEED.match(text or "")
    return int(match.group(1)) if match and int(match.group(1)) > 0 else None


def _named(text: str | None) -> str | None:
    value = (text or "").strip()
    return None if value.lower() in _PLACEHOLDERS else value
