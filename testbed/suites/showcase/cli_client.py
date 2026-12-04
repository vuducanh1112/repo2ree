from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel, ConfigDict, Field
from typed_client import Client, NewRee, Reproduction

from repo2ree_testbed.api_models import (
    AcquirableSourceType,
    Audit,
    Cpu,
    DefinitionPatch,
    Deposit,
    DoiReservation,
    HardwarePatch,
    InferenceReport,
    InferenceResult,
    Ree,
    Review,
    ReviewBasis,
    ReviewSet,
    Run,
    RunStatus,
    ScriptKind,
)
from repo2ree_testbed.cli_cast import append_command, cast_file
from repo2ree_testbed.cli_machine import Done, Machine, keep_histories
from repo2ree_testbed.cli_session import LOG_LINES, CliCommand, append, kept_result, kept_stdin, session_file
from repo2ree_testbed.run_watch import INSTANT_RUN, RunWatch
from repo2ree_testbed.showcases import ArchiveName, Experiment, Project
from repo2ree_testbed.stack.dataverse import LocalDataverse, local_dataverse
from repo2ree_testbed.stack.environments import (
    MACHINE_VARIABLE,
)
from repo2ree_testbed.stack.inveniordm import LocalInvenioRdm, local_inveniordm
from repo2ree_testbed.stack.sigstore import local_sigstore

LICENSE = "CC-BY-4.0"
CONTRIBUTOR = "repo2ree testbed"

BUILD_SCRIPT = "ree-scripts/build_experiment_environment.sh"
LAUNCH_SCRIPT = "ree-scripts/launch.sh"


class CliError(AssertionError):
    pass


