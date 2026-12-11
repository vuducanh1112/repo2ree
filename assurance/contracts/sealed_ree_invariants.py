from __future__ import annotations

from repo2ree_ree.digest import Digest
from repo2ree_ree.model import Ree, canonical_subject_digest
from repo2ree_ree.receipt import (
    ActivateExperimentEnvironmentReceipt,
    BuildExperimentEnvironmentReceipt,
    CheckWorkingEnvironmentReceipt,
    RunExperimentReceipt,
    VerifyExperimentReceipt,
)

RanUnderTheLaunch = (
    CheckWorkingEnvironmentReceipt
    | BuildExperimentEnvironmentReceipt
    | ActivateExperimentEnvironmentReceipt
    | RunExperimentReceipt
    | VerifyExperimentReceipt
)
RanTheActivation = ActivateExperimentEnvironmentReceipt | RunExperimentReceipt


def a_sealed_ree_lists_its_contents(ree: Ree) -> bool:
    return len(ree.subject.contents.entries) > 0


def the_seal_is_the_digest_of_the_subject_it_seals(ree: Ree) -> bool:
    return ree.seal is not None and ree.seal.ree_digest == canonical_subject_digest(ree.subject)


def no_receipt_is_about_an_undeclared_source(ree: Ree) -> bool:
    if ree.subject.definition.source is not None:
        return True
    receipts = ree.subject.receipts
    return (receipts.evaluate_reproducibility, receipts.cross_check_sbom) == (None, None)


def no_receipt_is_about_an_undeclared_environment(ree: Ree) -> bool:
    if ree.subject.definition.experiment_environment.artifact_path is not None:
        return True
    receipts = ree.subject.receipts
    return (receipts.build_experiment_environment, receipts.generate_sbom, receipts.cross_check_sbom) == (
        None,
        None,
        None,
    )


def the_step_ran_under_the_declared_launch_script(ree: Ree, receipt: RanUnderTheLaunch) -> bool:
    return receipt.launch_script_digest == ree.subject.definition.launch.launch_script_digest


def the_working_environment_was_checked_with_the_declared_script(ree: Ree) -> bool:
    declared, receipt = ree.subject.definition.check_working_environment, ree.subject.receipts.check_working_environment
    if receipt is None:
        return True
    return receipt.check_working_environment_script_digest == declared.check_working_environment_script_digest


def the_declared_environment_was_built_with_the_declared_script(ree: Ree) -> bool:
    declared, receipt = ree.subject.definition.experiment_environment, ree.subject.receipts.build_experiment_environment
    if receipt is None:
        return True
    return (
        receipt.artifact_path == declared.artifact_path
        and receipt.build_experiment_environment_script_digest == declared.build_experiment_environment_script_digest
    )


def the_step_ran_the_declared_activate_script(ree: Ree, receipt: RanTheActivation) -> bool:
    declared = ree.subject.definition.activate_experiment_environment
    return (
        receipt.activation.activate_experiment_environment_script_digest
        == declared.activate_experiment_environment_script_digest
    )


def the_experiment_ran_its_declared_run_script(ree: Ree, receipt: RunExperimentReceipt) -> bool:
    declared = next((e for e in ree.subject.definition.experiments if e.name == receipt.experiment_name), None)
    return declared is not None and receipt.run.run_script_digest == declared.run_script_digest


def the_verification_ran_its_declared_verify_script(ree: Ree, receipt: VerifyExperimentReceipt) -> bool:
    declared = next((e for e in ree.subject.definition.experiments if e.name == receipt.experiment_name), None)
    return declared is not None and receipt.verify_script_digest == declared.verify_script_digest


def the_step_used_the_environment_built(ree: Ree, used: Digest | None) -> bool:
    build = ree.subject.receipts.build_experiment_environment
    if build is None:
        return True
    return used == build.produced_artifact_digest


def the_experiment_ran_under_the_tested_activation(ree: Ree, run: RunExperimentReceipt) -> bool:
    activation = ree.subject.receipts.activate_experiment_environment
    if activation is None:
        return True
    return (
        run.activation.activate_experiment_environment_script_digest,
        run.activation.experiment_environment_digest,
    ) == (
        activation.activation.activate_experiment_environment_script_digest,
        activation.activation.experiment_environment_digest,
    )


def the_verification_checked_its_runs_outputs(ree: Ree, receipt: VerifyExperimentReceipt) -> bool:
    run = ree.subject.receipts.experiments.get(receipt.experiment_name)
    return run is not None and receipt.verified_output_digest == run.run.produced_output_digest


def the_cross_check_checked_the_current_sbom_and_report(ree: Ree) -> bool:
    receipts = ree.subject.receipts
    cross_check, sbom, evaluation = receipts.cross_check_sbom, receipts.generate_sbom, receipts.evaluate_reproducibility
    if cross_check is None:
        return True
    return (
        sbom is not None
        and evaluation is not None
        and cross_check.sbom_digest == sbom.sbom_digest
        and cross_check.report_digest == evaluation.report_digest
    )


def check_sealed_ree(ree: Ree) -> None:
    receipts = ree.subject.receipts
    assert a_sealed_ree_lists_its_contents(ree)
    assert the_seal_is_the_digest_of_the_subject_it_seals(ree)
    assert no_receipt_is_about_an_undeclared_source(ree)
    assert no_receipt_is_about_an_undeclared_environment(ree)
    assert the_working_environment_was_checked_with_the_declared_script(ree)
    assert the_declared_environment_was_built_with_the_declared_script(ree)
    assert the_cross_check_checked_the_current_sbom_and_report(ree)
    ran_under_the_launch: tuple[RanUnderTheLaunch | None, ...] = (
        receipts.check_working_environment,
        receipts.build_experiment_environment,
        receipts.activate_experiment_environment,
        *receipts.experiments.values(),
        *receipts.verifications.values(),
    )
    for launched in ran_under_the_launch:
        if launched is not None:
            assert the_step_ran_under_the_declared_launch_script(ree, launched)
    ran_the_activation: tuple[RanTheActivation | None, ...] = (
        receipts.activate_experiment_environment,
        *receipts.experiments.values(),
    )
    for activated in ran_the_activation:
        if activated is not None:
            assert the_step_ran_the_declared_activate_script(ree, activated)
    if receipts.generate_sbom is not None:
        assert the_step_used_the_environment_built(ree, receipts.generate_sbom.experiment_environment_digest)
    activations = (receipts.activate_experiment_environment, *receipts.experiments.values())
    for activated in activations:
        if activated is not None:
            assert the_step_used_the_environment_built(ree, activated.activation.experiment_environment_digest)
    for run in receipts.experiments.values():
        assert the_experiment_ran_its_declared_run_script(ree, run)
        assert the_experiment_ran_under_the_tested_activation(ree, run)
    for verification in receipts.verifications.values():
        assert the_verification_ran_its_declared_verify_script(ree, verification)
        assert the_verification_checked_its_runs_outputs(ree, verification)
