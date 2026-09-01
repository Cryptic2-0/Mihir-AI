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

-- Placeholder on purpose. The real password lives in .env as
-- RECORD_DB_OWNER_PASSWORD -- the OWNER's, not RECORD_DB_PASSWORD, which is
-- uzi_app's and is substituted into postgres_app_role.sql instead. Substituted
-- at run time; see the header. Never commit it here.
CREATE ROLE uzi_image_ana WITH LOGIN PASSWORD '__DB_PASSWORD__';

-- UTF8 explicitly: the rows hold Odia, Bengali and Devanagari text, and a
-- cluster initialised to SQL_ASCII would mangle it.
CREATE DATABASE uzi_image_analysis
  WITH OWNER = uzi_image_ana
       ENCODING = 'UTF8';

-- The test database. tests/conftest.py empties every table it touches, so it
-- refuses to run against a database whose name does not end in `_test`. Create
-- this one and the record tests run; leave it out and they SKIP -- there is no
-- local backend behind them any more.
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
  -- The scope: HOW BIG the project is. These two multiply into a gross built
  -- area in app/core/scope_model.py, which buckets it into small/medium/large --
  -- the figure the duration forecast scales with.
  footprint_band TEXT NOT NULL DEFAULT '',
  -- What the finished building will evidently have, which can exceed
  -- storeys_visible above: starter bars projecting over the top slab are
  -- evidence of another floor to come.
  storeys_planned BIGINT NULL,
  -- Not scope -- it says nothing about size. It decides how the STAGE is read:
  -- the same recorded `walls_masonry` is the structural work on a load-bearing
  -- house and the envelope on a framed one.
  structural_system TEXT NOT NULL DEFAULT '',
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
  vision_model TEXT NOT NULL DEFAULT '',
  answer_temperature DECIMAL(16,8) NULL,
  scene_truncated SMALLINT NULL,
  vision_input_tokens BIGINT NULL,
  vision_output_tokens BIGINT NULL,
  vision_thought_tokens BIGINT NULL,
  image_embed_tokens BIGINT NULL,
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
-- image_comparisons -- one row per PAIR of photographs a reviewer compared
--
-- The Side by side screen's memory. The other three logs record what the
-- service did; this records what a person decided, which is the half an auditor
-- actually asks about.
--
-- Keyed on the pair rather than on the press: `comparison_id` hashes the two
-- link keys SORTED, so A-against-B and B-against-A are one row and pressing Save
-- twice updates instead of duplicating one decision. `first_saved_at` is written
-- on insert and deliberately left out of the update, so a pair re-checked later
-- still shows when somebody first looked at it.
--
-- `similarity` and the three threshold columns are nullable, and that is load
-- bearing: a pair where one photograph has never been ingested is
-- `not_comparable` and has no similarity at all. Writing 0 would read as
-- "different", which is the one thing it is not.
--
-- THE THIRD LAYER lives on this row too, from `judged` to `summary`, generated
-- from app/core/verdict_model.py. Three things to know about reading it:
--
--   * `verdict` is what the MODEL decided, in the same five words it always
--     held. `band`/`band_bar` are what the three fixed thresholds would have
--     said, kept on every row so the two can be set against each other, and
--     `decided_by` says which of them `verdict` came from.
--   * `judged` is three-state. NULL means layer three never ran against this
--     row -- every row written before it existed -- and 0 means it ran and could
--     not answer, which has a reason in `judge_unavailable`. Only 1 is a
--     judgement.
--   * `indicators`, `structural_observations`, `safety_observations`,
--     `fraud_reasons` and `judge_gaps` are lists flattened with "; " -- never a
--     comma, because the model writes sentences containing commas. Same rule and
--     the same separator as image_scenes.
--   * FOUR of these columns are the ones that put a row on a reviewer's
--     worklist, and no others do: `pair` (same_photo), `progress` (regressed or
--     no_change), `ppe` (not_worn or partly_worn) and `quality_left` /
--     `quality_right` (unfit). `verdict_model.FLAG_RULES` is the one definition
--     of that; the filter the Verdict screen sends is generated from it. Every
--     other column here explains a flag rather than raising one.
--
-- With JUDGE_ENABLED off, every one of those columns stays blank and this is the
-- pre-layer-three table exactly.
--
-- Written by app/core/comparison_record.py, whose CREATE_TABLE_SQL this copies.
-- tests/test_record_db.py fails when the two drift.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS image_comparisons (
  comparison_id CHAR(64) NOT NULL,
  compared_at TIMESTAMP NULL,
  first_saved_at TIMESTAMP NULL,
  dealer_id VARCHAR(64) NOT NULL DEFAULT '',
  left_url VARCHAR(2048) NOT NULL DEFAULT '',
  right_url VARCHAR(2048) NOT NULL DEFAULT '',
  left_url_sha256 CHAR(64) NOT NULL DEFAULT '',
  right_url_sha256 CHAR(64) NOT NULL DEFAULT '',
  left_image_id VARCHAR(128) NOT NULL DEFAULT '',
  right_image_id VARCHAR(128) NOT NULL DEFAULT '',
  similarity DECIMAL(9,6) NULL,
  verdict VARCHAR(32) NOT NULL DEFAULT '',
  bar DECIMAL(9,6) NULL,
  decided_by VARCHAR(16) NOT NULL DEFAULT '',
  band VARCHAR(32) NOT NULL DEFAULT '',
  band_bar DECIMAL(9,6) NULL,
  same_threshold DECIMAL(9,6) NULL,
  place_threshold DECIMAL(9,6) NULL,
  close_threshold DECIMAL(9,6) NULL,
  left_visit_date VARCHAR(32) NOT NULL DEFAULT '',
  right_visit_date VARCHAR(32) NOT NULL DEFAULT '',
  left_post_user VARCHAR(64) NOT NULL DEFAULT '',
  right_post_user VARCHAR(64) NOT NULL DEFAULT '',
  left_dealer_id VARCHAR(64) NOT NULL DEFAULT '',
  right_dealer_id VARCHAR(64) NOT NULL DEFAULT '',
  distance_m DECIMAL(12,3) NULL,
  days_apart BIGINT NULL,
  elapsed_ms DECIMAL(12,3) NULL,
  cost_usd DECIMAL(16,8) NOT NULL DEFAULT 0,
  method VARCHAR(128) NOT NULL DEFAULT '',
  message VARCHAR(1024) NOT NULL DEFAULT '',
  judged SMALLINT NULL,
  judge_unavailable TEXT NOT NULL DEFAULT '',
  judge_model VARCHAR(128) NOT NULL DEFAULT '',
  judge_cost_usd DECIMAL(16,8) NULL,
  judge_elapsed_ms DECIMAL(12,3) NULL,
  judge_tokens BIGINT NULL,
  judge_truncated SMALLINT NULL,
  judge_gaps TEXT NOT NULL DEFAULT '',
  judge_images_sent BIGINT NULL,
  judge_neighbours BIGINT NULL,
  quality_left TEXT NOT NULL DEFAULT '',
  quality_right TEXT NOT NULL DEFAULT '',
  quality_note TEXT NOT NULL DEFAULT '',
  same_site TEXT NOT NULL DEFAULT '',
  pair TEXT NOT NULL DEFAULT '',
  pair_reason TEXT NOT NULL DEFAULT '',
  stage TEXT NOT NULL DEFAULT '',
  stage_basis TEXT NOT NULL DEFAULT '',
  stage_confidence DECIMAL(16,8) NULL,
  indicators TEXT NOT NULL DEFAULT '',
  progress TEXT NOT NULL DEFAULT '',
  progress_note TEXT NOT NULL DEFAULT '',
  stage_days BIGINT NULL,
  floor_level BIGINT NULL,
  floor_level_note TEXT NOT NULL DEFAULT '',
  structural_observations TEXT NOT NULL DEFAULT '',
  safety_compliance TEXT NOT NULL DEFAULT '',
  ppe TEXT NOT NULL DEFAULT '',
  ppe_note TEXT NOT NULL DEFAULT '',
  safety_observations TEXT NOT NULL DEFAULT '',
  site_activity TEXT NOT NULL DEFAULT '',
  workers_visible BIGINT NULL,
  activity_note TEXT NOT NULL DEFAULT '',
  fraud TEXT NOT NULL DEFAULT '',
  fraud_confidence DECIMAL(16,8) NULL,
  fraud_kind TEXT NOT NULL DEFAULT '',
  fraud_reasons TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL DEFAULT '',
  reviewer VARCHAR(64) NOT NULL DEFAULT '',
  note VARCHAR(1024) NOT NULL DEFAULT '',
  PRIMARY KEY (comparison_id)
);
CREATE INDEX IF NOT EXISTS image_comparisons_idx_compared_at ON image_comparisons (compared_at);
CREATE INDEX IF NOT EXISTS image_comparisons_idx_verdict ON image_comparisons (verdict);
CREATE INDEX IF NOT EXISTS image_comparisons_idx_dealer_id ON image_comparisons (dealer_id);
CREATE INDEX IF NOT EXISTS image_comparisons_idx_fraud ON image_comparisons (fraud);
CREATE INDEX IF NOT EXISTS image_comparisons_idx_stage ON image_comparisons (stage);

