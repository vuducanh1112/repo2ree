from __future__ import annotations

from repo2ree_core.digests import digest_file_if_exists
from repo2ree_core.evidence.review.comparison import (
    compare_experiment_results,
    compared_hardware_of,
    compared_traces_of,
    compared_variables,
)
from repo2ree_core.evidence.review.records import (
    AttemptBases,
    bundled_caveat,
    experiment_comparison,
    review_receipt_envelope,
    with_experiment,
)
from repo2ree_core.evidence.review.store import write_review_experiment_evidence
from repo2ree_core.execution.experiment.outputs import keep_outputs
from repo2ree_core.execution.experiment.spec import RunnableSpec
from repo2ree_core.hardware.requirements import run_checks, tell_checks
from repo2ree_core.operations.steps.review import (
    CertifiedExperimentEnvironment,
    ReviewRunnableStep,
    open_review_run,
    tell_hardware,
    tell_traced,
    tell_variables,
)
from repo2ree_core.operations.steps.working_environment import prune_review_sboms
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_core.processes import CancelCheck
from repo2ree_protocol.command import ReviewRunExperimentArgs
from repo2ree_protocol.frames import LogSink
from repo2ree_protocol.outputs import ReviewRunExperimentOutputs
from repo2ree_protocol.result import ActionResult
from repo2ree_ree.capture import NotCaptured, RunCaptures, ScriptCaptures, observed_variables
from repo2ree_ree.digest import Digest
from repo2ree_ree.environment import EnvironmentObservation
from repo2ree_ree.hardware import requirements_verdict
from repo2ree_ree.model import ReeDefinition
from repo2ree_ree.primitives import ReePath, WorkspacePath
from repo2ree_ree.review import (
    ExperimentComparison,
    ExperimentVerification,
    ReviewActivation,
    ReviewExperimentRun,
    ReviewRecord,
    ReviewRunExperimentReceipt,
)


def _admit(record: ReviewRecord, _certified: CertifiedExperimentEnvironment) -> str | None:
    if record.activation_outcome is None or record.activation_outcome.verdict != "passed":
        return "This attempt's experiment environment would not come up; its results cannot be reproduced in it"
    return None


def _step(experiment_name: str) -> ReviewRunnableStep:
    def select(definition: ReeDefinition) -> tuple[RunnableSpec, str]:
        experiment = next((item for item in definition.experiments if item.name == experiment_name), None)
        if experiment is None:
            raise ValueError(f"no experiment named {experiment_name!r} is declared")
        activation_script = definition.activate_experiment_environment
        return (
            RunnableSpec(
                run_script=str(experiment.run_script_path),
                activate_script=str(activation_script.activate_experiment_environment_script_path),
                output_paths=tuple(str(path) for path in experiment.output_paths),
            ),
            experiment.name,
        )

    return ReviewRunnableStep(
        step="experiments",
        noun="review experiment",
        subject="the experiment",
        requires="activate_experiment_environment",
        requires_message="Probe the experiment environment before reproducing results in it",
        experiment_environment_purpose="to run experiments in",
        admit=_admit,
        select=select,
        unresolvable="the author baseline cannot run this experiment",
        script_noun="a run script",
    )


def handle_review_run_experiment(
    args: ReviewRunExperimentArgs,
    *,
    layout: ReeLayout,
    run_id: str,
    log: LogSink,
    is_canceled: CancelCheck,
) -> ActionResult:
    opened = open_review_run(
        _step(args.experiment_name),
        layout=layout,
        review_id=args.review_id,
        run_id=run_id,
        log=log,
        is_canceled=is_canceled,
    )
    if isinstance(opened, ActionResult):
        return opened

    experiment, certified, outcome = opened.runnable, opened.certified, opened.outcome
    review_layout = opened.review_layout
    run_script_digest = digest_file_if_exists(opened.workspace / experiment.run_script)
    activate_script_digest = digest_file_if_exists(opened.workspace / experiment.activate_script)
    observed_output_digest = None
    if outcome.status == "succeeded" and experiment.output_paths:
        observed_output_digest = keep_outputs(
            review_layout.results_dir(opened.label), opened.workspace, experiment.output_paths, log
        )

    earlier = experiment_comparison(opened.step.record, opened.label)
    comparison = _certify(
        opened.ree_layout,
        experiment_name=opened.label,
        bases=certified.bases,
        run_exit_code=outcome.run_outputs.exit_code,
        observed_output_digest=observed_output_digest,
        experiment_environment_digest=certified.experiment_environment_digest,
        activate_experiment_environment_script_digest=activate_script_digest,
        launch_script_digest=opened.launch_script_digest,
        captured=outcome.captured,
        experiment_environment=opened.experiment_environment,
        verification=_kept_verification(earlier),
    )

    timing = opened.timer.finish()
    if run_script_digest is None:
        return opened.step.stop("failed", "the experiment run script disappeared after it ran")
    if activate_script_digest is None:
        return opened.step.stop("failed", "the activate experiment environment script disappeared after it ran")
    receipt = ReviewRunExperimentReceipt(
        **review_receipt_envelope(
            run_id,
            timing,
            "succeeded" if outcome.status == "succeeded" else "failed",
        ),
        experiment_name=opened.label,
        launch_script_digest=opened.launch_script_digest,
        launched=outcome.launched,
        working_environment=opened.working_environment,
        activation=ReviewActivation(
            activate_experiment_environment_script_digest=activate_script_digest,
            experiment_environment_path=WorkspacePath(certified.experiment_environment_path),
            experiment_environment_digest=certified.experiment_environment_digest,
            experiment_environment=opened.experiment_environment,
            variables=outcome.captured.variables if outcome.captured is not None else NotCaptured(reason="turned_off"),
        ),
        run=ReviewExperimentRun(
            run_script_path=ReePath(experiment.run_script),
            run_script_digest=run_script_digest,
            exit_code=outcome.run_outputs.exit_code,
            produced_output_digest=Digest(observed_output_digest) if observed_output_digest else None,
            captured=ScriptCaptures.of(outcome.captured),
        ),
    )
    write_review_experiment_evidence(review_layout, receipt, comparison)
    _log_verdict(comparison, log=log)
    tell_variables(comparison.variables, log=log)
    tell_hardware(comparison.hardware, log=log)
    tell_traced(comparison.traced, log=log)
    tell_checks(comparison.requirement_checks, log=log, whose="the reviewer's")
    settled = with_experiment(opened.step.record, receipt, comparison)
    opened.step.settle(
        settled,
        timing,
        verdict=comparison.verdict,
        source_basis=certified.bases.source,
        experiment_environment_basis=certified.bases.experiment_environment,
        experiment_environment_digest=certified.experiment_environment_digest,
    )
    prune_review_sboms(review_layout, settled)

    outputs = ReviewRunExperimentOutputs(
        review_id=args.review_id,
        experiment_name=opened.label,
        receipt=receipt,
        comparison=comparison,
    )
    return ActionResult(status="succeeded", exit_code=0, outputs=outputs.model_dump(mode="json"))


