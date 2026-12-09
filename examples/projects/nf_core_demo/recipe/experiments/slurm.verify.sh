#!/usr/bin/env sh
set -eu

# The claim: every file the pipeline's own nf-test snapshot pins by checksum is the authors' (20 of them: the
# trimmed reads, cowpy's output, and MultiQC's tables of FastQC's results). nf-test checksums a gzip file by
# what it holds, not by its bytes, so the reads are compared decompressed. The reports and archives the
# snapshot leaves out carry the time of the run.
python3 .ree/check_snapshot.py

# And Nextflow ran every process as a Slurm job of its own: its trace names a job for each, and no two alike.
python3 - <<'PYTHON'
import csv
import sys

with open("slurm-trace.tsv", newline="") as trace:
    tasks = list(csv.DictReader(trace, delimiter="\t"))
jobs = [task["native_id"] for task in tasks]
if not tasks or not all(job.isdigit() for job in jobs) or len(set(jobs)) != len(jobs):
    sys.exit(f"not every process ran as a Slurm job of its own: {jobs}")
if any(task["status"] != "COMPLETED" for task in tasks):
    sys.exit("not every process completed")
print(f"{len(tasks)} processes, each a Slurm job Nextflow submitted: {', '.join(jobs)}")
PYTHON