-- --------------------------------------------------------------------------
-- image_approvals -- a reviewer's own tick or cross, apart from the verdict
--
-- image_comparisons.verdict is what the PIPELINE concluded, recomputed on
-- every re-check. This is what a PERSON decided about it, in a table of its
-- own so the two can never be confused on one row.
--
-- Keyed on comparison_id, the same hash image_comparisons uses -- one pair,
-- one row here too. approved is nullable and three-state: NULL means nobody
-- has pressed either the tick or the cross, which is not the same as false.
-- A row exists only once a reviewer has decided; there is no "undecided" row.
--
-- Written by app/core/approval_record.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS image_approvals (
  comparison_id  CHAR(64)      NOT NULL,
  approved       SMALLINT      NULL,
  reviewer       VARCHAR(64)   NOT NULL DEFAULT '',
  decided_at     TIMESTAMP     NULL,
  PRIMARY KEY (comparison_id)
);
CREATE INDEX IF NOT EXISTS image_approvals_idx_approved ON image_approvals (approved);

-- --------------------------------------------------------------------------
-- auto_watcher_runs -- one row per upload the watcher picked up
--
-- The auto watcher polls `dealerhistory` for new visit selfies and runs each one
-- through the Side by side pipeline without anybody asking: the circle round the
-- photograph, an ingest of whatever the corpus is missing from it, a comparison
-- against each neighbour, and a model judgement on each pair.
--
-- THE VERDICTS ARE NOT HERE. Every pair it judges is written to
-- `image_comparisons` above, through the same function the manual screen uses,
-- with `reviewer = 'auto'`. A second table of watcher verdicts would be a second
-- answer to one question and the Verdict screen would show one of them.
--
-- What this holds is the thing with no other home: what happened to ONE UPLOAD.
-- `comparison_ids` is the join back to the verdicts, and `worst_verdict` /
-- `worst_fraud` / `top_similarity` are a summary of them copied here so a
-- worklist can be ordered and filtered without reading every verdict of every
-- upload back first. A summary, never the only copy.
--
-- Keyed on `dh_id` -- `dealerhistory`'s own primary key, already unique and
-- already an integer, so there is nothing to hash. Re-processing an upload
-- replaces its row, which is the rule `image_comparisons` follows on a
-- re-compared pair and is right for the same reason.
--
-- THE COUNTS ARE NULLABLE AND THAT IS LOAD BEARING. A run that failed before it
-- read the circle counted nothing, and 0 in `in_radius` would read as "looked,
-- and found none" -- a different and much stronger claim. `status` separates
-- them: `done` means the pipeline ran to the end WHATEVER it concluded,
-- `no_circle` means the visit had no GPS fix or nothing is filed near it,
-- `stopped` means the cost ceiling stopped it partway, `failed` has an `error`.
--
-- A row is written for every upload including the ones that failed, because an
-- upload with no verdict leaves nothing in `image_comparisons` to look for --
-- without a row here a failure is indistinguishable from an upload never seen.
--
-- Written by app/core/auto_watch_record.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS auto_watcher_runs (
  -- which upload
  dh_id             BIGINT          NOT NULL,
  source_url        VARCHAR(2048)   NOT NULL DEFAULT '',
  dealer_id         VARCHAR(64)     NOT NULL DEFAULT '',
  post_user         VARCHAR(64)     NOT NULL DEFAULT '',
  visit_date        VARCHAR(32)     NOT NULL DEFAULT '',
  entry_timestamp   VARCHAR(32)     NOT NULL DEFAULT '',
  latitude          DECIMAL(12,8)   NULL,
  longitude         DECIMAL(12,8)   NULL,
  location          TEXT            NOT NULL DEFAULT '',

  -- what the watcher did about it
  detected_at       TIMESTAMP       NULL,
  processed_at      TIMESTAMP       NULL,
  status            VARCHAR(32)     NOT NULL DEFAULT '',
  radius_m          DECIMAL(14,3)   NULL,
  in_radius         BIGINT          NULL,
  already_indexed   BIGINT          NULL,
  embedded          BIGINT          NULL,
  -- Links the circle had no vector for that turned out, once downloaded, to be a
  -- photograph the corpus already holds under another link. `image_id` is a hash
  -- of the bytes, so this is the same picture filed twice -- the finding the
  -- service exists for. Held apart from `embedded` because nothing was bought.
  embed_reused      BIGINT          NULL,
  embed_failed      BIGINT          NULL,
  embed_skipped     BIGINT          NULL,

  -- what it concluded
  -- How many photographs were picked to set this upload against, four ways: the
  -- account's own visits, its visits closest in time, the circle, and the closest
  -- matches in the whole corpus. ONE judgement covers all of them, so this is the
  -- number the bill scales with -- up to about 700 tokens of prompt each.
  candidates        BIGINT          NULL,
  compared          BIGINT          NULL,
  judged            BIGINT          NULL,
  flagged           BIGINT          NULL,
  comparison_ids    TEXT            NOT NULL DEFAULT '',
  worst_verdict     VARCHAR(32)     NOT NULL DEFAULT '',
  worst_fraud       VARCHAR(32)     NOT NULL DEFAULT '',
  top_similarity    DECIMAL(9,6)    NULL,
  stage             VARCHAR(255)    NOT NULL DEFAULT '',
  cost_usd          DECIMAL(16,8)   NOT NULL DEFAULT 0,
  elapsed_ms        DECIMAL(14,3)   NULL,
  message           TEXT            NOT NULL DEFAULT '',
  error             TEXT            NOT NULL DEFAULT '',
  PRIMARY KEY (dh_id)
);
-- Added after the table shipped; `AutoRunRecordStore._ensure_columns` adds it to
-- an older copy on the first write, so running this on an existing database is
-- belt and braces rather than a migration.
ALTER TABLE auto_watcher_runs ADD COLUMN IF NOT EXISTS embed_wrong_kind BIGINT NULL;
CREATE INDEX IF NOT EXISTS auto_watcher_runs_idx_detected_at ON auto_watcher_runs (detected_at);
CREATE INDEX IF NOT EXISTS auto_watcher_runs_idx_dealer_id ON auto_watcher_runs (dealer_id);
CREATE INDEX IF NOT EXISTS auto_watcher_runs_idx_worst_fraud ON auto_watcher_runs (worst_fraud);
CREATE INDEX IF NOT EXISTS auto_watcher_runs_idx_status ON auto_watcher_runs (status);

