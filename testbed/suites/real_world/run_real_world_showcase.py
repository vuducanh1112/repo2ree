#!/usr/bin/env python3
import sys

from repo2ree_testbed.pytest_suite import run
from repo2ree_testbed.showcase_cases import real_world_machine_of
from repo2ree_testbed.showcases import REAL_WORLD_SUITE

if __name__ == "__main__":
    sys.exit(run(REAL_WORLD_SUITE, machine=real_world_machine_of))
