#!/bin/sh
# Tables, indices, the vocabularies (queued for the worker), and a depositor whose token is the last line printed.
set -eu
invenio db init create
invenio files location create --default local file:///srv/files
# The fixtures' users hold the admin role, so it must exist before them.
invenio roles create admin
invenio access allow superuser-access role admin
invenio index init
invenio rdm-records custom-fields init
invenio communities custom-fields init
invenio rdm-records fixtures
invenio users create "$INVENIORDM_DEPOSITOR" --password "$INVENIORDM_DEPOSITOR_PASSWORD" --active --confirm
echo "API_TOKEN=$(invenio tokens create --name repo2ree --user "$INVENIORDM_DEPOSITOR" | tail -n 1)"
