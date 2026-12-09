from __future__ import annotations

import pytest

from repo2ree_testbed.cli_machine import Machine
from repo2ree_testbed.showcase_cases import real_world_cases
from repo2ree_testbed.showcase_replay import replay_showcase

CASES = real_world_cases()


@pytest.mark.parametrize("name", sorted(CASES))
def test_showcase(name: str) -> None:
    machines = Machine.all_of_this_test()
    if not machines:
        pytest.skip(
            "a real-world showcase runs ree on the machines it names: run it with just test-showcase-real-world"
        )
    problems = replay_showcase(name, CASES[name], machines)
    assert not problems, "\n".join(problems)
