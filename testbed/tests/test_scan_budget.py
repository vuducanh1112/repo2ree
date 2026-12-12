from repo2ree_core.execution.environment import SCAN_BUDGET_VARIABLE as READ_BY_REE
from repo2ree_testbed.stack.services import LOCAL_WORKBENCH_SCAN_BUDGET_S, SCAN_BUDGET_VARIABLE


def test_a_local_workbench_gives_its_scans_the_budget_through_the_variable_ree_reads() -> None:
    assert SCAN_BUDGET_VARIABLE == READ_BY_REE
    assert LOCAL_WORKBENCH_SCAN_BUDGET_S > 0
