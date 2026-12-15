from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from pathlib import PurePosixPath

from pydantic import BaseModel, ConfigDict

from repo2ree_ree.capture import RunCaptures, ScriptCaptures
from repo2ree_ree.digest import DIGEST_PREFIX, Digest, digest_bytes
from repo2ree_ree.environment import ObservedSoftware
from repo2ree_ree.layout import (
    ARTIFACTS,
    ENVIRONMENT_SBOMS,
    FILE_ACCESSES,
    OVERLAY,
    REE_MANIFEST,
    REPRODUCIBILITY_REPORT,
    RESULTS,
    ROOT_ARCHIVE,
    ROOT_MANIFEST,
    SBOM,
    SIGNATURES,
    SNAPSHOT,
    SOURCE_HISTORY,
    WORKING_ENVIRONMENT,
)
from repo2ree_ree.model import BundleEntry, Ree
from repo2ree_ree.receipt import RunExperimentReceipt
from repo2ree_ree.reserved_paths import experiment_slug
from repo2ree_ree.signature import PREDICATE_TYPES, signature_path, signed_statement
from repo2ree_ree.tracing import FileAccess

REPORT = f"{ARTIFACTS}/{REPRODUCIBILITY_REPORT}"
SBOM_FILE = f"{ARTIFACTS}/{SBOM}"
ENVIRONMENT_SBOMS_DIR = f"{ARTIFACTS}/{ENVIRONMENT_SBOMS}/"
FILE_ACCESSES_DIR = f"{ARTIFACTS}/{FILE_ACCESSES}/"
WORKING_ENVIRONMENT_DIR = f"{ARTIFACTS}/{WORKING_ENVIRONMENT}/"
FROZEN_ROOT = f"{WORKING_ENVIRONMENT_DIR}{ROOT_ARCHIVE}"
FROZEN_MANIFEST = f"{WORKING_ENVIRONMENT_DIR}{ROOT_MANIFEST}"
LFS_POINTER = re.compile(rb"version https://git-lfs.github.com/spec/v1\noid sha256:([0-9a-f]{64})\nsize ([0-9]+)\n")


