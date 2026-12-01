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

python3 - "$ENVIRONMENT" <<'PYTHON'
import hashlib
import sys
import tarfile
import urllib.request
from pathlib import Path

environment = Path(sys.argv[1])
READS = "https://raw.githubusercontent.com/nf-core/test-datasets/0352d53e2f93f46b4d38a057231db9700f0e9d12/illumina/amplicon"
PINNED = {
    "jre.tar.gz": (
        "https://github.com/adoptium/temurin21-binaries/releases/download/jdk-21.0.13.1%2B2/"
        "OpenJDK21U-jre_x64_linux_hotspot_21.0.13.1_2.tar.gz",
        "18f44fab9065217f3ba61d0eef8a7b5f3c3713aa7293001b0d4ac10ede3850f0",
    ),
    "bin/nextflow": (
        "https://github.com/nextflow-io/nextflow/releases/download/v26.04.3/nextflow-26.04.3-dist",
        "280d2307eab75dd0363a8e82cbc7161e31da4129027ea9444dfc4ccc289ad53f",
    ),
    "data/sample1_R1.fastq.gz": (f"{READS}/sample1_R1.fastq.gz", "b7469350e3167dcdeab6a498984030b09af4bbf17e5b5a9e8f95dc3ee352b031"),
    "data/sample1_R2.fastq.gz": (f"{READS}/sample1_R2.fastq.gz", "1fcbddf6dbb6d6508755477859161fa63be14246a85d4a4f75683da3f461e153"),
    "data/sample2_R1.fastq.gz": (f"{READS}/sample2_R1.fastq.gz", "a13f40afead347e42431eb9b845e2dacd915e092ee0e23b1e72dab829370eb44"),
    "data/sample2_R2.fastq.gz": (f"{READS}/sample2_R2.fastq.gz", "c645546def1e66f89d414e022c3abd60d4e70088932b3b0b3bbe35a65eb3fa72"),
}
for name, (url, sha256) in PINNED.items():
    request = urllib.request.Request(url, headers={"User-Agent": "repo2ree-nf-core-demo-build"})
    body = urllib.request.urlopen(request, timeout=600).read()
    if hashlib.sha256(body).hexdigest() != sha256:
        sys.exit(f"{url} is not the pinned download")
    (environment / name).write_bytes(body)
    print(f"fetched {name}")
(environment / "bin/nextflow").chmod(0o755)
with tarfile.open(environment / "jre.tar.gz") as jre:
    jre.extractall(environment / "jre-unpacked", filter="tar")
[unpacked] = (environment / "jre-unpacked").iterdir()
unpacked.rename(environment / "jre")
(environment / "jre-unpacked").rmdir()
(environment / "jre.tar.gz").unlink()
PYTHON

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
