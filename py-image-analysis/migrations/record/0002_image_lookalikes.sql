-- 0002 image_lookalikes: every pair of stored photographs 90% or more alike.
--
-- Filled by app/core/lookalikes.py (`scripts/fill_lookalikes.py`) from the
-- image vectors already in `image_vectors`: for each photograph, its nearest
-- neighbours through the pgvector index, kept when the cosine similarity is at
-- or above the bar. Read by the CRMIT Fraud panel (/api/v1/lookalikes).
--
-- One row per unordered pair: `image_a` < `image_b`, so a pair found from
-- either side lands on the same key. Each side's filing (the visit, IHB, field
-- employee, date and link) is copied in when the pair is found, from the
-- earliest visit that filed that photograph, so the panel can filter and page
-- the pairs without joining the visit index for every row; a photograph filed
-- more than once is listed in full on the panel's detail view.
--
-- New, so it creates and locks nothing that already holds data.

CREATE TABLE IF NOT EXISTS image_lookalikes (
  image_a      TEXT             NOT NULL,
  image_b      TEXT             NOT NULL,
  similarity   DOUBLE PRECISION NOT NULL,
  a_dh_id      BIGINT           NULL,
  a_dealer_id  TEXT             NOT NULL DEFAULT '',
  a_post_user  TEXT             NOT NULL DEFAULT '',
  a_visit_date TEXT             NULL,
  a_url        TEXT             NOT NULL DEFAULT '',
  b_dh_id      BIGINT           NULL,
  b_dealer_id  TEXT             NOT NULL DEFAULT '',
  b_post_user  TEXT             NOT NULL DEFAULT '',
  b_visit_date TEXT             NULL,
  b_url        TEXT             NOT NULL DEFAULT '',
  found_at     TIMESTAMP        NOT NULL DEFAULT now(),
  PRIMARY KEY (image_a, image_b),
  CHECK (image_a < image_b)
);

CREATE INDEX IF NOT EXISTS image_lookalikes_idx_b ON image_lookalikes (image_b);
CREATE INDEX IF NOT EXISTS image_lookalikes_idx_similarity ON image_lookalikes (similarity DESC);

-- Where the last fill reached, so a later run reads only what was embedded since.
CREATE TABLE IF NOT EXISTS image_lookalike_runs (
  name          TEXT      NOT NULL,
  min_similarity DOUBLE PRECISION NOT NULL,
  neighbours    INTEGER   NOT NULL,
  scanned_to    TIMESTAMP NULL,
  photos        BIGINT    NOT NULL DEFAULT 0,
  pairs         BIGINT    NOT NULL DEFAULT 0,
  started_at    TIMESTAMP NOT NULL DEFAULT now(),
  finished_at   TIMESTAMP NULL,
  PRIMARY KEY (name)
);
