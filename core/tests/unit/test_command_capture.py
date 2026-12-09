import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from typing import get_args

import pytest
from recorded_ree import as_recorded

from repo2ree_core.domain.ree.transitions import revision_of
from repo2ree_core.operations import dispatch
from repo2ree_core.operations.capture import settle_interrupted
from repo2ree_core.operations.initialize import initialize_ree
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.files import write_json_atomic
from repo2ree_core.persistence.history import GitHistory, HistoryCaptureError
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_core.persistence.operation_history import read_operation_history
from repo2ree_protocol.build import current_build
from repo2ree_protocol.command import Command, PatchReeDefinitionArgs, PatchReeDefinitionCommand
from repo2ree_protocol.execution import ExecutionContext
from repo2ree_protocol.result import ActionResult
from repo2ree_protocol.tools import find_tool
from repo2ree_ree.digest import digest_bytes


def git(layout, *args):
    executable = find_tool("git")
    assert executable is not None
    return subprocess.check_output([executable, "--git-dir", str(layout.git_dir), *args]).decode().strip()


@pytest.fixture
def ree(tmp_path, monkeypatch):
    layout = ReeLayout(root=tmp_path / "ree")
    initialize_ree(layout, name="before")
    return layout


def patch(layout: ReeLayout, name="after", *, expected_version="", cancel=None):
    return dispatch.run_command(
        PatchReeDefinitionCommand(args=PatchReeDefinitionArgs(patch={"name": name}, expected_version=expected_version)),
        run_id="patch-run",
        log=lambda *args: None,
        is_canceled=cancel,
        layout=layout,
    )


def test_patch_captures_files_parent_and_run(ree):
    initial = git(ree, "rev-parse", "HEAD")
    result = patch(ree)
    assert result.status == "succeeded"
    history = result.history.model_dump()
    assert history["before_snapshot_id"] == initial
    after = history["after_snapshot_id"]
    assert git(ree, "rev-parse", f"{after}^") == initial
    assert json.loads(git(ree, "show", f"{after}:ree.json"))["subject"]["definition"]["name"] == "after"
    assert json.loads(git(ree, "show", f"{initial}:ree.json"))["subject"]["definition"]["name"] == "before"
    assert git(ree, "log", "-1", "--format=%s") == "patch_ree_definition"
    assert json.loads(git(ree, "log", "-1", "--format=%b"))["run_id"] == "patch-run"
    assert result.outputs["revision"] == str(revision_of(ReeDirectory(ree).read_ree()))
    metadata = json.loads(git(ree, "log", "-1", "--format=%b"))
    assert metadata["kind"] == "operation.completed"
    assert metadata["schema_version"] == 2
    assert metadata["build"] == current_build("repo2ree-core").model_dump()
    assert metadata["record"]["context"] == result.context.model_dump(mode="json")
    assert metadata["record"]["result"]["outputs"] == result.outputs
    assert metadata["record"]["result"]["history"] is None
    assert "after_snapshot_id" not in metadata["record"]
    assert "history" not in result.outputs
    assert not list((ree.git_dir / "repo2ree" / "operations").glob("*.json"))


def test_invocation_identity_distinguishes_repeated_run_labels_and_explicit_retries(ree):
    first, second = patch(ree), patch(ree)
    assert first.context.attempt_id != second.context.attempt_id
    assert first.context.operation_id != second.context.operation_id
    retry = ExecutionContext.new(operation_id=first.context.operation_id)
    result = dispatch.run_command(
        PatchReeDefinitionCommand(args=PatchReeDefinitionArgs(patch={"name": "after"})),
        context=retry,
        run_id="patch-run",
        log=lambda *args: None,
        layout=ree,
    )
    assert result.context == retry
    assert result.history is not None
    assert result.history.changed is False
    records = read_operation_history(ree).operations
    assert [r.sequence for r in records] == [3, 2, 1]
    assert {r.run_id for r in records} == {"patch-run"}
    assert records[0].context is not None
    assert records[-1].context is not None
    assert records[0].context.operation_id == records[-1].context.operation_id


