from __future__ import annotations

from cli_client import CliClient
from journey import author_seal_and_review
from typed_client import NewRee

from repo2ree_testbed.showcases import NF_CORE_DEMO


def test_a_nextflow_pipeline_reproduces_offline_with_nextflow_scheduling_its_own_processes_on_slurm(
    client: CliClient, new_ree: NewRee, reviewer: CliClient, new_reviewer_ree: NewRee
) -> None:
    reviewed = author_seal_and_review(
        client,
        new_ree,
        reviewer,
        new_reviewer_ree,
        NF_CORE_DEMO,
        "nf-core/demo 1.2.0, its test profile on the processes' own images, locally and on a Slurm cluster.",
    )
    assert reviewed.lfs_files == ()
    assert reviewed.verdicts == {experiment.name: experiment.verdict for experiment in NF_CORE_DEMO.experiments}, (
        "the reports and archives carry the time of the run: only the verify, on the snapshot's files, can agree"
    )
