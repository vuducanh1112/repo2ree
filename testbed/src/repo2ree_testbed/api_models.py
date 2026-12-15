from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer

RunStatus = Literal["queued", "provisioning", "running", "canceling", "succeeded", "failed", "canceled"]
ReviewStatus = Literal["running", "completed", "failed", "canceled"]
ComparisonBasis = Literal["independent", "bundled"]
ReviewBasis = Literal["auto", "independent", "bundled"]
ReviewLaunchMode = Literal["author", "native", "frozen"]
SourceVerdict = Literal["identical", "different", "inconclusive"]
ExperimentEnvironmentVerdict = Literal["identical", "equivalent", "different", "inconclusive"]
ExperimentVerdict = Literal["identical", "reproduced", "unverified", "different", "inconclusive"]
ReceiptSourceType = Literal["", "git", "hg", "svn", "cvs", "bzr", "tarball", "zip"]
AcquirableSourceType = Literal["git", "tarball", "zip"]
Evidence = Literal["missing", "current", "stale", "not_applicable"]
ScriptKind = Literal[
    "build_experiment_environment",
    "activate_experiment_environment",
    "experiment_run",
    "experiment_verify",
    "launch",
    "check_working_environment",
]
InferenceStatus = Literal["complete", "needs_input", "not_inferred"]


class InferenceRule(StrEnum):
    DOCKERFILE = "single-project-root-dockerfile-v1"
    PIP_REQUIREMENTS = "root-pip-requirements-v1"
    DOCKER_ACTIVATE = "docker-activate-experiment-environment-v1"
    VENV_ACTIVATE = "venv-activate-experiment-environment-v1"
    PODMAN_BUILD = "single-project-root-containerfile-podman"
    PODMAN_ACTIVATE = "podman-activate-experiment-environment"
    SLURM_LAUNCH = "slurm-job-step-launch"


class InferenceDag(StrEnum):
    BUILD_EXPERIMENT_ENVIRONMENT = "build-experiment-environment-inference"


