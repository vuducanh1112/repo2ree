#!/usr/bin/env sh
set -eu

# Virtual environment build: install the project's requirements into a venv and
# pack it as the runtime artifact, on this machine and its Python.
# Runs from the workspace root: the source as acquired, beside .ree/. A project that came in an archive's
# top-level folder is in that folder; `ree status` and acquire-source say where.

REQUIREMENTS="requirements.txt"
# Outside the workspace, and this REE's own: a venv bakes absolute paths, so it is
# restored to this same directory, and REEs side by side must not share one.
VENV_DIR="/tmp/ree-venv"
# Where the packed venv lands: the experiment environment path the REE declares,
# runtime-venv.tar.gz unless you change it with ree patch-ree-definition --artifact-path.
RUNTIME_ARTIFACT="runtime-venv.tar.gz"

rm -rf "$VENV_DIR"
python3 -m venv "$VENV_DIR"
if [ -f "$REQUIREMENTS" ]; then
  PIP_DISABLE_PIP_VERSION_CHECK=1 "$VENV_DIR/bin/pip" install --no-cache-dir --requirement "$REQUIREMENTS"
else
  echo "no $REQUIREMENTS: the venv gets no packages; set REQUIREMENTS if the project lists them elsewhere" >&2
fi
tar -czf "$RUNTIME_ARTIFACT" -C "$(dirname "$VENV_DIR")" "$(basename "$VENV_DIR")"
