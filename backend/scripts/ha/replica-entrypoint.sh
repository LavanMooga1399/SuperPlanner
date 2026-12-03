#!/bin/sh
# HA profile (M10-DESIGN 9.2): streaming replica of `db`. On an empty data directory it clones the primary with
# pg_basebackup -R (standby.signal + primary_conninfo with application_name=replica1), then starts PostgreSQL.
# Env: SP_REPL_USER / SP_REPL_PASSWORD (replication role created by primary-init.sh), PRIMARY_HOST (default db).
set -eu
PGDATA="${PGDATA:-/var/lib/postgresql/data}"
PRIMARY_HOST="${PRIMARY_HOST:-db}"
: "${SP_REPL_USER:=replicator}"
: "${SP_REPL_PASSWORD:?set SP_REPL_PASSWORD}"
if [ ! -s "$PGDATA/PG_VERSION" ]; then
  echo "replica: cloning $PRIMARY_HOST"
  until pg_isready -h "$PRIMARY_HOST" -p 5432 -q; do sleep 1; done
  mkdir -p "$PGDATA"
  chown -R postgres:postgres "$PGDATA"
  chmod 700 "$PGDATA"
  su-exec postgres env PGPASSWORD="$SP_REPL_PASSWORD" pg_basebackup -h "$PRIMARY_HOST" -p 5432 -U "$SP_REPL_USER" \
    -D "$PGDATA" -X stream -R -c fast \
    -d "application_name=replica1"
  # pg_basebackup -R writes primary_conninfo without application_name when -d is not honoured by older builds
  grep -q application_name "$PGDATA/postgresql.auto.conf" || \
    echo "primary_conninfo = 'host=$PRIMARY_HOST port=5432 user=$SP_REPL_USER password=$SP_REPL_PASSWORD application_name=replica1'" \
      >> "$PGDATA/postgresql.auto.conf"
fi
exec su-exec postgres postgres -c hot_standby=on -c listen_addresses='*'