def test_duplicate_attempt_cannot_execute_or_overwrite_its_published_outcome(ree):
    first = patch(ree)
    head = git(ree, "rev-parse", "HEAD")
    repeated = dispatch.run_command(
        PatchReeDefinitionCommand(args=PatchReeDefinitionArgs(patch={"name": "duplicate"})),
        context=first.context,
        log=lambda *args: None,
        layout=ree,
    )
    assert repeated.status == "failed"
    assert repeated.failure is not None
    assert repeated.failure.category == "conflict"
    assert git(ree, "rev-parse", "HEAD") == head
    assert ReeDirectory(ree).read_ree().subject.definition.name == "after"


def test_index_refresh_failure_does_not_reverse_published_success(ree, monkeypatch):
    real_git = GitHistory.git

    def fail_index(self, *args, **kwargs):
        if args[0] == "read-tree" and len(args) == 2 and args[1] != "--empty":
            raise HistoryCaptureError("index unavailable")
        return real_git(self, *args, **kwargs)

    monkeypatch.setattr(GitHistory, "git", fail_index)
    first = patch(ree)
    assert first.status == "succeeded"
    assert first.history.after_snapshot_id == git(ree, "rev-parse", "HEAD")
    record = read_operation_history(ree).operations[0]
    assert record.result is not None
    assert record.result.status == "succeeded"
    assert patch(ree).status == "succeeded"


def test_process_death_after_publication_is_reconciled_from_commit(ree, monkeypatch):
    publish = GitHistory.commit_operation

    def interrupted(self, **kwargs):
        publish(self, **kwargs)
        raise KeyboardInterrupt

    monkeypatch.setattr(GitHistory, "commit_operation", interrupted)
    with pytest.raises(KeyboardInterrupt):
        patch(ree)
    pending = next((ree.git_dir / "repo2ree" / "operations").glob("*.json"))
    assert json.loads(pending.read_text())["capture_status"] == "pending"
    record = read_operation_history(ree).operations[0]
    assert record.capture_status == "captured"
    assert record.result is not None
    assert record.result.status == "succeeded"
    assert record.after_snapshot_id == git(ree, "rev-parse", "HEAD")
    pending.write_text("incomplete leftover")
    assert read_operation_history(ree).operations[0] == record


def test_noop_and_conflict_each_create_operation_commits(ree):
    original = str(revision_of(ReeDirectory(ree).read_ree()))
    assert patch(ree, "before").history.changed is False
    assert git(ree, "rev-list", "--count", "HEAD") == "2"
    assert patch(ree).status == "succeeded"
    result = patch(ree, "other", expected_version=original)
    assert result.status == "failed"
    assert result.failure.category == "conflict"
    assert result.history.changed is False
    assert git(ree, "rev-list", "--count", "HEAD") == "4"


def test_cancel_before_handler_is_journaled(ree):
    assert patch(ree, cancel=lambda: True).status == "canceled"
    assert git(ree, "rev-list", "--count", "HEAD") == "2"


@pytest.mark.parametrize("after_mutation", [False, True])
def test_capture_failure_reports_whether_handler_ran(ree, monkeypatch, after_mutation):
    method = "commit_operation" if after_mutation else "drifted_paths"
    real_capture = getattr(GitHistory, method)

    def failing_capture(self, *args, **kwargs):
        if not after_mutation or kwargs["operation"] == "patch_ree_definition":
            raise HistoryCaptureError("disk full")
        return real_capture(self, *args, **kwargs)

    monkeypatch.setattr(GitHistory, method, failing_capture)
    result = patch(ree)
    assert result.status == "failed"
    assert result.failure.retryable is False
    assert result.history.capture_status == "failed"
    assert result.history.operation_status == ("succeeded" if after_mutation else "not_started")
    assert ReeDirectory(ree).read_ree().subject.definition.name == "before"
    assert git(ree, "rev-list", "--count", "HEAD") == "1"
    monkeypatch.setattr(GitHistory, method, real_capture)
    retry = patch(ree)
    assert retry.history.changed is True
    assert git(ree, "log", "-1", "--format=%s", "HEAD^") != "observe_existing_ree"


def lock_history(layout):
    lock = layout.git_dir / "refs" / "heads" / "ree-history.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("")
    return lock


