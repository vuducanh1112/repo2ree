from __future__ import annotations

import zipfile

from typed_client import Client, NewRee

from repo2ree_testbed.showcases import CONDA, RESULT

F = CONDA


def test_a_conda_environment_is_built_activated_run_and_sealed(client: Client, new_ree: NewRee) -> None:
    ree_id = new_ree()
    client.author(ree_id, F)
    assert client.generate_sbom(ree_id, watch=F.watch).status == "succeeded"
    assert client.cross_check_sbom(ree_id, watch=F.watch).status == "succeeded"
    checked = client.ree(ree_id).subject.receipts.cross_check_sbom
    assert checked is not None
    assert (checked.declared_direct_total, checked.observed_matched, checked.version_mismatches) == (1, 1, 0), (
        "numpy, declared in environment.yml, is found in the environment's conda metadata at its pinned version"
    )

    assert client.seal(ree_id, watch=F.watch).status == "succeeded"
    assert client.sign(ree_id).status == "succeeded"
    result = zipfile.ZipFile(client.archive(ree_id, "sealed")).read(f"ree/results/{F.experiment}/{RESULT}")
    assert "environment: /tmp/ree-conda-runtime/env" in result.decode().splitlines()
