from __future__ import annotations

from repo2ree_authoring.targets import resolve_target
from repo2ree_core.author_recipes.inference.repository_facts import resolve_logical_root
from repo2ree_core.domain.ree.audit import audit
from repo2ree_core.domain.ree.steps import ree_steps
from repo2ree_core.domain.ree.transitions import revision_of
from repo2ree_core.operations.handlers.author.file_concurrency import script_etag
from repo2ree_core.operations.read_models.files import list_ree_files, list_workspace_files
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_core.persistence.repository import load_ree
from repo2ree_core.persistence.run_lock import running_run
from repo2ree_core.workspace.integrity import find_drift
from repo2ree_protocol.catalog import ReeSteps
from repo2ree_protocol.command import ScriptTarget, ScriptTargetSelectorArg, TargetKind
from repo2ree_protocol.document import ReeStatusReport, ScriptState, WorkbenchReeDocument
from repo2ree_ree.model import Ree, ree_status


def get_ree_document(layout: ReeLayout, *, include_content: bool = True) -> WorkbenchReeDocument:
    directory = ReeDirectory(layout)
    if not directory.manifest_exists():
        raise FileNotFoundError(f"REE not found at {layout.root}")
    ree = load_ree(layout, directory)
    ree_audit = audit(ree)
    return WorkbenchReeDocument(
        ree=ree,
        status=ree_status(ree),
        audit=ree_audit,
        steps=ree_steps(ree, ree_audit),
        workspace_files=list_workspace_files(layout, include_content=include_content),
        ree_files=list_ree_files(layout, include_content=include_content),
    )


def get_ree_steps(layout: ReeLayout) -> ReeSteps:
    directory = ReeDirectory(layout)
    if not directory.manifest_exists():
        raise FileNotFoundError(f"REE not found at {layout.root}")
    ree = load_ree(layout, directory)
    return ree_steps(ree, audit(ree))


def project_root(layout: ReeLayout) -> str | None:
    if not layout.upstream.is_dir() or not any(layout.upstream.iterdir()):
        return None
    return resolve_logical_root(layout.upstream)


def get_ree_status(layout: ReeLayout) -> ReeStatusReport:
    directory = ReeDirectory(layout)
    if not directory.manifest_exists():
        raise FileNotFoundError(f"REE not found at {layout.root}")
    ree = load_ree(layout, directory)
    ree_audit = audit(ree)
    running = running_run(layout)
    return ReeStatusReport(
        name=ree.subject.definition.name,
        status=ree_status(ree),
        revision=str(revision_of(ree)),
        running=running,
        drift=None if running else find_drift(layout),
        project_root=project_root(layout),
        steps=ree_steps(ree, ree_audit),
        audit=ree_audit,
        scripts=[
            ScriptState(**target.model_dump(), etag=script_etag(directory, target.path))
            for target in _script_targets(ree)
        ],
    )


def _script_targets(ree: Ree) -> list[ScriptTarget]:
    fixed: tuple[TargetKind, ...] = (
        "check_working_environment",
        "launch",
        "build_experiment_environment",
        "activate_experiment_environment",
    )
    selectors = [ScriptTargetSelectorArg(kind=kind) for kind in fixed]
    for experiment in ree.subject.definition.experiments:
        selectors += [
            ScriptTargetSelectorArg(kind="experiment_run", experiment_name=experiment.name),
            ScriptTargetSelectorArg(kind="experiment_verify", experiment_name=experiment.name),
        ]
    return [resolve_target(selector) for selector in selectors]
