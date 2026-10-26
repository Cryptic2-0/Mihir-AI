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
  -- The same question as `construction_stage`, asked floor by floor, and the ONE
  -- column on this table that is JSON rather than a delimited list. It has to be:
  -- it is an array of OBJECTS -- {floor_index, stage, work_complete, evidence} --
  -- and "; ".join over a list of dicts writes Python reprs that nothing can parse
  -- back. `app/core/scene_record.OBJECT_COLUMNS` is the one place that knows,
  -- and it hands the cell back as a list of dicts or an empty list, never a
  -- string and never NULL.
  --
  -- `''` and not `'[]'` for "nothing to report", so a row written before this
  -- field existed reads back the same as one that answered with an empty array.
  -- Both come out of `normalise` as [].
  --
  -- app/core/floor_stage.py resolves it into the headline a reader wants: the
  -- topmost floor with work still outstanding, which is NOT the most advanced
  -- rung -- a plastered ground floor would otherwise outvote a frame going up two
  -- floors above it. Empty is the ordinary answer for a close-up or a shopfront.
  floor_stages TEXT NOT NULL DEFAULT '',
  -- The scope: HOW BIG the project is. These two multiply into a gross built
  -- area in app/core/scope_model.py, which buckets it into small/medium/large --
  -- the figure the duration forecast scales with.
  footprint_band TEXT NOT NULL DEFAULT '',
  -- What the finished building will evidently have, which can exceed
  -- storeys_visible above: starter bars projecting over the top slab are
  -- evidence of another floor to come.
  storeys_planned BIGINT NULL,
  -- Not scope -- it says nothing about size. It decides how the STAGE is read:
  -- the same recorded `slab_cast` is the structural work on an RCC frame, where
  -- the slab is cast with the skeleton, and the envelope on a load-bearing house,
  -- where it lands on walls that already stand.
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
  stage_prompt_version BIGINT NULL,
  upright_turn BIGINT NULL,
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
-- Added after the table shipped, when the questionnaire grew the per-floor
-- question. `SceneRecordStore._ensure_columns` adds it to an older copy on the
-- first write -- it probes every column in SCENE_COLUMNS with a `LIMIT 0` and
-- ALTERs in whatever is missing -- so running this on an existing database is
-- belt and braces rather than a migration. It is spelled out anyway because the
-- app role may not own the table, and then only an admin running this file can
-- add it: see the note at the top of this file, and scripts/postgres_app_role.sql.
--
-- **An existing row keeps its blank cell and that is correct.** Nothing is
-- back-filled: no image read before this field existed was ever asked the
-- per-floor question, and `app/core/floor_stage.py` falls back to the
-- whole-building `construction_stage` for exactly those rows, recording
-- `headline_basis = 'construction_stage'` so the two can be told apart.
ALTER TABLE image_scenes ADD COLUMN IF NOT EXISTS floor_stages TEXT NOT NULL DEFAULT '';
ALTER TABLE image_scenes ADD COLUMN IF NOT EXISTS upright_turn BIGINT NULL;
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
--   * `structural_observations`, `safety_observations`, `fraud_reasons` and
--     `judge_gaps` are lists flattened with "; " -- never a comma, because the
--     model writes sentences containing commas. Same rule and the same separator
--     as image_scenes.
--   * A SHORT LIST of these columns is what puts a row on a reviewer's worklist,
--     and no others do: `pair` (same_photo), `dealer_match` (too_different) and
--     `progress` (regressed or no_change). `ppe` was one and `quality_left`
--     another; both rules are gone and so are their columns. A helmet is not
--     evidence about whether a record describes the visit it is filed against,
--     and whether a photograph is readable is gate 1's question -- measured at
--     the front door and stored on `image_intake`, with the model's own sharpness
--     answer on `image_scenes.image_quality`. A live table may still hold the
--     dropped columns, because `_ensure_columns` adds and never drops; see
--     scripts/drop_verdict_quality_columns.py.
--     `verdict_model.FLAG_RULES` is the one definition of the list; the
--     filter the Verdict screen sends is generated from it, so read it there
--     rather than trusting this comment. Every other column here explains a flag
--     rather than raising one.
--   * `area_agreement` / `area_note` are the inverse reading: two photographs
--     logged at ONE SPOT that are not of the same place. Derived free from the
--     metres, the cosine and both questionnaires, and currently recorded WITHOUT
--     raising a flag -- the floor it would fire on has not been fitted yet. See
--     scripts/area_disagreement_report.py.
--   * THE CONSTRUCTION STAGE IS NOT HERE. `stage`, `stage_basis`,
--     `stage_confidence`, `indicators`, `stage_days`, `floor_level` and
--     `floor_level_note` were columns on this table and are gone, along with the
--     `image_comparisons_idx_stage` index. A rung consolidated from one upload
--     and one reference was the weakest answer on the row, and the same question
--     is answered properly off image_scenes -- every photograph of a site, with a
--     weighted vote, a drop reason per image and a timeline -- by
--     app/core/site_progress.py, on the Stage detection screen. What stayed is
--     `progress`, because it is not a reading of the building but one of the four
--     grounds for review.
--
--     An existing database still HAS those seven columns: they are NOT NULL
--     DEFAULT '' or nullable, so an insert that no longer names them keeps
--     working, and nothing reads them. Dropping them is a separate, reviewed
--     step -- see scripts/rename_construction_stages.py, which also rewrites the
--     renamed rungs in image_scenes.construction_stage.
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
  same_site TEXT NOT NULL DEFAULT '',
  scene_agreement DECIMAL(16,8) NULL,
  scene_differences TEXT NOT NULL DEFAULT '',
  dealer_match TEXT NOT NULL DEFAULT '',
  dealer_match_note TEXT NOT NULL DEFAULT '',
  dealer_photos BIGINT NULL,
  dealer_similarity DECIMAL(16,8) NULL,
  dealer_scene_agreement DECIMAL(16,8) NULL,
  area_agreement TEXT NOT NULL DEFAULT '',
  area_note TEXT NOT NULL DEFAULT '',
  pair TEXT NOT NULL DEFAULT '',
  pair_reason TEXT NOT NULL DEFAULT '',
  progress TEXT NOT NULL DEFAULT '',
  progress_note TEXT NOT NULL DEFAULT '',
  structural_observations TEXT NOT NULL DEFAULT '',
  safety_compliance TEXT NOT NULL DEFAULT '',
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
CREATE INDEX IF NOT EXISTS image_comparisons_idx_left_image_id ON image_comparisons (left_image_id);
CREATE INDEX IF NOT EXISTS image_comparisons_idx_left_url ON image_comparisons (left_url);
CREATE INDEX IF NOT EXISTS image_comparisons_idx_left_post_user ON image_comparisons (left_post_user);
CREATE INDEX IF NOT EXISTS image_comparisons_idx_left_dealer_id ON image_comparisons (left_dealer_id);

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
-- image_reviews -- the head office queue, keyed on the PHOTOGRAPH
--
-- Gate 4. Two quite different things put a row here and the table deliberately
-- does not tell them apart by a kind column, because what a person has to do
-- about them is the same -- look at the photograph and say yes or no:
--
--   * a fraud finding from gate 3, so somebody decides whether the flag stands
--     before the photograph is allowed to become a permanent floor reading; and
--   * a photograph that came through on a CHALLENGE, which arrives here whatever
--     gate 3 concluded. A clean fraud check on a released photograph is evidence
--     for the reviewer and not a substitute for one: a challenge is the single
--     place in this service where the party being checked overrules the check,
--     and it costs a sentence and a button to file. REVIEW_REQUIRED_FOR_CHALLENGE
--     switches that half off.
--
-- IT IS KEYED ON image_id AND THAT IS THE WHOLE REASON IT IS NOT image_approvals.
-- image_approvals above is keyed on comparison_id, and a photograph that reaches
-- head office BECAUSE IT WAS CHALLENGED may have no comparison at all: a dealer
-- with no neighbours in the corpus produces no pair, and so no id to approve.
-- The photograph is the one identity every gate of this pipeline shares -- the
-- same reasoning image_ingest_queue and image_workflow are keyed on. So this is
-- a second table rather than a widened first one, and image_approvals keeps
-- existing and keeps its meaning: one reviewer's tick or cross on one PAIR. Two
-- decisions about two different things, never one table with a role column.
--
-- ONE ROW PER PHOTOGRAPH, EVER. A photograph flagged, reviewed, re-checked and
-- flagged again updates the row it already has. That is deliberate and it is the
-- same bargain image_ingest_queue makes: the sequence of how a photograph got
-- looked at is recoverable from image_comparisons and image_intake, and what a
-- queue needs is one place in the line per photograph rather than a pile of
-- them.
--
-- decision is nullable and three-state, like every boolean in this schema. NULL
-- means nobody has decided and the row is still work -- which is a different
-- fact from a decision of `no`, and the whole difference a queue exists to keep.
-- TRUE lets the photograph through to a stage reading; FALSE upholds the flag and
-- closes it, and gate 4 is the end of the line: nothing downstream reopens a
-- closed photograph.
--
-- reason is a LIST joined with '; ' and not with a comma, the house separator
-- everywhere a column holds more than one value.
--
-- It holds exactly TWO values, and they are the two GROUNDS on which a
-- photograph reaches head office, not the verdict that got it here:
--
--     challenge   the door refused it and the person at the site said the door
--                 was wrong, so it came through on an objection
--     fraud       the fraud check flagged it
--
-- Both at once is normal and is why this is a list: a photograph challenged
-- past the door and THEN flagged reads 'challenge; fraud', and the screen has
-- to show both because they are independent reasons to look at it. Opening a
-- second time widens the list rather than replacing it.
--
-- What this column deliberately does NOT hold is the fraud KIND -- the model's
-- own word, 'fraud' or 'suspected'. That already lives on image_comparisons and
-- copying it here would duplicate a fact and, worse, make the per-ground counts
-- unbounded: the model can answer with a word nobody has bucketed, and a queue
-- summary that silently drops it is a queue summary that lies. The grounds are
-- a closed set of two; the verdict is looked up.
--
-- app/core/review_record.py REASONS is the definition. This comment is a copy.
--
-- comparison_id and intake_id are CHAR(64) DEFAULT '', which PostgreSQL
-- BLANK-PADS ON READ: an absent one comes back as sixty-four SPACES, not as ''.
-- Strip on read and TRIM() in SQL. app/core/ingest_queue.py explains this at
-- length and every reader in this codebase already follows it.
--
-- reviewer is a name the caller sent, NOT an authenticated identity. This
-- service has no authentication and does not pretend to, and an unsigned
-- decision is worth more than a decision nobody could record -- so the column
-- defaults to '' rather than being required.
--
-- The three indexes are the three questions asked of it: (decision, opened_at)
-- is the queue itself, oldest undecided first, which is the only ordering that
-- matters; opened_at alone is the age report; comparison_id is the join back
-- from a verdict screen to the review it opened.
--
-- A NEW TABLE, so it needs no _ensure_columns migration of the kind
-- app/core/intake_record.py and app/core/intake_challenge.py carry -- CREATE
-- TABLE IF NOT EXISTS cannot reshape a table that already exists, and there is
-- no deployment that has this one in an older shape. Worth knowing why that
-- matters here: the CREATE INDEX statements below the CREATE TABLE would raise
-- against a pre-existing table missing one of these columns, which is a bug this
-- repo has already hit once, on image_intake_challenges.
--
-- Written by app/core/review_record.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS image_reviews (
  image_id       VARCHAR(128)   NOT NULL,
  reason         TEXT           NOT NULL DEFAULT '',
  comparison_id  CHAR(64)       NOT NULL DEFAULT '',
  intake_id      CHAR(64)       NOT NULL DEFAULT '',
  opened_at      TIMESTAMP      NULL,
  decision       SMALLINT       NULL,
  reviewer       VARCHAR(64)    NOT NULL DEFAULT '',
  note           VARCHAR(1024)  NOT NULL DEFAULT '',
  decided_at     TIMESTAMP      NULL,
  PRIMARY KEY (image_id)
);
CREATE INDEX IF NOT EXISTS image_reviews_idx_decision ON image_reviews (decision, opened_at);
CREATE INDEX IF NOT EXISTS image_reviews_idx_opened_at ON image_reviews (opened_at);
CREATE INDEX IF NOT EXISTS image_reviews_idx_comparison ON image_reviews (comparison_id);

