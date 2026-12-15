from __future__ import annotations

import time
from pathlib import PurePosixPath

from repo2ree_core.bundle.seal import BundleProgress, BundleSealCanceledError, seal_ree
from repo2ree_core.domain.ree.transitions import ReePreconditionError
from repo2ree_core.failures import failed_from_exception
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.layout import ARTIFACTS_DIRNAME, RESULTS_DIRNAME, ReeLayout
from repo2ree_core.processes import CancelCheck
from repo2ree_core.time_utils import utc_now_instant
from repo2ree_core.workspace.attempt import environment_file, links_outside
from repo2ree_protocol.command import SealReeArgs
from repo2ree_protocol.frames import LogSink
from repo2ree_protocol.outputs import SealOutputs
from repo2ree_protocol.result import ActionResult
from repo2ree_ree.model import Ree


def _format_bytes(value: int) -> str:
    amount = float(value)
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    for unit in units:
        if amount < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{value} B"
            return f"{amount:.1f} {unit}"
        amount /= 1024
    raise AssertionError("unreachable")  # pragma: no cover


class _ProgressLogger:
    def __init__(self, log: LogSink) -> None:
        self._log = log
        self._last_phase: str | None = None
        self._last_percent = -5
        self._last_at = 0.0
        self._reported_complete = False

    def __call__(self, update: BundleProgress) -> None:
        now = time.monotonic()
        percent = 100 if update.bytes_total == 0 else update.bytes_processed * 100 // update.bytes_total
        phase_changed = update.phase != self._last_phase
        due = (
            phase_changed
            or percent >= self._last_percent + 25
            or now >= self._last_at + 15
            or (
                not self._reported_complete
                and update.bytes_processed == update.bytes_total
                and update.entries_processed == update.entries_total
            )
        )
        if not due:
            return

        if update.phase == "writing":
            message = (
                f"Preparing sealed artifacts: {_format_bytes(update.bytes_processed)} / "
                f"{_format_bytes(update.bytes_total)} "
                f"({percent}%), {update.entries_processed}/{update.entries_total} entries"
            )
        elif update.phase == "manifest":
            message = "Writing sealed manifest"
        else:
            message = "Publishing sealed repository state"
        self._log("system", "info", message)
        self._last_phase = update.phase
        self._last_percent = percent
        self._last_at = now
        self._reported_complete = (
            update.bytes_processed == update.bytes_total and update.entries_processed == update.entries_total
        )


def handle_seal_ree(
    args: SealReeArgs,
    *,
    layout: ReeLayout,
    log: LogSink,
    is_canceled: CancelCheck,
) -> ActionResult:

    store = ReeDirectory(layout)
    ree = store.read_ree() if store.manifest_exists() else None
    if ree is not None and ree.seal is not None:
        if not _sealed_as_asked(layout, ree, args):
            return ActionResult.failed("precondition", "the REE is sealed already, with other inclusions than these")
        log("system", "info", f"the REE is sealed already as asked: {ree.seal.ree_digest}")
        entries = ree.subject.contents.entries
        outputs = SealOutputs(
            sealed_at=ree.seal.sealed_at,
            ree_digest=ree.seal.ree_digest,
            input_bytes=sum(entry.size for entry in entries),
            entry_count=len(entries),
        )
        return ActionResult(status="succeeded", exit_code=0, outputs=outputs.model_dump(mode="json"))
    try:
        outputs = seal_ree(
            layout,
            source_included=args.source_included,
            experiment_environment_included=args.experiment_environment_included,
            results_included=args.results_included,
            working_environment_included=args.working_environment_included,
            sealed_at=utc_now_instant(),
            progress=_ProgressLogger(log),
            is_canceled=is_canceled,
        )
    except BundleSealCanceledError:
        log("system", "warn", "REE sealing canceled")
        return ActionResult(status="canceled")
    except ReePreconditionError as exc:
        log("system", "error", f"seal_ree refused: {exc}")
        return ActionResult.failed("precondition", str(exc))
    except Exception as exc:
        log("system", "error", f"seal_ree failed: {exc}")
        return failed_from_exception(exc, f"seal_ree failed: {exc}")

    log(
        "system",
        "info",
        f"REE sealed: {outputs.ree_digest} ({_format_bytes(outputs.input_bytes)}, {outputs.entry_count} entries)",
    )
    declared = ree.subject.definition.experiment_environment.artifact_path if ree is not None else None
    if args.experiment_environment_included and declared:
        packed = environment_file(layout, str(declared))
        if packed.is_file() and (outside := links_outside(packed)):
            log(
                "system",
                "warn",
                f"the sealed experiment environment links to {len(outside)} path(s) outside itself, such as "
                f"{outside[0][0]} → {outside[0][1]}: it runs only on a machine that has them",
            )
    return ActionResult(status="succeeded", exit_code=0, outputs=outputs.model_dump(mode="json"))


def _sealed_as_asked(layout: ReeLayout, ree: Ree, args: SealReeArgs) -> bool:
    sealed = {str(path) for path in ree.subject.capture.lfs_paths}
    snapshot = layout.snapshot_archive.relative_to(layout.root).as_posix()
    declared = ree.subject.definition.experiment_environment.artifact_path
    environment = f"{ARTIFACTS_DIRNAME}/{PurePosixPath(str(declared)).name}" if declared else None
    frozen = layout.root_archive.relative_to(layout.root).as_posix()
    return (
        (snapshot in sealed) == args.source_included
        and (frozen in sealed)
        == (args.working_environment_included and ree.subject.receipts.freeze_working_environment is not None)
        and (environment in sealed if environment else False)
        == (args.experiment_environment_included and bool(environment))
        and any(path.startswith(f"{RESULTS_DIRNAME}/") for path in sealed)
        == (args.results_included and any(layout.results.rglob("*")))
    )
