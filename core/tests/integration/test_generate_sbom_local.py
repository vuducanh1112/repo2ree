from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from repo2ree_core.domain.ree.transitions import commit_receipt
from repo2ree_core.operations.handlers.author.generate_sbom import handle_generate_sbom
from repo2ree_core.operations.initialize import initialize_ree
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_ree.capture import NotCaptured
from repo2ree_ree.digest import Digest, digest_bytes
from repo2ree_ree.environment import EnvironmentObservation
from repo2ree_ree.model import ExperimentEnvironmentDefinition, Ree, ReeSubject
from repo2ree_ree.primitives import (
    ExperimentEnvironmentPath,
    OverlayPath,
    RunId,
    parse_utc_instant,
)
from repo2ree_ree.receipt import AcquireSourceReceipt, BuildExperimentEnvironmentReceipt
from repo2ree_ree.reserved_paths import RESERVED_BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT

_NOW = parse_utc_instant("2026-08-03T00:00:00Z")

NOT_OBSERVED = EnvironmentObservation(
    hardware=NotCaptured(reason="turned_off"),
    kernel=NotCaptured(reason="turned_off"),
    software=NotCaptured(reason="turned_off"),
)


def test_scanner_process_publishes_sbom_and_commits_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout = ReeLayout(tmp_path / "ree")
    store = ReeDirectory(layout)
    initialize_ree(layout, name="local")
    started = store.read_ree().subject.definition
    script = b"#!/bin/sh\nexit 0\n"
    experiment_environment = b"local experiment environment archive"
    layout.kept_environment("runtime.tar").parent.mkdir(parents=True, exist_ok=True)
    layout.kept_environment("runtime.tar").write_bytes(experiment_environment)

    definition = started.model_copy(
        update={
            "experiment_environment": ExperimentEnvironmentDefinition(
                build_experiment_environment_script_digest=digest_bytes(script),
                build_experiment_environment_script_size=len(script),
                artifact_path=ExperimentEnvironmentPath("runtime.tar"),
            )
        }
    )
    ree = Ree(subject=ReeSubject(definition=definition))
    ree = commit_receipt(
        ree,
        AcquireSourceReceipt(
            run_id=RunId("source-1"),
            started_at=_NOW,
            finished_at=_NOW,
            duration_ms=0,
            recorded_at=_NOW,
            origin_url="https://example.test/repo.tar.gz",
            source_type="tarball",
            snapshot_digest=digest_bytes(b"snapshot"),
        ),
    )
    ree = commit_receipt(
        ree,
        BuildExperimentEnvironmentReceipt(
            working_environment=NOT_OBSERVED,
            extra_files_digest=Digest("sha256:" + hashlib.sha256(b"").hexdigest()),
            run_id=RunId("build-1"),
            started_at=_NOW,
            finished_at=_NOW,
            duration_ms=0,
            recorded_at=_NOW,
            snapshot_digest=digest_bytes(b"snapshot"),
            build_experiment_environment_script_path=OverlayPath(RESERVED_BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT),
            build_experiment_environment_script_digest=digest_bytes(script),
            artifact_path=ExperimentEnvironmentPath("runtime.tar"),
            produced_artifact_digest=digest_bytes(experiment_environment),
            launch_script_digest=started.launch.launch_script_digest,
        ),
    )
    store.write_ree(ree)

    fake_syft = tmp_path / "fake-syft"
    document = '{"bomFormat":"CycloneDX","metadata":{"tools":{"components":[{"name":"syft","version":"test-1"}]}}}'
    fake_syft.write_text(
        f"#!/bin/sh\nset -eu\nfor last; do :; done\nprintf '%s' '{document}' > \"${{last#cyclonedx-json=}}\"\n",
        encoding="utf-8",
    )
    fake_syft.chmod(0o755)
    monkeypatch.setenv("REPO2REE_TOOL_SYFT", str(fake_syft))
    result = handle_generate_sbom(run_id="sbom-local", log=lambda *args: None, is_canceled=lambda: False, layout=layout)

    assert result.status == "succeeded", result.model_dump(mode="json")
    assert layout.sbom.is_file()
    receipt = store.read_ree().subject.receipts.generate_sbom
    assert receipt is not None
    assert receipt.run_id == "sbom-local"
    assert receipt.experiment_environment_digest == digest_bytes(experiment_environment)
    assert receipt.sbom_digest == digest_bytes(layout.sbom.read_bytes())
    assert receipt.tool_version == "test-1"
