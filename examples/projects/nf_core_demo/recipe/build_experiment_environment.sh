#!/usr/bin/env sh
set -eu

# Everything a run of the pipeline needs, in one archive, so that no run reaches the network: a JRE, Nextflow
# 26.04.3 (the version the pipeline's nf-test snapshot was taken with), the nf-schema plugin, every process
# image, and the test profile's reads. Each download is pinned by its checksum, the reads by the commit of
# nf-core/test-datasets they are fetched from (the test profile names a branch).
EXPERIMENT_ENVIRONMENT_ARTIFACT=.repo2ree/artifacts/experiment-environment.tar
ENVIRONMENT=.repo2ree/build/environment

rm -rf "$ENVIRONMENT"
mkdir -p "$ENVIRONMENT/bin" "$ENVIRONMENT/data"

python3 .ree/fetch_pinned.py "$ENVIRONMENT"

# The test profile once, online, with Nextflow's caches in the environment: it pulls the plugin and every
# process image under the names it will look them up by in a run, which no list of images could promise.
ROOT=$(pwd)
SCRATCH=$(mktemp -d)
trap 'rm -rf "$SCRATCH"' EXIT
DATA="$ROOT/$ENVIRONMENT/data"
printf 'sample,fastq_1,fastq_2\nSAMPLE1_PE,%s,%s\nSAMPLE2_PE,%s,%s\nSAMPLE3_SE,%s,\nSAMPLE3_SE,%s,\n' \
  "$DATA/sample1_R1.fastq.gz" "$DATA/sample1_R2.fastq.gz" "$DATA/sample2_R1.fastq.gz" "$DATA/sample2_R2.fastq.gz" \
  "$DATA/sample1_R1.fastq.gz" "$DATA/sample2_R1.fastq.gz" > "$SCRATCH/samplesheet.csv"
JAVA_HOME="$ROOT/$ENVIRONMENT/jre" \
PATH="$ROOT/$ENVIRONMENT/bin:$ROOT/$ENVIRONMENT/jre/bin:$PATH" \
NXF_HOME="$ROOT/$ENVIRONMENT/nxf" \
NXF_APPTAINER_CACHEDIR="$ROOT/$ENVIRONMENT/images" \
NXF_SINGULARITY_CACHEDIR="$ROOT/$ENVIRONMENT/images" \
NXF_ANSI_LOG=false \
  nextflow -log "$SCRATCH/nextflow.log" run . -profile test,apptainer -process.executor local \
    --input "$SCRATCH/samplesheet.csv" --outdir "$SCRATCH/results" -work-dir "$SCRATCH/work"
rm -rf .nextflow

mkdir -p "$(dirname "$EXPERIMENT_ENVIRONMENT_ARTIFACT")"
tar -cf "$EXPERIMENT_ENVIRONMENT_ARTIFACT" -C "$ENVIRONMENT" .
rm -rf "$ENVIRONMENT"
echo "experiment environment: $(du -h "$EXPERIMENT_ENVIRONMENT_ARTIFACT" | cut -f1), images: $(tar -tf "$EXPERIMENT_ENVIRONMENT_ARTIFACT" | grep -c '[.]img$')"
