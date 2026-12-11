from __future__ import annotations

from typing import Annotated, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

from repo2ree_ree.digest import Digest
from repo2ree_ree.layout import digest_of
from repo2ree_ree.primitives import WorkspacePath
from repo2ree_ree.tracing import FileAccess, NetworkAccess, ProcessesStarted
from repo2ree_ree.variables import ObservedVariables

Capture = Literal["file_access", "network", "processes", "variables", "workspace_writes"]
OptInCapture = Literal["file_access"]
CAPTURES: tuple[Capture, ...] = get_args(Capture)
OPT_IN_CAPTURES: tuple[OptInCapture, ...] = get_args(OptInCapture)
NotCapturedReason = Literal["turned_off", "failed"]
WorkspaceChange = Literal["created", "modified", "deleted"]
WorkspaceEntry = Literal["file", "symlink"]

WrittenDigest = Annotated[
    Digest | None, digest_of("file", "workspace", named_by="captured.workspace_writes.listed[*].path")
]


class _CaptureModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class NotCaptured(_CaptureModel):
    reason: NotCapturedReason
    detail: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _a_failure_says_why(self) -> Self:
        if (self.reason == "failed") != (self.detail is not None):
            raise ValueError("a failed capture says why, and only a failed one")
        return self


class WorkspaceWrite(_CaptureModel):
    path: WorkspacePath
    change: WorkspaceChange
    entry: WorkspaceEntry
    size: int | None = Field(default=None, ge=0)
    digest: WrittenDigest = None

    @model_validator(mode="after")
    def _content_of_what_is_there(self) -> Self:
        if self.change == "deleted" and (self.size is not None or self.digest is not None):
            raise ValueError("a deleted path has no size or digest")
        if self.entry == "symlink" and self.digest is not None:
            raise ValueError("a symlink has no content digest")
        return self


class WorkspaceWrites(_CaptureModel):
    created: int = Field(ge=0)
    modified: int = Field(ge=0)
    deleted: int = Field(ge=0)
    written_bytes: int = Field(ge=0)
    listed: tuple[WorkspaceWrite, ...] = ()
    unreadable: tuple[WorkspacePath, ...] = ()

    @model_validator(mode="after")
    def _listed_once_each_within_the_counts(self) -> Self:
        paths = [str(write.path) for write in self.listed]
        if paths != sorted(set(paths)):
            raise ValueError("written paths are listed once each, in path order")
        for change in get_args(WorkspaceChange):
            if sum(write.change == change for write in self.listed) > getattr(self, change):
                raise ValueError(f"more {change} paths are listed than were counted")
        if [str(path) for path in self.unreadable] != sorted({str(path) for path in self.unreadable}):
            raise ValueError("unreadable paths are listed once each, in path order")
        return self

    @property
    def total(self) -> int:
        return self.created + self.modified + self.deleted


class ScriptCaptures(_CaptureModel):
    processes: ProcessesStarted | NotCaptured
    network: NetworkAccess | NotCaptured
    file_access: FileAccess | NotCaptured
    workspace_writes: WorkspaceWrites | NotCaptured

    @classmethod
    def of(cls, captured: RunCaptures | None) -> ScriptCaptures | None:
        if captured is None:
            return None
        return cls(
            processes=captured.processes,
            network=captured.network,
            file_access=captured.file_access,
            workspace_writes=captured.workspace_writes,
        )


class RunCaptures(_CaptureModel):
    processes: ProcessesStarted | NotCaptured
    network: NetworkAccess | NotCaptured
    file_access: FileAccess | NotCaptured
    variables: ObservedVariables | NotCaptured
    workspace_writes: WorkspaceWrites | NotCaptured

    def observed_variables(self) -> ObservedVariables | None:
        return self.variables if isinstance(self.variables, ObservedVariables) else None


def observed_variables(captured: RunCaptures | None) -> ObservedVariables | None:
    return captured.observed_variables() if captured is not None else None
