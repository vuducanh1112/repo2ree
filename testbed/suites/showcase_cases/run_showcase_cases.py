#!/usr/bin/env python3
import os
import sys

from repo2ree_testbed.pytest_suite import run
from repo2ree_testbed.showcase_cases import CLI_SHOWCASE_SUITES, cli_machine_of

if __name__ == "__main__":
    os.environ["E2E_SHOWCASE_SURFACE"] = "cli"
    sys.exit(run(*CLI_SHOWCASE_SUITES, machine=cli_machine_of))
