from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, TypeAdapter

from repo2ree_protocol.inference import InferenceReport
from repo2ree_protocol.lint import LintReport
from repo2ree_protocol.result import ActionResult
from repo2ree_ree.model import ReeDefinition
from repo2ree_ree.primitives import Digest, UtcInstant
from repo2ree_ree.receipt import (
    ActivateExperimentEnvironmentReceipt,
    BuildExperimentEnvironmentReceipt,
    CheckWorkingEnvironmentReceipt,
    CrossCheckSbomReceipt,
    FreezeWorkingEnvironmentReceipt,
    GenerateSbomReceipt,
    RunExperimentReceipt,
    VerifyExperimentReceipt,
)
from repo2ree_ree.review import (
    ActivationOutcome,
    ExperimentComparison,
    ExperimentEnvironmentComparison,
    ReviewAcquireSourceReceipt,
    ReviewActivateExperimentEnvironmentReceipt,
    ReviewBuildExperimentEnvironmentReceipt,
    ReviewRunExperimentReceipt,
    ReviewVerifyExperimentReceipt,
    SourceComparison,
)
from repo2ree_ree.signature import SignatureClaim


class NoOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReviewAcquireSourceOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review_id: str
    receipt: ReviewAcquireSourceReceipt
    comparison: SourceComparison


class ReviewBuildExperimentEnvironmentOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review_id: str
    receipt: ReviewBuildExperimentEnvironmentReceipt
    comparison: ExperimentEnvironmentComparison


class ReviewActivateExperimentEnvironmentOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review_id: str
    receipt: ReviewActivateExperimentEnvironmentReceipt
    outcome: ActivationOutcome


class ReviewRunExperimentOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review_id: str
    experiment_name: str
    receipt: ReviewRunExperimentReceipt
    comparison: ExperimentComparison


class ReviewVerifyExperimentOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review_id: str
    experiment_name: str
    receipt: ReviewVerifyExperimentReceipt
    comparison: ExperimentComparison


class AcquireSourceOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["download", "upload"]
    origin_url: str | None = None
    source_type: str
    requested_ref: str | None = None
    resolved_revision: str | None = None
    history: Literal["full", "tip"] | None = None
    upload_token: str | None = None
    archive_name: str | None = None
    snapshot_digest: str
    swhid: str | None = None


class BundleLoadOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    imported_heads: dict[str, str] = {}
    sealed: bool
    ree_digest: str | None
    source_restored: bool
    overlay_files: int
    artifact_files: int


class LoadReeBundleOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    archive_name: str
    loaded: BundleLoadOutputs


class VersionConflictOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    error_code: Literal["version_conflict"] = "version_conflict"
    path: str | None = None
    expected_version: str
    actual_version: str | None

    def as_outputs(self) -> dict[str, Any]:
        return self.model_dump(exclude={"path"} if self.path is None else set())


class BuildExperimentEnvironmentOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    build_experiment_environment_script_path: str
    container_exit_code: int
    receipt: BuildExperimentEnvironmentReceipt


class GenerateSbomOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sbom_relative_path: str
    experiment_environment_relative_path: str
    format: str
    receipt: GenerateSbomReceipt


class FreezeWorkingEnvironmentOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root_relative_path: str
    manifest_relative_path: str
    receipt: FreezeWorkingEnvironmentReceipt


class CrossCheckSbomOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_relative_path: str
    sbom_relative_path: str
    cross_check: dict[str, Any]
    receipt: CrossCheckSbomReceipt


class EvaluateOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dependency_count: int
    manifest_count: int
    dependency_level: int
    environment_level: int
    machine_level: int
    detected_dependencies: str
    report: dict[str, Any]


class RunnableOperationOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject_name: str
    exit_code: int | None = None
    experiment_environment_path: str = ""
    receipt: ActivateExperimentEnvironmentReceipt | RunExperimentReceipt | CheckWorkingEnvironmentReceipt | None = None


class VerifyExperimentOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    experiment_name: str
    exit_code: int | None = None
    verdict: Literal["pass", "fail"]
    receipt: VerifyExperimentReceipt | None = None


class SealOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    sealed_at: UtcInstant
    ree_digest: Digest
    input_bytes: int
    entry_count: int


class SignOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    claim: SignatureClaim
    path: str
    ree_digest: Digest


class SignReviewOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    review_id: str
    path: str
    ree_digest: Digest


class BuildExperimentEnvironmentFailureOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    build_experiment_environment_script_path: str
    container_exit_code: int | None


class PatchReeDefinitionOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: str
    definition: ReeDefinition


class LintScriptsOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reports: list[LintReport]
    missing_scripts: list[str]


OUTPUTS: dict[str, Any] = {
    "review_acquire_source": ReviewAcquireSourceOutputs,
    "review_build_experiment_environment": ReviewBuildExperimentEnvironmentOutputs,
    "review_activate_experiment_environment": ReviewActivateExperimentEnvironmentOutputs,
    "review_run_experiment": ReviewRunExperimentOutputs,
    "review_verify_experiment": ReviewVerifyExperimentOutputs,
    "acquire_source": AcquireSourceOutputs,
    "load_ree_bundle": LoadReeBundleOutputs,
    "write_script": NoOutputs | VersionConflictOutputs,
    "remove_file": NoOutputs,
    "patch_ree_definition": PatchReeDefinitionOutputs | VersionConflictOutputs,
    "remove_source": NoOutputs,
    "build_experiment_environment": BuildExperimentEnvironmentOutputs | BuildExperimentEnvironmentFailureOutputs,
    "generate_sbom": GenerateSbomOutputs,
    "cross_check_sbom": CrossCheckSbomOutputs,
    "evaluate_reproducibility": EvaluateOutputs,
    "run_experiment": RunnableOperationOutputs,
    "verify_experiment": VerifyExperimentOutputs,
    "freeze_working_environment": FreezeWorkingEnvironmentOutputs,
    "activate_experiment_environment": RunnableOperationOutputs,
    "check_working_environment": RunnableOperationOutputs,
    "suggest_scripts": InferenceReport,
    "lint_scripts": LintScriptsOutputs,
    "seal_ree": SealOutputs,
    "sign_ree": SignOutputs,
    "sign_review": SignReviewOutputs,
}

_ADAPTERS = {operation: TypeAdapter(shape) for operation, shape in OUTPUTS.items()}


def outputs_of(operation: str, result: ActionResult) -> BaseModel:
    model: BaseModel = _ADAPTERS[operation].validate_python(result.outputs)
    return model


def validate_outputs(operation: str, result: ActionResult) -> None:
    if result.outputs or result.status == "succeeded":
        outputs_of(operation, result)
