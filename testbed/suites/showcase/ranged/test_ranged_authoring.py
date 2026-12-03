from __future__ import annotations

import json
import zipfile

from typed_client import Client, NewRee
from upstream_release import author, publish_index

from repo2ree_testbed.showcases import RANGED, RESULT

F = RANGED


def test_a_ranged_dependency_is_reported_and_the_release_it_resolved_to_is_sealed(
    client: Client, new_ree: NewRee
) -> None:
    publish_index(F, ("1.0",))
    ree_id = new_ree()
    author(client, ree_id, F)
    assert client.evaluate(ree_id, watch=F.watch).status == "succeeded"
    assert client.generate_sbom(ree_id, watch=F.watch).status == "succeeded"
    assert client.cross_check_sbom(ree_id, watch=F.watch).status == "succeeded"
    checked = client.ree(ree_id).subject.receipts.cross_check_sbom
    assert checked is not None
    assert (checked.declared_direct_total, checked.observed_matched, checked.version_mismatches) == (1, 1, 0), (
        "labunits, declared as >=1.0, is found in the environment"
    )

    assert client.seal(ree_id, watch=F.watch).status == "succeeded"
    assert client.sign(ree_id).status == "succeeded"
    sealed = zipfile.ZipFile(client.archive(ree_id, "sealed"))
    report = json.loads(sealed.read("ree/artifacts/reproducibility-report.json"))
    assert (report["dependency_summary"]["ranged"], report["dependency_summary"]["pinned"]) == (1, 0)
    assert sealed.read(f"ree/results/{F.experiment}/{RESULT}") == b"mean: 296.25 K\n"