-- --------------------------------------------------------------------------
-- image_intake_challenges -- the field executive's objection to a refusal
--
-- The intake gate is the ONE decision in this service with no person anywhere in
-- it: a photograph is refused in arithmetic plus a third of a cent of model
-- time, and the party who was actually at the site never gets a say. This table
-- is that say -- one row per refusal somebody disputes, carrying the sentence
-- they wrote about why the machine is wrong.
--
-- THE VERDICT IS UNTOUCHED AND THE PHOTOGRAPH IS RELEASED. Those are two facts,
-- not one, and the table holds them in two places on purpose.
--
-- The verdict in image_intake is never rewritten. This row sits beside it,
-- exactly as image_approvals sits beside a comparison. Letting the challenged
-- party edit the finding would make the log a record of what people wanted
-- rather than of what happened -- and the refusal is the evidence a re-fit reads,
-- so the row that said `reupload` still says `reupload` for ever.
--
-- What released and released_at record is that the photograph went into
-- image_ingest_queue anyway, with released_by = 'challenge', and was ingested
-- from there with the gate SKIPPED -- because asking the door a second time would
-- refuse the very image the objection was about. It costs a full ingest,
-- $0.002828 against the $0.000776 the refusal cost, spent on the word of
-- somebody who was standing at the site. INTAKE_CHALLENGE_RELEASES switches that
-- half off and leaves the objection as it originally shipped: a record and
-- nothing more.
--
-- This reverses the policy this table was created under, which was stated at
-- length right here and said the challenge does NOT un-refuse the photograph.
-- It still does not un-refuse it. It ingests it regardless, which turns out to
-- be the thing anybody actually wanted, and the refusal survives to be counted.
--
-- What the table still buys, either way, is the queue the rules are corrected
-- against: the refusals somebody at the site says are wrong. A release without
-- that list would be a hole in the gate; the list without the release was a
-- complaints box.
--
-- released is nullable and three-state like everything else here. NULL means the
-- question was never reached -- an objection filed while releases were switched
-- off. FALSE means a release was attempted and could not be done: a refused
-- UPLOAD has no link, and its only copy is the original in image_intake_photos,
-- so with INTAKE_KEEP_ORIGINAL off there are no bytes left to ingest and the
-- honest answer is to fail the release rather than queue a row nothing can ever
-- drain.
--
-- THE TWO NEW COLUMNS NEED AN ALTER ON A LIVE DATABASE. CREATE TABLE IF NOT
-- EXISTS does not reshape a table that already exists, so a deployment that has
-- this table has it without released and released_at -- and then
-- image_intake_challenges_idx_released below is a CREATE INDEX against a column
-- that is not there, which raises. app/core/intake_challenge.py handles it by
-- running its _ensure_columns migration BEFORE ensure_table for exactly that
-- reason. By hand, against a database created from an earlier copy of this file,
-- run these two first; IF NOT EXISTS makes a second run a notice, not an error:
--
--   ALTER TABLE image_intake_challenges ADD COLUMN IF NOT EXISTS released SMALLINT NULL;
--   ALTER TABLE image_intake_challenges ADD COLUMN IF NOT EXISTS released_at TIMESTAMP NULL;
--
-- The asymmetry with image_approvals is the point. An approval is head office
-- clearing a flag about somebody ELSE's photograph; a challenge is the field
-- executive objecting to a refusal of their OWN. Two decisions, two tables,
-- never one with a role column.
--
-- Keyed on intake_id. challenged is nullable and three-state: NULL means nobody
-- has said anything, which is not false -- false is an objection withdrawn.
-- challenger is a name the caller sent, NOT an authenticated identity; this
-- service has no authentication and does not pretend to.
--
-- Written by app/core/intake_challenge.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS image_intake_challenges (
  intake_id   CHAR(64)       NOT NULL,
  challenged  SMALLINT       NULL,
  challenger  VARCHAR(64)    NOT NULL DEFAULT '',
  reason      VARCHAR(1024)  NOT NULL DEFAULT '',
  released    SMALLINT       NULL,
  released_at TIMESTAMP      NULL,
  decided_at  TIMESTAMP      NULL,
  PRIMARY KEY (intake_id)
);
CREATE INDEX IF NOT EXISTS image_intake_challenges_idx_challenged ON image_intake_challenges (challenged);