def pending_record(layout, attempt_id):
    return json.loads((layout.git_dir / "repo2ree" / "operations" / f"{attempt_id}.json").read_text())


def test_a_capture_that_fails_after_the_handler_leaves_the_ree_as_it_found_it(ree, monkeypatch):
    ree.overlay_file("kept.txt").write_text("before")
    as_recorded(ree)
    patch(ree, "observed")
    head = git(ree, "rev-parse", "HEAD")

    def handler(*args, **kwargs):
        kwargs["layout"].overlay_file("kept.txt").write_text("changed")
        kwargs["layout"].overlay_file("created.txt").write_text("new")
        lock_history(ree)
        return ActionResult(status="succeeded")

    monkeypatch.setattr(dispatch, "handle_patch_ree_definition", handler)
    result = patch(ree)

    assert (result.status, result.failure.details["code"]) == ("failed", "history_capture_failed")
    assert "left as the attempt found them" in result.failure.message
    assert ree.overlay_file("kept.txt").read_text() == "before"
    assert not ree.overlay_file("created.txt").exists()
    assert git(ree, "rev-parse", "HEAD") == head
    record = pending_record(ree, result.history.attempt_id)
    assert record["phases"] == ["pending", "executing", "completed", "capture_failed"]
    written = (ree.git_dir / "repo2ree" / "operations" / f"{result.history.attempt_id}.json").read_bytes()
    assert result.history.record_digest == digest_bytes(written)


def test_a_refusal_commits_nothing_so_a_locked_history_does_not_stop_it(ree, monkeypatch):
    ree.overlay_file("external.txt").write_text("written outside any attempt")
    lock_history(ree)
    ran = []
    monkeypatch.setattr(dispatch, "handle_patch_ree_definition", lambda *args, **kwargs: ran.append(True))

    result = patch(ree)

    assert (result.status, ran) == ("failed", [])
    assert result.failure.details == {"code": "drift"}
    assert pending_record(ree, result.history.attempt_id)["phases"] == [
        "pending",
        "executing",
        "completed",
        "capture_failed",
    ]
    assert ree.overlay_file("external.txt").read_text() == "written outside any attempt"


def test_a_record_that_cannot_be_written_before_the_handler_ends_the_attempt(ree, monkeypatch):
    real_write = write_json_atomic
    writes = []

    def write_once(path, value):
        writes.append(path)
        if len(writes) == 2:
            raise OSError("no space left on device")
        real_write(path, value)

    monkeypatch.setattr("repo2ree_core.operations.capture.write_json_atomic", write_once)
    result = patch(ree)

    assert result.history.capture_status == "failed"
    assert ReeDirectory(ree).read_ree().subject.definition.name == "before"
    assert pending_record(ree, result.history.attempt_id)["phases"] == ["pending", "executing", "capture_failed"]


def test_a_staged_attempt_whose_capture_fails_needs_no_rollback(ree, monkeypatch):
    monkeypatch.setattr(GitHistory, "commit_operation", lambda self, **kwargs: (_ for _ in ()).throw(OSError("full")))
    monkeypatch.setattr(GitHistory, "restore", lambda self, snapshot: (_ for _ in ()).throw(OSError("full")))

    result = patch(ree)

    assert result.history.capture_status == "failed"
    assert "left as the attempt found them" in result.failure.message
    assert ReeDirectory(ree).read_ree().subject.definition.name == "before"


@pytest.mark.parametrize("outcome", ["failed", "exception"])
def test_partial_change_captured_with_original_outcome(ree, monkeypatch, outcome):
    def handler(*args, **kwargs):
        kwargs["layout"].overlay_file("partial.txt").write_text("partial")
        if outcome == "exception":
            raise RuntimeError("interrupted handler")
        if outcome == "failed":
            return ActionResult.failed("execution", "partial failure")
        return ActionResult(status="canceled")

    monkeypatch.setattr(dispatch, "handle_patch_ree_definition", handler)
    result = patch(ree)
    expected = "failed" if outcome == "exception" else outcome
    assert result.status == expected
    assert result.history.changed is True
    assert git(ree, "show", "HEAD:overlay/partial.txt") == "partial"
    assert json.loads(git(ree, "log", "-1", "--format=%b"))["outcome"] == expected


