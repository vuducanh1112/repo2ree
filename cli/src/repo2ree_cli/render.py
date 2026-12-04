from __future__ import annotations

import difflib
from collections.abc import Mapping, Sequence
from typing import Any, get_args

from repo2ree_core.evidence.review.comparison import missing_sbom
from repo2ree_core.execution.hardware import described as described_hardware
from repo2ree_core.execution.hardware import described_comparison
from repo2ree_core.execution.tracing import described_traced
from repo2ree_core.execution.variables import described
from repo2ree_core.execution.workspace_writes import described as described_writes
from repo2ree_core.hardware.requirements import check_requirements, describe_check
from repo2ree_protocol.audit import ReeAudit, StepAudit
from repo2ree_protocol.catalog import (
    ReeStepKey,
    ReeSteps,
    ReservedScriptTemplates,
    ScriptTemplateCatalog,
    step_name,
)
from repo2ree_protocol.document import ReeStatusReport, WorkbenchReeDocument
from repo2ree_protocol.history import OperationHistory
from repo2ree_protocol.inference import InferenceReport, TargetInferenceResult
from repo2ree_protocol.outputs import (
    AcquireSourceOutputs,
    BuildExperimentEnvironmentOutputs,
    CrossCheckSbomOutputs,
    EvaluateOutputs,
    GenerateSbomOutputs,
    LoadReeBundleOutputs,
    PatchReeDefinitionOutputs,
    RunnableOperationOutputs,
    SealOutputs,
    SignOutputs,
    SignReviewOutputs,
    VerifyExperimentOutputs,
)
from repo2ree_ree.capture import NotCaptured, RunCaptures
from repo2ree_ree.deposit import Deposit, DoiReservation
from repo2ree_ree.hardware import HardwareObservation, HardwareRequirements, RequirementCheck, requirements_verdict
from repo2ree_ree.receipt import ReceiptEnvelope
from repo2ree_ree.reproducibility import ReproducibilityReport, SbomCrossCheckSummary, Severity
from repo2ree_ree.review import EvidenceBasis, ExperimentVerdict, ReviewRecord, ReviewSet
from repo2ree_ree.verification import SignatureVerifications

_MARKS = {"complete": "✓", "ready": "·", "blocked": "✗"}
_REQUIREMENT_MARKS = {"met": "✓", "unknown": "?", "unmet": "✗"}
_EVIDENCE = {"current": "current", "stale": "STALE", "missing": "missing", "not_applicable": "n/a"}

HINTS: dict[ReeStepKey, str] = {
    "acquire_source": "ree acquire-source --archive PATH, or ree acquire-source --origin-url URL",
    "metadata": "ree patch-ree-definition --name NAME --version VERSION --description TEXT",
    "hardware": "ree patch-ree-definition with hbom or hardware_requirements as JSON on stdin",
    "check_working_environment": "ree edit check_working_environment, then ree check-working-environment",
    "evaluate_reproducibility": "ree evaluate-reproducibility",
    "build_experiment_environment": (
        "ree patch-ree-definition --artifact-path PATH, "
        "ree suggest-scripts --target build_experiment_environment --write, then ree build-experiment-environment"
    ),
    "generate_sbom": "ree generate-sbom",
    "cross_check_sbom": "ree cross-check-sbom",
    "activate_experiment_environment": (
        "ree suggest-scripts --target activate_experiment_environment --write, then ree activate-experiment-environment"
    ),
    "experiments": (
        "ree patch-ree-definition --experiment NAME --output PATH, ree edit experiment_run:NAME, "
        "then ree run-experiment NAME"
    ),
    "seal_ree": "ree seal-ree",
}


def next_hint(steps: ReeSteps) -> str | None:
    following = next((step for step in steps.steps if step.key == steps.next), None)
    if following is None:
        return None
    return f"next: {step_name(following.key)}: {HINTS[following.key]}"


