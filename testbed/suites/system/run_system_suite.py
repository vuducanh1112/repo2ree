#!/usr/bin/env python3
import sys
from pathlib import Path

from repo2ree_testbed.pytest_suite import run
from repo2ree_testbed.stack.environments import EnvironmentName

DOCKER_TESTS = "testbed/suites/system/test_docker.py::"
KILLS_ITS_WORKBENCH = (
    "testbed/suites/system/test_failures.py::test_a_store_outlives_its_workbench_killed_during_a_build",
)


def machine_of(node: str) -> str:
    if node.startswith(DOCKER_TESTS):
        return EnvironmentName.DOCKER
    if node in KILLS_ITS_WORKBENCH:
        return ""
    return EnvironmentName.BARE


if __name__ == "__main__":
    sys.exit(run(Path(__file__).resolve().parent, machine=machine_of))
