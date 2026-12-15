from __future__ import annotations

import platform
import shutil
from collections.abc import Iterator
from pathlib import Path

from repo2ree_core.digests import digest_file
from repo2ree_core.domain.ree.audit import audit, frozen_step_label, frozen_steps
from repo2ree_core.domain.ree.envelope import receipt_envelope
from repo2ree_core.domain.ree.transitions import ReePreconditionError, commit_receipt, revision_of
from repo2ree_core.failures import failed_from_exception
from repo2ree_core.freezing.kernels import ARCHITECTURES, CurlArchive, lookup_kernel, steps_kernel
from repo2ree_core.freezing.packer import FreezeCanceledError, Frozen, freeze
from repo2ree_core.freezing.sources import Resolution
from repo2ree_core.operations.stage import live_root
from repo2ree_core.operations.steps.working_environment import observed_here
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.files import publish_atomic, staging_path, write_atomic
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_core.persistence.repository import ReeRevisionConflictError, load_ree, save_ree
from repo2ree_core.processes import CancelCheck
from repo2ree_core.time_utils import OperationTimer, format_duration_ms
from repo2ree_protocol.audit import StepAudit
from repo2ree_protocol.command import FreezeWorkingEnvironmentArgs
from repo2ree_protocol.frames import LogSink
from repo2ree_protocol.outputs import FreezeWorkingEnvironmentOutputs
from repo2ree_protocol.result import ActionResult
from repo2ree_ree.environment import EnvironmentObservation, ObservedKernel, ObservedSoftware
from repo2ree_ree.frozen import KernelLookup, PublishedKernel, UnpublishedReason
from repo2ree_ree.model import Ree, ReeReceipts
from repo2ree_ree.receipt import (
    ActivateExperimentEnvironmentReceipt,
    FreezeWorkingEnvironmentReceipt,
    FrozenArch,
    FrozenStep,
    RunExperimentReceipt,
)
from repo2ree_ree.tracing import FileAccessListing

_TURN_ON = (
    "to freeze only what the steps used, turn on the file_access capture "
    "(`ree patch-ree-definition --turn-on-capture file_access`) and run the steps again"
)


def _relative(layout: ReeLayout, path: Path) -> str:
    return path.relative_to(layout.root).as_posix()


def _outputs(layout: ReeLayout, receipt: FreezeWorkingEnvironmentReceipt) -> dict[str, object]:
    return FreezeWorkingEnvironmentOutputs(
        root_relative_path=_relative(layout, layout.root_archive),
        manifest_relative_path=_relative(layout, layout.root_manifest),
        receipt=receipt,
    ).model_dump(mode="json", exclude_none=True)


_UNPUBLISHED: dict[UnpublishedReason, str] = {
    "not_observed": "the steps recorded no kernel",
    "unknown_distribution": "no archive this freeze knows publishes it",
    "not_published": "its distribution's archive does not hold it",
    "archive_unreachable": "its distribution's archive could not be asked",
}


def _tell_kernel(kernel: KernelLookup, log: LogSink) -> None:
    if isinstance(kernel, PublishedKernel):
        packages = ", ".join(f"{one.name} {one.version}" for one in kernel.packages)
        log("system", "info", f"the kernel {kernel.release} is published by {kernel.distribution}: {packages}")
        return
    release = kernel.release or "the steps ran on"
    log(
        "system",
        "warn",
        f"the kernel {release} cannot be looked up: {_UNPUBLISHED[kernel.reason]}; "
        "a review cannot boot this frozen working environment",
    )


_ARCHES: dict[str, FrozenArch] = {"x86_64": "x86_64", "aarch64": "aarch64"}


def _arch() -> FrozenArch:
    arch = _ARCHES.get(platform.machine())
    if arch is None:
        raise ReePreconditionError(f"a working environment on {platform.machine()} cannot boot as a virtual machine")
    return arch


def _current_receipt(layout: ReeLayout, ree: Ree) -> FreezeWorkingEnvironmentReceipt | None:
    receipt = ree.subject.receipts.freeze_working_environment
    if receipt is None or audit(ree).freeze_working_environment.evidence != "current":
        return None
    held = layout.root_archive.is_file() and layout.root_manifest.is_file()
    if not held or digest_file(layout.root_manifest) != receipt.manifest_digest:
        return None
    return receipt if digest_file(layout.root_archive) == receipt.root_digest else None