def test_a_canceled_attempt_is_rolled_back_before_it_is_captured(ree, monkeypatch):
    ree.overlay_file("kept.txt").write_text("before")
    ree.overlay_file("removed.txt").write_text("before")
    as_recorded(ree)

    def handler(*args, **kwargs):
        staged = kwargs["layout"]
        staged.overlay_file("kept.txt").write_text("partial")
        staged.overlay_file("removed.txt").unlink()
        staged.overlay_file("created.txt").write_text("partial")
        manifest = json.loads(staged.manifest.read_text())
        manifest["subject"]["definition"]["name"] = "partial"
        staged.manifest.write_text(json.dumps(manifest))
        return ActionResult(status="canceled")

    monkeypatch.setattr(dispatch, "handle_patch_ree_definition", handler)
    result = patch(ree)
    assert result.status == "canceled"
    assert result.history.capture_status == "captured"
    assert result.history.changed is False
    assert ree.overlay_file("kept.txt").read_text() == "before"
    assert ree.overlay_file("removed.txt").read_text() == "before"
    assert not ree.overlay_file("created.txt").exists()
    assert ReeDirectory(ree).read_ree().subject.definition.name == "before"
    assert git(ree, "diff", "--name-only", result.history.before_snapshot_id, result.history.after_snapshot_id) == ""
    assert json.loads(git(ree, "log", "-1", "--format=%b"))["outcome"] == "canceled"


def test_concurrent_patches_check_revision_under_capture_lock(ree):
    original = str(revision_of(ReeDirectory(ree).read_ree()))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda name: patch(ree, name, expected_version=original), ["one", "two"]))
    assert sorted(result.status for result in results) == ["failed", "succeeded"]
    assert git(ree, "rev-list", "--count", "HEAD") == "3"


def operation_record(layout, result):
    return next(
        record.model_dump(mode="json")
        for record in read_operation_history(layout).operations
        if record.attempt_id == result.context.attempt_id
    )


def test_noop_cancel_and_failure_each_have_command_record(ree):
    results = [patch(ree, "before"), patch(ree, cancel=lambda: True), patch(ree, expected_version="stale")]
    records = [operation_record(ree, result) for result in results]
    assert len({record["attempt_id"] for record in records}) == 3
    assert [record["operation_status"] for record in records] == ["succeeded", "canceled", "failed"]
    for record in records:
        assert record["command"]["operation"] == "patch_ree_definition"
        assert record["before_snapshot_id"] != record["after_snapshot_id"]
        assert record["changed"] is False
        assert record["capture_status"] == "captured"
    assert records[2]["command"]["args"]["expected_version"] == "stale"


def test_executor_bookkeeping_does_not_create_observation(ree):
    from repo2ree_protocol.command import LintScriptsArgs, LintScriptsCommand

    patch(ree)
    ree.run_log("patch-run").write_text('{"type":"result"}\n')
    ree.run_cancel_marker("unrelated").touch()
    ree.upload_staging_file("upload").write_bytes(b"pending")
    (ree.root / "unknown.txt").write_text("outside defined state")
    result = dispatch.run_command(
        LintScriptsCommand(args=LintScriptsArgs(targets=[])),
        run_id="lint",
        log=lambda *args: None,
        layout=ree,
    )
    assert result.history is not None
    assert result.history.changed is False
    assert git(ree, "rev-list", "--count", "HEAD") == "3"
    assert "runs/" not in git(ree, "ls-tree", "-r", "--name-only", "HEAD")


