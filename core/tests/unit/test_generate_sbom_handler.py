from __future__ import annotations

from pathlib import Path

import pytest
from ree_definitions import LAUNCH, NO_EXTRA_FILES, NOT_OBSERVED, SNAPSHOT_DIGEST, ree_definition, with_fixed_scripts

from repo2ree_core.analysis.sbom.scan import ScanOutcome
from repo2ree_core.domain.ree.envelope import ReceiptEnvelopeFields
from repo2ree_core.domain.ree.transitions import commit_receipt, record_seal
from repo2ree_core.operations.handlers.author import generate_sbom
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_core.persistence.repository import ReeRevisionConflictError
from repo2ree_protocol.command import GenerateSbomArgs
from repo2ree_protocol.result import ActionResult
from repo2ree_ree.digest import digest_bytes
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
_SNAPSHOT = SNAPSHOT_DIGEST
_SCRIPT = b"#!/bin/sh\nprintf experiment environment > runtime.tar\n"
_EXPERIMENT_ENVIRONMENT = b"experiment environment archive"
_SBOM = b'{"bomFormat":"CycloneDX"}'


def _envelope(run_id: str) -> ReceiptEnvelopeFields:
    return ReceiptEnvelopeFields(
        run_id=RunId(run_id),
        started_at=_NOW,
        finished_at=_NOW,
        duration_ms=0,
        recorded_at=_NOW,
    )


def _ree(
    *,
    with_build: bool = True,
    experiment_environment_path: str = "runtime.tar",
) -> Ree:
    definition = ree_definition(
        experiment_environment=ExperimentEnvironmentDefinition(
            build_experiment_environment_script_digest=digest_bytes(_SCRIPT),
            build_experiment_environment_script_size=len(_SCRIPT),
            artifact_path=ExperimentEnvironmentPath(
                experiment_environment_path,
            ),
        ),
    )
    ree = Ree(subject=ReeSubject(definition=definition))
    ree = commit_receipt(
        ree,
        AcquireSourceReceipt(
            **_envelope("source-1"),
            origin_url="https://example.test/repo.tar.gz",
            source_type="tarball",
            snapshot_digest=_SNAPSHOT,
        ),
    )
    if not with_build:
        return ree
    return commit_receipt(
        ree,
        BuildExperimentEnvironmentReceipt(
            working_environment=NOT_OBSERVED,
            extra_files_digest=NO_EXTRA_FILES,
            **_envelope("build-1"),
            snapshot_digest=_SNAPSHOT,
            build_experiment_environment_script_path=OverlayPath(RESERVED_BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT),
            build_experiment_environment_script_digest=digest_bytes(_SCRIPT),
            artifact_path=ExperimentEnvironmentPath(experiment_environment_path),
            produced_artifact_digest=digest_bytes(_EXPERIMENT_ENVIRONMENT),
            launch_script_digest=LAUNCH,
        ),
    )


def _workbench(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ree: Ree | None = None,
) -> tuple[ReeLayout, ReeDirectory]:
    layout = ReeLayout(tmp_path / "ree")
    store = ReeDirectory(layout)
    store.ensure_dirs()
    kept = layout.kept_environment("runtime.tar")
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_bytes(_EXPERIMENT_ENVIRONMENT)
    store.write_ree(with_fixed_scripts(store.layout, ree or _ree()))
    return layout, store


def _successful_scan(_experiment_environment: Path, output: Path, **_kwargs: object) -> ScanOutcome:
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(_SBOM)
    return ScanOutcome(returncode=0, tool_version="1.2.3")


def _run(layout: ReeLayout) -> ActionResult:
    return generate_sbom.handle_generate_sbom(
        run_id="sbom-1", log=lambda *args: None, is_canceled=lambda: False, layout=layout
    )


def test_success_commits_inline_receipt_and_publishes_document(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, store = _workbench(tmp_path, monkeypatch)
    monkeypatch.setattr(generate_sbom, "scan_experiment_environment_archive", _successful_scan)

    result = _run(layout)

    receipt = store.read_ree().subject.receipts.generate_sbom
    assert result.status == "succeeded"
    assert layout.sbom.read_bytes() == _SBOM
    assert receipt is not None
    assert receipt.run_id == "sbom-1"
    assert receipt.experiment_environment_path == "runtime.tar"
    assert receipt.experiment_environment_digest == digest_bytes(_EXPERIMENT_ENVIRONMENT)
    assert receipt.sbom_path == "artifacts/sbom.json"
    assert receipt.sbom_digest == digest_bytes(_SBOM)
    assert receipt.sbom_format == "cyclonedx-json"
    assert receipt.tool_version == "1.2.3"


@pytest.mark.parametrize(
    ("outcome", "write_output", "message"),
    [
        (ScanOutcome(returncode=7), True, "syft failed"),
        (ScanOutcome(returncode=0, tool_version="1.2.3"), False, "without producing"),
        (ScanOutcome(returncode=0), True, "did not report its tool version"),
    ],
)
def test_invalid_scan_result_preserves_existing_document_and_commits_no_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    outcome: ScanOutcome,
    write_output: bool,
    message: str,
) -> None:
    layout, store = _workbench(tmp_path, monkeypatch)
    layout.sbom.parent.mkdir(parents=True, exist_ok=True)
    layout.sbom.write_bytes(b"old sbom")

    def scan(_experiment_environment: Path, output: Path, **_kwargs: object) -> ScanOutcome:
        if write_output:
            output.write_bytes(b"partial")
        return outcome

    monkeypatch.setattr(generate_sbom, "scan_experiment_environment_archive", scan)

    result = _run(layout)

    assert result.status == "failed"
    assert result.failure is not None
    assert message in result.failure.message
    assert layout.sbom.read_bytes() == b"old sbom"
    assert store.read_ree().subject.receipts.generate_sbom is None
    assert not list(layout.artifacts.glob(".sbom.json.*.tmp"))


