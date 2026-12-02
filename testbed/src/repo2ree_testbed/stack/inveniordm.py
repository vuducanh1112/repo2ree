from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict

from repo2ree_testbed.artifacts import ROOT
from repo2ree_testbed.stack.services import workbench_host

BUILD_CONTEXT: Final = ROOT / "testbed/inveniordm"
IMAGE: Final = "repo2ree-testbed-inveniordm:14.0.7"
IMAGES: Final = {
    "postgres": "postgres:17",
    "search": "opensearchproject/opensearch:2.19.4",
    "cache": "valkey/valkey:8.1",
}
INVENIORDM_VARIABLE: Final = "REPO2REE_TEST_INVENIORDM"
DEPOSITOR: Final = "depositor@example.org"
_DB_PASSWORD: Final = "secret"  # noqa: S105
_DEPOSITOR_PASSWORD: Final = "repo2ree-depositor"  # noqa: S105
_READY_SECONDS: Final = 480.0
_FILES: Final = "/srv/files"
_VOCABULARIES: Final = (
    "resourcetypes/software",
    "licenses/cc-by-4.0",
    "descriptiontypes/other",
    "relationtypes/issupplementto",
)


class LocalInvenioRdm(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    server: str
    token_file: Path

    @classmethod
    def read(cls, descriptor: Path) -> LocalInvenioRdm:
        return cls.model_validate_json(descriptor.read_text(encoding="utf-8"))

    @property
    def token(self) -> str:
        return self.token_file.read_text(encoding="utf-8").strip()

    def _get(self, path: str) -> bytes:
        request = urllib.request.Request(self.server + path, headers={"Authorization": f"Bearer {self.token}"})  # noqa: S310
        with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310
            return bytes(response.read())

    def record(self, doi: str) -> dict[str, Any]:
        return dict(json.loads(self._get(f"/api/records/{_record_id(doi)}")))

    def download(self, doi: str, name: str) -> bytes:
        return self._get(f"/api/records/{_record_id(doi)}/files/{quote(name)}/content")


def _record_id(doi: str) -> str:
    prefix, found, record_id = doi.rpartition("/zenodo.")
    if not (prefix and found and record_id):
        raise ValueError(f"{doi} is not a DOI in Zenodo's form")
    return record_id


def local_inveniordm() -> LocalInvenioRdm:
    descriptor = os.environ.get(INVENIORDM_VARIABLE)
    if not descriptor:
        raise RuntimeError(
            f"no InvenioRDM for this run: start the tier with --inveniordm ({INVENIORDM_VARIABLE} unset)"
        )
    return LocalInvenioRdm.read(Path(descriptor))


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check)


