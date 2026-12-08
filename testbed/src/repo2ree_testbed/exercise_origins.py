from __future__ import annotations

import gzip
import io
import os
import shutil
import subprocess
import sys
import tarfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from repo2ree_testbed.showcases import INSTANT, SOURCE, Project
from repo2ree_testbed.stack.origins import free_port, wait_listening

REPOSITORY: Final = "instant.git"
TARBALL: Final = "instant.tar.gz"
CHANGES: Final = "CHANGES.md"
IDENTITY: Final = {
    "GIT_AUTHOR_NAME": "repo2ree exercise origin",
    "GIT_AUTHOR_EMAIL": "origin@repo2ree.invalid",
    "GIT_COMMITTER_NAME": "repo2ree exercise origin",
    "GIT_COMMITTER_EMAIL": "origin@repo2ree.invalid",
}
FIRST: Final = "2026-01-01T00:00:00+00:00"
LATEST: Final = "2026-01-02T00:00:00+00:00"
ARCHIVED_AT: Final = 1767225600


@dataclass(frozen=True)
class ServedOrigins:
    git_url: str
    tarball_url: str
    first_commit: str


def _git(work: Path, *args: str, date: str = FIRST) -> str:
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(work),
        "GIT_CONFIG_NOSYSTEM": "1",
        **IDENTITY,
        "GIT_AUTHOR_DATE": date,
        "GIT_COMMITTER_DATE": date,
    }
    done = subprocess.run(["git", *args], cwd=work, env=environment, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _source(project: Project, into: Path) -> None:
    shutil.copytree(project.source, into / SOURCE, ignore=shutil.ignore_patterns("__pycache__"))


def _tarball(work: Path, target: Path) -> None:
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        for path in sorted(work.rglob("*")):
            relative = path.relative_to(work)
            if relative.parts[0] == ".git":
                continue
            info = tar.gettarinfo(str(path), arcname=str(relative))
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mtime = ARCHIVED_AT
            info.mode = 0o755 if path.is_dir() or os.access(path, os.X_OK) else 0o644
            tar.addfile(info, path.open("rb") if path.is_file() else None)
    with target.open("wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, filename="") as compressed:
        compressed.write(archive.getvalue())


def build(directory: Path, project: Project = INSTANT) -> str:
    directory = directory.resolve()
    shutil.rmtree(directory, ignore_errors=True)
    work = directory / "work"
    work.mkdir(parents=True)
    _source(project, work)
    _git(work, "init", "-q", "-b", "main")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "The project as first published")
    first = _git(work, "rev-parse", "HEAD")
    (work / CHANGES).write_text("A note added after the first commit.\n")
    _git(work, "add", "-A", date=LATEST)
    _git(work, "commit", "-q", "-m", "A note on what changed", date=LATEST)
    bare = directory / REPOSITORY
    _git(directory, "clone", "-q", "--bare", str(work), str(bare))
    _git(bare, "config", "uploadpack.allowReachableSHA1InWant", "true")
    _git(bare, "config", "uploadpack.allowAnySHA1InWant", "true")
    _tarball(work, directory / TARBALL)
    shutil.rmtree(work)
    return first


@contextmanager
def served(directory: Path, host: str, log: Path) -> Iterator[ServedOrigins]:
    directory = directory.resolve()
    first = build(directory)
    port = free_port()
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as output:
        server = subprocess.Popen(
            [sys.executable, "-m", "repo2ree_testbed.stack.origin_server", str(directory), str(port)],
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    try:
        wait_listening(port)
        yield ServedOrigins(
            git_url=f"http://{host}:{port}/{REPOSITORY}",
            tarball_url=f"http://{host}:{port}/{TARBALL}",
            first_commit=first,
        )
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