-- --------------------------------------------------------------------------
-- stage_prompt_versions -- the construction-stage definitions, versioned
--
-- One of the fifty-nine questions in app/core/image_fields.py carries almost
-- all of the judgement: construction_stage, whose note defines what each rung
-- LOOKS LIKE. Two thousand characters decide whether a pile of earth reads as
-- excavation_foundation or plinth. This table lets that prose be rewritten
-- without a deploy, one row per version.
--
-- `ladder` is WHICH stages are live under this version, in order, under which
-- names -- a JSON object of {stage_id, name} lists, see app/core/stage_ladder.py.
-- NULL means the seed ladder in the code, which is every version published before
-- stages became editable. The names and the definitions live on one row because
-- they must move together: a rollback restores both.
--
-- No column ever changes because of a row in here. The stage is one text column
-- on image_scenes whatever its vocabulary, so a stage edit needs no migration.
--
-- Version 0 is the code: an empty table means the service runs on the wording it
-- shipped with, and active = 0 on every row gets back there. Versions exist
-- because prompt wording in this service has broken things quietly before --
-- rules added to the JUDGE prompt dropped duplicate detection from 18/19 to
-- 1-5/19, measured and reverted three times, with nothing malformed on the way
-- down. image_scenes.stage_prompt_version records which wording read each
-- photograph, which is what makes a regression attributable at all.
--
-- Written by app/core/stage_prompt.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS stage_prompt_versions (
  version     INTEGER       NOT NULL,
  body        TEXT          NOT NULL DEFAULT '',
  author      VARCHAR(64)   NOT NULL DEFAULT '',
  summary     VARCHAR(500)  NOT NULL DEFAULT '',
  active      SMALLINT      NULL,
  created_at  TIMESTAMP     NULL,
  ladder      TEXT          NULL,
  PRIMARY KEY (version)
);
CREATE INDEX IF NOT EXISTS stage_prompt_versions_idx_active ON stage_prompt_versions (active);
ALTER TABLE stage_prompt_versions ADD COLUMN IF NOT EXISTS ladder TEXT NULL;

-- --------------------------------------------------------------------------
-- construction_stages -- the construction-stage ladder itself
--
-- One row per stage, and THIS IS WHAT THE SERVICE READS: `kind` and `position`
-- say where a stage sits, `deleted` whether it is still offered to the model.
-- The table is created and filled with the stages that ship the first time
-- anything asks for them, so the ladder lives here rather than in the code --
-- adding, renaming, reordering and deleting one is an UPDATE, not a deploy.
--
-- Rows are never deleted. A deleted stage is `deleted = 1`, and every finding
-- that cites it still resolves to it: `aliases` is a JSON array of every name the
-- stage has had, which is how a reading stored under an old name keeps pointing
-- at its stage after a rename -- and why no name is ever given to a second stage
-- (the service offers the next free `_v1`, `_v2` instead).
--
-- `definition` is what the stage LOOKS LIKE in a photograph: the sentence the
-- model is given for it. It lives on the stage rather than in a block of prose,
-- so it travels with a rename and cannot describe a stage that is not there.
-- stage_prompt_versions.body keeps the whole note per published wording.
--
-- `role` is what the code hooks on (roof_slab, fallback, ...) so renaming a stage
-- never switches a behaviour off. `phase_by_system`, `tmt_group` and
-- `completion_pct` are what the forecasts read; NULL on a new stage means "the
-- same as the rung below it".
--
-- stage_prompt_versions.ladder holds a SNAPSHOT of this list per published
-- wording. That snapshot is not read on the hot path: it is what a rollback
-- restores and what says which stages an older reading was actually offered.
--
-- Written by app/core/stage_ladder.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS construction_stages (
  stage_id         INTEGER       NOT NULL,
  name             VARCHAR(64)   NOT NULL,
  aliases          TEXT          NOT NULL DEFAULT '',
  definition       TEXT          NOT NULL DEFAULT '',
  kind             VARCHAR(16)   NOT NULL DEFAULT 'ladder',
  position         SMALLINT      NULL,
  deleted          SMALLINT      NOT NULL DEFAULT 0,
  role             VARCHAR(32)   NULL,
  tmt_group        VARCHAR(32)   NULL,
  phase_by_system  TEXT          NULL,
  completion_pct   REAL          NULL,
  created_by       VARCHAR(64)   NOT NULL DEFAULT '',
  created_at       TIMESTAMP     NULL,
  PRIMARY KEY (stage_id)
);
ALTER TABLE construction_stages ADD COLUMN IF NOT EXISTS definition TEXT NOT NULL DEFAULT '';
ALTER TABLE construction_stages ADD COLUMN IF NOT EXISTS kind VARCHAR(16) NOT NULL DEFAULT 'ladder';
ALTER TABLE construction_stages ADD COLUMN IF NOT EXISTS position SMALLINT NULL;
ALTER TABLE construction_stages ADD COLUMN IF NOT EXISTS deleted SMALLINT NOT NULL DEFAULT 0;
CREATE UNIQUE INDEX IF NOT EXISTS construction_stages_idx_name ON construction_stages (name);
CREATE INDEX IF NOT EXISTS construction_stages_idx_live ON construction_stages (deleted, position);
CREATE INDEX IF NOT EXISTS image_intake_challenges_idx_released ON image_intake_challenges (released);

