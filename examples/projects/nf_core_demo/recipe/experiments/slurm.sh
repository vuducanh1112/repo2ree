#!/usr/bin/env sh
set -eu

# The same test profile with Nextflow's Slurm executor: ree starts Nextflow and nothing else, and Nextflow
# submits each process to the cluster itself. Its trace names the Slurm job each process ran as.
rm -rf results
nextflow run . -profile test,apptainer -process.executor slurm \
  --input "$NF_CORE_DEMO_SAMPLESHEET" --outdir results -with-trace slurm-trace.tsv
