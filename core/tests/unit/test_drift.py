import json
import subprocess
import zipfile

import pytest

from repo2ree_core.bundle.download import BundleRefusedError, materialized_ree_download
from repo2ree_core.bundle.repository_restore import restore_repository
from repo2ree_core.operations import dispatch
from repo2ree_core.operations.capture import capture_command
from repo2ree_core.operations.initialize import initialize_ree
from repo2ree_core.operations.session import pick_up_authored_edits
from repo2ree_core.persistence.history import GitHistory, HistoryCaptureError, open_history
from repo2ree_core.persistence.layout import WORKSPACE_DIRNAME, ReeLayout
from repo2ree_core.persistence.operation_history import read_operation_history
from repo2ree_core.workspace.integrity import find_drift
from repo2ree_protocol.command import (
    PatchReeDefinitionArgs,
    PatchReeDefinitionCommand,
    ReviewActivateExperimentEnvironmentArgs,
    ReviewActivateExperimentEnvironmentCommand,
    WriteScriptArgs,
    WriteScriptCommand,
)
from repo2ree_protocol.execution import ExecutionContext
from repo2ree_protocol.result import ActionResult, DriftedFile
from repo2ree_protocol.tools import find_tool
from repo2ree_ree.reserved_paths import RESERVED_LAUNCH_SCRIPT


def git(layout: ReeLayout, *args: str) -> str:
    executable = find_tool("git")
    assert executable is not None
    return subprocess.check_output([executable, "--git-dir", str(layout.git_dir), *args]).decode().strip()


@pytest.fixture
def ree(tmp_path):
    layout = ReeLayout(root=tmp_path / "ree")
    initialize_ree(layout, name="before")
    return layout


def patch(layout: ReeLayout, name: str = "after"):
    return dispatch.run_command(
        PatchReeDefinitionCommand(args=PatchReeDefinitionArgs(patch={"name": name})),
        run_id="patch-run",
        log=lambda *args: None,
        layout=layout,
    )


def test_a_new_ree_has_no_drift(ree):
    assert find_drift(ree) == []
    assert patch(ree).status == "succeeded"
    assert find_drift(ree) == []


def test_a_record_changed_outside_ree_is_refused_and_never_absorbed(ree):
    head = git(ree, "rev-parse", "HEAD")
    manifest = json.loads(ree.manifest.read_text())
    manifest["subject"]["definition"]["name"] = "by hand"
    ree.manifest.write_text(json.dumps(manifest))

    result = patch(ree)

    assert result.status == "failed"
    assert result.failure.category == "precondition"
    assert result.failure.details == {"code": "drift"}
    assert "ree.json" in result.failure.message
    assert (result.history.after_snapshot_id, result.history.capture_status) == (None, "failed")
    assert result.history.record_digest is not None
    assert git(ree, "rev-parse", "HEAD") == head
    assert json.loads(ree.manifest.read_text())["subject"]["definition"]["name"] == "by hand"
    [record] = [item for item in read_operation_history(ree).operations if item.run_id == "patch-run"]
    assert record.drift_found == [DriftedFile(path="ree.json", part="records", refused="ree records it")]


def test_a_record_ree_cannot_read_any_longer_is_refused_as_drift_and_put_back_carries_on(ree):
    recorded = ree.manifest.read_bytes()
    head = git(ree, "rev-parse", "HEAD")
    ree.manifest.write_text("changed outside ree")

    assert find_drift(ree) == [DriftedFile(path="ree.json", part="records", refused="ree records it")]
    result = patch(ree)

    assert result.status == "failed"
    assert result.failure.category == "precondition"
    assert result.failure.details == {"code": "drift"}
    assert "ree.json" in result.failure.message
    assert git(ree, "rev-parse", "HEAD") == head
    ree.manifest.write_bytes(recorded)
    assert patch(ree).status == "succeeded"


def test_drift_stays_until_it_is_undone(ree):
    script = ree.overlay_file(RESERVED_LAUNCH_SCRIPT)
    original = script.read_bytes()
    ree.overlay_file("notes.txt").write_text("not a script")

    assert patch(ree).status == "failed"
    assert patch(ree).status == "failed"

    ree.overlay_file("notes.txt").unlink()
    assert script.read_bytes() == original
    assert patch(ree).status == "succeeded"


def test_the_reproducer_s_workspace_and_the_source_are_views_no_step_reads_so_editing_them_is_no_drift(ree):
    workspace = ree.root / WORKSPACE_DIRNAME
    (workspace / RESERVED_LAUNCH_SCRIPT).parent.mkdir(parents=True)
    (workspace / RESERVED_LAUNCH_SCRIPT).write_text("echo edited in the workspace\n")
    (workspace / "stray.txt").write_text("left by something")
    ree.upstream.mkdir(exist_ok=True)
    (ree.upstream / "added.txt").write_text("not acquired")

    assert find_drift(ree) == []
    assert patch(ree).status == "succeeded"


