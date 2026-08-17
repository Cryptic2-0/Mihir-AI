-- Migration: create the uzi_image_analysis database, its account, and the two
-- tables the API's CSV logs are shaped for.
--
-- Run once, as an account that can create databases and users. The password
-- below is a placeholder -- substitute the real one at run time so it never
-- enters git:
--
--     sed 's/__DB_PASSWORD__/'"$UZI_DB_PASSWORD"'/' scripts/mysql_init.sql \
--       | mysql --local-infile=1 -h <host> -P <port> -u root -p
--
-- PowerShell:
--
--     (Get-Content scripts/mysql_init.sql) -replace '__DB_PASSWORD__', $env:UZI_DB_PASSWORD |
--       mysql --local-infile=1 -h <host> -P <port> -u root -p
--
-- The two CREATE TABLE statements below are copies of the ones generated at
-- runtime by app/core/url_record.py and app/core/match_record.py (they are
-- written next to each CSV as image_data/urls_schema.sql and
-- image_data/matches_schema.sql). If a column is ever added there, change it
-- here too -- the CSV header and the table must stay in step or LOAD DATA
-- silently maps values to the wrong columns.

-- --------------------------------------------------------------------------
-- Database and account
-- --------------------------------------------------------------------------

-- utf8mb4 explicitly: the CSVs hold Odia, Bengali and Devanagari text, and a
-- server still defaulting to latin1 would mangle it on import.
CREATE DATABASE IF NOT EXISTS uzi_image_analysis
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

-- Placeholder on purpose. The real password lives in .env as DB_PASSWORD and is
-- substituted at run time -- see the header. Never commit it here.
CREATE USER IF NOT EXISTS 'uzi_image_ana'@'%' IDENTIFIED BY '__DB_PASSWORD__';

GRANT ALL PRIVILEGES ON uzi_image_analysis.* TO 'uzi_image_ana'@'%';

FLUSH PRIVILEGES;

USE uzi_image_analysis;

