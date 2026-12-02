from __future__ import annotations

import json
from pathlib import Path

import pytest
from ree_definitions import LAUNCH, ree_definition, with_fixed_scripts

from repo2ree_core.domain.ree.envelope import ReceiptEnvelopeFields
from repo2ree_core.domain.ree.transitions import commit_receipt, revision_of
from repo2ree_core.operations.handlers.author import cross_check_sbom, observe_hardware
from repo2ree_core.operations.handlers.author.patch_ree_definition import handle_patch_ree_definition
from repo2ree_core.operations.handlers.author.write_script import handle_write_script
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_protocol.command import PatchReeDefinitionArgs, WriteScriptArgs
from repo2ree_ree.digest import digest_bytes
from repo2ree_ree.hardware import (
    HardwareObservation,
    HardwareRequirements,
    ObservedHost,
    ObservedLimits,
    Probe,
)
from repo2ree_ree.model import (
    ActivateExperimentEnvironmentDefinition,
    ExperimentEnvironmentDefinition,
    Ree,
    ReeSubject,
    SourceDefinition,
)
from repo2ree_ree.primitives import (
    ArtifactPath,
    ExperimentEnvironmentPath,
    OverlayPath,
    RunId,
    WorkspacePath,
    parse_utc_instant,
)
from repo2ree_ree.receipt import (
    AcquireSourceReceipt,
    BuildExperimentEnvironmentReceipt,
    EvaluateReproducibilityReceipt,
    GenerateSbomReceipt,
)
from repo2ree_ree.reserved_paths import (
    RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT,
    RESERVED_BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT,
    experiment_run_script_path,
)

_NOW = parse_utc_instant("2026-08-03T00:00:00Z")
_BUILD = b"#!/bin/sh\nexit 0\n"
_ACTIVATE = b'#!/bin/sh\nexec "$@"\n'
_EXPERIMENT_ENVIRONMENT = b"experiment_environment"
_SNAPSHOT = digest_bytes(b"snapshot")
_REPORT = {
    "dependency_level": 3,
    "environment_level": 1,
    "machine_level": 0,
    "dependency_summary": {"manifests": 1, "total": 1, "locked": 1},
    "dependencies": [
        {
            "ecosystem": "pypi",
            "name": "requests",
            "declared_constraint": "==2.31.0",
            "declared_in": "requirements.txt",
            "locked_version": "2.31.0",
            "status": "locked",
        }
    ],
    "threats": [],
}
_SBOM = {
    "bomFormat": "CycloneDX",
    "specVersion": "1.6",
    "components": [{"name": "requests", "purl": "pkg:pypi/requests@2.31.0"}],
}


def _envelope(run_id: str) -> ReceiptEnvelopeFields:
    return ReceiptEnvelopeFields(
        run_id=RunId(run_id),
        started_at=_NOW,
        finished_at=_NOW,
        duration_ms=0,
        recorded_at=_NOW,
    )


def _ree() -> Ree:
    return Ree(
        subject=ReeSubject(
            definition=ree_definition(
                name="demo",
                experiment_environment=ExperimentEnvironmentDefinition(
                    build_experiment_environment_script_digest=digest_bytes(_BUILD),
                    build_experiment_environment_script_size=len(_BUILD),
                ),
                activate_experiment_environment=ActivateExperimentEnvironmentDefinition(
                    activate_experiment_environment_script_digest=digest_bytes(_ACTIVATE),
                    activate_experiment_environment_script_size=len(_ACTIVATE),
                ),
            )
        )
    )


def _workbench(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ree: Ree | None = None,
) -> tuple[ReeLayout, ReeDirectory]:
    layout = ReeLayout(tmp_path / "ree")
    store = ReeDirectory(layout)
    store.ensure_dirs()
    store.overlay.write_bytes(RESERVED_BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT, _BUILD)
    store.overlay.write_bytes(RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT, _ACTIVATE)
    store.write_ree(with_fixed_scripts(store.layout, ree or _ree()))
    return layout, store


def test_definition_patch_hydrates_experiment_script_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, store = _workbench(tmp_path, monkeypatch)
    script_path = experiment_run_script_path("analysis")
    script = b"#!/bin/sh\nprintf result\n"
    store.overlay.write_bytes(script_path, script)

    result = handle_patch_ree_definition(
        PatchReeDefinitionArgs(
            patch={
                "experiment_environment": {"artifact_path": "runtime.tar"},
                "experiments": [{"name": "analysis", "output_paths": ["result.txt"]}],
            },
            expected_version=str(revision_of(store.read_ree())),
        ),
        log=lambda *args: None,
        is_canceled=lambda: False,
        layout=layout,
    )

    definition = store.read_ree().subject.definition
    assert result.status == "succeeded"
    assert definition.experiment_environment is not None
    assert definition.experiment_environment.artifact_path == WorkspacePath("runtime.tar")
    experiment = definition.experiments[0]
    assert experiment.run_script_path == script_path
    assert experiment.run_script_digest == digest_bytes(script)
    assert experiment.run_script_size == len(script)
    assert experiment.output_paths == (WorkspacePath("result.txt"),)
    assert result.outputs["revision"] != str(revision_of(_ree()))
    assert layout.manifest.is_file()


