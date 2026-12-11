from __future__ import annotations

from contextlib import suppress

from repo2ree_core.digests import digest_file
from repo2ree_core.execution.environment import SeenEnvironment, SeenSoftware, excluded_from_scan
from repo2ree_core.execution.hardware import described
from repo2ree_core.operations.stage import live_root
from repo2ree_core.persistence.files import publish_atomic
from repo2ree_core.persistence.layout import ReeLayout, ReviewLayout
from repo2ree_protocol.frames import LogSink
from repo2ree_ree.capture import NotCaptured
from repo2ree_ree.environment import EnvironmentObservation, ObservedKernel, ObservedSoftware
from repo2ree_ree.hardware import HardwareObservation
from repo2ree_ree.model import Ree
from repo2ree_ree.review import ReviewRecord

OBSERVING = "observing the working environment where the script runs: its hardware, its kernel, and its software"
OBSERVING_BOTH = (
    "observing the working environment where the script runs, and the experiment environment it enters: "
    "the hardware, the kernel, and the software of each"
)


def scan_excludes(layout: ReeLayout) -> tuple[str, ...]:
    return excluded_from_scan(live_root(layout))


def observed_environment(seen: SeenEnvironment | None, layout: ReeLayout) -> EnvironmentObservation:
    if seen is None:
        unread = NotCaptured(reason="failed", detail="what the run observed could not be read")
        return EnvironmentObservation(hardware=unread, kernel=unread, software=unread)
    return EnvironmentObservation(hardware=seen.hardware, kernel=seen.kernel, software=_kept(seen.software, layout))


def _kept(software: SeenSoftware | NotCaptured, layout: ReeLayout) -> ObservedSoftware | NotCaptured:
    if isinstance(software, NotCaptured):
        return software
    digest = digest_file(software.document)
    publish_atomic(software.document, layout.environment_sbom(digest))
    return ObservedSoftware(
        sbom_digest=digest,
        tool_version=software.tool_version,
        tool_digest=software.tool_digest,
        packages=software.packages,
        excluded=software.excluded,
    )


def discard(*seen: SeenEnvironment | None) -> None:
    for one in seen:
        if one is not None and isinstance(one.software, SeenSoftware):
            with suppress(OSError):
                one.software.document.unlink(missing_ok=True)


def named_sboms(ree: Ree) -> frozenset[str]:
    receipts = ree.subject.receipts
    working = (
        receipt.working_environment
        for receipt in (
            receipts.check_working_environment,
            receipts.build_experiment_environment,
            receipts.activate_experiment_environment,
            *receipts.experiments.values(),
            *receipts.verifications.values(),
        )
        if receipt is not None
    )
    experiment = (
        receipt.activation.experiment_environment
        for receipt in (receipts.activate_experiment_environment, *receipts.experiments.values())
        if receipt is not None
    )
    return _digests((*working, *experiment))


def named_review_sboms(record: ReviewRecord) -> frozenset[str]:
    receipts = record.receipts
    working = (
        receipt.working_environment
        for receipt in (
            receipts.build_experiment_environment,
            receipts.activate_experiment_environment,
            *receipts.experiments,
            *receipts.verifications,
        )
        if receipt is not None
    )
    experiment = (
        receipt.activation.experiment_environment
        for receipt in (receipts.activate_experiment_environment, *receipts.experiments)
        if receipt is not None
    )
    return _digests((*working, *experiment))


def _digests(observed: tuple[EnvironmentObservation, ...]) -> frozenset[str]:
    software = (environment.software for environment in observed)
    return frozenset(str(one.sbom_digest) for one in software if isinstance(one, ObservedSoftware))


def prune_sboms(layout: ReeLayout, ree: Ree) -> None:
    _prune(layout, named_sboms(ree))


def prune_review_sboms(layout: ReviewLayout, record: ReviewRecord) -> None:
    _prune(layout, named_review_sboms(record))


def _prune(layout: ReeLayout, named: frozenset[str]) -> None:
    kept = {layout.environment_sbom(digest).name for digest in named}
    if not layout.environment_sboms.is_dir():
        return
    for path in layout.environment_sboms.iterdir():
        if path.name not in kept:
            path.unlink(missing_ok=True)


def tell(observed: EnvironmentObservation, log: LogSink, *, where: str = "the working environment") -> None:
    hardware, kernel, software = observed.hardware, observed.kernel, observed.software
    if isinstance(hardware, HardwareObservation):
        log("system", "info", f"{where} ran on {described(hardware)}")
    elif hardware.reason == "failed":
        log("system", "warn", f"{where}: hardware not observed: {hardware.detail}")
    if isinstance(kernel, ObservedKernel):
        log("system", "info", f"{where}: kernel {kernel.release}")
    else:
        log("system", "warn", f"{where}: kernel not observed: {kernel.detail}")
    if isinstance(software, ObservedSoftware):
        log("system", "info", f"{where}: {software.packages} packages, by syft {software.tool_version}")
    else:
        log("system", "warn", f"{where}: software not observed: {software.detail}")
