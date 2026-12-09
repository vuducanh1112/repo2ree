from __future__ import annotations

from typing import get_args

from repo2ree_authoring.lint import ScriptDeclarations, lint_script
from repo2ree_authoring.targets import resolve_target
from repo2ree_core.failures import failed_from_exception
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_core.processes import CancelCheck, run_tool
from repo2ree_protocol.command import LintScriptsArgs, ScriptTargetSelectorArg, TargetKind
from repo2ree_protocol.frames import LogSink
from repo2ree_protocol.lint import LintReport
from repo2ree_protocol.outputs import LintScriptsOutputs
from repo2ree_protocol.result import ActionResult
from repo2ree_ree.model import Ree


def handle_lint_scripts(
    args: LintScriptsArgs,
    *,
    layout: ReeLayout,
    log: LogSink,
    is_canceled: CancelCheck,
) -> ActionResult:
    store = ReeDirectory(layout)
    ree = store.read_ree() if store.manifest_exists() else None
    declarations = ScriptDeclarations.from_definition(ree.subject.definition if ree else None)
    every = not args.targets
    targets = args.targets or _every_script(ree)

    reports: list[LintReport] = []
    missing: list[str] = []
    try:
        for selector in targets:
            target = resolve_target(selector)
            script = layout.overlay_file(target.path)
            if not script.is_file():
                if not every:
                    missing.append(target.path)
                continue
            report = lint_script(target, script.read_text(), run=run_tool, declarations=declarations)
            reports.append(report)
    except ValueError as exc:
        log("system", "error", f"invalid lint target: {exc}")
        return ActionResult.failed("validation", f"invalid lint target: {exc}")
    except Exception as exc:
        log("system", "error", f"lint_scripts failed: {exc}")
        return failed_from_exception(exc, f"lint_scripts failed: {exc}")

    if is_canceled():
        log("system", "warn", "lint_scripts canceled")
        return ActionResult(status="canceled")

    findings = sum(len(report.findings) for report in reports)
    log("system", "info", f"linted {len(reports)} script(s); {findings} finding(s)")
    return ActionResult(
        status="succeeded",
        exit_code=0,
        outputs=LintScriptsOutputs(reports=reports, missing_scripts=missing).model_dump(mode="json"),
    )


_PER_EXPERIMENT = tuple(kind for kind in get_args(TargetKind) if kind.startswith("experiment_"))


def _every_script(ree: Ree | None) -> list[ScriptTargetSelectorArg]:
    fixed = [ScriptTargetSelectorArg(kind=kind) for kind in get_args(TargetKind) if kind not in _PER_EXPERIMENT]
    experiments = ree.subject.definition.experiments if ree is not None else ()
    return fixed + [
        ScriptTargetSelectorArg(kind=kind, experiment_name=item.name)
        for item in experiments
        for kind in _PER_EXPERIMENT
    ]
