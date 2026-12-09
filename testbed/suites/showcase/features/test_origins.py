from __future__ import annotations

import os
import re
from pathlib import Path
from uuid import uuid4

from typed_client import Client, NewRee

from repo2ree_testbed.api_models import AcquirableSourceType, AcquireSourceReceipt
from repo2ree_testbed.stack.origins import write_tarball

SWHID = r"swh:1:dir:[0-9a-f]{40}"
GIT_ORIGIN = os.environ.get("E2E_GIT_ORIGIN_URL", "")
TARBALL_ORIGIN = os.environ.get("E2E_TARBALL_ORIGIN_URL", "")
UPSTREAM_URL = os.environ.get("E2E_UPSTREAM_URL", "")
UPSTREAM_DIRECTORY = Path(os.environ.get("E2E_UPSTREAM_DIR", ""))


def fetched(client: Client, ree_id: str, url: str, source_type: AcquirableSourceType) -> AcquireSourceReceipt:
    run = client.fetch_source(ree_id, url, source_type)
    assert run.status == "succeeded", client.logs(ree_id, run)
    receipt: AcquireSourceReceipt | None = client.ree(ree_id).subject.receipts.acquire_source
    assert receipt is not None
    assert receipt.origin_url == url
    assert receipt.source_type == source_type
    assert re.fullmatch(SWHID, receipt.observed_swhid or "")
    return receipt


def sealed(client: Client, ree_id: str) -> None:
    run = client.seal(ree_id, experiment_environment_included=False)
    assert run.status == "succeeded", client.logs(ree_id, run)


def test_a_git_origin_is_fetched_and_its_commit_resolved(client: Client, new_ree: NewRee) -> None:
    receipt = fetched(client, new_ree(), GIT_ORIGIN, "git")

    assert re.fullmatch(r"[0-9a-f]{40}", receipt.resolved_revision or "")


def test_a_tarball_origin_is_fetched(client: Client, new_ree: NewRee) -> None:
    fetched(client, new_ree(), TARBALL_ORIGIN, "tarball")


def test_source_reproduction_refetches_the_pinned_origin_and_reports_identical(client: Client, new_ree: NewRee) -> None:
    ree_id = new_ree()
    fetched(client, ree_id, GIT_ORIGIN, "git")
    sealed(client, ree_id)

    run = client.review_acquire_source(ree_id, "independent")
    assert run.status == "succeeded", client.logs(ree_id, run)

    [review] = client.reviews(ree_id)
    assert review.source_comparison is not None
    assert review.source_comparison.basis == "independent"
    assert review.source_comparison.verdict == "identical"


def test_a_tarball_replaced_at_its_origin_is_reported_different_when_reviewed_from_there(
    client: Client, new_ree: NewRee
) -> None:
    served = write_tarball(UPSTREAM_DIRECTORY / f"moving-{uuid4().hex}.tar.gz")
    url = f"{UPSTREAM_URL}/{served.name}"
    ree_id = new_ree()
    authored = fetched(client, ree_id, url, "tarball")
    sealed(client, ree_id)

    write_tarball(served, {"README.md": "Replaced at the origin after it was fetched.\n"})

    run = client.review_acquire_source(ree_id, "independent")
    assert run.status == "succeeded", client.logs(ree_id, run)
    [review] = client.reviews(ree_id)
    assert review.source_comparison is not None
    assert (review.source_comparison.basis, review.source_comparison.verdict) == ("independent", "different")
    assert client.ree(ree_id).subject.receipts.acquire_source == authored, "the REE keeps the source it was authored on"