@pytest.mark.parametrize(
    "source",
    [{"source_type": "tarball"}, {"source_type": "git", "origin_url": "https://example.org/x.git"}, None],
)
def test_a_definition_patch_never_changes_the_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: dict[str, str] | None,
) -> None:
    acquired = SourceDefinition(source_type="zip")
    ree = _ree()
    definition = ree.subject.definition.model_copy(update={"source": acquired})
    ree = ree.model_copy(update={"subject": ree.subject.model_copy(update={"definition": definition})})
    _layout, store = _workbench(tmp_path, monkeypatch, ree)

    def patch(change: dict[str, object]) -> str:
        args = PatchReeDefinitionArgs(patch=change, expected_version=str(revision_of(store.read_ree())))
        return handle_patch_ree_definition(
            args, log=lambda *args: None, is_canceled=lambda: False, layout=store.layout
        ).status

    assert patch({"source": source}) == "failed"
    assert store.read_ree().subject.definition.source == acquired
    assert patch({"name": "renamed", "source": acquired.model_dump(mode="json")}) == "succeeded"


@pytest.mark.parametrize("name", ["", "   ", None])
def test_a_definition_patch_never_leaves_the_ree_without_a_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str | None,
) -> None:
    _layout, store = _workbench(tmp_path, monkeypatch)
    before = store.read_ree().subject.definition.name
    args = PatchReeDefinitionArgs(patch={"name": name}, expected_version=str(revision_of(store.read_ree())))

    result = handle_patch_ree_definition(args, log=lambda *args: None, is_canceled=lambda: False, layout=_layout)

    assert result.failure is not None
    assert (result.status, result.failure.category) == ("failed", "validation")
    assert store.read_ree().subject.definition.name == before


def test_recipe_file_write_rehydrates_definition_and_its_deletion_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _layout, store = _workbench(tmp_path, monkeypatch)
    changed = "#!/bin/sh\nprintf changed\n"

    write_result = handle_write_script(
        WriteScriptArgs(path=RESERVED_BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT, content=changed),
        log=lambda *args: None,
        is_canceled=lambda: False,
        layout=_layout,
    )
    updated = store.read_ree().subject.definition.experiment_environment

    assert write_result.status == "succeeded"
    assert updated is not None
    assert updated.build_experiment_environment_script_digest == digest_bytes(changed.encode())
    assert updated.build_experiment_environment_script_size == len(changed.encode())

    undeclared = handle_patch_ree_definition(
        PatchReeDefinitionArgs(patch={"experiment_environment": None}),
        log=lambda *args: None,
        is_canceled=lambda: False,
        layout=_layout,
    )
    assert undeclared.status == "failed"
    assert store.read_ree().subject.definition.experiment_environment == updated


def test_hardware_observation_commits_receipt_without_rewriting_declaration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _layout, store = _workbench(tmp_path, monkeypatch)
    observed = HardwareObservation(
        host=ObservedHost(hostname="node-1", kernel="6.1.0", architecture="x86_64"),
        limits=ObservedLimits(usable_cpus=2),
        probes=(Probe(name="cpu", status="unavailable", source="/proc/cpuinfo", detail="no processor"),),
    )
    monkeypatch.setattr(observe_hardware, "observe_hardware", lambda _workspace: observed)
    logged: list[str] = []

    result = observe_hardware.handle_observe_hardware(
        run_id="hardware-1", log=lambda *args: logged.append(args[-1]), is_canceled=lambda: False, layout=_layout
    )

    persisted = store.read_ree()
    receipt = persisted.subject.receipts.observe_hardware
    assert result.status == "succeeded"
    assert persisted.subject.definition.hbom is None
    assert receipt is not None
    assert receipt.observation == observed
    assert receipt.hbom_path == "artifacts/hbom.json"
    assert receipt.hbom_digest == digest_bytes(_layout.hbom.read_bytes())
    assert json.loads(_layout.hbom.read_bytes())["metadata"]["component"]["name"] == "node-1"
    assert any("cpu: unavailable" in line for line in logged)