-- --------------------------------------------------------------------------
-- decoy_uploads -- visit rows filed by hand, so the watcher has work to do
--
-- The watcher above polls `dealerhistory` for new visit photographs, and
-- `dealerhistory` belongs to the CRM: this service holds SELECT on it and
-- nothing else, so there is no way to make an upload happen. On a quiet
-- afternoon a watcher working perfectly and one that is broken produce the
-- identical screen. This is the table that fixes that -- one shaped like
-- `dealerhistory`'s, that a person can file a link into, and which the watcher
-- can be pointed at with `source=decoy`.
--
-- ONLY the poll is decoyed. The circle drawn round the photograph and the
-- neighbours it is compared against still come from the real MySQL, so the link
-- filed should be a real `selfieimage_s3` value and the run that follows is a
-- real finding rather than a rehearsal.
--
-- dh_id starts at 900,000,000 and that is load-bearing: `auto_watcher_runs` is
-- keyed on dh_id, and a decoy numbering from 1 would collide with the CRM's own
-- low ids and replace a real upload's account of itself with a demonstration.
-- The real table is in the fourteen millions.
--
-- Written by app/core/decoy_db.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS decoy_uploads (
  dh_id             BIGINT          NOT NULL,
  source_url        VARCHAR(2048)   NOT NULL DEFAULT '',
  dealer_id         VARCHAR(64)     NOT NULL DEFAULT '',
  post_user         VARCHAR(64)     NOT NULL DEFAULT '',
  visit_date        VARCHAR(32)     NOT NULL DEFAULT '',
  entry_timestamp   VARCHAR(32)     NOT NULL DEFAULT '',
  latitude          DECIMAL(12,8)   NULL,
  longitude         DECIMAL(12,8)   NULL,
  location          TEXT            NOT NULL DEFAULT '',
  filed_at          TIMESTAMP       NULL,
  filled_from       VARCHAR(64)     NOT NULL DEFAULT '',
  note              TEXT            NOT NULL DEFAULT '',
  PRIMARY KEY (dh_id)
);
CREATE INDEX IF NOT EXISTS decoy_uploads_idx_filed_at ON decoy_uploads (filed_at);