def _closing(report: ReeStatusReport) -> str:
    if report.status != "sealed":
        return "every step is complete"
    if all(step.status == "complete" for step in report.steps.steps):
        return "sealed, with every step complete"
    return "sealed: it takes no further step; the open steps above are what its seal does not attest"


def status(report: ReeStatusReport) -> str:
    done = {step.key for step in report.steps.steps if step.status == "complete"}
    evidence = _step_evidence(report.audit)
    lines = [f"{report.name} ({report.status}, revision {report.revision})"]
    if report.running:
        lines.append(f"running: {report.running}")
    lines.append("")
    for step in report.steps.steps:
        mark = "→" if step.key == report.steps.next else _MARKS[step.status]
        line = f"{mark} {step.order:>2} {step_name(step.key)}"
        audit = evidence.get(step.key)
        if audit is not None and audit.evidence == "stale":
            line += f"  STALE: {'; '.join(audit.reasons)}"
        if step.status == "blocked":
            line += f"  (needs {', '.join(step_name(key) for key in step.requires if key not in done)})"
        lines.append(line)
    for item in report.audit.experiments:
        lines.append(f"     experiment {item.name}: {_evidence_word(item.run)}")
        lines.append(f"       verified: {_evidence_word(item.verify)}")
    if report.drift:
        lines += ["", "changed outside ree, so the next command is refused:"]
        lines += [f"  {item.path}" for item in report.drift]
        lines.append("edit scripts in overlay/, or `git restore` what ree records")
        return "\n".join(lines)
    lines += ["", next_hint(report.steps) or _closing(report)]
    return "\n".join(lines)


def _step_evidence(audit: ReeAudit) -> dict[ReeStepKey, StepAudit]:
    return {key: step for key in get_args(ReeStepKey) if isinstance(step := getattr(audit, key, None), StepAudit)}


def _evidence_word(step: StepAudit) -> str:
    word = _EVIDENCE[step.evidence]
    return f"{word}: {'; '.join(step.reasons)}" if step.reasons and step.evidence == "stale" else word


