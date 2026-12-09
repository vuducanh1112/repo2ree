#!/usr/bin/env sh
set -eu

awk '/^slope: / { d = $2 - 1.991; ok = d >= -0.005 && d <= 0.005 } END { exit !ok }' result.txt
[ "$(tail -n +2 fit.csv | wc -l)" -eq 10 ]
python3 .ree/check_figure.py
