-- 0001 baseline: the record schema as the code before numbered migrations built it.
--
-- Applied once, by app/core/migrations.py, at API start and under an advisory
-- lock; tests/conftest.py applies it to the suite's test schema the same way.
-- Before this file, each store created its own table on first use
-- (`ensure_table`), added the columns an older table lacked (`_ensure_columns`)
-- and moved two keys to (image_id, subject) (`ensure_subject_key`). Every one of
-- those statements is here, in this order:
--
--   1. every table, CREATE TABLE IF NOT EXISTS;
--   2. every column an older table may lack, added only where it is missing;
--   3. the two (image_id, subject) key moves, only where the key is one column;
--   4. every index, created only where it is missing;
--   5. the pgvector column and its HNSW index, only where the extension is
--      installed (this file never runs CREATE EXTENSION).
--
-- **A no-op on a schema at today's shape.** Nothing is dropped, retyped or
-- re-keyed when it is already right, and no table that is already there is
-- locked: CREATE TABLE IF NOT EXISTS skips an existing table without a lock,
-- but ALTER TABLE ... IF NOT EXISTS and CREATE INDEX IF NOT EXISTS lock the table
-- (ACCESS EXCLUSIVE, SHARE) before finding there is nothing to do -- so the
-- catalogue is asked first and only what is missing is run.
-- tests/test_migrations.py holds this file to the schema the old code built
-- (tests/fixtures/schema_before_migrations.json) and applies it to a schema built
-- the old way, expecting no change.
--
-- Never edit this file once it is applied anywhere: its checksum is recorded, and
-- a changed applied step refuses start-up. A change is a new 0002_<name>.sql.

-- 0. The two key-move locks, before anything else ------------------------------
--
-- A task still on the old code takes one of these and then alters the table. This
-- step used to alter first and take them near the end, so on an older-shaped schema
-- the two could wait on each other. Taking both first, as the old code would, means
-- the older task finishes its re-key (or this one does) before the other starts.
-- Transaction-scoped: held until this step commits.
SELECT pg_advisory_xact_lock(hashtext('submission-scope:image_reviews'));
SELECT pg_advisory_xact_lock(hashtext('submission-scope:floor_readings'));

-- 1. Tables -------------------------------------------------------------------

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
  floor_stages TEXT NOT NULL DEFAULT '',
  footprint_band TEXT NOT NULL DEFAULT '',
  storeys_planned BIGINT NULL,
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

CREATE TABLE IF NOT EXISTS image_vectors (
  namespace       VARCHAR(64)     NOT NULL DEFAULT '',
  doc_id          VARCHAR(128)    NOT NULL,
  dimension       BIGINT          NOT NULL DEFAULT 0,
  embedding       BYTEA           NOT NULL,
  metadata_json   TEXT            NULL,
  updated_at      TIMESTAMP       NULL,
  PRIMARY KEY (namespace, doc_id)
);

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
  dealer_compared TEXT NOT NULL DEFAULT '',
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

CREATE TABLE IF NOT EXISTS image_approvals (
  comparison_id  CHAR(64)      NOT NULL,
  approved       SMALLINT      NULL,
  reviewer       VARCHAR(64)   NOT NULL DEFAULT '',
  decided_at     TIMESTAMP     NULL,
  PRIMARY KEY (comparison_id)
);

CREATE TABLE IF NOT EXISTS auto_watcher_runs (
  dh_id BIGINT NOT NULL,
  source_url VARCHAR(2048) NOT NULL DEFAULT '',
  dealer_id VARCHAR(64) NOT NULL DEFAULT '',
  post_user VARCHAR(64) NOT NULL DEFAULT '',
  visit_date VARCHAR(32) NOT NULL DEFAULT '',
  entry_timestamp VARCHAR(32) NOT NULL DEFAULT '',
  latitude DECIMAL(12,8) NULL,
  longitude DECIMAL(12,8) NULL,
  location TEXT NOT NULL DEFAULT '',
  detected_at TIMESTAMP NULL,
  processed_at TIMESTAMP NULL,
  status VARCHAR(32) NOT NULL DEFAULT '',
  radius_m DECIMAL(14,3) NULL,
  in_radius BIGINT NULL,
  already_indexed BIGINT NULL,
  embedded BIGINT NULL,
  embed_reused BIGINT NULL,
  embed_failed BIGINT NULL,
  embed_skipped BIGINT NULL,
  embed_wrong_kind BIGINT NULL,
  candidates BIGINT NULL,
  compared BIGINT NULL,
  judged BIGINT NULL,
  flagged BIGINT NULL,
  comparison_ids TEXT NOT NULL DEFAULT '',
  worst_verdict VARCHAR(32) NOT NULL DEFAULT '',
  worst_fraud VARCHAR(32) NOT NULL DEFAULT '',
  top_similarity DECIMAL(9,6) NULL,
  stage VARCHAR(255) NOT NULL DEFAULT '',
  cost_usd DECIMAL(16,8) NOT NULL DEFAULT 0,
  elapsed_ms DECIMAL(14,3) NULL,
  message TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (dh_id)
);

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

CREATE TABLE IF NOT EXISTS decoy_uploads (
  dh_id BIGINT NOT NULL,
  source_url VARCHAR(2048) NOT NULL DEFAULT '',
  dealer_id VARCHAR(64) NOT NULL DEFAULT '',
  post_user VARCHAR(64) NOT NULL DEFAULT '',
  visit_date VARCHAR(32) NOT NULL DEFAULT '',
  entry_timestamp VARCHAR(32) NOT NULL DEFAULT '',
  latitude DECIMAL(12,8) NULL,
  longitude DECIMAL(12,8) NULL,
  location TEXT NOT NULL DEFAULT '',
  filed_at TIMESTAMP NULL,
  filled_from VARCHAR(64) NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  force BOOLEAN NOT NULL DEFAULT FALSE,
  photo BYTEA NULL,
  photo_mime VARCHAR(64) NOT NULL DEFAULT '',
  PRIMARY KEY (dh_id)
);

