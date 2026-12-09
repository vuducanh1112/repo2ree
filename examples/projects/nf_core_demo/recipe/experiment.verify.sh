#!/usr/bin/env sh
set -eu

# The claim: every file the pipeline's own nf-test snapshot pins by checksum is the authors' (20 of them: the
# trimmed reads, cowpy's output, and MultiQC's tables of FastQC's results). nf-test checksums a gzip file by
# what it holds, not by its bytes, so the reads are compared decompressed. The reports and archives the
# snapshot leaves out carry the time of the run.
python3 .ree/check_snapshot.py