-- --------------------------------------------------------------------------
-- image_vectors -- the local copy of every embedding
--
-- Pinecone holds the corpus the service searches; this holds the same vectors
-- so that corpus survives the index being deleted or the account lapsing.
-- Re-embedding 59,000 images instead costs about $167 at the measured
-- $0.002828 an image, which is the whole reason this table exists.
--
-- Keyed by (namespace, doc_id), because the image namespace and the scene
-- namespace both hold a vector for the same image_id and they are different
-- vectors. The default namespace is the empty string, not NULL, so that the
-- primary key can actually compare it.
--
-- `embedding` is the vector as little-endian float32 -- 6,144 bytes at
-- EMBEDDING_DIMENSION=1536, so 59,000 images are ~350 MiB per namespace.
-- BYTEA and not pgvector: the extension is not installed on this server, and
-- app/core/vector_store_pg.py searches by exact scan instead. Installing
-- pgvector later is an ALTER TABLE, not a re-ingest -- the bytes decode to the
-- same numbers either way.
--
-- Written by app/core/vector_store_pg.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS image_vectors (
  namespace       VARCHAR(64)     NOT NULL DEFAULT '',
  doc_id          VARCHAR(128)    NOT NULL,
  dimension       BIGINT          NOT NULL DEFAULT 0,
  embedding       BYTEA           NOT NULL,
  metadata_json   TEXT            NULL,
  updated_at      TIMESTAMP       NULL,
  PRIMARY KEY (namespace, doc_id)
);
CREATE INDEX IF NOT EXISTS image_vectors_idx_doc_id ON image_vectors (doc_id);
CREATE INDEX IF NOT EXISTS image_vectors_idx_updated_at ON image_vectors (updated_at);

