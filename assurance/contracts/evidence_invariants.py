from __future__ import annotations

import re
from collections.abc import Mapping

from repo2ree_ree.digest import DIGEST_PREFIX, Digest, digest_bytes
from repo2ree_ree.layout import ARTIFACTS, REPRODUCIBILITY_REPORT, SBOM, SOURCE_HISTORY
from repo2ree_ree.model import Ree

REPORT = f"{ARTIFACTS}/{REPRODUCIBILITY_REPORT}"
SBOM_FILE = f"{ARTIFACTS}/{SBOM}"
EVIDENCE = (SOURCE_HISTORY, REPORT, SBOM_FILE)
LFS_POINTER = re.compile(rb"version https://git-lfs.github.com/spec/v1\noid sha256:([0-9a-f]{64})\nsize [0-9]+\n")


def digest_held(files: Mapping[str, bytes], path: str) -> Digest | None:
    if path not in files:
        return None
    pointer = LFS_POINTER.fullmatch(files[path])
    if pointer is None:
        return digest_bytes(files[path])
    return Digest(DIGEST_PREFIX + pointer[1].decode())


def the_source_history_held_is_the_one_acquired(ree: Ree, files: Mapping[str, bytes]) -> bool:
    receipt = ree.subject.receipts.acquire_source
    held = digest_held(files, SOURCE_HISTORY)
    if receipt is None or receipt.history_digest is None or held is None:
        return True
    return held == receipt.history_digest


def the_report_held_is_the_one_evaluated(ree: Ree, files: Mapping[str, bytes]) -> bool:
    receipt = ree.subject.receipts.evaluate_reproducibility
    if receipt is None:
        return True
    return digest_held(files, REPORT) == receipt.report_digest


def the_sbom_held_is_the_one_generated(ree: Ree, files: Mapping[str, bytes]) -> bool:
    receipt = ree.subject.receipts.generate_sbom
    if receipt is None:
        return True
    return digest_held(files, SBOM_FILE) == receipt.sbom_digest


def check_evidence(ree: Ree, files: Mapping[str, bytes]) -> None:
    assert the_source_history_held_is_the_one_acquired(ree, files)
    assert the_report_held_is_the_one_evaluated(ree, files)
    assert the_sbom_held_is_the_one_generated(ree, files)
