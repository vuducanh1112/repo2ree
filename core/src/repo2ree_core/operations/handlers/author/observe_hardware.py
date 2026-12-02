from __future__ import annotations

from repo2ree_core.analysis.hbom.cyclonedx import hbom_document
from repo2ree_core.analysis.hbom.generate_hbom import observe_hardware
from repo2ree_core.analysis.hbom.requirements import check_requirements, describe_check
from repo2ree_core.digests import digest_file
from repo2ree_core.domain.ree.envelope import receipt_envelope
from repo2ree_core.domain.ree.transitions import ReePreconditionError, commit_receipt, revision_of
from repo2ree_core.execution.process import CancelCheck
from repo2ree_core.failures import failed_from_exception
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.files import publish_atomic, staging_path
from repo2ree_core.persistence.layout import HBOM_ARTIFACT_PATH, ReeLayout
from repo2ree_core.persistence.repository import ReeRevisionConflictError, load_ree, save_ree
from repo2ree_core.time_utils import OperationTimer
from repo2ree_protocol.frames import LogSink
from repo2ree_protocol.outputs import ObserveHardwareOutputs
from repo2ree_protocol.result import ActionResult
from repo2ree_ree.primitives import ArtifactPath
from repo2ree_ree.receipt import ObserveHardwareReceipt, requirements_verdict


def handle_observe_hardware(
    *,
    layout: ReeLayout,
    run_id: str,
    log: LogSink,
    is_canceled: CancelCheck,
) -> ActionResult:
    store = ReeDirectory(layout)
    if not store.manifest_exists():
        return ActionResult.failed("precondition", "no REE here: run `ree initialize-ree` first")
    try:
        ree = load_ree(layout, store)
        if ree.seal is not None:
            raise ReePreconditionError("a sealed REE cannot observe hardware")
    except ReePreconditionError as exc:
        return ActionResult.failed("precondition", str(exc))
    except Exception as exc:
        return failed_from_exception(exc, f"failed to load REE: {exc}")

    before_revision = revision_of(ree)
    timer = OperationTimer.start()
    log("system", "info", "profiling hardware")
    try:
        observation = observe_hardware(layout.root)
    except Exception as exc:
        log("system", "error", f"hardware profiling failed: {exc}")
        return failed_from_exception(exc, f"hardware profiling failed: {exc}")
    if is_canceled():
        log("system", "warn", "observe_hardware canceled after profiling")
        return ActionResult(status="canceled")
    for probe in observation.probes:
        if probe.status != "observed":
            log(
                "system",
                "warn",
                f"{probe.name}: {probe.status} ({probe.source}){': ' + probe.detail if probe.detail else ''}",
            )

    requirements = ree.subject.definition.hardware_requirements
    checks = check_requirements(requirements, observation) if requirements is not None else ()
    for check in checks:
        log(
            "system",
            "info" if check.verdict == "met" else "warn",
            f"{check.requirement}: {check.verdict} ({describe_check(check)})",
        )

    timing = timer.finish()
    staged = staging_path(layout.hbom)
    try:
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_bytes(hbom_document(observation, observed_at=timing.finished_at))
        hbom_digest = digest_file(staged)
        publish_atomic(staged, layout.hbom)
    except Exception as exc:
        staged.unlink(missing_ok=True)
        return failed_from_exception(exc, f"failed to write the HBOM: {exc}")

    receipt = ObserveHardwareReceipt(
        **receipt_envelope(run_id, timing),
        observation=observation,
        hbom_path=ArtifactPath(HBOM_ARTIFACT_PATH),
        hbom_digest=hbom_digest,
        hardware_requirements=requirements,
        requirement_checks=checks,
        requirements_verdict=requirements_verdict(checks),
    )
    try:
        save_ree(layout, store, commit_receipt(ree, receipt), expected_revision=before_revision)
    except ReeRevisionConflictError as exc:
        return ActionResult.failed("conflict", str(exc), retryable=True)
    except Exception as exc:
        return failed_from_exception(exc, f"failed to commit hardware observation: {exc}")

    log("system", "info", "observe_hardware succeeded")
    outputs = ObserveHardwareOutputs(hbom_relative_path=HBOM_ARTIFACT_PATH, receipt=receipt)
    return ActionResult(status="succeeded", exit_code=0, outputs=outputs.model_dump(mode="json"))
