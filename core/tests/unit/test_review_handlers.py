from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from ree_definitions import LAUNCH, NO_EXTRA_FILES, NOT_OBSERVED, ree_definition, with_fixed_scripts

from repo2ree_authoring.templates import reserved_script_template
from repo2ree_core.digests import digest_output_paths, digest_tree
from repo2ree_core.domain.ree.transitions import commit_receipt, replace_definition
from repo2ree_core.evidence.review.records import new_review_record, step_state, with_step
from repo2ree_core.evidence.review.store import load_reviews, read_review_record, write_review_record
from repo2ree_core.operations.handlers.review import (
    acquire_source,
    activate_experiment_environment,
    build_experiment_environment,
    run_experiment,
    verify_experiment,
)
from repo2ree_core.operations.steps.review import (
    on_and_off,
    review_capture,
    tell_recorded_variables,
    tell_turned_off,
    undeclared_values,
    values_without_variables,
)
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.files import pack_directory_tar_gz
from repo2ree_core.persistence.layout import WORKSPACE_DIRNAME, ReeLayout, ReviewLayout
from repo2ree_core.source_repo import pack_source_history
from repo2ree_core.source_repo.swhid import directory_swhid
from repo2ree_protocol.command import (
    ReviewAcquireSourceArgs,
    ReviewActivateExperimentEnvironmentArgs,
    ReviewBuildExperimentEnvironmentArgs,
    ReviewRunExperimentArgs,
    ReviewVerifyExperimentArgs,
)
from repo2ree_ree.capture import NotCaptured, ScriptCaptures
from repo2ree_ree.digest import Digest, digest_bytes
from repo2ree_ree.hardware import HardwareObservation, HardwareRequirements, ObservedHost, ObservedLimits
from repo2ree_ree.instant import parse_utc_instant
from repo2ree_ree.model import (
    ActivateExperimentEnvironmentDefinition,
    CheckWorkingEnvironmentDefinition,
    ExperimentDefinition,
    ExperimentEnvironmentDefinition,
    LaunchDefinition,
    Ree,
    ReeReceipts,
    ReeSeal,
    ReeSubject,
    SourceDefinition,
    canonical_subject_digest,
)
from repo2ree_ree.primitives import (
    ExperimentEnvironmentPath,
    GitRevision,
    LaunchOption,
    OverlayPath,
    RunId,
    Swhid,
    VariableName,
    WorkspacePath,
)
from repo2ree_ree.receipt import (
    AcquireSourceReceipt,
    Activation,
    ExperimentRun,
    RunExperimentReceipt,
    VerifyExperimentReceipt,
)
from repo2ree_ree.reserved_paths import (
    RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT,
    RESERVED_BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT,
    RESERVED_CHECK_WORKING_ENVIRONMENT_SCRIPT,
    RESERVED_LAUNCH_SCRIPT,
    experiment_run_script_path,
    experiment_verify_script_path,
)
from repo2ree_ree.review import (
    EvidenceBasis,
    ExperimentComparison,
    ExperimentEnvironmentComparison,
    ReviewAcquireSourceReceipt,
    ReviewBuildExperimentEnvironmentReceipt,
    ReviewLaunch,
    ReviewReceipts,
    ReviewRecord,
    ReviewSubject,
    SourceComparison,
)

_NOW = parse_utc_instant("2026-08-03T00:00:00Z")
_REVIEW_ID = "review-one"
_SUBJECT = ReviewSubject(name="ree-under-review", ree_digest=digest_bytes(b"sealed"))
_EXPERIMENT_ENVIRONMENT_PATH = "runtime.tar"
_EXPERIMENT_ENVIRONMENT = b"experiment environment bytes\n"
_ACTIVATE = b'#!/bin/sh\nexec "$@"\n'


def _write_sealed(store: ReeDirectory, ree: Ree) -> None:
    store.write_ree(
        ree.model_copy(update={"seal": ReeSeal(sealed_at=_NOW, ree_digest=canonical_subject_digest(ree.subject))})
    )


def _build_recipe(experiment_environment_path: ExperimentEnvironmentPath) -> ExperimentEnvironmentDefinition:
    return ExperimentEnvironmentDefinition(
        build_experiment_environment_script_digest=digest_bytes(b"build_experiment_environment"),
        build_experiment_environment_script_size=5,
        artifact_path=experiment_environment_path,
    )


_EXPERIMENT_NAME = "demo"
_EXPERIMENT = b"#!/bin/sh\nmkdir -p outputs && printf result > outputs/result.txt\n"
_EXPERIMENT_VERIFY = b"#!/bin/sh\ngrep -q result outputs/result.txt\n"
_AUTHOR_OUTPUT = b"the author's result"


def _author_outputs(root: Path, content: bytes = _AUTHOR_OUTPUT) -> Digest:
    (root / "outputs").mkdir(parents=True, exist_ok=True)
    (root / "outputs/result.txt").write_bytes(content)
    digest = digest_output_paths(root, ["outputs/result.txt"])
    assert digest is not None
    return digest


_DIRECT = reserved_script_template(RESERVED_LAUNCH_SCRIPT).encode()


