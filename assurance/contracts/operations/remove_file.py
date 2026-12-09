from __future__ import annotations

from operations.write_script import changes_only_the_scripts_declaration, declared_scripts

from repo2ree_protocol.command import RemoveFileArgs, RemoveFileCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_ree.layout import OVERLAY, REE_MANIFEST
from repo2ree_ree.model import Ree
from repo2ree_ree.reserved_paths import is_extra_file


def a_removal_is_refused_unless_a_draft_holds_the_extra_file(
    before: Ree, args: RemoveFileArgs, attempt: CompletedOperation
) -> bool:
    if before.seal is None and is_extra_file(args.path):
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition", "conflict")


def a_failed_removal_changes_nothing(changed: frozenset[str]) -> bool:
    return not changed


def changes_no_file_but_ree_json_and_the_removed_one(args: RemoveFileArgs, changed: frozenset[str]) -> bool:
    return changed <= {REE_MANIFEST, f"{OVERLAY}/{args.path}"}


def leaves_every_script_declared_as_it_was(before: Ree, after: Ree) -> bool:
    return declared_scripts(after) == declared_scripts(before)


def check(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    args = RemoveFileCommand.model_validate(attempt.command).args
    if attempt.result.status != "succeeded":
        assert a_removal_is_refused_unless_a_draft_holds_the_extra_file(before, args, attempt)
        assert a_failed_removal_changes_nothing(changed)
        return
    assert a_removal_is_refused_unless_a_draft_holds_the_extra_file(before, args, attempt)
    assert changes_no_file_but_ree_json_and_the_removed_one(args, changed)
    assert leaves_every_script_declared_as_it_was(before, after)
    assert changes_only_the_scripts_declaration(before, after)
