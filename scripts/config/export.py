#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from repo2ree_api.settings import Settings
from repo2ree_workbench.config import WorkbenchEnvironment

ROOT = Path(__file__).resolve().parents[2]

NON_SERVICE_ENVIRONMENT: dict[str, tuple[str, str]] = {
    "BASH_SOURCE": ("bash", "external"),
    "COVERAGE_FILE": ("coverage", "external"),
    "DEPLOY_ENV": ("protocol", "runtime"),
    "DOCKERHUB_NAMESPACE": ("publishing", "deployment"),
    "DOCKERHUB_REGISTRY": ("publishing", "deployment"),
    "CHAOS_SEEDS": ("chaos-suite", "internal"),
    "CHAOS_STEPS": ("chaos-suite", "internal"),
    "E2E_API_BASE_URL": ("playwright", "internal"),
    "E2E_RECORDING_DIR": ("test-recording", "internal"),
    "E2E_BASE_URL": ("playwright", "internal"),
    "E2E_GIT_ORIGIN_URL": ("playwright", "internal"),
    "E2E_TARBALL_ORIGIN_URL": ("playwright", "internal"),
    "E2E_GUI_PORT": ("playwright", "internal"),
    "E2E_ARCHIVE_DIR": ("testbed", "internal"),
    "E2E_KEPT_REE_DIR": ("testbed", "internal"),
    "E2E_SYSTEM_PYTEST_ARGS": ("testbed", "internal"),
    "E2E_TEST_DIR": ("testbed", "internal"),
    "E2E_UPSTREAM_DIR": ("testbed", "internal"),
    "E2E_UPSTREAM_URL": ("testbed", "internal"),
    "EXERCISE_CASES": ("exercise-suite", "internal"),
    "EXERCISE_EXAMPLES": ("exercise-suite", "internal"),
    "EXERCISE_KEEP": ("exercise-suite", "internal"),
    "EXERCISE_STEPS": ("exercise-suite", "internal"),
    "GHCR_NAMESPACE": ("publishing", "deployment"),
    "GHCR_REGISTRY": ("publishing", "deployment"),
    "GIT_INDEX_FILE": ("git", "external"),
    "GIT_SSL_CAINFO": ("git", "external"),
    "HOSTNAME": ("container-runtime", "external"),
    "IMAGE_CANDIDATE_REV": ("publishing", "deployment"),
    "PUBLISH_PLATFORMS": ("publishing", "deployment"),
    "IMAGE_TAG": ("publishing", "deployment"),
    "IMAGE_VALIDATION_REGISTRY": ("publishing", "deployment"),
    "JUST_TIME": ("just", "external"),
    "LOG_LEVEL": ("protocol", "runtime"),
    "NIX_SSL_CERT_FILE": ("nix", "external"),
    "OTEL_EXPORTER_OTLP_HEADERS": ("opentelemetry", "external"),
    "PATH": ("operating-system", "external"),
    "PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH": ("playwright", "external"),
    "PYTHONPATH": ("python", "external"),
    "PYTHON_SLIM_IMAGE": ("playwright", "internal"),
    "REGISTRIES": ("publishing", "deployment"),
    "REPO2REE_ASSURANCE_DIR": ("test-recording", "internal"),
    "REPO2REE_BACKEND_IMAGE": ("compose", "deployment"),
    "REPO2REE_BUILD_REVISION": ("protocol", "build"),
    "REPO2REE_CLI_BUNDLE": ("workbench", "deployment"),
    "REPO2REE_GUI_IMAGE": ("compose", "deployment"),
    "REPO2REE_NETWORK": ("compose", "deployment"),
    "REPO2REE_API_WS_URL": ("compose", "deployment"),
    "REPO2REE_STORE_DIR": ("compose", "deployment"),
    "REPO2REE_STORE_ID": ("compose", "deployment"),
    "REPO2REE_WORKBENCH_CONTAINER": ("compose", "internal"),
    "REPO2REE_WORKBENCH_IMAGE": ("compose", "deployment"),
    "REPO2REE_WORKBENCH_STATE_VOLUME": ("compose", "deployment"),
    "REPO2REE_JUST_TIMING": ("just-timing", "internal"),
    "REPO2REE_MACHINE": ("testbed", "internal"),
    "REPO2REE_JUNIT_DIR": ("testbed", "internal"),
    "PLAYWRIGHT_JUNIT_OUTPUT_FILE": ("testbed", "internal"),
    "REPO2REE_MACHINES": ("testbed", "internal"),
    "REPO2REE_TEST_RUN_DIR": ("test-recording", "internal"),
    "REPO2REE_TEST_RUN_ID": ("test-recording", "internal"),
    "REPO2REE_TOOLS_BIN": ("executor", "internal"),
    "REPO2REE_TOOLS_CA_BUNDLE": ("executor", "internal"),
    "REPO2REE_TOOLS_BUNDLE": ("workbench", "deployment"),
    "REE_LAUNCH": ("reproducer", "runtime"),
    "REE_LAUNCH_OPTIONS": ("reproducer", "runtime"),
    "REPRODUCE_REFETCH": ("reproducer", "runtime"),
    "SERVICE_VERSION": ("protocol", "runtime"),
    "SLURM_JOB_ID": ("slurm", "external"),
    "SLURM_STEP_ID": ("slurm", "external"),
    "SSL_CERT_FILE": ("operating-system", "external"),
    "STACK_BACKEND_IMAGE": ("image-stack", "internal"),
    "STACK_GUI_IMAGE": ("image-stack", "internal"),
    "STACK_WORKBENCH_IMAGE": ("image-stack", "internal"),
    "TRACEPARENT": ("tracing", "internal"),
    "TRACE_RELAY": ("tracing", "internal"),
    "VITEST": ("vitest", "external"),
    "VITE_API_BASE_URL": ("gui", "build"),
    "VITE_BUILD_REVISION": ("gui", "build"),
    "VITE_GITHUB_URL": ("gui", "build"),
    "XDG_CACHE_HOME": ("operating-system", "external"),
}