def test_declaring_writing_and_removing_capture_scripts_and_command_bytes(ree):
    from repo2ree_protocol.command import (
        PatchReeDefinitionArgs,
        PatchReeDefinitionCommand,
        WriteScriptArgs,
        WriteScriptCommand,
    )

    script = ".ree/experiments/demo.verify.sh"
    content = "#!/bin/sh\ntest -s result.txt\n"
    declared = dispatch.run_command(
        PatchReeDefinitionCommand(args=PatchReeDefinitionArgs(patch={"experiments": [{"name": "demo"}]})),
        log=lambda *args: None,
        layout=ree,
    )
    assert declared.status == "succeeded"
    assert script in git(ree, "ls-tree", "-r", "--name-only", "HEAD")
    command = WriteScriptCommand(args=WriteScriptArgs(path=script, content=content))
    result = dispatch.run_command(command, log=lambda *args: None, layout=ree)
    assert result.status == "succeeded"
    assert operation_record(ree, result)["command"] == command.model_dump(mode="json")
    assert git(ree, "show", f"HEAD:overlay/{script}") == content.strip()
    result = dispatch.run_command(
        PatchReeDefinitionCommand(args=PatchReeDefinitionArgs(patch={"experiments": []})),
        log=lambda *args: None,
        layout=ree,
    )
    assert result.status == "succeeded"
    assert script not in git(ree, "ls-tree", "-r", "--name-only", "HEAD")


@pytest.mark.parametrize(
    "path", ["data.tmp", "project/requirements-extra.txt", ".ree/experiments/undeclared.sh", ".ree/../escape.sh"]
)
def test_the_overlay_takes_only_files_under_ree_and_scripts_of_declared_experiments(ree, path):
    from repo2ree_protocol.command import WriteScriptArgs, WriteScriptCommand

    result = dispatch.run_command(
        WriteScriptCommand(args=WriteScriptArgs(path=path, content="x\n")),
        log=lambda *args: None,
        layout=ree,
    )
    assert result.status == "failed"
    assert result.failure is not None
    assert result.failure.category in ("validation", "precondition")
    assert path not in git(ree, "ls-tree", "-r", "--name-only", "HEAD")


def test_a_file_of_the_rees_own_is_written_declared_by_digest_and_removed(ree):
    from repo2ree_protocol.command import RemoveFileArgs, RemoveFileCommand, WriteScriptArgs, WriteScriptCommand

    before = ReeDirectory(ree).read_ree().subject.definition.extra_files_digest
    written = dispatch.run_command(
        WriteScriptCommand(args=WriteScriptArgs(path=".ree/Dockerfile", content="FROM scratch\n")),
        log=lambda *args: None,
        layout=ree,
    )
    assert written.status == "succeeded"
    assert "overlay/.ree/Dockerfile" in git(ree, "ls-tree", "-r", "--name-only", "HEAD")
    assert ReeDirectory(ree).read_ree().subject.definition.extra_files_digest != before

    removed = dispatch.run_command(
        RemoveFileCommand(args=RemoveFileArgs(path=".ree/Dockerfile")), log=lambda *args: None, layout=ree
    )
    assert removed.status == "succeeded"
    assert "overlay/.ree/Dockerfile" not in git(ree, "ls-tree", "-r", "--name-only", "HEAD")
    assert ReeDirectory(ree).read_ree().subject.definition.extra_files_digest == before


@pytest.mark.parametrize("path", [".ree/build_experiment_environment.sh", ".ree/launch.sh", "data.tmp"])
def test_no_script_every_ree_has_and_nothing_outside_ree_is_removed(ree, path):
    from repo2ree_protocol.command import RemoveFileArgs, RemoveFileCommand

    before = git(ree, "ls-tree", "-r", "--name-only", "HEAD")
    result = dispatch.run_command(RemoveFileCommand(args=RemoveFileArgs(path=path)), log=lambda *args: None, layout=ree)
    assert result.status == "failed"
    assert git(ree, "ls-tree", "-r", "--name-only", "HEAD") == before


def test_process_death_leaves_pending_attempt(ree, monkeypatch):
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(dispatch, "handle_patch_ree_definition", interrupted)
    with pytest.raises(KeyboardInterrupt):
        patch(ree)
    records = list((ree.git_dir / "repo2ree" / "operations").glob("*.json"))
    record = json.loads(records[0].read_text())
    assert record["capture_status"] == "pending"
    assert record["operation_status"] == "unknown"
    assert record["command"]["args"]["patch"] == {"name": "after"}


