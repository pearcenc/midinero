#!/bin/sh
# The container's one decision, made once and written down (story #0214).
#
# In a checkout the schema and the code move separately, and a human runs
# `make migrate` deliberately. In a
# container they arrive together, so **this entrypoint brings the schema to head
# before the app serves anything**. One process owns the SQLite file (#0303).
#
# MIDINERO_MIGRATE_ON_START=0 hands the job back to the operator. It does not
# make the question go away: app/schema_version.py refuses to serve against a
# database that is not at this build's revision, in either direction, so the
# choice cannot silently become "neither". A boot that finds the schema behind
# head — or ahead of it, which is the rollback case — fails loudly here instead
# of failing one request at a time later.
set -eu

if [ "${MIDINERO_MIGRATE_ON_START:-1}" = "0" ]; then
  echo "> MIDINERO_MIGRATE_ON_START=0 — not applying migrations."
  echo "  The app will refuse to start unless the schema is already at head."
else
  echo "> applying migrations"
  python -m app.migrate
fi

# The bind is the app's decision, not this script's (#0307): app.serve reads
# MIDINERO_HOST/MIDINERO_PORT, and app/bind.py has already refused a non-loopback
# bind that would hand Admin to an unidentified request. The image sets
# MIDINERO_HOST=0.0.0.0 because a container's own namespace is where it must
# listen; whoever runs it says where the perimeter is.
echo "> starting midinero"
export MIDINERO_CONTAINER=1
exec python -m app.serve
