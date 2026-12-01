#!/usr/bin/env sh
set -eu

EXPERIMENT_ENVIRONMENT_ARTIFACT=.repo2ree/artifacts/experiment-environment.tar
ENVIRONMENT="$(pwd)/.repo2ree/environment"

if [ ! -d "$ENVIRONMENT" ]; then
  mkdir -p "$ENVIRONMENT"
  tar -xf "$EXPERIMENT_ENVIRONMENT_ARTIFACT" -C "$ENVIRONMENT"
fi

# The test profile's samplesheet, naming the reads where this workspace holds them.
DATA="$ENVIRONMENT/data"
printf 'sample,fastq_1,fastq_2\nSAMPLE1_PE,%s,%s\nSAMPLE2_PE,%s,%s\nSAMPLE3_SE,%s,\nSAMPLE3_SE,%s,\n' \
  "$DATA/sample1_R1.fastq.gz" "$DATA/sample1_R2.fastq.gz" "$DATA/sample2_R1.fastq.gz" "$DATA/sample2_R2.fastq.gz" \
  "$DATA/sample1_R1.fastq.gz" "$DATA/sample2_R1.fastq.gz" > "$ENVIRONMENT/samplesheet.csv"

# Nextflow offline: the plugin and every image from the environment, nothing from the network.
export JAVA_HOME="$ENVIRONMENT/jre"
export PATH="$ENVIRONMENT/bin:$JAVA_HOME/bin:$PATH"
export NXF_HOME="$ENVIRONMENT/nxf"
export NXF_APPTAINER_CACHEDIR="$ENVIRONMENT/images"
export NXF_SINGULARITY_CACHEDIR="$ENVIRONMENT/images"
export NXF_OFFLINE=true
export NXF_ANSI_LOG=false
export NF_CORE_DEMO_SAMPLESHEET="$ENVIRONMENT/samplesheet.csv"
exec "$@"
