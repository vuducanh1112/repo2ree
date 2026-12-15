from __future__ import annotations

import hashlib
import json
import platform
import stat
import subprocess
import tarfile
from pathlib import Path

import pytest

from repo2ree_core.bundle.seal import seal_ree
from repo2ree_core.domain.ree.audit import audit
from repo2ree_core.domain.ree.transitions import ReePreconditionError, commit_receipt, revision_of
from repo2ree_core.execution.launch import launched_command, read_launched
from repo2ree_core.freezing import boot
from repo2ree_core.freezing.boot import frozen_launch, write_initrd
from repo2ree_core.freezing.kernels import BootKernel, CurlArchive
from repo2ree_core.freezing.materialize import materialize
from repo2ree_core.freezing.packer import Frozen, freeze
from repo2ree_core.operations.handlers.author import freeze_working_environment as handler
from repo2ree_core.operations.initialize import initialize_ree
from repo2ree_core.operations.steps.working_environment import kept_captures
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_core.persistence.repository import load_ree, save_ree
from repo2ree_protocol.command import FreezeWorkingEnvironmentArgs
from repo2ree_protocol.outputs import FreezeWorkingEnvironmentOutputs
from repo2ree_protocol.tools import tool_env_var
from repo2ree_ree.capture import NotCaptured, RunCaptures
from repo2ree_ree.environment import EnvironmentObservation
from repo2ree_ree.frozen import FrozenFile, KernelPackage, PublishedKernel, RootManifest, UnpublishedKernel
from repo2ree_ree.primitives import Digest, RunId, parse_utc_instant
from repo2ree_ree.receipt import CheckWorkingEnvironmentReceipt, FreezeWorkingEnvironmentReceipt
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


class NoArchive:
    def get(self, url: str) -> bytes | None:
        raise AssertionError(url)

    def download(self, url: str, target: Path) -> bool:
        raise AssertionError(url)


def _freeze_now(
    tmp_path: Path, listings: list[FileAccessListing] | None, sboms: list[Path], ree_root: Path, archive: Path
) -> Frozen:
    return freeze(
        listings,
        sboms,
        ree_root=ree_root,
        archive=archive,
        fetch=NoArchive(),
        scratch=tmp_path / "scratch",
        architecture="amd64",
    )


def _frozen(manifest: RootManifest, path: Path) -> FrozenFile:
    return next(frozen for frozen in manifest.files if frozen.path == str(path))


def test_a_freeze_takes_what_the_steps_read_with_the_way_to_it(tmp_path: Path) -> None:
    machine = _machine(tmp_path)
    ree_root = tmp_path / "ree"
    (ree_root / "workspace").mkdir(parents=True)
    (ree_root / "workspace" / "data").write_text("data\n")
    listing = _read(
        machine / "lib" / "tool" / ".." / "tool" / "core.txt",
        machine / "usr" / "lib" / "tool" / "extra.txt",
        machine / "secret",
        machine / "gone",
        machine / "usr" / "lib" / "py" / "__pycache__" / "mod.cpython-313.pyc",
        ree_root / "workspace" / "data",
        "/proc/self/status",
        "relative.txt",
    )
    archive = tmp_path / "out" / "root.tar"

    frozen = _freeze_now(tmp_path, [listing], [_sbom(tmp_path, machine)], ree_root, archive)

    manifest = frozen.manifest
    assert _frozen(manifest, machine / "lib").target == "usr/lib"
    assert _frozen(manifest, machine / "lib").reasons == ("on_the_way",)
    core = _frozen(manifest, machine / "usr/lib/tool/core.txt")
    assert core.reasons == ("accessed",)
    assert core.package is not None
    assert core.package.check == "matches"
    extra = _frozen(manifest, machine / "usr/lib/tool/extra.txt")
    assert extra.reasons == ("accessed",)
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
    assert core.mode == 0o644
    assert not manifest.sources
    with tarfile.open(archive) as tar:
        names = set(tar.getnames())
    assert names == {f"copied/{frozen.path.lstrip('/')}" for frozen in manifest.files if frozen.kind == "file"}


def test_a_freeze_takes_every_program_the_steps_ran(tmp_path: Path) -> None:
    machine = _machine(tmp_path)
    program = machine / "usr" / "lib" / "tool" / "core.txt"
    listing = FileAccessListing(accesses=(), programs=(ExecutedProgram(program=str(program), runs=2),))

    frozen = _freeze_now(tmp_path, [listing], [], tmp_path / "ree", tmp_path / "root.tar")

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


def test_a_freeze_is_refused_while_no_step_ran(tmp_path: Path) -> None:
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
    assert ("artifacts/working-environment/root.tar" in paths) == included
    assert "artifacts/working-environment/root-manifest.json" in paths
    assert audit(ree).freeze_working_environment.payload == ("present" if included else "omitted")


def _cpio(data: bytes) -> dict[str, tuple[int, bytes]]:
    entries: dict[str, tuple[int, bytes]] = {}
    offset = 0
    while True:
        header = data[offset : offset + 110]
        assert header[:6] == b"070701"
        fields = [int(header[6 + 8 * index : 14 + 8 * index], 16) for index in range(13)]
        mode, size, name_size = fields[1], fields[6], fields[11]
        start = offset + 110
        name = data[start : start + name_size - 1].decode()
        body = start + name_size + (-(start + name_size) % 4)
        if name == "TRAILER!!!":
            return entries
        entries[name] = (mode, data[body : body + size])
        offset = body + size + (-(body + size) % 4)