def _kept_verification(earlier: ExperimentComparison | None) -> ExperimentVerification | None:
    if earlier is None or earlier.verification is None or earlier.verification.outputs_basis != "bundled":
        return None
    return earlier.verification


def _certify(
    ree_layout: ReeLayout,
    *,
    experiment_name: str,
    bases: AttemptBases,
    run_exit_code: int | None,
    observed_output_digest: str | None,
    experiment_environment_digest: str | None,
    activate_experiment_environment_script_digest: str | None,
    launch_script_digest: str | None,
    captured: RunCaptures | None,
    experiment_environment: EnvironmentObservation,
    verification: ExperimentVerification | None,
) -> ExperimentComparison:
    ree = ReeDirectory(ree_layout).read_ree()
    author = ree.subject.receipts.experiments.get(experiment_name)
    comparison = compare_experiment_results(
        experiment_name=experiment_name,
        source_basis=bases.source,
        experiment_environment_basis=bases.experiment_environment,
        expected_activate_experiment_environment_script_digest=(
            author.activation.activate_experiment_environment_script_digest if author is not None else None
        ),
        activate_experiment_environment_script_digest=activate_experiment_environment_script_digest,
        run_exit_code=run_exit_code,
        expected_output_digest=author.run.produced_output_digest if author is not None else None,
        observed_output_digest=observed_output_digest,
        experiment_environment_digest=experiment_environment_digest,
        expected_launch_script_digest=author.launch_script_digest if author is not None else None,
        launch_script_digest=launch_script_digest,
        verification=verification,
    )
    theirs = author.captures if author is not None else None
    checks = run_checks(ree.subject.definition.hardware_requirements, experiment_environment)
    return comparison.model_copy(
        update={
            "variables": compared_variables(observed_variables(theirs), observed_variables(captured)),
            "hardware": compared_hardware_of(
                author.activation.experiment_environment if author is not None else None, experiment_environment
            ),
            "traced": compared_traces_of(theirs, captured),
            "requirement_checks": checks,
            "requirements_verdict": requirements_verdict(checks),
        }
    )


def _log_verdict(comparison: ExperimentComparison, *, log: LogSink) -> None:
    log(
        "system",
        "info" if comparison.verdict in {"identical", "reproduced", "unverified"} else "warn",
        f"experiment {comparison.experiment_name!r} "
        f"{'differs from the author, so far' if comparison.verdict == 'unverified' else comparison.verdict} "
        f"({_bases(comparison).phrase})",
    )
    if comparison.expected_activate_experiment_environment_script_digest is None:
        log(
            "system",
            "warn",
            "the author never recorded a run of this experiment themselves, so there is no baseline to reproduce",
        )
    elif (
        comparison.expected_activate_experiment_environment_script_digest
        != comparison.activate_experiment_environment_script_digest
    ):
        log(
            "system",
            "warn",
            "the activate experiment environment script differs from the author's run: "
            f"expected {comparison.expected_activate_experiment_environment_script_digest}, "
            f"ran {comparison.activate_experiment_environment_script_digest}",
        )
    if comparison.verdict == "identical":
        log("system", "info", "the declared outputs are byte-identical to the author's")
    elif comparison.verdict == "unverified":
        log(
            "system",
            "info",
            "the declared outputs differ byte for byte from the author's: `ree review verify-experiment` checks "
            "whether the author's verify script still accepts them",
        )
    caveat = bundled_caveat(_bases(comparison), claim="the experiment still gives a result its verify script accepts")
    if caveat is not None:
        log("system", "warn", caveat)


def _bases(comparison: ExperimentComparison) -> AttemptBases:
    return AttemptBases(source=comparison.source_basis, experiment_environment=comparison.experiment_environment_basis)
