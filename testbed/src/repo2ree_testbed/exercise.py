from __future__ import annotations

import json
from typing import Annotated, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, model_validator

from repo2ree_testbed.api_models import (
    DefinitionPatch,
    InferenceRule,
    ReviewBasis,
    ReviewLaunchMode,
    ScriptKind,
    ScriptTarget,
)
from repo2ree_testbed.showcases import ALL_PROJECTS, ArchiveName, ProjectName, RecipeScript
from repo2ree_testbed.upstream import Release, UpstreamLayout

FORMAT: Final = "repo2ree-exercise/1"

Label = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")]
ExperimentName = Annotated[str, Field(min_length=1)]
SealSignature = Literal["valid", "foreign_key", "other_seal", "other_claim", "tampered"]
ReviewSignature = Literal["valid", "foreign_key", "other_seal", "other_record", "tampered"]
BundleCorruption = Literal["intact", "truncated", "unknown_head", "objects_removed", "file_changed", "foreign_commit"]
ServedOrigin = Literal["git", "tarball"]
GitHistory = Literal["full", "tip"]
FaultKind = Literal["kill", "no_space", "history_locked"]
FaultPoint = Literal["pending", "executing", "completed"]
OwnFile = Literal[".ree/notes.txt"]
KeylessSignature = Literal["keyless"]
ExampleBundle = Literal["ree-hello-world"]
ExperimentRecipe = Annotated[str, Field(pattern=r"^experiments/[A-Za-z0-9_.-]+\.(verify\.)?sh$")]
RecipeFile = Annotated[str, Field(pattern=r"^files/[A-Za-z0-9_][A-Za-z0-9_.-]*$")]
OverlayFile = Annotated[str, Field(pattern=r"^\.ree/[^/].*$")]
ExperimentOutput = Annotated[str, Field(min_length=1)]
RemovedFile = Literal[".ree/notes.txt", ".ree/launch.sh"]
ReadCommand = Literal["status", "show", "log", "machine", "templates"]
CommandWord = Annotated[str, Field(pattern=r"^[a-z][a-z-]*$")]
TemplateName = Annotated[str, Field(pattern=r"^[a-z_]+:[a-z0-9-]+$")]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Uploaded(_Model):
    kind: Literal["uploaded"] = "uploaded"
    project: ProjectName


class Fetched(_Model):
    kind: Literal["fetched"] = "fetched"
    origin: ServedOrigin
    pinned: bool = Field(default=False, exclude_if=lambda pinned: not pinned)
    history: GitHistory | None = Field(default=None, exclude_if=lambda history: history is None)

    @model_validator(mode="after")
    def _a_tarball_has_no_commits(self) -> Self:
        if self.origin != "git" and (self.pinned or self.history is not None):
            raise ValueError("only a git origin pins a commit or keeps a history")
        return self


class Cloned(_Model):
    kind: Literal["cloned"] = "cloned"
    project: ProjectName

    @model_validator(mode="after")
    def _a_project_with_an_origin(self) -> Self:
        if next(project for project in ALL_PROJECTS if project.name == self.project).origin is None:
            raise ValueError(f"{self.project} has no origin to clone")
        return self


class FromRecipe(_Model):
    kind: Literal["recipe"] = "recipe"
    project: ProjectName
    file: RecipeScript | ExperimentRecipe | RecipeFile


class Text(_Model):
    kind: Literal["text"] = "text"
    text: str


type Source = Annotated[Uploaded | Fetched | Cloned, Field(discriminator="kind")]
type ScriptContent = Annotated[FromRecipe | Text, Field(discriminator="kind")]


class _Step(_Model):
    ree: Label
    fails: bool = Field(default=False, exclude_if=lambda fails: not fails)


class InitializeRee(_Step):
    operation: Literal["initialize_ree"] = "initialize_ree"
    name: Annotated[str, Field(min_length=1)] | None = None


class AcquireSource(_Step):
    operation: Literal["acquire_source"] = "acquire_source"
    source: Source


class RemoveSource(_Step):
    operation: Literal["remove_source"] = "remove_source"


