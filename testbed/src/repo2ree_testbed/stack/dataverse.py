from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from pydantic import BaseModel, ConfigDict

from repo2ree_testbed.stack.services import workbench_host

_RELEASE: Final = "6.12.1-noble"
IMAGES: Final = {
    "dataverse": f"gdcc/dataverse:{_RELEASE}",
    "configbaker": f"gdcc/configbaker:{_RELEASE}",
    "postgres": "postgres:17",
    "solr": "solr:9.8.0",
}
DATAVERSE_VARIABLE: Final = "REPO2REE_TEST_DATAVERSE"
COLLECTION: Final = "root"
CONTACT: Final = "depositor@example.org"
_DB_PASSWORD: Final = "secret"  # noqa: S105
_READY: Final = "8m"
_CONTAINER_TMP: Final = "/tmp"  # noqa: S108
_EXPOSED: Final = "/tmp/bootstrap.env"  # noqa: S108
_JVM_OPTIONS: Final = (
    "-Ddataverse.files.storage-driver-id=file1",
    "-Ddataverse.files.file1.type=file",
    "-Ddataverse.files.file1.label=Filesystem",
    "-Ddataverse.files.file1.directory=/dv/store",
    "-Ddataverse.pid.providers=fake1",
    "-Ddataverse.pid.default-provider=fake1",
    "-Ddataverse.pid.fake1.type=FAKE",
    "-Ddataverse.pid.fake1.label=Fake",
    "-Ddataverse.pid.fake1.authority=10.5072",
    "-Ddataverse.pid.fake1.shoulder=FK2/",
)


class LocalDataverse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    server: str
    token_file: Path
    collection: str = COLLECTION
    contact_email: str = CONTACT

    @classmethod
    def read(cls, descriptor: Path) -> LocalDataverse:
        return cls.model_validate_json(descriptor.read_text(encoding="utf-8"))

    @property
    def token(self) -> str:
        return self.token_file.read_text(encoding="utf-8").strip()

    def _get(self, path: str) -> bytes:
        request = urllib.request.Request(self.server + path, headers={"X-Dataverse-key": self.token})  # noqa: S310
        with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310
            return bytes(response.read())

    def record(self, doi: str) -> dict[str, Any]:
        query = urllib.parse.urlencode({"persistentId": f"doi:{doi}"})
        return dict(json.loads(self._get(f"/api/datasets/:persistentId/?{query}"))["data"]["latestVersion"])

    def download(self, doi: str, name: str) -> bytes:
        held = next(item["dataFile"] for item in self.record(doi)["files"] if item["dataFile"]["filename"] == name)
        return self._get(f"/api/access/datafile/{held['id']}")


def local_dataverse() -> LocalDataverse:
    descriptor = os.environ.get(DATAVERSE_VARIABLE)
    if not descriptor:
        raise RuntimeError(f"no Dataverse for this run: start the tier with --dataverse ({DATAVERSE_VARIABLE} unset)")
    return LocalDataverse.read(Path(descriptor))


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check)


