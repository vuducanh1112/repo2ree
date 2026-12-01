from __future__ import annotations

from pathlib import Path

from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.layout import RUNS_DIRNAME, WORKSPACE_DIRNAME, ReeLayout
from repo2ree_core.workspace.attempt import WORKSPACE_SUFFIX
from repo2ree_protocol.files import ReeFile, WorkspaceFile, WorkspaceFileKind
from repo2ree_ree.paths import resolve_within

MAX_INLINE_TEXT_BYTES = 1024 * 1024
MAX_INLINE_SBOM_BYTES = 8 * 1024 * 1024

_REE_SUBTREE_TAGS: dict[str, str] = {
    "upstream": "Upstream",
    "overlay": "Overlay",
    "artifacts": "Artifact",
}


def should_inline_file_content(relative_path: str, size: int) -> bool:
    lower_path = relative_path.lower()
    if lower_path.endswith("sbom.json") and size > MAX_INLINE_SBOM_BYTES:
        return False
    return size <= MAX_INLINE_TEXT_BYTES


def classify_workspace_file_kind(relative_path: str) -> WorkspaceFileKind:
    _ = relative_path
    return "source"


def _tag(relative: str) -> str:
    if relative.endswith((".zip", ".tar.gz")):
        return "Archive"
    top, _, _ = relative.partition("/")
    return _REE_SUBTREE_TAGS.get(top, "REE")


def _read_text_if_possible(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None


def read_ree_file_bytes(layout: ReeLayout, path: str) -> bytes:
    within, _, relative = path.partition("/")
    if within == WORKSPACE_DIRNAME:
        laid_out = _laid_out(layout).get(relative)
        if laid_out is None:
            raise FileNotFoundError(path)
        return laid_out[0].read_bytes()
    target = resolve_within(layout.root, path)
    if target is None or _is_history_storage(layout, target):
        raise ValueError("Invalid REE file path")
    if not target.is_file():
        raise FileNotFoundError(path)
    return target.read_bytes()


def _is_history_storage(layout: ReeLayout, path: Path) -> bool:
    resolved = path.resolve()
    if resolved.is_relative_to(layout.git_dir.resolve()):
        return True
    if resolved.is_relative_to(layout.reviews.resolve()):
        parts = resolved.relative_to(layout.reviews.resolve()).parts
        return len(parts) >= 2 and parts[1] == ".git"
    return False


def list_workspace_files(
    layout: ReeLayout,
    *,
    include_content: bool = True,
) -> list[WorkspaceFile]:
    if not layout.root.exists():
        raise FileNotFoundError(f"REE not found at {layout.root}")
    laid_out = _laid_out(layout)
    entries: list[WorkspaceFile] = []
    for relative, (path, kind) in sorted(laid_out.items()):
        size = path.stat().st_size
        entries.append(
            WorkspaceFile(
                path=relative,
                kind=kind,
                size=size,
                content=(_read_text_if_possible(path) if should_inline_file_content(relative, size) else None)
                if include_content
                else None,
            )
        )
    return entries


def _laid_out(layout: ReeLayout) -> dict[str, tuple[Path, WorkspaceFileKind]]:
    laid_out: dict[str, tuple[Path, WorkspaceFileKind]] = {}
    for base, overlay in ((layout.upstream, False), (layout.overlay, True)):
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if path.is_file() and not _is_history_storage(layout, path):
                relative = path.relative_to(base).as_posix()
                laid_out[relative] = (path, "generated" if overlay else classify_workspace_file_kind(relative))
    directory = ReeDirectory(layout)
    if directory.manifest_exists():
        declared = directory.read_ree().subject.definition.experiment_environment.artifact_path
        kept = layout.kept_environment(str(declared)) if declared else None
        if kept is not None and kept.is_file():
            laid_out[str(declared)] = (kept, classify_workspace_file_kind(str(declared)))
    return laid_out


def list_ree_files(
    layout: ReeLayout,
    *,
    include_content: bool = True,
) -> list[ReeFile]:
    if not layout.root.exists():
        raise FileNotFoundError(f"REE not found at {layout.root}")
    entries: list[ReeFile] = []
    visible_paths: list[Path] = []
    for directory, directories, files in layout.root.walk():
        directories[:] = [
            name
            for name in directories
            if not _is_history_storage(layout, directory / name)
            and not (directory.name == RUNS_DIRNAME and name.endswith(WORKSPACE_SUFFIX))
        ]
        visible_paths.extend(directory / name for name in files)
    for path in sorted(visible_paths):
        if (
            not path.is_file()
            or _is_history_storage(layout, path)
            or path.is_relative_to(layout.upload_staging)
            or path.is_relative_to(layout.stages)
            or path.is_relative_to(layout.root / WORKSPACE_DIRNAME)
        ):
            continue
        relative = path.relative_to(layout.root).as_posix()
        size = path.stat().st_size
        entries.append(
            ReeFile(
                path=relative,
                tag=_tag(relative),
                size=size,
                content=(_read_text_if_possible(path) if should_inline_file_content(relative, size) else None)
                if include_content
                else None,
            )
        )
    return entries
