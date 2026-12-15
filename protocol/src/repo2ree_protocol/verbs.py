from __future__ import annotations

from typing import get_args

from pydantic import BaseModel

from repo2ree_protocol.argv import encode_args
from repo2ree_protocol.command import (
    AcquireSourceCommand,
    ActivateExperimentEnvironmentCommand,
    BuildExperimentEnvironmentCommand,
    CheckWorkingEnvironmentCommand,
    Command,
    CrossCheckSbomCommand,
    EvaluateReproducibilityCommand,
    FreezeWorkingEnvironmentCommand,
    GenerateSbomCommand,
    LintScriptsCommand,
    LoadReeBundleCommand,
    PatchReeDefinitionCommand,
    RemoveFileCommand,
    RemoveSourceCommand,
    ReviewAcquireSourceCommand,
    ReviewActivateExperimentEnvironmentCommand,
    ReviewBuildExperimentEnvironmentCommand,
    ReviewRunExperimentCommand,
    ReviewVerifyExperimentCommand,
    RunExperimentCommand,
    SealReeCommand,
    SignReeCommand,
    SignReviewCommand,
    SuggestScriptsCommand,
    VerifyExperimentCommand,
    WriteScriptCommand,
)

REVIEW = "review"


def command_types() -> tuple[type[BaseModel], ...]:
    return get_args(get_args(Command)[0])


def words_of(operation: str) -> tuple[str, ...]:
    if operation.startswith(f"{REVIEW}_"):
        return (REVIEW, operation.removeprefix(f"{REVIEW}_").replace("_", "-"))
    return (operation.replace("_", "-"),)


VERBS: dict[type[BaseModel], tuple[str, ...]] = {
    command: words_of(str(command.model_fields["operation"].default)) for command in command_types()
}

SUMMARIES: dict[type[BaseModel], str] = {
    AcquireSourceCommand: "Acquire the REE's source from an origin (--origin-url) or an archive (--archive)",
    RemoveSourceCommand: "Remove the REE's source, keeping its scripts and definition",
    LoadReeBundleCommand: "Replace the REE with a bundle (--archive), sealed or draft",
    SuggestScriptsCommand: "Propose scripts for the REE from its source and this machine",
    LintScriptsCommand: "Check the REE's scripts",
    WriteScriptCommand: "Write one of the REE's files under .ree/ from stdin",
    RemoveFileCommand: "Remove a file under .ree/ that is not a required script",
    PatchReeDefinitionCommand: "Declare the REE's name, catalog entry, experiment environment and experiments",
    CheckWorkingEnvironmentCommand: "Run the REE's check script in its working environment",
    BuildExperimentEnvironmentCommand: "Build the experiment environment from the REE build script",
    ActivateExperimentEnvironmentCommand: (
        "Run the activation alone: it enters the experiment environment and hands over"
    ),
    RunExperimentCommand: "Run a named experiment and verify its result",
    VerifyExperimentCommand: "Check an experiment's kept outputs with its verify script",
    GenerateSbomCommand: "List the software in the experiment environment (SBOM)",
    CrossCheckSbomCommand: "Check the SBOM against the dependencies the source declares",
    EvaluateReproducibilityCommand: "Score how fully the source pins its dependencies",
    FreezeWorkingEnvironmentCommand: (
        "Freeze what the steps used of this machine, the working environment, from their file access lists"
    ),
    SealReeCommand: "Seal the REE: freeze it and its evidence under one digest",
    SignReeCommand: "Sign the sealed REE with Sigstore, or add a bundle signed elsewhere (--bundle)",
    ReviewAcquireSourceCommand: "Open a review: acquire the source into an attempt of its own",
    ReviewBuildExperimentEnvironmentCommand: "Rebuild the experiment environment in the review, or certify the REE's",
    ReviewActivateExperimentEnvironmentCommand: "Test the activation in the review",
    ReviewRunExperimentCommand: "Reproduce one experiment in the review and compare its outputs with the author's",
    ReviewVerifyExperimentCommand: "Check an experiment's outputs in the review: its own (default) or the author's",
    SignReviewCommand: "Sign a review with Sigstore, or add a bundle signed elsewhere (--bundle)",
}


ALONE: dict[type[BaseModel], tuple[str, ...]] = {RunExperimentCommand: ("--no-verify",)}


def to_argv(cmd: Command) -> tuple[list[str], bytes | None]:
    words, stdin = encode_args(cmd.args)
    return [*VERBS[type(cmd)], *ALONE.get(type(cmd), ()), *words], stdin
