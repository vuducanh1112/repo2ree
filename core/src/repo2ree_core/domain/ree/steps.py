from __future__ import annotations

from collections.abc import Callable

from pydantic import BaseModel

from repo2ree_protocol.audit import ReeAudit, StepAudit
from repo2ree_protocol.catalog import ReeStep, ReeStepKey, ReeSteps, ReeStepState, ReeStepStatus
from repo2ree_protocol.command import (
    AcquireSourceCommand,
    ActivateExperimentEnvironmentCommand,
    BuildExperimentEnvironmentCommand,
    CheckWorkingEnvironmentCommand,
    CrossCheckSbomCommand,
    EvaluateReproducibilityCommand,
    GenerateSbomCommand,
    PatchReeDefinitionCommand,
    RunExperimentCommand,
    SealReeCommand,
    SuggestScriptsCommand,
    VerifyExperimentCommand,
)
from repo2ree_protocol.verbs import VERBS
from repo2ree_ree.hardware import HardwareObservation
from repo2ree_ree.model import Ree

UPDATE = "update"


def _commands(*commands: type[BaseModel], update: bool = True) -> list[str]:
    return [*(" ".join(VERBS[command]) for command in commands), *((UPDATE,) if update else ())]


REE_STEPS: tuple[ReeStep, ...] = (
    ReeStep(key="acquire_source", order=1, commands=_commands(AcquireSourceCommand, update=False)),
    ReeStep(key="metadata", order=2, commands=_commands(PatchReeDefinitionCommand, update=False)),
    ReeStep(key="hardware", order=3, optional=True, commands=_commands(PatchReeDefinitionCommand, update=False)),
    ReeStep(
        key="check_working_environment",
        order=4,
        commands=_commands(CheckWorkingEnvironmentCommand),
    ),
    ReeStep(
        key="evaluate_reproducibility",
        order=5,
        requires=["acquire_source"],
        commands=_commands(EvaluateReproducibilityCommand),
    ),
    ReeStep(
        key="build_experiment_environment",
        order=6,
        requires=["acquire_source"],
        commands=_commands(BuildExperimentEnvironmentCommand, SuggestScriptsCommand),
    ),
    ReeStep(
        key="generate_sbom",
        order=7,
        optional=True,
        requires=["build_experiment_environment"],
        commands=_commands(GenerateSbomCommand),
    ),
    ReeStep(
        key="cross_check_sbom",
        order=8,
        optional=True,
        requires=["generate_sbom", "evaluate_reproducibility"],
        commands=_commands(CrossCheckSbomCommand),
    ),
    ReeStep(
        key="activate_experiment_environment",
        order=9,
        requires=["build_experiment_environment"],
        commands=_commands(ActivateExperimentEnvironmentCommand),
    ),
    ReeStep(
        key="experiments",
        order=10,
        requires=["activate_experiment_environment"],
        commands=_commands(
            RunExperimentCommand,
            VerifyExperimentCommand,
            PatchReeDefinitionCommand,
            SuggestScriptsCommand,
        ),
    ),
    ReeStep(key="seal_ree", order=11, commands=_commands(SealReeCommand, update=False)),
)


def _current(step: Callable[[ReeAudit], StepAudit]) -> Callable[[Ree, ReeAudit], bool]:
    return lambda _ree, audit: step(audit).evidence == "current"


def _metadata_given(ree: Ree, _audit: ReeAudit) -> bool:
    definition = ree.subject.definition
    return all(value.strip() for value in (definition.name, definition.catalog.version, definition.catalog.description))


def _hardware_known(ree: Ree, _audit: ReeAudit) -> bool:
    definition, receipts = ree.subject.definition, ree.subject.receipts
    hardware, requirements = definition.hbom, definition.hardware_requirements
    described = hardware is not None and any(
        (hardware.cpus, hardware.gpus, hardware.memory, hardware.storage, hardware.network)
    )
    needed = requirements is not None and _declares_something(requirements.model_dump(mode="json"))
    recorded = any(
        receipt.captured is not None and isinstance(receipt.captured.hardware, HardwareObservation)
        for receipt in receipts.experiments.values()
    )
    return described or needed or recorded


def _declares_something(value: object) -> bool:
    if isinstance(value, dict):
        return any(_declares_something(inner) for inner in value.values())
    return value not in (None, "", [])


def _experiments_ran(ree: Ree, audit: ReeAudit) -> bool:
    return bool(ree.subject.definition.experiments) and all(
        experiment.run.evidence == "current" and experiment.verify.evidence == "current"
        for experiment in audit.experiments
    )


_COMPLETE: dict[ReeStepKey, Callable[[Ree, ReeAudit], bool]] = {
    "acquire_source": _current(lambda audit: audit.acquire_source),
    "metadata": _metadata_given,
    "hardware": _hardware_known,
    "check_working_environment": _current(lambda audit: audit.check_working_environment),
    "evaluate_reproducibility": _current(lambda audit: audit.evaluate_reproducibility),
    "build_experiment_environment": _current(lambda audit: audit.build_experiment_environment),
    "generate_sbom": _current(lambda audit: audit.generate_sbom),
    "cross_check_sbom": _current(lambda audit: audit.cross_check_sbom),
    "activate_experiment_environment": _current(lambda audit: audit.activate_experiment_environment),
    "experiments": _experiments_ran,
    "seal_ree": lambda ree, _audit: ree.seal is not None,
}


def ree_steps(ree: Ree, audit: ReeAudit) -> ReeSteps:
    complete = {step.key for step in REE_STEPS if _COMPLETE[step.key](ree, audit)}

    def status(step: ReeStep) -> ReeStepStatus:
        if step.key in complete:
            return "complete"
        return "ready" if all(required in complete for required in step.requires) else "blocked"

    states = [ReeStepState(**step.model_dump(), status=status(step)) for step in REE_STEPS]
    ready = [state for state in states if state.status == "ready" and ree.seal is None]
    required = [state for state in ready if not state.optional]
    following = min(required or ready, key=lambda state: (state.key == "seal_ree", state.order), default=None)
    return ReeSteps(steps=states, next=following.key if following else None)
