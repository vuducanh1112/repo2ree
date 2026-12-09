#!/usr/bin/env sh
set -eu

# Verify script — checks that the experiment produced its claimed result. Runs from the workspace root, in the
# working environment (not the experiment environment), after the run script; exit 0 = verified. As it comes
# it checks nothing and fails: check the outputs, or `ree templates experiment_verify` lists checks to
# start from. A verification that checks nothing on purpose is `exit 0`, said here.

echo "this verify script checks nothing yet: write the check of the outputs in it" >&2
exit 1
