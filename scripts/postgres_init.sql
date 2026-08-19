-- Migration: create the uzi_image_analysis database, its role, and the three
-- tables the API's logs are shaped for.
--
-- Run once, as a role that can create databases and roles. The password below
-- is a placeholder -- substitute the real one at run time so it never enters
-- git:
--
--     sed 's/__DB_PASSWORD__/'"$UZI_DB_PASSWORD"'/' scripts/postgres_init.sql \
--       | psql -h <host> -p <port> -U postgres -v ON_ERROR_STOP=1
--
-- PowerShell:
--
--     (Get-Content scripts/postgres_init.sql) -replace '__DB_PASSWORD__', $env:UZI_DB_PASSWORD |
--       psql -h <host> -p <port> -U postgres -v ON_ERROR_STOP=1
--
-- The three CREATE TABLE statements below are copies of the ones generated at
-- runtime by app/core/url_record.py, app/core/match_record.py and
-- app/core/scene_record.py. If a column is ever added there, change it here too
-- -- tests/test_record_db.py compares the two and fails when they drift.

-- --------------------------------------------------------------------------
-- Database and role
--
-- PostgreSQL has no CREATE DATABASE IF NOT EXISTS and no CREATE DATABASE
-- inside a transaction or a DO block, so re-running this errors on the two
-- CREATE lines and continues. That is the intended behaviour: run it once, and
-- if you run it twice the "already exists" is the answer, not a failure to fix.
-- Drop ON_ERROR_STOP if you want a second run to be quiet.
-- --------------------------------------------------------------------------

-- Placeholder on purpose. The real password lives in .env as RECORD_DB_PASSWORD
-- and is substituted at run time -- see the header. Never commit it here.
CREATE ROLE uzi_image_ana WITH LOGIN PASSWORD '__DB_PASSWORD__';

-- UTF8 explicitly: the rows hold Odia, Bengali and Devanagari text, and a
-- cluster initialised to SQL_ASCII would mangle it.
CREATE DATABASE uzi_image_analysis
  WITH OWNER = uzi_image_ana
       ENCODING = 'UTF8';

-- The test database. tests/conftest.py empties every table it touches, so it
-- refuses to run against a database whose name does not end in `_test`. Create
-- this one and the record tests run; leave it out and they fall back to SQLite.
--
-- Point the suite at it with TEST_RECORD_DB_HOST, or just RECORD_DB_HOST -- the
-- name is always the `_test` one whatever the application is configured for, so
-- the two cannot be confused.
CREATE DATABASE uzi_image_analysis_test
  WITH OWNER = uzi_image_ana
       ENCODING = 'UTF8';

-- Everything below runs inside the application database. `\connect` is a psql
-- command, not SQL: this file is meant to be piped to psql.
\connect uzi_image_analysis

-- The role owns the database but not, by default, the public schema of it.
GRANT ALL ON SCHEMA public TO uzi_image_ana;

-- Everything below is created AS the application role, so the role OWNS the
-- tables rather than merely being granted rights on them. Ownership, not
-- INSERT/SELECT grants, is what the application actually needs: `ensure_table`
-- runs CREATE TABLE IF NOT EXISTS and `MatchRecordStore._ensure_query_url_key`
-- runs ALTER TABLE ... ADD COLUMN and CREATE INDEX, and only an owner may do
-- that. Create these as postgres and the service connects, reads nothing and
-- fails its first write with "permission denied for table image_urls".
SET ROLE uzi_image_ana;

-- --------------------------------------------------------------------------
-- image_urls -- one row per submitted link
--
-- The key is the URL, not the image: two links to the same picture are two rows
-- sharing one image_id, and a link that failed to download has a row with no
-- image_id at all. image_id is indexed but not unique, and is the join to
-- image_matches and image_scenes.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS image_urls (
  url_sha256      CHAR(64)        NOT NULL,
  source_url      VARCHAR(2048)   NOT NULL,
  image_id        VARCHAR(128)    NOT NULL DEFAULT '',
  ingested_at     TIMESTAMP       NULL,
  status          VARCHAR(16)     NOT NULL DEFAULT '',
  message         VARCHAR(1024)   NOT NULL DEFAULT '',
  mime_type       VARCHAR(64)     NOT NULL DEFAULT '',
  content_sha256  VARCHAR(64)     NOT NULL DEFAULT '',
  size_bytes      BIGINT          NOT NULL DEFAULT 0,
  vector_indexed  SMALLINT        NOT NULL DEFAULT 0,
  scene_indexed   SMALLINT        NOT NULL DEFAULT 0,
  dimensions      BIGINT          NOT NULL DEFAULT 0,
  total_tokens    BIGINT          NOT NULL DEFAULT 0,
  cost_usd        DECIMAL(16,8)   NOT NULL DEFAULT 0,
  metadata_json   TEXT            NULL,
  PRIMARY KEY (url_sha256)
);
CREATE INDEX IF NOT EXISTS image_urls_idx_image_id ON image_urls (image_id);
CREATE INDEX IF NOT EXISTS image_urls_idx_status ON image_urls (status);
CREATE INDEX IF NOT EXISTS image_urls_idx_ingested_at ON image_urls (ingested_at);

