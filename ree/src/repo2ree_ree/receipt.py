from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from repo2ree_ree.capture import NotCaptured, RunCaptures, ScriptCaptures
from repo2ree_ree.environment import EnvironmentObservation
from repo2ree_ree.frozen import KernelLookup, LeftOut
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
from repo2ree_ree.tracing import FileAccessListingDigest
from repo2ree_ree.variables import ObservedVariables

RECEIPT_SCHEMA_VERSION: Literal[1] = 1

_ARTIFACT_PATH = "definition.experiment_environment.artifact_path"
_BUILD_SCRIPT = "overlay/.ree/build_experiment_environment.sh"
_ACTIVATE_SCRIPT = "overlay/.ree/activate_experiment_environment.sh"
_LAUNCH_SCRIPT = "overlay/.ree/launch.sh"
_CHECK_SCRIPT = "overlay/.ree/check_working_environment.sh"
_RUN_SCRIPT = "overlay/.ree/experiments/{experiment_slug}.sh"
_VERIFY_SCRIPT = "overlay/.ree/experiments/{experiment_slug}.verify.sh"
_ENVIRONMENT = ("workspace/{experiment_environment}", "artifacts/{experiment_environment}")

SnapshotDigest = Annotated[Digest, digest_of("file", "snapshot.tar.gz")]
HistoryDigest = Annotated[Digest, digest_of("file", "source-history.bundle")]
OverlayDigest = Annotated[Digest, digest_of("tree", "overlay")]
ExtraFilesDigest = Annotated[Digest, digest_of("tree", "overlay/.ree")]
ReportDigest = Annotated[Digest, digest_of("file", "artifacts/reproducibility-report.json")]
SbomDigest = Annotated[Digest, digest_of("file", "artifacts/sbom.json")]
RootArchiveDigest = Annotated[Digest, digest_of("file", "artifacts/working-environment/root.tar")]
RootManifestDigest = Annotated[Digest, digest_of("file", "artifacts/working-environment/root-manifest.json")]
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


class BuildExperimentEnvironmentReceipt(ReceiptEnvelope):
    operation: Literal["build_experiment_environment"] = "build_experiment_environment"
    snapshot_digest: SnapshotDigest
    build_experiment_environment_script_path: OverlayPath
    build_experiment_environment_script_digest: BuildScriptDigest
    extra_files_digest: ExtraFilesDigest
    artifact_path: ExperimentEnvironmentPath
    produced_artifact_digest: EnvironmentDigest
    working_environment: EnvironmentObservation
    launch_script_digest: LaunchScriptDigest
    launched: Launched | None = None
    captured: RunCaptures | None = None

    @property
    def captures(self) -> RunCaptures | None:
        return self.captured


class CheckWorkingEnvironmentReceipt(ReceiptEnvelope):
    operation: Literal["check_working_environment"] = "check_working_environment"
    check_working_environment_script_digest: CheckScriptDigest
    exit_code: Literal[0] = 0
    working_environment: EnvironmentObservation
    launch_script_digest: LaunchScriptDigest
    launched: Launched | None = None
    captured: RunCaptures | None = None

    @property
    def captures(self) -> RunCaptures | None:
        return self.captured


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


class Activation(_ReceiptModel):
    activate_experiment_environment_script_digest: ActivateScriptDigest
    experiment_environment_path: ExperimentEnvironmentPath | None = None
    experiment_environment_digest: OptionalEnvironmentDigest = None
    experiment_environment: EnvironmentObservation = Field(
        description="The environment the activation entered, observed from inside it."
    )
    variables: ObservedVariables | NotCaptured = Field(
        description="The variables inside the experiment environment, each told by whether the activation set it."
    )


class ExperimentRun(_ReceiptModel):
    run_script_digest: RunScriptDigest
    output_paths: tuple[WorkspacePath, ...] = Field(
        default=(), description="The outputs the experiment declared when it ran."
    )
    exit_code: Literal[0] = 0
    produced_output_digest: OutputDigest = None
    captured: ScriptCaptures | None = None


class ActivateExperimentEnvironmentReceipt(ReceiptEnvelope):
    operation: Literal["activate_experiment_environment"] = "activate_experiment_environment"
    snapshot_digest: SnapshotDigest
    extra_files_digest: ExtraFilesDigest
    exit_code: Literal[0] = 0
    launch_script_digest: LaunchScriptDigest
    launched: Launched | None = None
    working_environment: EnvironmentObservation
    activation: Activation
    captured: ScriptCaptures | None = None

    @property
    def captures(self) -> RunCaptures | None:
        return entered(self.activation, self.captured)