def _author_ree(launch: bytes = _DIRECT, outputs: Digest | None = None) -> Ree:
    experiment = ExperimentDefinition(
        name=_EXPERIMENT_NAME,
        run_script_path=OverlayPath(experiment_run_script_path(_EXPERIMENT_NAME)),
        run_script_digest=digest_bytes(_EXPERIMENT),
        run_script_size=len(_EXPERIMENT),
        verify_script_path=OverlayPath(experiment_verify_script_path(_EXPERIMENT_NAME)),
        verify_script_digest=digest_bytes(_EXPERIMENT_VERIFY),
        verify_script_size=len(_EXPERIMENT_VERIFY),
        output_paths=(WorkspacePath("outputs/result.txt"),),
    )
    author_experiment = RunExperimentReceipt(
        working_environment=NOT_OBSERVED,
        extra_files_digest=NO_EXTRA_FILES,
        run_id=RunId("author-experiment"),
        started_at=_NOW,
        finished_at=_NOW,
        duration_ms=0,
        recorded_at=_NOW,
        experiment_name=_EXPERIMENT_NAME,
        snapshot_digest=digest_bytes(b"snapshot"),
        launch_script_digest=LAUNCH,
        activation=Activation(
            experiment_environment=NOT_OBSERVED,
            experiment_environment_digest=digest_bytes(_EXPERIMENT_ENVIRONMENT),
            activate_experiment_environment_script_digest=digest_bytes(_ACTIVATE),
            variables=NotCaptured(reason="turned_off"),
        ),
        run=ExperimentRun(
            run_script_digest=digest_bytes(_EXPERIMENT),
            produced_output_digest=outputs,
        ),
    )
    verifications = (
        {
            _EXPERIMENT_NAME: VerifyExperimentReceipt(
                working_environment=NOT_OBSERVED,
                extra_files_digest=NO_EXTRA_FILES,
                run_id=RunId("author-verification"),
                started_at=_NOW,
                finished_at=_NOW,
                duration_ms=0,
                recorded_at=_NOW,
                experiment_name=_EXPERIMENT_NAME,
                snapshot_digest=digest_bytes(b"snapshot"),
                verify_script_digest=digest_bytes(_EXPERIMENT_VERIFY),
                verified_run_id=RunId("author-experiment"),
                verified_output_digest=outputs,
                launch_script_digest=LAUNCH,
            )
        }
        if outputs is not None
        else {}
    )
    return Ree(
        subject=ReeSubject(
            definition=ree_definition(
                experiment_environment=_build_recipe(ExperimentEnvironmentPath(_EXPERIMENT_ENVIRONMENT_PATH)),
                activate_experiment_environment=ActivateExperimentEnvironmentDefinition(
                    activate_experiment_environment_script_digest=digest_bytes(_ACTIVATE),
                    activate_experiment_environment_script_size=len(_ACTIVATE),
                ),
                experiments=(experiment,),
                launch=LaunchDefinition(launch_script_digest=digest_bytes(launch), launch_script_size=len(launch)),
            ),
            receipts=ReeReceipts(experiments={_EXPERIMENT_NAME: author_experiment}, verifications=verifications),
        )
    )


def _acquired(
    review: ReviewLayout, *, basis: EvidenceBasis = "independent", launch: ReviewLaunch | None = None
) -> ReviewRecord:
    review.upstream.mkdir(parents=True, exist_ok=True)
    (review.upstream / "source.txt").write_text("source\n")
    record = with_step(
        new_review_record(_REVIEW_ID, subject=_SUBJECT, at=parse_utc_instant("2026-08-03T00:00:00Z"), launch=launch),
        "acquire_source",
        status="completed",
        at=parse_utc_instant("2026-08-03T00:00:01Z"),
    )
    return record.model_copy(
        update={
            "source_comparison": SourceComparison(basis=basis, verdict="identical"),
            "receipts": ReviewReceipts(
                acquire_source=ReviewAcquireSourceReceipt(
                    run_id=RunId("review-source"),
                    started_at=_NOW,
                    finished_at=_NOW,
                    duration_ms=0,
                    recorded_at=_NOW,
                    status="succeeded",
                    source_type="",
                    observed_swhid=Swhid(directory_swhid(review.upstream)),
                )
            ),
        }
    )


