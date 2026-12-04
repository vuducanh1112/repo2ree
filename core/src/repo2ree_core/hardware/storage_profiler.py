from __future__ import annotations

from pathlib import Path

from repo2ree_core.hardware.profiler_utils import Machine, present, read_optional_int, read_optional_text
from repo2ree_ree.hardware import ObservedDisk, ObservedFilesystem, Probe

_SECTOR_BYTES = 512
_TRANSPORT_BY_PREFIX = (("nvme", "nvme"), ("mmcblk", "mmc"), ("vd", "virtio"), ("xvd", "xen"))


def profile_disks(machine: Machine) -> tuple[tuple[ObservedDisk, ...], Probe]:
    root = machine.sys / "block"
    source = f"{root} (devices with hardware behind them)"
    try:
        devices = sorted(root.iterdir())
    except OSError:
        return (), Probe(name="disks", status="unavailable", source=source, detail="no block devices are visible")
    disks = tuple(disk for device in devices if (disk := _disk(device)) is not None)
    return disks, Probe(name="disks", status="observed", source=source)


def _disk(device: Path) -> ObservedDisk | None:
    if not (device / "device").exists():
        return None
    sectors = read_optional_int(device / "size")
    rotational = read_optional_int(device / "queue" / "rotational")
    return ObservedDisk(
        name=device.name,
        model=present(read_optional_text(device / "device" / "model")),
        vendor=_vendor_name(read_optional_text(device / "device" / "vendor")),
        size_bytes=max(sectors or 0, 0) * _SECTOR_BYTES,
        rotational=None if rotational is None else rotational == 1,
        transport=next((name for prefix, name in _TRANSPORT_BY_PREFIX if device.name.startswith(prefix)), None),
    )


def _vendor_name(text: str) -> str | None:
    return None if text.lower().startswith("0x") else present(text)


def profile_filesystem(machine: Machine, workspace: Path) -> tuple[ObservedFilesystem | None, Probe]:
    mountinfo = machine.proc / "self" / "mountinfo"
    source = f"statvfs, {mountinfo}"
    mount = _mount_of(read_optional_text(mountinfo), machine.realpath(workspace))
    try:
        stats = machine.statvfs(workspace)
    except OSError as exc:
        return None, Probe(name="filesystem", status="failed", source=source, detail=str(exc))
    if mount is None:
        return None, Probe(name="filesystem", status="unavailable", source=source, detail="no mount holds the REE")
    mount_point, filesystem_type = mount
    return ObservedFilesystem(
        mount_point=mount_point,
        filesystem_type=filesystem_type,
        total_bytes=stats.f_blocks * stats.f_frsize,
        available_bytes=stats.f_bavail * stats.f_frsize,
    ), Probe(name="filesystem", status="observed", source=source)


def _mount_of(mountinfo: str, path: Path) -> tuple[str, str] | None:
    best: tuple[str, str] | None = None
    for line in mountinfo.splitlines():
        before, separator, after = line.partition(" - ")
        fields, tail = before.split(), after.split()
        if not separator or len(fields) < 5 or not tail:
            continue
        mount_point = _unescape(fields[4])
        if not path.is_relative_to(mount_point):
            continue
        if best is None or len(mount_point) >= len(best[0]):
            best = (mount_point, tail[0])
    return best


def _unescape(field: str) -> str:
    return field.replace("\\040", " ").replace("\\011", "\t").replace("\\012", "\n").replace("\\134", "\\")
