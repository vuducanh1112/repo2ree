from __future__ import annotations

from repo2ree_core.domain.ree.transitions import ReePreconditionError, replace_definition, revision_of
from repo2ree_core.failures import failed_from_exception
from repo2ree_core.operations.handlers.author.definition_authoring import rehydrate_after_file_mutation
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_core.persistence.repository import ReeRevisionConflictError, load_ree, save_ree
from repo2ree_core.processes import CancelCheck
from repo2ree_protocol.command import RemoveFileArgs
from repo2ree_protocol.frames import LogSink
from repo2ree_protocol.result import ActionResult
from repo2ree_ree.paths import validate_relative_path
from repo2ree_ree.reserved_paths import RESERVED_SCRIPT_DIR, is_extra_file


def handle_remove_file(
    args: RemoveFileArgs,
    *,
    layout: ReeLayout,
    log: LogSink,
    is_canceled: CancelCheck,
) -> ActionResult:
    try:
        validate_relative_path(args.path)
    except ValueError as exc:
        return ActionResult.failed("validation", f"invalid path: {exc}")
    store = ReeDirectory(layout)
    if not store.manifest_exists():
        return ActionResult.failed("precondition", "no REE here: run `ree initialize-ree` first")
    if not is_extra_file(args.path):
        return ActionResult.failed(
            "validation",
            f"{args.path} is not a file the REE can remove: its scripts stay, and an experiment's go only with "
            f"`--remove-experiment`; other files live under {RESERVED_SCRIPT_DIR}/",
        )
    try:
        ree = load_ree(layout, store)
        if ree.seal is not None:
            raise ReePreconditionError("a sealed REE cannot remove authored files")
    except ReePreconditionError as exc:
        return ActionResult.failed("precondition", str(exc))
    except Exception as exc:
        return failed_from_exception(exc, f"failed to load REE: {exc}")
    if is_canceled():
        return ActionResult(status="canceled")

    old = store.overlay.read_bytes(args.path) if store.overlay.is_file(args.path) else None
    log("system", "info", f"remove_file: {args.path}")
    before_revision = revision_of(ree)
    try:
        store.overlay.delete_if_exists(args.path)
        definition = rehydrate_after_file_mutation(ree.subject.definition, layout)
        save_ree(layout, store, replace_definition(ree, definition), expected_revision=before_revision)
    except ReeRevisionConflictError as exc:
        if old is not None:
            store.overlay.write_bytes(args.path, old)
        return ActionResult.failed("conflict", str(exc), retryable=True)
    except Exception as exc:
        if old is not None:
            store.overlay.write_bytes(args.path, old)
        log("system", "error", f"remove_file failed: {exc}")
        return failed_from_exception(exc, f"remove_file failed: {exc}")
    return ActionResult(status="succeeded", exit_code=0)
