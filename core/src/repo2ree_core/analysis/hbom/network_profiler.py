from __future__ import annotations

from pathlib import Path

from repo2ree_core.analysis.hbom.profiler_utils import Machine, link_name, read_optional_int
from repo2ree_ree.hardware import NetworkKind, ObservedNetworkInterface, Probe


def profile_network(machine: Machine) -> tuple[tuple[ObservedNetworkInterface, ...], Probe]:
    root = machine.sys / "class" / "net"
    source = f"{root} (interfaces with hardware behind them)"
    try:
        interfaces = sorted(root.iterdir())
    except OSError:
        return (), Probe(name="network", status="unavailable", source=source, detail="no interfaces are visible")
    found = tuple(interface for path in interfaces if (interface := _interface(path)) is not None)
    return found, Probe(name="network", status="observed", source=source)


def _interface(path: Path) -> ObservedNetworkInterface | None:
    if not (path / "device").exists():
        return None
    speed = read_optional_int(path / "speed")
    return ObservedNetworkInterface(
        name=path.name,
        kind=_kind(path),
        speed_mbps=speed if speed and speed > 0 else None,
        driver=link_name(path / "device" / "driver"),
    )


def _kind(path: Path) -> NetworkKind:
    if (path / "wireless").exists() or (path / "phy80211").exists():
        return "wifi"
    match read_optional_int(path / "type"):
        case 1:
            return "ethernet"
        case 32:
            return "infiniband"
        case _:
            return "other"
