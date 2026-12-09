#!/usr/bin/env sh
set -eu

# The capsule's own environment/Dockerfile, pinned. It starts from Code Ocean's R 4.4.2 image, here by digest,
# and installs its packages from Posit Package Manager's latest binaries, here as they were on 2026-05-04, the
# day the capsule's version 1.0 was published; patchwork it installs from GitHub as it is on the day of the
# build, here at the commit that was its newest on that day. plm, which the third stage loads and the capsule
# does not install (its run.sh runs the projection alone), comes from the same day. The versions installed are
# listed in /opt/r-packages.tsv.
IMAGE=ree-heat-suicide-projection:experiment-environment
EXPERIMENT_ENVIRONMENT_ARTIFACT=.repo2ree/artifacts/experiment-environment.tar

CONTEXT=$(mktemp -d)
trap 'rm -rf "$CONTEXT"' EXIT
cp .ree/Dockerfile "$CONTEXT/Dockerfile"

docker build --tag "$IMAGE" "$CONTEXT"

mkdir -p "$(dirname "$EXPERIMENT_ENVIRONMENT_ARTIFACT")"
docker save "$IMAGE" --output "$EXPERIMENT_ENVIRONMENT_ARTIFACT"
