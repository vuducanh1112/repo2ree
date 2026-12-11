from __future__ import annotations

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from repo2ree_ree.capture import Capture, NotCaptured, OptInCapture, RunCaptures, ScriptCaptures
from repo2ree_ree.dependency import PackageEcosystem
from repo2ree_ree.environment import EnvironmentObservation
from repo2ree_ree.hardware import HardwareComparison, RequirementCheck, RequirementVerdict, requirements_verdict
from repo2ree_ree.primitives import (
    Digest,
    GitRevision,
    LaunchOption,
    ReePath,
    RunId,
    SourceHistory,
    SourceType,
    Swhid,
    UtcInstant,
    VariableName,
    WorkspacePath,
)
from repo2ree_ree.receipt import Launched, LfsFile, OverlayDigest
from repo2ree_ree.tracing import TracedComparison
from repo2ree_ree.variables import ObservedVariables, VariableComparison

ReviewStatus = Literal["running", "completed", "failed", "canceled"]
ReviewStepKey = Literal[
    "acquire_source", "build_experiment_environment", "activate_experiment_environment", "experiments", "verifications"
]
ComparisonVerdict = Literal["identical", "different", "inconclusive"]
ExperimentEnvironmentVerdict = Literal["identical", "equivalent", "different", "inconclusive"]
ActivationVerdict = Literal["passed", "failed"]
ExperimentVerdict = Literal["identical", "reproduced", "unverified", "different", "inconclusive"]
VerificationVerdict = Literal["holds", "fails", "inconclusive"]

EvidenceBasis = Literal["independent", "bundled"]
ReviewLaunchMode = Literal["author", "native"]


class _ReviewModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


ReviewExecutionStatus = Literal["succeeded", "failed"]


class ReviewLaunch(_ReviewModel):
    mode: ReviewLaunchMode = "author"
    options: tuple[LaunchOption, ...] = ()

    @model_validator(mode="after")
    def _options_need_a_launch(self) -> ReviewLaunch:
        if self.mode == "native" and self.options:
            raise ValueError("launch options apply to the author's launch, not to a native one")
        return self


class ReviewReceiptEnvelope(_ReviewModel):
    schema_version: Literal[1] = 1
    run_id: RunId
    started_at: UtcInstant
    finished_at: UtcInstant
    duration_ms: int = Field(ge=0)
    recorded_at: UtcInstant
    status: ReviewExecutionStatus


class ReviewAcquireSourceReceipt(ReviewReceiptEnvelope):
    operation: Literal["acquire_source"] = "acquire_source"
    origin_url: str | None = None
    source_type: SourceType
    requested_ref: str | None = None
    expected_swhid: Swhid | None = None
    observed_swhid: Swhid | None = None
    expected_revision: GitRevision | None = None
    observed_revision: GitRevision | None = None
    history: SourceHistory | None = None
    lfs_files: tuple[LfsFile, ...] = ()


class ReviewBuildExperimentEnvironmentReceipt(ReviewReceiptEnvelope):
    operation: Literal["build_experiment_environment"] = "build_experiment_environment"
    build_experiment_environment_script_path: ReePath | None = None
    build_experiment_environment_script_digest: Digest | None = None
    artifact_path: WorkspacePath
    produced_artifact_digest: Digest
    overlay_digest: OverlayDigest
    launch_script_digest: Digest | None = None
    launched: Launched | None = None
    working_environment: EnvironmentObservation = Field(
        description="Where the build ran, or where the author's check ran when the review took the bundled build."
    )
    captured: RunCaptures | None = None

    @property
    def captures(self) -> RunCaptures | None:
        return self.captured


class ReviewActivation(_ReviewModel):
    activate_experiment_environment_script_digest: Digest
    experiment_environment_path: WorkspacePath | None = None
    experiment_environment_digest: Digest | None = None
    experiment_environment: EnvironmentObservation = Field(
        description="The environment the activation entered, observed from inside it."
    )
    variables: ObservedVariables | NotCaptured = Field(
        description="The variables inside the experiment environment, each told by whether the activation set it."
    )


