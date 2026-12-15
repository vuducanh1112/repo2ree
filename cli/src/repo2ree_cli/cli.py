from __future__ import annotations

import io
import json
import platform
import re
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn, cast, get_args
from urllib.parse import unquote, urlsplit
from uuid import uuid4

import click
from click.shell_completion import get_completion_class
from pydantic import BaseModel, JsonValue

from repo2ree_authoring.lint import CONTRACT_ONLY, lint_script
from repo2ree_authoring.targets import resolve_target
from repo2ree_authoring.templates import script_template_catalog
from repo2ree_cli import render, signing
from repo2ree_cli.archives import (
    ArchiveError,
    ArchiveTarget,
    archive_client,
    deposit_bundle,
    reserve_doi,
)
from repo2ree_cli.models import (
    CancelRequested,
    Initialized,
    ReviewRun,
    ScriptWritten,
    StepRun,
    Updated,
    Waited,
)
from repo2ree_cli.options import EXPERIMENT_KINDS, KINDS, TARGET, Spelling, read_stdin
from repo2ree_cli.schema import ReeCommand, describe
from repo2ree_core.bundle.download import BundleRefusedError, materialized_ree_download
from repo2ree_core.domain.ree.steps import REE_STEPS
from repo2ree_core.domain.ree.transitions import revision_of
from repo2ree_core.evidence.review.store import load_reviews, read_review_record
from repo2ree_core.execution.working_environment import machine_facts
from repo2ree_core.operations.capture import settle_interrupted
from repo2ree_core.operations.initialize import initialize_ree
from repo2ree_core.operations.read_models.files import read_ree_file_bytes
from repo2ree_core.operations.read_models.ree_document import (
    get_ree_document,
    get_ree_status,
    get_ree_steps,
    project_root,
)
from repo2ree_core.operations.session import record_authored_edits, request_cancel, run_session
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.history import HistoryCaptureError
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_core.persistence.operation_history import read_operation_history
from repo2ree_core.persistence.run_lock import running_run, wait_until_free
from repo2ree_core.processes import run_tool
from repo2ree_protocol.audit import StepAudit
from repo2ree_protocol.build import current_build
from repo2ree_protocol.catalog import step_name
from repo2ree_protocol.command import (
    AcquireSourceCommand,
    ActivateExperimentEnvironmentCommand,
    BuildExperimentEnvironmentCommand,
    CheckWorkingEnvironmentCommand,
    Command,
    CrossCheckSbomCommand,
    EvaluateReproducibilityCommand,
    GenerateSbomCommand,
    LoadReeBundleCommand,
    PatchReeDefinitionArgs,
    PatchReeDefinitionCommand,
    RemoveFileCommand,
    ReviewAcquireSourceArgs,
    ReviewAcquireSourceCommand,
    ReviewActivateExperimentEnvironmentCommand,
    ReviewBuildExperimentEnvironmentCommand,
    ReviewRunExperimentCommand,
    ReviewVerifyExperimentCommand,
    RunExperimentCommand,
    ScriptTargetSelectorArg,
    SealReeCommand,
    SignReeArgs,
    SignReeCommand,
    SignReviewCommand,
    SuggestScriptsCommand,
    TargetKind,
    VerifyExperimentCommand,
    WriteScriptArgs,
    WriteScriptCommand,
    command_adapter,
)
from repo2ree_protocol.document import ReeStatusReport, WorkbenchReeDocument
from repo2ree_protocol.execution import ExecutionContext
from repo2ree_protocol.frames import LogSink
from repo2ree_protocol.history import OperationHistory
from repo2ree_protocol.inference import InferenceReport
from repo2ree_protocol.machine import MachineFacts
from repo2ree_protocol.outputs import (
    OUTPUTS,
    AcquireSourceOutputs,
    BuildExperimentEnvironmentOutputs,
    CrossCheckSbomOutputs,
    EvaluateOutputs,
    FreezeWorkingEnvironmentOutputs,
    GenerateSbomOutputs,
    LintScriptsOutputs,
    LoadReeBundleOutputs,
    PatchReeDefinitionOutputs,
    ReviewAcquireSourceOutputs,
    ReviewActivateExperimentEnvironmentOutputs,
    ReviewBuildExperimentEnvironmentOutputs,
    ReviewRunExperimentOutputs,
    ReviewVerifyExperimentOutputs,
    RunnableOperationOutputs,
    SealOutputs,
    SignOutputs,
    SignReviewOutputs,
    VerifyExperimentOutputs,
    outputs_of,
)
from repo2ree_protocol.queries import (
    REPLIES,
    BundleQuery,
    CatQuery,
    InitRee,
    LintDraftQuery,
    LogQuery,
    ManifestQuery,
    ReviewsQuery,
    ShowQuery,
    TemplatesQuery,
    verb_of,
)
from repo2ree_protocol.result import ActionResult, FailureCategory
from repo2ree_protocol.tools import take_up_tools
from repo2ree_protocol.verbs import REVIEW, SUMMARIES, VERBS
from repo2ree_ree.capture import CAPTURES, OPT_IN_CAPTURES
from repo2ree_ree.deposit import Archive, DoiReservation
from repo2ree_ree.deposit import Deposit as DepositReport
from repo2ree_ree.hardware import Architecture
from repo2ree_ree.layout import REE_MANIFEST, SIGNATURES
from repo2ree_ree.model import Contributor
from repo2ree_ree.primitives import Digest, Doi, VariableName
from repo2ree_ree.review import ReviewSet
from repo2ree_ree.signature import PREDICATE_TYPES, REVIEW_PREDICATE_TYPE, SIGNATURE_SUFFIX, review_signature_path
from repo2ree_ree.verification import SignatureVerifications, Signer, VerificationPolicy, VerifiedClaim
from repo2ree_telemetry.command_line import (
    invocation_span,
    name_invocation,
    record_invocation_result,
    setup_command_line_telemetry,
)

SUCCEEDED = 0
FAILED = 1
REFUSED = 2
CANCELED = 130
_REFUSALS: tuple[FailureCategory, ...] = ("validation", "precondition", "conflict")
EXIT_CODES = {
    SUCCEEDED: "succeeded",
    FAILED: "failed: a script, a process or ree itself (execution, timeout, unavailable, internal)",
    REFUSED: "refused for what was asked: a usage error, or validation, precondition or conflict",
    CANCELED: "canceled",
}
ARCHIVE_OPTION = "--archive"
BUNDLE_OPTION = "--bundle"
SIGNED_HERE = "signed.sigstore.json"


class NoReeError(Exception):
    pass


@dataclass(frozen=True)
class Invocation:
    ree: Path | None
    machine: bool
    run_id: str | None
    context: ExecutionContext | None
    result_file: Path | None = None

    def layout(self) -> ReeLayout:
        if self.ree is not None:
            if not (self.ree / REE_MANIFEST).is_file():
                raise NoReeError(f"no REE at {self.ree}: create one with `ree -C {self.ree} initialize-ree`")
            return ReeLayout(root=self.ree)
        found = nearest_ree(Path.cwd())
        if found is None:
            raise NoReeError(
                f"no REE at or above {Path.cwd()}: create one with `ree initialize-ree`, or name one with -C"
            )
        return ReeLayout(root=found)

    def sink(self) -> LogSink:
        if self.machine:
            return _ndjson_sink
        root = self.ree or nearest_ree(Path.cwd())
        return lambda stream, level, message: _plain_sink(stream, level, message, root)

    def identity(self, step: int | None = None) -> tuple[ExecutionContext, str]:
        if step is None:
            context = self.context or ExecutionContext.new()
            return context, self.run_id or f"manual-{context.attempt_id}"
        context = ExecutionContext.new()
        return context, f"{self.run_id}.{step}" if self.run_id else f"manual-{context.attempt_id}"

    def run(
        self, cmd: Command, layout: ReeLayout, *, identity: tuple[ExecutionContext, str] | None = None
    ) -> ActionResult:
        context, run_id = identity or self.identity()
        if self.machine:
            started = {"type": "started", "run_id": run_id, "operation": str(cmd.operation)}
            click.echo(json.dumps(started), err=True)
        return run_session(
            cmd,
            layout=layout,
            emit=self.sink(),
            run_id=run_id,
            context=context,
        )


def nearest_ree(start: Path) -> Path | None:
    return next((path for path in (start, *start.parents) if (path / REE_MANIFEST).is_file()), None)


def _ndjson_sink(stream: str, level: str, message: str) -> None:
    click.echo(json.dumps({"type": "log", "stream": stream, "level": level, "message": message}), err=True)


def _plain_sink(stream: str, level: str, message: str, root: Path | None = None) -> None:
    if stream == "system":
        if root is not None:
            message = _from_ree(message, root)
        click.echo(click.style(message, dim=level == "info", fg="red" if level == "error" else None), err=True)
    else:
        click.echo(message, err=True)


def _from_ree(message: str, root: Path) -> str:
    at = re.escape(str(root))
    message = re.sub(rf"(?<![\w./-]){at}/", "", message)
    return re.sub(rf"(?<![\w./-]){at}(?![\w./-])", ".", message)


def _invocation() -> Invocation:
    return click.get_current_context().find_object(Invocation)  # type: ignore[return-value]