def document(doc: WorkbenchReeDocument) -> str:
    definition = doc.ree.subject.definition
    receipts = doc.ree.subject.receipts
    lines = [f"{definition.name} ({doc.status})"]
    if definition.catalog.version or definition.catalog.description:
        lines.append(f"  {definition.catalog.version}  {definition.catalog.description}".rstrip())
    if doc.ree.seal is not None:
        lines.append(f"  sealed {doc.ree.seal.sealed_at}: {doc.ree.seal.ree_digest}")
    source = receipts.acquire_source
    if source is not None:
        origin = source.origin_url or "uploaded archive"
        lines.append(f"source: {source.source_type} from {origin}, {source.observed_swhid}")
        if source.resolved_revision is not None:
            lines.append(f"  commit {source.resolved_revision}, {_history_words(source.history)}")
    else:
        lines.append("source: none")
    environment = definition.experiment_environment
    if environment is not None and environment.artifact_path:
        lines.append(f"experiment environment: {environment.artifact_path}")
    for experiment in definition.experiments:
        outputs = ", ".join(str(path) for path in experiment.output_paths) or "no outputs declared"
        lines.append(f"experiment {experiment.name}: {outputs}")
    if definition.recorded_variables:
        lines.append(f"variables whose values the author's runs record: {', '.join(definition.recorded_variables)}")
    if definition.turned_off_captures:
        turned_off = ", ".join(capture.replace("_", " ") for capture in definition.turned_off_captures)
        lines.append(f"captures the author's runs turn off: {turned_off}")
    if definition.turned_on_captures:
        turned_on = ", ".join(capture.replace("_", " ") for capture in definition.turned_on_captures)
        lines.append(f"captures the author's runs turn on: {turned_on}")
    lines += ["", "evidence:"]
    named = (
        ("source", doc.audit.acquire_source),
        ("evaluation", doc.audit.evaluate_reproducibility),
        ("working environment check", doc.audit.check_working_environment),
        ("experiment environment", doc.audit.build_experiment_environment),
        ("sbom", doc.audit.generate_sbom),
        ("sbom cross-check", doc.audit.cross_check_sbom),
        ("activation", doc.audit.activate_experiment_environment),
        *(
            step
            for item in doc.audit.experiments
            for step in ((f"experiment {item.name}", item.run), (f"verification of {item.name}", item.verify))
        ),
    )
    lines += [f"  {name}: {_evidence_word(step)}" for name, step in named]
    ran = (
        ("working environment check", receipts.check_working_environment),
        ("experiment environment", receipts.build_experiment_environment),
        ("activation", receipts.activate_experiment_environment),
        *((f"experiment {name}", receipt) for name, receipt in receipts.experiments.items()),
        *((f"verification of {name}", receipt) for name, receipt in receipts.verifications.items()),
    )
    told = [(name, receipt.captured) for name, receipt in ran if receipt is not None and receipt.captured is not None]
    if told:
        lines += ["", "captured by each run:"]
        for name, captured in told:
            lines.append(f"  {name}:")
            lines += [f"    {line}" for line in _captured(captured)]
    machines = [
        (name, receipt.captured.hardware)
        for name, receipt in receipts.experiments.items()
        if receipt.captured is not None and isinstance(receipt.captured.hardware, HardwareObservation)
    ]
    for name, observed in machines:
        lines += ["", f"the machine experiment {name} ran on:"]
        lines += [f"  {line}" for line in machine_lines(observed)]
        lines += [
            f"  {line}" for line in requirement_lines(check_requirements_of(definition.hardware_requirements, observed))
        ]
    lines.append(f"\n{len(doc.ree_files)} files in the REE, {len(doc.workspace_files)} in its workspace")
    return "\n".join(lines)


def _captured(captured: RunCaptures) -> list[str]:
    hardware = captured.hardware
    lines = [
        f"hardware: {_not_captured(hardware) if isinstance(hardware, NotCaptured) else described_hardware(hardware)}"
    ]
    lines += _traced(captured)
    variables = captured.variables
    if isinstance(variables, NotCaptured):
        lines.append(f"variables: {_not_captured(variables)}")
    else:
        valued = sum(variable.value is not None for variable in variables.variables)
        lines.append(f"variables: {len(variables.variables)} names" + (f", {valued} with values" if valued else ""))
    writes = captured.workspace_writes
    if isinstance(writes, NotCaptured):
        return [*lines, f"workspace writes: {_not_captured(writes)}"]
    lines.append(f"workspace writes: {described_writes(writes)}")
    shown = writes.listed[:_SHOWN_WRITES]
    lines += [f"  {_CHANGE[write.change]} {write.path}" for write in shown]
    if writes.total > len(shown):
        lines.append(f"  … and {writes.total - len(shown)} more")
    lines += [f"  unreadable {path}" for path in writes.unreadable]
    return lines


def _traced(captured: RunCaptures) -> list[str]:
    lines: list[str] = []
    processes = captured.processes
    if isinstance(processes, NotCaptured):
        lines.append(f"processes: {_not_captured(processes)}")
    else:
        lines.append(f"processes: {processes.started} started, running {processes.programs_total} programs")
        lines += [f"  {program.program} ({program.runs} times)" for program in processes.programs[:_SHOWN_WRITES]]
    network = captured.network
    if isinstance(network, NotCaptured):
        lines.append(f"network: {_not_captured(network)}")
    else:
        lines.append(f"network: {network.uses_total} distinct calls" if network.uses_total else "network: none used")
        lines += [
            f"  {use.call} {use.address}{_port(use.port)} {use.outcome} ({use.times} times)"
            for use in network.uses[:_SHOWN_WRITES]
        ]
    files = captured.file_access
    if isinstance(files, NotCaptured):
        lines.append(f"file access: {_not_captured(files)}")
    else:
        lines.append(f"file access: {files.written} paths changed, {files.read} more read")
        changed = [access for access in files.accesses if access.access != "read"]
        lines += [f"  {access.access.replace('_', ' ')} {access.file}" for access in changed[:_SHOWN_WRITES]]
    return lines


