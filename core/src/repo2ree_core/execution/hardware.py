from __future__ import annotations

from contextlib import suppress
from pathlib import Path
from uuid import uuid4

from repo2ree_core.hardware.recorded import LARGEST_RECORD, RecordError, observed_from_record
from repo2ree_ree.capture import NotCaptured
from repo2ree_ree.hardware import (
    HardwareAspect,
    HardwareComparison,
    HardwareDifference,
    HardwareObservation,
    HardwareValue,
)

RECORD_PREFIX = ".workspace-hardware-"
_UNWRITTEN = (
    "the record was not written: the workspace may not be writable where the script ran, the script may have "
    'removed it, or the activation or the launch did not hand over with exec "$@"'
)


def new_record(workspace: Path) -> Path:
    return workspace / f"{RECORD_PREFIX}{uuid4().hex}"


def read_hardware(record: Path) -> HardwareObservation | NotCaptured:
    try:
        with record.open("rb") as handle:
            raw = handle.read(LARGEST_RECORD + 1)
    except OSError:
        return NotCaptured(reason="failed", detail=_UNWRITTEN)
    finally:
        with suppress(OSError):
            record.unlink(missing_ok=True)
    if not raw:
        return NotCaptured(reason="failed", detail="the recorder wrote nothing where the script ran")
    try:
        return observed_from_record(raw)
    except (RecordError, OSError, ValueError) as exc:
        return NotCaptured(reason="failed", detail=f"the record could not be read: {exc}")


def described(observation: HardwareObservation) -> str:
    told = [observation.host.hostname or "an unnamed host"]
    if observation.host.container is not None:
        told.append(f"in {observation.host.container}")
    cpu = observation.cpu
    if cpu is not None:
        told.append(f"{cpu.model or 'a CPU'} with {cpu.logical_cpus} logical CPUs")
    told.append(f"{observation.limits.usable_cpus} usable")
    if observation.memory is not None:
        told.append(f"{observation.memory.total_bytes / 1024**3:.1f} GiB memory")
    if observation.gpus:
        models = sorted({gpu.model or gpu.vendor or f"{gpu.vendor_id}:{gpu.device_id}" for gpu in observation.gpus})
        told.append(f"{len(observation.gpus)} GPUs ({', '.join(models)})")
    return ", ".join(told)


SHOWN_DIFFERENCES = 8
_BYTES: frozenset[HardwareAspect] = frozenset({"memory_bytes", "memory_limit_bytes"})


def described_comparison(comparison: HardwareComparison | None) -> str:
    if comparison is None:
        return "not compared, one side recorded none"
    where = f"{comparison.author_host} → {comparison.reviewer_host}"
    if comparison.same:
        return f"the same as the author's ({where})"
    told = [f"{_aspect(difference.aspect)} {_value(difference)}" for difference in comparison.differences]
    shown = ", ".join(told[:SHOWN_DIFFERENCES]) + (
        f", and {len(told) - SHOWN_DIFFERENCES} more" if len(told) > SHOWN_DIFFERENCES else ""
    )
    counted = f"{len(told)} {'differs' if len(told) == 1 else 'differ'}" if told else "only the CPU flags differ"
    lines = [f"{counted} from the author's ({where})" + (f": {shown}" if told else "")]
    if comparison.cpu_flags_only_author:
        lines.append(f"the reviewer's CPU lacks {_flags(comparison.cpu_flags_only_author)}")
    if comparison.cpu_flags_only_reviewer:
        lines.append(f"the author's CPU lacks {_flags(comparison.cpu_flags_only_reviewer)}")
    return "; ".join(lines)


def _aspect(aspect: HardwareAspect) -> str:
    return aspect.replace("_bytes", "").replace("_millicpus", "").replace("_", " ")


def _value(difference: HardwareDifference) -> str:
    return f"{_shown(difference.aspect, difference.author)} → {_shown(difference.aspect, difference.reviewer)}"


def _shown(aspect: HardwareAspect, value: HardwareValue) -> str:
    if value is None:
        return "unknown"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int) and aspect in _BYTES:
        return f"{value / 1024**3:.1f} GiB"
    if isinstance(value, int) and aspect == "cpu_quota_millicpus":
        return f"{value / 1000:g} CPUs"
    return str(value)


def _flags(flags: tuple[str, ...]) -> str:
    shown = " ".join(flags[:SHOWN_DIFFERENCES])
    return shown + (f" and {len(flags) - SHOWN_DIFFERENCES} more" if len(flags) > SHOWN_DIFFERENCES else "")
