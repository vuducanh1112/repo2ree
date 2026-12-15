from __future__ import annotations

import gzip
import hashlib
import json
import tarfile
from pathlib import Path

import pytest

from repo2ree_core.bundle.seal import seal_ree
from repo2ree_core.domain.ree.audit import audit
from repo2ree_core.domain.ree.transitions import commit_receipt, revision_of
from repo2ree_core.freezing.packer import freeze
from repo2ree_core.operations.handlers.author import freeze_working_environment as handler
from repo2ree_core.operations.initialize import initialize_ree
from repo2ree_core.operations.steps.working_environment import kept_captures
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_core.persistence.repository import load_ree, save_ree
from repo2ree_protocol.command import FreezeWorkingEnvironmentArgs
from repo2ree_protocol.outputs import FreezeWorkingEnvironmentOutputs
from repo2ree_ree.capture import NotCaptured, RunCaptures
from repo2ree_ree.environment import EnvironmentObservation
from repo2ree_ree.frozen import FrozenFile, RootManifest
from repo2ree_ree.primitives import RunId, parse_utc_instant
from repo2ree_ree.receipt import CheckWorkingEnvironmentReceipt
from repo2ree_ree.tracing import AccessedFile, ExecutedProgram, FileAccess, FileAccessListing

OFF = NotCaptured(reason="turned_off")
_NOW = parse_utc_instant("2026-12-14T00:00:00Z")


def _read(*paths: str | Path) -> FileAccessListing:
    files = sorted(str(path) for path in paths)
    return FileAccessListing(accesses=tuple(AccessedFile(file=file, access="read", times=1) for file in files))


def _machine(tmp_path: Path) -> Path:
    machine = tmp_path / "machine"
    (machine / "usr" / "lib" / "tool").mkdir(parents=True)
    (machine / "usr" / "lib" / "tool" / "core.txt").write_text("core\n")
    (machine / "usr" / "lib" / "tool" / "extra.txt").write_text("extra\n")
    (machine / "lib").symlink_to("usr/lib")
    (machine / "secret").write_text("token\n")
    (machine / "secret").chmod(0o600)
    cached = machine / "usr" / "lib" / "py" / "__pycache__"
    cached.mkdir(parents=True)
    (cached / "mod.cpython-313.pyc").write_bytes(b"\x00")
    (machine / "usr" / "lib" / "py" / "mod.py").write_text("x = 1\n")
    return machine


def _sbom(tmp_path: Path, machine: Path) -> Path:
    core, extra = machine / "usr/lib/tool/core.txt", machine / "usr/lib/tool/extra.txt"
    files = [
        {"path": str(core), "digest": {"algorithm": "md5", "value": hashlib.md5(b"core\n").hexdigest()}},  # noqa: S324
        {"path": str(extra), "digest": {"algorithm": "md5", "value": hashlib.md5(b"other\n").hexdigest()}},  # noqa: S324
    ]
    sbom = tmp_path / "sbom.json"
    sbom.write_text(json.dumps({"artifacts": [{"name": "tool", "version": "1.0", "metadata": {"files": files}}]}))
    return sbom


def _frozen(manifest: RootManifest, path: Path) -> FrozenFile:
    return next(frozen for frozen in manifest.files if frozen.path == str(path))


def test_a_freeze_takes_what_the_steps_read_with_the_way_to_it_and_what_completes_it(tmp_path: Path) -> None:
    machine = _machine(tmp_path)
    ree_root = tmp_path / "ree"
    (ree_root / "workspace").mkdir(parents=True)
    (ree_root / "workspace" / "data").write_text("data\n")
    listing = _read(
        machine / "lib" / "tool" / "core.txt",
        machine / "secret",
        machine / "gone",
        machine / "usr" / "lib" / "py" / "__pycache__" / "mod.cpython-313.pyc",
        ree_root / "workspace" / "data",
        "/proc/self/status",
        "relative.txt",
    )
    archive = tmp_path / "out" / "root.tar.gz"

    frozen = freeze([listing], [_sbom(tmp_path, machine)], ree_root=ree_root, archive=archive)

    manifest = frozen.manifest
    assert _frozen(manifest, machine / "lib").target == "usr/lib"
    assert _frozen(manifest, machine / "lib").reasons == ("on_the_way",)
    core = _frozen(manifest, machine / "usr/lib/tool/core.txt")
    assert core.reasons == ("accessed", "package")
    assert core.package is not None
    assert core.package.check == "matches"
    extra = _frozen(manifest, machine / "usr/lib/tool/extra.txt")
    assert extra.reasons == ("package",)
    assert extra.package is not None
    assert extra.package.check == "differs"
    assert _frozen(manifest, machine / "usr/lib/py/mod.py").reasons == ("bytecode_source",)
    assert _frozen(manifest, machine / "usr/lib/tool").kind == "directory"
    left = {one.path: one.reason for one in manifest.left_out}
    assert left == {
        str(machine / "secret"): "private",
        str(machine / "gone"): "gone",
        str(ree_root / "workspace" / "data"): "the_ree",
        "/proc/self/status": "pseudo_filesystem",
        "relative.txt": "relative",
    }
    assert {one.reason: one.paths for one in frozen.left_out} == {
        "gone": 1,
        "private": 1,
        "pseudo_filesystem": 1,
        "relative": 1,
        "the_ree": 1,
    }
    with gzip.open(archive) as unzipped, tarfile.open(fileobj=unzipped) as tar:
        names = set(tar.getnames())
    assert names == {frozen.path.lstrip("/") for frozen in manifest.files}


