#!/bin/sh
# Create the uzi_image_ana role and the uzi_image_analysis databases inside this
# container, beside Hoppscotch's own.
#
# Run by the postgres entrypoint on FIRST boot only, once the server is up and
# before it starts accepting outside connections. A container whose volume
# already holds a data directory never runs this again.
#
# The schema comes from scripts/postgres_init.sql (mounted at /schema) rather
# than being restated here. That file carries a `__DB_PASSWORD__` placeholder
# precisely so the real password never enters git, and substituting it is all
# this script does.

set -eu

: "${UZI_DB_PASSWORD:?UZI_DB_PASSWORD is not set -- compose reads it from RECORD_DB_OWNER_PASSWORD in .env}"

# `&`, `\` and the delimiter are all meaningful on the right-hand side of a sed
# s///, so a password containing one would otherwise be substituted in mangled
# and the role would end up with a password nobody can guess back.
escaped=$(printf '%s' "$UZI_DB_PASSWORD" | sed -e 's/[\\&|]/\\&/g')

sed "s|__DB_PASSWORD__|${escaped}|" /schema/postgres_init.sql \
  | psql -v ON_ERROR_STOP=1 --no-psqlrc \
      --username "$POSTGRES_USER" --dbname "$POSTGRES_DB"
