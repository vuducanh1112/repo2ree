import pytest
from ree_definitions import fixed_declarations, ree_definition

from repo2ree_core.operations.read_models.files import (
    MAX_INLINE_SBOM_BYTES,
    MAX_INLINE_TEXT_BYTES,
    classify_workspace_file_kind,
    list_ree_files,
    list_workspace_files,
    read_ree_file_bytes,
    should_inline_file_content,
)
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_ree.model import Ree, ReeSubject
from repo2ree_ree.primitives import ExperimentEnvironmentPath


def test_should_inline_file_content_default_threshold():
    assert should_inline_file_content("a.txt", 0) is True
    assert should_inline_file_content("a.txt", MAX_INLINE_TEXT_BYTES) is True
    assert should_inline_file_content("a.txt", MAX_INLINE_TEXT_BYTES + 1) is False


def test_should_inline_file_content_sbom_uses_higher_threshold():
    just_over_text = MAX_INLINE_TEXT_BYTES + 1
    just_under_sbom = MAX_INLINE_SBOM_BYTES
    assert should_inline_file_content("sbom.json", just_over_text) is False
    assert should_inline_file_content("sbom.json", just_under_sbom) is False
    assert should_inline_file_content("sbom.json", MAX_INLINE_TEXT_BYTES) is True


def test_should_inline_file_content_sbom_oversize_excluded():
    assert should_inline_file_content("nested/sbom.json", MAX_INLINE_SBOM_BYTES + 1) is False


def test_should_inline_file_content_case_insensitive_sbom_match():
    assert should_inline_file_content("path/SBOM.JSON", MAX_INLINE_SBOM_BYTES + 1) is False


def test_classify_workspace_file_kind_returns_source_for_any_path():
    assert classify_workspace_file_kind("Dockerfile") == "source"
    assert classify_workspace_file_kind("src/main.py") == "source"
    assert classify_workspace_file_kind("") == "source"


def test_read_ree_file_bytes_uses_ree_relative_paths(tmp_path):
    layout = ReeLayout.for_ree(tmp_path, "ree-1")
    layout.artifacts.mkdir(parents=True)
    layout.sbom.write_bytes(b"sbom")

    assert read_ree_file_bytes(layout, "artifacts/sbom.json") == b"sbom"


def test_read_ree_file_bytes_rejects_escape(tmp_path):
    layout = ReeLayout.for_ree(tmp_path, "ree-1")
    layout.root.mkdir(parents=True)

    with pytest.raises(ValueError, match="Invalid REE file path"):
        read_ree_file_bytes(layout, "../outside")


def _laid_out_ree(tmp_path):
    layout = ReeLayout.for_ree(tmp_path, "ree-1")
    store = ReeDirectory(layout)
    store.ensure_dirs()
    environment = fixed_declarations()["experiment_environment"].model_copy(
        update={"artifact_path": ExperimentEnvironmentPath("runtime.tar")}
    )
    store.write_ree(Ree(subject=ReeSubject(definition=ree_definition(experiment_environment=environment))))
    store.upstream.write_text("main.py", "upstream\n")
    store.upstream.write_text("build.sh", "upstream build\n")
    store.overlay.write_text("build.sh", "overlay build\n")
    layout.kept_environment("runtime.tar").parent.mkdir(parents=True)
    layout.kept_environment("runtime.tar").write_bytes(b"environment")
    return layout


def test_the_workspace_view_is_the_overlay_laid_over_the_source_with_the_kept_environment(tmp_path):
    layout = _laid_out_ree(tmp_path)

    listed = {entry.path: (entry.kind, entry.content) for entry in list_workspace_files(layout)}

    assert listed == {
        "build.sh": ("generated", "overlay build\n"),
        "main.py": ("source", "upstream\n"),
        "runtime.tar": ("source", "environment"),
    }
    assert read_ree_file_bytes(layout, "workspace/build.sh") == b"overlay build\n"
    assert read_ree_file_bytes(layout, "workspace/runtime.tar") == b"environment"


def test_the_workspace_view_never_reads_a_workspace_left_on_disk(tmp_path):
    layout = _laid_out_ree(tmp_path)
    (layout.root / "workspace").mkdir()
    (layout.root / "workspace" / "build.sh").write_text("left by run.sh\n")
    (layout.root / "workspace" / "stray.txt").write_text("left by run.sh\n")

    assert "stray.txt" not in {entry.path for entry in list_workspace_files(layout)}
    assert read_ree_file_bytes(layout, "workspace/build.sh") == b"overlay build\n"
    with pytest.raises(FileNotFoundError):
        read_ree_file_bytes(layout, "workspace/stray.txt")


def test_a_kept_attempt_workspace_is_none_of_the_ree_s_files(tmp_path):
    layout = _laid_out_ree(tmp_path)
    for runs in (layout.runs, layout.review("one").runs):
        (runs / "run-1.workspace").mkdir(parents=True)
        (runs / "run-1.workspace" / "main.py").write_text("laid out\n")

    assert not any(".workspace/" in entry.path for entry in list_ree_files(layout))
