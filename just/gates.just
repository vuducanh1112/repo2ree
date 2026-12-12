# The gates, and the tiers the assurance gate runs. This file is protected (zones.toml, gates):
# what runs and how it is judged decide what a receipt covers, so it changes apart
# from the product it judges.

# The receipt records the exact tree only after every prerequisite passes;
# the pre-commit hook performs the cheap content comparison later.
# Run the fast checks, documentation build, and unit tests, then certify the tree.
[group('Release gates')]
commit-gate: check build-docs test-unit
    python -m scripts.gates.commit_gate write
    @echo ">> commit gate green — receipt written for the current tree"

# Require the current clean content to have passed the commit gate.
[private]
_require-current-commit-gate:
    python -m scripts.gates.commit_gate verify

# Each tier, run per test, the way the gate runs it: on stores the stack owns. `exit_on` is `tests`
# (fail when a test failed) or `run` (fail only when the run broke, for the gate, which judges the
# tests itself). With `select` (parts of test ids) it
# runs only those tests, which the gate never asks for and never certifies.
[private]
[metadata("runs", "gui/tests/e2e-instant")]
_tier-gui-instant jobs exit_on *select: (_load-environment "docker") (_load-environment "bare")
    python -m repo2ree_testbed e2e --project e2e-gui-instant --per-test --exit-on {{ quote(exit_on) }} --jobs {{ quote(jobs) }} --compute-locations 1 --cli-bundle {{ quote(E2E_CLI_BUNDLE) }} --tools-bundle {{ quote(E2E_TOOLS_BUNDLE) }} {{ if select != "" { "--select " + quote(select) } else { "" } }}

[private]
[metadata("runs", "testbed/suites/system")]
_tier-system jobs exit_on *select: (_load-environment "docker") (_load-environment "bare")
    python -m repo2ree_testbed e2e --script {{ quote(ROOT + "/testbed/suites/system/run_system_suite.py") }} --tier e2e-system --per-test --exit-on {{ quote(exit_on) }} --jobs {{ quote(jobs) }} --compute-locations 1 --sigstore --cli-bundle {{ quote(E2E_CLI_BUNDLE) }} --tools-bundle {{ quote(E2E_TOOLS_BUNDLE) }} {{ if select != "" { "--select " + quote(select) } else { "" } }}

[private]
[metadata("runs", "testbed/suites/faults")]
_tier-faults jobs exit_on *select:
    python -m repo2ree_testbed e2e --script {{ quote(ROOT + "/testbed/suites/faults/run_fault_suite.py") }} --tier e2e-faults --per-test --exit-on {{ quote(exit_on) }} --jobs {{ quote(jobs) }} --cli-bundle {{ quote(E2E_CLI_BUNDLE) }} --tools-bundle {{ quote(E2E_TOOLS_BUNDLE) }} {{ if select != "" { "--select " + quote(select) } else { "" } }}

# Each exercise case on a machine of its own with no service on it, where its test runs `ree` itself; the REEs'
# histories it keeps are the behaviour evidence.
[private]
[metadata("runs", "testbed/suites/exercise/run_exercise_suite.py", "exercises")]
_tier-cli jobs exit_on *select: (_load-environment "bare")
    python -m repo2ree_testbed e2e --script {{ quote(ROOT + "/testbed/suites/exercise/run_exercise_suite.py") }} --tier e2e-cli --per-test --no-control-plane --exit-on {{ quote(exit_on) }} --jobs {{ quote(jobs) }} {{ if select != "" { "--select " + quote(select) } else { "" } }}

# Every tier at once, each in a run directory of its own that names this invocation. A tier fails
# only when its run broke; which tests failed is certify's to judge.
[private]
[parallel]
_gated-tiers jobs: (_tier-system jobs "run") (_tier-gui-instant jobs "run") (_tier-faults jobs "run") (_tier-cli jobs "run")

# A test is accepted when it passed and its behaviour passed, or it is excused by
# assurance/checker/expected-verdicts.toml (as every xfail must be) and left exactly those rules open.
# The suite together must reach every specified rule, edge, and message the same file does not excuse.
# Run the per-test e2e tiers on HEAD, assess every test's behaviour, judge it, and certify HEAD's tree.
[group('Release gates')]
assurance-gate jobs=E2E_JOBS: _require-clean-tree build-e2e-bundles (_gated-tiers jobs) (assess-behaviour "--invocation" REPO2REE_TEST_RUN_ID)
    python -m scripts.gates.assurance_gate certify --invocation "$REPO2REE_TEST_RUN_ID"

# Require an assurance-gate receipt for HEAD's clean tree.
[private]
_require-current-assurance-gate:
    python -m scripts.gates.assurance_gate verify

# Never on a staged tree: a zone entry lands in a commit of its own beside the files it claims, so
# the tree between the two disagrees by design. Milliseconds, so no receipt: publish-gate runs it.
# Require every tracked file on HEAD to have a zone and every zone entry to claim a file.
[group('Release gates')]
zones-gate: _require-clean-tree
    python scripts/zones.py verify
    @echo ">> zones gate green — every file has a zone and every zone entry a file"

# Run each tier a gate needs that this machine can prove and has no current receipt for, certifying each run.
[private]
_run-missing-tiers gate:
    #!/usr/bin/env bash
    set -euo pipefail
    missing=$(python -m scripts.gates.tiers missing {{ quote(gate) }} --platforms {{ quote(PUBLISH_PLATFORMS) }})
    while read -r tier recipe; do
        [[ -n "$tier" ]] || continue
        echo ">> {{ gate }} needs a current $tier receipt: just $recipe"
        just --justfile {{ quote(ROOT + "/justfile") }} "$recipe"
        python -m scripts.gates.tiers certify --tier "$tier"
    done <<< "$missing"

# Show what a gate needs for HEAD, what proves each part already, and the command for each gap.
[group('Release gates')]
gate-plan gate="publish-gate":
    python -m scripts.gates.tiers plan {{ quote(gate) }} --platforms {{ quote(PUBLISH_PLATFORMS) }}

# Prove the showcase tiers, browser and API, on every platform in PUBLISH_PLATFORMS: run each here unless this platform has a current receipt, then require them all.
[group('Release gates')]
showcase-gate: _require-clean-tree (_run-missing-tiers "showcase-gate")
    python -m scripts.gates.tiers require showcase-gate --platforms {{ quote(PUBLISH_PLATFORMS) }}
    @echo ">> showcase gate green on {{ PUBLISH_PLATFORMS }}"

# Run the complete pre-publish gate and certify the local image set for this machine's platform: tiers with a current receipt are not run again.
[group('Release gates')]
publish-gate: _require-clean-tree _require-current-commit-gate _require-current-assurance-gate zones-gate (_run-missing-tiers "publish-gate") build-images
    #!/usr/bin/env bash
    set -euo pipefail
    python -m scripts.gates.tiers require publish-gate --platforms {{ quote(PUBLISH_PLATFORMS) }}
    python -m repo2ree_testbed image-suite --suite showcase --compute-locations {{ quote(DEFAULT_STACK_LOCATIONS) }} --images local
    revision=$(git describe --always)
    receipt=$(python -m scripts.gates.publish_gate path .receipts)
    python -m scripts.gates.publish_gate write "$receipt" "$revision"
    echo ">> publish gate green — certified the local image set for $revision ($receipt)"
    echo ">> on the pushing host: just publish-candidate; elsewhere: just archive-images, then on the pushing host just machine fetch-archives <machine>"