-- --------------------------------------------------------------------------
-- image_matches -- one row per candidate considered, not per check
--
-- match_id groups the rows of one request and is indexed but not unique;
-- candidate_rank is the position within it, 0 first. A check that found nothing
-- still writes one row, rank 0 with no candidate.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS image_matches (
  match_row_id                 CHAR(64)       NOT NULL,
  match_id                     CHAR(64)       NOT NULL DEFAULT '',
  checked_at                   TIMESTAMP      NULL,
  query_image_id               VARCHAR(128)   NOT NULL DEFAULT '',
  query_url                    VARCHAR(2048)  NOT NULL DEFAULT '',
  query_url_sha256             CHAR(64)       NOT NULL DEFAULT '',
  query_scene                  VARCHAR(128)   NOT NULL DEFAULT '',
  query_construction_state     VARCHAR(128)   NOT NULL DEFAULT '',
  candidate_rank               BIGINT         NOT NULL DEFAULT 0,
  is_primary                   SMALLINT       NOT NULL DEFAULT 0,
  candidate_image_id           VARCHAR(128)   NOT NULL DEFAULT '',
  candidate_url                VARCHAR(2048)  NOT NULL DEFAULT '',
  candidate_scene              VARCHAR(128)   NOT NULL DEFAULT '',
  candidate_construction_state VARCHAR(128)   NOT NULL DEFAULT '',
  candidate_ingested_at        VARCHAR(32)    NOT NULL DEFAULT '',
  image_score                  DECIMAL(9,6)   NOT NULL DEFAULT 0,
  scene_score                  DECIMAL(9,6)   NOT NULL DEFAULT 0,
  agreement                    DECIMAL(9,6)   NOT NULL DEFAULT 0,
  combined_score               DECIMAL(9,6)   NOT NULL DEFAULT 0,
  threshold                    DECIMAL(9,6)   NOT NULL DEFAULT 0,
  primary_match_found          SMALLINT       NOT NULL DEFAULT 0,
  verdict                      VARCHAR(16)    NOT NULL DEFAULT '',
  ranked_by                    VARCHAR(16)    NOT NULL DEFAULT '',
  matched_fields               VARCHAR(512)   NOT NULL DEFAULT '',
  differing_fields             VARCHAR(512)   NOT NULL DEFAULT '',
  total_candidates             BIGINT         NOT NULL DEFAULT 0,
  total_tokens                 BIGINT         NOT NULL DEFAULT 0,
  cost_usd                     DECIMAL(16,8)  NOT NULL DEFAULT 0,
  message                      VARCHAR(1024)  NOT NULL DEFAULT '',
  metadata_json                TEXT           NULL,
  PRIMARY KEY (match_row_id)
);
CREATE INDEX IF NOT EXISTS image_matches_idx_match_id ON image_matches (match_id);
CREATE INDEX IF NOT EXISTS image_matches_idx_candidate ON image_matches (candidate_image_id);
CREATE INDEX IF NOT EXISTS image_matches_idx_query_image ON image_matches (query_image_id);
CREATE INDEX IF NOT EXISTS image_matches_idx_query_url ON image_matches (query_url_sha256);
CREATE INDEX IF NOT EXISTS image_matches_idx_checked_at ON image_matches (checked_at);
CREATE INDEX IF NOT EXISTS image_matches_idx_verdict ON image_matches (verdict);