class ReviewExperimentRun(_ReviewModel):
    run_script_path: ReePath
    run_script_digest: Digest
    exit_code: int | None = None
    produced_output_digest: Digest | None = None
    captured: ScriptCaptures | None = None


class ReviewActivateExperimentEnvironmentReceipt(ReviewReceiptEnvelope):
    operation: Literal["activate_experiment_environment"] = "activate_experiment_environment"
    exit_code: int | None = None
    launch_script_digest: Digest | None = None
    launched: Launched | None = None
    working_environment: EnvironmentObservation
    activation: ReviewActivation
    captured: ScriptCaptures | None = None

    @property
    def captures(self) -> RunCaptures | None:
        return _entered(self.activation, self.captured)


class ReviewRunExperimentReceipt(ReviewReceiptEnvelope):
    operation: Literal["run_experiment"] = "run_experiment"
    experiment_name: str = Field(min_length=1)
    launch_script_digest: Digest | None = None
    launched: Launched | None = None
    working_environment: EnvironmentObservation
    activation: ReviewActivation
    run: ReviewExperimentRun

    @property
    def captures(self) -> RunCaptures | None:
        return _entered(self.activation, self.run.captured)


class ReviewVerifyExperimentReceipt(ReviewReceiptEnvelope):
    operation: Literal["verify_experiment"] = "verify_experiment"
    experiment_name: str = Field(min_length=1)
    outputs_basis: EvidenceBasis
    verify_script_path: ReePath
    verify_script_digest: Digest
    exit_code: int | None = None
    verified_output_digest: Digest
    launch_script_digest: Digest | None = None
    launched: Launched | None = None
    working_environment: EnvironmentObservation
    captured: RunCaptures | None = None

    @property
    def captures(self) -> RunCaptures | None:
        return self.captured


def _entered(activation: ReviewActivation, captured: ScriptCaptures | None) -> RunCaptures | None:
    if captured is None:
        return None
    return RunCaptures(
        processes=captured.processes,
        network=captured.network,
        file_access=captured.file_access,
        variables=activation.variables,
        workspace_writes=captured.workspace_writes,
    )


class SourceComparison(_ReviewModel):
    policy: Literal["swhid"] = "swhid"
    basis: EvidenceBasis = "independent"
    expected_swhid: str | None = None
    observed_swhid: str | None = None
    expected_revision: GitRevision | None = None
    observed_revision: GitRevision | None = None
    history_failure: str | None = None
    lfs_failure: str | None = None
    verdict: ComparisonVerdict


class PackageDeltaRecord(_ReviewModel):
    ecosystem: PackageEcosystem
    name: str
    expected_version: str | None = None
    observed_version: str | None = None


class ExperimentEnvironmentComparison(_ReviewModel):
    policy: Literal["sbom-closure"] = "sbom-closure"
    basis: EvidenceBasis = "independent"
    verdict: ExperimentEnvironmentVerdict
    expected_artifact_digest: str | None = None
    observed_artifact_digest: str | None = None
    expected_sbom_digest: str | None = None
    observed_sbom_digest: str | None = None
    sbom_tool_version: str | None = None
    expected_package_total: int = 0
    observed_package_total: int = 0
    matched: int = 0
    missing_count: int = 0
    extra_count: int = 0
    version_mismatch_count: int = 0
    advisory_count: int = 0
    missing: list[PackageDeltaRecord] = Field(default_factory=list)
    extra: list[PackageDeltaRecord] = Field(default_factory=list)
    version_mismatches: list[PackageDeltaRecord] = Field(default_factory=list)
    advisory: list[PackageDeltaRecord] = Field(default_factory=list)
    variables: VariableComparison | None = None
    hardware: HardwareComparison | None = None
    traced: TracedComparison | None = Field(
        default=None, description="What the two runs did differently, for information: it decides no verdict."
    )


class ActivationOutcome(_ReviewModel):
    policy: Literal["activation"] = "activation"
    source_basis: EvidenceBasis
    experiment_environment_basis: EvidenceBasis
    verdict: ActivationVerdict
    experiment_environment_digest: str | None = None
    exit_code: int | None = None
    variables: VariableComparison | None = None
    hardware: HardwareComparison | None = None
    traced: TracedComparison | None = Field(
        default=None, description="What the two runs did differently, for information: it decides no verdict."
    )


