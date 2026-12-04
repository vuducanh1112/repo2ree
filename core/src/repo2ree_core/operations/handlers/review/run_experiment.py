from __future__ import annotations

from repo2ree_core.digests import digest_file_if_exists, digest_output_paths
from repo2ree_core.evidence.review.comparison import compare_experiment_results, compared_variables
from repo2ree_core.evidence.review.records import AttemptBases, bundled_caveat, review_receipt_envelope, with_experiment
from repo2ree_core.evidence.review.store import write_review_experiment_evidence
from repo2ree_core.execution.experiment.spec import RunnableSpec
from repo2ree_core.operations.steps.review import (
    CertifiedExperimentEnvironment,
    ReviewRunnableStep,
    open_review_run,
    tell_variables,
)
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_core.processes import CancelCheck
from repo2ree_protocol.command import ReviewRunExperimentArgs
from repo2ree_protocol.frames import LogSink
from repo2ree_protocol.outputs import ReviewRunExperimentOutputs
from repo2ree_protocol.result import ActionResult
from repo2ree_ree.capture import observed_variables
from repo2ree_ree.digest import Digest
from repo2ree_ree.model import ReeDefinition
from repo2ree_ree.primitives import ReePath, WorkspacePath
from repo2ree_ree.receipt import RunExperimentReceipt
from repo2ree_ree.review import ExperimentComparison, ReviewRecord, ReviewRunExperimentReceipt
from repo2ree_ree.variables import ObservedVariables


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
                verify_script=str(experiment.verify_script_path),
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
    verify_script_digest = digest_file_if_exists(opened.workspace / experiment.verify_script)
    activate_script_digest = digest_file_if_exists(opened.workspace / experiment.activate_script)

    comparison = _certify(
        opened.ree_layout,
        experiment_name=opened.label,
        runnable=experiment,
        bases=certified.bases,
        run_exit_code=outcome.run_outputs.exit_code,
        observed_verify_exit_code=outcome.run_outputs.verify_exit_code,
        observed_output_digest=digest_output_paths(opened.workspace, list(experiment.output_paths)),
        experiment_environment_digest=certified.experiment_environment_digest,
        verify_script_digest=verify_script_digest,
        activate_experiment_environment_script_digest=activate_script_digest,
        launch_script_digest=opened.launch_script_digest,
        variables=observed_variables(outcome.captured),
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
        activate_experiment_environment_script_digest=activate_script_digest,
        run_script_path=ReePath(experiment.run_script),
        run_script_digest=run_script_digest,
        run_exit_code=outcome.run_outputs.exit_code,
        verify_script_path=ReePath(experiment.verify_script) if experiment.verify_script else None,
        verify_script_digest=verify_script_digest,
        verify_exit_code=outcome.run_outputs.verify_exit_code,
        experiment_environment_path=WorkspacePath(certified.experiment_environment_path),
        experiment_environment_digest=certified.experiment_environment_digest,
        produced_output_digest=Digest(comparison.observed_output_digest) if comparison.observed_output_digest else None,
        launch_script_digest=opened.launch_script_digest,
        launched=outcome.launched,
        captured=outcome.captured,
    )
    write_review_experiment_evidence(review_layout, receipt, comparison)
    _log_verdict(comparison, log=log)
    tell_variables(comparison.variables, log=log)
    opened.step.settle(
        with_experiment(opened.step.record, receipt, comparison),
        timing,
        verdict=comparison.verdict,
        source_basis=certified.bases.source,
        experiment_environment_basis=certified.bases.experiment_environment,
        experiment_environment_digest=certified.experiment_environment_digest,
    )

    outputs = ReviewRunExperimentOutputs(
        review_id=args.review_id,
        experiment_name=opened.label,
        receipt=receipt,
        comparison=comparison,
    )
    return ActionResult(status="succeeded", exit_code=0, outputs=outputs.model_dump(mode="json"))