-- --------------------------------------------------------------------------
-- stage_prompt_drafts -- candidate definitions, saved and not live
--
-- Wording somebody is still working on. Before this table the only two states
-- were "in a browser tab" and "published", so keeping a candidate meant putting
-- it in front of every photograph read afterwards.
--
-- A draft is deliberately NOT a version. stage_prompt_versions.version is cited
-- by number on every image_scenes row read under it, so those numbers have to
-- mean "a wording that actually judged photographs" -- handing one to a
-- candidate that may never be published would leave the history full of numbers
-- that read nothing. Drafts have their own counter here, and publishing one
-- mints a version at that moment.
--
-- NOTHING ON THE PHOTOGRAPH PATH READS THIS TABLE. build_prompt() asks
-- stage_prompt.active_body(), which only ever looks at published rows, so a
-- draft is inert by construction.
--
-- A row here may be invalid -- half-written is the normal state of a draft --
-- and stage_prompt.validate() is reported on read rather than enforced on save.
-- It is enforced on publish.
--
-- notes is the plain English that produced the body, kept because it is the only
-- record of what somebody was trying to change. based_on is the version it was
-- written against, NULL for the wording in the code: a draft based on v3 offered
-- while v5 is live is about to undo two changes, and only that column says so.
--
-- Written by app/core/stage_draft.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS stage_prompt_drafts (
  draft_id    INTEGER       NOT NULL,
  body        TEXT          NOT NULL DEFAULT '',
  author      VARCHAR(64)   NOT NULL DEFAULT '',
  summary     VARCHAR(500)  NOT NULL DEFAULT '',
  notes       TEXT          NOT NULL DEFAULT '',
  based_on    INTEGER       NULL,
  model       VARCHAR(64)   NOT NULL DEFAULT '',
  cost_usd    DECIMAL(16,8) NULL,
  created_at  TIMESTAMP     NULL,
  updated_at  TIMESTAMP     NULL,
  PRIMARY KEY (draft_id)
);
CREATE INDEX IF NOT EXISTS stage_prompt_drafts_idx_updated ON stage_prompt_drafts (updated_at);

-- --------------------------------------------------------------------------
-- stage_draft_definitions -- what a draft proposes, stage by stage
--
-- The relation between a saved draft and construction_stages. The draft's body
-- is still the prose somebody edits and what a publish reads; these rows are the
-- same sentences split onto the stage each one is about, rewritten on every save.
--
-- Keyed by stage_id, never by name: renaming a stage must not orphan the drafts
-- that describe it. That is also what lets the question be asked the other way --
-- which drafts say something about this stage -- and what makes a draft that
-- describes a stage somebody has since deleted visible as such.
--
-- Written by app/core/stage_draft.py, whose CREATE_DEFINITIONS_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS stage_draft_definitions (
  draft_id    INTEGER       NOT NULL,
  stage_id    INTEGER       NOT NULL,
  definition  TEXT          NOT NULL DEFAULT '',
  PRIMARY KEY (draft_id, stage_id)
);
CREATE INDEX IF NOT EXISTS stage_draft_definitions_idx_stage ON stage_draft_definitions (stage_id);

-- --------------------------------------------------------------------------
-- image_ingest_queue -- the second half of an ingest, after the caller has gone
--
-- POST /main/ingest used to do all of it inside one request: the intake check,
-- then an embedContent, then the fifty-eight-field vision probe, and only then an
-- answer. That is $0.002828 and 20 to 60 seconds a photograph -- measured, and it
-- is the probe's truncation retry on Odia and Bengali signage that makes the tail
-- so long. The caller on the other end is a field executive holding a phone at a
-- site, and the only thing they need back is whether the photograph was any good.
--
-- So the request now stops at the door: check, record, answer. This table is
-- where the rest waits. One sequential worker claims the oldest row, fetches the
-- bytes, ingests them with the gate skipped -- the door has already spoken and
-- asking it twice would refuse a photograph somebody has already won an argument
-- about -- and marks the row done or error. What the caller waits for falls from
-- an embed plus a probe to one small $0.000776 model call.
--
-- ONE ROW PER PHOTOGRAPH, EVER. The key is image_id, a hash of the bytes, and
-- that is the whole reason there is no separate event id: the same picture filed
-- under a second link resolves to the same id -- which in this corpus is not an
-- edge case, it is the thing the service exists to find -- and it must not queue
-- the same work twice. Enqueueing is therefore an UPSERT that resets the working
-- set: state back to `waiting`, a fresh queued_at, started_at, finished_at and
-- message cleared. Without that reset a photograph ingested once could never be
-- requeued, which a challenge release needs it to be.
--
-- queued_at is the ONLY thing that decides the order, ASC, oldest first, and it
-- is nullable like every other timestamp here. A NULL is a timestamp write that
-- failed, not a row with no claim on the queue, so the readers sort
-- `queued_at IS NULL, queued_at ASC` -- a bare ASC puts NULLs last in PostgreSQL
-- and would strand the row for good.
--
-- want_scene is SMALLINT NULL and the three states matter more here than usual.
-- NULL means the row never said, so the worker follows SCENE_ANALYSIS_ENABLED; 0
-- means a caller asked for the vector alone. Reading NULL as 0 would quietly
-- turn every queued ingest into the $0.000181 vector-only path instead of the
-- $0.002828 full one, and nothing about the result would look wrong.
--
-- attempts against INGEST_QUEUE_MAX_ATTEMPTS is what separates a link S3 refused
-- for a second from bytes that will never decode. An exhausted row RESTS at
-- `error` with its message and is not deleted: a photograph nothing could ingest
-- is precisely the thing somebody has to be able to find.
--
-- intake_id is CHAR(64) to match image_intake, and PostgreSQL blank-pads CHAR on
-- read, so a row with no check behind it comes back as sixty-four SPACES rather
-- than ''. Compare it with TRIM(intake_id) <> '' in SQL and strip it in Python;
-- `if row["intake_id"]` is true for a row that has none.
--
-- source_url is empty for a photograph that arrived as an upload, whose only copy
-- is the original in image_intake_photos -- which is what makes a released
-- refusal ingestable at all.
--
-- Written by app/core/ingest_queue.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS image_ingest_queue (
  image_id     VARCHAR(128)  NOT NULL,
  intake_id    CHAR(64)      NOT NULL DEFAULT '',
  source_url   TEXT          NOT NULL DEFAULT '',
  mime_type    TEXT          NOT NULL DEFAULT '',
  queued_at    TIMESTAMP     NULL,
  released_by  TEXT          NOT NULL DEFAULT '',
  state        TEXT          NOT NULL DEFAULT 'waiting',
  attempts     SMALLINT      NOT NULL DEFAULT 0,
  want_scene   SMALLINT      NULL,
  meta         TEXT          NOT NULL DEFAULT '',
  started_at   TIMESTAMP     NULL,
  finished_at  TIMESTAMP     NULL,
  message      TEXT          NOT NULL DEFAULT '',
  PRIMARY KEY (image_id)
);
CREATE INDEX IF NOT EXISTS image_ingest_queue_idx_state ON image_ingest_queue (state, queued_at);
CREATE INDEX IF NOT EXISTS image_ingest_queue_idx_queued_at ON image_ingest_queue (queued_at);
CREATE INDEX IF NOT EXISTS image_ingest_queue_idx_intake ON image_ingest_queue (intake_id);