-- --------------------------------------------------------------------------
-- image_scenes -- one row per image, holding what the vision model said
--
-- The columns are generated from the questionnaire in app/core/image_fields.py,
-- so this block is long and is not written by hand. Regenerate it with:
--
--     python -c "from app.core.scene_record import CREATE_TABLE_SQL; print(CREATE_TABLE_SQL)"
--
-- The presence flags are SMALLINT NULL rather than NOT NULL DEFAULT 0 on
-- purpose: a blank flag means the model was never asked, which is not the same
-- as the model saying no, and the questionnaire forces a value onto every flag
-- precisely so the two can be told apart.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS image_scenes (
  image_id VARCHAR(128) NOT NULL,
  created_at TIMESTAMP NULL,
  people_count BIGINT NULL,
  scene TEXT NOT NULL DEFAULT '',
  construction_state TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL DEFAULT '',
  equipment TEXT NOT NULL DEFAULT '',
  materials TEXT NOT NULL DEFAULT '',
  activity_level TEXT NOT NULL DEFAULT '',
  ppe_observed TEXT NOT NULL DEFAULT '',
  primary_subject TEXT NOT NULL DEFAULT '',
  secondary_subject TEXT NOT NULL DEFAULT '',
  setting TEXT NOT NULL DEFAULT '',
  locale TEXT NOT NULL DEFAULT '',
  subject_confidence TEXT NOT NULL DEFAULT '',
  construction_present SMALLINT NULL,
  construction_stage TEXT NOT NULL DEFAULT '',
  storeys_visible BIGINT NULL,
  scaffolding_present SMALLINT NULL,
  formwork_present SMALLINT NULL,
  equipment_present TEXT NOT NULL DEFAULT '',
  work_activity TEXT NOT NULL DEFAULT '',
  materials_present TEXT NOT NULL DEFAULT '',
  steel_visible SMALLINT NULL,
  steel_form TEXT NOT NULL DEFAULT '',
  steel_quantity_band TEXT NOT NULL DEFAULT '',
  cement_bags_visible SMALLINT NULL,
  cement_bag_band TEXT NOT NULL DEFAULT '',
  bricks_visible SMALLINT NULL,
  sand_or_aggregate_visible SMALLINT NULL,
  text_present SMALLINT NULL,
  signboard_present SMALLINT NULL,
  signboard_text TEXT NOT NULL DEFAULT '',
  shop_name_text TEXT NOT NULL DEFAULT '',
  text_language TEXT NOT NULL DEFAULT '',
  text_legibility TEXT NOT NULL DEFAULT '',
  brands_visible TEXT NOT NULL DEFAULT '',
  own_brand_visible SMALLINT NULL,
  competitor_brand_visible SMALLINT NULL,
  gst_number_visible SMALLINT NULL,
  phone_number_visible SMALLINT NULL,
  is_selfie SMALLINT NULL,
  faces_visible_count BIGINT NULL,
  people_activity TEXT NOT NULL DEFAULT '',
  primary_person_gender TEXT NOT NULL DEFAULT '',
  lighting_condition TEXT NOT NULL DEFAULT '',
  time_of_day_estimate TEXT NOT NULL DEFAULT '',
  sky_condition TEXT NOT NULL DEFAULT '',
  weather_signs TEXT NOT NULL DEFAULT '',
  ground_surface TEXT NOT NULL DEFAULT '',
  vegetation_present SMALLINT NULL,
  shadows_visible SMALLINT NULL,
  image_orientation TEXT NOT NULL DEFAULT '',
  image_quality TEXT NOT NULL DEFAULT '',
  exposure TEXT NOT NULL DEFAULT '',
  image_usable SMALLINT NULL,
  watermark_present SMALLINT NULL,
  watermark_text TEXT NOT NULL DEFAULT '',
  timestamp_overlay_present SMALLINT NULL,
  timestamp_overlay_text TEXT NOT NULL DEFAULT '',
  rephotograph_suspected SMALLINT NULL,
  mirrored_text_present SMALLINT NULL,
  description TEXT NOT NULL DEFAULT '',
  scene_text TEXT NOT NULL DEFAULT '',
  scene_vector_id TEXT NOT NULL DEFAULT '',
  scene_indexed SMALLINT NULL,
  vision_model TEXT NOT NULL DEFAULT '',
  answer_temperature DECIMAL(16,8) NULL,
  scene_truncated SMALLINT NULL,
  vision_input_tokens BIGINT NULL,
  vision_output_tokens BIGINT NULL,
  vision_thought_tokens BIGINT NULL,
  image_embed_tokens BIGINT NULL,
  scene_embed_tokens BIGINT NULL,
  total_tokens BIGINT NULL,
  cost_usd DECIMAL(16,8) NULL,
  filename TEXT NOT NULL DEFAULT '',
  mime_type TEXT NOT NULL DEFAULT '',
  content_sha256 TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (image_id)
);
CREATE INDEX IF NOT EXISTS image_scenes_idx_created_at ON image_scenes (created_at);
CREATE INDEX IF NOT EXISTS image_scenes_idx_scene ON image_scenes (scene);