def test_a_freeze_takes_every_program_the_steps_ran(tmp_path: Path) -> None:
    machine = _machine(tmp_path)
    program = machine / "usr" / "lib" / "tool" / "core.txt"
    listing = FileAccessListing(accesses=(), programs=(ExecutedProgram(program=str(program), runs=2),))

    frozen = freeze([listing], [], ree_root=tmp_path / "ree", archive=tmp_path / "root.tar.gz")

    assert _frozen(frozen.manifest, program).reasons == ("executed",)


def _checked(layout: ReeLayout, listing: FileAccessListing, run_id: str) -> CheckWorkingEnvironmentReceipt:
    accessed = FileAccess(accesses_total=len(listing.accesses), written=0, read=len(listing.accesses))
    captured = kept_captures(
        RunCaptures(processes=OFF, network=OFF, file_access=accessed, variables=OFF, workspace_writes=OFF),
        listing,
        layout,
    )
    ree = load_ree(layout)
    unobserved = NotCaptured(reason="turned_off")
    return CheckWorkingEnvironmentReceipt(
        run_id=RunId(run_id),
        started_at=_NOW,
        finished_at=_NOW,
        duration_ms=0,
        recorded_at=_NOW,
        check_working_environment_script_digest=(
            ree.subject.definition.check_working_environment.check_working_environment_script_digest
        ),
        working_environment=EnvironmentObservation(hardware=unobserved, kernel=unobserved, software=unobserved),
        launch_script_digest=ree.subject.definition.launch.launch_script_digest,
        captured=captured,
    )


def _with(layout: ReeLayout, receipt: CheckWorkingEnvironmentReceipt) -> None:
    store = ReeDirectory(layout)
    ree = load_ree(layout, store)
    save_ree(layout, store, commit_receipt(ree, receipt), expected_revision=revision_of(ree))


def _freeze(
    layout: ReeLayout, *, again: bool = False
) -> tuple[str, str | None, FreezeWorkingEnvironmentOutputs | None]:
    result = handler.handle_freeze_working_environment(
        FreezeWorkingEnvironmentArgs(again=again),
        layout=layout,
        run_id="freeze-1",
        log=lambda *_: None,
        is_canceled=lambda: False,
    )
    outputs = FreezeWorkingEnvironmentOutputs.model_validate(result.outputs) if result.outputs else None
    return result.status, result.failure.category if result.failure else None, outputs


def test_a_freeze_is_refused_while_no_step_kept_a_list(tmp_path: Path) -> None:
    layout = ReeLayout(root=tmp_path / "ree")
    initialize_ree(layout, name="demo")

    assert _freeze(layout)[:2] == ("failed", "precondition")
    assert audit(load_ree(layout)).freeze_working_environment.evidence == "not_applicable"


def test_a_freeze_is_refused_for_steps_that_ran_on_another_machine(tmp_path: Path) -> None:
    layout = ReeLayout(root=tmp_path / "ree")
    initialize_ree(layout, name="demo")
    _with(layout, _checked(layout, _read(_machine(tmp_path) / "usr/lib/tool/core.txt"), "check-1"))

    assert _freeze(layout)[:2] == ("failed", "precondition")


def test_a_freeze_stands_until_a_step_it_froze_runs_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(handler, "observed_here", lambda _observed: True)
    layout = ReeLayout(root=tmp_path / "ree")
    initialize_ree(layout, name="demo")
    machine = _machine(tmp_path)
    _with(layout, _checked(layout, _read(machine / "usr/lib/tool/core.txt"), "check-1"))

    status, _, outputs = _freeze(layout)

    assert status == "succeeded"
    assert outputs is not None
    receipt = outputs.receipt
    assert [(step.step, step.run_id) for step in receipt.froze] == [("check_working_environment", "check-1")]
    assert layout.root_archive.is_file()
    assert RootManifest.model_validate_json(layout.root_manifest.read_bytes()).files
    ree = load_ree(layout)
    assert ree.subject.receipts.freeze_working_environment == receipt
    assert audit(ree).freeze_working_environment.evidence == "current"
    assert _freeze(layout)[2] == outputs

    _with(layout, _checked(layout, _read(machine / "usr/lib/tool/extra.txt"), "check-2"))

    standing = audit(load_ree(layout)).freeze_working_environment
    assert standing.evidence == "stale"
    assert standing.reasons == ("the check working environment ran again since the freeze",)


@pytest.mark.parametrize("included", [True, False])
def test_a_seal_carries_the_frozen_root_only_when_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, included: bool
) -> None:
    monkeypatch.setattr(handler, "observed_here", lambda _observed: True)
    layout = ReeLayout(root=tmp_path / "ree")
    initialize_ree(layout, name="demo")
    _with(layout, _checked(layout, _read(_machine(tmp_path) / "usr/lib/tool/core.txt"), "check-1"))
    assert _freeze(layout)[0] == "succeeded"

    seal_ree(
        layout,
        source_included=False,
        experiment_environment_included=False,
        results_included=False,
        working_environment_included=included,
        sealed_at=_NOW,
    )

    ree = load_ree(layout)
    paths = {str(entry.path) for entry in ree.subject.contents.entries}
    assert ("artifacts/working-environment/root.tar.gz" in paths) == included
    assert "artifacts/working-environment/root-manifest.json" in paths
    assert audit(ree).freeze_working_environment.payload == ("present" if included else "omitted")
