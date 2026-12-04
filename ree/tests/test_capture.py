from __future__ import annotations

import pytest
from pydantic import ValidationError

from repo2ree_ree.capture import NotCaptured, RunCaptures, WorkspaceWrite, WorkspaceWrites, observed_variables
from repo2ree_ree.digest import Digest
from repo2ree_ree.primitives import WorkspacePath
from repo2ree_ree.variables import ObservedVariables


def test_a_failed_capture_says_why_and_a_turned_off_one_does_not() -> None:
    with pytest.raises(ValidationError):
        NotCaptured(reason="failed")
    with pytest.raises(ValidationError):
        NotCaptured(reason="turned_off", detail="asked to")


def test_a_deleted_path_has_no_content_and_a_symlink_no_digest() -> None:
    with pytest.raises(ValidationError):
        WorkspaceWrite(path=WorkspacePath("gone"), change="deleted", entry="file", size=3)
    with pytest.raises(ValidationError):
        WorkspaceWrite(
            path=WorkspacePath("link"), change="created", entry="symlink", digest=Digest("sha256:" + "a" * 64)
        )


def test_listed_writes_are_ordered_and_within_their_counts() -> None:
    one = WorkspaceWrite(path=WorkspacePath("b"), change="created", entry="file", size=1)
    other = WorkspaceWrite(path=WorkspacePath("a"), change="created", entry="file", size=1)
    with pytest.raises(ValidationError):
        WorkspaceWrites(created=2, modified=0, deleted=0, written_bytes=2, listed=(one, other))
    with pytest.raises(ValidationError):
        WorkspaceWrites(created=1, modified=0, deleted=0, written_bytes=2, listed=(other, one))


def test_every_capture_is_observed_or_says_why_not() -> None:
    captured = RunCaptures.model_validate(
        {
            "hardware": {"reason": "turned_off"},
            "processes": {"reason": "turned_off"},
            "network": {"reason": "turned_off"},
            "file_access": {"reason": "turned_off"},
            "variables": {"reason": "turned_off"},
            "workspace_writes": {"reason": "failed", "detail": "unreadable"},
        }
    )

    assert observed_variables(captured) is None
    assert observed_variables(captured.model_copy(update={"variables": ObservedVariables()})) == ObservedVariables()
    with pytest.raises(ValidationError):
        RunCaptures.model_validate({"variables": {}})