def _port(port: int | None) -> str:
    return f":{port}" if port is not None else ""


_CHANGE = {"created": "+", "modified": "~", "deleted": "-"}
_SHOWN_WRITES = 20


def _not_captured(gap: NotCaptured) -> str:
    return "not captured, turned off" if gap.reason == "turned_off" else f"not captured: {gap.detail}"


def history(log: OperationHistory) -> str:
    if not log.operations:
        return "no attempts recorded"
    lines = []
    for record in log.operations:
        sequence = "" if record.sequence is None else str(record.sequence)
        scope = "" if record.scope == "." else f"  [{record.scope}]"
        failure = f": {record.operation_failure.message}" if record.operation_failure else ""
        operation = record.command.get("operation", "?")
        lines.append(
            f"{sequence:>4}  {operation:<36} {record.operation_status:<11} {record.run_id}{scope}{failure}".rstrip()
        )
    return "\n".join(lines)


def reviews(review_set: ReviewSet) -> str:
    if not review_set.reviews:
        return "no reviews"
    return "\n\n".join(review(record) for record in review_set.reviews)


_FROM: dict[EvidenceBasis, str] = {"independent": "from its origin", "bundled": "from the bundle"}
_BUILT: dict[EvidenceBasis, str] = {"independent": "rebuilt", "bundled": "from the bundle"}
_REPRODUCED: frozenset[ExperimentVerdict] = frozenset({"identical", "reproduced"})
_CHECKED: dict[EvidenceBasis, str] = {
    "independent": "of the review's own outputs",
    "bundled": "of the author's outputs, as shipped",
}


def _bases(source: EvidenceBasis, environment: EvidenceBasis) -> str:
    return f"source {_FROM[source]}, environment {_BUILT[environment]}"


def _outcome(record: ReviewRecord) -> str | None:
    source, environment = record.source_comparison, record.experiment_environment_comparison
    if source is None or environment is None or not record.experiment_comparisons:
        return None
    reproduced = sum(item.verdict in _REPRODUCED for item in record.experiment_comparisons)
    unverified = sum(item.verdict == "unverified" for item in record.experiment_comparisons)
    total = len(record.experiment_comparisons)
    if source.basis == "independent" and environment.basis == "independent":
        independence = "independent of the bundle"
    elif source.basis == "bundled" and environment.basis == "bundled":
        independence = "not independent: an integrity check of what the bundle ships"
    else:
        independence = f"partly independent: {_bases(source.basis, environment.basis)}"
    waiting = f", {unverified} not verified yet" if unverified else ""
    return f"  outcome: {reproduced} of {total} experiments reproduced{waiting}; {independence}"