CREATE TABLE IF NOT EXISTS decoy_ihbs (
  id          SERIAL            NOT NULL,
  dealer_id   VARCHAR(64)       NOT NULL,
  name        VARCHAR(120)      NOT NULL DEFAULT '',
  latitude    DOUBLE PRECISION  NOT NULL,
  longitude   DOUBLE PRECISION  NOT NULL,
  location    TEXT              NOT NULL DEFAULT '',
  created_at  TIMESTAMP         NULL,
  PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS decoy_employees (
  id          SERIAL        NOT NULL,
  post_user   VARCHAR(64)   NOT NULL,
  name        VARCHAR(120)  NOT NULL DEFAULT '',
  created_at  TIMESTAMP     NULL,
  PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS decoy_crm_uploads (
  id          SERIAL            NOT NULL,
  crm_dh_id   BIGINT            NULL,
  dealer_id   VARCHAR(64)       NOT NULL,
  post_user   VARCHAR(64)       NOT NULL,
  visit_date  VARCHAR(10)       NOT NULL,
  latitude    DOUBLE PRECISION  NOT NULL,
  longitude   DOUBLE PRECISION  NOT NULL,
  location    TEXT              NOT NULL DEFAULT '',
  note        TEXT              NOT NULL DEFAULT '',
  photo       BYTEA             NOT NULL,
  photo_mime  VARCHAR(64)       NOT NULL DEFAULT 'image/jpeg',
  photo_url   TEXT              NOT NULL DEFAULT '',
  filed_at    TIMESTAMP         NULL,
  PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS image_reviews (
  image_id       VARCHAR(128)   NOT NULL,
  subject        TEXT           NOT NULL DEFAULT '',
  source_url     TEXT           NOT NULL DEFAULT '',
  dealer_id      TEXT           NOT NULL DEFAULT '',
  dh_id          BIGINT         NULL,
  visit_date     TEXT           NOT NULL DEFAULT '',
  reason         TEXT           NOT NULL DEFAULT '',
  comparison_id  CHAR(64)       NOT NULL DEFAULT '',
  intake_id      CHAR(64)       NOT NULL DEFAULT '',
  opened_at      TIMESTAMP      NULL,
  decision       SMALLINT       NULL,
  reviewer       VARCHAR(64)    NOT NULL DEFAULT '',
  note           VARCHAR(1024)  NOT NULL DEFAULT '',
  decided_at     TIMESTAMP      NULL,
  PRIMARY KEY (image_id, subject)
);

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

CREATE TABLE IF NOT EXISTS submission_verdicts (
  image_id VARCHAR(128) NOT NULL,
  subject TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL,
  fraud TEXT NOT NULL DEFAULT '',
  verdict TEXT NOT NULL DEFAULT '',
  source_url TEXT NOT NULL DEFAULT '',
  dealer_id TEXT NOT NULL DEFAULT '',
  dh_id BIGINT NULL,
  visit_date TEXT NOT NULL DEFAULT '',
  comparison_id CHAR(64) NOT NULL DEFAULT '',
  judged_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (image_id, subject)
);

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

CREATE TABLE IF NOT EXISTS verdict_rule_versions (
  version       INTEGER       NOT NULL,
  body          TEXT          NOT NULL DEFAULT '',
  author        VARCHAR(64)   NOT NULL DEFAULT '',
  note          VARCHAR(500)  NOT NULL DEFAULT '',
  active        SMALLINT      NULL,
  published_at  TIMESTAMP     NULL,
  PRIMARY KEY (version)
);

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

CREATE TABLE IF NOT EXISTS stage_draft_definitions (
  draft_id    INTEGER       NOT NULL,
  stage_id    INTEGER       NOT NULL,
  definition  TEXT          NOT NULL DEFAULT '',
  PRIMARY KEY (draft_id, stage_id)
);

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

CREATE TABLE IF NOT EXISTS image_prints (
  image_id    VARCHAR(128)    NOT NULL,
  source_url  VARCHAR(2048)   NOT NULL DEFAULT '',
  phash       BIGINT          NOT NULL,
  width       INTEGER         NOT NULL,
  height      INTEGER         NOT NULL,
  thumb       BYTEA           NOT NULL,
  created_at  TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP,
  crop_hashes BIGINT[]        NULL,
  PRIMARY KEY (image_id)
);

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

CREATE TABLE IF NOT EXISTS image_workflow (
  image_id VARCHAR(128) NOT NULL,
  subject TEXT NOT NULL DEFAULT '',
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
  stages_present TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (image_id)
);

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

CREATE TABLE IF NOT EXISTS pipeline_feed (
  source          TEXT      NOT NULL,
  position        BIGINT    NULL,
  updated_at      TIMESTAMP NULL,
  lookback_floor  BIGINT    NULL,
  PRIMARY KEY (source)
);

CREATE TABLE IF NOT EXISTS pipeline_feed_switch (
  name        TEXT      NOT NULL,
  enabled     BOOLEAN   NOT NULL DEFAULT FALSE,
  changed_by  TEXT      NOT NULL DEFAULT '',
  changed_at  TIMESTAMP NULL,
  PRIMARY KEY (name)
);

CREATE TABLE IF NOT EXISTS queue_lease (
  name        TEXT        NOT NULL,
  holder      TEXT        NOT NULL,
  started_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  renewed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (name)
);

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

CREATE TABLE IF NOT EXISTS floor_readings (
  image_id VARCHAR(128) NOT NULL,
  subject TEXT NOT NULL DEFAULT '',
  read_at TIMESTAMP NULL,
  source_url VARCHAR(2048) NOT NULL DEFAULT '',
  comparison_id CHAR(64) NOT NULL DEFAULT '',
  passed_gate TEXT NOT NULL DEFAULT '',
  approved SMALLINT NULL,
  approved_by VARCHAR(64) NOT NULL DEFAULT '',
  dealer_id VARCHAR(64) NOT NULL DEFAULT '',
  visit_date DATE NULL,
  project_id BIGINT NULL,
  floors_estimated SMALLINT NULL,
  floor_estimate_raw SMALLINT NULL,
  floor_estimate_alt SMALLINT NULL,
  project_count SMALLINT NULL,
  crm_current_stage SMALLINT NULL,
  floors_observed SMALLINT NULL,
  headline_floor SMALLINT NULL,
  headline_stage TEXT NOT NULL DEFAULT '',
  headline_basis TEXT NOT NULL DEFAULT '',
  beyond_estimate SMALLINT NULL,
  floor_stages TEXT NOT NULL DEFAULT '',
  whole_building_stage TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (image_id, subject)
);

CREATE TABLE IF NOT EXISTS project_floors (
  dealer_id VARCHAR(64) NOT NULL,
  read_at TIMESTAMP NULL,
  project_id BIGINT NULL,
  project_date DATE NULL,
  total_floor_raw SMALLINT NULL,
  floors_estimated SMALLINT NULL,
  noof_floor SMALLINT NULL,
  pro_current_status SMALLINT NULL,
  project_count SMALLINT NULL,
  account_type_id SMALLINT NULL,
  message TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (dealer_id)
);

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

-- 2. Columns an older table may lack -------------------------------------------
--
-- What `_ensure_columns`, `ensure_subject_key` and the module ALTERs added. On a
-- table created above every one is already there; the ALTER runs only for a
-- column the catalogue does not list, so an existing table is not locked.

-- `query_url_sha256` came with a backfill: an older table's rows get their key.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass('image_matches')
                 AND attname = 'query_url_sha256' AND NOT attisdropped) THEN
    EXECUTE 'ALTER TABLE image_matches ADD COLUMN IF NOT EXISTS query_url_sha256 CHAR(64) NOT NULL DEFAULT ''''';
    EXECUTE 'UPDATE image_matches SET query_url_sha256 = encode(sha256(convert_to(query_url, ''UTF8'')), ''hex'') '
            'WHERE query_url <> '''' AND query_url_sha256 = ''''';
  END IF;
END $$;

DO $$
DECLARE
  added RECORD;
BEGIN
  FOR added IN SELECT * FROM (VALUES
    ('image_reviews', 'subject', 'TEXT NOT NULL DEFAULT '''''),
    ('image_reviews', 'source_url', 'TEXT NOT NULL DEFAULT '''''),
    ('image_reviews', 'dealer_id', 'TEXT NOT NULL DEFAULT '''''),
    ('image_reviews', 'dh_id', 'BIGINT NULL'),
    ('image_reviews', 'visit_date', 'TEXT NOT NULL DEFAULT '''''),
    ('stage_prompt_versions', 'ladder', 'TEXT NULL'),
    ('image_prints', 'crop_hashes', 'BIGINT[] NULL'),
    ('image_tamper_checks', 'shape', 'TEXT NOT NULL DEFAULT '''''),
    ('image_tamper_checks', 'asked', 'SMALLINT NULL'),
    ('floor_readings', 'subject', 'TEXT NOT NULL DEFAULT '''''),
    ('construction_stages', 'definition', 'TEXT NOT NULL DEFAULT '''''),
    ('construction_stages', 'kind', 'VARCHAR(16) NOT NULL DEFAULT ''ladder'''),
    ('construction_stages', 'position', 'SMALLINT NULL'),
    ('construction_stages', 'deleted', 'SMALLINT NOT NULL DEFAULT 0'),
    ('image_comparisons', 'comparison_id', 'CHAR(64) NOT NULL'),
    ('image_comparisons', 'compared_at', 'TIMESTAMP NULL'),
    ('image_comparisons', 'first_saved_at', 'TIMESTAMP NULL'),
    ('image_comparisons', 'dealer_id', 'VARCHAR(64) NOT NULL DEFAULT '''''),
    ('image_comparisons', 'left_url', 'VARCHAR(2048) NOT NULL DEFAULT '''''),
    ('image_comparisons', 'right_url', 'VARCHAR(2048) NOT NULL DEFAULT '''''),
    ('image_comparisons', 'left_url_sha256', 'CHAR(64) NOT NULL DEFAULT '''''),
    ('image_comparisons', 'right_url_sha256', 'CHAR(64) NOT NULL DEFAULT '''''),
    ('image_comparisons', 'left_image_id', 'VARCHAR(128) NOT NULL DEFAULT '''''),
    ('image_comparisons', 'right_image_id', 'VARCHAR(128) NOT NULL DEFAULT '''''),
    ('image_comparisons', 'similarity', 'DECIMAL(9,6) NULL'),
    ('image_comparisons', 'verdict', 'VARCHAR(32) NOT NULL DEFAULT '''''),
    ('image_comparisons', 'bar', 'DECIMAL(9,6) NULL'),
    ('image_comparisons', 'decided_by', 'VARCHAR(16) NOT NULL DEFAULT '''''),
    ('image_comparisons', 'band', 'VARCHAR(32) NOT NULL DEFAULT '''''),
    ('image_comparisons', 'band_bar', 'DECIMAL(9,6) NULL'),
    ('image_comparisons', 'same_threshold', 'DECIMAL(9,6) NULL'),
    ('image_comparisons', 'place_threshold', 'DECIMAL(9,6) NULL'),
    ('image_comparisons', 'close_threshold', 'DECIMAL(9,6) NULL'),
    ('image_comparisons', 'left_visit_date', 'VARCHAR(32) NOT NULL DEFAULT '''''),
    ('image_comparisons', 'right_visit_date', 'VARCHAR(32) NOT NULL DEFAULT '''''),
    ('image_comparisons', 'left_post_user', 'VARCHAR(64) NOT NULL DEFAULT '''''),
    ('image_comparisons', 'right_post_user', 'VARCHAR(64) NOT NULL DEFAULT '''''),
    ('image_comparisons', 'left_dealer_id', 'VARCHAR(64) NOT NULL DEFAULT '''''),
    ('image_comparisons', 'right_dealer_id', 'VARCHAR(64) NOT NULL DEFAULT '''''),
    ('image_comparisons', 'distance_m', 'DECIMAL(12,3) NULL'),
    ('image_comparisons', 'days_apart', 'BIGINT NULL'),
    ('image_comparisons', 'elapsed_ms', 'DECIMAL(12,3) NULL'),
    ('image_comparisons', 'cost_usd', 'DECIMAL(16,8) NOT NULL DEFAULT 0'),
    ('image_comparisons', 'method', 'VARCHAR(128) NOT NULL DEFAULT '''''),
    ('image_comparisons', 'message', 'VARCHAR(1024) NOT NULL DEFAULT '''''),
    ('image_comparisons', 'judged', 'SMALLINT NULL'),
    ('image_comparisons', 'judge_unavailable', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'judge_model', 'VARCHAR(128) NOT NULL DEFAULT '''''),
    ('image_comparisons', 'judge_cost_usd', 'DECIMAL(16,8) NULL'),
    ('image_comparisons', 'judge_elapsed_ms', 'DECIMAL(12,3) NULL'),
    ('image_comparisons', 'judge_tokens', 'BIGINT NULL'),
    ('image_comparisons', 'judge_truncated', 'SMALLINT NULL'),
    ('image_comparisons', 'judge_gaps', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'judge_images_sent', 'BIGINT NULL'),
    ('image_comparisons', 'judge_neighbours', 'BIGINT NULL'),
    ('image_comparisons', 'same_site', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'scene_agreement', 'DECIMAL(16,8) NULL'),
    ('image_comparisons', 'scene_differences', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'dealer_match', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'dealer_match_note', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'dealer_photos', 'BIGINT NULL'),
    ('image_comparisons', 'dealer_similarity', 'DECIMAL(16,8) NULL'),
    ('image_comparisons', 'dealer_scene_agreement', 'DECIMAL(16,8) NULL'),
    ('image_comparisons', 'dealer_compared', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'area_agreement', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'area_note', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'pair', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'pair_reason', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'progress', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'progress_note', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'structural_observations', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'safety_compliance', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'safety_observations', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'site_activity', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'workers_visible', 'BIGINT NULL'),
    ('image_comparisons', 'activity_note', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'fraud', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'fraud_confidence', 'DECIMAL(16,8) NULL'),
    ('image_comparisons', 'fraud_kind', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'fraud_reasons', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'summary', 'TEXT NOT NULL DEFAULT '''''),
    ('image_comparisons', 'reviewer', 'VARCHAR(64) NOT NULL DEFAULT '''''),
    ('image_comparisons', 'note', 'VARCHAR(1024) NOT NULL DEFAULT '''''),
    ('auto_watcher_runs', 'dh_id', 'BIGINT NOT NULL'),
    ('auto_watcher_runs', 'source_url', 'VARCHAR(2048) NOT NULL DEFAULT '''''),
    ('auto_watcher_runs', 'dealer_id', 'VARCHAR(64) NOT NULL DEFAULT '''''),
    ('auto_watcher_runs', 'post_user', 'VARCHAR(64) NOT NULL DEFAULT '''''),
    ('auto_watcher_runs', 'visit_date', 'VARCHAR(32) NOT NULL DEFAULT '''''),
    ('auto_watcher_runs', 'entry_timestamp', 'VARCHAR(32) NOT NULL DEFAULT '''''),
    ('auto_watcher_runs', 'latitude', 'DECIMAL(12,8) NULL'),
    ('auto_watcher_runs', 'longitude', 'DECIMAL(12,8) NULL'),
    ('auto_watcher_runs', 'location', 'TEXT NOT NULL DEFAULT '''''),
    ('auto_watcher_runs', 'detected_at', 'TIMESTAMP NULL'),
    ('auto_watcher_runs', 'processed_at', 'TIMESTAMP NULL'),
    ('auto_watcher_runs', 'status', 'VARCHAR(32) NOT NULL DEFAULT '''''),
    ('auto_watcher_runs', 'radius_m', 'DECIMAL(14,3) NULL'),
    ('auto_watcher_runs', 'in_radius', 'BIGINT NULL'),
    ('auto_watcher_runs', 'already_indexed', 'BIGINT NULL'),
    ('auto_watcher_runs', 'embedded', 'BIGINT NULL'),
    ('auto_watcher_runs', 'embed_reused', 'BIGINT NULL'),
    ('auto_watcher_runs', 'embed_failed', 'BIGINT NULL'),
    ('auto_watcher_runs', 'embed_skipped', 'BIGINT NULL'),
    ('auto_watcher_runs', 'embed_wrong_kind', 'BIGINT NULL'),
    ('auto_watcher_runs', 'candidates', 'BIGINT NULL'),
    ('auto_watcher_runs', 'compared', 'BIGINT NULL'),
    ('auto_watcher_runs', 'judged', 'BIGINT NULL'),
    ('auto_watcher_runs', 'flagged', 'BIGINT NULL'),
    ('auto_watcher_runs', 'comparison_ids', 'TEXT NOT NULL DEFAULT '''''),
    ('auto_watcher_runs', 'worst_verdict', 'VARCHAR(32) NOT NULL DEFAULT '''''),
    ('auto_watcher_runs', 'worst_fraud', 'VARCHAR(32) NOT NULL DEFAULT '''''),
    ('auto_watcher_runs', 'top_similarity', 'DECIMAL(9,6) NULL'),
    ('auto_watcher_runs', 'stage', 'VARCHAR(255) NOT NULL DEFAULT '''''),
    ('auto_watcher_runs', 'cost_usd', 'DECIMAL(16,8) NOT NULL DEFAULT 0'),
    ('auto_watcher_runs', 'elapsed_ms', 'DECIMAL(14,3) NULL'),
    ('auto_watcher_runs', 'message', 'TEXT NOT NULL DEFAULT '''''),
    ('auto_watcher_runs', 'error', 'TEXT NOT NULL DEFAULT '''''),
    ('decoy_uploads', 'force', 'BOOLEAN NOT NULL DEFAULT FALSE'),
    ('decoy_uploads', 'photo', 'BYTEA NULL'),
    ('decoy_uploads', 'photo_mime', 'VARCHAR(64) NOT NULL DEFAULT '''''),
    ('image_intake_challenges', 'released', 'SMALLINT NULL'),
    ('image_intake_challenges', 'released_at', 'TIMESTAMP NULL'),
    ('image_intake_photos', 'original_mime', 'VARCHAR(64) NOT NULL DEFAULT '''''),
    ('image_intake_photos', 'original_bytes', 'BIGINT NULL'),
    ('image_intake_photos', 'original', 'BYTEA NULL'),
    ('image_intake_photos', 'stored_at', 'TIMESTAMP NULL'),
    ('image_intake', 'visit_date', 'TEXT NOT NULL DEFAULT '''''),
    ('image_intake', 'work_framing', 'TEXT NOT NULL DEFAULT '''''),
    ('pipeline_jobs', 'outcome', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'image_id', 'VARCHAR(128) NOT NULL'),
    ('image_scenes', 'created_at', 'TIMESTAMP NULL'),
    ('image_scenes', 'people_count', 'BIGINT NULL'),
    ('image_scenes', 'scene', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'construction_state', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'summary', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'equipment', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'materials', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'activity_level', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'ppe_observed', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'primary_subject', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'secondary_subject', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'setting', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'locale', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'subject_confidence', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'construction_present', 'SMALLINT NULL'),
    ('image_scenes', 'construction_stage', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'storeys_visible', 'BIGINT NULL'),
    ('image_scenes', 'floor_stages', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'footprint_band', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'storeys_planned', 'BIGINT NULL'),
    ('image_scenes', 'structural_system', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'scaffolding_present', 'SMALLINT NULL'),
    ('image_scenes', 'formwork_present', 'SMALLINT NULL'),
    ('image_scenes', 'equipment_present', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'work_activity', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'materials_present', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'steel_visible', 'SMALLINT NULL'),
    ('image_scenes', 'steel_form', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'steel_quantity_band', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'cement_bags_visible', 'SMALLINT NULL'),
    ('image_scenes', 'cement_bag_band', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'bricks_visible', 'SMALLINT NULL'),
    ('image_scenes', 'sand_or_aggregate_visible', 'SMALLINT NULL'),
    ('image_scenes', 'text_present', 'SMALLINT NULL'),
    ('image_scenes', 'signboard_present', 'SMALLINT NULL'),
    ('image_scenes', 'signboard_text', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'shop_name_text', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'text_language', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'text_legibility', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'brands_visible', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'own_brand_visible', 'SMALLINT NULL'),
    ('image_scenes', 'competitor_brand_visible', 'SMALLINT NULL'),
    ('image_scenes', 'gst_number_visible', 'SMALLINT NULL'),
    ('image_scenes', 'phone_number_visible', 'SMALLINT NULL'),
    ('image_scenes', 'is_selfie', 'SMALLINT NULL'),
    ('image_scenes', 'faces_visible_count', 'BIGINT NULL'),
    ('image_scenes', 'people_activity', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'primary_person_gender', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'lighting_condition', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'time_of_day_estimate', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'sky_condition', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'weather_signs', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'ground_surface', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'vegetation_present', 'SMALLINT NULL'),
    ('image_scenes', 'shadows_visible', 'SMALLINT NULL'),
    ('image_scenes', 'image_orientation', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'image_quality', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'exposure', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'image_usable', 'SMALLINT NULL'),
    ('image_scenes', 'watermark_present', 'SMALLINT NULL'),
    ('image_scenes', 'watermark_text', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'timestamp_overlay_present', 'SMALLINT NULL'),
    ('image_scenes', 'timestamp_overlay_text', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'rephotograph_suspected', 'SMALLINT NULL'),
    ('image_scenes', 'mirrored_text_present', 'SMALLINT NULL'),
    ('image_scenes', 'description', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'scene_text', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'vision_model', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'stage_prompt_version', 'BIGINT NULL'),
    ('image_scenes', 'upright_turn', 'BIGINT NULL'),
    ('image_scenes', 'answer_temperature', 'DECIMAL(16,8) NULL'),
    ('image_scenes', 'scene_truncated', 'SMALLINT NULL'),
    ('image_scenes', 'vision_input_tokens', 'BIGINT NULL'),
    ('image_scenes', 'vision_output_tokens', 'BIGINT NULL'),
    ('image_scenes', 'vision_thought_tokens', 'BIGINT NULL'),
    ('image_scenes', 'image_embed_tokens', 'BIGINT NULL'),
    ('image_scenes', 'total_tokens', 'BIGINT NULL'),
    ('image_scenes', 'cost_usd', 'DECIMAL(16,8) NULL'),
    ('image_scenes', 'filename', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'mime_type', 'TEXT NOT NULL DEFAULT '''''),
    ('image_scenes', 'content_sha256', 'TEXT NOT NULL DEFAULT '''''),
    ('image_workflow', 'image_id', 'VARCHAR(128) NOT NULL'),
    ('image_workflow', 'subject', 'TEXT NOT NULL DEFAULT '''''),
    ('image_workflow', 'built_at', 'TIMESTAMP NULL'),
    ('image_workflow', 'source_url', 'VARCHAR(2048) NOT NULL DEFAULT '''''),
    ('image_workflow', 'dealer_id', 'VARCHAR(64) NOT NULL DEFAULT '''''),
    ('image_workflow', 'visit_date', 'DATE NULL'),
    ('image_workflow', 'dh_id', 'BIGINT NULL'),
    ('image_workflow', 'filed_at', 'TIMESTAMP NULL'),
    ('image_workflow', 'filled_from', 'TEXT NOT NULL DEFAULT '''''),
    ('image_workflow', 'forced', 'SMALLINT NULL'),
    ('image_workflow', 'intake_id', 'VARCHAR(64) NOT NULL DEFAULT '''''),
    ('image_workflow', 'intake_verdict', 'TEXT NOT NULL DEFAULT '''''),
    ('image_workflow', 'intake_reason', 'TEXT NOT NULL DEFAULT '''''),
    ('image_workflow', 'intake_checked_at', 'TIMESTAMP NULL'),
    ('image_workflow', 'comparison_id', 'CHAR(64) NOT NULL DEFAULT '''''),
    ('image_workflow', 'verdict', 'TEXT NOT NULL DEFAULT '''''),
    ('image_workflow', 'fraud', 'TEXT NOT NULL DEFAULT '''''),
    ('image_workflow', 'flagged', 'SMALLINT NULL'),
    ('image_workflow', 'judged', 'SMALLINT NULL'),
    ('image_workflow', 'similarity', 'DECIMAL(9,6) NULL'),
    ('image_workflow', 'headline_stage', 'TEXT NOT NULL DEFAULT '''''),
    ('image_workflow', 'headline_floor', 'SMALLINT NULL'),
    ('image_workflow', 'headline_basis', 'TEXT NOT NULL DEFAULT '''''),
    ('image_workflow', 'floors_estimated', 'SMALLINT NULL'),
    ('image_workflow', 'floors_observed', 'SMALLINT NULL'),
    ('image_workflow', 'reached', 'SMALLINT NULL'),
    ('image_workflow', 'stages_present', 'TEXT NOT NULL DEFAULT '''''),
    ('image_workflow', 'note', 'TEXT NOT NULL DEFAULT '''''),
    ('pipeline_feed', 'lookback_floor', 'BIGINT NULL')
  ) AS wanted(table_name, column_name, declaration)
  LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass(added.table_name)
                   AND attname = added.column_name AND NOT attisdropped) THEN
      EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS %I %s',
                     added.table_name, added.column_name, added.declaration);
    END IF;
  END LOOP;
END $$;

-- 3. The (image_id, subject) keys ---------------------------------------------
--
-- `ensure_subject_key`, as it was: a review or a floor reading keyed by the
-- photograph alone is re-keyed by photograph and filing subject, its rows kept
-- under the empty subject. Only when the key is one column: a table already
-- keyed by both is not touched. The advisory lock is the one the old code took,
-- so an older process doing the same at the same moment waits rather than races.

DO $$
DECLARE
  key RECORD;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtext('submission-scope:image_reviews'));
  SELECT conname, array_length(conkey, 1) AS width INTO key FROM pg_constraint
   WHERE conrelid = to_regclass('image_reviews') AND contype = 'p';
  IF FOUND AND key.width = 1 THEN
    EXECUTE format('ALTER TABLE image_reviews DROP CONSTRAINT %I', key.conname);
    EXECUTE 'ALTER TABLE image_reviews ADD PRIMARY KEY (image_id, subject)';
  END IF;
END $$;

DO $$
DECLARE
  key RECORD;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtext('submission-scope:floor_readings'));
  SELECT conname, array_length(conkey, 1) AS width INTO key FROM pg_constraint
   WHERE conrelid = to_regclass('floor_readings') AND contype = 'p';
  IF FOUND AND key.width = 1 THEN
    EXECUTE format('ALTER TABLE floor_readings DROP CONSTRAINT %I', key.conname);
    EXECUTE 'ALTER TABLE floor_readings ADD PRIMARY KEY (image_id, subject)';
  END IF;
END $$;

-- 4. Indexes ------------------------------------------------------------------
--
-- Each created only when no relation of its name exists: CREATE INDEX takes a
-- SHARE lock on the table, which waits for and then blocks every writer, even
-- when IF NOT EXISTS finds the index already there.

DO $$ BEGIN IF to_regclass('image_urls_idx_image_id') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_urls_idx_image_id ON image_urls (image_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_urls_idx_status') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_urls_idx_status ON image_urls (status);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_urls_idx_ingested_at') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_urls_idx_ingested_at ON image_urls (ingested_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_matches_idx_match_id') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_matches_idx_match_id ON image_matches (match_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_matches_idx_candidate') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_matches_idx_candidate ON image_matches (candidate_image_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_matches_idx_query_image') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_matches_idx_query_image ON image_matches (query_image_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_matches_idx_query_url') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_matches_idx_query_url ON image_matches (query_url_sha256);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_matches_idx_checked_at') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_matches_idx_checked_at ON image_matches (checked_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_matches_idx_verdict') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_matches_idx_verdict ON image_matches (verdict);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_scenes_idx_created_at') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_scenes_idx_created_at ON image_scenes (created_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_scenes_idx_scene') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_scenes_idx_scene ON image_scenes (scene);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_intake_idx_image_id') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_intake_idx_image_id ON image_intake (image_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_intake_idx_checked_at') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_intake_idx_checked_at ON image_intake (checked_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_intake_idx_verdict') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_intake_idx_verdict ON image_intake (verdict);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_intake_idx_primary_reason') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_intake_idx_primary_reason ON image_intake (primary_reason);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_intake_idx_dh_id') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_intake_idx_dh_id ON image_intake (dh_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_intake_idx_dealer_id') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_intake_idx_dealer_id ON image_intake (dealer_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_intake_idx_post_user') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_intake_idx_post_user ON image_intake (post_user);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_vectors_idx_doc_id') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_vectors_idx_doc_id ON image_vectors (doc_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_vectors_idx_updated_at') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_vectors_idx_updated_at ON image_vectors (updated_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_comparisons_idx_compared_at') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_comparisons_idx_compared_at ON image_comparisons (compared_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_comparisons_idx_verdict') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_comparisons_idx_verdict ON image_comparisons (verdict);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_comparisons_idx_dealer_id') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_comparisons_idx_dealer_id ON image_comparisons (dealer_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_comparisons_idx_fraud') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_comparisons_idx_fraud ON image_comparisons (fraud);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_comparisons_idx_left_image_id') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_comparisons_idx_left_image_id ON image_comparisons (left_image_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_comparisons_idx_left_url') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_comparisons_idx_left_url ON image_comparisons (left_url);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_comparisons_idx_left_post_user') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_comparisons_idx_left_post_user ON image_comparisons (left_post_user);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_comparisons_idx_left_dealer_id') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_comparisons_idx_left_dealer_id ON image_comparisons (left_dealer_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_approvals_idx_approved') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_approvals_idx_approved ON image_approvals (approved);
END IF; END $$;

DO $$ BEGIN IF to_regclass('auto_watcher_runs_idx_detected_at') IS NULL THEN
  CREATE INDEX IF NOT EXISTS auto_watcher_runs_idx_detected_at ON auto_watcher_runs (detected_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('auto_watcher_runs_idx_dealer_id') IS NULL THEN
  CREATE INDEX IF NOT EXISTS auto_watcher_runs_idx_dealer_id ON auto_watcher_runs (dealer_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('auto_watcher_runs_idx_worst_fraud') IS NULL THEN
  CREATE INDEX IF NOT EXISTS auto_watcher_runs_idx_worst_fraud ON auto_watcher_runs (worst_fraud);
END IF; END $$;

DO $$ BEGIN IF to_regclass('auto_watcher_runs_idx_status') IS NULL THEN
  CREATE INDEX IF NOT EXISTS auto_watcher_runs_idx_status ON auto_watcher_runs (status);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_intake_challenges_idx_challenged') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_intake_challenges_idx_challenged ON image_intake_challenges (challenged);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_intake_challenges_idx_released') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_intake_challenges_idx_released ON image_intake_challenges (released);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_intake_photos_idx_image_id') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_intake_photos_idx_image_id ON image_intake_photos (image_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_ingest_queue_idx_state') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_ingest_queue_idx_state ON image_ingest_queue (state, queued_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_ingest_queue_idx_queued_at') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_ingest_queue_idx_queued_at ON image_ingest_queue (queued_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_ingest_queue_idx_intake') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_ingest_queue_idx_intake ON image_ingest_queue (intake_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('decoy_uploads_idx_filed_at') IS NULL THEN
  CREATE INDEX IF NOT EXISTS decoy_uploads_idx_filed_at ON decoy_uploads (filed_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_reviews_idx_decision') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_reviews_idx_decision ON image_reviews (decision, opened_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_reviews_idx_opened_at') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_reviews_idx_opened_at ON image_reviews (opened_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_reviews_idx_comparison') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_reviews_idx_comparison ON image_reviews (comparison_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_pipeline_idx_state') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_pipeline_idx_state ON image_pipeline (state, entered_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_pipeline_idx_dealer') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_pipeline_idx_dealer ON image_pipeline (dealer_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_pipeline_idx_entered_at') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_pipeline_idx_entered_at ON image_pipeline (entered_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('submission_verdicts_idx_state') IS NULL THEN
  CREATE INDEX IF NOT EXISTS submission_verdicts_idx_state ON submission_verdicts (state, judged_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_verdicts_idx_image_id') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_verdicts_idx_image_id ON image_verdicts (image_id, judged_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_verdicts_idx_judged_at') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_verdicts_idx_judged_at ON image_verdicts (judged_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_verdicts_idx_top_rule') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_verdicts_idx_top_rule ON image_verdicts (top_rule);
END IF; END $$;

DO $$ BEGIN IF to_regclass('verdict_rule_versions_idx_active') IS NULL THEN
  CREATE INDEX IF NOT EXISTS verdict_rule_versions_idx_active ON verdict_rule_versions (active);
END IF; END $$;

DO $$ BEGIN IF to_regclass('stage_prompt_versions_idx_active') IS NULL THEN
  CREATE INDEX IF NOT EXISTS stage_prompt_versions_idx_active ON stage_prompt_versions (active);
END IF; END $$;

DO $$ BEGIN IF to_regclass('stage_prompt_drafts_idx_updated') IS NULL THEN
  CREATE INDEX IF NOT EXISTS stage_prompt_drafts_idx_updated ON stage_prompt_drafts (updated_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('stage_draft_definitions_idx_stage') IS NULL THEN
  CREATE INDEX IF NOT EXISTS stage_draft_definitions_idx_stage ON stage_draft_definitions (stage_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_projects_idx_image') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_projects_idx_image ON image_projects (image_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_projects_idx_project') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_projects_idx_project ON image_projects (project_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_projects_idx_dealer') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_projects_idx_dealer ON image_projects (dealer_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_projects_idx_basis') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_projects_idx_basis ON image_projects (basis);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_tamper_checks_idx_image_id') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_tamper_checks_idx_image_id ON image_tamper_checks (image_id, checked_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_tamper_checks_idx_checked_at') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_tamper_checks_idx_checked_at ON image_tamper_checks (checked_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_tamper_checks_idx_flags') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_tamper_checks_idx_flags ON image_tamper_checks (flags);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_workflow_idx_built_at') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_workflow_idx_built_at ON image_workflow (built_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_workflow_idx_dealer_id') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_workflow_idx_dealer_id ON image_workflow (dealer_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_workflow_idx_reached') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_workflow_idx_reached ON image_workflow (reached);
END IF; END $$;

DO $$ BEGIN IF to_regclass('pipeline_jobs_pending') IS NULL THEN
  CREATE UNIQUE INDEX IF NOT EXISTS pipeline_jobs_pending ON pipeline_jobs (step, subject) WHERE state IN ('waiting','running');
END IF; END $$;

DO $$ BEGIN IF to_regclass('pipeline_jobs_claim') IS NULL THEN
  CREATE INDEX IF NOT EXISTS pipeline_jobs_claim ON pipeline_jobs (step, state, job_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('pipeline_jobs_subject') IS NULL THEN
  CREATE INDEX IF NOT EXISTS pipeline_jobs_subject ON pipeline_jobs (step, subject);
END IF; END $$;

DO $$ BEGIN IF to_regclass('pipeline_jobs_dh_id') IS NULL THEN
  CREATE INDEX IF NOT EXISTS pipeline_jobs_dh_id ON pipeline_jobs (dh_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('visit_points_idx_lat_lon') IS NULL THEN
  CREATE INDEX IF NOT EXISTS visit_points_idx_lat_lon ON visit_points (latitude, longitude);
END IF; END $$;

DO $$ BEGIN IF to_regclass('visit_points_idx_dealer') IS NULL THEN
  CREATE INDEX IF NOT EXISTS visit_points_idx_dealer ON visit_points (dealer_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('visit_points_idx_url') IS NULL THEN
  CREATE INDEX IF NOT EXISTS visit_points_idx_url ON visit_points (source_url);
END IF; END $$;

DO $$ BEGIN IF to_regclass('crm_dealers_idx_state') IS NULL THEN
  CREATE INDEX IF NOT EXISTS crm_dealers_idx_state ON crm_dealers (state_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('floor_readings_idx_dealer_id') IS NULL THEN
  CREATE INDEX IF NOT EXISTS floor_readings_idx_dealer_id ON floor_readings (dealer_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('floor_readings_idx_headline_stage') IS NULL THEN
  CREATE INDEX IF NOT EXISTS floor_readings_idx_headline_stage ON floor_readings (headline_stage);
END IF; END $$;

DO $$ BEGIN IF to_regclass('floor_readings_idx_read_at') IS NULL THEN
  CREATE INDEX IF NOT EXISTS floor_readings_idx_read_at ON floor_readings (read_at);
END IF; END $$;

DO $$ BEGIN IF to_regclass('construction_stages_idx_name') IS NULL THEN
  CREATE UNIQUE INDEX IF NOT EXISTS construction_stages_idx_name ON construction_stages (name);
END IF; END $$;

DO $$ BEGIN IF to_regclass('construction_stages_idx_live') IS NULL THEN
  CREATE INDEX IF NOT EXISTS construction_stages_idx_live ON construction_stages (deleted, position);
END IF; END $$;

-- 5. pgvector -----------------------------------------------------------------
--
-- What `PgVectorStore._set_up_index` did on first use: where the `vector`
-- extension is installed, an `embedding_v` column beside the bytes and an HNSW
-- index on it. The width is the shipped `embedding_dimension` (1536); a store
-- configured for another width finds the column and searches by scan, as it did.
-- No extension: nothing, and the store scans. A column already there of another
-- width is left alone and gets no index, as before.

DO $$
DECLARE
  home TEXT;
  width INTEGER;
BEGIN
  SELECT n.nspname INTO home FROM pg_extension e
    JOIN pg_namespace n ON n.oid = e.extnamespace WHERE e.extname = 'vector';
  IF home IS NULL OR home !~ '^[a-z_][a-z0-9_]*$' THEN
    RETURN;
  END IF;
  SELECT atttypmod INTO width FROM pg_attribute
   WHERE attrelid = to_regclass('image_vectors') AND attname = 'embedding_v' AND NOT attisdropped;
  IF NOT FOUND THEN
    EXECUTE format('ALTER TABLE image_vectors ADD COLUMN IF NOT EXISTS embedding_v %s.vector(1536)', home);
    width := 1536;
  END IF;
  IF width = 1536 AND to_regclass('image_vectors_idx_embedding_v') IS NULL THEN
    EXECUTE format('CREATE INDEX IF NOT EXISTS image_vectors_idx_embedding_v ON image_vectors '
                   'USING hnsw (embedding_v %s.vector_cosine_ops)', home);
  END IF;
END $$;