def test_hardware_observation_checks_the_declared_requirements(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, store = _workbench(tmp_path, monkeypatch)
    needs = HardwareRequirements(architectures=("x86_64",), cpus=4)
    ree = store.read_ree()
    store.write_ree(
        ree.model_copy(
            update={
                "subject": ree.subject.model_copy(
                    update={"definition": ree.subject.definition.model_copy(update={"hardware_requirements": needs})}
                )
            }
        )
    )
    observed = HardwareObservation(
        host=ObservedHost(hostname="node-1", kernel="6.1.0", architecture="x86_64"),
        limits=ObservedLimits(usable_cpus=2),
        probes=(),
    )
    monkeypatch.setattr(observe_hardware, "observe_hardware", lambda _workspace: observed)

    result = observe_hardware.handle_observe_hardware(
        run_id="hardware-1", log=lambda *args: None, is_canceled=lambda: False, layout=layout
    )

    receipt = store.read_ree().subject.receipts.observe_hardware
    assert result.status == "succeeded"
    assert receipt is not None
    assert receipt.hardware_requirements == needs
    assert [(check.requirement, check.verdict) for check in receipt.requirement_checks] == [
        ("architecture", "met"),
        ("cpus", "unmet"),
    ]
    assert receipt.requirements_verdict == "unmet"


def test_cross_check_commits_inline_receipt_and_preserves_evaluation_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ree = _cross_check_ree()
    layout, store = _workbench(tmp_path, monkeypatch, ree)
    report_bytes = json.dumps(_REPORT).encode()
    sbom_bytes = json.dumps(_SBOM).encode()
    layout.reproducibility_report.write_bytes(report_bytes)
    layout.sbom.write_bytes(sbom_bytes)
    ree = _cross_check_ree(report_digest=digest_bytes(report_bytes), sbom_digest=digest_bytes(sbom_bytes))
    store.write_ree(with_fixed_scripts(store.layout, ree))

    result = cross_check_sbom.handle_cross_check_sbom(
        run_id="cross-check-1", log=lambda *args: None, is_canceled=lambda: False, layout=layout
    )

    receipt = store.read_ree().subject.receipts.cross_check_sbom
    assert result.status == "succeeded"
    assert receipt is not None
    assert receipt.run_id == "cross-check-1"
    assert receipt.observed_matched == 1
    assert receipt.sbom_digest == digest_bytes(sbom_bytes)
    assert receipt.report_digest == digest_bytes(report_bytes)
    assert layout.reproducibility_report.read_bytes() == report_bytes


def _cross_check_ree(
    *,
    report_digest=None,
    sbom_digest=None,
) -> Ree:
    report_digest = report_digest or digest_bytes(json.dumps(_REPORT).encode())
    sbom_digest = sbom_digest or digest_bytes(json.dumps(_SBOM).encode())
    definition = ree_definition(
        name="demo",
        source=SourceDefinition(origin_url="https://example.test/repo.tar.gz", source_type="tarball"),
        experiment_environment=ExperimentEnvironmentDefinition(
            build_experiment_environment_script_digest=digest_bytes(_BUILD),
            build_experiment_environment_script_size=len(_BUILD),
            artifact_path=ExperimentEnvironmentPath("runtime.tar"),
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
    ree = commit_receipt(
        ree,
        BuildExperimentEnvironmentReceipt(
            **_envelope("build-1"),
            snapshot_digest=_SNAPSHOT,
            build_experiment_environment_script_path=OverlayPath(RESERVED_BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT),
            build_experiment_environment_script_digest=digest_bytes(_BUILD),
            artifact_path=ExperimentEnvironmentPath("runtime.tar"),
            produced_artifact_digest=digest_bytes(_EXPERIMENT_ENVIRONMENT),
            launch_script_digest=LAUNCH,
        ),
    )
    ree = commit_receipt(
        ree,
        EvaluateReproducibilityReceipt(
            **_envelope("evaluation-1"),
            snapshot_digest=_SNAPSHOT,
            overlay_digest=digest_bytes(b"overlay"),
            strict=False,
            dependency_level=3,
            environment_level=1,
            machine_level=0,
            dependency_count=1,
            manifest_count=1,
            report_path=ArtifactPath("artifacts/reproducibility-report.json"),
            report_digest=report_digest,
            analyzer_version="1",
        ),
    )
    return commit_receipt(
        ree,
        GenerateSbomReceipt(
            **_envelope("sbom-1"),
            experiment_environment_path=ExperimentEnvironmentPath("runtime.tar"),
            experiment_environment_digest=digest_bytes(_EXPERIMENT_ENVIRONMENT),
            sbom_path=ArtifactPath("artifacts/sbom.json"),
            sbom_digest=sbom_digest,
            sbom_format="cyclonedx-json",
            tool_version="1",
        ),
    )
