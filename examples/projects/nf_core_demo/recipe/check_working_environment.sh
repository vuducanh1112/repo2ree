#!/usr/bin/env sh
set -eu

fail() {
  echo "check_working_environment: $*" >&2
  exit 1
}

# Every process image nf-core/demo pins is linux/amd64, and the JRE the build fetches is its x86_64 release.
NEEDED_KB=$((5 * 1024 * 1024))

[ "$(uname -m)" = x86_64 ] || fail "needs an x86_64 machine, this is $(uname -m)"
# Nextflow runs each process in its image through Apptainer; the build fetches with Python, as the machine
# need have neither curl nor wget.
command -v apptainer >/dev/null 2>&1 || fail "Apptainer is not installed"
command -v python3 >/dev/null 2>&1 || fail "python3 is not installed"
command -v tar >/dev/null 2>&1 || fail "tar is not installed"
# The slurm experiment has Nextflow submit every process to this machine's cluster.
command -v sbatch >/dev/null 2>&1 || fail "sbatch is not installed: no Slurm cluster to submit to"
sinfo --noheader --states=idle,mixed 2>/dev/null | grep -q . || fail "the Slurm cluster has no node to run on"

FREE_KB=$(df -Pk . | awk 'NR == 2 { print $4 }')
[ "$FREE_KB" -ge "$NEEDED_KB" ] || fail "needs 5 GB free here, has $((FREE_KB / 1024 / 1024)) GB"

echo "working environment: $(uname -srm), $(apptainer --version), $(sinfo --version), $((FREE_KB / 1024 / 1024)) GB free"
