#!/usr/bin/env bash
# Create the shared authentication key inside each container, then drop root.
set -euo pipefail
: "${MONGO_CLUSTER_KEY:?MONGO_CLUSTER_KEY is required}"
umask 077
printf '%s' "$MONGO_CLUSTER_KEY" > /tmp/safarlink-mongodb-keyfile
chown mongodb:mongodb /tmp/safarlink-mongodb-keyfile
chmod 400 /tmp/safarlink-mongodb-keyfile
exec gosu mongodb "$@" --keyFile /tmp/safarlink-mongodb-keyfile