def finish(
    invocation: Invocation,
    words: str,
    result: ActionResult,
    *,
    render_with: Callable[[dict[str, Any]], str] | None = None,
    ran: bool = False,
    step: Command | None = None,
) -> NoReturn:
    record_invocation_result(result)
    if invocation.result_file is not None:
        invocation.result_file.write_text(result.model_dump_json() + "\n", encoding="utf-8")
    if invocation.machine:
        click.echo(result.model_dump_json())
    else:
        if result.status == "succeeded" and result.outputs:
            text = render_with(result.outputs) if render_with else render.outputs(result.outputs)
            if text:
                click.echo(text)
        drifted = result.failure is not None and (result.failure.details or {}).get("code") == "drift"
        if result.failure is not None:
            click.echo(click.style(f"{words} failed: {result.failure.message}", fg="red"), err=True)
        elif ran or result.status == "canceled":
            click.echo(click.style(f"{words} {result.status}", dim=True), err=True)
        precondition = result.failure is not None and result.failure.category == "precondition"
        sealed_before = words != "seal-ree" and _sealed(invocation)
        if not drifted and not sealed_before and (ran or precondition) and (summary := _standing(invocation)):
            if result.status == "failed" and step is not None and (script := _script_to_fix(step)) is not None:
                summary = "\n".join([*summary.split("\n")[:-1], f"next: fix {script}, then ree update"])
            click.echo(summary, err=True)
    sys.exit(exit_code(result))


def exit_code(result: ActionResult) -> int:
    if result.status == "succeeded":
        return SUCCEEDED
    if result.status == "canceled":
        return CANCELED
    return REFUSED if result.failure and result.failure.category in _REFUSALS else FAILED


def refuse(invocation: Invocation, words: str, category: FailureCategory, message: str) -> NoReturn:
    finish(invocation, words, ActionResult.failed(category, message, origin="executor"))


def answer(invocation: Invocation, words: str, outputs: BaseModel | dict[str, Any], **kwargs: Any) -> NoReturn:
    data = outputs.model_dump(mode="json") if isinstance(outputs, BaseModel) else outputs
    finish(invocation, words, ActionResult(status="succeeded", outputs=data), **kwargs)


def _sealed(invocation: Invocation) -> bool:
    try:
        return ReeDirectory(invocation.layout()).read_ree().seal is not None
    except (NoReeError, FileNotFoundError):
        return False


def _script_to_fix(step: Command) -> str | None:
    scripts = "overlay/.ree"
    match step:
        case CheckWorkingEnvironmentCommand():
            return f"{scripts}/check_working_environment.sh"
        case BuildExperimentEnvironmentCommand():
            return f"{scripts}/build_experiment_environment.sh"
        case ActivateExperimentEnvironmentCommand():
            return f"{scripts}/activate_experiment_environment.sh"
        case RunExperimentCommand():
            name = step.args.experiment_name
            return f"{scripts}/experiments/{name}.sh (or {name}.verify.sh, if the verification failed)"
        case VerifyExperimentCommand():
            return f"{scripts}/experiments/{step.args.experiment_name}.verify.sh"
    return None


def _standing(invocation: Invocation) -> str | None:
    try:
        return render.standing(get_ree_status(invocation.layout()))
    except (NoReeError, FileNotFoundError):
        return None


def _layout_or_refuse(invocation: Invocation, words: str) -> ReeLayout:
    try:
        return invocation.layout()
    except NoReeError as exc:
        refuse(invocation, words, "precondition", str(exc))


class ReeGroup(click.Group):
    def resolve_command(
        self, ctx: click.Context, args: list[str]
    ) -> tuple[str | None, click.Command | None, list[str]]:
        name, command, rest = super().resolve_command(ctx, args)
        if name is not None and not isinstance(command, click.Group):
            groups = [each.info_name or "" for each in _lineage(ctx) if each.parent is not None]
            name_invocation([*groups, name])
        return name, command, rest

    def invoke(self, ctx: click.Context) -> Any:
        try:
            return super().invoke(ctx)
        except click.UsageError as exc:
            if not ctx.params.get("machine"):
                raise
            failed = ActionResult.failed("validation", exc.format_message(), origin="executor")
            click.echo(failed.model_dump_json())
            ctx.exit(REFUSED)


def _lineage(ctx: click.Context) -> list[click.Context]:
    return [*_lineage(ctx.parent), ctx] if ctx.parent is not None else [ctx]


_EPILOG = "\b\nExit status:\n" + "\n".join(f"  {code:>3}  {meaning}" for code, meaning in EXIT_CODES.items())


@click.group(
    cls=ReeGroup,
    context_settings={"help_option_names": ["-h", "--help"]},
    epilog=_EPILOG,
    help=(
        "repo2ree: author, run, seal and review reproducible execution environments (REEs).\n\nStart with `ree "
        "initialize-ree`, then `ree status` says where the REE stands and what to run next."
    ),
)
@click.option(
    "-C",
    "ree",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="The REE's directory; by default the nearest one at or above the current directory.",
)
@click.option(
    "--json",
    "machine",
    is_flag=True,
    help="Print the result as one JSON line on stdout, and the run's log as NDJSON on stderr.",
)
@click.option("--run-id", default=None, hidden=True, help="The run's id, which names its log in runs/.")
@click.option("--context", default=None, hidden=True, help="The run's invocation identity, as JSON.")
@click.option(
    "--result-file",
    type=click.Path(dir_okay=False, writable=True, path_type=Path),
    default=None,
    hidden=True,
    help="Also write the result, as --json prints it, to this file.",
)
@click.pass_context
def cli(
    ctx: click.Context,
    ree: Path | None,
    machine: bool,
    run_id: str | None,
    context: str | None,
    result_file: Path | None,
) -> None:
    ctx.obj = Invocation(
        ree=ree.resolve() if ree else None,
        machine=machine,
        run_id=run_id,
        context=ExecutionContext.model_validate_json(context) if context else None,
        result_file=result_file,
    )


def main() -> None:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(line_buffering=True)
    shutdown = setup_command_line_telemetry("repo2ree-cli", sys.stderr)
    take_up_tools()
    try:
        with invocation_span():
            cli()
    finally:
        shutdown()


@cli.group(
    REVIEW,
    cls=ReeGroup,
    help=(
        "Review a sealed REE: reproduce its steps in a review of their own and compare them with the "
        "author's.\n\n`ree review all` runs every step. A step names its review with --review-id; without it, "
        "`acquire-source` opens a\nnew review and the other steps continue the newest one."
    ),
)
def review() -> None: ...


Params = dict[str, Any]
Handler = Callable[[Invocation, tuple[str, ...], type[BaseModel], Spelling, Params], None]


def _args_of(command: type[BaseModel]) -> type[BaseModel]:
    return cast(type[BaseModel], command.model_fields["args"].annotation)


def _run_verb(
    invocation: Invocation,
    words: tuple[str, ...],
    command: type[BaseModel],
    spelling: Spelling,
    params: Params,
    **filled: Any,
) -> None:
    layout = _layout_or_refuse(invocation, " ".join(words))
    args = spelling.build(params, read_stdin(spelling.model), **filled)
    _run_and_finish(invocation, words, command.model_validate({"args": args}), layout)  # type: ignore[arg-type]


def _run_and_finish(
    invocation: Invocation,
    words: tuple[str, ...],
    cmd: Command,
    layout: ReeLayout,
    *,
    identity: tuple[ExecutionContext, str] | None = None,
) -> NoReturn:
    result = invocation.run(cmd, layout, identity=identity)
    finish(
        invocation,
        " ".join(words),
        result,
        render_with=lambda _outputs: _shown(outputs_of(str(cmd.operation), result), layout),
        ran=True,
        step=cmd,
    )


type _ReviewStepOutputs = (
    ReviewAcquireSourceOutputs
    | ReviewBuildExperimentEnvironmentOutputs
    | ReviewActivateExperimentEnvironmentOutputs
    | ReviewRunExperimentOutputs
    | ReviewVerifyExperimentOutputs
)


def _shown(outputs: BaseModel, layout: ReeLayout) -> str:
    match outputs:
        case (
            ReviewAcquireSourceOutputs()
            | ReviewBuildExperimentEnvironmentOutputs()
            | ReviewActivateExperimentEnvironmentOutputs()
            | ReviewRunExperimentOutputs()
            | ReviewVerifyExperimentOutputs()
        ):
            return _review_shown(outputs, layout)
        case AcquireSourceOutputs():
            return render.acquired(outputs, project_root(layout))
        case PatchReeDefinitionOutputs():
            return render.patched(outputs)
        case EvaluateOutputs():
            return render.evaluation(outputs)
        case LintScriptsOutputs():
            return render.linted(outputs)
        case RunnableOperationOutputs():
            return render.ran(outputs)
        case VerifyExperimentOutputs():
            return render.verified(outputs)
        case BuildExperimentEnvironmentOutputs():
            return render.built(outputs)
        case GenerateSbomOutputs():
            return render.sbom(outputs)
        case CrossCheckSbomOutputs():
            return render.cross_checked(outputs)
        case FreezeWorkingEnvironmentOutputs():
            return render.frozen(outputs)
        case SealOutputs():
            return render.sealed(outputs)
        case SignOutputs() | SignReviewOutputs():
            return render.signed(outputs)
        case LoadReeBundleOutputs():
            return render.loaded(outputs)
    return render.outputs(outputs.model_dump(mode="json"))


def _review_shown(outputs: _ReviewStepOutputs, layout: ReeLayout) -> str:
    record = next((item for item in load_reviews(layout).reviews if item.review_id == outputs.review_id), None)
    return render.review(record) if record is not None else outputs.review_id


def _acquire_source(
    invocation: Invocation, words: tuple[str, ...], command: type[BaseModel], spelling: Spelling, params: Params
) -> None:
    layout = _layout_or_refuse(invocation, " ".join(words))
    filled: dict[str, Any] = {}
    if params["archive"] is not None:
        filled = {**_staged(layout, params["archive"]), "mode": "upload"}
    elif params["origin_url"]:
        filled = {"mode": "download"}
    elif params["mode"] is None:
        raise click.UsageError(f"give {ARCHIVE_OPTION} PATH or --origin-url URL")
    args = spelling.build(params, None, **filled)
    _run_and_finish(invocation, words, AcquireSourceCommand.model_validate({"args": args}), layout)


