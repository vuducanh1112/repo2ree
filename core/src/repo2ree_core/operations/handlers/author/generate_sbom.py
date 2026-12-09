from __future__ import annotations

from repo2ree_core.analysis.sbom.scan import (
    SBOM_FORMAT,
    is_scannable,
    scan_experiment_environment_archive,
)
from repo2ree_core.digests import digest_file
from repo2ree_core.domain.ree.audit import audit
from repo2ree_core.domain.ree.envelope import receipt_envelope
from repo2ree_core.domain.ree.transitions import ReePreconditionError, commit_receipt, revision_of
from repo2ree_core.failures import failed_from_exception
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.files import publish_atomic, staging_path
from repo2ree_core.persistence.layout import SBOM_ARTIFACT_PATH, ReeLayout
from repo2ree_core.persistence.repository import ReeRevisionConflictError, load_ree, save_ree
from repo2ree_core.processes import CancelCheck
from repo2ree_core.time_utils import OperationTimer, format_duration_ms
from repo2ree_core.workspace.attempt import environment_file
from repo2ree_protocol.command import GenerateSbomArgs
from repo2ree_protocol.frames import LogSink
from repo2ree_protocol.outputs import GenerateSbomOutputs
from repo2ree_protocol.result import ActionResult
from repo2ree_ree.model import Ree
from repo2ree_ree.primitives import ArtifactPath, ExperimentEnvironmentPath
from repo2ree_ree.receipt import GenerateSbomReceipt


def _current_receipt(layout: ReeLayout, ree: Ree) -> GenerateSbomReceipt | None:
    receipt = ree.subject.receipts.generate_sbom
    if receipt is None or audit(ree).generate_sbom.evidence != "current" or not layout.sbom.is_file():
        return None
    return receipt if digest_file(layout.sbom) == receipt.sbom_digest else None


