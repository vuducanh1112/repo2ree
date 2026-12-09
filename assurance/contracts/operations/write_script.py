from __future__ import annotations

from repo2ree_protocol.command import WriteScriptArgs, WriteScriptCommand
from repo2ree_protocol.history import CompletedOperation
from repo2ree_ree.digest import Digest, digest_bytes
from repo2ree_ree.layout import OVERLAY, REE_MANIFEST
from repo2ree_ree.model import Ree
from repo2ree_ree.reserved_paths import is_extra_file, is_overlay_path


def declared_scripts(ree: Ree) -> dict[str, tuple[Digest, int]]:
    definition = ree.subject.definition
    environment, activation = definition.experiment_environment, definition.activate_experiment_environment
    check, launch = definition.check_working_environment, definition.launch
    return {
        environment.build_experiment_environment_script_path: (
            environment.build_experiment_environment_script_digest,
            environment.build_experiment_environment_script_size,
        ),
        activation.activate_experiment_environment_script_path: (
            activation.activate_experiment_environment_script_digest,
            activation.activate_experiment_environment_script_size,
        ),
        check.check_working_environment_script_path: (
            check.check_working_environment_script_digest,
            check.check_working_environment_script_size,
        ),
        launch.launch_script_path: (launch.launch_script_digest, launch.launch_script_size),
        **{e.run_script_path: (e.run_script_digest, e.run_script_size) for e in definition.experiments},
        **{e.verify_script_path: (e.verify_script_digest, e.verify_script_size) for e in definition.experiments},
    }


def a_write_is_refused_unless_a_draft_declares_the_script(
    before: Ree, args: WriteScriptArgs, attempt: CompletedOperation
) -> bool:
    unmet = (
        before.seal is not None
        or not is_overlay_path(args.path)
        or (not is_extra_file(args.path) and args.path not in declared_scripts(before))
    )
    if not unmet:
        return True
    failure = attempt.result.failure
    return failure is not None and failure.category in ("validation", "precondition", "conflict")


def a_failed_write_changes_nothing(changed: frozenset[str]) -> bool:
    return not changed


def changes_no_file_but_ree_json_and_the_script(args: WriteScriptArgs, changed: frozenset[str]) -> bool:
    return changed <= {REE_MANIFEST, f"{OVERLAY}/{args.path}"}


def declares_the_script_as_written(before: Ree, after: Ree, args: WriteScriptArgs) -> bool:
    if is_extra_file(args.path):
        return declared_scripts(after) == declared_scripts(before)
    content = args.content.encode("utf-8")
    written = {**declared_scripts(before), args.path: (digest_bytes(content), len(content))}
    return declared_scripts(after) == written


def an_edited_script_leaves_the_extra_files_as_they_were(before: Ree, after: Ree, args: WriteScriptArgs) -> bool:
    if is_extra_file(args.path):
        return True
    return after.subject.definition.extra_files_digest == before.subject.definition.extra_files_digest


def changes_only_the_scripts_declaration(before: Ree, after: Ree) -> bool:
    scripts = {
        "experiment_environment",
        "activate_experiment_environment",
        "check_working_environment",
        "launch",
        "extra_files_digest",
    }
    return (
        after.subject.definition.model_dump(exclude={*scripts, "experiments"})
        == before.subject.definition.model_dump(exclude={*scripts, "experiments"})
        and after.subject.definition.experiment_environment.artifact_path
        == before.subject.definition.experiment_environment.artifact_path
        and [(e.name, e.output_paths) for e in after.subject.definition.experiments]
        == [(e.name, e.output_paths) for e in before.subject.definition.experiments]
        and after.subject.model_dump(exclude={"definition"}) == before.subject.model_dump(exclude={"definition"})
    )


def check(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    args = WriteScriptCommand.model_validate(attempt.command).args
    if attempt.result.status != "succeeded":
        assert a_write_is_refused_unless_a_draft_declares_the_script(before, args, attempt)
        assert a_failed_write_changes_nothing(changed)
        return
    assert changes_no_file_but_ree_json_and_the_script(args, changed)
    assert declares_the_script_as_written(before, after, args)
    assert an_edited_script_leaves_the_extra_files_as_they_were(before, after, args)
    assert changes_only_the_scripts_declaration(before, after)
