from __future__ import annotations

from repo2ree_protocol.command import ReviewRunExperimentArgs, ReviewRunExperimentCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_protocol.outputs import ReviewRunExperimentOutputs
from repo2ree_ree.layout import ARTIFACTS, COMPARISONS, ENVIRONMENT_SBOMS, EXPERIMENTS, RECEIPTS, REVIEW_RECORD, RUNS
from repo2ree_ree.model import Ree
from repo2ree_ree.reserved_paths import experiment_slug
from repo2ree_ree.review import ExperimentComparison, ReviewRecord, ReviewRunExperimentReceipt, ReviewStepState

ENVIRONMENT_SBOMS_DIR = f"{ARTIFACTS}/{ENVIRONMENT_SBOMS}/"


def a_reproduction_is_refused_unless_the_activation_passed_and_the_experiment_is_declared(
    before: ReviewRecord | None, reviewed: Ree, args: ReviewRunExperimentArgs, attempt: CompletedOperation
) -> bool:
    admitted = (
        before is not None
        and before.receipts.build_experiment_environment is not None
        and any(step.step == "activate_experiment_environment" and step.status == "completed" for step in before.steps)
        and before.activation_outcome is not None
        and before.activation_outcome.verdict == "passed"
        and args.experiment_name in {experiment.name for experiment in reviewed.subject.definition.experiments}
    )
    if admitted:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition")


def the_receipt_is_this_attempts(receipt: ReviewRunExperimentReceipt, attempt: CompletedOperation) -> bool:
    return receipt.run_id == attempt.run_id


def the_run_runs_the_declared_scripts_in_the_certified_environment(
    before: ReviewRecord, reviewed: Ree, receipt: ReviewRunExperimentReceipt
) -> bool:
    declared = reviewed.subject.definition
    experiment = next(e for e in declared.experiments if e.name == receipt.experiment_name)
    certified = before.receipts.build_experiment_environment
    return (
        certified is not None
        and (receipt.run.run_script_path, receipt.run.run_script_digest)
        == (experiment.run_script_path, experiment.run_script_digest)
        and receipt.activation.activate_experiment_environment_script_digest
        == declared.activate_experiment_environment.activate_experiment_environment_script_digest
        and receipt.activation.experiment_environment_path == certified.artifact_path
        and receipt.activation.experiment_environment_digest == certified.produced_artifact_digest
    )


def a_run_keeps_outputs_only_when_it_succeeds_and_its_experiment_declares_them(
    reviewed: Ree, receipt: ReviewRunExperimentReceipt
) -> bool:
    if receipt.run.produced_output_digest is None:
        return True
    experiment = next(e for e in reviewed.subject.definition.experiments if e.name == receipt.experiment_name)
    return receipt.status == "succeeded" and bool(experiment.output_paths)


def the_review_expects_the_run_the_author_kept(
    reviewed: Ree, receipt: ReviewRunExperimentReceipt, comparison: ExperimentComparison
) -> bool:
    author = reviewed.subject.receipts.experiments.get(receipt.experiment_name)
    expected = (
        comparison.expected_activate_experiment_environment_script_digest,
        comparison.expected_output_digest,
        comparison.expected_launch_script_digest,
    )
    if author is None:
        return expected == (None, None, None)
    return expected == (
        author.activation.activate_experiment_environment_script_digest,
        author.run.produced_output_digest,
        author.launch_script_digest,
    )


def the_comparison_records_the_reproduction_on_the_reviews_bases(
    before: ReviewRecord, receipt: ReviewRunExperimentReceipt, comparison: ExperimentComparison
) -> bool:
    source, environment = before.source_comparison, before.experiment_environment_comparison
    return (
        source is not None
        and environment is not None
        and (comparison.source_basis, comparison.experiment_environment_basis) == (source.basis, environment.basis)
        and comparison.activate_experiment_environment_script_digest
        == receipt.activation.activate_experiment_environment_script_digest
        and comparison.run_exit_code == receipt.run.exit_code
        and comparison.observed_output_digest == receipt.run.produced_output_digest
        and comparison.experiment_environment_digest == receipt.activation.experiment_environment_digest
        and comparison.launch_script_digest == receipt.launch_script_digest
    )