def handle_generate_sbom(
    args: GenerateSbomArgs = GenerateSbomArgs(),  # noqa: B008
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
        current = None if args.again else _current_receipt(layout, ree)
        if current is not None:
            log("system", "info", "the SBOM is current: nothing to do (--again scans anyway)")
            return ActionResult(
                status="succeeded",
                exit_code=0,
                outputs=GenerateSbomOutputs(
                    sbom_relative_path=SBOM_ARTIFACT_PATH,
                    experiment_environment_relative_path=str(
                        ree.subject.definition.experiment_environment.artifact_path or ""
                    ),
                    format=SBOM_FORMAT,
                    receipt=current,
                ).model_dump(mode="json", exclude_none=True),
            )
        experiment_environment_path = _check_preconditions(ree, layout)
    except ReePreconditionError as exc:
        log("system", "error", f"cannot generate SBOM: {exc}")
        return ActionResult.failed("precondition", f"cannot generate SBOM: {exc}")
    except ValueError as exc:
        log("system", "error", f"invalid SBOM request: {exc}")
        return ActionResult.failed("validation", f"invalid SBOM request: {exc}")
    except Exception as exc:
        return failed_from_exception(exc, f"failed to load SBOM inputs: {exc}")

    before_revision = revision_of(ree)
    experiment_environment_abs = environment_file(layout, str(experiment_environment_path))
    experiment_environment_digest = digest_file(experiment_environment_abs)
    timer = OperationTimer.start()
    output_path = layout.sbom
    staged = staging_path(output_path)
    log("system", "info", f"Experiment environment input: {experiment_environment_path}")

    try:
        scan = scan_experiment_environment_archive(experiment_environment_abs, staged, log=log, is_canceled=is_canceled)
    except FileNotFoundError as exc:
        staged.unlink(missing_ok=True)
        message = (
            f"the SBOM scanner {exc.filename} is not on this machine: install syft "
            "(https://github.com/anchore/syft); without an SBOM a review can't compare the experiment environments"
        )
        log("system", "error", message)
        return ActionResult.failed("unavailable", message)
    except Exception as exc:
        staged.unlink(missing_ok=True)
        log("system", "error", f"SBOM scanner failed: {exc}")
        return failed_from_exception(exc, f"SBOM scanner failed: {exc}")
    if scan.canceled:
        staged.unlink(missing_ok=True)
        log("system", "warn", "generate_sbom canceled")
        return ActionResult(status="canceled")
    if scan.returncode != 0:
        staged.unlink(missing_ok=True)
        log("system", "error", f"syft failed (exit {scan.returncode})")
        return ActionResult.failed(
            "execution",
            f"syft failed (exit {scan.returncode})",
            exit_code=scan.returncode or 1,
        )
    if not staged.is_file():
        return ActionResult.failed("execution", "SBOM scanner succeeded without producing a document")
    if not scan.tool_version:
        staged.unlink(missing_ok=True)
        return ActionResult.failed("execution", "SBOM scanner did not report its tool version")

    sbom_digest = digest_file(staged)
    try:
        publish_atomic(staged, output_path)
    except Exception as exc:
        staged.unlink(missing_ok=True)
        return failed_from_exception(exc, f"failed to publish SBOM: {exc}")

    timing = timer.finish()
    receipt = GenerateSbomReceipt(
        **receipt_envelope(run_id, timing),
        experiment_environment_path=experiment_environment_path,
        experiment_environment_digest=experiment_environment_digest,
        sbom_path=ArtifactPath(SBOM_ARTIFACT_PATH),
        sbom_digest=sbom_digest,
        sbom_format=SBOM_FORMAT,
        tool_version=scan.tool_version,
    )
    try:
        save_ree(
            layout,
            store,
            commit_receipt(ree, receipt),
            expected_revision=before_revision,
        )
    except ReeRevisionConflictError as exc:
        log("system", "error", str(exc))
        return ActionResult.failed("conflict", str(exc), retryable=True)
    except Exception as exc:
        log("system", "error", f"failed to commit SBOM receipt: {exc}")
        return failed_from_exception(exc, f"failed to commit SBOM receipt: {exc}")

    log(
        "system",
        "info",
        f"generate_sbom succeeded in {format_duration_ms(timing.duration_ms)} (duration_ms={timing.duration_ms})",
    )
    outputs = GenerateSbomOutputs(
        sbom_relative_path=SBOM_ARTIFACT_PATH,
        experiment_environment_relative_path=experiment_environment_path,
        format=SBOM_FORMAT,
        receipt=receipt,
    )
    return ActionResult(
        status="succeeded",
        exit_code=0,
        outputs=outputs.model_dump(mode="json", exclude_none=True),
    )


def _check_preconditions(
    ree: Ree,
    layout: ReeLayout,
) -> ExperimentEnvironmentPath:
    if ree.seal is not None:
        raise ReePreconditionError("a sealed REE cannot generate an SBOM")
    experiment_environment = ree.subject.definition.experiment_environment
    experiment_environment_path = experiment_environment.artifact_path
    if experiment_environment_path is None:
        raise ReePreconditionError("no experiment environment artifact path is declared")
    if not is_scannable(str(experiment_environment.artifact_path)):
        raise ValueError("an SBOM is generated from an experiment environment tarball or SIF image only")
    build = ree.subject.receipts.build_experiment_environment
    if build is None:
        raise ReePreconditionError("experiment environment has not been built")
    experiment_environment_audit = audit(ree).build_experiment_environment
    if experiment_environment_audit.evidence != "current":
        detail = "; ".join(experiment_environment_audit.reasons) or "build evidence is not current"
        raise ReePreconditionError(detail)
    experiment_environment_abs = environment_file(layout, str(experiment_environment.artifact_path))
    if not experiment_environment_abs.is_file():
        raise ReePreconditionError(
            f"experiment environment artifact is missing: {experiment_environment.artifact_path}"
        )
    if digest_file(experiment_environment_abs) != build.produced_artifact_digest:
        raise ReePreconditionError("experiment environment artifact does not match the selected build receipt")
    return experiment_environment_path