-- --------------------------------------------------------------------------
-- image_pipeline -- where each photograph has got to, and when it got there
--
-- One row per photograph, keyed on image_id, updated in place as it moves
-- through the five gates: the free local look at the bytes, the embed and the
-- fifty-eight-field probe, the intake door, the fraud check, head office, and a
-- per-floor stage reading.
--
-- IT IS DERIVED AND IT IS ALSO LOAD-BEARING, which is an uncomfortable pair and
-- worth being explicit about rather than glossing.
--
-- Derived, because every state here could in principle be recovered by joining
-- image_intake, image_intake_challenges, image_ingest_queue, image_comparisons,
-- image_reviews and floor_readings. Drop the table and rebuild it and nothing is
-- lost -- the same standing image_workflow has. And the same reason for keeping
-- it: app/core/workflow_build.py exists because that join was being done in the
-- BROWSER and kept stitching rows from four different photographs into one
-- plausible-looking run. Four rows from four photographs render exactly like one
-- coherent pipeline, which is what makes the failure worth designing out rather
-- than fixing again.
--
-- Load-bearing, because of what the reorder did to the old bypass. With
-- INGEST_PROBE_BEFORE_GATE on, the embed and the probe run BEFORE the intake
-- door -- so a REFUSED photograph now has a vector. EmbeddingService's
-- _already_held asks the vector store what it holds and treats a hit as "this
-- image is already past the door", which was a sound inference only while
-- nothing but an accepted image was ever embedded. Left alone, re-POSTing a
-- refused link a second time finds the vector, skips the gate entirely and
-- answers success: the refusal is laundered into an accept, silently, and the
-- challenge mechanism is bypassed by anybody who submits twice. Presence in the
-- vector store is therefore NO LONGER the gate bypass. THIS TABLE IS. A
-- photograph sitting at `held` must come back refused from its STORED verdict,
-- spending nothing; one at `released`, or one a reviewer cleared, goes through.
--
-- Which means PIPELINE_STATE_ENABLED off is not a neutral setting, and neither
-- is a blank RECORD_DB_HOST: with nowhere to keep a state there is nothing to
-- consult, and the old vector-present-therefore-accepted behaviour comes back.
-- An install that cannot write here must not run the reorder.
--
-- THE STATE VOCABULARY, in pipeline order. It is defined ONCE, in
-- app/core/pipeline_record.py, as module constants plus a STATES tuple, and every
-- other module and both screens import them from there. A state name typed twice
-- is a funnel that silently loses a column, and a funnel that does not add up is
-- worse than no funnel:
--
--   rejected_local   gate 0   unreadable bytes; never cost anything
--   described        gate 1   vector and questionnaire stored; the door has not
--                             ruled yet
--   held             gate 2   refused; waiting for a reupload or a challenge
--   released         gate 2   challenged through; bound for gate 4 whatever
--                             gate 3 says
--   queued_fraud     gate 2   accepted; waiting for the drainer
--   in_review        gate 3/4 on the head office queue
--   cleared          gate 3/4 through; eligible for a stage reading
--   closed           gate 4   head office upheld the flag; end of the line
--   staged           gate 5   a floor reading exists
--
-- state is TEXT and not an enum, on purpose. An enum would need an ALTER TYPE to
-- add a rung and this ladder has already been renamed once -- the construction
-- stage ladder lost walls_masonry and gained plinth with no alias table -- so a
-- shape that turns a vocabulary change into a migration is the wrong shape here.
-- The constants in pipeline_record.py are what keeps it honest, not the column
-- type.
--
-- entered_at is when it entered THIS state and is OVERWRITTEN on every move, not
-- appended to. The question this table answers is "where is it, and for how
-- long"; the history of how it got there is in the six tables the state is
-- derived from, and duplicating that history here would be a second answer to
-- one question. NULL where the timestamp write failed -- the row still stands.
--
-- released is nullable and three-state like every boolean in this schema. NULL
-- means the question was never reached, which is the answer for every photograph
-- nobody objected to and is NOT false. TRUE is the flag that sends it to head
-- office whatever gate 3 concluded, and it STAYS true after the review: `state`
-- moves on, this does not, because how a photograph got in is a permanent fact
-- about it and the reason a reviewer was ever involved.
--
-- last_error sits BESIDE the state rather than replacing it, so a photograph that
-- failed and was then retried successfully still says where it is and also still
-- says what happened. An error message cleared by the retry that fixed it is how
-- a recurring failure hides.
--
-- intake_id is the door's verdict this row's state was decided from -- the one
-- to re-read when a `held` photograph comes back and has to be refused out of
-- store rather than re-checked. It is CHAR(64) DEFAULT '', which PostgreSQL
-- BLANK-PADS ON READ: an absent one comes back as sixty-four SPACES, not as ''.
-- Strip on read and TRIM() in SQL; app/core/ingest_queue.py explains this at
-- length and every reader in this codebase already follows it.
--
-- The arrival columns -- source_url, dh_id, dealer_id, post_user, visit_date --
-- are copied from whatever filed the photograph, so a funnel screen can name the
-- account and the field user without joining back to dealerhistory over a
-- connection this service reads one column of. visit_date is TEXT and not DATE
-- deliberately: it is echoed back exactly as the CRM recorded it, and a row whose
-- date will not parse must still be able to exist.
--
-- The three indexes are the three questions: (state, entered_at) is the funnel
-- and the stalled-row report, which is the one that matters; dealer_id is one
-- site's photographs; entered_at alone is the age sweep.
--
-- A NEW TABLE, so no _ensure_columns migration of the kind
-- app/core/intake_record.py carries is needed -- there is no deployment holding
-- an older shape of it. The CREATE INDEX statements below would raise against a
-- pre-existing table missing a column, which this repo has already been bitten
-- by once on image_intake_challenges, so that is worth knowing rather than
-- assuming.
--
-- Written by app/core/pipeline_record.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS image_pipeline (
  image_id     VARCHAR(128)  NOT NULL,
  state        TEXT          NOT NULL DEFAULT '',
  entered_at   TIMESTAMP     NULL,
  source_url   TEXT          NOT NULL DEFAULT '',
  dh_id        BIGINT        NULL,
  dealer_id    TEXT          NOT NULL DEFAULT '',
  post_user    TEXT          NOT NULL DEFAULT '',
  visit_date   TEXT          NOT NULL DEFAULT '',
  released     SMALLINT      NULL,
  intake_id    CHAR(64)      NOT NULL DEFAULT '',
  last_error   TEXT          NOT NULL DEFAULT '',
  PRIMARY KEY (image_id)
);
CREATE INDEX IF NOT EXISTS image_pipeline_idx_state ON image_pipeline (state, entered_at);
CREATE INDEX IF NOT EXISTS image_pipeline_idx_dealer ON image_pipeline (dealer_id);
CREATE INDEX IF NOT EXISTS image_pipeline_idx_entered_at ON image_pipeline (entered_at);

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
-- image_vectors -- every embedding the service holds
--
-- This is the corpus the service searches. It began as a local copy of a
-- Pinecone index, so that corpus would survive the index being deleted or the
-- account lapsing -- re-embedding 59,000 images costs about $167 at the
-- measured $0.002828 an image. Pinecone is gone and the copy is now the
-- original, so there is no second copy: back this table up.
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
-- NONE OF THESE CSVs IS STILL ON DISK. urls.csv and scenes.csv were deleted on
-- 2026-09-09 after every id in them was found in
-- image_data/record_db_20260821-140724.sql, and matches.csv never existed. The
-- two generated DDL files this block used to send you to for the column order --
-- image_data/urls_schema.sql and image_data/matches_schema.sql -- went with
-- them; they were MySQL-dialect leftovers of a store two generations back, and
-- nothing in the repo referenced them. Take the column order from the CREATE
-- TABLE statements above, which are the authority this file exists to be.
--
-- Kept below as the record of how the fold-in worked. To restore history now,
-- restore the dump instead.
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
-- The scene descriptions used to be embedded as a second vector each, in a
-- namespace of their own, and five columns across these three tables described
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
-- The vectors themselves are not dropped by SQL here.
-- `python -m scripts.drop_scene_vectors` empties the retired namespace.
-- --------------------------------------------------------------------------

-- ALTER TABLE image_urls   DROP COLUMN IF EXISTS scene_indexed;
-- ALTER TABLE image_matches DROP COLUMN IF EXISTS scene_score;
-- ALTER TABLE image_scenes DROP COLUMN IF EXISTS scene_vector_id;
-- ALTER TABLE image_scenes DROP COLUMN IF EXISTS scene_indexed;
-- ALTER TABLE image_scenes DROP COLUMN IF EXISTS scene_embed_tokens;

