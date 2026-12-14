from __future__ import annotations

from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_ree.environment import EnvironmentObservation, ObservedSoftware
from repo2ree_ree.model import Ree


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


def observed_digests(observed: tuple[EnvironmentObservation, ...]) -> frozenset[str]:
    software = (environment.software for environment in observed)
    return frozenset(str(one.sbom_digest) for one in software if isinstance(one, ObservedSoftware))


def prune(layout: ReeLayout, named: frozenset[str]) -> None:
    kept = {layout.environment_sbom(digest).name for digest in named}
    if not layout.environment_sboms.is_dir():
        return
    for path in layout.environment_sboms.iterdir():
        if path.name not in kept:
            path.unlink(missing_ok=True)