def test_canceled_scan_preserves_existing_document_and_commits_no_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, store = _workbench(tmp_path, monkeypatch)
    layout.sbom.parent.mkdir(parents=True, exist_ok=True)
    layout.sbom.write_bytes(b"old sbom")

    def scan(_experiment_environment: Path, output: Path, **_kwargs: object) -> ScanOutcome:
        output.write_bytes(b"partial")
        return ScanOutcome(returncode=-15, canceled=True)

    monkeypatch.setattr(generate_sbom, "scan_experiment_environment_archive", scan)

    result = _run(layout)

    assert result.status == "canceled"
    assert layout.sbom.read_bytes() == b"old sbom"
    assert store.read_ree().subject.receipts.generate_sbom is None
    assert not list(layout.artifacts.glob(".sbom.json.*.tmp"))


@pytest.mark.parametrize(
    ("ree", "experiment_environment_bytes", "message", "category"),
    [
        (_ree(with_build=False), _EXPERIMENT_ENVIRONMENT, "experiment environment has not been built", "precondition"),
        (
            _ree(experiment_environment_path="runtime.img"),
            _EXPERIMENT_ENVIRONMENT,
            "tarball or SIF image only",
            "validation",
        ),
        (_ree(), b"changed", "does not match the selected build", "precondition"),
        (record_seal(_ree(), sealed_at=_NOW), _EXPERIMENT_ENVIRONMENT, "sealed REE", "precondition"),
    ],
)
def test_preconditions_reject_invalid_experiment_environment_evidence_before_scanning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ree: Ree,
    experiment_environment_bytes: bytes,
    message: str,
    category: str,
) -> None:
    layout, store = _workbench(tmp_path, monkeypatch, ree)
    layout.kept_environment("runtime.tar").write_bytes(experiment_environment_bytes)
    scanned = False

    def scan(*args: object, **kwargs: object) -> ScanOutcome:
        nonlocal scanned
        scanned = True
        return ScanOutcome(returncode=0, tool_version="1.2.3")

    monkeypatch.setattr(generate_sbom, "scan_experiment_environment_archive", scan)

    result = generate_sbom.handle_generate_sbom(
        run_id="sbom-rejected", log=lambda *args: None, is_canceled=lambda: False, layout=layout
    )

    assert result.status == "failed"
    assert result.failure is not None
    assert result.failure.category == category
    assert message in result.failure.message
    assert scanned is False
    assert store.read_ree().subject.receipts.generate_sbom is None


def test_revision_conflict_does_not_select_the_new_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, store = _workbench(tmp_path, monkeypatch)
    monkeypatch.setattr(generate_sbom, "scan_experiment_environment_archive", _successful_scan)

    def conflict(*args: object, **kwargs: object) -> None:
        raise ReeRevisionConflictError("REE changed while the scan ran")

    monkeypatch.setattr(generate_sbom, "save_ree", conflict)

    result = _run(layout)

    assert result.status == "failed"
    assert result.failure is not None
    assert result.failure.category == "conflict"
    assert result.failure.retryable is True
    assert store.read_ree().subject.receipts.generate_sbom is None
    assert layout.sbom.read_bytes() == _SBOM


def test_a_current_sbom_is_not_scanned_again_unless_asked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, _store = _workbench(tmp_path, monkeypatch)
    scans: list[Path] = []

    def scan(experiment_environment: Path, output: Path, **kwargs: object) -> ScanOutcome:
        scans.append(experiment_environment)
        return _successful_scan(experiment_environment, output, **kwargs)

    monkeypatch.setattr(generate_sbom, "scan_experiment_environment_archive", scan)

    assert _run(layout).status == "succeeded"
    assert _run(layout).status == "succeeded"
    assert len(scans) == 1
    again = generate_sbom.handle_generate_sbom(
        GenerateSbomArgs(again=True), run_id="sbom-again", log=lambda *a: None, is_canceled=lambda: False, layout=layout
    )
    assert again.status == "succeeded"
    assert len(scans) == 2