-- --------------------------------------------------------------------------
-- image_intake_photos -- a small copy of every photograph the door looked at,
-- and the original too where INTAKE_KEEP_ORIGINAL is on
--
-- RENAMED, and this block used to create the wrong table. It read
-- `image_intake_thumbs` and copied `app/core/intake_thumb.py`, a module that no
-- longer exists; the store is `app/core/intake_photo.py` and the table is
-- `image_intake_photos`. Live, only the second exists -- the application's own
-- ensure_table created it -- so an admin running this file got a third, empty
-- table that nothing ever read. Registered in tests/test_record_db.py now, so the
-- two cannot drift apart again.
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
-- `original` is nullable on purpose: the thumbnail is always written when
-- anything is, and the original only while INTAKE_KEEP_ORIGINAL is on -- so a row
-- with a picture and no original is a legible state rather than a broken one.
-- `stored_at` is nullable for the same kind of reason: rows written before the
-- column existed were stored at a moment nobody recorded, and defaulting them to
-- now() would have every one of them claim the day of the upgrade.
--
-- Written by app/core/intake_photo.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS image_intake_photos (
  intake_id       CHAR(64)      NOT NULL,
  image_id        VARCHAR(128)  NOT NULL DEFAULT '',
  mime_type       VARCHAR(64)   NOT NULL DEFAULT 'image/jpeg',
  width           INTEGER       NULL,
  height          INTEGER       NULL,
  size_bytes      BIGINT        NULL,
  thumbnail       BYTEA         NOT NULL,
  original_mime   VARCHAR(64)   NOT NULL DEFAULT '',
  original_bytes  BIGINT        NULL,
  original        BYTEA         NULL,
  stored_at       TIMESTAMP     NULL,
  PRIMARY KEY (intake_id)
);
CREATE INDEX IF NOT EXISTS image_intake_photos_idx_image_id ON image_intake_photos (image_id);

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
-- Not a row count so much as a queue depth: anything but a small number here on
-- a quiet installation means the drainer is not running. It starts and stops with
-- the auto watcher.
SELECT COUNT(*) AS image_ingest_queue_waiting FROM image_ingest_queue WHERE state = 'waiting';
SELECT COUNT(*) AS image_intake_photos_rows FROM image_intake_photos;
SELECT COUNT(*) AS image_approvals_rows FROM image_approvals;
-- Not a row count either but a depth: photographs that have passed everything
-- the machine can decide and are waiting on a PERSON. A number that climbs and
-- never falls is a queue nobody is working, and every row in it is a photograph
-- held out of floor_readings for as long as it sits there.
SELECT COUNT(*) AS image_reviews_undecided FROM image_reviews WHERE decision IS NULL;
-- The funnel, read as a shape rather than as nine numbers: `described` piling up
-- is a door that is not being asked, `queued_fraud` piling up is a drainer that
-- is not running, `in_review` piling up is the queue above, and `held` piling up
-- is either the gate doing its job or refusing too much -- which only the reason
-- mix on image_intake can tell apart.
SELECT state, COUNT(*) AS photographs FROM image_pipeline GROUP BY state ORDER BY photographs DESC;

-- --------------------------------------------------------------------------
-- image_workflow -- one photograph's four stages, joined once
--
-- DERIVED, and never the source of truth. Every column is copied from
-- image_intake, image_comparisons, floor_readings (in the stage database) or the
-- arrival tables, and app/core/workflow_build.rebuild can reproduce any row at
-- any time. Drop it and rebuild it and nothing is lost.
--
-- It exists because the join was being done in the BROWSER and kept joining the
-- wrong things: the Workflow screen asked four questions of four tables and
-- stitched the answers together, and a step scoped by a link missed a check
-- recorded under an earlier link, while a filter the running server did not have
-- was silently ignored and returned the newest row in the whole table. Four rows
-- from four photographs render exactly like one coherent run, which is what makes
-- the failure worth designing out rather than fixing again.
--
--   * `image_id` is the key, and that is the point: it is the one identity every
--     stage shares. A link is not -- the same photograph filed twice has two of
--     them, and the intake check is recorded against the first.
--   * `reached` counts the stages that actually produced something, in order,
--     stopping at the first that did not. It is never "how far it should have
--     got".
--   * `forced`, `flagged` and `judged` are three-state SMALLINTs read back as a
--     real bool or NULL. NULL means the stage never ran, which is not false --
--     the distinction floor_readings.beyond_estimate lost once already.
--
-- Written by app/core/workflow_record.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS image_workflow (
  image_id VARCHAR(128) NOT NULL,
  built_at TIMESTAMP NULL,
  source_url VARCHAR(2048) NOT NULL DEFAULT '',
  dealer_id VARCHAR(64) NOT NULL DEFAULT '',
  visit_date DATE NULL,
  dh_id BIGINT NULL,
  filed_at TIMESTAMP NULL,
  filled_from TEXT NOT NULL DEFAULT '',
  forced SMALLINT NULL,
  intake_id VARCHAR(64) NOT NULL DEFAULT '',
  intake_verdict TEXT NOT NULL DEFAULT '',
  intake_reason TEXT NOT NULL DEFAULT '',
  intake_checked_at TIMESTAMP NULL,
  comparison_id CHAR(64) NOT NULL DEFAULT '',
  verdict TEXT NOT NULL DEFAULT '',
  fraud TEXT NOT NULL DEFAULT '',
  flagged SMALLINT NULL,
  judged SMALLINT NULL,
  similarity DECIMAL(9,6) NULL,
  headline_stage TEXT NOT NULL DEFAULT '',
  headline_floor SMALLINT NULL,
  headline_basis TEXT NOT NULL DEFAULT '',
  floors_estimated SMALLINT NULL,
  floors_observed SMALLINT NULL,
  reached SMALLINT NULL,
  note TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (image_id)
);
CREATE INDEX IF NOT EXISTS image_workflow_idx_built_at ON image_workflow (built_at);
CREATE INDEX IF NOT EXISTS image_workflow_idx_dealer_id ON image_workflow (dealer_id);
CREATE INDEX IF NOT EXISTS image_workflow_idx_reached ON image_workflow (reached);

-- --------------------------------------------------------------------------
-- image_projects -- which CRM site each photograph is of, and how sure
--
-- An account is not a site. 33 of 33 sampled IHB accounts have exactly one
-- project and dealer 2242885 has 276, so mapping a photograph to a project is a
-- judgement and this table stores the reason beside the answer:
--
--   fix     nearest project to the PHOTOGRAPH's own GPS fix, inside the site
--           radius. The only basis that is actually about this site.
--   only    the account had exactly one project.
--   recent  newest on the account, because nothing matched on the ground. Weak,
--           and project_count says how weak.
--   none    the account has no project row -- ordinary for a dealer or mason.
--
-- A reader that ignores basis will present a guess as a fact.
--
-- The dealer is taken from the CRM row for the photograph's OWN link, never
-- from our own dealer_id columns: 558 of 1,008 image_intake rows name the
-- dealer the RUN was about (an area-search anchor) rather than the
-- photograph's, and mapping through that would attribute one dealer's sites to
-- another's photographs.
--
-- Keyed by the LINK and not by image_id: image_id is a content hash, so one
-- photograph filed against several visits shares it -- which is the fraud
-- case -- and keying on it kept only the last mapping. image_id stays as an
-- indexed column and is empty on the 1,029 links the gate refused, which
-- hold no image and still hold a visit and a site.
--
-- Filled by scripts/map_image_projects.py, not at ingest: the visit behind a
-- link is found through the unindexed selfieimage_s3, and a project can be
-- created after the photograph -- so a null is not final and re-running picks
-- up whatever the CRM has learned since.
--
-- Written by app/core/image_project.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS image_projects (
  url_sha256    VARCHAR(64)   NOT NULL,
  image_id      VARCHAR(64)   NOT NULL DEFAULT '',
  source_url    TEXT          NOT NULL DEFAULT '',
  dh_id         INTEGER       NULL,
  dealer_id     VARCHAR(64)   NOT NULL DEFAULT '',
  project_id    INTEGER       NULL,
  basis         VARCHAR(16)   NOT NULL DEFAULT 'none',
  distance_m    DECIMAL(10,1) NULL,
  project_count INTEGER       NULL,
  note          VARCHAR(500)  NOT NULL DEFAULT '',
  resolved_at   TIMESTAMP     NULL,
  PRIMARY KEY (url_sha256)
);
CREATE INDEX IF NOT EXISTS image_projects_idx_image ON image_projects (image_id);
CREATE INDEX IF NOT EXISTS image_projects_idx_project ON image_projects (project_id);
CREATE INDEX IF NOT EXISTS image_projects_idx_dealer ON image_projects (dealer_id);
CREATE INDEX IF NOT EXISTS image_projects_idx_basis ON image_projects (basis);