-- --------------------------------------------------------------------------
-- image_intake -- the intake log
--
-- The front door of the second pipeline, one row per CHECK. Not one row per
-- image: a refused photograph is retaken and checked again, and the sequence of
-- attempts is the thing a reupload flow reads. Append-only; nothing here is
-- updated in place, and a collision on the key is the identical check at the
-- identical instant -- a double submission, not a new event.
--
-- Rows are written for accepts as much as for refusals. Three of the five
-- refusal rules are POLICY (is a partial view acceptable, is a selfie, is a
-- non-construction photograph) and the only way to ask later whether a rule was
-- set right is to hold the answers behind the images that passed. Keeping only
-- the refusals is what forced docs/quality_gate.md to go back and re-pay for a
-- corpus it had already read.
--
-- dh_id, dealer_id and post_user are nullable and stay nullable. The check runs
-- BEFORE an image is ingested, so nothing in this service can look them up --
-- they arrive from the caller or not at all. A row without them still records
-- that a photograph was refused, just not whom to ask for another one.
--
-- Booleans are SMALLINT NULL, like every other table here: NULL means the
-- question was never reached, which is not the same fact as false.
--
-- Written by app/core/intake_record.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS image_intake (
  intake_id               CHAR(64)         NOT NULL,
  image_id                VARCHAR(128)     NOT NULL DEFAULT '',
  checked_at              TIMESTAMP        NULL,
  source_url              TEXT             NOT NULL DEFAULT '',
  dh_id                   BIGINT           NULL,
  dealer_id               TEXT             NOT NULL DEFAULT '',
  post_user               TEXT             NOT NULL DEFAULT '',
  visit_date              TEXT             NOT NULL DEFAULT '',
  status                  TEXT             NOT NULL DEFAULT '',
  verdict                 TEXT             NOT NULL DEFAULT '',
  reupload_required       SMALLINT         NULL,
  stage                   TEXT             NOT NULL DEFAULT '',
  primary_reason          TEXT             NOT NULL DEFAULT '',
  reasons                 TEXT             NOT NULL DEFAULT '',
  legibility              TEXT             NOT NULL DEFAULT '',
  frame_has_content       SMALLINT         NULL,
  shows_construction      SMALLINT         NULL,
  selfie_framing          TEXT             NOT NULL DEFAULT '',
  building_framing        TEXT             NOT NULL DEFAULT '',
  work_framing            TEXT             NOT NULL DEFAULT '',
  confidence              DOUBLE PRECISION NULL,
  intake_note             TEXT             NOT NULL DEFAULT '',
  quality_status          TEXT             NOT NULL DEFAULT '',
  quality_reason          TEXT             NOT NULL DEFAULT '',
  quality_blur            DOUBLE PRECISION NULL,
  quality_brightness      DOUBLE PRECISION NULL,
  quality_dark_fraction   DOUBLE PRECISION NULL,
  quality_bright_fraction DOUBLE PRECISION NULL,
  quality_pixels          TEXT             NOT NULL DEFAULT '',
  intake_model            TEXT             NOT NULL DEFAULT '',
  answer_temperature      DOUBLE PRECISION NULL,
  truncated               SMALLINT         NULL,
  schema_problems         TEXT             NOT NULL DEFAULT '',
  vision_input_tokens     BIGINT           NULL,
  vision_output_tokens    BIGINT           NULL,
  vision_thought_tokens   BIGINT           NULL,
  total_tokens            BIGINT           NULL,
  cost_usd                DOUBLE PRECISION NULL,
  message                 TEXT             NOT NULL DEFAULT '',
  PRIMARY KEY (intake_id)
);
CREATE INDEX IF NOT EXISTS image_intake_idx_image_id ON image_intake (image_id);
CREATE INDEX IF NOT EXISTS image_intake_idx_checked_at ON image_intake (checked_at);
CREATE INDEX IF NOT EXISTS image_intake_idx_verdict ON image_intake (verdict);
CREATE INDEX IF NOT EXISTS image_intake_idx_primary_reason ON image_intake (primary_reason);
CREATE INDEX IF NOT EXISTS image_intake_idx_dh_id ON image_intake (dh_id);
CREATE INDEX IF NOT EXISTS image_intake_idx_dealer_id ON image_intake (dealer_id);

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
--     vector_indexed = EXCLUDED.vector_indexed,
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
-- ALTER TABLE scenes_in ALTER COLUMN scene_truncated TYPE text;   -- and each other flag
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
-- Retiring the scene vectors
--
-- The scene descriptions used to be embedded as a second vector each, in their
-- own Pinecone namespace, and five columns across these three tables described
-- that vector or the tokens it cost. Nothing embeds text any more -- the image
-- is the only thing that goes to `embedContent` -- so the columns are gone from
-- the CREATE TABLE statements above and from the code that writes them.
--
-- A database created from THIS file already has the right shape and needs none
-- of what follows. Run these five statements once against a database created
-- from an earlier copy of it, which still has the columns. They are safe to run
-- twice: IF EXISTS makes a second run a notice rather than an error.
--
-- This DISCARDS DATA and is not reversible. `scene_embed_tokens` holds the real
-- per-image token counts of every ingest run so far, and dropping the column
-- drops them -- so `image_scenes.total_tokens` keeps summing to the historical
-- figure while the line that explains part of it is no longer there. Export the
-- column first if the breakdown matters:
--
--     \copy (SELECT image_id, scene_embed_tokens FROM image_scenes)
--       TO 'image_data/scene_embed_tokens.csv' WITH (FORMAT csv, HEADER true)
--
-- Leaving the columns in place is also a valid answer: nothing writes or reads
-- them any more, and every one either is nullable or carries a default, so an
-- INSERT that omits them succeeds. They are then dead weight that a reader of
-- the schema has to be told about, which is the only reason to drop them.
--
-- The Pinecone side is not SQL. `python -m scripts.drop_scene_vectors` empties
-- the retired namespace and the mirrored rows that shadow it.
-- --------------------------------------------------------------------------

