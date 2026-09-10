-- Migration: the login the application actually uses, and the walls around it.
--
-- Runs after scripts/postgres_init.sql, as a superuser, against the server that
-- file created:
--
--     sed 's/__APP_PASSWORD__/'"$UZI_APP_PASSWORD"'/' scripts/postgres_app_role.sql \
--       | psql -h <host> -p <port> -U postgres -v ON_ERROR_STOP=1
--
-- PowerShell:
--
--     (Get-Content scripts/postgres_app_role.sql) -replace '__APP_PASSWORD__', $env:UZI_APP_PASSWORD |
--       psql -h <host> -p <port> -U postgres -v ON_ERROR_STOP=1
--
-- Two roles, two jobs:
--
--   uzi_image_ana  owns the schema. Nothing logs in as it any more -- it is the
--                  owner recorded on the tables, and the thing membership in
--                  grants rights to.
--   uzi_app        the application's login. RECORD_DB_USER in .env.
--
-- Why membership and not a plain grant list. Every store constructor calls
-- RecordDatabase.ensure_table, and the two log tables run a conditional
-- ALTER TABLE ... ADD COLUMN on top of that. Measured against a role holding
-- only SELECT/INSERT/UPDATE/DELETE on the four tables:
--
--   CREATE TABLE IF NOT EXISTS image_urls ...  ERROR: permission denied for schema public
--   CREATE INDEX IF NOT EXISTS ...             ERROR: must be owner of table image_urls
--   ALTER TABLE ... ADD COLUMN IF NOT EXISTS   ERROR: must be owner of table image_urls
--
-- The first one is the surprise: the table already exists, so the statement is a
-- no-op, but PostgreSQL checks CREATE on the schema before it checks whether
-- there is anything to create. A DML-only login therefore cannot start this
-- application, and the separation worth having is a separate CREDENTIAL --
-- rotatable, revocable, and unable to reach anything outside this project --
-- rather than a narrower privilege set the code cannot run inside.
--
-- Ownership checks honour role membership (has_privs_of_role), so uzi_app
-- inherits exactly what those three statements need and nothing wider:
-- uzi_image_ana is NOSUPERUSER NOCREATEDB NOCREATEROLE.
--
-- Note: objects uzi_app creates are owned by uzi_app, not by uzi_image_ana.
-- That is only visible in the test database, whose tables the application
-- creates at run time; revoke the membership one day and those need a
-- REASSIGN OWNED.

-- --------------------------------------------------------------------------
-- The application login
--
-- Idempotent, unlike the CREATE ROLE in postgres_init.sql: this file is also
-- the way to rotate the password on a server that already has the role, so a
-- second run has to be an update rather than an error.
-- --------------------------------------------------------------------------

-- Placeholder on purpose. The real password lives in .env as
-- RECORD_DB_PASSWORD and is substituted at run time -- see the header.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'uzi_app') THEN
    ALTER ROLE uzi_app WITH LOGIN PASSWORD '__APP_PASSWORD__'
      NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
  ELSE
    CREATE ROLE uzi_app WITH LOGIN PASSWORD '__APP_PASSWORD__'
      NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
  END IF;
END
$$;

-- INHERIT is the default, and is the whole mechanism: without it uzi_app would
-- have to issue SET ROLE before every statement, which the application does not
-- do and should not have to.
ALTER ROLE uzi_app INHERIT;
GRANT uzi_image_ana TO uzi_app;

-- --------------------------------------------------------------------------
-- Which databases these two may open at all
--
-- PostgreSQL grants CONNECT on every database to PUBLIC, so before this file
-- runs `uzi_image_ana` can open `hoppscotch` and `postgres` -- it reads nothing
-- there, having no grants, but it connects and reads the catalogs. Revoking
-- PUBLIC and granting back explicitly is what makes "dedicated to this project"
-- true rather than merely intended.
--
-- Both directions: anything else that ends up on this server -- Hoppscotch's own
-- role, the next service someone adds -- is equally unable to open ours.
--
-- Superusers ignore all of this; `postgres` still reaches everything.
-- --------------------------------------------------------------------------