class LoadReeBundle(_Step):
    operation: Literal["load_ree_bundle"] = "load_ree_bundle"
    exported_by: Label | None = Field(default=None, exclude_if=lambda exporter: exporter is None)
    via: ArchiveName | None = Field(default=None, exclude_if=lambda archive: archive is None)
    example: ExampleBundle | None = Field(default=None, exclude_if=lambda example: example is None)
    corruption: BundleCorruption = Field(default="intact", exclude_if=lambda corruption: corruption == "intact")

    @model_validator(mode="after")
    def _one_place_the_bundle_comes_from(self) -> Self:
        if (self.exported_by is None) == (self.example is None):
            raise ValueError("a bundle is loaded either from another REE of the exercise or from an example")
        if self.via is not None and self.exported_by is None:
            raise ValueError("only a bundle another REE deposited is fetched from an archive")
        return self


TurnedOnCapture = Literal["file_access"]


class Declare(_Step):
    operation: Literal["declare"] = "declare"
    name: str | None = Field(default=None, exclude_if=lambda value: value is None)
    version: str | None = Field(default=None, exclude_if=lambda value: value is None)
    description: str | None = Field(default=None, exclude_if=lambda value: value is None)
    license: str | None = Field(default=None, exclude_if=lambda value: value is None)
    contributors: tuple[str, ...] = Field(default=(), exclude_if=lambda value: not value)
    artifact_path: str | None = Field(default=None, exclude_if=lambda value: value is None)
    launch: bool | None = Field(default=None, exclude_if=lambda value: value is None)
    experiment: ExperimentName | None = Field(default=None, exclude_if=lambda value: value is None)
    outputs: tuple[ExperimentOutput, ...] = Field(default=(), exclude_if=lambda value: not value)
    turned_on_captures: tuple[TurnedOnCapture, ...] = Field(default=(), exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def _outputs_of_one_experiment(self) -> Self:
        if self.outputs and self.experiment is None:
            raise ValueError("outputs are declared with the experiment they belong to")
        return self


class EditFile(_Step):
    operation: Literal["edit_file"] = "edit_file"
    path: OverlayFile
    content: ScriptContent | None


class Look(_Step):
    operation: Literal["look"] = "look"
    command: ReadCommand
    template: TemplateName | None = Field(default=None, exclude_if=lambda template: template is None)

    @model_validator(mode="after")
    def _only_templates_names_one(self) -> Self:
        if self.template is not None and self.command != "templates":
            raise ValueError("only templates is asked about one template")
        return self


class Help(_Step):
    operation: Literal["help"] = "help"
    command: tuple[CommandWord, ...] = Field(default=(), exclude_if=lambda command: not command)


class Update(_Step):
    operation: Literal["update"] = "update"


class ReviewAll(_Step):
    operation: Literal["review_all"] = "review_all"
    review: Label
    basis: ReviewBasis = "auto"
    launch: ReviewLaunchMode = Field(default="author", exclude_if=lambda value: value == "author")


class ReserveDoi(_Step):
    operation: Literal["reserve_doi"] = "reserve_doi"
    archive: ArchiveName


class Deposit(_Step):
    operation: Literal["deposit"] = "deposit"
    archive: ArchiveName
    publish: bool = True


class PublishUpstream(_Step):
    operation: Literal["publish_upstream"] = "publish_upstream"
    project: ProjectName
    releases: tuple[Release, ...] = Field(min_length=1)
    layout: UpstreamLayout


class PatchReeDefinition(_Step):
    operation: Literal["patch_ree_definition"] = "patch_ree_definition"
    patch: DefinitionPatch
    expected_version: str = Field(default="", exclude_if=lambda version: not version)


class WriteScript(_Step):
    operation: Literal["write_script"] = "write_script"
    script: ScriptKind | OwnFile
    experiment: ExperimentName | None = None
    content: ScriptContent

    @model_validator(mode="after")
    def _experiment_iff_an_experiment_s_script(self) -> Self:
        per_experiment = self.script in {"experiment_run", "experiment_verify"}
        if per_experiment != (self.experiment is not None):
            raise ValueError(f"a {self.script} script {'names' if per_experiment else 'names no'} experiment")
        return self


class RemoveFile(_Step):
    operation: Literal["remove_file"] = "remove_file"
    path: RemovedFile


class SuggestScripts(_Step):
    operation: Literal["suggest_scripts"] = "suggest_scripts"
    targets: tuple[ScriptTarget, ...] = ()
    write: InferenceRule | None = Field(default=None, exclude_if=lambda rule: rule is None)

    @model_validator(mode="after")
    def _one_script_written(self) -> Self:
        if self.write is not None and len(self.targets) != 1:
            raise ValueError("a proposal is written for one target")
        return self


class LintScripts(_Step):
    operation: Literal["lint_scripts"] = "lint_scripts"
    targets: tuple[ScriptTarget, ...] = ()


class EvaluateReproducibility(_Step):
    operation: Literal["evaluate_reproducibility"] = "evaluate_reproducibility"
    strict: bool = False


class CheckWorkingEnvironment(_Step):
    operation: Literal["check_working_environment"] = "check_working_environment"


class BuildExperimentEnvironment(_Step):
    operation: Literal["build_experiment_environment"] = "build_experiment_environment"


class GenerateSbom(_Step):
    operation: Literal["generate_sbom"] = "generate_sbom"


class FreezeWorkingEnvironment(_Step):
    operation: Literal["freeze_working_environment"] = "freeze_working_environment"


class CrossCheckSbom(_Step):
    operation: Literal["cross_check_sbom"] = "cross_check_sbom"


class ActivateExperimentEnvironment(_Step):
    operation: Literal["activate_experiment_environment"] = "activate_experiment_environment"


class RunExperiment(_Step):
    operation: Literal["run_experiment"] = "run_experiment"
    experiment: ExperimentName


class VerifyExperiment(_Step):
    operation: Literal["verify_experiment"] = "verify_experiment"
    experiment: ExperimentName


class SealRee(_Step):
    operation: Literal["seal_ree"] = "seal_ree"
    source_included: bool = True
    experiment_environment_included: bool = True
    results_included: bool = True
    working_environment_included: bool = True


class SignRee(_Step):
    operation: Literal["sign_ree"] = "sign_ree"
    claim: Literal["author_approval"] = "author_approval"
    signature: SealSignature | KeylessSignature = "valid"


class ReviewAcquireSource(_Step):
    operation: Literal["review_acquire_source"] = "review_acquire_source"
    review: Label
    basis: ReviewBasis = "auto"
    launch: ReviewLaunchMode = Field(default="author", exclude_if=lambda value: value == "author")


class ReviewBuildExperimentEnvironment(_Step):
    operation: Literal["review_build_experiment_environment"] = "review_build_experiment_environment"
    review: Label
    basis: ReviewBasis = "auto"


class ReviewActivateExperimentEnvironment(_Step):
    operation: Literal["review_activate_experiment_environment"] = "review_activate_experiment_environment"
    review: Label


class ReviewRunExperiment(_Step):
    operation: Literal["review_run_experiment"] = "review_run_experiment"
    review: Label
    experiment: ExperimentName


class ReviewVerifyExperiment(_Step):
    operation: Literal["review_verify_experiment"] = "review_verify_experiment"
    review: Label
    experiment: ExperimentName
    outputs: Literal["independent", "bundled"] = "independent"


class SignReview(_Step):
    operation: Literal["sign_review"] = "sign_review"
    review: Label
    signature: ReviewSignature | KeylessSignature = "valid"


type Step = Annotated[
    InitializeRee
    | AcquireSource
    | RemoveSource
    | LoadReeBundle
    | PatchReeDefinition
    | WriteScript
    | RemoveFile
    | Declare
    | EditFile
    | Update
    | Look
    | Help
    | ReviewAll
    | ReserveDoi
    | Deposit
    | PublishUpstream
    | SuggestScripts
    | LintScripts
    | EvaluateReproducibility
    | CheckWorkingEnvironment
    | BuildExperimentEnvironment
    | GenerateSbom
    | CrossCheckSbom
    | ActivateExperimentEnvironment
    | RunExperiment
    | VerifyExperiment
    | FreezeWorkingEnvironment
    | SealRee
    | SignRee
    | ReviewAcquireSource
    | ReviewBuildExperimentEnvironment
    | ReviewActivateExperimentEnvironment
    | ReviewRunExperiment
    | ReviewVerifyExperiment
    | SignReview,
    Field(discriminator="operation"),
]


class Fault(_Model):
    step: NonNegativeInt
    kind: FaultKind
    at: FaultPoint


FilePart = Literal["overlay", "records"]
FileChange = Literal["write", "append", "remove", "mode", "add"]
HistoryChange = Literal["commit", "reset", "amend"]


class _Drift(_Model):
    before: NonNegativeInt
    ree: Label
    review: Label | None = None


class FileDrift(_Drift):
    kind: Literal["file"] = "file"
    part: FilePart
    change: FileChange
    pick: NonNegativeInt = 0

    @model_validator(mode="after")
    def _added_where_a_file_is_the_ree_s(self) -> Self:
        if self.part != "overlay" and self.change == "add":
            raise ValueError(f"a file added beside the {self.part} is none of the REE's: add one to the overlay")
        return self


class HistoryDrift(_Drift):
    kind: Literal["history"] = "history"
    change: HistoryChange
    until: NonNegativeInt

    @model_validator(mode="after")
    def _undone_after_it_arose(self) -> Self:
        if self.until <= self.before:
            raise ValueError(f"a history drift before step {self.before} is put back before step {self.until}")
        return self


class RevertedDrift(_Drift):
    kind: Literal["reverted"] = "reverted"
    part: FilePart
    change: FileChange
    pick: NonNegativeInt = 0

    @model_validator(mode="after")
    def _added_where_a_file_is_the_ree_s(self) -> Self:
        if self.part != "overlay" and self.change == "add":
            raise ValueError(f"a file added beside the {self.part} is none of the REE's: add one to the overlay")
        return self


class ReflogDrift(_Drift):
    kind: Literal["reflog"] = "reflog"


type Drift = Annotated[FileDrift | HistoryDrift | RevertedDrift | ReflogDrift, Field(discriminator="kind")]


class Exercise(_Model):
    format: Literal["repo2ree-exercise/1"] = FORMAT
    rees: tuple[Label, ...] = Field(min_length=1)
    steps: tuple[Step, ...]
    faults: tuple[Fault, ...] = ()
    drifts: tuple[Drift, ...] = ()

    @model_validator(mode="after")
    def _every_name_is_the_exercise_s(self) -> Self:
        problems = [f"{label} is named twice" for label in sorted(set(self.rees)) if self.rees.count(label) > 1]
        known = set(self.rees)
        for index, step in enumerate(self.steps):
            if step.ree not in known:
                problems.append(f"step {index} runs in {step.ree}, which the exercise does not name")
            if (
                isinstance(step, LoadReeBundle)
                and step.exported_by is not None
                and step.exported_by not in known - {step.ree}
            ):
                problems.append(f"step {index} loads what {step.exported_by} exports, which is no other REE here")
        faulted = [fault.step for fault in self.faults]
        problems += [f"fault at step {index}, which is no step" for index in faulted if index >= len(self.steps)]
        problems += [f"step {index} has two faults" for index in sorted(set(faulted)) if faulted.count(index) > 1]
        for drift in self.drifts:
            initialized = self.initialized(drift.ree)
            if drift.ree not in known:
                problems.append(f"a drift in {drift.ree}, which the exercise does not name")
            elif drift.before > len(self.steps):
                problems.append(f"a drift before step {drift.before}, which is no step")
            elif initialized is None or drift.before <= initialized:
                problems.append(f"a drift in {drift.ree} before step {drift.before}, before any step initialized it")
            elif isinstance(drift, HistoryDrift) and drift.until > len(self.steps):
                problems.append(f"a drift put back before step {drift.until}, which is no step")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def initialized(self, ree: Label) -> int | None:
        return next(
            (index for index, step in enumerate(self.steps) if isinstance(step, InitializeRee) and step.ree == ree),
            None,
        )


def schema_document() -> str:
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "urn:repo2ree:exercise:1",
        **Exercise.model_json_schema(),
    }
    return json.dumps(schema, indent=2, ensure_ascii=False) + "\n"
