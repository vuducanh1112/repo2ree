from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from repo2ree_ree.capture import RunCaptures, ScriptCaptures
from repo2ree_ree.model import ExperimentDefinition, Ree
from repo2ree_ree.primitives import Digest, ExperimentEnvironmentPath, OverlayPath
from repo2ree_ree.receipt import (
    ActivateExperimentEnvironmentReceipt,
    BuildExperimentEnvironmentReceipt,
    CheckWorkingEnvironmentReceipt,
    CrossCheckSbomReceipt,
    EvaluateReproducibilityReceipt,
    ExtraFilesDigest,
    FreezeWorkingEnvironmentReceipt,
    FrozenStep,
    GenerateSbomReceipt,
    RunExperimentReceipt,
    VerifyExperimentReceipt,
)
from repo2ree_ree.tracing import FileAccess


class _Basis(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EvaluationBasis(_Basis):
    snapshot: Digest


class CheckBasis(_Basis):
    script: Digest
    launch: Digest


class BuildBasis(_Basis):
    snapshot: Digest
    script_path: OverlayPath
    script: Digest
    artifact_path: ExperimentEnvironmentPath
    launch: Digest
    extra_files: ExtraFilesDigest


class EnvironmentBasis(_Basis):
    path: ExperimentEnvironmentPath | None
    digest: Digest | None


class SbomBasis(_Basis):
    environment: EnvironmentBasis


class CrossCheckBasis(_Basis):
    sbom: Digest
    report: Digest


class ActivationBasis(_Basis):
    snapshot: Digest
    script: Digest
    launch: Digest
    environment: EnvironmentBasis
    extra_files: ExtraFilesDigest


class RunBasis(_Basis):
    snapshot: Digest
    run_script: Digest
    activation_script: Digest
    environment: Digest | None
    launch: Digest
    extra_files: ExtraFilesDigest


class VerificationBasis(_Basis):
    snapshot: Digest
    verify_script: Digest
    outputs: Digest | None
    launch: Digest
    extra_files: ExtraFilesDigest


def acquired(ree: Ree) -> Digest | None:
    acquisition = ree.subject.receipts.acquire_source
    if acquisition is None:
        return None
    return acquisition.snapshot_digest


def experiment_of(ree: Ree, name: str) -> ExperimentDefinition | None:
    return next((experiment for experiment in ree.subject.definition.experiments if experiment.name == name), None)


def environment_now(ree: Ree) -> EnvironmentBasis:
    declared = ree.subject.definition.experiment_environment.artifact_path
    build = ree.subject.receipts.build_experiment_environment
    if declared is None or build is None:
        return EnvironmentBasis(path=declared, digest=None)
    return EnvironmentBasis(path=declared, digest=build.produced_artifact_digest)


def evaluation_basis_now(ree: Ree) -> EvaluationBasis | None:
    snapshot = acquired(ree)
    if ree.subject.definition.source is None or snapshot is None:
        return None
    return EvaluationBasis(snapshot=snapshot)


def evaluation_basis_of(receipt: EvaluateReproducibilityReceipt) -> EvaluationBasis:
    return EvaluationBasis(snapshot=receipt.snapshot_digest)


def check_basis_now(ree: Ree) -> CheckBasis:
    declared = ree.subject.definition
    return CheckBasis(
        script=declared.check_working_environment.check_working_environment_script_digest,
        launch=declared.launch.launch_script_digest,
    )


def check_basis_of(receipt: CheckWorkingEnvironmentReceipt) -> CheckBasis:
    return CheckBasis(script=receipt.check_working_environment_script_digest, launch=receipt.launch_script_digest)


def build_basis_now(ree: Ree) -> BuildBasis | None:
    declared = ree.subject.definition
    environment, snapshot = declared.experiment_environment, acquired(ree)
    if environment.artifact_path is None or snapshot is None:
        return None
    return BuildBasis(
        snapshot=snapshot,
        script_path=environment.build_experiment_environment_script_path,
        script=environment.build_experiment_environment_script_digest,
        artifact_path=environment.artifact_path,
        launch=declared.launch.launch_script_digest,
        extra_files=declared.extra_files_digest,
    )


def build_basis_of(receipt: BuildExperimentEnvironmentReceipt) -> BuildBasis:
    return BuildBasis(
        snapshot=receipt.snapshot_digest,
        script_path=receipt.build_experiment_environment_script_path,
        script=receipt.build_experiment_environment_script_digest,
        artifact_path=receipt.artifact_path,
        launch=receipt.launch_script_digest,
        extra_files=receipt.extra_files_digest,
    )


def sbom_basis_now(ree: Ree) -> SbomBasis | None:
    environment = environment_now(ree)
    if environment.path is None or environment.digest is None:
        return None
    return SbomBasis(environment=environment)


def sbom_basis_of(receipt: GenerateSbomReceipt) -> SbomBasis:
    return SbomBasis(
        environment=EnvironmentBasis(
            path=receipt.experiment_environment_path, digest=receipt.experiment_environment_digest
        )
    )


def cross_check_basis_now(ree: Ree) -> CrossCheckBasis | None:
    receipts = ree.subject.receipts
    sbom, evaluation = receipts.generate_sbom, receipts.evaluate_reproducibility
    if sbom is None or evaluation is None or sbom_basis_now(ree) is None or evaluation_basis_now(ree) is None:
        return None
    return CrossCheckBasis(sbom=sbom.sbom_digest, report=evaluation.report_digest)


def cross_check_basis_of(receipt: CrossCheckSbomReceipt) -> CrossCheckBasis:
    return CrossCheckBasis(sbom=receipt.sbom_digest, report=receipt.report_digest)


def activation_basis_now(ree: Ree) -> ActivationBasis | None:
    declared, snapshot = ree.subject.definition, acquired(ree)
    if snapshot is None:
        return None
    return ActivationBasis(
        snapshot=snapshot,
        script=declared.activate_experiment_environment.activate_experiment_environment_script_digest,
        launch=declared.launch.launch_script_digest,
        environment=environment_now(ree),
        extra_files=declared.extra_files_digest,
    )


def activation_basis_of(receipt: ActivateExperimentEnvironmentReceipt) -> ActivationBasis:
    return ActivationBasis(
        snapshot=receipt.snapshot_digest,
        script=receipt.activation.activate_experiment_environment_script_digest,
        launch=receipt.launch_script_digest,
        environment=EnvironmentBasis(
            path=receipt.activation.experiment_environment_path, digest=receipt.activation.experiment_environment_digest
        ),
        extra_files=receipt.extra_files_digest,
    )


def run_basis_now(ree: Ree, name: str) -> RunBasis | None:
    experiment, activation, now = (
        experiment_of(ree, name),
        ree.subject.receipts.activate_experiment_environment,
        activation_basis_now(ree),
    )
    if experiment is None or activation is None or now is None:
        return None
    tested = (
        activation.activation.activate_experiment_environment_script_digest,
        activation.activation.experiment_environment_digest,
    )
    if tested != (now.script, now.environment.digest):
        return None
    return RunBasis(
        snapshot=now.snapshot,
        run_script=experiment.run_script_digest,
        activation_script=now.script,
        environment=now.environment.digest,
        launch=now.launch,
        extra_files=now.extra_files,
    )


def run_basis_of(receipt: RunExperimentReceipt) -> RunBasis:
    return RunBasis(
        snapshot=receipt.snapshot_digest,
        run_script=receipt.run.run_script_digest,
        activation_script=receipt.activation.activate_experiment_environment_script_digest,
        environment=receipt.activation.experiment_environment_digest,
        launch=receipt.launch_script_digest,
        extra_files=receipt.extra_files_digest,
    )


def verification_basis_now(ree: Ree, name: str) -> VerificationBasis | None:
    experiment, run, snapshot = experiment_of(ree, name), ree.subject.receipts.experiments.get(name), acquired(ree)
    if experiment is None or run is None or snapshot is None:
        return None
    return VerificationBasis(
        snapshot=snapshot,
        verify_script=experiment.verify_script_digest,
        outputs=run.run.produced_output_digest,
        launch=ree.subject.definition.launch.launch_script_digest,
        extra_files=ree.subject.definition.extra_files_digest,
    )


def verification_basis_of(receipt: VerifyExperimentReceipt) -> VerificationBasis:
    return VerificationBasis(
        snapshot=receipt.snapshot_digest,
        verify_script=receipt.verify_script_digest,
        outputs=receipt.verified_output_digest,
        launch=receipt.launch_script_digest,
        extra_files=receipt.extra_files_digest,
    )


def _listed(captured: RunCaptures | ScriptCaptures | None) -> Digest | None:
    if captured is None or not isinstance(captured.file_access, FileAccess):
        return None
    return captured.file_access.listing_digest


def freeze_basis_now(ree: Ree) -> tuple[FrozenStep, ...]:
    receipts = ree.subject.receipts
    steps = (
        (receipts.check_working_environment, None, receipts.check_working_environment),
        (receipts.build_experiment_environment, None, receipts.build_experiment_environment),
        (receipts.activate_experiment_environment, None, receipts.activate_experiment_environment),
    )
    found = [
        FrozenStep(step=receipt.operation, experiment_name=name, run_id=receipt.run_id, listing_digest=digest)
        for receipt, name, captures in steps
        if receipt is not None and captures is not None and (digest := _listed(captures.captured))
    ]
    found += [
        FrozenStep(step="run_experiment", experiment_name=name, run_id=receipt.run_id, listing_digest=digest)
        for name, receipt in receipts.experiments.items()
        if (digest := _listed(receipt.run.captured))
    ]
    found += [
        FrozenStep(step="verify_experiment", experiment_name=name, run_id=receipt.run_id, listing_digest=digest)
        for name, receipt in receipts.verifications.items()
        if (digest := _listed(receipt.captured))
    ]
    return tuple(sorted(found, key=lambda step: (step.step, step.experiment_name or "")))


def freeze_basis_of(receipt: FreezeWorkingEnvironmentReceipt) -> tuple[FrozenStep, ...]:
    return receipt.froze
