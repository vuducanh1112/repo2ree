from __future__ import annotations

from collections.abc import Mapping

from pydantic import TypeAdapter

from repo2ree_protocol.audit import EvidenceStatus
from repo2ree_protocol.history import CompletedOperation
from repo2ree_ree.digest import Digest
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
)
KEYED = ("run_experiment", "verify_experiment")


def built(ree: Ree) -> Digest | None:
    build = ree.subject.receipts.build_experiment_environment
    if build is None:
        return None
    return build.produced_artifact_digest


def acquired(ree: Ree) -> Digest | None:
    acquisition = ree.subject.receipts.acquire_source
    if acquisition is None:
        return None
    return acquisition.snapshot_digest


def core_records_a_standing_for_every_receipt(ree: Ree, recorded: Mapping[str, EvidenceStatus]) -> bool:
    declared, receipts = ree.subject.definition, ree.subject.receipts
    experiments = {experiment.name for experiment in declared.experiments}
    runs = {f"{KEYED[0]}:{name}" for name in experiments | set(receipts.experiments)}
    verifications = {f"{KEYED[1]}:{name}" for name in experiments | set(receipts.verifications)}
    return set(recorded) == {*FIXED, *runs, *verifications}


def the_acquisition_stands_as_its_basis_gives(ree: Ree, recorded: EvidenceStatus | None) -> bool:
    source, receipt = ree.subject.definition.source, ree.subject.receipts.acquire_source
    if receipt is None and source is None:
        return recorded == "not_applicable"
    if receipt is None:
        return recorded == "missing"
    if source is None:
        return recorded == "stale"
    if (receipt.origin_url, receipt.source_type, receipt.requested_ref) == (
        source.origin_url,
        source.source_type,
        source.requested_ref,
    ):
        return recorded == "current"
    return recorded == "stale"


def the_evaluation_stands_as_its_basis_gives(ree: Ree, recorded: EvidenceStatus | None) -> bool:
    source, receipt = ree.subject.definition.source, ree.subject.receipts.evaluate_reproducibility
    if receipt is None and source is None:
        return recorded == "not_applicable"
    if receipt is None:
        return recorded == "missing"
    if source is None:
        return recorded == "stale"
    if receipt.snapshot_digest == acquired(ree):
        return recorded == "current"
    return recorded == "stale"


def the_check_stands_as_its_basis_gives(ree: Ree, recorded: EvidenceStatus | None) -> bool:
    declared, receipt = ree.subject.definition, ree.subject.receipts.check_working_environment
    if receipt is None:
        return recorded == "missing"
    if (receipt.check_working_environment_script_digest, receipt.launch_script_digest) == (
        declared.check_working_environment.check_working_environment_script_digest,
        declared.launch.launch_script_digest,
    ):
        return recorded == "current"
    return recorded == "stale"


def the_build_stands_as_its_basis_gives(ree: Ree, recorded: EvidenceStatus | None) -> bool:
    declared, receipt = ree.subject.definition, ree.subject.receipts.build_experiment_environment
    environment = declared.experiment_environment
    if receipt is None and environment.artifact_path is None:
        return recorded == "not_applicable"
    if receipt is None:
        return recorded == "missing"
    if environment.artifact_path is None:
        return recorded == "stale"
    if (
        receipt.snapshot_digest,
        receipt.build_experiment_environment_script_digest,
        receipt.artifact_path,
        receipt.launch_script_digest,
    ) == (
        acquired(ree),
        environment.build_experiment_environment_script_digest,
        environment.artifact_path,
        declared.launch.launch_script_digest,
    ):
        return recorded == "current"
    return recorded == "stale"


def the_sbom_stands_as_its_basis_gives(ree: Ree, recorded: EvidenceStatus | None) -> bool:
    declared, receipt = ree.subject.definition.experiment_environment, ree.subject.receipts.generate_sbom
    if receipt is None and declared.artifact_path is None:
        return recorded == "not_applicable"
    if receipt is None:
        return recorded == "missing"
    if declared.artifact_path is None:
        return recorded == "stale"
    if receipt.experiment_environment_digest == built(ree):
        return recorded == "current"
    return recorded == "stale"