def _frozen_ree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[ReeLayout, Path]:
    monkeypatch.setattr(handler, "observed_here", lambda _observed: True)
    layout = ReeLayout(root=tmp_path / "ree")
    initialize_ree(layout, name="demo")
    machine = _machine(tmp_path)
    _with(layout, _checked(layout, _read(machine / "lib/tool/core.txt"), "check-1"))
    assert _freeze(layout)[0] == "succeeded"
    return layout, machine


def test_a_frozen_root_boots_as_a_cpio_after_the_boot_fragment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout, machine = _frozen_ree(tmp_path, monkeypatch)
    fragment = tmp_path / "boot.cpio"
    fragment.write_bytes(b"fragment-")
    initrd = tmp_path / "initrd.cpio"

    manifest = RootManifest.model_validate_json(layout.root_manifest.read_bytes())
    materialized = materialize(manifest, layout.root_archive, NoArchive(), tmp_path / "work")
    write_initrd((fragment,), materialized, initrd, is_canceled=lambda: False)

    data = initrd.read_bytes()
    assert data.startswith(b"fragment-\0\0\0")
    entries = _cpio(data[12:])
    root = str(machine).lstrip("/")
    mode, content = entries[f"{root}/usr/lib/tool/core.txt"]
    assert stat.S_ISREG(mode)
    assert content == b"core\n"
    mode, target = entries[f"{root}/lib"]
    assert stat.S_ISLNK(mode)
    assert target == b"usr/lib"
    assert stat.S_ISDIR(entries[f"{root}/usr/lib/tool"][0])
    assert len(data) % 512 == 0


_GUEST = """#!/bin/sh
for word; do case "$word" in console=*) append=$word;; esac; done
run=${append##*run=}
xargs -0 -x -s 1048576 sh -c 'env -i "$@" sh "$0/cmd.sh"; echo $? > "$0/exit"' "$run" \\
  < "$run/env" > "$run/stdout" 2> "$run/stderr"
"""


def _boot_pieces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pieces = tmp_path / "pieces"
    pieces.mkdir()
    qemu = pieces / "qemu-system"
    qemu.write_text(_GUEST)
    qemu.chmod(0o755)
    (pieces / "kernel").write_bytes(b"kernel")
    (pieces / "modules.cpio").write_bytes(b"modules")
    (pieces / "boot.cpio").write_bytes(b"boot")
    monkeypatch.setenv(tool_env_var("qemu-system"), str(qemu))
    monkeypatch.setenv(tool_env_var("frozen-boot"), str(pieces / "boot.cpio"))
    booted = BootKernel(image=pieces / "kernel", modules=pieces / "modules.cpio")
    monkeypatch.setattr(boot, "boot_kernel", lambda _kernel, _directory, _archive: booted)


_KERNEL = PublishedKernel(
    release="7.0.0-48-generic",
    version="Linux version 7.0.0-48-generic #48-Ubuntu SMP",
    distribution="ubuntu",
    architecture="amd64",
    packages=(
        KernelPackage(
            name="linux-image-unsigned-7.0.0-48-generic",
            version="7.0.0-48.48",
            url="https://launchpad.net/linux-image.deb",
            sha256=Digest(f"sha256:{'ab' * 32}"),
            size=1,
        ),
    ),
)


def _published(layout: ReeLayout) -> FreezeWorkingEnvironmentReceipt:
    receipt = load_ree(layout).subject.receipts.freeze_working_environment
    assert receipt is not None
    assert isinstance(receipt.kernel, UnpublishedKernel)
    assert receipt.kernel.reason == "not_observed"
    return receipt.model_copy(update={"kernel": _KERNEL})


def test_a_frozen_launch_runs_the_command_in_the_booted_machine_and_returns_its_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout, _ = _frozen_ree(tmp_path, monkeypatch)
    _boot_pieces(tmp_path, monkeypatch)
    receipt = _published(layout)
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    launch = frozen_launch(receipt, layout.root_manifest, layout.root_archive, tmp_path / "runs", archive=CurlArchive())
    command, record = launched_command(workspace, launch, ["sh", "-c", "echo out; echo err >&2; exit 3"])
    ran = subprocess.run(command, cwd=workspace, capture_output=True, check=False)

    assert (ran.returncode, ran.stdout, ran.stderr) == (3, b"out\n", b"err\n")
    assert read_launched(record) is not None
    assert launch.kind == "frozen"
    [initrd] = (tmp_path / "runs").glob("frozen-*.cpio")
    assert initrd.read_bytes().startswith(b"bootmodules\x00070701")
    assert not [path for path in workspace.iterdir() if path.name.startswith(".workspace-launched-frozen-")]


def test_a_frozen_launch_is_refused_on_another_architecture_without_a_published_kernel_or_the_boot_pieces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout, _ = _frozen_ree(tmp_path, monkeypatch)
    receipt = _published(layout)
    other = "aarch64" if platform.machine() == "x86_64" else "x86_64"
    for name in ("qemu-system", "frozen-boot"):
        monkeypatch.delenv(tool_env_var(name), raising=False)
    runs, archive = tmp_path / "runs", CurlArchive()

    held = (layout.root_manifest, layout.root_archive, runs)
    with pytest.raises(ReePreconditionError, match="frozen on"):
        frozen_launch(receipt.model_copy(update={"arch": other}), *held, archive=archive)
    unpublished = UnpublishedKernel(release="6.12.104", reason="unknown_distribution")
    with pytest.raises(ReePreconditionError, match="no published kernel"):
        frozen_launch(receipt.model_copy(update={"kernel": unpublished}), *held, archive=archive)
    with pytest.raises(ReePreconditionError, match="no qemu-system"):
        frozen_launch(receipt, *held, archive=archive)