-- Enumerated, not listed by hand. A hardcoded list is only correct on the server
-- it was written against: db.prv.stage.buildyn.com turned out to hold a
-- `uzi_buildyn_chatbot` database nobody here knew about, and naming
-- hoppscotch/postgres/template1 explicitly would have left uzi_app with the
-- default PUBLIC CONNECT on it. Anything on the server that is not ours gets the
-- door shut whether or not this file has heard of it.
--
-- template0 is skipped because datallowconn is already false on it.
DO $$
DECLARE
  other text;
BEGIN
  FOR other IN
    SELECT datname FROM pg_database
     WHERE datname <> 'template0'
       AND datname NOT IN ('uzi_image_analysis', 'uzi_image_analysis_test')
  LOOP
    EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM PUBLIC', other);
    RAISE NOTICE 'revoked PUBLIC CONNECT on %', other;
  END LOOP;
END
$$;

-- template1 is what CREATE DATABASE copies, so the revoke the loop above just
-- did to it is also the default for every database created here from now on.

REVOKE CONNECT ON DATABASE uzi_image_analysis FROM PUBLIC;
REVOKE CONNECT ON DATABASE uzi_image_analysis_test FROM PUBLIC;

GRANT CONNECT ON DATABASE uzi_image_analysis TO uzi_image_ana;
GRANT CONNECT ON DATABASE uzi_image_analysis_test TO uzi_image_ana;

-- uzi_app inherits the two grants above through its membership, but they are
-- restated explicitly so that revoking the membership -- the emergency lever --
-- leaves a login that can still connect and be diagnosed rather than one that
-- fails at the handshake with nothing to look at.
GRANT CONNECT ON DATABASE uzi_image_analysis TO uzi_app;
GRANT CONNECT ON DATABASE uzi_image_analysis_test TO uzi_app;

-- --------------------------------------------------------------------------
-- Ownership of what the application creates, in the test database only
--
-- uzi_image_analysis has its tables already, created by postgres_init.sql and
-- owned by uzi_image_ana. The TEST database deliberately does not: conftest
-- lets `RecordDatabase.ensure_table` create them, which is part of what the
-- suite is checking. Those tables are therefore owned by whoever connected --
-- so a suite run as uzi_app leaves image_scenes owned by uzi_app and the tables
-- created before this role existed owned by uzi_image_ana. Mixed ownership in
-- one schema is a trap for exactly one operation: dropping uzi_app then needs a
-- REASSIGN OWNED first.
--
-- Starting every session in that database as the owner role settles it. Scoped
-- to the test database on purpose: in production `current_user` stays uzi_app,
-- which is what the logs and any future row-level policy should see.
-- `session_user` is uzi_app on both, so log_line_prefix %u still identifies the
-- real login.
-- --------------------------------------------------------------------------

ALTER ROLE uzi_app IN DATABASE uzi_image_analysis_test SET role = uzi_image_ana;

-- And fold in whatever a previous run already created under the wrong owner.
\connect uzi_image_analysis_test
REASSIGN OWNED BY uzi_app TO uzi_image_ana;

\connect postgres

-- --------------------------------------------------------------------------
-- Verify
--
-- Read as: uzi_app may log in, is otherwise unprivileged, and is a member of
-- the schema owner.
-- --------------------------------------------------------------------------

SELECT rolname, rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolinherit
  FROM pg_roles
 WHERE rolname IN ('uzi_app', 'uzi_image_ana')
 ORDER BY rolname;

SELECT r.rolname AS member, g.rolname AS granted
  FROM pg_auth_members m
  JOIN pg_roles r ON r.oid = m.member
  JOIN pg_roles g ON g.oid = m.roleid
 WHERE r.rolname = 'uzi_app';

SELECT datname, datacl FROM pg_database WHERE datname NOT LIKE 'template%' ORDER BY datname;
