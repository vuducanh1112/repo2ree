from __future__ import annotations

import gzip
import hashlib
import io
import tarfile
from typing import Any

from repo2ree_authoring.templates import reserved_script_template
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_ree.capture import NotCaptured
from repo2ree_ree.digest import Digest, digest_bytes
from repo2ree_ree.environment import EnvironmentObservation
from repo2ree_ree.model import (
    ActivateExperimentEnvironmentDefinition,
    CheckWorkingEnvironmentDefinition,
    ExperimentEnvironmentDefinition,
    LaunchDefinition,
    Ree,
    ReeDefinition,
    ReeSubject,
)
from repo2ree_ree.reserved_paths import (
    RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT,
    RESERVED_BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT,
    RESERVED_CHECK_WORKING_ENVIRONMENT_SCRIPT,
    RESERVED_LAUNCH_SCRIPT,
)

PLACEHOLDER = Digest("sha256:" + "0" * 64)
NO_EXTRA_FILES = Digest("sha256:" + hashlib.sha256(b"").hexdigest())
NOT_OBSERVED = EnvironmentObservation(
    hardware=NotCaptured(reason="turned_off"),
    kernel=NotCaptured(reason="turned_off"),
    software=NotCaptured(reason="turned_off"),
)


def _empty_snapshot() -> bytes:
    packed = io.BytesIO()
    with gzip.GzipFile(fileobj=packed, mode="wb", mtime=0) as zipped, tarfile.open(fileobj=zipped, mode="w"):
        pass
    return packed.getvalue()


SNAPSHOT_ARCHIVE = _empty_snapshot()
SNAPSHOT_DIGEST = digest_bytes(SNAPSHOT_ARCHIVE)


def write_snapshot(layout: ReeLayout) -> None:
    layout.snapshot_archive.parent.mkdir(parents=True, exist_ok=True)
    layout.snapshot_archive.write_bytes(SNAPSHOT_ARCHIVE)


def _default(path: str) -> tuple[Digest, int]:
    body = reserved_script_template(path).encode()
    return digest_bytes(body), len(body)


BUILD, _BUILD_SIZE = _default(RESERVED_BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT)
ACTIVATE, _ACTIVATE_SIZE = _default(RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT)
LAUNCH, _LAUNCH_SIZE = _default(RESERVED_LAUNCH_SCRIPT)
CHECK, _CHECK_SIZE = _default(RESERVED_CHECK_WORKING_ENVIRONMENT_SCRIPT)


def fixed_declarations() -> dict[str, Any]:
    return {
        "extra_files_digest": NO_EXTRA_FILES,
        "experiment_environment": ExperimentEnvironmentDefinition(
            build_experiment_environment_script_digest=BUILD, build_experiment_environment_script_size=_BUILD_SIZE
        ),
        "activate_experiment_environment": ActivateExperimentEnvironmentDefinition(
            activate_experiment_environment_script_digest=ACTIVATE,
            activate_experiment_environment_script_size=_ACTIVATE_SIZE,
        ),
        "launch": LaunchDefinition(launch_script_digest=LAUNCH, launch_script_size=_LAUNCH_SIZE),
        "check_working_environment": CheckWorkingEnvironmentDefinition(
            check_working_environment_script_digest=CHECK, check_working_environment_script_size=_CHECK_SIZE
        ),
    }


def ree_definition(**fields: Any) -> ReeDefinition:
    return ReeDefinition(**(fixed_declarations() | fields))


def bare_ree(**fields: Any) -> Ree:
    return Ree(subject=ReeSubject(definition=ree_definition(**fields)))


def with_fixed_scripts(layout: ReeLayout, ree: Ree) -> Ree:
    store = ReeDirectory(layout)
    definition = ree.subject.definition
    declared = {
        RESERVED_BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT: (
            definition.experiment_environment.build_experiment_environment_script_digest,
            BUILD,
        ),
        RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT: (
            definition.activate_experiment_environment.activate_experiment_environment_script_digest,
            ACTIVATE,
        ),
        RESERVED_LAUNCH_SCRIPT: (definition.launch.launch_script_digest, LAUNCH),
        RESERVED_CHECK_WORKING_ENVIRONMENT_SCRIPT: (
            definition.check_working_environment.check_working_environment_script_digest,
            CHECK,
        ),
    }
    for path, (digest, default) in declared.items():
        if digest != default or store.overlay.is_file(path):
            continue
        content = reserved_script_template(path)
        store.overlay.write_text(path, content)
    return ree
