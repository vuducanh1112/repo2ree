from __future__ import annotations

from typed_client import Client, NewRee
from upstream_release import PACKAGE, author, publish_index, reviewed

from repo2ree_testbed.showcases import RANGED

F = RANGED


def test_a_rebuild_resolves_the_newer_release_and_the_review_names_the_dependency_that_moved(
    client: Client, new_ree: NewRee
) -> None:
    publish_index(F, ("1.0",))
    authored = new_ree("review-author")
    author(client, authored, F)
    assert client.generate_sbom(authored, watch=F.watch).status == "succeeded"
    assert client.seal(authored, watch=F.watch).status == "succeeded"
    assert client.sign(authored).status == "succeeded"
    archive = client.archive(authored, "review-baseline")

    publish_index(F, ("1.0", "2.0"))

    reviewer = new_ree("reviewer")
    client.load(reviewer, archive.read_bytes())

    rebuilt = reviewed(client, reviewer, F, "auto")
    environment = rebuilt.experiment_environment_comparison
    assert environment is not None
    assert (environment.basis, environment.verdict) == ("independent", "different")
    assert [(item.name, item.expected_version, item.observed_version) for item in environment.version_mismatches] == [
        (PACKAGE, "1.0", "2.0")
    ], "the only package that moved is the one bounded from below"
    [comparison] = rebuilt.experiment_comparisons
    assert comparison.verdict == F.verdict
    assert comparison.verification is not None
    assert comparison.verification.verdict == "fails"
    assert comparison.verification.exit_code not in (None, 0)

    sealed = reviewed(client, reviewer, F, "bundled")
    assert sealed.experiment_environment_comparison is not None
    assert (sealed.experiment_environment_comparison.basis, sealed.experiment_environment_comparison.verdict) == (
        "bundled",
        "identical",
    )
    assert [(item.experiment_name, item.verdict) for item in sealed.experiment_comparisons] == [
        (F.experiment, "identical")
    ]
