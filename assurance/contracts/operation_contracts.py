from __future__ import annotations

from collections.abc import Callable

from operations import (
    acquire_source,
    activate_experiment_environment,
    build_experiment_environment,
    check_working_environment,
    cross_check_sbom,
    evaluate_reproducibility,
    freeze_working_environment,
    generate_sbom,
    initialize_ree,
    lint_scripts,
    load_ree_bundle,
    patch_ree_definition,
    remove_file,
    remove_source,
    review_acquire_source,
    review_activate_experiment_environment,
    review_build_experiment_environment,
    review_run_experiment,
    review_verify_experiment,
    run_experiment,
    seal_ree,
    sign_ree,
    sign_review,
    suggest_scripts,
    verify_experiment,
    write_script,
)

from repo2ree_protocol.command import OperationName
from repo2ree_protocol.history import CompletedOperation
from repo2ree_ree.model import Ree
from repo2ree_ree.review import ReviewRecord

OperationContract = Callable[[CompletedOperation, Ree, Ree, frozenset[str]], None]
ReviewOperationContract = Callable[
    [CompletedOperation, ReviewRecord | None, ReviewRecord | None, frozenset[str], Ree], None
]

OPERATION_CONTRACTS: dict[OperationName, OperationContract] = {
    "initialize_ree": initialize_ree.check,
    "acquire_source": acquire_source.check,
    "remove_source": remove_source.check,
    "load_ree_bundle": load_ree_bundle.check,
    "patch_ree_definition": patch_ree_definition.check,
    "write_script": write_script.check,
    "remove_file": remove_file.check,
    "suggest_scripts": suggest_scripts.check,
    "lint_scripts": lint_scripts.check,
    "evaluate_reproducibility": evaluate_reproducibility.check,
    "check_working_environment": check_working_environment.check,
    "build_experiment_environment": build_experiment_environment.check,
    "generate_sbom": generate_sbom.check,
    "cross_check_sbom": cross_check_sbom.check,
    "activate_experiment_environment": activate_experiment_environment.check,
    "run_experiment": run_experiment.check,
    "verify_experiment": verify_experiment.check,
    "freeze_working_environment": freeze_working_environment.check,
    "seal_ree": seal_ree.check,
    "sign_ree": sign_ree.check,
}

REVIEW_OPERATION_CONTRACTS: dict[OperationName, ReviewOperationContract] = {
    "review_acquire_source": review_acquire_source.check,
    "review_build_experiment_environment": review_build_experiment_environment.check,
    "review_activate_experiment_environment": review_activate_experiment_environment.check,
    "review_run_experiment": review_run_experiment.check,
    "review_verify_experiment": review_verify_experiment.check,
    "sign_review": sign_review.check,
}
