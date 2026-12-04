from __future__ import annotations

from typed_client import Client, NewRee
from upstream_release import author, publish, reviewed

from repo2ree_testbed.showcases import UNPINNED

F = UNPINNED


def test_a_rebuild_after_an_upstream_release_is_different_and_the_sealed_experiment_environment_reproduces(
    client: Client, new_ree: NewRee
) -> None:
    publish(F, "1.0")
    authored = new_ree("review-author")
    author(client, authored, F)
    assert client.seal(authored, watch=F.watch).status == "succeeded"
    assert client.sign(authored).status == "succeeded"
    archive = client.archive(authored, "review-baseline")

    publish(F, "2.0")

    reviewer = new_ree("reviewer")
    client.load(reviewer, archive.read_bytes())

    rebuilt = reviewed(client, reviewer, F, "auto")
    assert rebuilt.experiment_environment_comparison is not None
    assert rebuilt.experiment_environment_comparison.basis == "independent"
    [comparison] = rebuilt.experiment_comparisons
    assert comparison.verdict == F.verdict
    assert comparison.verification is not None
    assert comparison.verification.verdict == "fails"
    assert comparison.verification.exit_code not in (None, 0)

    sealed = reviewed(client, reviewer, F, "bundled")
    assert sealed.experiment_environment_comparison is not None
    assert sealed.experiment_environment_comparison.basis == "bundled"
    assert [(item.experiment_name, item.verdict) for item in sealed.experiment_comparisons] == [
        (F.experiment, "identical")
    ]