def test_a_touched_file_with_the_same_content_is_no_drift(ree):
    script = ree.overlay_file(RESERVED_LAUNCH_SCRIPT)
    script.write_bytes(script.read_bytes())

    assert find_drift(ree) == []


def test_a_script_edited_in_the_overlay_is_recorded_by_an_attempt_that_writes_it(ree):
    script = ree.overlay_file(RESERVED_LAUNCH_SCRIPT)
    edited = script.read_text() + "echo edited in the overlay\n"
    script.write_text(edited)

    invocation = ExecutionContext.new(ree_id="author").model_copy(update={"dispatch_record": "environment-1#7"})
    [recorded] = pick_up_authored_edits(ree, log=lambda *a: None, invocation=invocation)

    assert recorded.status == "succeeded"
    assert recorded.history is not None
    commit = recorded.history.after_snapshot_id
    assert commit is not None
    assert git(ree, "log", "-1", "--format=%s", commit) == "write_script"
    assert git(ree, "show", f"{commit}:overlay/{RESERVED_LAUNCH_SCRIPT}") + "\n" == edited
    [record] = [item for item in read_operation_history(ree).operations if item.run_id.startswith("edit-")]
    assert record.drift_recorded == f"overlay/{RESERVED_LAUNCH_SCRIPT}"
    assert [item.path for item in record.drift_found] == [f"overlay/{RESERVED_LAUNCH_SCRIPT}"]
    assert record.context is not None
    assert (record.context.ree_id, record.context.dispatch_record) == ("author", "environment-1#7")
    assert find_drift(ree) == []
    assert patch(ree).status == "succeeded"


def test_files_written_by_hand_are_each_recorded_in_a_commit_of_their_own(ree):
    written = {".ree/Dockerfile": "FROM scratch\n", ".ree/results.sha256": "0  results\n"}
    for path, content in written.items():
        ree.overlay_file(path).write_text(content)

    recorded = pick_up_authored_edits(ree, log=lambda *a: None)

    assert [result.status for result in recorded] == ["succeeded", "succeeded"]
    commits = [result.history.after_snapshot_id for result in recorded if result.history is not None]
    changed = [
        git(ree, "diff-tree", "--no-commit-id", "--name-only", "-r", commit).split()
        for commit in commits
        if commit is not None
    ]
    assert len(changed) == len(recorded)
    assert sorted(changed) == sorted(
        [["overlay/.ree/Dockerfile", "ree.json"], ["overlay/.ree/results.sha256", "ree.json"]]
    )
    assert {path: ree.overlay_file(path).read_text() for path in written} == written
    assert find_drift(ree) == []


def test_an_overlay_edit_beside_other_drift_is_not_recorded(ree):
    script = ree.overlay_file(RESERVED_LAUNCH_SCRIPT)
    script.write_text(script.read_text() + "echo edited\n")
    ree.manifest.write_text(ree.manifest.read_text() + " ")

    assert pick_up_authored_edits(ree, log=lambda *a: None) == []
    assert patch(ree).status == "failed"
    assert script.read_text().endswith("echo edited\n")


def test_an_attempt_rolled_back_leaves_the_scripts_as_the_ree_records_them(ree, monkeypatch):
    copy = ree.overlay_file(RESERVED_LAUNCH_SCRIPT)
    before = copy.read_text()

    def dies(*args, **kwargs):
        raise HistoryCaptureError("locked")

    monkeypatch.setattr(GitHistory, "commit_operation", dies)
    written = dispatch.run_command(
        WriteScriptCommand(args=WriteScriptArgs(path=RESERVED_LAUNCH_SCRIPT, content="echo never recorded\n")),
        log=lambda *a: None,
        layout=ree,
    )
    monkeypatch.undo()

    assert written.status == "failed"
    assert copy.read_text() == before
    assert find_drift(ree) == []


def test_a_history_reset_outside_ree_is_refused_and_kept_beside_it_until_put_back(ree):
    first = git(ree, "rev-parse", "refs/heads/ree-history")
    assert patch(ree, "second").status == "succeeded"
    left = git(ree, "rev-parse", "refs/heads/ree-history")
    git(ree, "update-ref", "refs/heads/ree-history", first)

    refused = patch(ree, "third")
    again = patch(ree, "third")

    assert refused.status == again.status == "failed"
    assert refused.failure is not None
    assert f"git update-ref refs/heads/ree-history {left}" in refused.failure.message
    assert refused.history is not None
    assert (refused.history.capture_status, refused.history.after_snapshot_id) == ("failed", None)
    assert refused.history.record_digest is not None
    assert git(ree, "rev-parse", "refs/heads/ree-history") == first
    git(ree, "update-ref", "refs/heads/ree-history", left)
    assert patch(ree, "third").status == "succeeded"


