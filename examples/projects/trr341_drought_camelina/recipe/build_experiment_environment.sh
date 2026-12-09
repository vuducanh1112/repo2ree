#!/usr/bin/env sh
set -eu

# The ARC's own workflows/R_environment/Dockerfile is a draft, never built: it names R 4.5.3 and the versions
# of eight packages the Methods give, and takes everything else from CRAN as it is on the day of the build.
# This one builds it pinned. R 4.5.3 from Rocker by digest; every package from Posit Package Manager as it
# was on 2026-08-31, the last day on which it served seven of the eight at the Methods' versions (lme4 2.0-6,
# nlme 3.1-170, glmmTMB 1.1.14, emmeans 2.0.4, vegan 2.7-5, patchwork 1.3.2, tidyverse 2.0.0); blme 1.0-8,
# the eighth, came out after vegan 2.7-5 was gone, and comes from a later day. The versions installed are
# listed in /opt/r-packages.tsv.
IMAGE=ree-trr341-drought-camelina:experiment-environment
EXPERIMENT_ENVIRONMENT_ARTIFACT=.repo2ree/artifacts/experiment-environment.tar

CONTEXT=$(mktemp -d)
trap 'rm -rf "$CONTEXT"' EXIT
cp .ree/Dockerfile "$CONTEXT/Dockerfile"

docker build --tag "$IMAGE" "$CONTEXT"

mkdir -p "$(dirname "$EXPERIMENT_ENVIRONMENT_ARTIFACT")"
docker save "$IMAGE" --output "$EXPERIMENT_ENVIRONMENT_ARTIFACT"
