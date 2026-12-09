from __future__ import annotations

from pathlib import PurePosixPath

RESERVED_SCRIPT_DIR = ".ree"

RESERVED_BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT = f"{RESERVED_SCRIPT_DIR}/build_experiment_environment.sh"
RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT = f"{RESERVED_SCRIPT_DIR}/activate_experiment_environment.sh"
RESERVED_EXPERIMENT_SCRIPT_DIR = f"{RESERVED_SCRIPT_DIR}/experiments"
RESERVED_LAUNCH_SCRIPT = f"{RESERVED_SCRIPT_DIR}/launch.sh"
RESERVED_CHECK_WORKING_ENVIRONMENT_SCRIPT = f"{RESERVED_SCRIPT_DIR}/check_working_environment.sh"

RESERVED_OVERLAY_SCRIPTS = (
    RESERVED_BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT,
    RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT,
    RESERVED_LAUNCH_SCRIPT,
    RESERVED_CHECK_WORKING_ENVIRONMENT_SCRIPT,
)


def experiment_slug(name: str) -> str:
    return "-".join(str(name or "").split()) or "experiment"


def experiment_run_script_path(name: str) -> str:
    return f"{RESERVED_EXPERIMENT_SCRIPT_DIR}/{experiment_slug(name)}.sh"


def experiment_verify_script_path(name: str) -> str:
    return f"{RESERVED_EXPERIMENT_SCRIPT_DIR}/{experiment_slug(name)}.verify.sh"


def is_script_slot(path: str) -> bool:
    normalized = PurePosixPath(path)
    if str(normalized) in RESERVED_OVERLAY_SCRIPTS:
        return True
    return str(normalized.parent) == RESERVED_EXPERIMENT_SCRIPT_DIR and normalized.suffix == ".sh"


def is_overlay_path(path: str) -> bool:
    normalized = PurePosixPath(path)
    parts = normalized.parts
    if len(parts) < 2 or parts[0] != RESERVED_SCRIPT_DIR or normalized.is_absolute():
        return False
    if any(part in ("", ".", "..") for part in parts):
        return False
    return not (str(normalized.parent) == RESERVED_EXPERIMENT_SCRIPT_DIR and normalized.name in (".sh", ".verify.sh"))


def is_extra_file(path: str) -> bool:
    return is_overlay_path(path) and not is_script_slot(path)


def is_run_script(path: str) -> bool:
    normalized = PurePosixPath(path)
    if str(normalized) in (
        RESERVED_BUILD_EXPERIMENT_ENVIRONMENT_SCRIPT,
        RESERVED_ACTIVATE_EXPERIMENT_ENVIRONMENT_SCRIPT,
    ):
        return True
    return (
        str(normalized.parent) == RESERVED_EXPERIMENT_SCRIPT_DIR
        and normalized.suffix == ".sh"
        and not normalized.name.endswith(".verify.sh")
    )


WORKSPACE_CONTROL_PREFIXES = (".workspace", ".upload.")