def review(record: ReviewRecord) -> str:
    lines = [f"{record.review_id} ({record.status}, opened {record.created_at:%Y-%m-%d %H:%M} UTC)"]
    if (outcome := _outcome(record)) is not None:
        lines.append(outcome)
    if record.source_comparison is not None:
        source = record.source_comparison
        lines.append(f"  source: {source.verdict} ({_FROM[source.basis]})")
        if source.history_failure is not None:
            lines.append(f"    the source's history does not hold: {source.history_failure}")
        if source.lfs_failure is not None:
            lines.append(f"    the source's Git LFS files did not arrive whole: {source.lfs_failure}")
    if record.experiment_environment_comparison is not None:
        environment = record.experiment_environment_comparison
        if environment.expected_artifact_digest and (
            environment.expected_artifact_digest == environment.observed_artifact_digest
        ):
            evidence = "the digests match"
        elif (missing := missing_sbom(environment)) is not None:
            evidence = missing
        else:
            evidence = (
                f"{environment.matched} matched, {environment.missing_count} missing, "
                f"{environment.extra_count} extra, {environment.version_mismatch_count} versions differ"
            )
        lines.append(f"  experiment environment: {environment.verdict} ({_BUILT[environment.basis]}; {evidence})")
        if environment.basis == "independent":
            lines.append(f"    variables: {described(environment.variables)}")
            lines.append(f"    hardware: {described_comparison(environment.hardware)}")
            lines += [f"    {line}" for line in described_traced(environment.traced)]
    if (activation := record.activation_outcome) is not None:
        lines.append(
            f"  activation: {activation.verdict} "
            f"({_bases(activation.source_basis, activation.experiment_environment_basis)})"
        )
        lines.append(f"    variables: {described(activation.variables)}")
        lines.append(f"    hardware: {described_comparison(activation.hardware)}")
        lines += [f"    {line}" for line in described_traced(activation.traced)]
    for item in record.experiment_comparisons:
        ran = (
            _bases(item.source_basis, item.experiment_environment_basis)
            if item.run_exit_code is not None
            else "not reproduced"
        )
        lines.append(f"  experiment {item.experiment_name}: {item.verdict} ({ran})")
        if item.run_exit_code is not None:
            lines.append(f"    variables: {described(item.variables)}")
            lines.append(f"    hardware: {described_comparison(item.hardware)}")
            lines += [f"    {line}" for line in described_traced(item.traced)]
            if item.requirements_verdict is not None:
                lines.append(f"    the reviewer's machine against what the REE needs: {item.requirements_verdict}")
                lines += [
                    f"      {_REQUIREMENT_MARKS[check.verdict]} {check.requirement:<13} {describe_check(check)}"
                    for check in item.requirement_checks
                ]
        if (verification := item.verification) is not None:
            lines.append(f"    verification: {verification.verdict} ({_CHECKED[verification.outputs_basis]})")
            lines.append(f"      variables: {described(verification.variables)}")
            lines.append(f"      hardware: {described_comparison(verification.hardware)}")
            lines += [f"      {line}" for line in described_traced(verification.traced)]
    if record.failure:
        lines.append(f"  failure: {record.failure}")
    return "\n".join(lines)


def templates(catalog: ScriptTemplateCatalog) -> str:
    sections = (
        catalog.check_working_environment,
        catalog.launch,
        catalog.build_experiment_environment,
        catalog.activate_experiment_environment,
        catalog.experiment_run,
        catalog.experiment_verify,
    )
    lines = []
    for section in sections:
        lines.append(section.path if isinstance(section, ReservedScriptTemplates) else section.path_pattern)
        lines += [
            f"  {entry.key:<24} {entry.label}{'  (default)' if entry.is_default else ''}" for entry in section.templates
        ]
    return "\n".join(lines)


def inference(report: InferenceReport, current: Mapping[str, str | None]) -> str:
    return "\n\n".join(_inferred(result, current.get(result.target.path)) for result in report.results)


def _inferred(result: TargetInferenceResult, current: str | None) -> str:
    lines = [f"{result.target.path}: {result.status.replace('_', ' ')}"]
    lines += [f"  ! {warning.message}" for warning in result.warnings]
    proposed = [candidate for candidate in result.candidates if candidate.body is not None]
    if not proposed:
        lines.append("  inference proposes no script here")
    for candidate in proposed:
        lines.append(f"\n  rule {candidate.inference_rule} ({candidate.status.replace('_', ' ')})")
        told = {warning.message for warning in result.warnings}
        lines += [f"  ! {warning.message}" for warning in candidate.warnings if warning.message not in told]
        body = candidate.body or ""
        if current == body:
            lines.append("  the script is already this")
        elif current is None:
            lines += [f"  + {line}" for line in body.splitlines()]
        else:
            diff = difflib.unified_diff(
                current.splitlines(), body.splitlines(), "written", "proposed", lineterm="", n=2
            )
            lines += [f"  {line}" for line in diff]
    return "\n".join(lines)