ENVIRONMENT_PATTERNS: dict[str, tuple[str, str]] = {
    r"^REPO2REE_TOOL_[A-Z0-9_]+$": ("tool-injection", "internal"),
}

MODELS = (
    ("api", Settings),
    ("workbench", WorkbenchEnvironment),
)


def build_environment() -> dict[str, Any]:
    variables: dict[str, dict[str, Any]] = {}
    schemas: dict[str, dict[str, Any]] = {}
    for owner, model in MODELS:
        schema = model.model_json_schema()
        schemas[owner] = schema
        for name, field_schema in schema.get("properties", {}).items():
            variables[name] = {
                "owner": owner,
                "kind": "runtime",
                "schema": field_schema,
            }
    for name, (owner, kind) in NON_SERVICE_ENVIRONMENT.items():
        variables.setdefault(name, {"owner": owner, "kind": kind, "schema": {"type": "string"}})
    return {
        "version": 1,
        "patterns": {
            pattern: {"owner": owner, "kind": kind, "schema": {"type": "string"}}
            for pattern, (owner, kind) in sorted(ENVIRONMENT_PATTERNS.items())
        },
        "variables": dict(sorted(variables.items())),
        "serviceSchemas": schemas,
    }


def rendered_environment() -> str:
    return json.dumps(build_environment(), indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--show", metavar="OWNER", required=True)
    args = parser.parse_args()
    environment = json.loads(rendered_environment())
    for name, detail in environment["variables"].items():
        if args.show == "all" or detail["owner"] == args.show:
            default = detail["schema"].get("default", "<required>")
            print(f"{name:42} {detail['owner']:12} {detail['kind']:10} default={default}")
    for pattern, detail in environment["patterns"].items():
        if args.show == "all" or detail["owner"] == args.show:
            print(f"{pattern:42} {detail['owner']:12} {detail['kind']:10} pattern")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
