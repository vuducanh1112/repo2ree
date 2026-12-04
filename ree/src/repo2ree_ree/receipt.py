from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from repo2ree_ree.capture import RunCaptures
from repo2ree_ree.hardware import HardwareObservation, HardwareRequirements, RequirementCheck, RequirementVerdict
from repo2ree_ree.layout import digest_of
from repo2ree_ree.primitives import (
    ArtifactPath,
    Digest,
    ExperimentEnvironmentPath,
    GitRevision,
    OverlayPath,
    RunId,
    SourceHistory,
    SourceType,
    Swhid,
    UtcInstant,
    WorkspacePath,
)
from repo2ree_ree.working_environment import WorkingEnvironmentObservation

RECEIPT_SCHEMA_VERSION: Literal[1] = 1

_ARTIFACT_PATH = "definition.experiment_environment.artifact_path"
_BUILD_SCRIPT = "overlay/ree-scripts/build_experiment_environment.sh"
_ACTIVATE_SCRIPT = "overlay/ree-scripts/activate_experiment_environment.sh"
_LAUNCH_SCRIPT = "overlay/ree-scripts/launch.sh"
_CHECK_SCRIPT = "overlay/ree-scripts/check_working_environment.sh"
_RUN_SCRIPT = "overlay/ree-scripts/experiments/{experiment_slug}.sh"
_VERIFY_SCRIPT = "overlay/ree-scripts/experiments/{experiment_slug}.verify.sh"
_ENVIRONMENT = ("workspace/{experiment_environment}", "artifacts/{experiment_environment}")

SnapshotDigest = Annotated[Digest, digest_of("file", "snapshot.tar.gz")]
HistoryDigest = Annotated[Digest, digest_of("file", "source-history.bundle")]
OverlayDigest = Annotated[Digest, digest_of("tree", "overlay")]
ReportDigest = Annotated[Digest, digest_of("file", "artifacts/reproducibility-report.json")]
SbomDigest = Annotated[Digest, digest_of("file", "artifacts/sbom.json")]
HbomDigest = Annotated[Digest, digest_of("file", "artifacts/hbom.json")]
BuildScriptDigest = Annotated[Digest, digest_of("file", _BUILD_SCRIPT)]
ActivateScriptDigest = Annotated[Digest, digest_of("file", _ACTIVATE_SCRIPT)]
LaunchScriptDigest = Annotated[Digest, digest_of("file", _LAUNCH_SCRIPT)]
CheckScriptDigest = Annotated[Digest, digest_of("file", _CHECK_SCRIPT)]
RunScriptDigest = Annotated[Digest, digest_of("file", _RUN_SCRIPT)]
VerifyScriptDigest = Annotated[Digest, digest_of("file", _VERIFY_SCRIPT)]
EnvironmentDigest = Annotated[Digest, digest_of("file", *_ENVIRONMENT, named_by=_ARTIFACT_PATH)]
OptionalEnvironmentDigest = Annotated[Digest | None, digest_of("file", *_ENVIRONMENT, named_by=_ARTIFACT_PATH)]
OutputDigest = Annotated[
    Digest | None, digest_of("paths", "workspace", named_by="definition.experiments[*].output_paths")
]
VerifiedOutputDigest = Annotated[
    Digest, digest_of("paths", "workspace", named_by="definition.experiments[*].output_paths")
]


class _ReceiptModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ReceiptEnvelope(_ReceiptModel):
    schema_version: Literal[1] = RECEIPT_SCHEMA_VERSION
    run_id: RunId
    started_at: UtcInstant
    finished_at: UtcInstant
    duration_ms: int = Field(ge=0)
    recorded_at: UtcInstant

    @model_validator(mode="after")
    def _ordered_timestamps(self) -> ReceiptEnvelope:
        if self.finished_at < self.started_at:
            raise ValueError("receipt finished_at must not precede started_at")
        if self.recorded_at < self.finished_at:
            raise ValueError("receipt recorded_at must not precede finished_at")
        return self


class Launched(_ReceiptModel):
    node: str = Field(min_length=1)
    slurm_job_id: str | None = None
    slurm_step_id: str | None = None


class LfsFile(_ReceiptModel):
    path: WorkspacePath
    digest: Annotated[Digest, digest_of("file", "workspace", named_by="lfs_files[*].path")]
    size: int = Field(ge=0)


class AcquireSourceReceipt(ReceiptEnvelope):
    operation: Literal["acquire_source"] = "acquire_source"
    origin_url: str | None = None
    source_type: SourceType
    requested_ref: str | None = None
    resolved_revision: GitRevision | None = None
    history: SourceHistory | None = None
    history_digest: HistoryDigest | None = None
    observed_swhid: Swhid | None = None
    snapshot_digest: SnapshotDigest
    lfs_files: tuple[LfsFile, ...] = ()

    @model_validator(mode="after")
    def _git_carries_its_history(self) -> AcquireSourceReceipt:
        held = (self.resolved_revision is not None, self.history is not None, self.history_digest is not None)
        if self.source_type == "git" and not all(held):
            raise ValueError("a git source records its revision, its history and the history's digest")
        if self.source_type != "git" and (any(held) or self.lfs_files):
            raise ValueError("only a git source records a revision, a history and files kept in Git LFS")
        return self


class EvaluateReproducibilityReceipt(ReceiptEnvelope):
    operation: Literal["evaluate_reproducibility"] = "evaluate_reproducibility"
    snapshot_digest: SnapshotDigest
    overlay_digest: OverlayDigest
    strict: bool
    dependency_level: int = Field(ge=0)
    environment_level: int = Field(ge=0)
    machine_level: int = Field(ge=0)
    dependency_count: int = Field(ge=0)
    manifest_count: int = Field(ge=0)
    report_path: ArtifactPath | None = None
    report_digest: ReportDigest
    analyzer_version: str = Field(min_length=1)