def _receipt_of(
    receipts: ReeReceipts, step: FrozenStep
) -> tuple[EnvironmentObservation, ActivateExperimentEnvironmentReceipt | RunExperimentReceipt | None]:
    match step.step:
        case "check_working_environment" if receipts.check_working_environment:
            return receipts.check_working_environment.working_environment, None
        case "build_experiment_environment" if receipts.build_experiment_environment:
            return receipts.build_experiment_environment.working_environment, None
        case "activate_experiment_environment" if receipts.activate_experiment_environment:
            activation = receipts.activate_experiment_environment
            return activation.working_environment, activation
        case "run_experiment" if step.experiment_name in receipts.experiments:
            experiment = receipts.experiments[str(step.experiment_name)]
            return experiment.working_environment, experiment
        case "verify_experiment" if step.experiment_name in receipts.verifications:
            return receipts.verifications[str(step.experiment_name)].working_environment, None
    raise ReePreconditionError(f"the {frozen_step_label(step)} has no receipt")


def _standing(ree: Ree, step: FrozenStep) -> StepAudit:
    report = audit(ree)
    match step.step:
        case "run_experiment" | "verify_experiment":
            experiment = next(item for item in report.experiments if item.name == step.experiment_name)
            return experiment.run if step.step == "run_experiment" else experiment.verify
        case "check_working_environment":
            return report.check_working_environment
        case "build_experiment_environment":
            return report.build_experiment_environment
        case "activate_experiment_environment":
            return report.activate_experiment_environment


def _sboms(layout: ReeLayout, observed: Iterator[EnvironmentObservation]) -> tuple[Path, ...]:
    software = (environment.software for environment in observed)
    digests = sorted({one.sbom_digest for one in software if isinstance(one, ObservedSoftware)})
    return tuple(path for digest in digests if (path := layout.environment_sbom(digest)).is_file())


_Basis = tuple[tuple[FrozenStep, ...], tuple[FileAccessListing, ...] | None, tuple[Path, ...], ObservedKernel | None]


def _basis(layout: ReeLayout, ree: Ree) -> _Basis:
    if ree.seal is not None:
        raise ReePreconditionError("a sealed REE cannot freeze its working environment")
    steps = frozen_steps(ree.subject.receipts)
    if not steps:
        raise ReePreconditionError("no step has run on this machine: run the steps first")
    observed: list[EnvironmentObservation] = []
    listings: list[FileAccessListing] = []
    for step in steps:
        standing = _standing(ree, step)
        if standing.evidence != "current":
            detail = "; ".join(standing.reasons) or standing.evidence
            raise ReePreconditionError(f"the {frozen_step_label(step)} is not current ({detail}): run it again")
        working, entered = _receipt_of(ree.subject.receipts, step)
        if not observed_here(working):
            raise ReePreconditionError(
                f"the {frozen_step_label(step)} ran on another machine: freeze on the machine the steps ran on"
            )
        observed.append(working)
        if entered is not None:
            observed.append(entered.activation.experiment_environment)
        if step.listing_digest is None:
            continue
        kept = layout.file_access_listing(step.listing_digest)
        if not kept.is_file() or digest_file(kept) != step.listing_digest:
            raise ReePreconditionError(f"the file access list of the {frozen_step_label(step)} is not held")
        listings.append(FileAccessListing.model_validate_json(kept.read_bytes()))
    kernel = steps_kernel(one.kernel if isinstance(one.kernel, ObservedKernel) else None for one in observed)
    sboms = _sboms(layout, iter(observed))
    traced = all(step.listing_digest is not None for step in steps)
    if not traced and not sboms:
        raise ReePreconditionError(f"the steps kept neither complete file access lists nor SBOMs: {_TURN_ON}")
    return steps, tuple(listings) if traced else None, sboms, kernel


_RESOLUTIONS: dict[Resolution, str] = {
    "fetched": "fetched",
    "not_published": "not published",
    "unreachable": "archive unreachable",
    "matched_nothing": "published, but no file matches",
}


def _tell_sources(frozen: Frozen, log: LogSink) -> None:
    counted: dict[Resolution, int] = {}
    for one in frozen.resolved:
        counted[one.resolution] = counted.get(one.resolution, 0) + 1
    told = ", ".join(f"{count} {_RESOLUTIONS[resolution]}" for resolution, count in sorted(counted.items()))
    log("system", "info", f"looked up the packages owning frozen files in their archives: {told or 'none'}")