def a_reproduction_keeps_only_a_check_of_the_authors_outputs(
    before: ReviewRecord, comparison: ExperimentComparison
) -> bool:
    earlier = next((c for c in before.experiment_comparisons if c.experiment_name == comparison.experiment_name), None)
    if earlier is None or earlier.verification is None or earlier.verification.outputs_basis != "bundled":
        return comparison.verification is None
    return comparison.verification == earlier.verification


def changes_only_this_experiments_reproduction(
    before: ReviewRecord, after: ReviewRecord, receipt: ReviewRunExperimentReceipt
) -> bool:
    name = receipt.experiment_name
    unchanged = {"receipts", "experiment_comparisons", "steps", "status", "failure", "updated_at"}
    reproduced = ReviewStepState(
        step="experiments", status="completed", started_at=receipt.started_at, updated_at=receipt.finished_at
    )
    return (
        after.model_dump(exclude=unchanged) == before.model_dump(exclude=unchanged)
        and after.receipts.model_dump(exclude={"experiments"}) == before.receipts.model_dump(exclude={"experiments"})
        and [r for r in after.receipts.experiments if r.experiment_name != name]
        == [r for r in before.receipts.experiments if r.experiment_name != name]
        and [c for c in after.experiment_comparisons if c.experiment_name != name]
        == [c for c in before.experiment_comparisons if c.experiment_name != name]
        and reproduced in after.steps
        and [step for step in after.steps if step != reproduced]
        == [step for step in before.steps if step.step != "experiments"]
    )


def a_changed_file_is_this_experiments_reproduction_or_an_environment_sbom(
    receipt: ReviewRunExperimentReceipt, path: str
) -> bool:
    if path.startswith(ENVIRONMENT_SBOMS_DIR):
        return True
    slug = experiment_slug(receipt.experiment_name)
    return path in {
        REVIEW_RECORD,
        f"{RECEIPTS}/{EXPERIMENTS}/{slug}.json",
        f"{COMPARISONS}/{EXPERIMENTS}/{slug}.json",
        f"{RUNS}/{receipt.run_id}.receipt.json",
    }


def the_result_reports_the_receipt_and_the_comparison(
    after: ReviewRecord,
    receipt: ReviewRunExperimentReceipt,
    comparison: ExperimentComparison,
    outputs: ReviewRunExperimentOutputs,
) -> bool:
    return outputs == ReviewRunExperimentOutputs(
        review_id=after.review_id, experiment_name=receipt.experiment_name, receipt=receipt, comparison=comparison
    )


def only_the_authors_launch_names_a_launch_script(before: ReviewRecord, receipt: ReviewRunExperimentReceipt) -> bool:
    if before.launch.mode == "author":
        return True
    return receipt.launch_script_digest is None


def check(
    attempt: CompletedOperation,
    before: ReviewRecord | None,
    after: ReviewRecord | None,
    changed: frozenset[str],
    reviewed: Ree,
) -> None:
    args = ReviewRunExperimentCommand.model_validate(attempt.command).args
    if attempt.result.status != "succeeded":
        assert a_reproduction_is_refused_unless_the_activation_passed_and_the_experiment_is_declared(
            before, reviewed, args, attempt
        )
        return
    outputs = ReviewRunExperimentOutputs.model_validate(attempt.result.outputs)
    assert before is not None
    assert after is not None
    receipt = next((r for r in after.receipts.experiments if r.experiment_name == args.experiment_name), None)
    comparison = next((c for c in after.experiment_comparisons if c.experiment_name == args.experiment_name), None)
    assert receipt is not None
    assert comparison is not None
    assert the_receipt_is_this_attempts(receipt, attempt)
    assert the_run_runs_the_declared_scripts_in_the_certified_environment(before, reviewed, receipt)
    assert a_run_keeps_outputs_only_when_it_succeeds_and_its_experiment_declares_them(reviewed, receipt)
    assert the_review_expects_the_run_the_author_kept(reviewed, receipt, comparison)
    assert only_the_authors_launch_names_a_launch_script(before, receipt)
    assert the_comparison_records_the_reproduction_on_the_reviews_bases(before, receipt, comparison)
    assert a_reproduction_keeps_only_a_check_of_the_authors_outputs(before, comparison)
    assert changes_only_this_experiments_reproduction(before, after, receipt)
    for path in changed:
        assert a_changed_file_is_this_experiments_reproduction_or_an_environment_sbom(receipt, path)
    assert the_result_reports_the_receipt_and_the_comparison(after, receipt, comparison, outputs)