@pytest.mark.parametrize("command_cls", get_args(get_args(Command)[0]))
def test_every_command_records_inputs_and_selected_scope(ree, monkeypatch, command_cls):
    values = {
        "review_id": "review-test",
        "experiment_name": "experiment",
        "mode": "upload",
        "upload_token": "upload",
        "archive_name": "source.zip",
        "path": "file.txt",
        "content": "bytes",
        "patch": {},
        "targets": [{"kind": "launch"}],
    }
    args_cls = command_cls.model_fields["args"].annotation
    args = args_cls(**{name: values[name] for name, field in args_cls.model_fields.items() if field.is_required()})
    cmd = command_cls(args=args)
    scope = ree.review(args.review_id) if hasattr(args, "review_id") else ree
    author_head = git(ree, "rev-parse", "HEAD")

    def execute(*_args, **kwargs):
        staged = kwargs["layout"].review(args.review_id) if hasattr(args, "review_id") else kwargs["layout"]
        staged.overlay.mkdir(parents=True, exist_ok=True)
        staged.overlay_file("operation.txt").write_text(cmd.operation)
        return ActionResult(status="succeeded")

    monkeypatch.setattr(dispatch, "_dispatch", execute)
    monkeypatch.setattr(dispatch, "validate_outputs", lambda *_args: None)
    result = dispatch.run_command(cmd, log=lambda *args: None, layout=ree)
    assert result.status == "succeeded", result.failure
    assert operation_record(ree, result)["command"] == cmd.model_dump(mode="json")
    assert git(scope, "show", "HEAD:overlay/operation.txt") == cmd.operation
    if scope != ree:
        assert git(ree, "rev-parse", "HEAD") == author_head


def test_restoring_a_snapshot_brings_back_lfs_payloads_and_removes_new_recorded_files(ree):
    from repo2ree_core.persistence.history import open_history
    from repo2ree_ree.model import CapturePolicy
    from repo2ree_ree.primitives import ReePath

    experiment_environment = ree.kept_environment("runtime.tar")
    experiment_environment.parent.mkdir(parents=True, exist_ok=True)
    experiment_environment.write_bytes(b"experiment environment built before" * 100)
    directory = ReeDirectory(ree)
    current = directory.read_ree()
    subject = current.subject.model_copy(
        update={"capture": CapturePolicy(lfs_paths=(ReePath("artifacts/experiment-environment/runtime.tar"),))}
    )
    directory.write_ree(current.model_copy(update={"subject": subject}))
    with open_history(ree) as history:
        snapshot = history.capture(operation="observe_existing_ree")
        assert git(ree, "show", f"{snapshot}:artifacts/experiment-environment/runtime.tar").startswith(
            "version https://git-lfs"
        )
        experiment_environment.write_bytes(b"half an experiment environment")
        ree.overlay_file("partial.sh").write_text("partial")
        history.restore(snapshot)
    assert experiment_environment.read_bytes() == b"experiment environment built before" * 100
    assert not ree.overlay_file("partial.sh").exists()


def _die_mid_handler(ree, monkeypatch):
    ree.overlay_file("kept.txt").write_text("before")
    as_recorded(ree)

    def handler(*args, **kwargs):
        kwargs["layout"].overlay_file("kept.txt").write_text("partial")
        kwargs["layout"].overlay_file("created.txt").write_text("partial")
        raise KeyboardInterrupt

    monkeypatch.setattr(dispatch, "handle_patch_ree_definition", handler)
    with pytest.raises(KeyboardInterrupt):
        patch(ree)
    monkeypatch.undo()
    return read_operation_history(ree).operations[0].attempt_id


def test_an_attempt_whose_executor_died_is_captured_as_interrupted_with_nothing_it_changed(ree, monkeypatch):
    attempt = _die_mid_handler(ree, monkeypatch)

    result = settle_interrupted(layout=ree, attempt_id=attempt, log=lambda *args: None)

    assert result is not None
    assert result.failure is not None
    assert result.history is not None
    assert result.status == "failed"
    assert result.failure.details == {"code": "interrupted"}
    assert result.history.capture_status == "captured"
    assert result.history.operation_status == "interrupted"
    assert result.history.changed is False
    assert ree.overlay_file("kept.txt").read_text() == "before"
    assert not ree.overlay_file("created.txt").exists()
    assert json.loads(git(ree, "log", "-1", "--format=%b"))["outcome"] == "interrupted"
    assert not list((ree.git_dir / "repo2ree" / "operations").glob("*.json"))
    assert not (ree.root / ".stage").exists()
    record = read_operation_history(ree).operations[0]
    assert record.phases == ["pending", "executing", "completed", "captured"]


