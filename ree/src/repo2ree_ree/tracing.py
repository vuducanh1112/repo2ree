from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from repo2ree_ree.digest import Digest
from repo2ree_ree.layout import ARTIFACTS, FILE_ACCESSES, digest_of

TracedPath = Annotated[str, StringConstraints(min_length=1)]
NetworkFamily = Literal["inet", "inet6", "unix"]
NetworkCall = Literal["connect", "bind", "sendto"]
NetworkOutcome = Literal["succeeded", "in_progress", "failed"]
FileAccessKind = Literal["read", "written", "created_directory", "renamed_from", "renamed_to", "deleted", "truncated"]
FileAccessListingDigest = Annotated[Digest, digest_of("file", f"{ARTIFACTS}/{FILE_ACCESSES}")]


class _TracedModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ExecutedProgram(_TracedModel):
    program: TracedPath = Field(description="The program as the script's processes executed it.")
    runs: int = Field(ge=1)


class ProcessesStarted(_TracedModel):
    started: int = Field(ge=0, description="The processes the script started, its own not counted; threads are not.")
    programs_total: int = Field(ge=0, description="The distinct programs they executed.")
    programs: tuple[ExecutedProgram, ...] = Field(default=(), description="The first of them by path.")

    @model_validator(mode="after")
    def _listed_in_order_within_the_count(self) -> Self:
        _in_order([(program.program,) for program in self.programs], self.programs_total)
        return self


class NetworkUse(_TracedModel):
    call: NetworkCall
    family: NetworkFamily
    address: TracedPath = Field(description="The IP address, or the socket's path for a local socket.")
    port: int | None = Field(default=None, ge=0, le=65535, description="None for a local socket.")
    outcome: NetworkOutcome
    times: int = Field(ge=1)


class NetworkAccess(_TracedModel):
    uses_total: int = Field(ge=0, description="The distinct calls, addresses, ports and outcomes.")
    uses: tuple[NetworkUse, ...] = Field(default=(), description="The first of them by address.")

    @model_validator(mode="after")
    def _listed_in_order_within_the_count(self) -> Self:
        _in_order([network_key(use) for use in self.uses], self.uses_total)
        return self


class AccessedFile(_TracedModel):
    file: TracedPath = Field(
        description="The file as the process named it; a relative one is relative to that process's directory."
    )
    access: FileAccessKind
    times: int = Field(ge=1)


class FileAccess(_TracedModel):
    accesses_total: int = Field(ge=0, description="The distinct paths and kinds of access.")
    written: int = Field(ge=0, description="The distinct paths changed in any way.")
    read: int = Field(ge=0, description="The distinct paths opened for reading only.")
    accesses: tuple[AccessedFile, ...] = Field(default=(), description="The first of them by path.")
    listing_digest: FileAccessListingDigest | None = Field(
        default=None, description="The list of every one of them, kept beside the receipt; None where none is kept."
    )

    @model_validator(mode="after")
    def _listed_in_order_within_the_count(self) -> Self:
        _in_order([(access.file, access.access) for access in self.accesses], self.accesses_total)
        return self


class FileAccessListing(_TracedModel):
    accesses: tuple[AccessedFile, ...] = Field(description="Every file accessed, by path and kind of access.")
    programs: tuple[ExecutedProgram, ...] = Field(default=(), description="Every program the processes executed.")

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        keys = [(access.file, access.access) for access in self.accesses]
        if keys != sorted(set(keys)):
            raise ValueError("a listing names each file and kind of access once, in order")
        programs = [program.program for program in self.programs]
        if programs != sorted(set(programs)):
            raise ValueError("a listing names each program once, in order")
        return self


def network_key(use: NetworkUse) -> tuple[str, ...]:
    return (use.address, f"{use.port if use.port is not None else -1:06d}", use.call, use.outcome)


def _in_order(keys: list[tuple[str, ...]], total: int) -> None:
    if keys != sorted(set(keys)):
        raise ValueError("traced entries are listed once each, in order")
    if len(keys) > total:
        raise ValueError("more entries are listed than were counted")


class NetworkEndpoint(_TracedModel):
    call: NetworkCall
    family: NetworkFamily
    address: TracedPath
    port: int | None = Field(default=None, ge=0, le=65535)


class ProgramsDifference(_TracedModel):
    only_author: tuple[TracedPath, ...] = Field(default=(), description="Programs, by name, only the author's run ran.")
    only_reviewer: tuple[TracedPath, ...] = Field(default=(), description="Programs, by name, only the reviewer's ran.")


class NetworkDifference(_TracedModel):
    only_author: tuple[NetworkEndpoint, ...] = ()
    only_reviewer: tuple[NetworkEndpoint, ...] = ()


class FilesDifference(_TracedModel):
    only_author: tuple[TracedPath, ...] = Field(default=(), description="Files only the author's run changed.")
    only_reviewer: tuple[TracedPath, ...] = Field(default=(), description="Files only the reviewer's run changed.")


class TracedComparison(_TracedModel):
    programs: ProgramsDifference | None = Field(default=None, description="None when either run did not record them.")
    network: NetworkDifference | None = Field(default=None, description="None when either run did not record it.")
    files_changed: FilesDifference | None = Field(
        default=None, description="None when either run did not record the files it opened."
    )