def _history_words(history: str | None) -> str:
    return "with its history" if history == "full" else "the commit alone"


def acquired(outputs: AcquireSourceOutputs) -> str:
    origin = outputs.origin_url or outputs.archive_name or "an uploaded archive"
    lines = [f"source: {outputs.source_type} from {origin}", f"  {outputs.swhid or outputs.snapshot_digest}"]
    if outputs.resolved_revision is not None:
        lines.append(f"  commit {outputs.resolved_revision}, {_history_words(outputs.history)}")
    return "\n".join(lines)


def patched(outputs: PatchReeDefinitionOutputs) -> str:
    return f"revision {outputs.revision}"


def evaluation(outputs: EvaluateOutputs) -> str:
    report = ReproducibilityReport.model_validate(outputs.report)
    summary = report.dependency_summary
    lines = [
        (
            f"dependencies  {report.dependency_level.label}: {summary.total} in "
            f"{_plural(summary.manifests, 'manifest')}"
            f"; {summary.pinned} pinned, {summary.ranged} ranged, {summary.unpinned} unpinned, {summary.locked} locked"
        ),
        f"environment   {report.environment_level.label}",
        f"machine       {report.machine_level.label}",
    ]
    if report.sbom_cross_check is not None:
        lines.append(f"sbom          {_cross_checked(report.sbom_cross_check)}")
    threats = sorted(report.threats, key=lambda threat: list(Severity).index(threat.severity))
    lines += ["", _plural(len(threats), "threat") if threats else "no threats"]
    lines += [f"  {threat.severity:<6}  {threat.title}: {threat.remediation}" for threat in threats]
    return "\n".join(lines)


def check_requirements_of(
    requirements: HardwareRequirements | None, observed: HardwareObservation
) -> tuple[RequirementCheck, ...]:
    return check_requirements(requirements, observed) if requirements is not None else ()


def requirement_lines(checks: tuple[RequirementCheck, ...]) -> list[str]:
    verdict = requirements_verdict(checks)
    if verdict is None:
        return []
    return [
        f"needs    {verdict}",
        *(f"  {_REQUIREMENT_MARKS[check.verdict]} {check.requirement:<13} {describe_check(check)}" for check in checks),
    ]