-- --------------------------------------------------------------------------
-- Backfill from the existing CSVs (optional)
--
-- Uncomment and fix the paths, then run as the owning role. `\copy` reads the
-- file on the CLIENT, which is what you want -- server-side COPY needs
-- superuser or pg_read_server_files and a path the server process can see.
--
-- The CSVs are append logs where the last row for a key wins. `\copy` has no
-- upsert, so each one lands in a scratch table first and is folded in with an
-- ON CONFLICT that keeps the last row read -- the same rule the reader applied.
--
-- image_data/urls_schema.sql and image_data/matches_schema.sql were regenerated
-- with the correct absolute paths every time a CSV was created; take the column
-- order from those rather than retyping it.
-- --------------------------------------------------------------------------

-- CREATE TEMP TABLE urls_in (LIKE image_urls);
-- \copy urls_in FROM 'image_data/urls.csv' WITH (FORMAT csv, HEADER true)
-- INSERT INTO image_urls SELECT * FROM urls_in
--   ON CONFLICT (url_sha256) DO UPDATE SET
--     source_url = EXCLUDED.source_url, image_id = EXCLUDED.image_id,
--     ingested_at = EXCLUDED.ingested_at, status = EXCLUDED.status,
--     message = EXCLUDED.message, mime_type = EXCLUDED.mime_type,
--     content_sha256 = EXCLUDED.content_sha256, size_bytes = EXCLUDED.size_bytes,
--     vector_indexed = EXCLUDED.vector_indexed, scene_indexed = EXCLUDED.scene_indexed,
--     dimensions = EXCLUDED.dimensions, total_tokens = EXCLUDED.total_tokens,
--     cost_usd = EXCLUDED.cost_usd, metadata_json = EXCLUDED.metadata_json;

-- CREATE TEMP TABLE matches_in (LIKE image_matches);
-- \copy matches_in FROM 'image_data/matches.csv' WITH (FORMAT csv, HEADER true)
-- INSERT INTO image_matches SELECT * FROM matches_in ON CONFLICT (match_row_id) DO NOTHING;

-- image_scenes needs more care than the other two, for two reasons.
--
-- First, the historical scenes.csv spells its 23 presence flags `true`/`false`,
-- which will not go straight into a SMALLINT -- `\copy` aborts on the first data
-- line with `invalid input syntax for type smallint: "true"`. So the scratch
-- table takes those columns as text and they are folded in with a CASE.
--
-- Second, the CSV is an append log where the LAST row for an image_id wins, and
-- that is the rule the reader applied. `DO NOTHING` would keep the FIRST and
-- silently discard every later answer -- so an image whose first probe truncated
-- and whose re-ingest succeeded would land with the truncated text. `DISTINCT ON`
-- with `ctid DESC` picks the last row read, which is the row the CSV reader
-- would have served.
--
-- Generate the column list and the CASE arms rather than typing them:
--   python -c "from app.core.scene_record import SCENE_COLUMNS, BOOL_COLUMNS; \
--     print(',\n  '.join(f\"CASE WHEN lower({c}) IN ('true','1','yes') THEN 1 \
--     WHEN {c} = '' THEN NULL ELSE 0 END AS {c}\" if c in BOOL_COLUMNS else c \
--     for c in SCENE_COLUMNS))"

-- CREATE TEMP TABLE scenes_in (LIKE image_scenes);
-- ALTER TABLE scenes_in ALTER COLUMN scene_indexed TYPE text;   -- and each other flag
-- \copy scenes_in FROM 'image_data/scenes.csv' WITH (FORMAT csv, HEADER true)
-- INSERT INTO image_scenes
--   SELECT <the generated column list> FROM (
--     SELECT DISTINCT ON (image_id) * FROM scenes_in ORDER BY image_id, ctid DESC
--   ) last_row_wins
--   ON CONFLICT (image_id) DO UPDATE SET
--     created_at = EXCLUDED.created_at, scene = EXCLUDED.scene /* ...every column but the key... */;

-- --------------------------------------------------------------------------
-- The same three tables in the test database
-- --------------------------------------------------------------------------

\connect uzi_image_analysis_test

GRANT ALL ON SCHEMA public TO uzi_image_ana;

-- The tables are created by the application itself on first use
-- (RecordDatabase.ensure_table), which is why the role needs CREATE on this
-- schema and why it ends up owning them here without a SET ROLE.

-- --------------------------------------------------------------------------
-- Verify
-- --------------------------------------------------------------------------

\connect uzi_image_analysis

\dt

SELECT COUNT(*) AS image_urls_rows FROM image_urls;
SELECT COUNT(*) AS image_matches_rows FROM image_matches;
SELECT COUNT(*) AS image_scenes_rows FROM image_scenes;
