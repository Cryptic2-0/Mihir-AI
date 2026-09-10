-- Migration: create the uzi_stage_detection database and the two tables the
-- per-floor stage detection pipeline writes.
--
-- Run once, as a role that can create databases. The password below is a
-- placeholder -- substitute the real one at run time so it never enters git:
--
--     sed 's/__DB_PASSWORD__/'"$STAGE_DB_PASSWORD"'/' scripts/stage_init.sql \
--       | psql -h <host> -p <port> -U postgres -v ON_ERROR_STOP=1
--
-- PowerShell:
--
--     (Get-Content scripts/stage_init.sql) -replace '__DB_PASSWORD__', $env:STAGE_DB_PASSWORD |
--       psql -h <host> -p <port> -U postgres -v ON_ERROR_STOP=1
--
-- The two CREATE TABLE statements below are copies of the ones generated at
-- runtime by app/core/floor_stage_record.py. If a column is ever added there,
-- change it here too -- the same rule the record database follows, and the
-- same reason: the runtime DDL is the safety net, this file is the authority.

-- --------------------------------------------------------------------------
-- Database
--
-- A database of its own, separate from uzi_image_analysis. Stage detection
-- writes here and nowhere else; the record database holds the audit logs
-- (URLs, matches, scenes, verdicts) and this one holds the timeline of each
-- building's floors. Keeping them apart means the record database's retention
-- policy, backup window and disk budget do not carry a second workload that
-- was never sized into them.
-- --------------------------------------------------------------------------

CREATE DATABASE uzi_stage_detection
  WITH ENCODING = 'UTF8';

\connect uzi_stage_detection

-- --------------------------------------------------------------------------
-- floor_readings -- one row per image read, keyed by image_id
--
-- Every photograph that passed the gate (judged = 1, fraud not established)
-- gets a row here carrying what was read from it: which floors were visible,
-- what stage each was at, and the headline that ties them together.
--
-- `image_id` is the primary key because one photograph is one reading.
-- Re-processing the same photograph replaces the row (INSERT ... ON CONFLICT
-- DO UPDATE), which is the same last-write-wins rule the record database
-- follows on every table it owns.
--
-- `comparison_id` (CHAR(64)) is the verdict row that let this image through
-- the gate -- the join back to `image_comparisons` in the record database.
-- It is a reference for audit and never a foreign key: the two databases are
-- separate and a cross-database FK does not exist in PostgreSQL.
--
-- `floors_estimated` is DECODED from `total_floor`, which is a foreign key
-- into `stages_construction_tbl` and not a count (4 = 1 floor, 5 = 2 floors,
-- etc.). The raw value is kept in `floor_estimate_raw` so the decoding can be
-- audited, and `floor_estimate_alt` holds `noofFloor`, recorded and unused,
-- for the same reason -- see docs/floor_stage_spec.md section 2.
--
-- `crm_current_stage` is what the CRM's own `proCurrentStatus` says, which is
-- what a field officer typed rather than what a photograph shows. It is beside
-- the reading and never used to produce it: a disagreement between the two is
-- a finding about one of them and the point of keeping both.
--
-- `floor_stages` is the per-floor array, stored as JSON in a TEXT column.
-- JSON and not a delimiter, because it is an array of objects and a delimiter
-- cannot carry that -- the same reasoning that keeps it as the one exception
-- to the "; " flattening rule the rest of the schema uses.
--
-- `headline_basis` records where the headline came from: 'floor_stages' when
-- the per-floor array resolved it, 'construction_stage' when it fell back to
-- the whole-building reading, or '' when neither was available.
--
-- `beyond_estimate` is set when the observed floors exceed the estimate,
-- which is a finding about one of the two facts rather than an error in
-- either. Not clamped, because the building is what it is.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS floor_readings (
  image_id            VARCHAR(128) NOT NULL,
  read_at             TIMESTAMP NULL,
  source_url          VARCHAR(2048) NOT NULL DEFAULT '',
  comparison_id       CHAR(64) NOT NULL DEFAULT '',
  -- HOW the photograph got through the gate, and who said so.
  --
  -- `passed_gate` is `ho_approved` when a reviewer ticked the comparison and
  -- `model_pass` when layer three reached a verdict and found nothing. A tick
  -- OVERRULES the model, so an upload the model called `suspected` can be here
  -- with `passed_gate = 'ho_approved'`.
  --
  -- `approved` is three-state, and only two of the three can reach this table:
  -- TRUE a reviewer ticked it, NULL nobody decided. FALSE never arrives -- a
  -- reviewer's cross vetoes the PHOTOGRAPH on every comparison of it, not just
  -- the pair it was recorded against, so a crossed upload produces no reading at
  -- all. See `app/core/floor_stage_source._disapproved_images`.
  --
  -- Copied onto the reading rather than looked up through `comparison_id`: the
  -- verdict row can be re-judged or removed afterwards, and "which of these did a
  -- person clear" has to stay answerable from this table alone.
  passed_gate         TEXT NOT NULL DEFAULT '',
  approved            SMALLINT NULL,
  approved_by         VARCHAR(64) NOT NULL DEFAULT '',
  dealer_id           VARCHAR(64) NOT NULL DEFAULT '',
  visit_date          DATE NULL,
  project_id          BIGINT NULL,
  floors_estimated    SMALLINT NULL,
  floor_estimate_raw  SMALLINT NULL,
  floor_estimate_alt  SMALLINT NULL,
  project_count       SMALLINT NULL,
  crm_current_stage   SMALLINT NULL,
  floors_observed     SMALLINT NULL,
  headline_floor      SMALLINT NULL,
  headline_stage      TEXT NOT NULL DEFAULT '',
  headline_basis      TEXT NOT NULL DEFAULT '',
  beyond_estimate     SMALLINT NULL,
  floor_stages        TEXT NOT NULL DEFAULT '',
  whole_building_stage TEXT NOT NULL DEFAULT '',
  note                TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (image_id)
);
CREATE INDEX IF NOT EXISTS floor_readings_idx_dealer_id ON floor_readings (dealer_id);
CREATE INDEX IF NOT EXISTS floor_readings_idx_headline_stage ON floor_readings (headline_stage);
CREATE INDEX IF NOT EXISTS floor_readings_idx_read_at ON floor_readings (read_at);

