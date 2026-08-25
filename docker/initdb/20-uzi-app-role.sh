#!/bin/sh
# Create the application login (uzi_app) and shut the cross-database doors.
#
# Runs after 10-uzi-image-analysis.sh -- the entrypoint takes the files in
# lexical order, which is what the number prefixes are for. First boot only,
# same as that one.
#
# Substitutes __APP_PASSWORD__ in scripts/postgres_app_role.sql, which is where
# the reasoning for the role layout lives. Nothing about the schema is repeated
# here.

set -eu

: "${UZI_APP_PASSWORD:?UZI_APP_PASSWORD is not set -- compose reads it from RECORD_DB_PASSWORD in .env}"

# `&`, `\` and the delimiter all mean something on the right-hand side of a sed
# s///, so a password holding one would be substituted in mangled and the role
# would end up with a password nobody can reproduce.
escaped=$(printf '%s' "$UZI_APP_PASSWORD" | sed -e 's/[\\&|]/\\&/g')

sed "s|__APP_PASSWORD__|${escaped}|" /schema/postgres_app_role.sql \
  | psql -v ON_ERROR_STOP=1 --no-psqlrc \
      --username "$POSTGRES_USER" --dbname "$POSTGRES_DB"
