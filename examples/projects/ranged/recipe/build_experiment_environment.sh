#!/usr/bin/env sh
set -eu

# The project bounds labunits only from below, so pip takes the newest release
# the index holds when this runs.
INDEX=@UPSTREAM_URL@/simple
HOST=$(printf '%s\n' "$INDEX" | sed -E 's#^[a-z]+://([^/:]+).*#\1#')
RUNTIME_ARTIFACT=source/runtime-venv.tar.gz
VENV_DIR=/tmp/ree-venv

rm -rf "$VENV_DIR"
python -m venv "$VENV_DIR"
PIP_DISABLE_PIP_VERSION_CHECK=1 "$VENV_DIR/bin/pip" install --no-cache-dir \
  --index-url "$INDEX" --trusted-host "$HOST" --requirement source/requirements.txt

tar -czf "$RUNTIME_ARTIFACT" -C "$(dirname "$VENV_DIR")" "$(basename "$VENV_DIR")"
