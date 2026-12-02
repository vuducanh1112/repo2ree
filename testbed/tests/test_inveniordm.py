from __future__ import annotations

from pathlib import Path

import pytest

from repo2ree_testbed.showcases import ALL_PROJECTS
from repo2ree_testbed.stack.inveniordm import INVENIORDM_VARIABLE, LocalInvenioRdm, _record_id, local_inveniordm


def test_a_test_finds_the_run_s_inveniordm_by_its_descriptor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    token = tmp_path / "token"
    token.write_text("a-token\n")
    local = LocalInvenioRdm(server="http://repo2ree-inveniordm-1-web:5000", token_file=token)
    descriptor = tmp_path / "inveniordm.json"
    descriptor.write_text(local.model_dump_json())
    monkeypatch.setenv(INVENIORDM_VARIABLE, str(descriptor))

    found = local_inveniordm()

    assert found == local
    assert found.token == "a-token"  # noqa: S105


def test_a_run_started_without_an_inveniordm_says_how_to_start_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(INVENIORDM_VARIABLE, raising=False)

    with pytest.raises(RuntimeError, match="--inveniordm"):
        local_inveniordm()


@pytest.mark.parametrize(
    ("doi", "record_id"), [("10.5072/zenodo.1gmwf-42a43", "1gmwf-42a43"), ("10.5281/zenodo.17", "17")]
)
def test_the_record_is_found_by_the_doi_it_minted_in_zenodo_s_form(doi: str, record_id: str) -> None:
    assert _record_id(doi) == record_id


def test_the_showcases_deposit_in_both_archives_and_one_in_both_at_once() -> None:
    assert {archive for project in ALL_PROJECTS for archive in project.deposit_in} == {"zenodo", "dataverse"}
    assert any(set(project.deposit_in) == {"zenodo", "dataverse"} for project in ALL_PROJECTS)