def machine_lines(observed: HardwareObservation) -> list[str]:
    host, cpu, limits, memory = observed.host, observed.cpu, observed.limits, observed.memory
    where = ", ".join(
        part
        for part in (
            host.os,
            host.kernel,
            f"in {host.container}" if host.container else None,
            "virtualized" if host.hypervisor else None,
        )
        if part
    )
    lines = [f"host     {host.system_product or host.hostname} ({where})"]
    if cpu is not None:
        lines.append(
            f"cpu      {_count(cpu.sockets)}{cpu.model or ' '.join(filter(None, (cpu.vendor, cpu.identification)))}"
            f" ({host.architecture}, "
            f"{_plural(cpu.cores, 'core')}, {_plural(cpu.logical_cpus, 'thread')}"
            f"{', ' + _plural(cpu.numa_nodes, 'NUMA node') if cpu.numa_nodes else ''})"
        )
        caches = ", ".join(
            f"L{cache.level}{cache.kind[0]}" + (f" {_size(cache.size_bytes)}" if cache.size_bytes is not None else "")
            for cache in cpu.caches
        )
        if caches:
            lines.append(f"cache    {caches}")
    quota = f", quota {limits.cpu_quota_millicpus / 1000:g} CPUs" if limits.cpu_quota_millicpus else ""
    memory_limit = f", memory limit {_size(limits.memory_limit_bytes)}" if limits.memory_limit_bytes else ""
    lines.append(f"limits   {_plural(limits.usable_cpus, 'usable CPU')}{quota}{memory_limit}")
    if memory is not None:
        lines.append(f"memory   {_size(memory.total_bytes)}")
        lines += [
            f"         {module.locator}: {_size(module.size_bytes)}"
            + "".join(f" {part}" for part in (module.memory_type, module.manufacturer, module.part_number) if part)
            + (f" @ {module.speed_mt_s} MT/s" if module.speed_mt_s else "")
            for module in memory.modules
        ]
    lines += [
        f"gpu      {gpu.model or f'PCI {gpu.vendor_id}:{gpu.device_id}'} ({gpu.pci_address}"
        + "".join(
            f", {part}"
            for part in (
                _size(gpu.memory_bytes) if gpu.memory_bytes else None,
                f"compute {gpu.compute_capability}" if gpu.compute_capability else None,
                f"driver {gpu.driver_version}" if gpu.driver_version else gpu.driver,
            )
            if part
        )
        + ")"
        for gpu in observed.gpus
    ]
    lines += [
        f"disk     {disk.model or disk.name} ({_size(disk.size_bytes)}"
        + (", rotational" if disk.rotational else ", solid state" if disk.rotational is False else "")
        + ")"
        for disk in observed.disks
    ]
    if observed.filesystem is not None:
        filesystem = observed.filesystem
        lines.append(
            f"fs       {filesystem.mount_point} ({filesystem.filesystem_type}, "
            f"{_size(filesystem.available_bytes)} free of {_size(filesystem.total_bytes)})"
        )
    lines += [
        f"network  {link.name} ({link.kind}{f', {link.speed_mbps} Mbps' if link.speed_mbps else ''})"
        for link in observed.network
    ]
    lines += [
        f"unknown  {probe.name}: {probe.detail or probe.status}"
        for probe in observed.probes
        if probe.status != "observed"
    ]
    return lines


def ran(outputs: RunnableOperationOutputs) -> str:
    parts = []
    if outputs.exit_code is not None:
        parts.append(f"exit {outputs.exit_code}")
    return f"{outputs.subject_name}: {', '.join(parts) or 'ran'}{_took(outputs.receipt)}"


def verified(outputs: VerifyExperimentOutputs) -> str:
    receipt = outputs.receipt
    checked = (
        f"\n  checked the outputs of run {receipt.verified_run_id}: {receipt.verified_output_digest}" if receipt else ""
    )
    return f"{outputs.experiment_name}: verify {outputs.verdict}{_took(receipt)}{checked}"


def built(outputs: BuildExperimentEnvironmentOutputs) -> str:
    receipt = outputs.receipt
    return f"built {receipt.artifact_path}{_took(receipt)}\n  {receipt.produced_artifact_digest}"


def sbom(outputs: GenerateSbomOutputs) -> str:
    return (
        f"wrote {outputs.sbom_relative_path} ({outputs.format}) of {outputs.experiment_environment_relative_path}"
        f"{_took(outputs.receipt)}"
    )


def cross_checked(outputs: CrossCheckSbomOutputs) -> str:
    receipt = outputs.receipt
    return (
        f"{receipt.observed_matched} of {receipt.declared_direct_total} declared dependencies found in the sbom, "
        f"{receipt.version_mismatches} at another version\n"
        f"{receipt.undeclared_same_ecosystem} undeclared of {receipt.observed_total} packages observed"
    )


def _cross_checked(summary: SbomCrossCheckSummary) -> str:
    return (
        f"{summary.observed_matched} of {summary.declared_direct_total} declared found, "
        f"{summary.version_mismatches} at another version, {summary.undeclared_same_ecosystem} undeclared"
    )


def sealed(outputs: SealOutputs) -> str:
    return f"sealed {outputs.ree_digest}\n  {outputs.entry_count} entries, {_size(outputs.input_bytes)}"