def _load_bundle(
    invocation: Invocation, words: tuple[str, ...], command: type[BaseModel], spelling: Spelling, params: Params
) -> None:
    layout = _layout_or_refuse(invocation, " ".join(words))
    if params["archive"] is None and params["upload_token"] is None:
        raise click.UsageError(f"give {ARCHIVE_OPTION} PATH")
    filled = _staged(layout, params["archive"]) if params["archive"] is not None else {}
    args = spelling.build(params, None, **filled)
    _run_and_finish(invocation, words, LoadReeBundleCommand.model_validate({"args": args}), layout)


def _sign(
    invocation: Invocation, words: tuple[str, ...], command: type[BaseModel], spelling: Spelling, params: Params
) -> None:
    layout = _layout_or_refuse(invocation, " ".join(words))
    if params["bundle"] is not None:
        filled = _staged(layout, params["bundle"])
    elif params["upload_token"] is not None:
        filled = {}
    else:
        statement = (
            _review_statement(invocation, " ".join(words), layout, params["review_id"])
            if command is SignReviewCommand
            else _seal_statement(invocation, " ".join(words), layout, params)
        )
        filled = _staged_bytes(layout, _signed_here(invocation, " ".join(words), statement, params), SIGNED_HERE)
    args = spelling.build(params, None, **filled)
    signed = (SignReviewCommand if command is SignReviewCommand else SignReeCommand).model_validate({"args": args})
    _run_and_finish(invocation, words, signed, layout)


class _Statement(BaseModel):
    ree_name: str
    ree_digest: Digest
    predicate_type: str
    predicate: dict[str, Any] = {}


def _seal_statement(invocation: Invocation, words: str, layout: ReeLayout, params: Params) -> _Statement:
    ree = ReeDirectory(layout).read_ree()
    if ree.seal is None:
        refuse(invocation, words, "precondition", "only a sealed REE is signed: run `ree seal-ree` first")
    claim = params["claim"] or SignReeArgs.model_fields["claim"].default
    return _Statement(
        ree_name=ree.subject.definition.name, ree_digest=ree.seal.ree_digest, predicate_type=PREDICATE_TYPES[claim]
    )


def _review_statement(invocation: Invocation, words: str, layout: ReeLayout, review_id: str) -> _Statement:
    review = layout.review(review_id)
    record = read_review_record(review)
    if record is None:
        refuse(invocation, words, "precondition", f"no review {review_id}")
    return _Statement(
        ree_name=record.subject.name,
        ree_digest=record.subject.ree_digest,
        predicate_type=REVIEW_PREDICATE_TYPE,
        predicate=json.loads(review.metadata.read_bytes()),
    )


def _signed_here(invocation: Invocation, words: str, statement: _Statement, params: Params) -> bytes:
    click.echo(signing.PUBLIC_LOG_NOTICE, err=True)
    request = signing.SigningRequest(
        ree_name=statement.ree_name,
        ree_digest=statement.ree_digest,
        predicate_type=statement.predicate_type,
        predicate=statement.predicate,
        instance="staging" if params["staging"] else "production",
        trust_config=params["trust_config"],
        identity_token=params["identity_token"],
        out_of_band=params["out_of_band"],
    )
    try:
        return signing.sign_seal(request)
    except signing.SigningError as exc:
        refuse(invocation, words, exc.category, str(exc))


def _staged_bytes(layout: ReeLayout, content: bytes, name: str) -> dict[str, str]:
    token = uuid4().hex
    staged = layout.upload_staging_file(token)
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_bytes(content)
    return {"upload_token": token, "archive_name": name}


def _staged(layout: ReeLayout, archive: Path) -> dict[str, str]:
    token = uuid4().hex
    staged = layout.upload_staging_file(token)
    staged.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(archive, staged)
    return {"upload_token": token, "archive_name": archive.name}


def _script_path(word: str) -> str:
    if "/" in word:
        return word
    return resolve_target(TARGET.convert(word, None, None)).path


def _on_script(
    invocation: Invocation, words: tuple[str, ...], command: type[BaseModel], spelling: Spelling, params: Params
) -> None:
    try:
        path = _script_path(params["path"])
    except click.BadParameter as exc:
        refuse(invocation, " ".join(words), "validation", exc.message)
    _run_verb(invocation, words, command, spelling, {**params, "path": path})


def _define(
    invocation: Invocation, words: tuple[str, ...], command: type[BaseModel], spelling: Spelling, params: Params
) -> None:
    layout = _layout_or_refuse(invocation, " ".join(words))
    patch = _definition_patch(layout, params)
    if patch is None:
        _run_verb(invocation, words, command, spelling, params)
        return
    revision = str(revision_of(ReeDirectory(layout).read_ree()))
    args = spelling.build(params, json.dumps(patch).encode(), expected_version=revision)
    _run_and_finish(invocation, words, PatchReeDefinitionCommand.model_validate({"args": args}), layout)


_DEFINE_OPTIONS: list[click.Parameter] = [
    click.Option(["--name"], help="The REE's name."),
    click.Option(["--version", "catalog_version"], help="The REE's version, as its catalog entry gives it."),
    click.Option(["--description"], help="What the REE reproduces, in a sentence."),
    click.Option(["--website"], help="Where the work the REE reproduces is published."),
    click.Option(
        ["--architecture", "architectures"],
        multiple=True,
        type=click.Choice(get_args(Architecture)),
        help="A CPU architecture the REE runs on; repeated, and together they replace the REE's.",
    ),
    click.Option(["--cpus"], type=click.IntRange(min=1), help="The CPUs the REE needs at least."),
    click.Option(["--memory"], help="The memory the REE needs at least, as 16GiB, 512MiB or a number of bytes."),
    click.Option(["--free-disk"], help="The free disk space the REE needs at least, as 20GiB or a number of bytes."),
    click.Option(["--keyword", "keywords"], multiple=True, help="A keyword of the catalog entry; repeated."),
    click.Option(["--license"], help="The license the REE is published under, as an SPDX identifier (CC-BY-4.0)."),
    click.Option(
        ["--doi", "dois"],
        multiple=True,
        help="A DOI the REE is published under, as 10.<registrant>/<suffix>; repeated, and together they replace the "
        "catalog's: see reserve-doi.",
    ),
    click.Option(
        ["--contributor", "contributors"],
        multiple=True,
        help="A contributor, as NAME or NAME <ORCID>; repeated, and together they replace the catalog's.",
    ),
    click.Option(["--artifact-path"], help="Where the build leaves the experiment environment, in the workspace."),
    click.Option(["--launch/--no-launch", "launch"], default=None, help="Run every script through launch.sh, or not."),
    click.Option(
        ["--record-variable", "recorded_variables"],
        multiple=True,
        help=(
            "A variable whose value the author's runs record, beside the names of all the others; repeated, and "
            "together they replace the REE's. A reviewer records its value only by choosing to."
        ),
    ),
    click.Option(
        ["--turn-off-capture", "turned_off_captures"],
        multiple=True,
        type=click.Choice(CAPTURES),
        help=(
            "Something the author's runs would capture that they do not; repeated, and together they replace the "
            "REE's. Their receipts say it was turned off."
        ),
    ),
    click.Option(
        ["--turn-on-capture", "turned_on_captures"],
        multiple=True,
        type=click.Choice(OPT_IN_CAPTURES),
        help=(
            "Something off by default that the author's runs capture: file_access, every file their scripts open, "
            "at a cost on runs that open many; repeated, and together they replace the REE's."
        ),
    ),
    click.Option(
        ["--capture-everything"],
        is_flag=True,
        default=None,
        help="Turn every capture on, those off by default included.",
    ),
    click.Option(
        ["--default-captures"],
        is_flag=True,
        default=None,
        help="Capture what runs capture by default: everything but file_access.",
    ),
    click.Option(
        ["--experiment", "experiments"],
        multiple=True,
        help="Declare, or redeclare, the experiment NAME, or NAME=PATH[,PATH...] with the outputs it produces; a new "
        "one starts from default scripts. Repeated, it declares several.",
    ),
    click.Option(
        ["--output", "outputs"],
        multiple=True,
        help="A path the one --experiment produces, from the workspace root where its scripts run; repeated.",
    ),
    click.Option(["--remove-experiment"], multiple=True, help="Remove the experiment NAME from the definition."),
]
_DEFINE_FIELDS = (
    "name",
    "architectures",
    "cpus",
    "memory",
    "free_disk",
    "catalog_version",
    "description",
    "website",
    "keywords",
    "license",
    "dois",
    "contributors",
    "artifact_path",
    "launch",
    "recorded_variables",
    "turned_off_captures",
    "turned_on_captures",
    "capture_everything",
    "default_captures",
    "experiments",
    "outputs",
    "remove_experiment",
)


_CAPTURE_FLAGS = (
    ("--turn-off-capture", "turned_off_captures"),
    ("--turn-on-capture", "turned_on_captures"),
    ("--capture-everything", "capture_everything"),
    ("--default-captures", "default_captures"),
)


def _contributor(given: str) -> Contributor:
    found = re.fullmatch(r"\s*(.*?)\s*(?:<\s*([^<>]*?)\s*>)?\s*", given)
    if found is None or not found.group(1):
        raise click.BadParameter(f"a contributor is NAME or NAME <ORCID>: {given!r}", param_hint="--contributor")
    return Contributor(name=found.group(1), identifier=found.group(2) or "")


def _experiment(given: str) -> tuple[str, list[str]]:
    name, _, outputs = given.partition("=")
    if not name.strip():
        raise click.BadParameter(f"an experiment is NAME or NAME=PATH[,PATH...]: {given!r}", param_hint="--experiment")
    return name.strip(), [path.strip() for path in outputs.split(",") if path.strip()]