-- --------------------------------------------------------------------------
-- image_urls -- one row per submitted link
--
-- The key is the URL, not the image: two links to the same picture are two rows
-- sharing one image_id, and a link that failed to download has a row with no
-- image_id at all. image_id is indexed but not unique, and is the join to
-- image_matches.
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS image_urls (
  url_sha256      CHAR(64)        NOT NULL,
  source_url      VARCHAR(2048)   NOT NULL,
  image_id        VARCHAR(128)    NOT NULL DEFAULT '',
  ingested_at     DATETIME        NULL,
  status          VARCHAR(16)     NOT NULL DEFAULT '',
  message         VARCHAR(1024)   NOT NULL DEFAULT '',
  mime_type       VARCHAR(64)     NOT NULL DEFAULT '',
  content_sha256  VARCHAR(64)     NOT NULL DEFAULT '',
  size_bytes      INT UNSIGNED    NOT NULL DEFAULT 0,
  vector_indexed  TINYINT(1)      NOT NULL DEFAULT 0,
  scene_indexed   TINYINT(1)      NOT NULL DEFAULT 0,
  dimensions      INT UNSIGNED    NOT NULL DEFAULT 0,
  total_tokens    INT UNSIGNED    NOT NULL DEFAULT 0,
  cost_usd        DECIMAL(16,8)   NOT NULL DEFAULT 0,
  metadata_json   TEXT            NULL,
  PRIMARY KEY (url_sha256),
  KEY idx_image_id (image_id),
  KEY idx_status (status),
  KEY idx_ingested_at (ingested_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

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
  checked_at                   DATETIME       NULL,
  query_image_id               VARCHAR(128)   NOT NULL DEFAULT '',
  query_url                    VARCHAR(2048)  NOT NULL DEFAULT '',
  query_scene                  VARCHAR(128)   NOT NULL DEFAULT '',
  query_construction_state     VARCHAR(128)   NOT NULL DEFAULT '',
  candidate_rank               INT UNSIGNED   NOT NULL DEFAULT 0,
  is_primary                   TINYINT(1)     NOT NULL DEFAULT 0,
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
  primary_match_found          TINYINT(1)     NOT NULL DEFAULT 0,
  verdict                      VARCHAR(16)    NOT NULL DEFAULT '',
  ranked_by                    VARCHAR(16)    NOT NULL DEFAULT '',
  matched_fields               VARCHAR(512)   NOT NULL DEFAULT '',
  differing_fields             VARCHAR(512)   NOT NULL DEFAULT '',
  total_candidates             INT UNSIGNED   NOT NULL DEFAULT 0,
  total_tokens                 INT UNSIGNED   NOT NULL DEFAULT 0,
  cost_usd                     DECIMAL(16,8)  NOT NULL DEFAULT 0,
  message                      VARCHAR(1024)  NOT NULL DEFAULT '',
  metadata_json                TEXT           NULL,
  PRIMARY KEY (match_row_id),
  KEY idx_match_id (match_id),
  KEY idx_candidate (candidate_image_id),
  KEY idx_query_image (query_image_id),
  KEY idx_checked_at (checked_at),
  KEY idx_verdict (verdict)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- --------------------------------------------------------------------------
-- Backfill from the existing CSVs (optional)
--
-- Uncomment and fix the two paths, then run with --local-infile=1 on the client
-- and local_infile=1 on the server. Drop the word LOCAL to read the file from
-- the server's own filesystem instead, which needs the FILE privilege and a
-- path under secure_file_priv.
--
-- REPLACE, not IGNORE: the CSVs are append logs where the last row for a key
-- wins, and REPLACE reproduces that on import.
--
-- image_data/urls_schema.sql and image_data/matches_schema.sql are regenerated
-- with the correct absolute paths every time a CSV is created -- copy the
-- LOAD DATA statement out of those rather than editing the paths by hand.
-- --------------------------------------------------------------------------

-- LOAD DATA LOCAL INFILE '/absolute/path/to/image_data/urls.csv'
-- REPLACE INTO TABLE image_urls
-- CHARACTER SET utf8mb4
-- FIELDS TERMINATED BY ',' ENCLOSED BY '"' ESCAPED BY ''
-- LINES TERMINATED BY '\n'
-- IGNORE 1 LINES
-- (
--   url_sha256, source_url, image_id, ingested_at, status, message, mime_type,
--   content_sha256, size_bytes, vector_indexed, scene_indexed, dimensions,
--   total_tokens, cost_usd, metadata_json
-- );

-- LOAD DATA LOCAL INFILE '/absolute/path/to/image_data/matches.csv'
-- REPLACE INTO TABLE image_matches
-- CHARACTER SET utf8mb4
-- FIELDS TERMINATED BY ',' ENCLOSED BY '"' ESCAPED BY ''
-- LINES TERMINATED BY '\n'
-- IGNORE 1 LINES
-- (
--   match_row_id, match_id, checked_at, query_image_id, query_url, query_scene,
--   query_construction_state, candidate_rank, is_primary, candidate_image_id,
--   candidate_url, candidate_scene, candidate_construction_state,
--   candidate_ingested_at, image_score, scene_score, agreement, combined_score,
--   threshold, primary_match_found, verdict, ranked_by, matched_fields,
--   differing_fields, total_candidates, total_tokens, cost_usd, message,
--   metadata_json
-- );

-- --------------------------------------------------------------------------
-- The test database (optional)
--
-- tests/conftest.py empties every table it touches, so it refuses to run
-- against a database whose name does not end in `_test`. Create this one and
-- the record tests run; leave it out and they skip.
--
-- Point the suite at it with TEST_RECORD_DB_HOST, or just RECORD_DB_HOST --
-- the name is always the `_test` one whatever the application is configured
-- for, so the two cannot be confused.
-- --------------------------------------------------------------------------

CREATE DATABASE IF NOT EXISTS uzi_image_analysis_test
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

GRANT ALL PRIVILEGES ON uzi_image_analysis_test.* TO 'uzi_image_ana'@'%';

FLUSH PRIVILEGES;

-- The tables are created by the application itself on first use
-- (RecordDatabase.ensure_table), so there is nothing further to run here.

-- --------------------------------------------------------------------------
-- Verify
-- --------------------------------------------------------------------------

SHOW TABLES FROM uzi_image_analysis;
SELECT COUNT(*) AS image_urls_rows FROM image_urls;
SELECT COUNT(*) AS image_matches_rows FROM image_matches;