class _Response(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


class _Payload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Run(_Response):
    run_id: str
    status: RunStatus


class SourceComparison(_Response):
    basis: ComparisonBasis
    verdict: SourceVerdict
    expected_revision: str | None = None
    observed_revision: str | None = None
    history_failure: str | None = None
    lfs_failure: str | None = None


class PackageDelta(_Response):
    name: str
    expected_version: str | None = None
    observed_version: str | None = None


class ExperimentEnvironmentComparison(_Response):
    basis: ComparisonBasis
    verdict: ExperimentEnvironmentVerdict
    missing_count: int
    extra_count: int
    version_mismatches: list[PackageDelta] = Field(default_factory=list)


class ExperimentVerification(_Response):
    outputs_basis: ComparisonBasis
    verdict: Literal["holds", "fails", "inconclusive"]
    exit_code: int | None = None


class ExperimentComparison(_Response):
    experiment_name: str
    source_basis: ComparisonBasis
    experiment_environment_basis: ComparisonBasis
    verdict: ExperimentVerdict
    verification: ExperimentVerification | None = None
    run_exit_code: int | None = None
    expected_output_digest: str | None = None
    observed_output_digest: str | None = None


class Launched(_Response):
    node: str
    slurm_job_id: str | None = None


class ReviewRunExperimentReceipt(_Response):
    experiment_name: str
    launched: Launched | None = None


class LfsFile(_Response):
    path: str
    digest: str
    size: int


class ReviewAcquireSourceReceipt(_Response):
    lfs_files: tuple[LfsFile, ...] = ()


class ReviewReceipts(_Response):
    acquire_source: ReviewAcquireSourceReceipt | None = None
    experiments: tuple[ReviewRunExperimentReceipt, ...] = ()


class Review(_Response):
    review_id: str
    status: ReviewStatus
    source_comparison: SourceComparison | None = None
    experiment_environment_comparison: ExperimentEnvironmentComparison | None = None
    experiment_comparisons: tuple[ExperimentComparison, ...] = ()
    receipts: ReviewReceipts = ReviewReceipts()


class ReviewSet(_Response):
    reviews: tuple[Review, ...] = ()


class AcquireSourceReceipt(_Response):
    source_type: ReceiptSourceType
    origin_url: str | None = None
    resolved_revision: str | None = None
    history: Literal["full", "tip"] | None = None
    observed_swhid: str | None = None
    lfs_files: tuple[LfsFile, ...] = ()


class GenerateSbomReceipt(_Response):
    sbom_path: str | None = None


class CrossCheckSbomReceipt(_Response):
    declared_direct_total: int
    observed_matched: int
    version_mismatches: int


class ObservedLimits(_Response):
    usable_cpus: int


class ObservedHost(_Response):
    container: str | None = None


class ObservedHardware(_Response):
    host: ObservedHost
    limits: ObservedLimits


class ObservedKernel(_Response):
    release: str


class ObservedSoftware(_Response):
    tool_version: str
    packages: int


class EnvironmentObservation(_Response):
    hardware: NotCaptured | ObservedHardware
    kernel: NotCaptured | ObservedKernel
    software: NotCaptured | ObservedSoftware


class CheckWorkingEnvironmentReceipt(_Response):
    working_environment: EnvironmentObservation


class BuildExperimentEnvironmentReceipt(_Response):
    working_environment: EnvironmentObservation


class ObservedVariable(_Response):
    name: str
    value: str | None = None
    set_by: Literal["inherited", "activation"]


class ObservedVariables(_Response):
    variables: list[ObservedVariable] = Field(default_factory=list)

    def named(self, name: str) -> ObservedVariable | None:
        return next((variable for variable in self.variables if variable.name == name), None)


class WorkspaceWrite(_Response):
    path: str
    change: Literal["created", "modified", "deleted"]


class WorkspaceWrites(_Response):
    created: int
    modified: int
    deleted: int
    listed: list[WorkspaceWrite] = Field(default_factory=list)


class NotCaptured(_Response):
    reason: Literal["turned_off", "failed"]
    detail: str | None = None


class ExecutedProgram(_Response):
    program: str


class ProcessesStarted(_Response):
    started: int
    programs: list[ExecutedProgram] = Field(default_factory=list)


class ScriptCaptures(_Response):
    processes: NotCaptured | ProcessesStarted
    workspace_writes: NotCaptured | WorkspaceWrites


class Activation(_Response):
    experiment_environment: EnvironmentObservation
    variables: NotCaptured | ObservedVariables


class ExperimentRun(_Response):
    captured: ScriptCaptures | None = None


class RunExperimentReceipt(_Response):
    launched: Launched | None = None
    working_environment: EnvironmentObservation
    activation: Activation
    run: ExperimentRun


class Receipts(_Response):
    acquire_source: AcquireSourceReceipt | None = None
    check_working_environment: CheckWorkingEnvironmentReceipt | None = None
    build_experiment_environment: BuildExperimentEnvironmentReceipt | None = None
    generate_sbom: GenerateSbomReceipt | None = None
    cross_check_sbom: CrossCheckSbomReceipt | None = None
    experiments: dict[str, RunExperimentReceipt] = Field(default_factory=dict)


class Catalog(_Response):
    version: str = ""
    description: str = ""
    license: str | None = None
    dois: list[str] = Field(default_factory=list)


class DoiReservation(_Response):
    archive: str
    doi: str
    record_url: str


class Deposit(_Response):
    archive: str
    doi: str
    record_url: str
    ree_digest: str
    link: Literal["declared", "archive_only"]
    file_name: str
    size: int
    md5: str
    uploaded: bool
    state: Literal["draft", "published"]


class Cpu(_Response):
    vendor: str
    cores_per_cpu: int


class Hardware(_Response):
    cpus: dict[str, Cpu] = {}


class Definition(_Response):
    name: str = ""
    catalog: Catalog = Catalog()
    hbom: Hardware | None = None


class Subject(_Response):
    definition: Definition = Definition()
    receipts: Receipts = Receipts()


class Seal(_Response):
    ree_digest: str


class Ree(_Response):
    subject: Subject = Subject()
    seal: Seal | None = None


class ReeDocument(_Response):
    ree: Ree


class StepAudit(_Response):
    evidence: Evidence


class Audit(_Response):
    acquire_source: StepAudit
    evaluate_reproducibility: StepAudit
    build_experiment_environment: StepAudit
    generate_sbom: StepAudit
    cross_check_sbom: StepAudit
    activate_experiment_environment: StepAudit


class ReeState(_Response):
    audit: Audit


class ScriptCandidate(_Response):
    inference_rule: str
    body: str | None


class Decision(_Response):
    dag: str


class InferenceResult(_Response):
    status: InferenceStatus
    candidates: tuple[ScriptCandidate, ...] = ()
    decision: Decision

    def first_body(self) -> str:
        return next(candidate.body for candidate in self.candidates if candidate.body)

    def body_of(self, rule: InferenceRule) -> str:
        return next(
            candidate.body for candidate in self.candidates if candidate.inference_rule == rule and candidate.body
        )

    def rules(self) -> frozenset[str]:
        return frozenset(candidate.inference_rule for candidate in self.candidates)


class InferenceReport(_Response):
    results: tuple[InferenceResult, ...]


class SourceAcquire(_Payload):
    origin_url: str
    source_type: AcquirableSourceType
    revision: str | None = None


class SourceReviewRequest(_Payload):
    basis: ReviewBasis


class BuildExperimentEnvironmentReviewRequest(_Payload):
    basis: ReviewBasis


class ScriptTarget(_Payload):
    kind: ScriptKind
    experiment_name: str | None = None


class GenerateScripts(_Payload):
    targets: tuple[ScriptTarget, ...]


class CatalogPatch(_Payload):
    version: str
    description: str


class HardwarePatch(_Payload):
    cpus: dict[str, Cpu]


class ExperimentPatch(_Payload):
    name: str
    output_paths: tuple[str, ...]


class ExperimentEnvironmentPatch(_Payload):
    artifact_path: str | None

    @model_serializer(mode="plain")
    def _undeclared_is_null(self) -> dict[str, str | None]:
        return {"artifact_path": self.artifact_path}


class DefinitionPatch(_Payload):
    name: str | None = None
    catalog: CatalogPatch | None = None
    hbom: HardwarePatch | None = None
    experiment_environment: ExperimentEnvironmentPatch | None = None
    experiments: tuple[ExperimentPatch, ...] | None = None


CONTRACT_SCHEMAS: dict[type[BaseModel], str] = {
    Run: "RunSummary",
    SourceComparison: "SourceComparison",
    ExperimentEnvironmentComparison: "ExperimentEnvironmentComparison",
    ExperimentComparison: "ExperimentComparison",
    Review: "ReviewRecord",
    ReviewSet: "ReviewSet",
    ReviewReceipts: "ReviewReceipts",
    AcquireSourceReceipt: "AcquireSourceReceipt",
    GenerateSbomReceipt: "GenerateSbomReceipt",
    RunExperimentReceipt: "RunExperimentReceipt",
    ReviewRunExperimentReceipt: "ReviewRunExperimentReceipt",
    Launched: "Launched",
    Receipts: "ReeReceipts",
    Catalog: "ReeCatalogMetadata",
    Hardware: "HardwareDefinition",
    Definition: "ReeDefinition-Output",
    Subject: "ReeSubject",
    Seal: "ReeSeal",
    Ree: "Ree",
    ReeDocument: "ReeDocument",
    StepAudit: "StepAudit",
    Audit: "ReeAudit",
    ReeState: "ReeState",
    ScriptCandidate: "ScriptCandidate",
    Decision: "DecisionTrace",
    InferenceResult: "TargetInferenceResult",
    InferenceReport: "InferenceReport",
    SourceAcquire: "AcquireSourcePayload",
    SourceReviewRequest: "ReviewAcquireSourcePayload",
    BuildExperimentEnvironmentReviewRequest: "ReviewBuildExperimentEnvironmentPayload",
    ScriptTarget: "ScriptTargetSelectorPayload",
    GenerateScripts: "SuggestScriptsPayload",
    CatalogPatch: "ReeCatalogMetadata",
    HardwarePatch: "HardwareDefinition",
    ExperimentPatch: "ExperimentDefinition",
    DefinitionPatch: "ReeDefinition-Input",
}
