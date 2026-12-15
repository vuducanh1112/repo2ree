from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from repo2ree_ree.environment import AbsolutePath
from repo2ree_ree.primitives import Digest
from repo2ree_ree.tracing import TracedPath

FrozenKind = Literal["file", "symlink", "directory"]
FreezeReason = Literal["accessed", "executed", "listed", "on_the_way", "package", "bytecode_source", "loader"]
PackageCheck = Literal["matches", "differs", "unchecked"]
LeftOutReason = Literal["relative", "pseudo_filesystem", "the_ree", "ree_tools", "generated", "private", "gone"]
SourceKind = Literal["deb", "wheel"]
PermissionBits = Annotated[int, Field(ge=0, le=0o7777)]
ArchiveUrl = Annotated[str, Field(pattern=r"^https://[^\s]+$")]


class _FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class OwningPackage(_FrozenModel):
    name: str = Field(min_length=1)
    version: str
    check: PackageCheck = Field(description="Whether the file still has the digest its package records for it.")


class FrozenSource(_FrozenModel):
    kind: SourceKind
    name: str = Field(min_length=1)
    version: str = Field(min_length=1)
    url: ArchiveUrl = Field(description="Where the package's archive publishes it.")
    digest: Digest = Field(description="The package file's sha256, as the freeze fetched it.")
    size: int = Field(ge=1)


class FrozenFile(_FrozenModel):
    path: AbsolutePath
    kind: FrozenKind
    reasons: tuple[FreezeReason, ...] = Field(min_length=1, description="Why it was frozen, each reason once.")
    mode: PermissionBits = Field(description="Its permission bits, as on the machine frozen.")
    target: str | None = Field(default=None, description="Where a symlink points, as it reads.")
    digest: Digest | None = Field(default=None, description="A file's sha256.")
    size: int | None = Field(default=None, ge=0)
    package: OwningPackage | None = Field(default=None, description="The package an SBOM says owns the file.")
    source: Digest | None = Field(
        default=None,
        description="The package the file's bytes are unpacked from, by its digest; none when they were copied from "
        "the machine, no archive holding them.",
    )
    member: str | None = Field(default=None, min_length=1, description="Where the source package holds the file.")

    @model_validator(mode="after")
    def _shaped_by_its_kind(self) -> Self:
        if list(self.reasons) != sorted(set(self.reasons)):
            raise ValueError("a frozen file names each reason once, in order")
        if (self.kind == "symlink") != (self.target is not None):
            raise ValueError("a symlink, and only a symlink, has a target")
        if (self.kind == "file") != (self.digest is not None and self.size is not None):
            raise ValueError("a file, and only a file, has a digest and a size")
        if self.package is not None and self.kind != "file":
            raise ValueError("only a file has a package")
        if (self.source is None) != (self.member is None):
            raise ValueError("a file unpacked from a source names where the source holds it")
        if self.source is not None and self.kind != "file":
            raise ValueError("only a file is unpacked from a source")
        return self


class LeftOutPath(_FrozenModel):
    path: TracedPath
    reason: LeftOutReason


class RootManifest(_FrozenModel):
    sources: tuple[FrozenSource, ...] = Field(
        default=(), description="The packages frozen files are unpacked from, each once, by digest."
    )
    files: tuple[FrozenFile, ...] = Field(description="Every entry of the frozen root, by path.")
    left_out: tuple[LeftOutPath, ...] = Field(
        default=(), description="What the steps used and the freeze did not take."
    )

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        paths = [frozen.path for frozen in self.files]
        if paths != sorted(set(paths)):
            raise ValueError("a root manifest names each path once, in order")
        left = [left.path for left in self.left_out]
        if left != sorted(set(left)):
            raise ValueError("a root manifest leaves each path out once, in order")
        digests = [source.digest for source in self.sources]
        if digests != sorted(set(digests)):
            raise ValueError("a root manifest names each source once, in order")
        if not {frozen.source for frozen in self.files if frozen.source is not None} <= set(digests):
            raise ValueError("a frozen file is unpacked only from a source the manifest names")
        return self


class LeftOut(_FrozenModel):
    reason: LeftOutReason
    paths: int = Field(ge=1)


KernelDistribution = Literal["ubuntu", "debian"]
KernelArchitecture = Literal["amd64", "arm64"]
UnpublishedReason = Literal["not_observed", "unknown_distribution", "not_published", "archive_unreachable"]
PackageName = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9.+-]*$")]


class KernelPackage(_FrozenModel):
    name: PackageName
    version: str = Field(min_length=1)
    url: ArchiveUrl = Field(description="Where the distribution's archive keeps the package.")
    sha256: Digest = Field(description="The package file's sha256, as the freeze took it from the archive.")
    size: int = Field(ge=1)


class PublishedKernel(_FrozenModel):
    lookup: Literal["published"] = "published"
    release: str = Field(min_length=1, description="The kernel's release, as the steps' uname -r gave it.")
    version: str = Field(min_length=1, description="The kernel's /proc/version, as the steps recorded it.")
    distribution: KernelDistribution
    architecture: KernelArchitecture
    packages: tuple[KernelPackage, ...] = Field(
        min_length=1, description="The packages holding the kernel image and its modules."
    )


class UnpublishedKernel(_FrozenModel):
    lookup: Literal["unpublished"] = "unpublished"
    release: str | None = Field(default=None, description="The kernel's release, when the steps recorded it.")
    version: str | None = Field(default=None, description="The kernel's /proc/version, when the steps recorded it.")
    reason: UnpublishedReason


KernelLookup = Annotated[PublishedKernel | UnpublishedKernel, Field(discriminator="lookup")]
