from __future__ import annotations

import base64
import hashlib
import io
import os
import shutil
import zipfile
from pathlib import Path
from typing import Literal

from typed_client import Client

from repo2ree_testbed.api_models import Review, ReviewBasis
from repo2ree_testbed.showcases import Project

Release = Literal["1.0", "2.0"]
PLACEHOLDER = "@UPSTREAM_URL@"
URL = os.environ.get("E2E_UPSTREAM_URL", "")
DIRECTORY = Path(os.environ.get("E2E_UPSTREAM_DIR", ""))
PACKAGE = "labunits"


def publish(project: Project, release: Release) -> None:
    latest = DIRECTORY / "latest"
    shutil.rmtree(latest, ignore_errors=True)
    shutil.copytree(project.directory / "upstream" / release, latest)


def publish_index(project: Project, releases: tuple[Release, ...]) -> None:
    listing = DIRECTORY / "simple" / PACKAGE
    shutil.rmtree(listing, ignore_errors=True)
    listing.mkdir(parents=True)
    links = []
    for release in releases:
        wheel = _wheel(project.directory / "upstream" / release / f"{PACKAGE}.py", release)
        name = f"{PACKAGE}-{release}-py3-none-any.whl"
        (listing / name).write_bytes(wheel)
        links.append(f'<a href="{name}#sha256={hashlib.sha256(wheel).hexdigest()}">{name}</a>')
    (listing / "index.html").write_text(f"<!DOCTYPE html><html><body>{''.join(links)}</body></html>\n")
    (listing.parent / "index.html").write_text(
        f'<!DOCTYPE html><html><body><a href="{PACKAGE}/">{PACKAGE}</a></body></html>\n'
    )


def _wheel(module: Path, release: Release) -> bytes:
    info = f"{PACKAGE}-{release}.dist-info"
    files = {
        f"{PACKAGE}.py": module.read_bytes(),
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {PACKAGE}\nVersion: {release}\n".encode(),
        f"{info}/WHEEL": b"Wheel-Version: 1.0\nGenerator: repo2ree-testbed\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    record = [f"{path},sha256={_digest(content)},{len(content)}" for path, content in files.items()]
    files[f"{info}/RECORD"] = "\n".join([*record, f"{info}/RECORD,,", ""]).encode()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(zipfile.ZipInfo(path, date_time=(2026, 1, 1, 0, 0, 0)), content)
    return buffer.getvalue()


def _digest(content: bytes) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(content).digest()).rstrip(b"=").decode()


def author(client: Client, ree_id: str, project: Project) -> None:
    client.upload_source(ree_id, project)
    script = project.recipe("build_experiment_environment.sh").replace(PLACEHOLDER, URL)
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