def test_a_commit_made_outside_ree_is_drift_even_when_the_files_are_as_they_were(ree):
    head = git(ree, "rev-parse", "refs/heads/ree-history")
    identity = ("-c", "user.name=someone", "-c", "user.email=someone@example.invalid")
    by_hand = git(ree, *identity, "commit-tree", f"{head}^{{tree}}", "-p", head, "-m", "by hand")
    git(ree, "update-ref", "refs/heads/ree-history", by_hand)

    assert find_drift(ree) == [
        DriftedFile(path=".git/refs/heads/ree-history", part="history", refused="ree records it")
    ]
    assert patch(ree).status == "failed"


def test_a_file_changed_in_a_review_is_drift_of_the_ree(ree):
    review = ree.review("review-1")
    review.root.mkdir(parents=True)
    initialize_ree(review, name="review")
    review.overlay_file(RESERVED_LAUNCH_SCRIPT).write_text("echo changed in the review\n")

    assert find_drift(ree) == [
        DriftedFile(path=f"reviews/review-1/overlay/{RESERVED_LAUNCH_SCRIPT}", part="overlay", refused="ree records it")
    ]
    assert patch(ree).status == "failed"


def test_an_attempt_on_a_review_names_the_head_of_the_ree_s_history_it_began_after(ree):
    assert patch(ree).status == "succeeded"
    review = ree.review("review-1")
    review.root.mkdir(parents=True)
    initialize_ree(review, name="review")
    head = git(ree, "rev-parse", "refs/heads/ree-history")
    context = ExecutionContext.new()

    result = capture_command(
        layout=ree,
        cmd=ReviewActivateExperimentEnvironmentCommand(
            args=ReviewActivateExperimentEnvironmentArgs(review_id="review-1")
        ),
        run_id="review-run",
        context=context,
        log=lambda *args: None,
        execute=lambda _layout: ActionResult(status="succeeded"),
    )

    assert result.status == "succeeded", result.failure
    [record] = [item for item in read_operation_history(review).operations if item.attempt_id == context.attempt_id]
    assert record.ree_head == head
    on_the_ree = [item for item in read_operation_history(ree).operations if item.scope == "."]
    assert on_the_ree
    assert all(item.ree_head is None for item in on_the_ree)


def committed_by_hand(layout: ReeLayout) -> str:
    head = git(layout, "rev-parse", "refs/heads/ree-history")
    identity = ("-c", "user.name=someone", "-c", "user.email=someone@example.invalid")
    by_hand = git(layout, *identity, "commit-tree", f"{head}^{{tree}}", "-p", head, "-m", "my fix")
    git(layout, "update-ref", "refs/heads/ree-history", by_hand)
    return head


def test_a_bundle_of_a_history_committed_to_with_git_is_refused_until_it_is_put_back(ree):
    assert patch(ree).status == "succeeded"
    left = committed_by_hand(ree)

    hint = f"git update-ref refs/heads/ree-history {left}"
    with pytest.raises(BundleRefusedError, match=hint), materialized_ree_download(ree):
        pass

    git(ree, "update-ref", "refs/heads/ree-history", left)
    with materialized_ree_download(ree) as archive:
        assert archive.is_file()


def test_a_bundle_of_a_file_changed_outside_ree_is_refused(ree):
    ree.manifest.write_text(ree.manifest.read_text() + " ")

    with pytest.raises(BundleRefusedError, match=r"ree\.json"), materialized_ree_download(ree):
        pass


def test_a_bundle_of_a_history_committed_to_with_git_is_refused_without_its_reflog(ree):
    assert patch(ree).status == "succeeded"
    left = committed_by_hand(ree)
    git(ree, "reflog", "expire", "--expire=now", "--all")

    hint = f"update-ref refs/heads/ree-history {left}"
    with pytest.raises(BundleRefusedError, match=hint), materialized_ree_download(ree):
        pass


def test_an_ree_no_command_worked_on_has_nothing_to_bundle(ree):
    with pytest.raises(BundleRefusedError, match="nothing to bundle yet"), materialized_ree_download(ree):
        pass


def test_ree_s_commits_name_their_parent_and_tree_and_its_moves_are_marked(ree):
    assert patch(ree).status == "succeeded"
    head = git(ree, "rev-parse", "refs/heads/ree-history")
    metadata = json.loads(git(ree, "log", "-1", "--format=%b", head))

    assert metadata["parent"] == git(ree, "rev-parse", f"{head}^")
    assert metadata["tree"] == git(ree, "rev-parse", f"{head}^{{tree}}")
    assert git(ree, "reflog", "show", "--format=%gs", "refs/heads/ree-history").splitlines()[0].startswith("repo2ree ")
    assert git(ree, "config", "gc.reflogExpire") == "never"