class RunExperimentReceipt(ReceiptEnvelope):
    operation: Literal["run_experiment"] = "run_experiment"
    experiment_name: str = Field(min_length=1)
    snapshot_digest: SnapshotDigest
    extra_files_digest: ExtraFilesDigest
    launch_script_digest: LaunchScriptDigest
    launched: Launched | None = None
    working_environment: EnvironmentObservation
    activation: Activation
    run: ExperimentRun

    @property
    def captures(self) -> RunCaptures | None:
        return entered(self.activation, self.run.captured)


def entered(activation: Activation, captured: ScriptCaptures | None) -> RunCaptures | None:
    if captured is None:
        return None
    return RunCaptures(
        processes=captured.processes,
        network=captured.network,
        file_access=captured.file_access,
        variables=activation.variables,
        workspace_writes=captured.workspace_writes,
    )


class VerifyExperimentReceipt(ReceiptEnvelope):
    operation: Literal["verify_experiment"] = "verify_experiment"
    experiment_name: str = Field(min_length=1)
    snapshot_digest: SnapshotDigest
    verify_script_digest: VerifyScriptDigest
    extra_files_digest: ExtraFilesDigest
    verified_run_id: RunId
    verified_output_digest: VerifiedOutputDigest
    exit_code: Literal[0] = 0
    working_environment: EnvironmentObservation
    launch_script_digest: LaunchScriptDigest
    launched: Launched | None = None
    captured: RunCaptures | None = None

    @property
    def captures(self) -> RunCaptures | None:
        return self.captured


FrozenArch = Literal["x86_64", "aarch64"]
FrozenStepKind = Literal[
    "check_working_environment",
    "build_experiment_environment",
    "activate_experiment_environment",
    "run_experiment",
    "verify_experiment",
]


class FrozenStep(_ReceiptModel):
    step: FrozenStepKind
    experiment_name: str | None = Field(default=None, min_length=1)
    run_id: RunId = Field(description="The run of the receipt the freeze took.")
    listing_digest: FileAccessListingDigest | None = Field(
        default=None,
        description="The step's complete file access list; none when it kept none, and the freeze took what the "
        "steps' SBOMs list instead of what the steps used.",
    )

    @model_validator(mode="after")
    def _named_for_experiments(self) -> FrozenStep:
        if (self.step in ("run_experiment", "verify_experiment")) != (self.experiment_name is not None):
            raise ValueError("an experiment's run or verification, and only one, names its experiment")
        return self


class FreezeWorkingEnvironmentReceipt(ReceiptEnvelope):
    operation: Literal["freeze_working_environment"] = "freeze_working_environment"
    froze: tuple[FrozenStep, ...] = Field(min_length=1, description="The steps the freeze took, each once.")
    arch: FrozenArch = Field(description="The machine architecture the frozen programs run on.")
    kernel: KernelLookup = Field(description="Where the kernel the steps ran on is published, or why it is not.")
    root_digest: RootArchiveDigest
    manifest_digest: RootManifestDigest
    files: int = Field(ge=0)
    symlinks: int = Field(ge=0)
    directories: int = Field(ge=0)
    bytes: int = Field(ge=0, description="The frozen files' sizes, summed.")
    packages: int = Field(ge=0, description="The packages owning a frozen file.")
    unowned: int = Field(ge=0, description="The frozen files no package owns.")
    differing: int = Field(ge=0, description="The frozen files whose digest differs from their package's record.")
    sources: int = Field(
        ge=0, description="The packages frozen files are unpacked from, as their archives publish them."
    )
    copied: int = Field(ge=0, description="The frozen files copied from the machine, no archive holding them.")
    loader_closure: bool = Field(description="Whether the libraries each frozen program loads were added.")
    left_out: tuple[LeftOut, ...] = Field(default=(), description="What the steps used and the freeze did not take.")

    @model_validator(mode="after")
    def _each_step_once(self) -> FreezeWorkingEnvironmentReceipt:
        steps = [(step.step, step.experiment_name or "") for step in self.froze]
        if steps != sorted(set(steps)):
            raise ValueError("a freeze names each step once, in order")
        reasons = [left.reason for left in self.left_out]
        if reasons != sorted(set(reasons)):
            raise ValueError("a freeze counts each reason once, in order")
        return self


RunReceipt = Annotated[
    AcquireSourceReceipt
    | EvaluateReproducibilityReceipt
    | CheckWorkingEnvironmentReceipt
    | BuildExperimentEnvironmentReceipt
    | GenerateSbomReceipt
    | CrossCheckSbomReceipt
    | ActivateExperimentEnvironmentReceipt
    | RunExperimentReceipt
    | VerifyExperimentReceipt
    | FreezeWorkingEnvironmentReceipt,
    Field(discriminator="operation"),
]

receipt_adapter: TypeAdapter[RunReceipt] = TypeAdapter(RunReceipt)