def test_settling_a_settled_attempt_answers_as_it_settled(ree, monkeypatch):
    attempt = _die_mid_handler(ree, monkeypatch)
    first = settle_interrupted(layout=ree, attempt_id=attempt, log=lambda *args: None)
    again = settle_interrupted(layout=ree, attempt_id=attempt, log=lambda *args: None)
    assert first is not None
    assert again is not None
    assert first.history is not None
    assert again.history is not None
    assert again.history.after_snapshot_id == first.history.after_snapshot_id
    assert again.status == "failed"


def test_an_attempt_lost_before_its_capture_fails_its_capture_and_changed_nothing(ree, monkeypatch):
    ree.overlay_file("kept.txt").write_text("before")
    as_recorded(ree)

    def handler(*args, **kwargs):
        kwargs["layout"].overlay_file("kept.txt").write_text("changed")
        return ActionResult(status="succeeded")

    def die(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(dispatch, "handle_patch_ree_definition", handler)
    monkeypatch.setattr(GitHistory, "commit_operation", die)
    with pytest.raises(KeyboardInterrupt):
        patch(ree)
    monkeypatch.undo()
    attempt = read_operation_history(ree).operations[0].attempt_id

    result = settle_interrupted(layout=ree, attempt_id=attempt, log=lambda *args: None)

    assert result is not None
    assert result.history is not None
    assert result.history.capture_status == "failed"
    assert result.history.record_digest is not None
    assert ree.overlay_file("kept.txt").read_text() == "before"
    assert read_operation_history(ree).operations[0].phases[-1] == "capture_failed"


def test_an_attempt_the_ree_does_not_hold_is_not_settled(ree):
    assert settle_interrupted(layout=ree, attempt_id="never", log=lambda *args: None) is None


def test_an_attempt_lost_before_it_was_recorded_is_recorded_as_beginning_nothing(ree):
    command = PatchReeDefinitionCommand(args=PatchReeDefinitionArgs(patch={"name": "after"}))

    result = settle_interrupted(layout=ree, attempt_id="lost", log=lambda *args: None, cmd=command, run_id="run-9")

    assert result is not None
    assert result.history is not None
    assert result.history.capture_status == "failed"
    assert result.history.record_digest is not None
    (record,) = read_operation_history(ree).operations
    assert (record.attempt_id, record.run_id, record.phases) == ("lost", "run-9", ["pending", "capture_failed"])
    assert ReeDirectory(ree).read_ree().subject.definition.name == "before"


def test_the_latest_attempt_s_workspace_is_kept_beside_the_ree_and_never_staged(ree, monkeypatch):
    from repo2ree_core.workspace.attempt import fresh

    staged_roots = []

    def execute(*_args, **kwargs):
        staged = kwargs["layout"]
        staged_roots.append(staged.root)
        assert not list(staged.runs.glob("*.workspace")), "a kept workspace is never staged"
        workspace = fresh(staged, kwargs["run_id"])
        (workspace / "left.txt").write_text(kwargs["run_id"])
        staged.overlay_file("operation.txt").write_text(kwargs["run_id"])
        return ActionResult(status="succeeded")

    monkeypatch.setattr(dispatch, "_dispatch", execute)
    monkeypatch.setattr(dispatch, "validate_outputs", lambda *_args: None)
    for run_id in ("first", "second"):
        command = PatchReeDefinitionCommand(args=PatchReeDefinitionArgs(patch={}))
        assert dispatch.run_command(command, run_id=run_id, log=lambda *args: None, layout=ree).status == "succeeded"

    assert all(root != ree.root for root in staged_roots)
    assert [path.name for path in ree.runs.glob("*.workspace")] == ["second.workspace"]
    assert (ree.runs / "second.workspace" / "left.txt").read_text() == "second"
    assert "runs/second.workspace/left.txt" not in git(ree, "ls-tree", "-r", "--name-only", "HEAD").splitlines()
