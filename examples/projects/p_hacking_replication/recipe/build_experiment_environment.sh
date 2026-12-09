#!/usr/bin/env sh
set -eu

# R 4.4.3, the version renv.lock names, from Rocker by digest; Quarto, which run_all.R renders with and
# the lock does not pin, by its release checksum. renv restores the lock's packages, from its dated
# Posit Package Manager snapshot, into R's site library, and the project's own renv activation is
# switched off, so every R process sees them: Rscript and the one Quarto starts per document alike.
IMAGE=ree-p-hacking-replication:experiment-environment
EXPERIMENT_ENVIRONMENT_ARTIFACT=.repo2ree/artifacts/experiment-environment.tar

CONTEXT=$(mktemp -d)
trap 'rm -rf "$CONTEXT"' EXIT
cp renv.lock "$CONTEXT/renv.lock"
cp .ree/Dockerfile "$CONTEXT/Dockerfile"

docker build --tag "$IMAGE" "$CONTEXT"

mkdir -p "$(dirname "$EXPERIMENT_ENVIRONMENT_ARTIFACT")"
docker save "$IMAGE" --output "$EXPERIMENT_ENVIRONMENT_ARTIFACT"
