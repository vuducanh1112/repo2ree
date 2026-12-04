from __future__ import annotations

from repo2ree_cli.render import review
from repo2ree_core.evidence.review.records import new_review_record
from repo2ree_ree.instant import parse_utc_instant
from repo2ree_ree.primitives import VariableName
from repo2ree_ree.review import (
    ActivationOutcome,
    ExperimentComparison,
    ExperimentEnvironmentComparison,
    ExperimentVerification,
    ReviewSubject,
    SourceComparison,
)
from repo2ree_ree.variables import ObservedVariable, VariableComparison, VariableDifference


def test_a_review_says_which_link_came_from_the_bundle_on_every_line() -> None:
    record = new_review_record(
        "review-1", subject=ReviewSubject(name="hello"), at=parse_utc_instant("2026-12-03T12:10:09.655665Z")
    ).model_copy(
        update={
            "source_comparison": SourceComparison(basis="bundled", verdict="identical"),
            "experiment_environment_comparison": ExperimentEnvironmentComparison(
                basis="independent", verdict="inconclusive"
            ),
            "activation_outcome": ActivationOutcome(
                source_basis="bundled",
                experiment_environment_basis="independent",
                verdict="passed",
                variables=VariableComparison(
                    differences=(
                        VariableDifference(
                            name=VariableName("VIRTUAL_ENV"),
                            author=ObservedVariable(name=VariableName("VIRTUAL_ENV"), set_by="activation"),
                            reviewer=ObservedVariable(name=VariableName("VIRTUAL_ENV")),
                        ),
                        VariableDifference(
                            name=VariableName("OMP_NUM_THREADS"),
                            author=ObservedVariable(name=VariableName("OMP_NUM_THREADS"), value="8"),
                            reviewer=ObservedVariable(name=VariableName("OMP_NUM_THREADS"), value="4"),
                        ),
                        VariableDifference(
                            name=VariableName("AWS_PROFILE"),
                            reviewer=ObservedVariable(name=VariableName("AWS_PROFILE")),
                        ),
                    ),
                    unrecorded=(VariableName("PYTHONHASHSEED"),),
                ),
            ),
            "experiment_comparisons": [
                ExperimentComparison(
                    experiment_name="hello",
                    source_basis="bundled",
                    experiment_environment_basis="independent",
                    verdict="identical",
                    run_exit_code=0,
                    variables=VariableComparison(),
                    verification=ExperimentVerification(
                        outputs_basis="independent",
                        verdict="holds",
                        verify_script_path="ree-scripts/experiments/hello.verify.sh",
                        exit_code=0,
                        variables=VariableComparison(),
                    ),
                )
            ],
        }
    )

    lines = review(record).splitlines()

    assert lines[0].endswith("opened 2026-12-03 12:10 UTC)")
    assert lines[1:] == [
        "  outcome: 1 of 1 experiments reproduced; partly independent: source from the bundle, environment rebuilt",
        "  source: identical (from the bundle)",
        "  experiment environment: inconclusive (rebuilt; neither the author nor the reviewer has an SBOM to compare)",
        "    variables: not compared, one side recorded none",
        "  activation: passed (source from the bundle, environment rebuilt)",
        (
            "    variables: 3 differ from the author's: OMP_NUM_THREADS 8 → 4, AWS_PROFILE (only the reviewer's), "
            "VIRTUAL_ENV (set by the activation only on the author's side); values not compared for PYTHONHASHSEED, "
            "recorded on one side only"
        ),
        "  experiment hello: identical (source from the bundle, environment rebuilt)",
        "    variables: the same as the author's",
        "    verification: holds (of the review's own outputs)",
        "      variables: the same as the author's",
    ]


def test_an_environment_identical_by_digest_says_so_rather_than_counting_packages() -> None:
    record = new_review_record(
        "review-2", subject=ReviewSubject(name="hello"), at=parse_utc_instant("2026-12-03T12:10:00Z")
    ).model_copy(
        update={
            "experiment_environment_comparison": ExperimentEnvironmentComparison(
                basis="bundled",
                verdict="identical",
                expected_artifact_digest="sha256:" + "a" * 64,
                observed_artifact_digest="sha256:" + "a" * 64,
            ),
        }
    )

    assert "  experiment environment: identical (from the bundle; the digests match)" in review(record).splitlines()
