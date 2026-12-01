#!/usr/bin/env sh
set -eu

# The claim: every file the pipeline's own nf-test snapshot pins by checksum is the authors' (20 of them: the
# trimmed reads, cowpy's output, and MultiQC's tables of FastQC's results). nf-test checksums a gzip file by
# what it holds, not by its bytes, so the reads are compared decompressed. The reports and archives the
# snapshot leaves out carry the time of the run.
python3 - <<'PYTHON'
import gzip
import hashlib
import json
import sys
from pathlib import Path

snapshot = json.loads(Path("tests/default.nf.test.snap").read_text())
expected = dict(item.rsplit(":md5,", 1) for item in snapshot["-profile test"]["content"][2])
found: dict[str, set[str]] = {}
for path in Path("results").rglob("*"):
    if path.is_file() and path.name in expected:
        content = gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()
        found.setdefault(path.name, set()).add(hashlib.md5(content).hexdigest())
wrong = sorted(name for name in expected if found.get(name) != {expected[name]})
for name in wrong:
    print(f"{name}: expected {expected[name]}, found {sorted(found.get(name, ())) or 'nothing'}", file=sys.stderr)
if wrong:
    sys.exit(f"{len(wrong)} of the {len(expected)} files the snapshot pins are not the authors'")
print(f"all {len(expected)} files the snapshot pins are the authors'")
PYTHON