class Result(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: RunStatus
    outputs: dict[str, Any] = Field(default_factory=dict)


@dataclass
class CliClient:
    machine: Machine
    archive_dir: Path
    kept_dir: Path
    session: Path | None = None
    cast: Path | None = None
    _logs: dict[str, str] = field(default_factory=dict)

    def root(self, ree_id: str) -> Path:
        return self.machine.workdir / ree_id

    def _here(self, ree_id: str, path: Path) -> str:
        return os.path.relpath(path, self.root(ree_id))

    def _result(
        self, ree_id: str, *words: str, stdin: bytes | None = None, variables: dict[str, str] | None = None
    ) -> tuple[str, Result]:
        run_id = f"cli-{uuid4().hex[:12]}"
        written = self.machine.workdir / "results" / f"{run_id}.json"
        written.parent.mkdir(parents=True, exist_ok=True)
        plumbing = ("--run-id", run_id, "--result-file", self._here(ree_id, written))
        done = self._ree(ree_id, words, stdin, run_id, variables, plumbing=plumbing, result=written)
        self._logs[run_id] = _lines(done.stderr)
        try:
            return run_id, Result.model_validate_json(written.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CliError(f"ree {' '.join(words)} wrote no result (exit {done.status}):\n{done.stderr}") from exc

    def _step(
        self, ree_id: str, *words: str, stdin: bytes | None = None, variables: dict[str, str] | None = None
    ) -> Run:
        run_id, result = self._result(ree_id, *words, stdin=stdin, variables=variables)
        return Run(run_id=run_id, status=result.status)

    def _outputs(self, ree_id: str, *words: str, stdin: bytes | None = None) -> dict[str, Any]:
        run_id, result = self._result(ree_id, *words, stdin=stdin)
        if result.status != "succeeded":
            raise CliError(f"ree {' '.join(words)} ended {result.status}\n{self._logs[run_id]}")
        return result.outputs

    def _ree(
        self,
        ree_id: str,
        words: tuple[str, ...],
        stdin: bytes | None = None,
        run_id: str | None = None,
        variables: dict[str, str] | None = None,
        *,
        plumbing: tuple[str, ...] = (),
        result: Path | None = None,
    ) -> Done:
        started = time.time()
        done = self.machine.ree(self.root(ree_id), *plumbing, *words, stdin=stdin, variables=variables)
        if self.session is not None:
            kept, result_bytes = (
                kept_result(result.read_text(encoding="utf-8").strip())
                if result is not None and result.is_file()
                else (None, 0)
            )
            text, stdin_bytes = kept_stdin(stdin)
            command = CliCommand(
                ree=ree_id,
                words=words,
                run_id=run_id,
                stdin=text,
                stdin_bytes=stdin_bytes,
                exit=done.status,
                result=kept,
                result_bytes=result_bytes,
                stdout_bytes=len(done.stdout),
                log=tuple(done.stderr.splitlines()[-LOG_LINES:]),
                started=started,
                finished=time.time(),
            )
            append(self.session, command)
        if self.cast is not None:
            append_command(
                self.cast,
                ("ree", *words),
                where=ree_id,
                stdin_bytes=len(stdin or b""),
                started=started,
                finished=time.time(),
                printed=done.printed,
            )
        return done

    def _bytes(self, ree_id: str, *words: str) -> bytes:
        done = self._ree(ree_id, words)
        if done.status != 0:
            raise CliError(f"ree {' '.join(words)} exited {done.status}: {done.stderr}")
        return done.stdout

    def _write(self, ree_id: str, path: str, content: str) -> None:
        self._outputs(ree_id, "write-script", path, stdin=content.encode())

    def _write_proposed(self, ree_id: str, target: str, rule: str) -> None:
        self._outputs(ree_id, "suggest-scripts", "--target", target, "--write", "--rule", rule)

    def _staged(self, ree_id: str, data: bytes, name: str) -> str:
        staged = self.machine.workdir / "uploads" / uuid4().hex[:8] / name
        staged.parent.mkdir(parents=True)
        staged.write_bytes(data)
        return self._here(ree_id, staged)

    def create(self, name: str) -> str:
        ree_id = f"{name[:40]}-{uuid4().hex[:8]}"
        (self.kept_dir / ree_id).mkdir(parents=True, exist_ok=True)
        self.root(ree_id).mkdir(parents=True)
        self._outputs(ree_id, "initialize-ree", "--name", name)
        return ree_id

    def _keep(self, ree_id: str) -> None:
        keep_histories(self.root(ree_id), self.kept_dir / ree_id)

    def logs(self, ree_id: str, run: Run) -> str:
        return self._logs.get(run.run_id, "")

    def ree(self, ree_id: str) -> Ree:
        return Ree.model_validate(self._outputs(ree_id, "show", "--summary")["ree"])

    def audit(self, ree_id: str) -> Audit:
        return Audit.model_validate(self._outputs(ree_id, "show", "--summary")["audit"])

    def exists(self, ree_id: str) -> bool:
        return (self.root(ree_id) / "ree.json").is_file()

    def release(self, ree_id: str) -> None:
        self._keep(ree_id)
        subprocess.run(["rm", "-rf", str(self.root(ree_id))], check=False)

    def upload_source(self, ree_id: str, fixture: Project) -> None:
        archive = self._staged(ree_id, fixture.archive(), fixture.upload_name)
        self._outputs(ree_id, "acquire-source", "--archive", archive)

    def fetch_source(
        self, ree_id: str, origin_url: str, source_type: AcquirableSourceType, revision: str | None = None
    ) -> Run:
        pinned = ("--revision", revision) if revision else ()
        return self._step(ree_id, "acquire-source", "--origin-url", origin_url, "--source-type", source_type, *pinned)

    def observe_hardware(self, ree_id: str, *, watch: RunWatch = INSTANT_RUN) -> Run:
        return self._step(ree_id, "observe-hardware")

    def declare_name(self, ree_id: str, name: str) -> None:
        self._outputs(ree_id, "patch-ree-definition", "--name", name)

    def declare_catalog(self, ree_id: str, *, version: str, description: str) -> None:
        self._outputs(ree_id, "patch-ree-definition", "--version", version, "--description", description)

    def declare_publication(self, ree_id: str, *, description: str) -> None:
        self._outputs(
            ree_id,
            "patch-ree-definition",
            "--description",
            description,
            "--license",
            LICENSE,
            "--contributor",
            CONTRIBUTOR,
        )

    def reserve_doi(self, ree_id: str, archive: ArchiveName) -> DoiReservation:
        return DoiReservation.model_validate(self._outputs(ree_id, "reserve-doi", *self._to(ree_id, archive)))

    def deposit(self, ree_id: str, archive: ArchiveName, *, publish: bool) -> Deposit:
        published = ("--publish",) if publish else ()
        return Deposit.model_validate(self._outputs(ree_id, "deposit", *self._to(ree_id, archive), *published))

    def _published(self, ree_id: str, archive: ArchiveName, reserved: DoiReservation) -> bytes:
        deposit = self.deposit(ree_id, archive, publish=True)
        seal = self.ree(ree_id).seal
        assert seal is not None
        assert (deposit.archive, deposit.doi, deposit.link, deposit.state) == (
            archive,
            reserved.doi,
            "declared",
            "published",
        )
        assert deposit.ree_digest == seal.ree_digest
        local = _local_archive(archive)
        assert f"ree_digest: {seal.ree_digest}" in str(local.record(deposit.doi)), "the record names the REE"
        archived = local.download(deposit.doi, deposit.file_name)
        assert hashlib.md5(archived, usedforsecurity=False).hexdigest() == deposit.md5
        return archived

    def _to(self, ree_id: str, archive: ArchiveName) -> tuple[str, ...]:
        local = _local_archive(archive)
        token = self._staged(ree_id, local.token.encode(), f"{archive}-token")
        where = ("--to", archive, "--server", local.server, "--token-file", token)
        if isinstance(local, LocalDataverse):
            return (*where, "--collection", local.collection, "--contact-email", local.contact_email)
        return where

    def declare_cpu(self, ree_id: str, model: str, cpu: Cpu) -> None:
        patch = DefinitionPatch(hbom=HardwarePatch(cpus={model: cpu})).model_dump(exclude_none=True)
        self._outputs(ree_id, "patch-ree-definition", stdin=json.dumps(patch).encode())

    def declare_experiment(self, ree_id: str, fixture: Project, experiment: Experiment | None = None) -> None:
        declared = experiment or fixture.experiments[0]
        run, verify = fixture.experiment_recipe(declared)
        outputs = [word for path in declared.outputs for word in ("--output", str(path))]
        self._outputs(ree_id, "patch-ree-definition", "--experiment", declared.name, *outputs)
        self._write(ree_id, declared.run_script, run)
        self._write(ree_id, declared.verify_script, verify)

    def evaluate(self, ree_id: str, *, watch: RunWatch = INSTANT_RUN) -> Run:
        return self._step(ree_id, "evaluate-reproducibility")

    def infer(self, ree_id: str, kind: ScriptKind, *, experiment: str | None = None) -> InferenceResult:
        target = f"{kind}:{experiment}" if experiment is not None else kind
        [result] = InferenceReport.model_validate(self._outputs(ree_id, "suggest-scripts", "--target", target)).results
        return result

    def check_working_environment(self, ree_id: str, fixture: Project) -> Run:
        if fixture.launches:
            rule = fixture.rule("launch.sh")
            if rule:
                self._write_proposed(ree_id, "launch", rule)
            else:
                self._write(ree_id, LAUNCH_SCRIPT, fixture.recipe("launch.sh"))
            self._outputs(ree_id, "patch-ree-definition", "--launch")
        self._write(ree_id, fixture.check_script, fixture.recipe("check_working_environment.sh"))
        return self._step(ree_id, "check-working-environment")

    def build_experiment_environment(self, ree_id: str, fixture: Project, script: str | None = None) -> Run:
        checked = self.check_working_environment(ree_id, fixture)
        if checked.status != "succeeded":
            return checked
        self._outputs(ree_id, "patch-ree-definition", "--artifact-path", fixture.experiment_environment_path)
        self.infer(ree_id, "build_experiment_environment")
        rule = fixture.rule("build_experiment_environment.sh")
        if script is None and rule:
            self._write_proposed(ree_id, "build_experiment_environment", rule)
        else:
            self._write(ree_id, BUILD_SCRIPT, script or fixture.recipe("build_experiment_environment.sh"))
        if fixture.rule("activate_experiment_environment.sh") is None:
            self._write(ree_id, "activate_experiment_environment", fixture.recipe("activate_experiment_environment.sh"))
        return self._step(ree_id, "build-experiment-environment")

    def generate_sbom(self, ree_id: str, *, watch: RunWatch = INSTANT_RUN) -> Run:
        return self._step(ree_id, "generate-sbom")

    def cross_check_sbom(self, ree_id: str, *, watch: RunWatch = INSTANT_RUN) -> Run:
        return self._step(ree_id, "cross-check-sbom")

    def activate(self, ree_id: str, fixture: Project) -> Run:
        rule = fixture.rule("activate_experiment_environment.sh")
        if rule:
            self._write_proposed(ree_id, "activate_experiment_environment", rule)
        return self._step(ree_id, "activate-experiment-environment")

    def run_experiment(self, ree_id: str, fixture: Project, experiment: Experiment | None = None) -> Run:
        declared = experiment or fixture.experiments[0]
        self.declare_experiment(ree_id, fixture, declared)
        self.infer(ree_id, "experiment_run", experiment=declared.name)
        self.infer(ree_id, "experiment_verify", experiment=declared.name)
        ran = self._step(ree_id, "run-experiment", "--no-verify", declared.name)
        if ran.status != "succeeded":
            return ran
        verified = self._step(ree_id, "verify-experiment", declared.name)
        return ran if verified.status == "succeeded" else verified

    def author(self, ree_id: str, fixture: Project) -> None:
        self.upload_source(ree_id, fixture)
        self._outputs(ree_id, "evaluate-reproducibility")
        self._outputs(ree_id, "observe-hardware")
        for label, run in (
            ("build_experiment_environment", lambda: self.build_experiment_environment(ree_id, fixture)),
            ("activation", lambda: self.activate(ree_id, fixture)),
            ("experiment", lambda: self.run_experiment(ree_id, fixture)),
        ):
            done = run()
            assert done.status == "succeeded", f"{label} ended {done.status}\n{self.logs(ree_id, done)}"

    def seal(self, ree_id: str, *, experiment_environment_included: bool = True, watch: RunWatch = INSTANT_RUN) -> Run:
        left_out = () if experiment_environment_included else ("--no-experiment-environment-included",)
        return self._step(ree_id, "seal-ree", *left_out)

    def sign(self, ree_id: str) -> Run:
        local = local_sigstore()
        signed = self._signed_as(ree_id, local.author, "sign-ree")
        if signed.status == "succeeded":
            self._verified(ree_id, signer=local.author, other=local.reviewer)
        return signed

    def sign_review(self, ree_id: str, review_id: str) -> Run:
        local = local_sigstore()
        signed = self._signed_as(ree_id, local.reviewer, "sign-review", "--review-id", review_id)
        if signed.status == "succeeded":
            self._verified(ree_id, "--review-id", review_id, signer=local.reviewer, other=local.author)
        return signed

    def _signed_as(self, ree_id: str, signer: str, *words: str) -> Run:
        trust = self._staged(ree_id, local_sigstore().trust_config.read_bytes(), "trust_config.json")
        token = {"SIGSTORE_IDENTITY_TOKEN": local_sigstore().token(signer)}
        return self._step(ree_id, *words, "--trust-config", trust, variables=token)

    def _verification(self, ree_id: str, *words: str, signer: str) -> list[str]:
        local = local_sigstore()
        trust = self._staged(ree_id, local.trust_config.read_bytes(), "trust_config.json")
        policy = ("--identity", signer, "--issuer", local.issuer, "--trust-config", trust)
        _, result = self._result(ree_id, "verify-signatures", *words, *policy)
        return [str(item["outcome"]) for item in result.outputs["signatures"]]

    def _verified(self, ree_id: str, *words: str, signer: str, other: str) -> None:
        verified = self._verification(ree_id, *words, signer=signer)
        assert verified, f"nothing signed in {ree_id} {' '.join(words)}"
        assert set(verified) == {"verified"}, verified
        assert set(self._verification(ree_id, *words, signer=other)) == {"other_signer"}

    def archive(self, ree_id: str, label: str) -> Path:
        target = self.archive_dir / f"{label}-{ree_id}.zip"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self._bytes(ree_id, "bundle"))
        return target

    def load(self, ree_id: str, bundle: bytes) -> None:
        self._outputs(ree_id, "load-ree-bundle", "--archive", self._staged(ree_id, bundle, "ree.zip"))

    def review_acquire_source(self, ree_id: str, basis: ReviewBasis, *, watch: RunWatch = INSTANT_RUN) -> Run:
        return self._step(ree_id, "review", "acquire-source", "--basis", basis)

    def reviews(self, ree_id: str) -> tuple[Review, ...]:
        return ReviewSet.model_validate(self._outputs(ree_id, "reviews")).reviews

    def review(self, ree_id: str, review_id: str) -> Review:
        return next(review for review in self.reviews(ree_id) if review.review_id == review_id)

    def review_build_experiment_environment(
        self, ree_id: str, review_id: str, basis: ReviewBasis, *, watch: RunWatch = INSTANT_RUN
    ) -> Run:
        return self._step(ree_id, "review", "build-experiment-environment", "--basis", basis, "--review-id", review_id)

    def review_activate_experiment_environment(
        self, ree_id: str, review_id: str, *, watch: RunWatch = INSTANT_RUN
    ) -> Run:
        return self._step(ree_id, "review", "activate-experiment-environment", "--review-id", review_id)

    def review_run_experiment(
        self, ree_id: str, review_id: str, experiment: str, *, watch: RunWatch = INSTANT_RUN
    ) -> Run:
        ran = self._step(ree_id, "review", "run-experiment", "--review-id", review_id, experiment)
        if ran.status != "succeeded":
            return ran
        verified = self.review_verify_experiment(ree_id, review_id, experiment)
        return ran if verified.status == "succeeded" else verified

    def review_verify_experiment(
        self, ree_id: str, review_id: str, experiment: str, *, outputs: str = "independent"
    ) -> Run:
        return self._step(
            ree_id, "review", "verify-experiment", "--review-id", review_id, "--outputs", outputs, experiment
        )

    def reproduced(self, new_ree: NewRee, fixture: Project) -> Reproduction:
        author = new_ree("review-author")
        self.author(author, fixture)
        self.declare_publication(author, description=f"repo2ree's {fixture.name} showcase: {fixture.experiment}")
        reserved = [self.reserve_doi(author, archive) for archive in fixture.deposit_in]
        dois = [reservation.doi for reservation in reserved]
        assert self.ree(author).subject.definition.catalog.dois == dois, "the REE declares the DOIs it reserved"
        sealed = self.seal(author, watch=fixture.watch)
        assert sealed.status == "succeeded", self.logs(author, sealed)
        signed = self.sign(author)
        assert signed.status == "succeeded", self.logs(author, signed)
        self.archive(author, "review-baseline")
        fetched = [
            self._published(author, archive, reservation)
            for archive, reservation in zip(fixture.deposit_in, reserved, strict=True)
        ]
        archived = fetched[0]

        reviewer = new_ree("reviewer")
        self.load(reviewer, archived)
        assert self.ree(reviewer).seal == self.ree(author).seal, (
            "the REE the reviewer fetched by its DOI is the sealed one"
        )
        assert self.ree(reviewer).subject.definition.catalog.dois == dois

        source = self.review_acquire_source(reviewer, "auto", watch=fixture.watch)
        assert source.status == "succeeded", self.logs(reviewer, source)
        review_id = self.reviews(reviewer)[0].review_id

        build = self.review_build_experiment_environment(reviewer, review_id, "auto", watch=fixture.watch)
        assert build.status == "succeeded", self.logs(reviewer, build)
        activation = self.review_activate_experiment_environment(reviewer, review_id, watch=fixture.watch)
        assert activation.status == "succeeded", self.logs(reviewer, activation)
        experiment = self.review_run_experiment(reviewer, review_id, fixture.experiment, watch=fixture.watch)
        logs = self.logs(reviewer, experiment)
        assert experiment.status == "succeeded", logs
        signed_review = self.sign_review(reviewer, review_id)
        assert signed_review.status == "succeeded", self.logs(reviewer, signed_review)
        return Reproduction(reviewer, self.review(reviewer, review_id), logs)


def _lines(stderr: str) -> str:
    return "\n".join(stderr.splitlines()[-30:])


ARCHIVE_DIR = Path(os.environ.get("E2E_ARCHIVE_DIR", "test-artifacts/python/showcase-cli/archives"))
KEPT_REE_DIR = Path(os.environ.get("E2E_KEPT_REE_DIR", "test-artifacts/python/showcase-cli/kept-rees"))


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    if os.environ.get(MACHINE_VARIABLE):
        return
    skip = pytest.mark.skip(reason="the CLI showcases run ree on a machine: run them with just test-showcase-cli")
    for item in items:
        item.add_marker(skip)


@pytest.fixture(scope="session")
def client() -> Client:
    machine = Machine.of_this_test()
    if machine is None:
        raise RuntimeError("the CLI showcases run ree on a machine the stack starts for each test")
    return CliClient(machine, ARCHIVE_DIR, KEPT_REE_DIR, session_file(), cast_file())


@pytest.fixture(scope="session")
def reviewer() -> CliClient:
    machines = Machine.all_of_this_test()
    if len(machines) < 2:
        raise RuntimeError("a review on a machine of its own needs a second machine: run the tier with --machines 2")
    return CliClient(machines[1], ARCHIVE_DIR, KEPT_REE_DIR, session_file(), cast_file())


@pytest.fixture
def new_ree(client: CliClient, request: pytest.FixtureRequest) -> Iterator[Callable[..., str]]:
    yield from _created(client, request)


@pytest.fixture
def new_reviewer_ree(reviewer: CliClient, request: pytest.FixtureRequest) -> Iterator[Callable[..., str]]:
    yield from _created(reviewer, request)


def _created(client: CliClient, request: pytest.FixtureRequest) -> Iterator[Callable[..., str]]:
    created: list[str] = []
    label = re.sub(r"[^a-z0-9]+", "-", request.node.name.lower()).strip("-")

    def create(name: str = label) -> str:
        ree_id = client.create(name[:40])
        created.append(ree_id)
        return ree_id

    yield create
    for ree_id in created:
        if client.exists(ree_id):
            client.archive(ree_id, label)
            client.release(ree_id)


def _local_archive(archive: ArchiveName) -> LocalDataverse | LocalInvenioRdm:
    return local_dataverse() if archive == "dataverse" else local_inveniordm()