def test_a_record_edited_is_found_by_git(ree):
    tamper = json.loads(ree.manifest.read_text())
    tamper["subject"]["definition"]["name"] = "by hand"
    ree.manifest.write_text(json.dumps(tamper))

    result = patch(ree)

    assert result.status == "failed"
    assert result.failure.details == {"code": "drift"}
    assert "observe_existing_ree" not in git(ree, "log", "--format=%s")


def test_a_history_reset_is_found_by_the_reflog(ree):
    first = git(ree, "rev-parse", "refs/heads/ree-history")
    assert patch(ree, "second").status == "succeeded"
    left = git(ree, "rev-parse", "refs/heads/ree-history")
    git(ree, "update-ref", "refs/heads/ree-history", first)

    assert DriftedFile(path=".git/refs/heads/ree-history", part="history", refused="ree records it") in find_drift(ree)
    refused = patch(ree, "third")
    assert refused.failure is not None
    assert f"git update-ref refs/heads/ree-history {left}" in refused.failure.message


def test_a_history_reset_to_a_commit_of_ree_s_while_the_reflog_is_lost_is_found_only_by_its_files(ree):
    first = git(ree, "rev-parse", "refs/heads/ree-history")
    assert patch(ree, "second").status == "succeeded"
    git(ree, "reflog", "expire", "--expire=now", "--all")
    git(ree, "update-ref", "refs/heads/ree-history", first)

    assert find_drift(ree) == [DriftedFile(path="ree.json", part="records", refused="ree records it")]
    assert patch(ree, "third").status == "failed"
    assert git(ree, "rev-parse", "refs/heads/ree-history") == first


def test_a_commit_amended_with_git_names_another_tree_than_its_own(ree):
    assert patch(ree).status == "succeeded"
    ree.manifest.write_text(ree.manifest.read_text() + " ")
    head = git(ree, "rev-parse", "refs/heads/ree-history")
    message = git(ree, "log", "-1", "--format=%B", head)
    git(ree, "--work-tree", str(ree.root), "add", "ree.json")
    tree = git(ree, "--work-tree", str(ree.root), "write-tree")
    identity = ("-c", "user.name=someone", "-c", "user.email=someone@example.invalid")
    amended = git(ree, *identity, "commit-tree", tree, "-p", f"{head}^", "-m", message)
    git(ree, "update-ref", "refs/heads/ree-history", amended)
    git(ree, "reflog", "expire", "--expire=now", "--all")

    with open_history(ree) as history:
        assert history.unrecorded(amended) == "it names another tree than its own, as a commit amended by git does"
    assert DriftedFile(path=".git/refs/heads/ree-history", part="history", refused="ree records it") in find_drift(ree)


def test_a_commit_copied_onto_another_parent_names_another_parent_than_its_own(ree):
    assert patch(ree, "second").status == "succeeded"
    head = git(ree, "rev-parse", "refs/heads/ree-history")
    message = git(ree, "log", "-1", "--format=%B", head)
    identity = ("-c", "user.name=someone", "-c", "user.email=someone@example.invalid")
    copied = git(ree, *identity, "commit-tree", f"{head}^{{tree}}", "-p", head, "-m", message)

    with open_history(ree) as history:
        assert history.unrecorded(head) is None
        assert history.unrecorded(copied) == "it names another parent than its own, as a commit copied by git does"


def test_a_bundle_whose_history_holds_a_commit_ree_did_not_make_is_not_loaded(ree, tmp_path):
    assert patch(ree).status == "succeeded"
    with materialized_ree_download(ree) as archive, zipfile.ZipFile(archive) as zipped:
        zipped.extractall(tmp_path / "export")
    exported = ReeLayout(root=tmp_path / "export" / "ree")
    head = git(exported, "rev-parse", "refs/heads/ree-history")
    identity = ("-c", "user.name=someone", "-c", "user.email=someone@example.invalid")
    by_hand = git(exported, *identity, "commit-tree", f"{head}^{{tree}}", "-p", head, "-m", "my fix")
    git(exported, "update-ref", "refs/heads/ree-history", by_hand)
    metadata = json.loads((tmp_path / "export" / "export.json").read_text())
    metadata["scopes"][0]["head"] = by_hand
    (tmp_path / "export" / "export.json").write_text(json.dumps(metadata))
    destination = ReeLayout(root=tmp_path / "destination")
    initialize_ree(destination, name="blank")

    with pytest.raises(ValueError, match=f"holds {by_hand}, which ree did not make"):
        restore_repository(destination, tmp_path / "export")