def signed(outputs: SignOutputs | SignReviewOutputs) -> str:
    what = f"review {outputs.review_id}" if isinstance(outputs, SignReviewOutputs) else outputs.claim
    return f"signed {what} of {outputs.ree_digest}\n  {outputs.path}"


def loaded(outputs: LoadReeBundleOutputs) -> str:
    bundle = outputs.loaded
    state = f"sealed {bundle.ree_digest}" if bundle.sealed else "a draft"
    source = "source restored" if bundle.source_restored else "no source"
    return (
        f"loaded {bundle.name} from {outputs.archive_name}: {state}\n"
        f"  {source}, {bundle.overlay_files} script files, {bundle.artifact_files} artifacts"
    )


def verifications(report: SignatureVerifications) -> str:
    subject = f"review {report.review_id} of {report.ree_digest}" if report.review_id else report.ree_digest
    lines = [f"signatures of {subject}"]
    for item in report.signatures:
        signer = f"  {item.signer.identity} ({item.signer.issuer})" if item.signer else ""
        logged = f", logged {item.logged_at}" if item.logged_at else ""
        lines.append(f"  {item.outcome:<14} {item.path}{signer}{logged}")
        if item.reason:
            lines.append(f"  {'':<14} {item.reason}")
    return "\n".join(lines)


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _count(quantity: int) -> str:
    return f"{quantity}x " if quantity != 1 else ""


def _size(size: int) -> str:
    for unit, scale in (("GiB", 1 << 30), ("MiB", 1 << 20), ("KiB", 1 << 10)):
        if size >= scale:
            return f"{size / scale:.1f} {unit}"
    return f"{size} bytes"


def _took(receipt: ReceiptEnvelope | None) -> str:
    return f" in {receipt.duration_ms / 1000:.1f}s" if receipt is not None else ""


def outputs(value: Any, indent: int = 0) -> str:
    return "\n".join(_lines(value, indent))


def _lines(value: Any, indent: int) -> list[str]:
    pad = "  " * indent
    if isinstance(value, Mapping):
        lines = []
        for key, item in value.items():
            if _scalar(item):
                lines.append(f"{pad}{key}: {_word(item)}")
            elif not item:
                lines.append(f"{pad}{key}: none")
            else:
                lines += [f"{pad}{key}:", *_lines(item, indent + 1)]
        return lines
    if isinstance(value, Sequence) and not isinstance(value, str):
        lines = []
        for item in value:
            if _scalar(item):
                lines.append(f"{pad}- {_word(item)}")
            else:
                inner = _lines(item, indent + 1)
                lines += [f"{pad}- {inner[0].lstrip()}", *inner[1:]] if inner else [f"{pad}-"]
        return lines
    return [f"{pad}{_word(value)}"]


def _scalar(value: Any) -> bool:
    return not isinstance(value, Mapping | list | tuple)


def _word(value: Any) -> str:
    if value is None:
        return "none"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def reservation(reserved: DoiReservation) -> str:
    return "\n".join(
        (
            f"reserved {reserved.doi} in {reserved.archive}, and the REE declares it",
            f"  draft  {reserved.record_url}",
            "  seal and sign the REE, then `ree deposit` puts its bundle in this draft",
        )
    )


def deposit(deposited: Deposit) -> str:
    link = (
        "the sealed REE declares this DOI"
        if deposited.link == "declared"
        else "only the record names the REE, by its digest"
    )
    held = "uploaded" if deposited.uploaded else "held already"
    return "\n".join(
        (
            f"{deposited.state} {deposited.doi} in {deposited.archive}",
            f"  record  {deposited.record_url}",
            f"  bundle  {deposited.file_name}, {_size(deposited.size)}, MD5 {deposited.md5} ({held})",
            f"  REE     {deposited.ree_digest}: {link}",
        )
    )
