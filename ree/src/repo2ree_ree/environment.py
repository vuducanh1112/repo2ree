from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from repo2ree_ree.capture import NotCaptured
from repo2ree_ree.digest import Digest
from repo2ree_ree.hardware import HardwareObservation, Text
from repo2ree_ree.layout import ARTIFACTS, ENVIRONMENT_SBOMS, digest_of

SbomFormat = Literal["syft-json"]
AbsolutePath = Annotated[str, StringConstraints(pattern=r"^/")]
EnvironmentSbomDigest = Annotated[Digest, digest_of("file", f"{ARTIFACTS}/{ENVIRONMENT_SBOMS}")]
ToolDigest = Annotated[Digest, digest_of("outside")]


class _EnvironmentModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ObservedKernel(_EnvironmentModel):
    release: Text = Field(description="The kernel's release, as uname -r gives it.")
    version: Text | None = Field(default=None, description="/proc/version: the build, its compiler and its date.")
    command_line: Text | None = Field(default=None, description="/proc/cmdline: the options the kernel booted with.")


class ObservedSoftware(_EnvironmentModel):
    sbom_digest: EnvironmentSbomDigest
    sbom_format: SbomFormat = "syft-json"
    tool_version: Text = Field(description="The version of the tool that wrote the SBOM.")
    tool_digest: ToolDigest = Field(
        description="The sha256 of the tool binary that wrote the SBOM, as ree put it there."
    )
    packages: int = Field(ge=0, description="The packages the SBOM lists.")
    excluded: tuple[AbsolutePath, ...] = Field(default=(), description="What the scan left out, in path order.")
    entered: tuple[AbsolutePath, ...] = Field(
        default=(),
        description=(
            "What the activation entered (a venv, a conda prefix, a directory it put on PATH) that lies in what the "
            "scan leaves out, and that it scanned all the same, in path order."
        ),
    )


class EnvironmentObservation(_EnvironmentModel):
    hardware: HardwareObservation | NotCaptured
    kernel: ObservedKernel | NotCaptured
    software: ObservedSoftware | NotCaptured
