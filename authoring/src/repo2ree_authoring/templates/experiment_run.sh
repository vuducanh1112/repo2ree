#!/usr/bin/env sh
set -eu

# Run script — runs the experiment inside the activated experiment environment and writes the outputs it
# declares. Runs from the workspace root: the source as acquired, beside .ree/. A project that came in an
# archive's top-level folder is in that folder; `ree status` and acquire-source say where. As it comes it
# runs nothing and fails: write the experiment's command, for example
#
#   cd PROJECT_FOLDER   # only if acquire-source said the project lies in a folder
#   python main.py > results.txt

echo "this run script runs nothing yet: write the experiment's command in it" >&2
exit 1
