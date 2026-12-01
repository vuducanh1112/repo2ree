from __future__ import annotations

from pathlib import Path

import pytest

from repo2ree_testbed.stack.dataverse import DATAVERSE_VARIABLE, LocalDataverse, local_dataverse


def test_a_test_finds_the_run_s_dataverse_by_its_descriptor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    token = tmp_path / "token"
    token.write_text("a-token\n")
    local = LocalDataverse(server="http://repo2ree-dataverse-1-dataverse:8080", token_file=token)
    descriptor = tmp_path / "dataverse.json"
    descriptor.write_text(local.model_dump_json())
    monkeypatch.setenv(DATAVERSE_VARIABLE, str(descriptor))

    found = local_dataverse()

    assert found == local
    assert found.token == "a-token"  # noqa: S105
    assert (found.collection, found.contact_email) == ("root", "depositor@example.org")


def test_a_run_started_without_a_dataverse_says_how_to_start_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(DATAVERSE_VARIABLE, raising=False)

    with pytest.raises(RuntimeError, match="--dataverse"):
        local_dataverse()