class ObserveHardwareReceipt(ReceiptEnvelope):
    operation: Literal["observe_hardware"] = "observe_hardware"
    observation: HardwareObservation
    hbom_path: ArtifactPath
    hbom_digest: HbomDigest
    hardware_requirements: HardwareRequirements | None = Field(
        default=None, description="The requirements the observation was checked against, as declared then."
    )
    requirement_checks: tuple[RequirementCheck, ...] = ()
    requirements_verdict: RequirementVerdict | None = Field(
        default=None, description="unmet if any check is, else unknown if any is, else met; none without checks."
    )

    @model_validator(mode="after")
    def _verdict_of_checks(self) -> ObserveHardwareReceipt:
        if self.requirements_verdict != requirements_verdict(self.requirement_checks):
            raise ValueError("the requirements verdict is not the one its checks give")
        return self


def requirements_verdict(checks: tuple[RequirementCheck, ...]) -> RequirementVerdict | None:
    verdicts = {check.verdict for check in checks}
    if not verdicts:
        return None
    return "unmet" if "unmet" in verdicts else "unknown" if "unknown" in verdicts else "met"


class BuildExperimentEnvironmentReceipt(ReceiptEnvelope):
    operation: Literal["build_experiment_environment"] = "build_experiment_environment"
    snapshot_digest: SnapshotDigest
    build_experiment_environment_script_path: OverlayPath
    build_experiment_environment_script_digest: BuildScriptDigest
    artifact_path: ExperimentEnvironmentPath
    produced_artifact_digest: EnvironmentDigest
    working_environment: WorkingEnvironmentObservation | None = None
    launch_script_digest: LaunchScriptDigest
    launched: Launched | None = None
    captured: RunCaptures | None = None


class CheckWorkingEnvironmentReceipt(ReceiptEnvelope):
    operation: Literal["check_working_environment"] = "check_working_environment"
    check_working_environment_script_digest: CheckScriptDigest
    exit_code: Literal[0] = 0
    working_environment: WorkingEnvironmentObservation
    launch_script_digest: LaunchScriptDigest
    launched: Launched | None = None
    captured: RunCaptures | None = None


class GenerateSbomReceipt(ReceiptEnvelope):
    operation: Literal["generate_sbom"] = "generate_sbom"
    experiment_environment_path: ExperimentEnvironmentPath
    experiment_environment_digest: EnvironmentDigest
    sbom_path: ArtifactPath | None = None
    sbom_digest: SbomDigest
    sbom_format: str = Field(min_length=1)
    tool_version: str = Field(min_length=1)


class CrossCheckSbomReceipt(ReceiptEnvelope):
    operation: Literal["cross_check_sbom"] = "cross_check_sbom"
    sbom_digest: SbomDigest
    report_digest: ReportDigest
    declared_direct_total: int = Field(ge=0)
    observed_matched: int = Field(ge=0)
    version_mismatches: int = Field(ge=0)
    undeclared_same_ecosystem: int = Field(ge=0)
    observed_total: int = Field(ge=0)


class ActivateExperimentEnvironmentReceipt(ReceiptEnvelope):
    operation: Literal["activate_experiment_environment"] = "activate_experiment_environment"
    snapshot_digest: SnapshotDigest
    experiment_environment_path: ExperimentEnvironmentPath | None = None
    experiment_environment_digest: OptionalEnvironmentDigest = None
    activate_experiment_environment_script_digest: ActivateScriptDigest
    exit_code: Literal[0] = 0
    working_environment: WorkingEnvironmentObservation | None = None
    launch_script_digest: LaunchScriptDigest
    launched: Launched | None = None
    captured: RunCaptures | None = None


class RunExperimentReceipt(ReceiptEnvelope):
    operation: Literal["run_experiment"] = "run_experiment"
    experiment_name: str = Field(min_length=1)
    snapshot_digest: SnapshotDigest
    experiment_environment_digest: OptionalEnvironmentDigest = None
    activate_experiment_environment_script_digest: ActivateScriptDigest
    run_script_digest: RunScriptDigest
    run_exit_code: Literal[0] = 0
    working_environment: WorkingEnvironmentObservation | None = None
    launch_script_digest: LaunchScriptDigest
    launched: Launched | None = None
    captured: RunCaptures | None = None
    produced_output_digest: OutputDigest = None


class VerifyExperimentReceipt(ReceiptEnvelope):
    operation: Literal["verify_experiment"] = "verify_experiment"
    experiment_name: str = Field(min_length=1)
    snapshot_digest: SnapshotDigest
    verify_script_digest: VerifyScriptDigest
    verified_run_id: RunId
    verified_output_digest: VerifiedOutputDigest
    exit_code: Literal[0] = 0
    working_environment: WorkingEnvironmentObservation | None = None
    launch_script_digest: LaunchScriptDigest
    launched: Launched | None = None
    captured: RunCaptures | None = None


RunReceipt = Annotated[
    AcquireSourceReceipt
    | EvaluateReproducibilityReceipt
    | ObserveHardwareReceipt
    | CheckWorkingEnvironmentReceipt
    | BuildExperimentEnvironmentReceipt
    | GenerateSbomReceipt
    | CrossCheckSbomReceipt
    | ActivateExperimentEnvironmentReceipt
    | RunExperimentReceipt
    | VerifyExperimentReceipt,
    Field(discriminator="operation"),
]

receipt_adapter: TypeAdapter[RunReceipt] = TypeAdapter(RunReceipt)