-- --------------------------------------------------------------------------
-- The CRM directory: our copy of the dealers, employees and projects the
-- screens name. Filled from the CRM by primary key, refreshed daily. See
-- app/core/crm_directory.py, which carries the same statements.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS crm_dealers (
  dealer_id       TEXT             NOT NULL,
  dealer_name     TEXT             NULL,
  dealer_code     TEXT             NULL,
  account_type_id INTEGER          NULL,
  account_title   TEXT             NULL,
  dealer_type     TEXT             NULL,
  latitude        DOUBLE PRECISION NULL,
  longitude       DOUBLE PRECISION NULL,
  location        TEXT             NULL,
  area            TEXT             NULL,
  city            TEXT             NULL,
  pin_no          TEXT             NULL,
  state_id        INTEGER          NULL,
  region          INTEGER          NULL,
  other_brand     TEXT             NULL,
  steel_req       TEXT             NULL,
  d_status        INTEGER          NULL,
  project_id      TEXT             NULL,
  project_count   INTEGER          NULL,
  found           BOOLEAN          NOT NULL DEFAULT TRUE,
  refreshed_at    TIMESTAMPTZ      NOT NULL DEFAULT now(),
  PRIMARY KEY (dealer_id)
);
CREATE INDEX IF NOT EXISTS crm_dealers_idx_state ON crm_dealers (state_id);

CREATE TABLE IF NOT EXISTS crm_users (
  emp_id       TEXT        NOT NULL,
  name         TEXT        NULL,
  found        BOOLEAN     NOT NULL DEFAULT TRUE,
  refreshed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (emp_id)
);

CREATE TABLE IF NOT EXISTS crm_projects (
  project_id       TEXT             NOT NULL,
  name             TEXT             NULL,
  area_sqft        DOUBLE PRECISION NULL,
  floors_estimated INTEGER          NULL,
  total_floor_raw  INTEGER          NULL,
  crm_steel_kg     DOUBLE PRECISION NULL,
  found            BOOLEAN          NOT NULL DEFAULT TRUE,
  refreshed_at     TIMESTAMPTZ      NOT NULL DEFAULT now(),
  PRIMARY KEY (project_id)
);


-- --------------------------------------------------------------------------
-- The visit location index: our own indexed copy of where every visit was
-- filed, so the location search is a lookup and not a scan of the CRM's whole
-- visit table. Filled by scripts/build_visit_index.py, kept current by the
-- API. See app/core/visit_index.py, which carries the same statements.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS visit_points (
  dh_id           BIGINT           NOT NULL,
  source_url      TEXT             NOT NULL DEFAULT '',
  visit_date      TEXT             NULL,
  entry_timestamp TEXT             NULL,
  latitude        DOUBLE PRECISION NOT NULL,
  longitude       DOUBLE PRECISION NOT NULL,
  dealer_id       TEXT             NOT NULL DEFAULT '',
  post_user       TEXT             NOT NULL DEFAULT '',
  location        TEXT             NULL,
  PRIMARY KEY (dh_id)
);
CREATE INDEX IF NOT EXISTS visit_points_idx_lat_lon ON visit_points (latitude, longitude);
CREATE INDEX IF NOT EXISTS visit_points_idx_dealer ON visit_points (dealer_id);
-- The visit behind a photograph link, which the CRM can only find by a full scan.
CREATE INDEX IF NOT EXISTS visit_points_idx_url ON visit_points (source_url);

CREATE TABLE IF NOT EXISTS visit_index_state (
  name            TEXT        NOT NULL,
  low_dh_id       BIGINT      NOT NULL,
  high_dh_id      BIGINT      NOT NULL,
  account_type_id INTEGER     NOT NULL DEFAULT 0,
  min_date        TEXT        NOT NULL DEFAULT '',
  row_count       BIGINT      NOT NULL DEFAULT 0,
  synced_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (name)
);

-- --------------------------------------------------------------------------
-- image_tamper_checks -- what the tamper check said about each photograph
--
-- One more question asked of a new photograph the front door has let through:
-- is this a camera pointed at the scene, or a photo of a screen, a screenshot,
-- an edited stamp, an AI picture. Four levels -- no, possible, clear -- and the
-- model's own sentence. Append-only: a re-check under a new prompt_version is a
-- new row and the newest is the one read.
--
-- flags is what reached the bar ON THE DAY (TAMPER_FLAG_LEVEL and the per-check
-- switches), kept beside the four levels so "what the model saw" and "what the
-- service acted on" are two columns. A flagged photograph reaches head office
-- as a `tamper` ground on image_reviews, added by gate 3's worker.
--
-- answered = 0 is a check that could not be made, which is not four no's.
--
-- Written by app/core/tamper_record.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS image_tamper_checks (
  check_id        CHAR(64)         NOT NULL,
  image_id        VARCHAR(128)     NOT NULL DEFAULT '',
  checked_at      TIMESTAMP        NULL,
  source_url      TEXT             NOT NULL DEFAULT '',
  model           TEXT             NOT NULL DEFAULT '',
  prompt_version  TEXT             NOT NULL DEFAULT '',
  recaptured      TEXT             NOT NULL DEFAULT '',
  screenshot      TEXT             NOT NULL DEFAULT '',
  stamp_edited    TEXT             NOT NULL DEFAULT '',
  ai_made         TEXT             NOT NULL DEFAULT '',
  evidence        TEXT             NOT NULL DEFAULT '',
  shape           TEXT             NOT NULL DEFAULT '',
  flags           TEXT             NOT NULL DEFAULT '',
  asked           SMALLINT         NULL,
  answered        SMALLINT         NULL,
  error           TEXT             NOT NULL DEFAULT '',
  prompt_tokens   BIGINT           NULL,
  output_tokens   BIGINT           NULL,
  thought_tokens  BIGINT           NULL,
  cost_usd        DOUBLE PRECISION NULL,
  PRIMARY KEY (check_id)
);
CREATE INDEX IF NOT EXISTS image_tamper_checks_idx_image_id ON image_tamper_checks (image_id, checked_at);
CREATE INDEX IF NOT EXISTS image_tamper_checks_idx_checked_at ON image_tamper_checks (checked_at);
CREATE INDEX IF NOT EXISTS image_tamper_checks_idx_flags ON image_tamper_checks (flags);
-- shape is the image tool whose size the picture has the shape of, read off the
-- file for nothing; asked is 0 on a row kept for the shape alone, the model
-- never having been asked (TAMPER_ASK_MODEL off, which is the default).
ALTER TABLE image_tamper_checks ADD COLUMN IF NOT EXISTS shape TEXT NOT NULL DEFAULT '';
ALTER TABLE image_tamper_checks ADD COLUMN IF NOT EXISTS asked SMALLINT NULL;