@dataclass
class DataverseStack:
    directory: Path
    log: Path
    name: str = field(default_factory=lambda: f"repo2ree-dataverse-{uuid.uuid4().hex[:8]}")
    containers: list[str] = field(default_factory=list)
    volumes: list[str] = field(default_factory=list)

    def host(self, service: str) -> str:
        return f"{self.name}-{service}"

    def start(self) -> Path:
        self.directory.mkdir(parents=True, exist_ok=True)
        _own, network = workbench_host()
        if not network:
            raise RuntimeError("the run's Dataverse joins the machines' Docker network; this process is on none")
        for image in IMAGES.values():
            self._say(f"pulling {image}")
            _docker("pull", "-q", image)
        solr_conf, solr_data, files = self._volume("solr-conf"), self._volume("solr-data"), self._volume("dv")
        self._once(
            "solr-init",
            ["sh", "-c", "fix-fs-perms.sh solr && cp -a /template/* /solr-template"],
            mounts={solr_data: "/var/solr", solr_conf: "/solr-template"},
        )
        self._once("dv-init", ["sh", "-c", "fix-fs-perms.sh dv"], mounts={files: "/dv"})
        self._container(
            "postgres",
            network,
            IMAGES["postgres"],
            [],
            environment={"POSTGRES_USER": "dataverse", "POSTGRES_PASSWORD": _DB_PASSWORD},
        )
        self._container(
            "solr",
            network,
            IMAGES["solr"],
            ["solr-precreate", "collection1", "/template"],
            environment={"SOLR_OPTS": "-Dsolr.jetty.request.header.size=102400"},
            mounts={solr_data: "/var/solr", solr_conf: "/template"},
        )
        server = f"http://{self.host('dataverse')}:8080"
        self._container(
            "dataverse",
            network,
            IMAGES["dataverse"],
            [],
            environment={
                "DATAVERSE_SITEURL": server,
                "DATAVERSE_DB_HOST": self.host("postgres"),
                "DATAVERSE_DB_USER": "dataverse",
                "DATAVERSE_DB_PASSWORD": _DB_PASSWORD,
                "DATAVERSE_SOLR_HOST": self.host("solr"),
                "JVM_ARGS": " ".join(_JVM_OPTIONS),
            },
            mounts={files: "/dv"},
            extra=["--user", "payara", "--tmpfs", "/dumps:mode=1777", "--tmpfs", f"{_CONTAINER_TMP}:mode=1777"],
        )
        bootstrap = self.host("bootstrap")
        self.containers.append(bootstrap)
        self._say("bootstrapping: an admin, the FAKE DOI provider, a published root collection")
        done = _docker(
            "run",
            "--name",
            bootstrap,
            "--network",
            network,
            IMAGES["configbaker"],
            "sh",
            "-c",
            f"touch {_EXPOSED} && exec bootstrap.sh -u {server} -t {_READY} -e {_EXPOSED} dev",
            check=False,
        )
        if done.returncode != 0:
            raise RuntimeError(
                f"Dataverse did not bootstrap (log: {self.log})\n{done.stdout[-2000:]}{done.stderr[-2000:]}"
            )
        exposed = self.directory / "bootstrap.env"
        _docker("cp", f"{bootstrap}:{_EXPOSED}", str(exposed))
        token = next(
            line.removeprefix("API_TOKEN=").strip()
            for line in exposed.read_text(encoding="utf-8").splitlines()
            if line.startswith("API_TOKEN=")
        )
        exposed.unlink()
        token_file = self.directory / "token"
        token_file.write_text(token, encoding="utf-8")
        token_file.chmod(0o600)
        descriptor = self.directory / "dataverse.json"
        descriptor.write_text(LocalDataverse(server=server, token_file=token_file).model_dump_json(indent=2))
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

    def _volume(self, purpose: str) -> str:
        volume = self.host(purpose)
        _docker("volume", "create", volume)
        self.volumes.append(volume)
        return volume

    def _once(self, service: str, arguments: list[str], *, mounts: dict[str, str]) -> None:
        mounted = [word for volume, target in mounts.items() for word in ("--volume", f"{volume}:{target}")]
        _docker("run", "--rm", *mounted, IMAGES["configbaker"], *arguments)

    def _container(
        self,
        service: str,
        network: str,
        image: str,
        arguments: list[str],
        *,
        environment: dict[str, str] | None = None,
        mounts: dict[str, str] | None = None,
        extra: list[str] | None = None,
    ) -> str:
        name = self.host(service)
        create = ["run", "--detach", "--name", name, "--network", network, *(extra or [])]
        for key, value in (environment or {}).items():
            create += ["--env", f"{key}={value}"]
        for volume, target in (mounts or {}).items():
            create += ["--volume", f"{volume}:{target}"]
        self.containers.append(name)
        _docker(*create, image, *arguments)
        self._say(f"started {service}")
        return name

    def _say(self, message: str) -> None:
        line = f"[dataverse] {message}"
        print(line, file=sys.stderr, flush=True)
        with self.log.open("a", encoding="utf-8") as out:
            out.write(line + "\n")


def main(argv: list[str] | None = None) -> int:
    directory = Path((argv or sys.argv[1:])[0])
    stack = DataverseStack(directory, directory / "dataverse.log")
    try:
        print(stack.start().read_text(encoding="utf-8"))
        input("Dataverse is up; press Enter to stop it. ")
    finally:
        stack.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