def _workbench(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    activate: bytes = _ACTIVATE,
    launch: bytes = _DIRECT,
    reviewer_launch: ReviewLaunch | None = None,
    reviewer_copy: bytes | None = None,
    source_basis: EvidenceBasis = "independent",
) -> ReeLayout:
    layout = ReeLayout(tmp_path / "ree")
    store = ReeDirectory(layout)
    store.ensure_dirs()
    _write_sealed(store, _author_ree(launch, _author_outputs(layout.results_dir(_EXPERIMENT_NAME))))
    review = layout.review(_REVIEW_ID)
    kept = review.kept_environment(_EXPERIMENT_ENVIRONMENT_PATH)
    kept.parent.mkdir(parents=True)
    kept.write_bytes(_EXPERIMENT_ENVIRONMENT)
    files = {
        RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT: activate,
        experiment_run_script_path(_EXPERIMENT_NAME): _EXPERIMENT,
        experiment_verify_script_path(_EXPERIMENT_NAME): _EXPERIMENT_VERIFY,
    }
    files[RESERVED_LAUNCH_SCRIPT] = reviewer_copy if reviewer_copy is not None else launch
    for relative, contents in files.items():
        target = review.overlay / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(contents)

    record = _acquired(review, basis=source_basis, launch=reviewer_launch)
    record = with_step(
        record, "build_experiment_environment", status="completed", at=parse_utc_instant("2026-08-03T00:00:02Z")
    )
    record = record.model_copy(
        update={
            "experiment_environment_comparison": ExperimentEnvironmentComparison(
                basis="independent", verdict="identical"
            ),
            "receipts": record.receipts.model_copy(
                update={
                    "build_experiment_environment": ReviewBuildExperimentEnvironmentReceipt(
                        run_id=RunId("review-build"),
                        started_at=_NOW,
                        finished_at=_NOW,
                        duration_ms=0,
                        recorded_at=_NOW,
                        status="succeeded",
                        artifact_path=WorkspacePath(_EXPERIMENT_ENVIRONMENT_PATH),
                        produced_artifact_digest=digest_bytes(_EXPERIMENT_ENVIRONMENT),
                        overlay_digest=digest_tree(review.overlay),
                        working_environment=NOT_OBSERVED,
                    )
                }
            ),
        }
    )
    write_review_record(review, record)
    return layout


def _activate(layout: ReeLayout):
    return activate_experiment_environment.handle_review_activate_experiment_environment(
        ReviewActivateExperimentEnvironmentArgs(review_id=_REVIEW_ID),
        run_id="review-activation",
        log=lambda *_: None,
        is_canceled=lambda: False,
        layout=layout,
    )