-- ALTER TABLE image_urls   DROP COLUMN IF EXISTS scene_indexed;
-- ALTER TABLE image_matches DROP COLUMN IF EXISTS scene_score;
-- ALTER TABLE image_scenes DROP COLUMN IF EXISTS scene_vector_id;
-- ALTER TABLE image_scenes DROP COLUMN IF EXISTS scene_indexed;
-- ALTER TABLE image_scenes DROP COLUMN IF EXISTS scene_embed_tokens;

-- --------------------------------------------------------------------------
-- image_intake_thumbs -- a small copy of every photograph the door looked at
--
-- The ONE place this service keeps bytes, and it is deliberate. Everywhere else
-- the link is the copy: an ingested photograph lives in S3 and `image_urls`
-- records where. A REFUSED one has no link -- it arrived as an upload, was read,
-- judged and dropped, which is what makes a refusal cost $0.0006 and leave
-- nothing behind. Measured on the live log: 3 of 709 intake rows could be
-- resolved to a link anywhere in this database, so the other 706 were a verdict
-- about a photograph nobody could look at.
--
-- A thumbnail and not the original: scaled to INTAKE_THUMBNAIL_PX on the long
-- edge, re-encoded JPEG, 10-25 KB a row. `image_id` on `image_intake` remains the
-- hash of the ORIGINAL bytes and nothing re-derives a verdict from this picture.
--
-- Its own table rather than a column on `image_intake`, so a retention rule can
-- empty it without touching the log it illustrates and the log row stays the
-- width it was.
--
-- Written by app/core/intake_thumb.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS image_intake_thumbs (
  intake_id   CHAR(64)      NOT NULL,
  image_id    VARCHAR(128)  NOT NULL DEFAULT '',
  mime_type   VARCHAR(64)   NOT NULL DEFAULT 'image/jpeg',
  width       INTEGER       NULL,
  height      INTEGER       NULL,
  size_bytes  BIGINT        NULL,
  thumbnail   BYTEA         NOT NULL,
  PRIMARY KEY (intake_id)
);
CREATE INDEX IF NOT EXISTS image_intake_thumbs_idx_image_id
  ON image_intake_thumbs (image_id);

-- --------------------------------------------------------------------------
-- Verify
-- --------------------------------------------------------------------------

\connect uzi_image_analysis

\dt

SELECT COUNT(*) AS image_urls_rows FROM image_urls;
SELECT COUNT(*) AS image_matches_rows FROM image_matches;
SELECT COUNT(*) AS image_scenes_rows FROM image_scenes;
SELECT COUNT(*) AS auto_watcher_runs_rows FROM auto_watcher_runs;
SELECT COUNT(*) AS decoy_uploads_rows FROM decoy_uploads;
SELECT COUNT(*) AS image_intake_thumbs_rows FROM image_intake_thumbs;
SELECT COUNT(*) AS image_approvals_rows FROM image_approvals;