def the_cross_check_stands_as_its_basis_gives(ree: Ree, recorded: EvidenceStatus | None) -> bool:
    declared, receipts = ree.subject.definition, ree.subject.receipts
    receipt, sbom, evaluation = receipts.cross_check_sbom, receipts.generate_sbom, receipts.evaluate_reproducibility
    applicable = declared.source is not None and declared.experiment_environment.artifact_path is not None
    if receipt is None and not applicable:
        return recorded == "not_applicable"
    if receipt is None:
        return recorded == "missing"
    if not applicable:
        return recorded == "stale"
    if (
        sbom is not None
        and evaluation is not None
        and (receipt.sbom_digest, receipt.report_digest)
        == (
            sbom.sbom_digest,
            evaluation.report_digest,
        )
    ):
        return recorded == "current"
    return recorded == "stale"


def the_activation_stands_as_its_basis_gives(ree: Ree, recorded: EvidenceStatus | None) -> bool:
    declared, receipt = ree.subject.definition, ree.subject.receipts.activate_experiment_environment
    if receipt is None:
        return recorded == "missing"
    if (
        receipt.snapshot_digest,
        receipt.experiment_environment_digest,
        receipt.activate_experiment_environment_script_digest,
        receipt.launch_script_digest,
    ) == (
        acquired(ree),
        built(ree),
        declared.activate_experiment_environment.activate_experiment_environment_script_digest,
        declared.launch.launch_script_digest,
    ):
        return recorded == "current"
    return recorded == "stale"


def the_run_stands_as_its_basis_gives(ree: Ree, name: str, recorded: EvidenceStatus | None) -> bool:
    declared, receipts = ree.subject.definition, ree.subject.receipts
    experiment = next((e for e in declared.experiments if e.name == name), None)
    receipt, activation = receipts.experiments.get(name), receipts.activate_experiment_environment
    if receipt is None:
        return recorded == "missing"
    if experiment is None or activation is None:
        return recorded == "stale"
    activate_script = declared.activate_experiment_environment.activate_experiment_environment_script_digest
    if (
        receipt.snapshot_digest,
        receipt.experiment_environment_digest,
        receipt.experiment_environment_digest,
        receipt.activate_experiment_environment_script_digest,
        receipt.activate_experiment_environment_script_digest,
        receipt.run_script_digest,
        receipt.launch_script_digest,
    ) == (
        acquired(ree),
        built(ree),
        activation.experiment_environment_digest,
        activation.activate_experiment_environment_script_digest,
        activate_script,
        experiment.run_script_digest,
        declared.launch.launch_script_digest,
    ):
        return recorded == "current"
    return recorded == "stale"


def the_verification_stands_as_its_basis_gives(ree: Ree, name: str, recorded: EvidenceStatus | None) -> bool:
    declared, receipts = ree.subject.definition, ree.subject.receipts
    experiment = next((e for e in declared.experiments if e.name == name), None)
    receipt, run = receipts.verifications.get(name), receipts.experiments.get(name)
    if receipt is None:
        return recorded == "missing"
    if experiment is None or run is None:
        return recorded == "stale"
    if (
        receipt.snapshot_digest,
        receipt.verified_output_digest,
        receipt.verify_script_digest,
        receipt.launch_script_digest,
    ) == (
        acquired(ree),
        run.produced_output_digest,
        experiment.verify_script_digest,
        declared.launch.launch_script_digest,
    ):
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
    for step, standing in recorded.items():
        kind, _, name = step.partition(":")
        if kind == "run_experiment":
            assert the_run_stands_as_its_basis_gives(after, name, standing)
        if kind == "verify_experiment":
            assert the_verification_stands_as_its_basis_gives(after, name, standing)