def test_source_review_reads_definition_and_author_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if shutil.which("git") is None:
        pytest.skip("git is required for local review acquisition")
    origin = tmp_path / "origin"
    subprocess.run(["git", "init", "-q", str(origin)], check=True)
    (origin / "source.txt").write_text("source\n")
    git = ["git", "-C", str(origin), "-c", "user.name=Test", "-c", "user.email=test@example.test"]
    subprocess.run([*git, "add", "source.txt"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "source"], check=True)
    revision = subprocess.run(
        [*git, "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    swhid = directory_swhid(origin)

    layout = ReeLayout(tmp_path / "ree")
    store = ReeDirectory(layout)
    store.ensure_dirs()
    _write_sealed(
        store,
        with_fixed_scripts(
            layout,
            Ree(
                subject=ReeSubject(
                    definition=ree_definition(
                        source=SourceDefinition(
                            origin_url=str(origin), source_type="git", requested_ref=revision, history="full"
                        )
                    ),
                    receipts=ReeReceipts(
                        acquire_source=AcquireSourceReceipt(
                            run_id=RunId("author-source"),
                            started_at=_NOW,
                            finished_at=_NOW,
                            duration_ms=0,
                            recorded_at=_NOW,
                            origin_url=str(origin),
                            source_type="git",
                            requested_ref=revision,
                            resolved_revision=GitRevision(revision),
                            history="full",
                            history_digest=digest_bytes(b"history"),
                            observed_swhid=Swhid(swhid),
                            snapshot_digest=digest_bytes(b"snapshot"),
                        )
                    ),
                )
            ),
        ),
    )
    result = acquire_source.handle_review_acquire_source(
        ReviewAcquireSourceArgs(review_id=_REVIEW_ID, basis="independent"),
        run_id="review-source",
        log=lambda *_: None,
        is_canceled=lambda: False,
        layout=layout,
    )

    assert result.status == "succeeded"
    assert result.outputs["comparison"]["verdict"] == "identical"
    assert result.outputs["receipt"]["requested_ref"] == revision
    assert result.outputs["receipt"]["observed_revision"] == revision
    assert result.outputs["receipt"]["history"] == "full"
    assert result.outputs["comparison"]["observed_revision"] == revision
    assert (layout.review(_REVIEW_ID).upstream / "source.txt").read_text() == "source\n"
    record = read_review_record(layout.review(_REVIEW_ID))
    assert record is not None
    definition = store.read_ree().subject.definition
    assert record.subject == ReviewSubject(
        name=definition.name,
        version=definition.catalog.version,
        ree_digest=canonical_subject_digest(store.read_ree().subject),
        experiments=tuple(experiment.name for experiment in definition.experiments),
    ), "a review names the REE by what it declares and by its seal"
    assert record.machine.system
    assert record.machine.architecture


def test_a_bundled_history_of_another_commit_with_the_same_files_is_a_different_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if shutil.which("git") is None:
        pytest.skip("git is required for a source history")
    origin = tmp_path / "origin"
    subprocess.run(["git", "init", "-q", str(origin)], check=True)
    (origin / "source.txt").write_text("source\n")
    git = ["git", "-C", str(origin), "-c", "user.name=Test", "-c", "user.email=test@example.test"]
    subprocess.run([*git, "add", "source.txt"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "source"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "the same files, another commit"], check=True)
    claimed = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    subprocess.run([*git, "checkout", "-q", "--detach", "HEAD~1"], check=True)

    layout = ReeLayout(tmp_path / "ree")
    store = ReeDirectory(layout)
    store.ensure_dirs()
    files = tmp_path / "files"
    files.mkdir()
    (files / "source.txt").write_text("source\n")
    snapshot = pack_directory_tar_gz(files, layout.snapshot_archive)
    held = pack_source_history(origin, layout.source_history)
    assert held.revision != claimed
    _write_sealed(
        store,
        with_fixed_scripts(
            layout,
            Ree(
                subject=ReeSubject(
                    definition=ree_definition(
                        source=SourceDefinition(origin_url=str(origin), source_type="git", history="full")
                    ),
                    receipts=ReeReceipts(
                        acquire_source=AcquireSourceReceipt(
                            run_id=RunId("author-source"),
                            started_at=_NOW,
                            finished_at=_NOW,
                            duration_ms=0,
                            recorded_at=_NOW,
                            origin_url=str(origin),
                            source_type="git",
                            resolved_revision=GitRevision(claimed),
                            history="full",
                            history_digest=held.digest,
                            observed_swhid=Swhid(directory_swhid(files)),
                            snapshot_digest=snapshot,
                        )
                    ),
                )
            ),
        ),
    )

    result = acquire_source.handle_review_acquire_source(
        ReviewAcquireSourceArgs(review_id=_REVIEW_ID, basis="bundled"),
        run_id="review-source",
        log=lambda *_: None,
        is_canceled=lambda: False,
        layout=layout,
    )

    assert result.status == "succeeded"
    comparison = result.outputs["comparison"]
    assert comparison["expected_swhid"] == comparison["observed_swhid"]
    assert comparison["verdict"] == "different"
    assert "holds commit" in comparison["history_failure"]


def test_bundled_experiment_environment_review_records_only_the_input_it_used(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout = ReeLayout(tmp_path / "ree")
    store = ReeDirectory(layout)
    store.ensure_dirs()
    store.artifacts.write_bytes("runtime.tar", _EXPERIMENT_ENVIRONMENT)
    _write_sealed(
        store,
        with_fixed_scripts(
            layout,
            Ree(
                subject=ReeSubject(
                    definition=ree_definition(
                        experiment_environment=_build_recipe(ExperimentEnvironmentPath("artifacts/runtime.tar"))
                    )
                )
            ),
        ),
    )
    review = layout.review(_REVIEW_ID)
    write_review_record(review, _acquired(review, basis="bundled"))

    result = build_experiment_environment.handle_review_build_experiment_environment(
        ReviewBuildExperimentEnvironmentArgs(review_id=_REVIEW_ID, basis="bundled"),
        run_id="review-build",
        log=lambda *_: None,
        is_canceled=lambda: False,
        layout=layout,
    )

    assert result.status == "succeeded"
    assert result.outputs["receipt"]["build_experiment_environment_script_path"] is None
    assert result.outputs["receipt"]["build_experiment_environment_script_digest"] is None
    assert result.outputs["receipt"]["produced_artifact_digest"] == digest_bytes(_EXPERIMENT_ENVIRONMENT)
    assert result.outputs["receipt"]["overlay_digest"] == digest_tree(review.overlay)
    assert review.kept_environment("artifacts/runtime.tar").read_bytes() == _EXPERIMENT_ENVIRONMENT
    assert [path.name for path in review.runs.glob("*.workspace")] == ["review-build.workspace"]
    assert not (review.root / WORKSPACE_DIRNAME).exists()
    assert len(load_reviews(layout).reviews) == 1


def test_an_independent_review_build_keeps_what_it_built_beside_the_review(tmp_path: Path) -> None:
    build = b"#!/bin/sh\nprintf built > runtime.tar\n"
    layout = ReeLayout(tmp_path / "ree")
    store = ReeDirectory(layout)
    store.ensure_dirs()
    store.overlay.write_bytes(RESERVED_BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT, build)
    _write_sealed(
        store,
        with_fixed_scripts(
            layout,
            Ree(
                subject=ReeSubject(
                    definition=ree_definition(
                        experiment_environment=_build_recipe(ExperimentEnvironmentPath(_EXPERIMENT_ENVIRONMENT_PATH))
                    )
                )
            ),
        ),
    )
    review = layout.review(_REVIEW_ID)
    write_review_record(review, _acquired(review))

    result = build_experiment_environment.handle_review_build_experiment_environment(
        ReviewBuildExperimentEnvironmentArgs(review_id=_REVIEW_ID, basis="independent"),
        run_id="review-build",
        log=lambda *_: None,
        is_canceled=lambda: False,
        layout=layout,
    )

    assert result.status == "succeeded"
    assert result.outputs["receipt"]["build_experiment_environment_script_digest"] == digest_bytes(build)
    assert result.outputs["receipt"]["produced_artifact_digest"] == digest_bytes(b"built")
    assert review.kept_environment(_EXPERIMENT_ENVIRONMENT_PATH).read_bytes() == b"built"
    assert [path.name for path in review.runs.glob("*.workspace")] == ["review-build.workspace"]


@pytest.mark.parametrize(("check", "status"), [(b"exit 0\n", "succeeded"), (b"echo no gpu >&2; exit 3\n", "failed")])
def test_a_review_runs_the_authors_check_before_anything_else_runs_there(
    tmp_path: Path, check: bytes, status: str
) -> None:
    layout = ReeLayout(tmp_path / "ree")
    store = ReeDirectory(layout)
    store.ensure_dirs()
    store.artifacts.write_bytes("runtime.tar", _EXPERIMENT_ENVIRONMENT)
    store.overlay.write_bytes(RESERVED_CHECK_WORKING_ENVIRONMENT_SCRIPT, check)
    _write_sealed(
        store,
        with_fixed_scripts(
            layout,
            Ree(
                subject=ReeSubject(
                    definition=ree_definition(
                        experiment_environment=_build_recipe(ExperimentEnvironmentPath("artifacts/runtime.tar")),
                        check_working_environment=CheckWorkingEnvironmentDefinition(
                            check_working_environment_script_digest=digest_bytes(check),
                            check_working_environment_script_size=len(check),
                        ),
                    )
                )
            ),
        ),
    )
    review = layout.review(_REVIEW_ID)
    write_review_record(review, _acquired(review, basis="bundled"))
    lines: list[str] = []

    result = build_experiment_environment.handle_review_build_experiment_environment(
        ReviewBuildExperimentEnvironmentArgs(review_id=_REVIEW_ID, basis="bundled"),
        run_id="review-build",
        log=lambda _stream, _level, message: lines.append(message),
        is_canceled=lambda: False,
        layout=layout,
    )

    assert result.status == status
    if status == "failed":
        assert "no gpu" in lines
        assert result.failure is not None
        assert "does not pass the author's check" in result.failure.message


def test_failed_activation_is_completed_review_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout = _workbench(tmp_path, monkeypatch, activate=b"#!/bin/sh\nexit 7\n")

    result = _activate(layout)

    assert result.status == "succeeded"
    assert result.outputs["outcome"]["verdict"] == "failed"
    assert result.outputs["receipt"]["status"] == "failed"
    assert result.outputs["receipt"]["exit_code"] == 7
    record = read_review_record(layout.review(_REVIEW_ID))
    assert record is not None
    assert step_state(record, "activate_experiment_environment").status == "completed"  # type: ignore[union-attr]


def test_experiment_uses_definition_and_author_receipt_baseline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout = _workbench(tmp_path, monkeypatch)
    assert _activate(layout).outputs["outcome"]["verdict"] == "passed"

    result = run_experiment.handle_review_run_experiment(
        ReviewRunExperimentArgs(review_id=_REVIEW_ID, experiment_name=_EXPERIMENT_NAME),
        run_id="review-experiment",
        log=lambda *_: None,
        is_canceled=lambda: False,
        layout=layout,
    )

    assert result.status == "succeeded"
    assert result.outputs["comparison"]["verdict"] == "unverified"
    assert result.outputs["receipt"]["status"] == "succeeded"
    record = read_review_record(layout.review(_REVIEW_ID))
    assert record is not None
    assert [receipt.experiment_name for receipt in record.receipts.experiments] == [_EXPERIMENT_NAME]
    kept = layout.review(_REVIEW_ID).results_dir(_EXPERIMENT_NAME) / "outputs/result.txt"
    assert kept.read_bytes() == b"result", "the review keeps the outputs of its own run"


def test_a_bundled_source_in_a_rebuilt_environment_is_recorded_and_told_as_such(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout = _workbench(tmp_path, monkeypatch, source_basis="bundled")
    logged: list[tuple[str, str]] = []

    def log(_stream: str, level: str, message: str) -> None:
        logged.append((level, message))

    activation = activate_experiment_environment.handle_review_activate_experiment_environment(
        ReviewActivateExperimentEnvironmentArgs(review_id=_REVIEW_ID),
        run_id="review-activation",
        log=log,
        is_canceled=lambda: False,
        layout=layout,
    )
    experiment = run_experiment.handle_review_run_experiment(
        ReviewRunExperimentArgs(review_id=_REVIEW_ID, experiment_name=_EXPERIMENT_NAME),
        run_id="review-experiment",
        log=log,
        is_canceled=lambda: False,
        layout=layout,
    )

    for recorded in (activation.outputs["outcome"], experiment.outputs["comparison"]):
        assert (recorded["source_basis"], recorded["experiment_environment_basis"]) == ("bundled", "independent")
    warnings = [message for level, message in logged if level == "warn"]
    assert sum("the source came from the bundle, not from its origin" in message for message in warnings) == 2
    assert not any("the experiment environment is the one the REE ships" in message for message in warnings)
    assert any("(source from the bundle, environment rebuilt)" in message for _, message in logged)
    for result in (activation, experiment):
        assert result.outputs["receipt"]["activation"]["variables"]["variables"], "the review's run records what it saw"
    assert activation.outputs["outcome"]["variables"] is None, "the author's receipt recorded none"
    assert any(message == "variables: not compared, one side recorded none" for _, message in logged)


def test_an_experiment_run_through_another_activate_script_is_inconclusive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout = _workbench(tmp_path, monkeypatch, activate=b'#!/bin/sh\necho elsewhere\nexec "$@"\n')
    assert _activate(layout).outputs["outcome"]["verdict"] == "passed"

    result = run_experiment.handle_review_run_experiment(
        ReviewRunExperimentArgs(review_id=_REVIEW_ID, experiment_name=_EXPERIMENT_NAME),
        run_id="review-experiment",
        log=lambda *_: None,
        is_canceled=lambda: False,
        layout=layout,
    )

    comparison = result.outputs["comparison"]
    assert comparison["verdict"] == "inconclusive"
    assert comparison["expected_activate_experiment_environment_script_digest"] == digest_bytes(_ACTIVATE)


def _launch(options: Path) -> bytes:
    return (
        b"#!/bin/sh\nSLURM_JOB_ID=4711\nexport SLURM_JOB_ID\n"
        + f'printf "%s" "${{REE_LAUNCH_OPTIONS:-}}" > {options}\n'.encode()
        + b'exec "$@"\n'
    )


def _experiment(layout: ReeLayout) -> dict[str, Any]:
    result = run_experiment.handle_review_run_experiment(
        ReviewRunExperimentArgs(review_id=_REVIEW_ID, experiment_name=_EXPERIMENT_NAME),
        run_id="review-experiment",
        log=lambda *_: None,
        is_canceled=lambda: False,
        layout=layout,
    )
    assert result.status == "succeeded"
    return result.outputs


def test_a_review_launches_the_authors_scripts_through_the_authors_launch_with_its_own_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = tmp_path / "options.txt"
    launch = _launch(options)
    layout = _workbench(
        tmp_path,
        monkeypatch,
        launch=launch,
        reviewer_launch=ReviewLaunch(options=(LaunchOption("--partition=short"),)),
    )
    activation = _activate(layout).outputs["receipt"]
    assert activation["launch_script_digest"] == digest_bytes(launch)
    assert activation["launched"]["slurm_job_id"] == "4711"
    assert options.read_text() == "--partition=short"

    outputs = _experiment(layout)
    assert outputs["receipt"]["launched"]["slurm_job_id"] == "4711"
    assert outputs["comparison"]["expected_launch_script_digest"] == LAUNCH
    assert outputs["comparison"]["launch_script_digest"] == digest_bytes(launch)
    assert outputs["comparison"]["verdict"] == "unverified"
    verified = _verify(layout).outputs
    assert verified["receipt"]["launched"]["slurm_job_id"] == "4711"
    assert verified["receipt"]["launch_script_digest"] == digest_bytes(launch)
    assert verified["comparison"]["verdict"] == "reproduced"


def test_a_review_that_chose_native_runs_the_authors_scripts_directly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = tmp_path / "options.txt"
    layout = _workbench(tmp_path, monkeypatch, launch=_launch(options), reviewer_launch=ReviewLaunch(mode="native"))
    activation = _activate(layout).outputs["receipt"]
    assert (activation["launch_script_digest"], activation["launched"]) == (None, None)
    assert not options.exists()
    assert _experiment(layout)["comparison"]["verdict"] == "unverified"
    verified = _verify(layout).outputs["receipt"]
    assert (verified["launch_script_digest"], verified["launched"]) == (None, None)


def test_a_review_does_not_launch_through_a_copy_that_is_not_the_authors_launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launch = _launch(tmp_path / "options.txt")
    layout = _workbench(tmp_path, monkeypatch, launch=launch, reviewer_copy=launch + b"# edited\n")
    result = _activate(layout)
    assert result.status == "failed"
    assert result.failure is not None
    assert "cannot launch the author's scripts" in result.failure.message


def _verify(layout: ReeLayout, outputs: EvidenceBasis = "independent", run_id: str = "review-verification"):
    return verify_experiment.handle_review_verify_experiment(
        ReviewVerifyExperimentArgs(review_id=_REVIEW_ID, experiment_name=_EXPERIMENT_NAME, outputs=outputs),
        run_id=run_id,
        log=lambda *_: None,
        is_canceled=lambda: False,
        layout=layout,
    )


def test_a_reproduction_whose_outputs_differ_is_reproduced_once_the_authors_check_accepts_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = _workbench(tmp_path, monkeypatch)
    assert _activate(layout).outputs["outcome"]["verdict"] == "passed"
    assert _experiment(layout)["comparison"]["verdict"] == "unverified"

    result = _verify(layout)

    assert result.status == "succeeded", result.failure
    comparison = result.outputs["comparison"]
    verification = comparison["verification"]
    assert comparison["verdict"] == "reproduced"
    assert (verification["outputs_basis"], verification["verdict"], verification["exit_code"]) == (
        "independent",
        "holds",
        0,
    )
    assert verification["verified_output_digest"] == comparison["observed_output_digest"]
    record = read_review_record(layout.review(_REVIEW_ID))
    assert record is not None
    assert [receipt.experiment_name for receipt in record.receipts.verifications] == [_EXPERIMENT_NAME]
    assert step_state(record, "verifications").status == "completed"  # type: ignore[union-attr]


def test_outputs_the_authors_check_rejects_are_different(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _workbench(tmp_path, monkeypatch)
    _activate(layout)
    _experiment(layout)
    (layout.review(_REVIEW_ID).results_dir(_EXPERIMENT_NAME) / "outputs/result.txt").write_bytes(b"nothing")

    comparison = _verify(layout).outputs["comparison"]

    assert (comparison["verification"]["verdict"], comparison["verdict"]) == ("fails", "different")


def test_the_authors_shipped_outputs_are_checked_without_reproducing_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = _workbench(tmp_path, monkeypatch)

    comparison = _verify(layout, "bundled").outputs["comparison"]

    assert comparison["verification"]["outputs_basis"] == "bundled"
    assert comparison["verification"]["verdict"] == "holds"
    assert comparison["run_exit_code"] is None
    assert comparison["verdict"] == "inconclusive", "checking the author's outputs reproduces nothing"

    _activate(layout)
    rerun = _experiment(layout)["comparison"]
    assert rerun["verification"]["outputs_basis"] == "bundled", "a reproduction keeps the check of the author's"
    assert rerun["verdict"] == "unverified"
    refused = _verify(layout, "bundled")
    assert refused.failure is not None
    assert "its own outputs are the ones to check" in refused.failure.message
    assert _verify(layout).outputs["comparison"]["verdict"] == "reproduced"
    again = _experiment(layout)["comparison"]
    assert again["verification"] is None, "a new run's outputs are not the ones verified before"


def test_a_review_that_only_checks_the_authors_outputs_takes_the_authors_scripts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = _workbench(tmp_path, monkeypatch)
    review = layout.review(_REVIEW_ID)
    for relative in (experiment_verify_script_path(_EXPERIMENT_NAME), RESERVED_LAUNCH_SCRIPT):
        target = layout.overlay / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((review.overlay / relative).read_bytes())
    shutil.rmtree(review.overlay)
    write_review_record(review, _acquired(review))

    result = _verify(layout, "bundled")

    assert result.status == "succeeded", result.failure
    assert result.outputs["comparison"]["verification"]["verdict"] == "holds"


def test_a_review_verifies_its_own_outputs_only_after_reproducing_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = _workbench(tmp_path, monkeypatch)

    result = _verify(layout)

    assert result.status == "failed"
    assert result.failure is not None
    assert "has not reproduced 'demo'" in result.failure.message


def _experiment_result(layout: ReeLayout):
    return run_experiment.handle_review_run_experiment(
        ReviewRunExperimentArgs(review_id=_REVIEW_ID, experiment_name=_EXPERIMENT_NAME),
        run_id="review-experiment",
        log=lambda *_: None,
        is_canceled=lambda: False,
        layout=layout,
    )


def test_each_review_step_runs_in_a_workspace_of_its_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _workbench(tmp_path, monkeypatch, activate=b'#!/bin/sh\ntest ! -e left || exit 9\ntouch left\nexec "$@"\n')
    assert _activate(layout).outputs["outcome"]["verdict"] == "passed"
    assert [path.name for path in layout.review(_REVIEW_ID).runs.glob("*.workspace")] == ["review-activation.workspace"]

    result = _experiment_result(layout)

    assert result.status == "succeeded"
    assert result.outputs["receipt"]["run"]["exit_code"] == 0
    assert [path.name for path in layout.review(_REVIEW_ID).runs.glob("*.workspace")] == ["review-experiment.workspace"]


def test_a_review_step_refuses_an_overlay_changed_since_the_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = _workbench(tmp_path, monkeypatch)
    (layout.review(_REVIEW_ID).overlay / experiment_run_script_path(_EXPERIMENT_NAME)).write_bytes(b"exit 0\n")

    result = _activate(layout)

    assert result.status == "failed"
    assert result.failure is not None
    assert "not the one its build copied" in result.failure.message


def test_a_review_step_refuses_an_experiment_environment_not_the_one_certified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = _workbench(tmp_path, monkeypatch)
    layout.review(_REVIEW_ID).kept_environment(_EXPERIMENT_ENVIRONMENT_PATH).write_bytes(b"another\n")

    result = _activate(layout)

    assert result.status == "failed"
    assert result.failure is not None
    assert "not the one this review certified" in result.failure.message


def test_a_review_step_refuses_a_source_not_the_one_acquired(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _workbench(tmp_path, monkeypatch)
    (layout.review(_REVIEW_ID).upstream / "source.txt").write_text("edited\n")

    result = _activate(layout)

    assert result.status == "failed"
    assert result.failure is not None
    assert "not the one its acquisition observed" in result.failure.message


def test_a_review_records_names_only_unless_the_reviewer_asks_for_a_declared_value() -> None:
    author = _author_ree(_DIRECT)
    definition = author.subject.definition.model_copy(
        update={"recorded_variables": (VariableName("OMP_NUM_THREADS"), VariableName("PYTHONHASHSEED"))}
    )
    ree = author.model_copy(update={"subject": author.subject.model_copy(update={"definition": definition})})
    opened = new_review_record(_REVIEW_ID, subject=_SUBJECT, at=_NOW)
    chosen = new_review_record(
        _REVIEW_ID, subject=_SUBJECT, at=_NOW, recorded_variables=(VariableName("PYTHONHASHSEED"),)
    )
    told: list[tuple[str, str]] = []

    assert review_capture(opened, ree).recorded_variables == ()
    assert review_capture(chosen, ree).recorded_variables == ("PYTHONHASHSEED",)
    assert undeclared_values(ree, (VariableName("GITHUB_TOKEN"),)) == (
        "the author declared no GITHUB_TOKEN: a review records values only of those declared "
        "(OMP_NUM_THREADS, PYTHONHASHSEED)"
    )
    tell_recorded_variables(
        ree, (VariableName("PYTHONHASHSEED"),), log=lambda _stream, level, message: told.append((level, message))
    )
    assert told == [
        (
            "warn",
            (
                "variables: this review records your values of PYTHONHASHSEED in clear, in the review and in any "
                "bundle of it"
            ),
        ),
        (
            "info",
            (
                "variables: the author recorded the values of OMP_NUM_THREADS; this review records their names only "
                "(--record-value-of NAME records yours too, to compare it)"
            ),
        ),
        ("info", "variables: of every other variable, this review records the name only"),
    ]


def test_a_reviewer_turns_off_captures_for_the_review_alone() -> None:
    ree = _author_ree(_DIRECT)
    record = new_review_record(_REVIEW_ID, subject=_SUBJECT, at=_NOW, turned_off_captures=("workspace_writes",))
    told: list[tuple[str, str]] = []

    policy = review_capture(record, ree)
    tell_turned_off(record.turned_off_captures, log=lambda _stream, level, message: told.append((level, message)))

    assert policy.captures("variables")
    assert not policy.captures("workspace_writes")
    assert told == [("info", "this review does not capture workspace writes: its receipts say they were turned off")]


def test_a_reviewer_cannot_turn_a_capture_both_on_and_off_and_takes_what_they_turned_on() -> None:
    record = new_review_record(_REVIEW_ID, subject=_SUBJECT, at=_NOW, turned_on_captures=("file_access",))

    assert (
        on_and_off(("file_access",), ("file_access", "network")) == "a capture is turned both on and off: file_access"
    )
    assert on_and_off(("file_access",), ("network",)) is None
    assert review_capture(record, _author_ree(_DIRECT, None)).captures("file_access")
    assert not review_capture(
        new_review_record(_REVIEW_ID, subject=_SUBJECT, at=_NOW), _author_ree(_DIRECT, None)
    ).captures("file_access")


def test_a_reviewer_cannot_record_a_value_while_turning_off_variables() -> None:
    asked = (VariableName("PYTHONHASHSEED"),)

    assert values_without_variables(asked, ("variables",)) is not None
    assert values_without_variables(asked, ("workspace_writes",)) is None
    assert values_without_variables((), ("variables",)) is None


def test_a_reviewed_run_reports_how_its_machine_differs_from_the_authors_and_checks_what_the_ree_needs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout = _workbench(tmp_path, monkeypatch)
    store = ReeDirectory(layout)
    ree = store.read_ree()
    authors = HardwareObservation(
        host=ObservedHost(hostname="author-node", kernel="5.14.0", architecture="riscv64"),
        limits=ObservedLimits(usable_cpus=4096),
        probes=(),
    )
    off = NotCaptured(reason="turned_off")
    ran = ree.subject.receipts.experiments[_EXPERIMENT_NAME]
    entered = ran.activation.experiment_environment.model_copy(update={"hardware": authors})
    receipt = ran.model_copy(
        update={
            "activation": ran.activation.model_copy(update={"experiment_environment": entered}),
            "run": ran.run.model_copy(
                update={"captured": ScriptCaptures(processes=off, network=off, file_access=off, workspace_writes=off)}
            ),
        }
    )
    needs = HardwareRequirements(architectures=("riscv64",))
    _write_sealed(
        store,
        replace_definition(
            commit_receipt(ree.model_copy(update={"seal": None}), receipt),
            ree.subject.definition.model_copy(update={"hardware_requirements": needs}),
        ),
    )
    assert _activate(layout).outputs["outcome"]["verdict"] == "passed"
    logged: list[tuple[str, str]] = []

    result = run_experiment.handle_review_run_experiment(
        ReviewRunExperimentArgs(review_id=_REVIEW_ID, experiment_name=_EXPERIMENT_NAME),
        run_id="review-experiment",
        log=lambda _stream, level, message: logged.append((level, message)),
        is_canceled=lambda: False,
        layout=layout,
    )

    comparison = ExperimentComparison.model_validate(result.outputs["comparison"])
    assert comparison.hardware is not None
    assert comparison.hardware.author_host == "author-node"
    differing = {difference.aspect: difference for difference in comparison.hardware.differences}
    assert differing["architecture"].author == "riscv64"
    assert differing["usable_cpus"].author == 4096
    assert comparison.verdict == "unverified", "a different machine is reported, not judged"
    assert comparison.requirements_verdict == "unmet"
    assert [check.requirement for check in comparison.requirement_checks] == ["architecture"]
    assert any(message.startswith("hardware: ") and "architecture riscv64 →" in message for _, message in logged)
    assert ("warn", "the reviewer's machine, architecture: unmet") in [
        (level, message.split(" (")[0]) for level, message in logged
    ]