class Held(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    digest: Digest
    size: int
    content: bytes | None


def held(content: bytes) -> Held:
    pointer = LFS_POINTER.fullmatch(content)
    if pointer is None:
        return Held(digest=digest_bytes(content), size=len(content), content=content)
    return Held(digest=Digest(DIGEST_PREFIX + pointer[1].decode()), size=int(pointer[2]), content=None)


def outputs_held(files: Mapping[str, Held], root: str, paths: tuple[str, ...]) -> Digest | None:
    if not any(path.startswith(root) for path in files):
        return None
    entries: list[tuple[str, Digest]] = []
    for declared in sorted(set(paths)):
        full = f"{root}{declared}"
        if full in files:
            entries.append((declared, files[full].digest))
            continue
        below = sorted((path for path in files if path.startswith(f"{full}/")), key=lambda path: path.split("/"))
        entries.extend((f"{declared}/{path.removeprefix(f'{full}/')}", files[path].digest) for path in below)
    folded = hashlib.sha256()
    for path, digest in entries:
        folded.update(path.encode("utf-8") + b"\0" + digest.encode("ascii") + b"\0")
    return Digest(DIGEST_PREFIX + folded.hexdigest())


def the_snapshot_held_is_the_one_acquired(ree: Ree, files: Mapping[str, Held]) -> bool:
    receipt, snapshot = ree.subject.receipts.acquire_source, files.get(SNAPSHOT)
    if receipt is None or snapshot is None:
        return True
    return snapshot.digest == receipt.snapshot_digest


def the_source_history_held_is_the_one_acquired(ree: Ree, files: Mapping[str, Held]) -> bool:
    receipt, history = ree.subject.receipts.acquire_source, files.get(SOURCE_HISTORY)
    if receipt is None or receipt.history_digest is None or history is None:
        return True
    return history.digest == receipt.history_digest


def the_report_held_is_the_one_evaluated(ree: Ree, files: Mapping[str, Held]) -> bool:
    receipt = ree.subject.receipts.evaluate_reproducibility
    if receipt is None:
        return True
    report = files.get(REPORT)
    return report is not None and report.digest == receipt.report_digest


def the_sbom_held_is_the_one_generated(ree: Ree, files: Mapping[str, Held]) -> bool:
    receipt = ree.subject.receipts.generate_sbom
    if receipt is None:
        return True
    sbom = files.get(SBOM_FILE)
    return sbom is not None and sbom.digest == receipt.sbom_digest


def environment_sboms_named(ree: Ree) -> frozenset[Digest]:
    receipts = ree.subject.receipts
    working = (
        receipt.working_environment
        for receipt in (
            receipts.check_working_environment,
            receipts.build_experiment_environment,
            receipts.activate_experiment_environment,
            *receipts.experiments.values(),
            *receipts.verifications.values(),
        )
        if receipt is not None
    )
    experiment = (
        receipt.activation.experiment_environment
        for receipt in (receipts.activate_experiment_environment, *receipts.experiments.values())
        if receipt is not None
    )
    observed = (environment.software for environment in (*working, *experiment))
    return frozenset(software.sbom_digest for software in observed if isinstance(software, ObservedSoftware))


def file_access_listings_named(ree: Ree) -> frozenset[Digest]:
    receipts = ree.subject.receipts
    steps = (
        receipts.check_working_environment,
        receipts.build_experiment_environment,
        receipts.activate_experiment_environment,
    )
    captured: tuple[RunCaptures | ScriptCaptures | None, ...] = (
        *(receipt.captured for receipt in steps if receipt is not None),
        *(receipt.run.captured for receipt in receipts.experiments.values()),
        *(receipt.captured for receipt in receipts.verifications.values()),
    )
    accesses = (one.file_access for one in captured if one is not None)
    return frozenset(one.listing_digest for one in accesses if isinstance(one, FileAccess) and one.listing_digest)


def listing_file(digest: Digest) -> str:
    return f"{FILE_ACCESSES_DIR}{digest.removeprefix(DIGEST_PREFIX)}.json"


def the_file_access_listing_named_is_held(digest: Digest, files: Mapping[str, Held]) -> bool:
    listing = files.get(listing_file(digest))
    return listing is not None and listing.digest == digest


def a_file_access_listing_held_is_one_named(ree: Ree, path: str) -> bool:
    if not path.startswith(FILE_ACCESSES_DIR):
        return True
    return path in {listing_file(digest) for digest in file_access_listings_named(ree)}


def frozen_files_dropped(before: Ree, after: Ree) -> frozenset[str]:
    if before.subject.receipts.freeze_working_environment is None:
        return frozenset()
    if after.subject.receipts.freeze_working_environment is not None:
        return frozenset()
    return frozenset({FROZEN_MANIFEST, FROZEN_ROOT})


def evidence_dropped_with_their_receipts(before: Ree, after: Ree) -> frozenset[str]:
    sboms = environment_sboms_named(before) - environment_sboms_named(after)
    listings = file_access_listings_named(before) - file_access_listings_named(after)
    named = {*(sbom_file(digest) for digest in sboms), *(listing_file(digest) for digest in listings)}
    return frozenset(named) | frozen_files_dropped(before, after)


def sbom_file(digest: Digest) -> str:
    return f"{ENVIRONMENT_SBOMS_DIR}{digest.removeprefix(DIGEST_PREFIX)}.json"


def the_environment_sbom_observed_is_held(digest: Digest, files: Mapping[str, Held]) -> bool:
    sbom = files.get(sbom_file(digest))
    return sbom is not None and sbom.digest == digest


def an_environment_sbom_held_is_one_observed(ree: Ree, path: str) -> bool:
    if not path.startswith(ENVIRONMENT_SBOMS_DIR):
        return True
    return path in {sbom_file(digest) for digest in environment_sboms_named(ree)}


def the_environment_held_is_the_one_built(ree: Ree, files: Mapping[str, Held]) -> bool:
    receipt = ree.subject.receipts.build_experiment_environment
    if receipt is None:
        return True
    environment = files.get(f"{ARTIFACTS}/{PurePosixPath(receipt.artifact_path).name}")
    if environment is None:
        return True
    return environment.digest == receipt.produced_artifact_digest


def the_script_held_is_the_one_declared(files: Mapping[str, Held], path: str, digest: Digest, size: int) -> bool:
    script = files.get(f"{OVERLAY}/{path}")
    return script is not None and (script.digest, script.size) == (digest, size)


def the_listed_file_is_held_as_listed(entry: BundleEntry, files: Mapping[str, Held]) -> bool:
    listed = files.get(entry.path)
    return listed is not None and (listed.digest, listed.size) == (entry.digest, entry.size)


def the_held_file_is_listed(ree: Ree, path: str) -> bool:
    if path == REE_MANIFEST or path.startswith(f"{SIGNATURES}/"):
        return True
    return path in {entry.path for entry in ree.subject.contents.entries}


def the_results_held_are_what_the_run_kept(ree: Ree, run: RunExperimentReceipt, files: Mapping[str, Held]) -> bool:
    experiment = next(e for e in ree.subject.definition.experiments if e.name == run.experiment_name)
    results = outputs_held(files, f"{RESULTS}/{experiment_slug(run.experiment_name)}/", experiment.output_paths)
    if results is None:
        return True
    return results == run.run.produced_output_digest


def a_signature_is_committed_to_git(signature: Held) -> bool:
    return signature.content is not None


def the_signature_signs_the_seal_under_the_claim_it_is_named_for(ree: Ree, path: str, content: bytes) -> bool:
    claimed = {signature_path(claim): predicate_type for claim, predicate_type in PREDICATE_TYPES.items()}
    statement = signed_statement(content)
    return (
        ree.seal is not None
        and str(ree.seal.ree_digest) in statement.digests
        and statement.predicate_type == claimed.get(path)
    )


def the_root_manifest_held_is_the_one_frozen(ree: Ree, files: Mapping[str, Held]) -> bool:
    receipt = ree.subject.receipts.freeze_working_environment
    manifest = files.get(FROZEN_MANIFEST)
    if receipt is None:
        return manifest is None
    return manifest is not None and manifest.digest == receipt.manifest_digest


def the_frozen_root_held_is_the_one_frozen(ree: Ree, files: Mapping[str, Held]) -> bool:
    receipt, root = ree.subject.receipts.freeze_working_environment, files.get(FROZEN_ROOT)
    if root is None:
        return True
    return receipt is not None and root.digest == receipt.root_digest


def a_working_environment_file_held_is_one_frozen(path: str) -> bool:
    if not path.startswith(WORKING_ENVIRONMENT_DIR):
        return True
    return path in (FROZEN_ROOT, FROZEN_MANIFEST)


def check_evidence(ree: Ree, files: Mapping[str, Held]) -> None:
    definition = ree.subject.definition
    assert the_snapshot_held_is_the_one_acquired(ree, files)
    assert the_source_history_held_is_the_one_acquired(ree, files)
    assert the_report_held_is_the_one_evaluated(ree, files)
    assert the_sbom_held_is_the_one_generated(ree, files)
    for digest in environment_sboms_named(ree):
        assert the_environment_sbom_observed_is_held(digest, files)
    for path in files:
        assert an_environment_sbom_held_is_one_observed(ree, path)
    for digest in file_access_listings_named(ree):
        assert the_file_access_listing_named_is_held(digest, files)
    for path in files:
        assert a_file_access_listing_held_is_one_named(ree, path)
        assert a_working_environment_file_held_is_one_frozen(path)
    assert the_root_manifest_held_is_the_one_frozen(ree, files)
    assert the_frozen_root_held_is_the_one_frozen(ree, files)
    assert the_environment_held_is_the_one_built(ree, files)
    environment, activation = definition.experiment_environment, definition.activate_experiment_environment
    check, launch = definition.check_working_environment, definition.launch
    declared_scripts = [
        (
            environment.build_experiment_environment_script_path,
            environment.build_experiment_environment_script_digest,
            environment.build_experiment_environment_script_size,
        ),
        (
            activation.activate_experiment_environment_script_path,
            activation.activate_experiment_environment_script_digest,
            activation.activate_experiment_environment_script_size,
        ),
        (
            check.check_working_environment_script_path,
            check.check_working_environment_script_digest,
            check.check_working_environment_script_size,
        ),
        (launch.launch_script_path, launch.launch_script_digest, launch.launch_script_size),
        *((e.run_script_path, e.run_script_digest, e.run_script_size) for e in definition.experiments),
        *((e.verify_script_path, e.verify_script_digest, e.verify_script_size) for e in definition.experiments),
    ]
    for path, digest, size in declared_scripts:
        assert the_script_held_is_the_one_declared(files, path, digest, size)


def check_sealed_evidence(ree: Ree, files: Mapping[str, Held]) -> None:
    for entry in ree.subject.contents.entries:
        assert the_listed_file_is_held_as_listed(entry, files)
    for path, signature in files.items():
        assert the_held_file_is_listed(ree, path)
        if path.startswith(f"{SIGNATURES}/"):
            assert a_signature_is_committed_to_git(signature)
            if signature.content is not None:
                assert the_signature_signs_the_seal_under_the_claim_it_is_named_for(ree, path, signature.content)
    for run in ree.subject.receipts.experiments.values():
        assert the_results_held_are_what_the_run_kept(ree, run, files)
