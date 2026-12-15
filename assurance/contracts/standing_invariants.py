from __future__ import annotations

from collections.abc import Mapping

from basis import (
    activation_basis_now,
    activation_basis_of,
    build_basis_now,
    build_basis_of,
    check_basis_now,
    check_basis_of,
    cross_check_basis_now,
    cross_check_basis_of,
    freeze_basis_now,
    freeze_basis_of,
    run_basis_now,
    run_basis_of,
    sbom_basis_now,
    sbom_basis_of,
    verification_basis_now,
    verification_basis_of,
)
from pydantic import TypeAdapter

from repo2ree_protocol.audit import EvidenceStatus
from repo2ree_protocol.history import CompletedOperation
from repo2ree_ree.model import Ree

STANDINGS: TypeAdapter[dict[str, EvidenceStatus]] = TypeAdapter(dict[str, EvidenceStatus])
FIXED = (
    "acquire_source",
    "evaluate_reproducibility",
    "check_working_environment",
    "build_experiment_environment",
    "generate_sbom",
    "cross_check_sbom",
    "activate_experiment_environment",
    "freeze_working_environment",
)
KEYED = ("run_experiment", "verify_experiment")


def core_records_a_standing_for_every_receipt(ree: Ree, recorded: Mapping[str, EvidenceStatus]) -> bool:
    declared, receipts = ree.subject.definition, ree.subject.receipts
    experiments = {experiment.name for experiment in declared.experiments}
    runs = {f"{KEYED[0]}:{name}" for name in experiments | set(receipts.experiments)}
    verifications = {f"{KEYED[1]}:{name}" for name in experiments | set(receipts.verifications)}
    return set(recorded) == {*FIXED, *runs, *verifications}


def the_acquisition_stands_as_its_basis_gives(ree: Ree, recorded: EvidenceStatus | None) -> bool:
    if ree.subject.receipts.acquire_source is None:
        return recorded == "not_applicable"
    return recorded == "current"


def the_evaluation_stands_as_its_basis_gives(ree: Ree, recorded: EvidenceStatus | None) -> bool:
    source, receipt = ree.subject.definition.source, ree.subject.receipts.evaluate_reproducibility
    if receipt is None and source is None:
        return recorded == "not_applicable"
    if receipt is None:
        return recorded == "missing"
    return recorded == "current"


def the_check_stands_as_its_basis_gives(ree: Ree, recorded: EvidenceStatus | None) -> bool:
    receipt = ree.subject.receipts.check_working_environment
    if receipt is None:
        return recorded == "missing"
    if check_basis_of(receipt) == check_basis_now(ree):
        return recorded == "current"
    return recorded == "stale"


def the_build_stands_as_its_basis_gives(ree: Ree, recorded: EvidenceStatus | None) -> bool:
    declared, receipt = ree.subject.definition.experiment_environment, ree.subject.receipts.build_experiment_environment
    if receipt is None and declared.artifact_path is None:
        return recorded == "not_applicable"
    if receipt is None:
        return recorded == "missing"
    if build_basis_of(receipt) == build_basis_now(ree):
        return recorded == "current"
    return recorded == "stale"


def the_sbom_stands_as_its_basis_gives(ree: Ree, recorded: EvidenceStatus | None) -> bool:
    declared, receipt = ree.subject.definition.experiment_environment, ree.subject.receipts.generate_sbom
    if receipt is None and declared.artifact_path is None:
        return recorded == "not_applicable"
    if receipt is None:
        return recorded == "missing"
    if sbom_basis_of(receipt) == sbom_basis_now(ree):
        return recorded == "current"
    return recorded == "stale"


def the_cross_check_stands_as_its_basis_gives(ree: Ree, recorded: EvidenceStatus | None) -> bool:
    declared, receipt = ree.subject.definition, ree.subject.receipts.cross_check_sbom
    applicable = declared.source is not None and declared.experiment_environment.artifact_path is not None
    if receipt is None and not applicable:
        return recorded == "not_applicable"
    if receipt is None:
        return recorded == "missing"
    if cross_check_basis_of(receipt) == cross_check_basis_now(ree):
        return recorded == "current"
    return recorded == "stale"


def the_activation_stands_as_its_basis_gives(ree: Ree, recorded: EvidenceStatus | None) -> bool:
    receipt = ree.subject.receipts.activate_experiment_environment
    if receipt is None:
        return recorded == "missing"
    if activation_basis_of(receipt) == activation_basis_now(ree):
        return recorded == "current"
    return recorded == "stale"


def the_run_stands_as_its_basis_gives(ree: Ree, name: str, recorded: EvidenceStatus | None) -> bool:
    receipt = ree.subject.receipts.experiments.get(name)
    if receipt is None:
        return recorded == "missing"
    if run_basis_of(receipt) == run_basis_now(ree, name):
        return recorded == "current"
    return recorded == "stale"


def the_verification_stands_as_its_basis_gives(ree: Ree, name: str, recorded: EvidenceStatus | None) -> bool:
    receipt = ree.subject.receipts.verifications.get(name)
    if receipt is None:
        return recorded == "missing"
    if verification_basis_of(receipt) == verification_basis_now(ree, name):
        return recorded == "current"
    return recorded == "stale"


def the_freeze_stands_as_its_basis_gives(ree: Ree, recorded: EvidenceStatus | None) -> bool:
    receipt = ree.subject.receipts.freeze_working_environment
    if receipt is None:
        return recorded == "not_applicable"
    if freeze_basis_of(receipt) == freeze_basis_now(ree):
        return recorded == "current"
    return recorded == "stale"


def core_records_the_standings_after_every_attempt(attempt: CompletedOperation) -> bool:
    return attempt.step_evidence_after is not None


def check_standings(attempt: CompletedOperation, after: Ree) -> None:
    assert core_records_the_standings_after_every_attempt(attempt)
    recorded = STANDINGS.validate_python(attempt.step_evidence_after or {})
    assert core_records_a_standing_for_every_receipt(after, recorded)
    assert the_acquisition_stands_as_its_basis_gives(after, recorded.get("acquire_source"))
    assert the_evaluation_stands_as_its_basis_gives(after, recorded.get("evaluate_reproducibility"))
    assert the_check_stands_as_its_basis_gives(after, recorded.get("check_working_environment"))
    assert the_build_stands_as_its_basis_gives(after, recorded.get("build_experiment_environment"))
    assert the_sbom_stands_as_its_basis_gives(after, recorded.get("generate_sbom"))
    assert the_cross_check_stands_as_its_basis_gives(after, recorded.get("cross_check_sbom"))
    assert the_activation_stands_as_its_basis_gives(after, recorded.get("activate_experiment_environment"))
    assert the_freeze_stands_as_its_basis_gives(after, recorded.get("freeze_working_environment"))
    for step, standing in recorded.items():
        kind, _, name = step.partition(":")
        if kind == "run_experiment":
            assert the_run_stands_as_its_basis_gives(after, name, standing)
        if kind == "verify_experiment":
            assert the_verification_stands_as_its_basis_gives(after, name, standing)
