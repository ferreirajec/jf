#!/bin/sh
set -e
# Only the API container migrates the schema (RUN_MIGRATIONS=1); workers just wait for it.
if [ "${RUN_MIGRATIONS:-0}" = "1" ]; then
  alembic upgrade head
fi
exec "$@"