@dataclass
class InvenioRdmStack:
    directory: Path
    log: Path
    name: str = field(default_factory=lambda: f"repo2ree-inveniordm-{uuid.uuid4().hex[:8]}")
    containers: list[str] = field(default_factory=list)
    volumes: list[str] = field(default_factory=list)

    def host(self, service: str) -> str:
        return f"{self.name}-{service}"

    def start(self) -> Path:
        self.directory.mkdir(parents=True, exist_ok=True)
        _own, network = workbench_host()
        if not network:
            raise RuntimeError("the run's InvenioRDM joins the machines' Docker network; this process is on none")
        for image in IMAGES.values():
            self._say(f"pulling {image}")
            _docker("pull", "-q", image)
        self._say(f"building {IMAGE}")
        built = _docker("build", "-q", "-t", IMAGE, str(BUILD_CONTEXT), check=False)
        if built.returncode != 0:
            raise RuntimeError(f"the InvenioRDM image did not build\n{built.stderr[-2000:]}")
        files = self._volume("files")
        self._container(
            "postgres",
            network,
            IMAGES["postgres"],
            [],
            environment={"POSTGRES_USER": "invenio", "POSTGRES_PASSWORD": _DB_PASSWORD, "POSTGRES_DB": "invenio"},
        )
        self._container(
            "search",
            network,
            IMAGES["search"],
            [],
            environment={
                "discovery.type": "single-node",
                "DISABLE_SECURITY_PLUGIN": "true",
                "DISABLE_INSTALL_DEMO_CONFIG": "true",
                "OPENSEARCH_JAVA_OPTS": "-Xms512m -Xmx512m",
            },
        )
        self._container("cache", network, IMAGES["cache"], [])
        server = f"http://{self.host('web')}:5000"
        environment = {
            "INVENIORDM_SERVER": server,
            "INVENIORDM_REDIS": f"redis://{self.host('cache')}:6379",
            "INVENIORDM_DATABASE": f"postgresql+psycopg2://invenio:{_DB_PASSWORD}@{self.host('postgres')}/invenio",
            "INVENIORDM_SEARCH": f"{self.host('search')}:9200",
        }
        self._wait("the search engine", lambda: _answers(f"http://{self.host('search')}:9200/_cluster/health"))
        setup = self.host("setup")
        self.containers.append(setup)
        self._say("setting up: tables, indices, vocabularies, a depositor and its token")
        done = _docker(
            "run",
            "--name",
            setup,
            "--network",
            network,
            *_environment(
                environment | {"INVENIORDM_DEPOSITOR": DEPOSITOR, "INVENIORDM_DEPOSITOR_PASSWORD": _DEPOSITOR_PASSWORD}
            ),
            "--volume",
            f"{files}:{_FILES}",
            IMAGE,
            "/opt/inveniordm/setup.sh",
            check=False,
        )
        token = next(
            (
                line.removeprefix("API_TOKEN=").strip()
                for line in done.stdout.splitlines()
                if line.startswith("API_TOKEN=")
            ),
            "",
        )
        if done.returncode != 0 or not token:
            said = f"{done.stdout[-2000:]}{done.stderr[-2000:]}"
            raise RuntimeError(f"InvenioRDM did not set up (log: {self.log})\n{said}")
        mounted = {files: _FILES}
        self._container(
            "worker",
            network,
            IMAGE,
            ["celery", "--app", "invenio_app.celery", "worker", "--loglevel=WARNING"],
            environment=environment,
            mounts=mounted,
        )
        self._container(
            "web",
            network,
            IMAGE,
            ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "2", "invenio_app.wsgi_rest:application"],
            environment=environment | {"SCRIPT_NAME": "/api"},
            mounts=mounted,
        )
        self._wait(
            "the vocabularies a deposit names",
            lambda: all(_answers(f"{server}/api/vocabularies/{entry}") for entry in _VOCABULARIES),
        )
        token_file = self.directory / "token"
        token_file.write_text(token, encoding="utf-8")
        token_file.chmod(0o600)
        descriptor = self.directory / "inveniordm.json"
        descriptor.write_text(LocalInvenioRdm(server=server, token_file=token_file).model_dump_json(indent=2))
        self._say(f"ready: {descriptor}")
        return descriptor

    def stop(self) -> None:
        for container in reversed(self.containers):
            logs = _docker("logs", container, check=False)
            with self.log.open("a", encoding="utf-8") as out:
                out.write(f"---- {container}\n{logs.stdout}{logs.stderr}")
            _docker("rm", "-f", container, check=False)
        self.containers = []
        for volume in self.volumes:
            _docker("volume", "rm", "-f", volume, check=False)
        self.volumes = []

    def _wait(self, what: str, ready: Callable[[], bool]) -> None:
        self._say(f"waiting for {what}")
        deadline = time.monotonic() + _READY_SECONDS
        while not ready():
            if time.monotonic() > deadline:
                raise RuntimeError(f"InvenioRDM: {what} not ready after {_READY_SECONDS:.0f}s (log: {self.log})")
            time.sleep(2)

    def _volume(self, purpose: str) -> str:
        volume = self.host(purpose)
        _docker("volume", "create", volume)
        self.volumes.append(volume)
        return volume

    def _container(
        self,
        service: str,
        network: str,
        image: str,
        arguments: list[str],
        *,
        environment: dict[str, str] | None = None,
        mounts: dict[str, str] | None = None,
    ) -> str:
        name = self.host(service)
        create = ["run", "--detach", "--name", name, "--network", network, *_environment(environment or {})]
        for volume, target in (mounts or {}).items():
            create += ["--volume", f"{volume}:{target}"]
        self.containers.append(name)
        _docker(*create, image, *arguments)
        self._say(f"started {service}")
        return name

    def _say(self, message: str) -> None:
        line = f"[inveniordm] {message}"
        print(line, file=sys.stderr, flush=True)
        with self.log.open("a", encoding="utf-8") as out:
            out.write(line + "\n")


def _environment(variables: dict[str, str]) -> list[str]:
    return [word for key, value in variables.items() for word in ("--env", f"{key}={value}")]


def _answers(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=10) as response:  # noqa: S310
            return bool(response.status == 200)
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def main(argv: list[str] | None = None) -> int:
    directory = Path((argv or sys.argv[1:])[0])
    stack = InvenioRdmStack(directory, directory / "inveniordm.log")
    try:
        print(stack.start().read_text(encoding="utf-8"))
        input("InvenioRDM is up; press Enter to stop it. ")
    finally:
        stack.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