def _certify(
    ree_layout: ReeLayout,
    *,
    experiment_name: str,
    runnable: RunnableSpec,
    bases: AttemptBases,
    run_exit_code: int | None,
    observed_verify_exit_code: int | None,
    observed_output_digest: str | None,
    experiment_environment_digest: str | None,
    verify_script_digest: str | None,
    activate_experiment_environment_script_digest: str | None,
    launch_script_digest: str | None,
    variables: ObservedVariables | None,
) -> ExperimentComparison:
    author = ReeDirectory(ree_layout).read_ree().subject.receipts.experiments.get(experiment_name)
    expected_verify_exit_code = None
    expected_verify_script_digest = None
    expected_output_digest = None
    expected_activate_digest = None
    expected_launch_digest = None
    author_variables = None
    if isinstance(author, RunExperimentReceipt):
        expected_activate_digest = author.activate_experiment_environment_script_digest
        expected_launch_digest = author.launch_script_digest
        expected_verify_exit_code = _author_verify_exit_code(author)
        expected_verify_script_digest = author.verify_script_digest
        expected_output_digest = author.produced_output_digest
        author_variables = observed_variables(author.captured)

    comparison = compare_experiment_results(
        experiment_name=experiment_name,
        source_basis=bases.source,
        experiment_environment_basis=bases.experiment_environment,
        verify_script_path=runnable.verify_script,
        expected_verify_script_digest=expected_verify_script_digest,
        verify_script_digest=verify_script_digest,
        expected_activate_experiment_environment_script_digest=expected_activate_digest,
        activate_experiment_environment_script_digest=activate_experiment_environment_script_digest,
        expected_verify_exit_code=expected_verify_exit_code,
        observed_verify_exit_code=observed_verify_exit_code,
        run_exit_code=run_exit_code,
        expected_output_digest=expected_output_digest,
        observed_output_digest=observed_output_digest,
        experiment_environment_digest=experiment_environment_digest,
        expected_launch_script_digest=expected_launch_digest,
        launch_script_digest=launch_script_digest,
    )
    return comparison.model_copy(update={"variables": compared_variables(author_variables, variables)})


def _author_verify_exit_code(author: RunExperimentReceipt) -> int | None:
    return author.verify_exit_code


def _log_verdict(comparison: ExperimentComparison, *, log: LogSink) -> None:
    log(
        "system",
        "info" if comparison.verdict in {"identical", "reproduced"} else "warn",
        f"experiment {comparison.experiment_name!r} {comparison.verdict} ({_bases(comparison).phrase})",
    )
    if comparison.expected_verify_exit_code is None:
        log(
            "system",
            "warn",
            "the author never recorded a run of this experiment themselves, so there is no baseline claim to reproduce",
        )
    elif comparison.expected_verify_script_digest is None:
        log(
            "system",
            "warn",
            "the author's run does not bind its claim to a verify-script digest, so the original criterion "
            "cannot be audited",
        )
    elif comparison.verify_script_digest is None:
        log("system", "warn", "the reviewer could not identify the verify script that ran")
    elif comparison.expected_verify_script_digest != comparison.verify_script_digest:
        log(
            "system",
            "warn",
            "the verify script changed since the author's run: "
            f"expected {comparison.expected_verify_script_digest}, ran {comparison.verify_script_digest}",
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
    elif comparison.expected_verify_exit_code != 0:
        log(
            "system",
            "warn",
            "the author's own verify script did not accept their baseline result, so there is no accepted claim "
            "to reproduce",
        )
    else:
        log(
            "system",
            "info",
            f"criterion: {comparison.verify_script_path} "
            f"(digest {comparison.verify_script_digest or 'unknown'}), "
            f"author exit {comparison.expected_verify_exit_code}, "
            f"reviewer exit {comparison.observed_verify_exit_code}",
        )
    if comparison.verdict == "identical":
        log("system", "info", "the declared outputs are byte-identical to the author's")
    if comparison.verdict == "reproduced" and comparison.expected_output_digest:
        log(
            "system",
            "info",
            "the declared outputs differ byte for byte, which a passing verify script says is immaterial — "
            "the author's own criterion accepted these results",
        )
    caveat = bundled_caveat(_bases(comparison), claim="the experiment still gives a result its verify script accepts")
    if caveat is not None:
        log("system", "warn", caveat)


def _bases(comparison: ExperimentComparison) -> AttemptBases:
    return AttemptBases(source=comparison.source_basis, experiment_environment=comparison.experiment_environment_basis)