def handle_freeze_working_environment(
    args: FreezeWorkingEnvironmentArgs = FreezeWorkingEnvironmentArgs(),  # noqa: B008
    *,
    layout: ReeLayout,
    run_id: str,
    log: LogSink,
    is_canceled: CancelCheck,
) -> ActionResult:
    store = ReeDirectory(layout)
    if not store.manifest_exists():
        return ActionResult.failed("precondition", "no REE here: run `ree initialize-ree` first")
    try:
        ree = load_ree(layout, store)
        current = None if args.again else _current_receipt(layout, ree)
        if current is not None:
            log("system", "info", "the frozen working environment is current: nothing to do (--again freezes anyway)")
            return ActionResult(status="succeeded", exit_code=0, outputs=_outputs(layout, current))
        arch = _arch()
        steps, listings, sboms, observed_kernel = _basis(layout, ree)
    except ReePreconditionError as exc:
        log("system", "error", f"cannot freeze the working environment: {exc}")
        return ActionResult.failed("precondition", f"cannot freeze the working environment: {exc}")
    except Exception as exc:
        return failed_from_exception(exc, f"failed to read what the steps used: {exc}")

    before_revision = revision_of(ree)
    timer = OperationTimer.start()
    told = ", ".join(frozen_step_label(step) for step in steps)
    if listings is None:
        log("system", "info", f"freezing what the SBOMs of these steps list of this machine: {told}")
        log("system", "info", f"not every step kept a complete file access list: {_TURN_ON}")
    else:
        log("system", "info", f"freezing what these steps used of this machine: {told}")
    scratch = layout.working_environment / ".kernel-lookup"
    try:
        kernel = lookup_kernel(observed_kernel, arch, CurlArchive(), scratch)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    _tell_kernel(kernel, log)
    archive, manifest = staging_path(layout.root_archive), staging_path(layout.root_manifest)
    sources = layout.working_environment / ".sources"
    try:
        layout.working_environment.mkdir(parents=True, exist_ok=True)
        frozen = freeze(
            listings,
            sboms,
            ree_root=live_root(layout),
            archive=archive,
            fetch=CurlArchive(),
            scratch=sources,
            architecture=ARCHITECTURES[arch],
            is_canceled=is_canceled,
        )
        write_atomic(manifest, frozen.manifest.model_dump_json(indent=1).encode() + b"\n")
        root_digest, manifest_digest = digest_file(archive), digest_file(manifest)
        publish_atomic(archive, layout.root_archive)
        publish_atomic(manifest, layout.root_manifest)
    except FreezeCanceledError:
        archive.unlink(missing_ok=True)
        manifest.unlink(missing_ok=True)
        log("system", "warn", "freeze_working_environment canceled")
        return ActionResult(status="canceled")
    except Exception as exc:
        archive.unlink(missing_ok=True)
        manifest.unlink(missing_ok=True)
        told = str(exc) or type(exc).__name__
        log("system", "error", f"freezing failed: {told}")
        return failed_from_exception(exc, f"freezing failed: {told}")
    finally:
        shutil.rmtree(sources, ignore_errors=True)
    _tell_sources(frozen, log)

    files = [one for one in frozen.manifest.files if one.kind == "file"]
    timing = timer.finish()
    receipt = FreezeWorkingEnvironmentReceipt(
        **receipt_envelope(run_id, timing),
        froze=steps,
        arch=arch,
        kernel=kernel,
        root_digest=root_digest,
        manifest_digest=manifest_digest,
        files=len(files),
        symlinks=sum(one.kind == "symlink" for one in frozen.manifest.files),
        directories=sum(one.kind == "directory" for one in frozen.manifest.files),
        bytes=sum(one.size or 0 for one in files),
        packages=len({(one.package.name, one.package.version) for one in files if one.package}),
        unowned=sum(one.package is None for one in files),
        differing=sum(one.package is not None and one.package.check == "differs" for one in files),
        sources=len(frozen.manifest.sources),
        copied=sum(one.source is None for one in files),
        loader_closure=frozen.loader_closure,
        left_out=frozen.left_out,
    )
    try:
        save_ree(layout, store, commit_receipt(ree, receipt), expected_revision=before_revision)
    except ReeRevisionConflictError as exc:
        log("system", "error", str(exc))
        return ActionResult.failed("conflict", str(exc), retryable=True)
    except Exception as exc:
        log("system", "error", f"failed to commit the freeze receipt: {exc}")
        return failed_from_exception(exc, f"failed to commit the freeze receipt: {exc}")

    if not frozen.loader_closure:
        log("system", "warn", "ldd is not on this machine: the libraries the frozen programs load were not added")
    log(
        "system",
        "info",
        f"froze {receipt.files} files, {receipt.symlinks} symlinks and {receipt.directories} directories "
        f"({receipt.bytes} bytes) from {receipt.packages} packages in {format_duration_ms(timing.duration_ms)}: "
        f"{receipt.files - receipt.copied} unpacked from {receipt.sources} published packages, "
        f"{receipt.copied} copied from this machine",
    )
    return ActionResult(status="succeeded", exit_code=0, outputs=_outputs(layout, receipt))