-- --------------------------------------------------------------------------
-- project_floors -- the CRM lookup, cached per dealer
--
-- One row per dealer, holding the project the floor estimate came from. Read
-- once per dealer and cached here, because `dealerhistory.selfieimage_s3` is
-- unindexed and this service already knows never to loop a CRM lookup.
--
-- `total_floor_raw` is the foreign key as stored in `recomend_project_tbl`;
-- `floors_estimated` is the decoded count. Both are kept so the decoding can
-- be audited and reversed without a re-run.
--
-- `noof_floor` is `noofFloor`, the other column that looks like a floor count
-- and is not one -- its mean drifted from 1.87 in 2019 to 4.15 in 2026, which
-- is a changed form default rather than taller buildings. Recorded and unused,
-- so the choice of `total_floor` can be audited.
--
-- `pro_current_status` is `proCurrentStatus`, the CRM's own declared current
-- stage. A cross-check, never an input.
--
-- `project_count` records how many project rows the dealer had, because a
-- floor estimate picked out of several is a weaker input than a single one.
--
-- `message` carries any note about the lookup -- a join that returned nothing,
-- a decode that mapped to no known floor, or a choice among several projects.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS project_floors (
  dealer_id           VARCHAR(64) NOT NULL,
  read_at             TIMESTAMP NULL,
  project_id          BIGINT NULL,
  project_date        DATE NULL,
  total_floor_raw     SMALLINT NULL,
  floors_estimated    SMALLINT NULL,
  noof_floor          SMALLINT NULL,
  pro_current_status  SMALLINT NULL,
  project_count       SMALLINT NULL,
  account_type_id     SMALLINT NULL,
  message             TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (dealer_id)
);
