from __future__ import annotations

from repo2ree_ree.model import Ree
from repo2ree_ree.receipt import (
    ActivateExperimentEnvironmentReceipt,
    BuildExperimentEnvironmentReceipt,
    EvaluateReproducibilityReceipt,
    RunExperimentReceipt,
    VerifyExperimentReceipt,
)

MadeFromTheSource = (
    EvaluateReproducibilityReceipt
    | BuildExperimentEnvironmentReceipt
    | ActivateExperimentEnvironmentReceipt
    | RunExperimentReceipt
    | VerifyExperimentReceipt
)


def the_source_is_declared_exactly_when_acquired(ree: Ree) -> bool:
    receipt, source = ree.subject.receipts.acquire_source, ree.subject.definition.source
    if receipt is None:
        return source is None
    return source is not None and (receipt.origin_url, receipt.source_type, receipt.requested_ref) == (
        source.origin_url,
        source.source_type,
        source.requested_ref,
    )


def a_receipt_made_from_the_source_records_the_acquired_snapshot(ree: Ree, receipt: MadeFromTheSource) -> bool:
    acquired = ree.subject.receipts.acquire_source
    return acquired is not None and receipt.snapshot_digest == acquired.snapshot_digest


def experiment_receipts_are_for_declared_experiments(ree: Ree) -> bool:
    receipts, declared = ree.subject.receipts, {experiment.name for experiment in ree.subject.definition.experiments}
    return receipts.experiments.keys() | receipts.verifications.keys() <= declared


def a_run_rests_on_an_activation(ree: Ree) -> bool:
    if not ree.subject.receipts.experiments:
        return True
    return ree.subject.receipts.activate_experiment_environment is not None


def a_verification_rests_on_a_run(ree: Ree, name: str) -> bool:
    return name in ree.subject.receipts.experiments


def a_draft_lists_no_contents(ree: Ree) -> bool:
    if ree.seal is not None:
        return True
    return len(ree.subject.contents.entries) == 0


def check_ree(ree: Ree) -> None:
    assert the_source_is_declared_exactly_when_acquired(ree)
    receipts = ree.subject.receipts
    made_from_the_source: tuple[MadeFromTheSource | None, ...] = (
        receipts.evaluate_reproducibility,
        receipts.build_experiment_environment,
        receipts.activate_experiment_environment,
        *receipts.experiments.values(),
        *receipts.verifications.values(),
    )
    for receipt in made_from_the_source:
        if receipt is not None:
            assert a_receipt_made_from_the_source_records_the_acquired_snapshot(ree, receipt)
    assert experiment_receipts_are_for_declared_experiments(ree)
    assert a_run_rests_on_an_activation(ree)
    for name in receipts.verifications:
        assert a_verification_rests_on_a_run(ree, name)
    assert a_draft_lists_no_contents(ree)
