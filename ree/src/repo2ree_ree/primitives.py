from __future__ import annotations

import re
from typing import Any, ClassVar, Literal

from pydantic import GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema

from repo2ree_ree.digest import Digest
from repo2ree_ree.instant import UtcInstant, format_utc_instant, parse_utc_instant
from repo2ree_ree.paths import validate_path_segment, validate_relative_path
from repo2ree_ree.scalar import StringValue

SourceType = Literal["", "git", "hg", "svn", "cvs", "bzr", "tarball", "zip"]
SourceHistory = Literal["full", "tip"]


class RunId(StringValue):
    @classmethod
    def validate(cls, value: str) -> str:
        return validate_path_segment(value, kind="run_id")


class ReePath(StringValue):
    RELATIVE_TO: ClassVar[tuple[str, ...]] = (".",)

    @classmethod
    def validate(cls, value: str) -> str:
        validate_relative_path(value)
        return value

    @classmethod
    def __get_pydantic_json_schema__(cls, schema: CoreSchema, handler: GetJsonSchemaHandler) -> JsonSchemaValue:
        found: dict[str, Any] = handler(schema)
        return found | {"x-relative-to": list(cls.RELATIVE_TO)}


class OverlayPath(ReePath):
    RELATIVE_TO: ClassVar[tuple[str, ...]] = ("overlay",)


class WorkspacePath(ReePath):
    RELATIVE_TO: ClassVar[tuple[str, ...]] = ("workspace",)


class ArtifactPath(ReePath):
    pass


class ExperimentEnvironmentPath(WorkspacePath):
    RELATIVE_TO: ClassVar[tuple[str, ...]] = ("workspace", ".", "artifacts")


class ScriptPath(WorkspacePath):
    pass


class ReeRevision(Digest):
    pass


_GIT_OBJECT_ID = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


class GitRevision(StringValue):
    @classmethod
    def validate(cls, value: str) -> str:
        if not _GIT_OBJECT_ID.match(value):
            raise ValueError(f"a git revision is a full lowercase commit id: {value!r}")
        return value


class Swhid(StringValue):
    @classmethod
    def validate(cls, value: str) -> str:
        if not value.startswith("swh:1:"):
            raise ValueError("Swhid must use the swh:1:<object>:<hash> form")
        return value


_DOI = re.compile(r"^10\.\d{4,9}/\S+$")


class Doi(StringValue):
    @classmethod
    def validate(cls, value: str) -> str:
        if not _DOI.match(value):
            raise ValueError(f"a DOI is its bare name, 10.<registrant>/<suffix>, with no resolver in front: {value!r}")
        return value


_SPDX_LICENSE_ID = re.compile(r"^(?:LicenseRef-)?[A-Za-z0-9][A-Za-z0-9.+-]*$")


class SpdxLicenseId(StringValue):
    @classmethod
    def validate(cls, value: str) -> str:
        if not _SPDX_LICENSE_ID.match(value):
            raise ValueError(f"a license is one SPDX license identifier, such as CC-BY-4.0 or MIT: {value!r}")
        return value


_LAUNCH_OPTION = re.compile(r"^[^\s'\"`$\\;|&<>(){}]+$")
_VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class VariableName(StringValue):
    @classmethod
    def validate(cls, value: str) -> str:
        if not _VARIABLE_NAME.fullmatch(value):
            raise ValueError(
                f"a variable name is letters, digits and underscores, not starting with a digit: {value!r}"
            )
        return value


class LaunchOption(StringValue):
    @classmethod
    def validate(cls, value: str) -> str:
        if not _LAUNCH_OPTION.match(value):
            raise ValueError(f"a launch option holds no whitespace, quoting or shell syntax: {value!r}")
        return value


__all__ = [
    "ArtifactPath",
    "Digest",
    "Doi",
    "ExperimentEnvironmentPath",
    "GitRevision",
    "LaunchOption",
    "OverlayPath",
    "ReePath",
    "ReeRevision",
    "RunId",
    "ScriptPath",
    "SourceHistory",
    "SourceType",
    "SpdxLicenseId",
    "Swhid",
    "UtcInstant",
    "VariableName",
    "WorkspacePath",
    "format_utc_instant",
    "parse_utc_instant",
]
