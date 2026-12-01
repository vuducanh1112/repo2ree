#!/usr/bin/env sh
set -eu

# The pipeline's test profile with Nextflow's local executor: every process on this machine, in its image.
rm -rf results
nextflow run . -profile test,apptainer -process.executor local \
  --input "$NF_CORE_DEMO_SAMPLESHEET" --outdir results
