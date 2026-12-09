from __future__ import annotations

from typed_client import Client

from repo2ree_testbed.api_models import Review, ReviewBasis
from repo2ree_testbed.showcases import Project
from repo2ree_testbed.upstream import PACKAGE, publish, publish_index, with_upstream


def author(client: Client, ree_id: str, project: Project) -> None:
    client.upload_source(ree_id, project)
    script = with_upstream(project.recipe("build_experiment_environment.sh"))
    build = client.build_experiment_environment(ree_id, project, script)
    assert build.status == "succeeded", client.logs(ree_id, build)
    activation = client.activate(ree_id, project)
    assert activation.status == "succeeded", client.logs(ree_id, activation)
    experiment = client.run_experiment(ree_id, project)
    assert experiment.status == "succeeded", client.logs(ree_id, experiment)


def reviewed(client: Client, reviewer: str, project: Project, build: ReviewBasis) -> Review:
    before = {review.review_id for review in client.reviews(reviewer)}
    source = client.review_acquire_source(reviewer, "auto", watch=project.watch)
    assert source.status == "succeeded", client.logs(reviewer, source)
    [review_id] = [review.review_id for review in client.reviews(reviewer) if review.review_id not in before]

    environment = client.review_build_experiment_environment(reviewer, review_id, build, watch=project.watch)
    assert environment.status == "succeeded", client.logs(reviewer, environment)
    activation = client.review_activate_experiment_environment(reviewer, review_id, watch=project.watch)
    assert activation.status == "succeeded", client.logs(reviewer, activation)
    experiment = client.review_run_experiment(reviewer, review_id, project.experiment, watch=project.watch)
    assert experiment.status == "succeeded", client.logs(reviewer, experiment)
    review: Review = client.review(reviewer, review_id)
    return review


__all__ = ["PACKAGE", "author", "publish", "publish_index", "reviewed"]
