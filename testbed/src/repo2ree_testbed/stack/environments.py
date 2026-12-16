from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal

from repo2ree_testbed.artifacts import ROOT
from repo2ree_testbed.stack.docker import engine_side
from repo2ree_testbed.stack.workbench_cleanup import OWNER_LABEL, STARTER_LABEL, starter

_SOURCE_ONLY = frozenset({"REPO2REE_CLI_PATH", "WORKBENCH_TOOLS_BUNDLE"})


class EnvironmentName(StrEnum):
    BARE = "bare"
    BARE_MEASURED = "bare-measured"
    DOCKER = "docker"
    PODMAN = "podman"
    SLURM = "slurm"


DNS_VARIABLE = "REPO2REE_ENVIRONMENT_DNS"
LOADED = ROOT / "dist" / "environments"


@dataclass(frozen=True)
class Environment:
    name: EnvironmentName
    engine: Literal["docker", "podman", ""] = ""
    privileged: bool = False
    scratch: tuple[str, ...] = ()
    nested_daemon: bool = False

    @property
    def image(self) -> str:
        loaded = LOADED / f"{self.name}.image"
        try:
            return loaded.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            raise RuntimeError(
                f"the {self.name} machine's image is not loaded from this checkout: just _load-environment {self.name}"
            ) from None


ENVIRONMENTS: dict[EnvironmentName, Environment] = {
    environment.name: environment
    for environment in (
        Environment(EnvironmentName.BARE),
        Environment(EnvironmentName.BARE_MEASURED),
        Environment(
            EnvironmentName.DOCKER,
            engine="docker",
            privileged=True,
            scratch=("/var/lib/docker",),
            nested_daemon=True,
        ),
        Environment(EnvironmentName.PODMAN, engine="podman", privileged=True),
        Environment(EnvironmentName.SLURM, privileged=True),
    )
}


def machine_command(
    environment: Environment,
    variables: Mapping[str, str],
    command_on_machine: Sequence[str],
    *,
    container: str,
    owner: str,
    network: str,
    mounts: Sequence[Path],
) -> list[str]:
    user = f"{os.getuid()}:{os.getgid()}"
    command = ["docker", "run", "--rm", "--init", "--name", container, "--hostname", environment.name]
    command += ["--label", f"{OWNER_LABEL}={owner}", "--label", f"{STARTER_LABEL}={starter()}"]
    command += ["--network", network] if network else ["--add-host", "host.docker.internal:host-gateway"]
    command += (
        ["--privileged", "--env", f"REPO2REE_ENVIRONMENT_USER={user}"] if environment.privileged else ["--user", user]
    )
    for index, target in enumerate(environment.scratch):
        volume = f"source={container}-scratch-{index},target={target},volume-label={OWNER_LABEL}={owner}"
        command += ["--mount", f"type=volume,{volume}"]
    for path in mounts:
        command += ["--volume", f"{engine_side(path)}:{path}"]
    for variable, value in variables.items():
        if variable not in _SOURCE_ONLY:
            command += ["--env", f"{variable}={value}"]
    return [*command, environment.image, *command_on_machine]


MACHINE_VARIABLE = "E2E_MACHINE"
MACHINE_CONTAINERS_VARIABLE = "E2E_MACHINE_CONTAINERS"
MACHINE_WORKDIRS_VARIABLE = "E2E_MACHINE_WORKDIRS"


def machine_exec(
    environment: Environment,
    container: str,
    command_on_machine: Sequence[str],
    variables: Mapping[str, str] | None = None,
    workdir: Path | None = None,
    *,
    terminal: bool = False,
) -> list[str]:
    uid, gid = os.getuid(), os.getgid()
    command = ["docker", "exec", "--interactive", *(("--tty",) if terminal else ()), "--user", f"{uid}:{gid}"]
    if environment.privileged:
        command += ["--env", "HOME=/home/researcher", "--env", f"XDG_RUNTIME_DIR=/run/user/{uid}"]
    for name, value in (variables or {}).items():
        command += ["--env", f"{name}={value}"]
    if workdir is not None:
        command += ["--workdir", str(workdir)]
    return [*command, container, *command_on_machine]