-- --------------------------------------------------------------------------
-- image_prints -- what the near-copy check keeps of every photograph
--
-- A 63-bit perceptual hash and a greyscale thumbnail (about 30 KB), written at
-- ingest, so an upload can be lined up against a photograph filed before it
-- without downloading that photograph again. A recoloured, straightened,
-- cropped, screenshotted or turned copy has new bytes -- `image_id` misses it --
-- and the same exposure, which the thumbnails show. See app/core/near_copy.py.
--
-- No index beyond the key. The hash search is a Hamming ball -- bit_count of an
-- XOR -- and a B-tree cannot serve one; a scan of tens of thousands of BIGINTs
-- is milliseconds.
--
-- Written by app/core/print_record.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS image_prints (
  image_id    VARCHAR(128)    NOT NULL,
  source_url  VARCHAR(2048)   NOT NULL DEFAULT '',
  phash       BIGINT          NOT NULL,
  width       INTEGER         NOT NULL,
  height      INTEGER         NOT NULL,
  thumb       BYTEA           NOT NULL,
  created_at  TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP,
  -- The hashes of the photograph's centre, edges and corners, so a cropped copy
  -- matches the part it was cut to. See near_copy.crop_hashes.
  crop_hashes BIGINT[]        NULL,
  PRIMARY KEY (image_id)
);
ALTER TABLE image_prints ADD COLUMN IF NOT EXISTS crop_hashes BIGINT[] NULL;

-- --------------------------------------------------------------------------
-- verdict_rule_versions -- the published verdict rule sets, one row a version
--
-- What decides a verdict is a rule set: named facts about an upload, and rules
-- that are lists of conditions over them (app/core/verdict_rules.py). Each
-- publish from the console is a row here, exactly one row is active, and a
-- rollback is making an earlier row active again -- stage_prompt_versions over
-- again. With no rows the starting rule set in code is in force.
--
-- body is the whole rule set as JSON. version is the caller's own counter and
-- not a SERIAL, because it is shown to a person and written on every verdict.
--
-- Written by app/core/verdict_rule_store.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS verdict_rule_versions (
  version       INTEGER       NOT NULL,
  body          TEXT          NOT NULL DEFAULT '',
  author        VARCHAR(64)   NOT NULL DEFAULT '',
  note          VARCHAR(500)  NOT NULL DEFAULT '',
  active        SMALLINT      NULL,
  published_at  TIMESTAMP     NULL,
  PRIMARY KEY (version)
);
CREATE INDEX IF NOT EXISTS verdict_rule_versions_idx_active ON verdict_rule_versions (active);

-- --------------------------------------------------------------------------
-- image_verdicts -- every verdict, with its facts and the rules that fired
--
-- image_comparisons holds a verdict as a row per PAIR. This holds it once per
-- UPLOAD, append-only, with the two things no pair row has room for: facts, the
-- whole input the rules were read against, and rules, every rule that fired
-- with its reason. Because the facts are the rule engine's entire input, a
-- changed rule set can be replayed over these rows before it is made live, at
-- no cost.
--
-- verdict is blank when no verdict could be given. top_rule is the first rule
-- that flagged. decided_by is identity, judge or rules. rule_version is NULL
-- for the starting rules in code.
--
-- Written by app/core/verdict_record.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS image_verdicts (
  verdict_id    CHAR(64)         NOT NULL,
  image_id      VARCHAR(128)     NOT NULL DEFAULT '',
  source_url    TEXT             NOT NULL DEFAULT '',
  dealer_id     TEXT             NOT NULL DEFAULT '',
  post_user     TEXT             NOT NULL DEFAULT '',
  visit_date    TEXT             NOT NULL DEFAULT '',
  judged_at     TIMESTAMP        NULL,
  rule_version  INTEGER          NULL,
  verdict       TEXT             NOT NULL DEFAULT '',
  top_rule      TEXT             NOT NULL DEFAULT '',
  rules         TEXT             NOT NULL DEFAULT '[]',
  facts         TEXT             NOT NULL DEFAULT '{}',
  decided_by    TEXT             NOT NULL DEFAULT '',
  cost_usd      DOUBLE PRECISION NULL,
  PRIMARY KEY (verdict_id)
);
CREATE INDEX IF NOT EXISTS image_verdicts_idx_image_id ON image_verdicts (image_id, judged_at);
CREATE INDEX IF NOT EXISTS image_verdicts_idx_judged_at ON image_verdicts (judged_at);
CREATE INDEX IF NOT EXISTS image_verdicts_idx_top_rule ON image_verdicts (top_rule);

-- --------------------------------------------------------------------------
-- pipeline_jobs -- the work list of the three step queues (intake, verdict,
-- stage). One row per visit per step, in arrival order (job_id). `subject` is
-- the visit: 'dh:<dh_id>', or 'url:<source_url>' when there is no dh_id. One
-- pending (waiting or running) job per (step, subject).
--
-- Written by app/core/job_store.py, whose CREATE_TABLE_SQL this copies.
--
-- `outcome` was added after the table shipped. JobStore._ensure_columns adds it
-- to an older table on first access; by hand, on a database created from an
-- earlier copy of this file (a metadata-only change on PostgreSQL 11+, existing
-- rows read ''):
--
--   ALTER TABLE pipeline_jobs ADD COLUMN IF NOT EXISTS outcome TEXT NOT NULL DEFAULT '';
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS pipeline_jobs (
  job_id       BIGSERIAL        NOT NULL,
  step         TEXT             NOT NULL,
  subject      TEXT             NOT NULL,
  image_id     VARCHAR(128)     NOT NULL DEFAULT '',
  dh_id        BIGINT           NULL,
  source_url   TEXT             NOT NULL DEFAULT '',
  dealer_id    TEXT             NOT NULL DEFAULT '',
  post_user    TEXT             NOT NULL DEFAULT '',
  meta         TEXT             NOT NULL DEFAULT '{}',
  state        TEXT             NOT NULL DEFAULT 'waiting',
  attempts     SMALLINT         NOT NULL DEFAULT 0,
  not_before   TIMESTAMP        NULL,
  queued_at    TIMESTAMP        NULL,
  started_at   TIMESTAMP        NULL,
  finished_at  TIMESTAMP        NULL,
  last_error   TEXT             NOT NULL DEFAULT '',
  cost_usd     DOUBLE PRECISION NOT NULL DEFAULT 0,
  outcome      TEXT             NOT NULL DEFAULT '',
  PRIMARY KEY (job_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS pipeline_jobs_pending ON pipeline_jobs (step, subject) WHERE state IN ('waiting','running');
CREATE INDEX IF NOT EXISTS pipeline_jobs_claim ON pipeline_jobs (step, state, job_id);

-- --------------------------------------------------------------------------
-- pipeline_feed -- the feeder's place in each source (crm, decoy): the newest
-- dh_id it has dealt with. Lets it resume across a restart without skipping a
-- visit or adding one twice.
--
-- Written by app/core/feeder.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS pipeline_feed (
  source      TEXT      NOT NULL,
  position    BIGINT    NULL,
  updated_at  TIMESTAMP NULL,
  PRIMARY KEY (source)
);

-- --------------------------------------------------------------------------
-- queue_lease -- which API process works the step queues: the newest start,
-- renewed while it works, taken over when a holder goes quiet for a minute.
-- Stops the old task in a rolling deploy claiming beside the new one.
--
-- Written by app/core/queue_lease.py, whose CREATE_TABLE_SQL this copies.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS queue_lease (
  name        TEXT        NOT NULL,
  holder      TEXT        NOT NULL,
  started_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  renewed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (name)
);