def _variable(given: str) -> str:
    try:
        return str(VariableName(given))
    except ValueError as exc:
        raise click.BadParameter(str(exc), param_hint="--record-variable") from exc


_UNITS = {"": 1, "B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3, "TiB": 1024**4}


def _size_in_bytes(flag: str, given: str | None) -> int | None:
    if given is None:
        return None
    match = re.fullmatch(r"\s*(\d+)\s*([KMGT]iB|B)?\s*", given)
    if match is None:
        raise click.BadParameter(f"{given!r} is not a size such as 16GiB, 512MiB or 1048576", param_hint=flag)
    return int(match.group(1)) * _UNITS[match.group(2) or ""]


def _definition_patch(layout: ReeLayout, params: Params) -> dict[str, Any] | None:
    if all(params[name] in (None, ()) for name in _DEFINE_FIELDS):
        return None
    chosen = [flag for flag, name in _CAPTURE_FLAGS if params[name]]
    if len(chosen) > 1 and ("--capture-everything" in chosen or "--default-captures" in chosen):
        raise click.UsageError(f"{' and '.join(chosen)} each say what runs capture: give one")
    named = [_experiment(given) for given in params["experiments"]]
    if params["outputs"]:
        if len(named) != 1 or named[0][1]:
            raise click.UsageError(
                "--output names a path of the one --experiment NAME it comes with; for several, give each as "
                "--experiment NAME=PATH[,PATH...]"
            )
        named = [(named[0][0], list(params["outputs"]))]
    current = ReeDirectory(layout).read_ree().subject.definition
    patch: dict[str, Any] = {}
    if params["name"] is not None:
        patch["name"] = params["name"]
    catalog = {
        "version": params["catalog_version"],
        "description": params["description"],
        "website": params["website"],
        "keywords": list(params["keywords"]) or None,
        "license": params["license"],
        "dois": list(params["dois"]) or None,
        "contributors": [_contributor(given).model_dump(mode="json") for given in params["contributors"]] or None,
    }
    if any(value is not None for value in catalog.values()):
        given = {key: value for key, value in catalog.items() if value is not None}
        patch["catalog"] = {**current.catalog.model_dump(mode="json"), **given}
    if params["artifact_path"] is not None:
        patch["experiment_environment"] = {"artifact_path": params["artifact_path"]}
    hardware = {
        "architectures": list(params["architectures"]) or None,
        "cpus": params["cpus"],
        "memory_bytes": _size_in_bytes("--memory", params["memory"]),
        "free_disk_bytes": _size_in_bytes("--free-disk", params["free_disk"]),
    }
    here = {"arm64": "aarch64", "amd64": "x86_64"}.get(platform.machine().lower(), platform.machine().lower())
    if params["architectures"] and here not in params["architectures"]:
        click.echo(
            click.style(
                f"this machine is {here}, which the REE does not run on as declared: its runs here will show the "
                "architecture need unmet",
                fg="yellow",
            ),
            err=True,
        )
    if any(value is not None for value in hardware.values()):
        declared = current.hardware_requirements.model_dump(mode="json") if current.hardware_requirements else {}
        patch["hardware_requirements"] = {**declared, **{k: v for k, v in hardware.items() if v is not None}}
    if params["launch"] is not None:
        patch["launch"] = {} if params["launch"] else None
    if params["recorded_variables"]:
        patch["recorded_variables"] = [_variable(name) for name in params["recorded_variables"]]
    if params["turned_off_captures"]:
        patch["turned_off_captures"] = list(params["turned_off_captures"])
    if params["turned_on_captures"]:
        patch["turned_on_captures"] = list(params["turned_on_captures"])
    if params["capture_everything"]:
        patch["turned_off_captures"] = None
        patch["turned_on_captures"] = list(OPT_IN_CAPTURES)
    if params["default_captures"]:
        patch["turned_off_captures"] = None
        patch["turned_on_captures"] = None
    if named or params["remove_experiment"]:
        removed = {*(name for name, _ in named), *params["remove_experiment"]}
        experiments = [
            {"name": item.name, "output_paths": [str(path) for path in item.output_paths]}
            for item in current.experiments
            if item.name not in removed
        ]
        experiments.extend({"name": name, "output_paths": outputs} for name, outputs in dict(named).items())
        patch["experiments"] = experiments
    return patch


def _infer(
    invocation: Invocation, words: tuple[str, ...], command: type[BaseModel], spelling: Spelling, params: Params
) -> None:
    joined = " ".join(words)
    layout = _layout_or_refuse(invocation, joined)
    if params["write"] and len(params["targets"]) != 1:
        raise click.UsageError("--write writes one script: give one --target")
    if params["rule"] and not params["write"]:
        raise click.UsageError("--rule picks the proposal --write writes")
    if not params["targets"]:
        params = {**params, "targets": _every_target(layout)}
    args = spelling.build(params, None)
    infer = SuggestScriptsCommand.model_validate({"args": args})
    inferred = invocation.run(infer, layout, identity=invocation.identity(1) if params["write"] else None)

    def shown(outputs: dict[str, Any]) -> str:
        report = InferenceReport.model_validate(outputs)
        return render.inference(
            report, {item.target.path: _overlay_text(layout, item.target.path) for item in report.results}
        )

    if not params["write"] or inferred.status != "succeeded":
        finish(invocation, joined, inferred, render_with=shown)
    [result] = InferenceReport.model_validate(inferred.outputs).results
    proposals = [
        candidate
        for candidate in result.candidates
        if candidate.body is not None and params["rule"] in (None, candidate.inference_rule)
    ]
    if not proposals:
        if not invocation.machine:
            click.echo(shown(inferred.outputs))
        rule = f" by rule {params['rule']}" if params["rule"] else ""
        refuse(invocation, joined, "precondition", f"inference proposes no script for {result.target.path}{rule}")
    chosen = proposals[0]
    content = cast(str, chosen.body)
    write = WriteScriptCommand(args=WriteScriptArgs(path=chosen.target.path, content=content))
    written = invocation.run(write, layout, identity=invocation.identity(2))
    if written.status != "succeeded":
        finish(invocation, joined, written, ran=True)
    outputs = ScriptWritten(path=chosen.target.path, rule=chosen.inference_rule, candidate_id=chosen.candidate_id)
    finish(
        invocation,
        joined,
        written.model_copy(update={"outputs": outputs.model_dump(mode="json")}),
        render_with=lambda _outputs: f"wrote {outputs.path} as rule {outputs.rule} proposes it",
        ran=True,
    )


def _every_target(layout: ReeLayout) -> tuple[ScriptTargetSelectorArg, ...]:
    experiments = [item.name for item in ReeDirectory(layout).read_ree().subject.definition.experiments]
    return tuple(
        ScriptTargetSelectorArg.model_validate({"kind": kind, "experiment_name": name})
        for kind in KINDS
        for name in (experiments if kind in EXPERIMENT_KINDS else [None])
    )


def _overlay_text(layout: ReeLayout, path: str) -> str | None:
    file = layout.overlay_file(path)
    try:
        return file.read_text(encoding="utf-8") if file.is_file() else None
    except UnicodeDecodeError:
        return None


def _seal(
    invocation: Invocation, words: tuple[str, ...], command: type[BaseModel], spelling: Spelling, params: Params
) -> None:
    layout = _layout_or_refuse(invocation, " ".join(words))
    if not _sealing_confirmed(invocation, layout):
        raise click.Abort
    _run_verb(invocation, words, command, spelling, params)


def _at_terminal() -> bool:
    return sys.stdin.isatty()


def _sealing_confirmed(invocation: Invocation, layout: ReeLayout) -> bool:
    if invocation.machine or not _at_terminal():
        return True
    steps = get_ree_steps(layout).steps
    open_steps = [step_name(step.key) for step in steps if step.key != "seal_ree" and step.status != "complete"]
    if open_steps:
        click.echo(f"Not complete: {', '.join(open_steps)}.", err=True)
    return click.confirm("Sealing freezes this REE: it takes no edit after it. Seal it?", err=True)


def _new_review_id() -> str:
    return f"review-{uuid4().hex[:12]}"


def _newest_review(invocation: Invocation, words: str, layout: ReeLayout) -> str:
    reviews = load_reviews(layout).reviews
    if not reviews:
        refuse(invocation, words, "precondition", "no review yet: open one with `ree review acquire-source`")
    return reviews[0].review_id


def _run_then_verify(
    invocation: Invocation, words: tuple[str, ...], command: type[BaseModel], spelling: Spelling, params: Params
) -> None:
    layout = _layout_or_refuse(invocation, " ".join(words))
    verify = params.pop("verify")
    ran = RunExperimentCommand.model_validate({"args": spelling.build(params, None)})
    if not verify:
        _run_and_finish(invocation, words, ran, layout)
    result = invocation.run(ran, layout)
    if result.status != "succeeded":
        finish(
            invocation,
            " ".join(words),
            result,
            render_with=lambda _outputs: _shown(outputs_of(str(ran.operation), result), layout),
            ran=True,
        )
    verifying = VerifyExperimentCommand.model_validate(
        {"args": {"experiment_name": ran.args.experiment_name, "again": ran.args.again}}
    )
    verify_words = (*VERBS[VerifyExperimentCommand], ran.args.experiment_name)
    if not invocation.machine:
        click.echo(_shown(outputs_of(str(ran.operation), result), layout), err=True)
        click.echo(click.style(f"ree {' '.join(verify_words)}", bold=True), err=True)
    _run_and_finish(invocation, verify_words, verifying, layout, identity=invocation.identity(2))


def _review_step(
    invocation: Invocation, words: tuple[str, ...], command: type[BaseModel], spelling: Spelling, params: Params
) -> None:
    layout = _layout_or_refuse(invocation, " ".join(words))
    if params["review_id"] is None:
        opening = command is ReviewAcquireSourceCommand
        params = {
            **params,
            "review_id": _new_review_id() if opening else _newest_review(invocation, " ".join(words), layout),
        }
    _run_verb(invocation, words, command, spelling, params)


_HANDLERS: dict[type[BaseModel], Handler] = {
    AcquireSourceCommand: _acquire_source,
    LoadReeBundleCommand: _load_bundle,
    WriteScriptCommand: _on_script,
    PatchReeDefinitionCommand: _define,
    SuggestScriptsCommand: _infer,
    SealReeCommand: _seal,
    SignReeCommand: _sign,
    SignReviewCommand: _sign,
    ReviewAcquireSourceCommand: _review_step,
    ReviewBuildExperimentEnvironmentCommand: _review_step,
    ReviewActivateExperimentEnvironmentCommand: _review_step,
    ReviewRunExperimentCommand: _review_step,
    ReviewVerifyExperimentCommand: _review_step,
    RunExperimentCommand: _run_then_verify,
}
_REVIEW_ID = ("review_id",)
_OPTIONAL: dict[type[BaseModel], tuple[str, ...]] = {
    AcquireSourceCommand: ("mode",),
    LoadReeBundleCommand: ("upload_token", "archive_name"),
    SignReeCommand: ("upload_token", "archive_name"),
    SignReviewCommand: ("upload_token", "archive_name"),
    ReviewAcquireSourceCommand: _REVIEW_ID,
    ReviewBuildExperimentEnvironmentCommand: _REVIEW_ID,
    ReviewActivateExperimentEnvironmentCommand: _REVIEW_ID,
    ReviewRunExperimentCommand: _REVIEW_ID,
    ReviewVerifyExperimentCommand: _REVIEW_ID,
}
_STAGED = ("upload_token", "archive_name")
_HIDDEN: dict[type[BaseModel], tuple[str, ...]] = {
    AcquireSourceCommand: _STAGED,
    LoadReeBundleCommand: _STAGED,
    SignReeCommand: _STAGED,
    SignReviewCommand: _STAGED,
}


def _local_file(context: click.Context, parameter: click.Parameter, given: str | None) -> Path | None:
    if given is None:
        return None
    path = Path(unquote(urlsplit(given).path)) if given.startswith("file://") else Path(given)
    if not path.is_file():
        raise click.BadParameter(f"{given} is no file on this machine", context, parameter)
    return path


_ARCHIVE = click.Option(
    [ARCHIVE_OPTION, "archive"],
    callback=_local_file,
    help="An archive on this machine, a path or file:// URL; the REE keeps a copy.",
)
_SIGNING: list[click.Parameter] = [
    click.Option(
        [BUNDLE_OPTION, "bundle"],
        type=click.Path(dir_okay=False, exists=True, path_type=Path),
        help="A Sigstore bundle signed elsewhere, to add instead of signing here.",
    ),
    click.Option(
        ["--identity-token", "identity_token"],
        envvar="SIGSTORE_IDENTITY_TOKEN",
        default=None,
        help="An OIDC token to sign under, in place of signing in; read from SIGSTORE_IDENTITY_TOKEN.",
    ),
    click.Option(
        ["--out-of-band", "out_of_band"],
        is_flag=True,
        help="Sign in by pasting a code from the browser, where no browser can reach this machine.",
    ),
    click.Option(["--staging"], is_flag=True, help="Sign with Sigstore's staging instance, for trying it out."),
    click.Option(
        ["--trust-config", "trust_config"],
        type=click.Path(dir_okay=False, exists=True, path_type=Path),
        default=None,
        help="A Sigstore client trust configuration naming other services, such as a local stack.",
    ),
]
_EXTRA: dict[type[BaseModel], list[click.Parameter]] = {
    AcquireSourceCommand: [_ARCHIVE],
    LoadReeBundleCommand: [_ARCHIVE],
    SignReeCommand: _SIGNING,
    SignReviewCommand: _SIGNING,
    PatchReeDefinitionCommand: _DEFINE_OPTIONS,
    RunExperimentCommand: [
        click.Option(
            ["--verify/--no-verify", "verify"],
            default=True,
            help="Verify the outputs once the run keeps them, as `ree verify-experiment` does; on by default.",
        )
    ],
    SuggestScriptsCommand: [
        click.Option(["--write"], is_flag=True, help="Write the proposed script, for one --target."),
        click.Option(["--rule"], default=None, help="With --write, the rule whose proposal to write."),
    ],
}
_MORE: dict[type[BaseModel], str] = {
    WriteScriptCommand: (
        "Editing the file in overlay/.ree/ does the same: the next command records the edit. SCRIPT is the "
        "script's KIND, or KIND:EXPERIMENT for an experiment's run or verify script, or its path in the REE. The "
        "file is read on stdin: `ree write-script build_experiment_environment < build.sh`, "
        "`ree write-script experiment_run:hello < run.sh`, `ree write-script .ree/requirements.lock < lock.txt`."
    ),
    RemoveFileCommand: (
        "Deleting the file from overlay/.ree/ does the same: the next command records the removal. "
        "`ree remove-file .ree/requirements.lock`."
    ),
    PatchReeDefinitionCommand: (
        "Give the options for the common fields, or pipe a JSON patch of the definition's top-level fields on stdin."
    ),
    SuggestScriptsCommand: (
        "Shows each proposal against the script as it is written. Without --target, proposes every script."
    ),
    SignReeCommand: (
        "Signs the seal's digest with Sigstore: you sign in with your OIDC identity (a browser opens, or use "
        "--out-of-band), and your identity is logged publicly in Sigstore's transparency log. A CI job's own token "
        "is used where there is one. With --bundle, adds a bundle signed elsewhere instead. The REE keeps the "
        "signature beside what the seal covers."
    ),
    SignReviewCommand: (
        "Signs the review with Sigstore, as sign-ree signs the seal: the signed statement names the reviewed seal "
        "and carries the review's record, so the one bundle is the review, signed, for anyone to check. Only a "
        "review of a sealed REE that is not running is signed, and a signed review changes no more."
    ),
}


def _operation(command: type[BaseModel]) -> str:
    return str(command.model_fields["operation"].default)


_THEN: dict[type[BaseModel], type[BaseModel]] = {
    SuggestScriptsCommand: WriteScriptCommand,
    RunExperimentCommand: VerifyExperimentCommand,
}


def _operations(command: type[BaseModel]) -> tuple[str, ...]:
    then = _THEN.get(command)
    return (_operation(command),) if then is None else (_operation(command), _operation(then))


def _command_outputs(command: type[BaseModel], operation: str) -> Any:
    if command is SuggestScriptsCommand:
        return OUTPUTS[operation] | ScriptWritten
    if (then := _THEN.get(command)) is not None:
        return OUTPUTS[operation] | OUTPUTS[_operation(then)]
    return OUTPUTS[operation]


def _verb_command(command: type[BaseModel], words: tuple[str, ...]) -> click.Command:
    spelling = Spelling(_args_of(command), optional=_OPTIONAL.get(command, ()), hidden=_HIDDEN.get(command, ()))
    handler = _HANDLERS.get(command, _run_verb)

    def callback(**params: Any) -> None:
        handler(_invocation(), words, command, spelling, params)

    operation = str(command.model_fields["operation"].default)
    summary = SUMMARIES[command]
    return ReeCommand(
        words[-1],
        callback=callback,
        params=[*_EXTRA.get(command, []), *spelling.params],
        help=f"{summary}.\n\n{_MORE[command]}" if command in _MORE else summary,
        short_help=summary,
        words=words,
        outputs=_command_outputs(command, operation),
        spelling=spelling,
        runs=True,
        operations=_operations(command),
    )


for _command, _words in VERBS.items():
    (review if _words[0] == REVIEW else cli).add_command(_verb_command(_command, _words))


@review.command(
    "all",
    cls=ReeCommand,
    words=(REVIEW, "all"),
    outputs=ReviewRun,
    runs=True,
    operations=(
        "review_acquire_source",
        "review_build_experiment_environment",
        "review_activate_experiment_environment",
        "review_run_experiment",
        "review_verify_experiment",
    ),
    params=Spelling(ReviewAcquireSourceArgs, optional=_REVIEW_ID).params,
    help=(
        "Review every step: the source, the experiment environment, the activation, and each experiment, run and "
        "then verified.\n\nStops at the first step that does not succeed. --basis applies to the source and the build."
    ),
)
def review_all(**params: Any) -> None:
    invocation = _invocation()
    words = "review all"
    layout = _layout_or_refuse(invocation, words)
    opened = cast(
        ReviewAcquireSourceArgs,
        Spelling(ReviewAcquireSourceArgs, optional=_REVIEW_ID).build(params, None, review_id=_new_review_id()),
    )
    review_id = opened.review_id
    experiments = [item.name for item in ReeDirectory(layout).read_ree().subject.definition.experiments]
    commands: list[tuple[list[str], Command]] = [
        ([*VERBS[ReviewAcquireSourceCommand]], ReviewAcquireSourceCommand(args=opened)),
        (
            [*VERBS[ReviewBuildExperimentEnvironmentCommand]],
            ReviewBuildExperimentEnvironmentCommand.model_validate(
                {"args": {"review_id": review_id, "basis": opened.basis}}
            ),
        ),
        (
            [*VERBS[ReviewActivateExperimentEnvironmentCommand]],
            ReviewActivateExperimentEnvironmentCommand.model_validate({"args": {"review_id": review_id}}),
        ),
        *(
            step
            for name in experiments
            for step in (
                (
                    [*VERBS[ReviewRunExperimentCommand], name],
                    ReviewRunExperimentCommand.model_validate(
                        {"args": {"review_id": review_id, "experiment_name": name}}
                    ),
                ),
                (
                    [*VERBS[ReviewVerifyExperimentCommand], name],
                    ReviewVerifyExperimentCommand.model_validate(
                        {"args": {"review_id": review_id, "experiment_name": name}}
                    ),
                ),
            )
        ),
    ]
    steps: list[StepRun] = []
    last = ActionResult(status="succeeded")
    for number, (step_words, cmd) in enumerate(commands, start=1):
        if not invocation.machine:
            click.echo(click.style(f"ree {' '.join(step_words)}", bold=True), err=True)
        identity = invocation.identity(number)
        last = invocation.run(cmd, layout, identity=identity)
        run_id = identity[1]
        steps.append(StepRun(words=step_words, run_id=run_id, status=last.status))
        if last.status != "succeeded":
            break
    record = next((item for item in load_reviews(layout).reviews if item.review_id == review_id), None)
    outputs = ReviewRun(review_id=review_id, steps=steps, review=record)
    finish(
        invocation,
        words,
        last.model_copy(update={"outputs": outputs.model_dump(mode="json")}),
        render_with=lambda _outputs: render.review(record) if record else review_id,
        ran=True,
    )


_Planned = tuple[list[str], Command, bool]


def _due(step: StepAudit) -> bool:
    return step.evidence in ("missing", "stale")


def _next_due(report: ReeStatusReport, tried: set[str]) -> _Planned | None:
    audit = report.audit
    planned: list[_Planned] = [
        (["check-working-environment"], CheckWorkingEnvironmentCommand.model_validate({"args": {}}), False),
        (["evaluate-reproducibility"], EvaluateReproducibilityCommand.model_validate({"args": {}}), False),
        (["build-experiment-environment"], BuildExperimentEnvironmentCommand.model_validate({"args": {}}), False),
        (
            ["activate-experiment-environment"],
            ActivateExperimentEnvironmentCommand.model_validate({"args": {}}),
            False,
        ),
    ]
    due = {
        "check-working-environment": _due(audit.check_working_environment),
        "evaluate-reproducibility": _due(audit.evaluate_reproducibility),
        "build-experiment-environment": _due(audit.build_experiment_environment),
        "activate-experiment-environment": _due(audit.activate_experiment_environment),
    }
    for experiment in audit.experiments:
        name = experiment.name
        if _due(experiment.run):
            due[f"run-experiment {name}"] = True
            planned.append(
                (
                    ["run-experiment", name],
                    RunExperimentCommand.model_validate({"args": {"experiment_name": name}}),
                    False,
                )
            )
        elif _due(experiment.verify):
            due[f"verify-experiment {name}"] = True
            planned.append(
                (
                    ["verify-experiment", name],
                    VerifyExperimentCommand.model_validate({"args": {"experiment_name": name}}),
                    False,
                )
            )
    if audit.build_experiment_environment.evidence == "current":
        due["generate-sbom"] = _due(audit.generate_sbom)
        planned.append((["generate-sbom"], GenerateSbomCommand.model_validate({"args": {}}), True))
    if audit.generate_sbom.evidence == "current" and audit.evaluate_reproducibility.evidence == "current":
        due["cross-check-sbom"] = _due(audit.cross_check_sbom)
        planned.append((["cross-check-sbom"], CrossCheckSbomCommand.model_validate({"args": {}}), True))
    return next(
        (step for step in planned if due.get(" ".join(step[0])) and " ".join(step[0]) not in tried),
        None,
    )


@cli.command(
    "update",
    cls=ReeCommand,
    words=("update",),
    outputs=Updated,
    runs=True,
    operations=(
        "check_working_environment",
        "evaluate_reproducibility",
        "build_experiment_environment",
        "activate_experiment_environment",
        "run_experiment",
        "verify_experiment",
        "generate_sbom",
        "cross_check_sbom",
    ),
    help=(
        "Bring the REE up to date: run, in order, every step whose evidence is missing or stale, each experiment "
        "run and then verified.\n\nStops at the first step that fails. The SBOM steps are optional: when one fails, "
        "update says why and goes on. Acquiring the source, declaring the REE and sealing it stay yours."
    ),
)
def update_cmd() -> None:
    invocation = _invocation()
    words = "update"
    layout = _layout_or_refuse(invocation, words)
    if ReeDirectory(layout).read_ree().seal is not None:
        refuse(invocation, words, "precondition", "a sealed REE takes no further step")
    steps: list[StepRun] = []
    passed_over: list[str] = []
    tried: set[str] = set()
    last = ActionResult(status="succeeded")
    failed_step: Command | None = None
    if (
        unrecorded := record_authored_edits(layout, emit=invocation.sink(), run_id=invocation.identity()[1])
    ) is not None:
        finish(invocation, words, unrecorded, ran=True)
    while (planned := _next_due(get_ree_status(layout), tried)) is not None:
        step_words, cmd, optional = planned
        tried.add(" ".join(step_words))
        if not invocation.machine:
            click.echo(click.style(f"ree {' '.join(step_words)}", bold=True), err=True)
        identity = invocation.identity(len(steps) + 1)
        result = invocation.run(cmd, layout, identity=identity)
        steps.append(StepRun(words=step_words, run_id=identity[1], status=result.status))
        if result.status == "succeeded":
            if not invocation.machine and result.outputs:
                click.echo(_shown(outputs_of(str(cmd.operation), result), layout))
            continue
        if optional and result.status == "failed":
            why = result.failure.message if result.failure else "it failed"
            passed_over.append(f"{' '.join(step_words)}: {why}")
            if not invocation.machine:
                click.echo(click.style(f"{' '.join(step_words)} is optional, so update goes on", dim=True), err=True)
            continue
        last = result
        failed_step = cmd
        break
    outputs = Updated(steps=steps, passed_over=passed_over)
    finish(
        invocation,
        words,
        last.model_copy(update={"outputs": outputs.model_dump(mode="json")}),
        render_with=lambda _outputs: render.updated(outputs),
        ran=True,
        step=failed_step,
    )


READ_HELP: dict[type[BaseModel], str] = {
    InitRee: "Create an REE here (or at -C) and capture its first version; again, it keeps what is there.",
    ManifestQuery: "Print the REE's record (ree.json).",
    ShowQuery: "Print the REE as a document: its definition, evidence, audit, steps and files.",
    ReviewsQuery: "Print the REE's reviews, newest first.",
    LogQuery: "Print every attempt recorded in the REE's history and its reviews'.",
    CatQuery: "Write the bytes of PATH, a file anywhere in the REE, to stdout.",
    BundleQuery: "Write the REE's portable bundle, with its histories, to stdout.",
    TemplatesQuery: "Print the starter templates for the REE's scripts and where each script belongs.",
    LintDraftQuery: "Check the unsaved script on stdin as the REE's KIND script, by the checks that run no process.",
}


def _read_command(
    model: type[BaseModel],
    answer_read: Callable[[Invocation, BaseModel], None],
    *,
    hidden: bool = False,
    optional: tuple[str, ...] = (),
) -> click.Command:
    spelling = Spelling(model, optional=optional)

    def callback(**params: Any) -> None:
        invocation = _invocation()
        stdin = read_stdin(model)
        answer_read(invocation, spelling.build(params, stdin, **_filled(model, invocation)))

    summary = READ_HELP[model]
    return ReeCommand(
        verb_of(model),
        callback=callback,
        params=spelling.params,
        help=summary,
        short_help=summary.split("\n")[0],
        hidden=hidden,
        words=(verb_of(model),),
        outputs=REPLIES.get(model, Initialized if model is InitRee else None),
        spelling=spelling,
        stdout="bytes" if model in (CatQuery, BundleQuery) else "result",
        operations=("initialize_ree",) if model is InitRee else (),
    )


def _filled(model: type[BaseModel], invocation: Invocation) -> dict[str, Any]:
    if model is InitRee:
        return {"name": (invocation.ree or Path.cwd()).name}
    return {}


def _init(invocation: Invocation, read: BaseModel) -> None:
    root = invocation.ree or Path.cwd()
    try:
        result = initialize_ree(ReeLayout(root=root), name=cast(InitRee, read).name)
    except HistoryCaptureError as exc:
        refuse(invocation, verb_of(InitRee), "precondition", str(exc))
    initialized = Initialized(root=str(root), state=result.status, snapshot_id=result.snapshot_id)
    answer(
        invocation,
        verb_of(InitRee),
        initialized,
        render_with=lambda _outputs: (
            f"{result.status.replace('_', ' ')} {root}\n"
            "its scripts are yours to edit, in overlay/.ree/: they start from templates for a Python venv "
            "(ree templates lists the others)\nnext: ree status"
        ),
    )


def _reading(
    words: str,
    read: Callable[[ReeLayout, BaseModel], BaseModel | dict[str, Any]],
    render_with: Callable[[dict[str, Any]], str] | None = None,
) -> Callable[[Invocation, BaseModel], None]:
    def answer_read(invocation: Invocation, query: BaseModel) -> None:
        layout = _layout_or_refuse(invocation, words)
        try:
            found = read(layout, query)
        except FileNotFoundError as exc:
            refuse(invocation, words, "precondition", str(exc))
        answer(invocation, words, found, render_with=render_with)

    return answer_read


def _bytes(words: str, write: Callable[[ReeLayout, BaseModel], None]) -> Callable[[Invocation, BaseModel], None]:
    def answer_read(invocation: Invocation, query: BaseModel) -> None:
        layout = _layout_or_refuse(invocation, words)
        try:
            write(layout, query)
        except FileNotFoundError as exc:
            refuse(invocation, words, "validation", f"not found: {exc}")
        except BundleRefusedError as exc:
            refused = ActionResult.failed("precondition", str(exc), origin="core", details={"code": "drift"})
            finish(invocation, words, refused)
        except (ValueError, RuntimeError) as exc:
            refuse(invocation, words, "validation", str(exc))

    return answer_read


def _write_bundle(layout: ReeLayout, _query: BaseModel) -> None:
    with materialized_ree_download(layout) as path, path.open("rb") as archive:
        shutil.copyfileobj(archive, sys.stdout.buffer, length=1024 * 1024)


def _write_file(layout: ReeLayout, query: BaseModel) -> None:
    path = cast(CatQuery, query).path
    try:
        data = read_ree_file_bytes(layout, path)
    except FileNotFoundError as exc:
        raise FileNotFoundError(path) from exc
    sys.stdout.buffer.write(data)


def _lint_draft(invocation: Invocation, read: BaseModel) -> None:
    query = cast(LintDraftQuery, read)
    report = lint_script(
        resolve_target(query.target), query.source, run=run_tool, declarations=query.declarations, tiers=CONTRACT_ONLY
    )
    answer(invocation, "lint-draft", report)


def _templates(invocation: Invocation, read: BaseModel) -> None:
    catalog = script_template_catalog()
    key = cast(TemplatesQuery, read).key
    if key is None:
        shown = render.templates(catalog)
    elif key in KINDS:
        section = catalog.of(key)
        shown = "\n".join(f"{key}:{entry.key:<20} {entry.label}: {entry.description}" for entry in section.templates)
    else:
        entries = {f"{kind}:{entry.key}": entry for kind in KINDS for entry in catalog.of(kind).templates}
        matching = [spelled for spelled in entries if key in (spelled, spelled.split(":")[1])]
        if len(matching) != 1:
            why = "names several templates" if matching else "is no template"
            raise click.BadParameter(f"{key!r} {why}; one of {', '.join(entries)}", param_hint="KEY")
        shown = entries[matching[0]].body.removesuffix("\n")
    answer(invocation, "templates", catalog, render_with=lambda _outputs: shown)


_READS: list[click.Command] = [
    _read_command(InitRee, _init, optional=("name",)),
    _read_command(
        ShowQuery,
        _reading(
            "show",
            lambda layout, query: get_ree_document(layout, include_content=not cast(ShowQuery, query).summary),
            lambda outputs: render.document(WorkbenchReeDocument.model_validate(outputs)),
        ),
    ),
    _read_command(
        ReviewsQuery,
        _reading(
            "reviews",
            lambda layout, _query: load_reviews(layout),
            lambda outputs: render.reviews(ReviewSet.model_validate(outputs)),
        ),
    ),
    _read_command(
        LogQuery,
        _reading(
            "log",
            lambda layout, _query: read_operation_history(layout),
            lambda outputs: render.history(OperationHistory.model_validate(outputs)),
        ),
    ),
    _read_command(
        ManifestQuery,
        _reading("manifest", lambda layout, _query: ReeDirectory(layout).read_manifest_json()),
        hidden=True,
    ),
    _read_command(CatQuery, _bytes("cat", _write_file)),
    _read_command(BundleQuery, _bytes("bundle", _write_bundle)),
    _read_command(TemplatesQuery, _templates),
    _read_command(LintDraftQuery, _lint_draft, hidden=True),
]
for _read in _READS:
    cli.add_command(_read)


@cli.command(
    "status",
    cls=ReeCommand,
    words=("status",),
    outputs=ReeStatusReport,
    help="Show where the REE stands: each step, its evidence, and what to run next.",
)
def status_cmd() -> None:
    invocation = _invocation()
    layout = _layout_or_refuse(invocation, "status")
    report = get_ree_status(layout)
    answer(
        invocation, "status", report, render_with=lambda outputs: render.status(type(report).model_validate(outputs))
    )


@cli.command(
    "verify-signatures",
    cls=ReeCommand,
    words=("verify-signatures",),
    outputs=SignatureVerifications,
    help=(
        "Verify the sealed REE's signatures, or a review's, with Sigstore, under a policy of whose signature "
        "counts.\n\nEach signature is held to what the REE says of it (the seal it names, its claim, a review's "
        "record), then to\nSigstore (the chain to the trust root, the transparency log, the key that signed), then to "
        "the policy. Nothing is\nwritten. Every signature is reported; the command fails unless there is one and each "
        "is verified."
    ),
)
@click.option("--review-id", default=None, help="Verify this review's signature, not the REE's own.")
@click.option(
    "--policy",
    "policy_file",
    type=click.Path(dir_okay=False, exists=True, path_type=Path),
    default=None,
    help="A verification policy (JSON): the trust root, and whose signature counts for each claim.",
)
@click.option("--identity", default=None, help="The one signer whose signature counts, for every claim; with --issuer.")
@click.option("--issuer", default=None, help="The OIDC issuer that proves --identity.")
@click.option("--staging", is_flag=True, help="Hold signatures to Sigstore's staging instance's trust root.")
@click.option(
    "--trust-config",
    "trust_config",
    type=click.Path(dir_okay=False, exists=True, path_type=Path),
    default=None,
    help="A Sigstore client trust configuration naming another trust root, such as a local stack's.",
)
def verify_signatures_cmd(
    review_id: str | None,
    policy_file: Path | None,
    identity: str | None,
    issuer: str | None,
    staging: bool,
    trust_config: Path | None,
) -> None:
    invocation = _invocation()
    words = "verify-signatures"
    layout = _layout_or_refuse(invocation, words)
    if policy_file is not None and (identity or issuer):
        refuse(invocation, words, "validation", "give a --policy, or one --identity with its --issuer, not both")
    if (identity is None) != (issuer is None):
        refuse(invocation, words, "validation", "give --identity with the --issuer that proves it")
    if policy_file is not None:
        policy = VerificationPolicy.model_validate_json(policy_file.read_text(encoding="utf-8"))
    else:
        signer = (Signer(identity=identity, issuer=issuer),) if identity and issuer else ()
        policy = VerificationPolicy(signers=dict.fromkeys(("author_approval", "review"), signer) if signer else {})
    if staging:
        policy = policy.model_copy(update={"trust": "staging"})
    record: JsonValue | None = None
    if review_id is not None:
        review = layout.review(review_id)
        reviewed = read_review_record(review)
        if reviewed is None:
            refuse(invocation, words, "precondition", f"no review {review_id}")
        seal = reviewed.subject.ree_digest
        record = json.loads(review.metadata.read_bytes())
        claim: VerifiedClaim = "review"
        found: list[tuple[str, Path, VerifiedClaim | None]] = [
            (review_signature_path(), review.root / review_signature_path(), claim)
        ]
    else:
        sealed = ReeDirectory(layout).read_ree().seal
        if sealed is None:
            refuse(invocation, words, "precondition", "only a sealed REE is signed: run `ree seal-ree` first")
        seal = sealed.ree_digest
        found = [
            (path.relative_to(layout.root).as_posix(), path, _claim_named(path.name))
            for path in sorted((layout.root / SIGNATURES).glob(f"*{SIGNATURE_SUFFIX}"))
        ]
    try:
        verified = tuple(
            signing.verify_signature(
                path.read_bytes(),
                path=name,
                claim=claim,
                seal=seal,
                record=record,
                policy=policy,
                trust_config=trust_config,
            )
            for name, path, claim in found
            if path.is_file()
        )
    except ModuleNotFoundError:
        refuse(invocation, words, "precondition", "this ree has no Sigstore client to verify with")
    report = SignatureVerifications(ree_digest=seal, review_id=review_id, policy=policy, signatures=verified)
    outputs = report.model_dump(mode="json")
    unverified = [item for item in verified if item.outcome != "verified"]
    if not verified or unverified:
        message = (
            "nothing here is signed"
            if not verified
            else "; ".join(f"{item.path} is {item.outcome}: {item.reason}" for item in unverified)
        )
        finish(invocation, words, ActionResult.failed("validation", message, origin="executor", outputs=outputs))
    answer(invocation, words, report, render_with=lambda _outputs: render.verifications(report))


_ARCHIVES: tuple[Archive, ...] = ("zenodo", "dataverse")
_ARCHIVE_SERVERS: dict[Archive, str | None] = {"zenodo": "https://zenodo.org", "dataverse": None}


def _archive_options(command: Callable[..., None]) -> Callable[..., None]:
    options = (
        click.option("--to", "archive", type=click.Choice(_ARCHIVES), required=True, help="The archive."),
        click.option(
            "--server",
            default=None,
            help=(
                "The archive's address: a Dataverse installation's, or for zenodo another InvenioRDM's, "
                "such as Zenodo's sandbox. Zenodo's own by default."
            ),
        ),
        click.option(
            "--token-file",
            type=click.Path(dir_okay=False, exists=True, path_type=Path),
            required=True,
            help="A file holding the archive's API token, which ree never writes down.",
        ),
        click.option("--collection", default=None, help="The Dataverse collection the dataset goes in."),
        click.option("--contact-email", default=None, help="Who a Dataverse dataset names to contact."),
        click.option("--subject", default="Other", show_default=True, help="A Dataverse dataset's subject."),
    )
    for option in reversed(options):
        command = option(command)
    return command


def _archive_target(invocation: Invocation, words: str, params: dict[str, Any]) -> ArchiveTarget:
    archive: Archive = params["archive"]
    server = params["server"] or _ARCHIVE_SERVERS[archive]
    if server is None:
        refuse(invocation, words, "validation", f"a {archive} deposit names the --server it goes to")
    token = cast(Path, params["token_file"]).read_text(encoding="utf-8").strip()
    if not token:
        refuse(invocation, words, "validation", f"{params['token_file']} holds no token")
    return ArchiveTarget(
        archive=archive,
        server=server,
        token=token,
        collection=params["collection"],
        contact_email=params["contact_email"],
        subject=params["subject"],
    )


@cli.command(
    "reserve-doi",
    cls=ReeCommand,
    words=("reserve-doi",),
    outputs=DoiReservation,
    runs=True,
    operations=("patch_ree_definition",),
    help=(
        "Reserve a DOI for the REE in an archive's new draft, and add it to the DOIs the REE's catalog declares."
        "\n\nOnly a draft REE reserves one, and one in each archive: the seal then covers the DOIs, and the signature "
        "vouches for them.\n`ree deposit` later puts the sealed REE's bundle in each archive's draft. A DOI resolves "
        "once its archive publishes the record."
    ),
)
@_archive_options
def reserve_doi_cmd(**params: Any) -> None:
    invocation = _invocation()
    words = "reserve-doi"
    layout = _layout_or_refuse(invocation, words)
    ree = ReeDirectory(layout).read_ree()
    if ree.seal is not None:
        refuse(
            invocation,
            words,
            "precondition",
            "a sealed REE declares no more: `ree deposit` opens a draft of its own for it",
        )
    catalog = ree.subject.definition.catalog
    target = _archive_target(invocation, words, params)
    try:
        draft = reserve_doi(archive_client(target), target.archive, ree.subject.definition)
    except ArchiveError as exc:
        refuse(invocation, words, exc.category, str(exc))
    patch = {"catalog": catalog.model_dump(mode="json") | {"dois": [*map(str, catalog.dois), str(draft.doi)]}}
    declared = invocation.run(
        PatchReeDefinitionCommand(args=PatchReeDefinitionArgs(patch=patch, expected_version=str(revision_of(ree)))),
        layout,
    )
    if declared.status != "succeeded":
        failure = declared.failure
        message = failure.message if failure else declared.status
        finish(
            invocation,
            words,
            ActionResult.failed(
                failure.category if failure else "execution",
                f"{target.archive} reserved {draft.doi} ({draft.record_url}), "
                f"but the REE did not declare it: {message}",
                origin="executor",
            ),
        )
    reservation = DoiReservation(archive=target.archive, doi=draft.doi, record_url=draft.record_url)
    answer(invocation, words, reservation, render_with=lambda _outputs: render.reservation(reservation))


@cli.command(
    "deposit",
    cls=ReeCommand,
    words=("deposit",),
    outputs=DepositReport,
    help=(
        "Put the sealed, signed REE's bundle in an archive, as a draft unless --publish.\n\nThe bundle goes in the "
        "draft of the DOI the REE declares in that archive (see reserve-doi), or of --doi, or in a new draft\nwhen "
        "the REE declares none. The record names the REE by its seal's digest, and the archive's checksum of the "
        "bundle\nmust be the one sent. Nothing in the REE changes. Publishing cannot be undone."
    ),
)
@_archive_options
@click.option("--doi", default=None, help="Deposit in the draft this DOI names, one a deposit opened before.")
@click.option("--publish", is_flag=True, help="Publish the record once it holds the bundle.")
def deposit_cmd(doi: str | None, publish: bool, **params: Any) -> None:
    invocation = _invocation()
    words = "deposit"
    layout = _layout_or_refuse(invocation, words)
    ree = ReeDirectory(layout).read_ree()
    if ree.seal is None:
        refuse(invocation, words, "precondition", "only a sealed REE is deposited: run `ree seal-ree` first")
    if not any((layout.root / SIGNATURES).glob(f"*{SIGNATURE_SUFFIX}")):
        refuse(invocation, words, "precondition", "only a signed REE is deposited: run `ree sign-ree` first")
    try:
        named = Doi(doi) if doi is not None else None
    except ValueError as exc:
        refuse(invocation, words, "validation", str(exc))
    target = _archive_target(invocation, words, params)
    sink = invocation.sink()
    try:
        with materialized_ree_download(layout) as bundle:
            deposited = deposit_bundle(
                archive_client(target),
                target.archive,
                ree,
                bundle,
                doi=named,
                publish=publish,
                say=lambda message: sink("system", "info", message),
            )
    except BundleRefusedError as exc:
        finish(
            invocation,
            words,
            ActionResult.failed("precondition", str(exc), origin="core", details={"code": "drift"}),
        )
    except ArchiveError as exc:
        refuse(invocation, words, exc.category, str(exc))
    answer(invocation, words, deposited, render_with=lambda _outputs: render.deposit(deposited))


def _claim_named(name: str) -> VerifiedClaim | None:
    claim = name.removesuffix(SIGNATURE_SUFFIX)
    return "author_approval" if claim == "author_approval" else None


def _template(kind: TargetKind) -> str:
    entries = script_template_catalog().of(kind).templates
    return next((entry.body for entry in entries if entry.is_default), entries[0].body if entries else "")


@cli.command("wait", cls=ReeCommand, words=("wait",), outputs=Waited, help="Wait until no command runs in the REE.")
@click.option("--timeout", type=float, default=None, help="Give up after this many seconds.")
def wait_cmd(timeout: float | None) -> None:
    invocation = _invocation()
    layout = _layout_or_refuse(invocation, "wait")
    try:
        held_by = wait_until_free(layout, timeout=timeout)
    except TimeoutError as exc:
        refuse(invocation, "wait", "timeout", str(exc))
    answer(
        invocation,
        "wait",
        Waited(held_by=held_by),
        render_with=lambda _outputs: f"run {held_by} ended" if held_by else "no command was running",
    )


@cli.command(
    "cancel",
    cls=ReeCommand,
    words=("cancel",),
    outputs=CancelRequested,
    help="Ask the run RUN_ID, by default the one running, to stop: it rolls the REE back and is captured as canceled.",
)
@click.argument("run_id", required=False)
def cancel_cmd(run_id: str | None) -> None:
    invocation = _invocation()
    layout = _layout_or_refuse(invocation, "cancel")
    run_id = run_id or running_run(layout)
    if run_id is None:
        refuse(invocation, "cancel", "precondition", "no command is running in this REE")
    request_cancel(layout, run_id)
    answer(
        invocation, "cancel", CancelRequested(run_id=run_id), render_with=lambda _outputs: f"asked run {run_id} to stop"
    )


@cli.command(
    "settle",
    hidden=True,
    help=(
        "Settle ATTEMPT_ID, whose process ended without reporting, and print how it ended.\n\nWith its command, an "
        "attempt never recorded is recorded as having begun nothing. Prints nothing when the REE\nholds no such "
        "attempt and no command is given."
    ),
)
@click.argument("attempt_id")
@click.option("--command", "command_file", type=Path, default=None, help="The command it was started with, as JSON.")
def settle_cmd(attempt_id: str, command_file: Path | None) -> None:
    invocation = _invocation()
    try:
        layout = invocation.layout()
    except NoReeError as exc:
        click.echo(str(exc), err=True)
        sys.exit(FAILED)
    cmd = command_adapter.validate_json(command_file.read_text(encoding="utf-8")) if command_file else None
    result = settle_interrupted(
        layout=layout,
        attempt_id=attempt_id,
        log=invocation.sink(),
        cmd=cmd,
        run_id=invocation.run_id,
        context=invocation.context,
    )
    if result is not None:
        click.echo(result.model_dump_json())


@cli.command("build-info", hidden=True, help="Print this command line's build identity.")
def build_info_cmd() -> None:
    answer(_invocation(), "build-info", current_build("repo2ree-cli"))


@cli.command(
    "machine",
    cls=ReeCommand,
    words=("machine",),
    outputs=MachineFacts,
    help="Print the machine ree runs an REE's scripts on: its architecture and GPUs, and whether it is a container.",
)
def machine_cmd() -> None:
    answer(_invocation(), "machine", machine_facts())


@cli.command(
    "schema",
    cls=ReeCommand,
    words=("schema",),
    stdout="schema",
    help=(
        "Describe every command, or the one WORDS names, as data: its arguments, its stdin and its outputs.\n\nWhat "
        "an agent reads to learn ree; the exit statuses and failure categories come with it."
    ),
)
@click.argument("words", nargs=-1)
def schema_cmd(words: tuple[str, ...]) -> None:
    invocation = _invocation()
    try:
        described = describe(cli, words, EXIT_CODES, REE_STEPS)
    except LookupError as exc:
        refuse(invocation, "schema", "validation", str(exc))
    click.echo(json.dumps(described, indent=None if invocation.machine else 2))


@cli.command(
    "completion",
    cls=ReeCommand,
    words=("completion",),
    stdout="script",
    help='Print the completion script for SHELL: `eval "$(ree completion bash)"`.',
)
@click.argument("shell", type=click.Choice(["bash", "zsh", "fish"]))
def completion_cmd(shell: str) -> None:
    completion = get_completion_class(shell)
    if completion is None:
        raise click.UsageError(f"no completion for {shell}")
    click.echo(completion(cli, {}, "ree", "_REE_COMPLETE").source())


def read_back(argv: list[str], stdin: bytes | None = None) -> BaseModel:
    context = click.Context(cli)
    command: click.Command = cli
    rest = list(argv)
    name = "ree"
    while isinstance(command, click.Group):
        found, sub, rest = command.resolve_command(context, rest)
        if sub is None or found is None:
            raise click.UsageError(f"no command {argv!r}")
        name, command = found, sub
    spelling = cast(ReeCommand, command).spelling
    if spelling is None:
        raise click.UsageError(f"{name} spells no command")
    args = spelling.build(command.make_context(name, rest, parent=context).params, stdin)
    words = cast(ReeCommand, command).words
    verb = next((command_type for command_type, spelled in VERBS.items() if spelled == words), None)
    return args if verb is None else verb.model_validate({"args": args})


__all__ = ["cli", "main", "nearest_ree", "read_back"]