class ExperimentVerification(_ReviewModel):
    policy: Literal["verify-script"] = "verify-script"
    outputs_basis: EvidenceBasis
    verdict: VerificationVerdict
    verify_script_path: str
    expected_verify_script_digest: str | None = None
    verify_script_digest: str | None = None
    expected_output_digest: str | None = None
    verified_output_digest: str | None = None
    exit_code: int | None = None
    variables: VariableComparison | None = None
    hardware: HardwareComparison | None = None
    traced: TracedComparison | None = Field(
        default=None, description="What the two runs did differently, for information: it decides no verdict."
    )


class ExperimentComparison(_ReviewModel):
    policy: Literal["outputs-then-verify-script"] = "outputs-then-verify-script"
    source_basis: EvidenceBasis
    experiment_environment_basis: EvidenceBasis
    verdict: ExperimentVerdict
    experiment_name: str
    expected_activate_experiment_environment_script_digest: str | None = None
    activate_experiment_environment_script_digest: str | None = None
    expected_launch_script_digest: str | None = None
    launch_script_digest: str | None = None
    run_exit_code: int | None = None
    expected_output_digest: str | None = None
    observed_output_digest: str | None = None
    experiment_environment_digest: str | None = None
    variables: VariableComparison | None = None
    hardware: HardwareComparison | None = None
    traced: TracedComparison | None = Field(
        default=None, description="What the two runs did differently, for information: it decides no verdict."
    )
    requirement_checks: tuple[RequirementCheck, ...] = Field(
        default=(), description="The reviewer's machine, as its run recorded it, against what the REE needs."
    )
    requirements_verdict: RequirementVerdict | None = None
    verification: ExperimentVerification | None = None

    @model_validator(mode="after")
    def _verdict_of_checks(self) -> Self:
        if self.requirements_verdict != requirements_verdict(self.requirement_checks):
            raise ValueError("the requirements verdict is not the one its checks give")
        return self


class ReviewStepState(_ReviewModel):
    step: ReviewStepKey
    status: ReviewStatus
    started_at: UtcInstant
    updated_at: UtcInstant
    failure: str | None = None


class ReviewReceipts(_ReviewModel):
    acquire_source: ReviewAcquireSourceReceipt | None = None
    build_experiment_environment: ReviewBuildExperimentEnvironmentReceipt | None = None
    activate_experiment_environment: ReviewActivateExperimentEnvironmentReceipt | None = None
    experiments: list[ReviewRunExperimentReceipt] = Field(default_factory=list)
    verifications: list[ReviewVerifyExperimentReceipt] = Field(default_factory=list)


class ReviewSubject(_ReviewModel):
    name: str
    version: str = ""
    ree_digest: Digest
    experiments: tuple[str, ...] = ()


class ReviewMachine(_ReviewModel):
    system: str = Field(min_length=1)
    architecture: str = Field(min_length=1)


class ReviewRecord(_ReviewModel):
    review_id: str
    subject: ReviewSubject
    machine: ReviewMachine
    created_at: UtcInstant
    updated_at: UtcInstant
    status: ReviewStatus
    launch: ReviewLaunch = Field(default_factory=ReviewLaunch)
    recorded_variables: tuple[VariableName, ...] = ()
    turned_off_captures: tuple[Capture, ...] = ()
    turned_on_captures: tuple[OptInCapture, ...] = ()
    steps: list[ReviewStepState] = Field(default_factory=list)
    receipts: ReviewReceipts = Field(default_factory=ReviewReceipts)
    source_comparison: SourceComparison | None = None
    experiment_environment_comparison: ExperimentEnvironmentComparison | None = None
    activation_outcome: ActivationOutcome | None = None
    experiment_comparisons: list[ExperimentComparison] = Field(default_factory=list)
    failure: str | None = None


class ReviewSet(_ReviewModel):
    reviews: list[ReviewRecord] = Field(default_factory=list)
