from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_ree.capture import RunCaptures, ScriptCaptures
from repo2ree_ree.environment import EnvironmentObservation, ObservedSoftware
from repo2ree_ree.model import Ree
from repo2ree_ree.tracing import FileAccess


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
    return observed_digests((*working, *experiment))


def named_listings(ree: Ree) -> frozenset[str]:
    receipts = ree.subject.receipts
    captured: tuple[RunCaptures | ScriptCaptures | None, ...] = (
        receipts.check_working_environment.captured if receipts.check_working_environment else None,
        receipts.build_experiment_environment.captured if receipts.build_experiment_environment else None,
        receipts.activate_experiment_environment.captured if receipts.activate_experiment_environment else None,
        *(receipt.run.captured for receipt in receipts.experiments.values()),
        *(receipt.captured for receipt in receipts.verifications.values()),
    )
    return listing_digests(captured)


def listing_digests(captured: Iterable[RunCaptures | ScriptCaptures | None]) -> frozenset[str]:
    accesses = (one.file_access for one in captured if one is not None)
    return frozenset(str(one.listing_digest) for one in accesses if isinstance(one, FileAccess) and one.listing_digest)


def observed_digests(observed: tuple[EnvironmentObservation, ...]) -> frozenset[str]:
    software = (environment.software for environment in observed)
    return frozenset(str(one.sbom_digest) for one in software if isinstance(one, ObservedSoftware))


def prune_unnamed(layout: ReeLayout, ree: Ree) -> None:
    prune(layout, named_sboms(ree))
    _prune_directory(layout.file_access_listings, {layout.file_access_listing(d).name for d in named_listings(ree)})
    if ree.subject.receipts.freeze_working_environment is None:
        _prune_directory(layout.working_environment, set())


def prune(layout: ReeLayout, named: frozenset[str]) -> None:
    _prune_directory(layout.environment_sboms, {layout.environment_sbom(digest).name for digest in named})


def _prune_directory(directory: Path, kept: set[str]) -> None:
    if not directory.is_dir():
        return
    for path in directory.iterdir():
        if path.name not in kept:
            path.unlink(missing_ok=True)
