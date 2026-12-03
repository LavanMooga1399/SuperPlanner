#!/bin/sh
# HA profile (M10-DESIGN 9.2), runs once on the first start of an empty primary volume (docker-entrypoint-initdb.d):
# creates the replication role and allows replication connections from the internal network.
set -eu
if [ -z "${SP_REPL_PASSWORD:-}" ]; then
  echo "primary-init: SP_REPL_PASSWORD not set, no replication role (HA profile off)"
  exit 0
fi
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
  -c "CREATE ROLE \"${SP_REPL_USER:-replicator}\" WITH REPLICATION LOGIN PASSWORD '${SP_REPL_PASSWORD}'"
echo "host replication ${SP_REPL_USER:-replicator} all scram-sha-256" >> "$PGDATA/pg_hba.conf"
