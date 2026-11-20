-- 0004 an index on image_comparisons.left_url_sha256.
--
-- The Verdict worklists find "the pairs of this photograph" by its link hash:
-- the review predicates reach pairs through image_urls -> left_url_sha256, and
-- the one-pair-per-photograph rule compares a pair with the other pairs of its
-- photograph. Unindexed, each of those lookups was a scan of all 53k pairs
-- (stage, 2026-11-20). A plain btree; 53k rows build in well under a second.
--
-- Guarded like the baseline's indexes: when it already exists, nothing is
-- created and no lock is taken on a table the queues are writing.

DO $$ BEGIN IF to_regclass('image_comparisons_idx_left_url_sha256') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_comparisons_idx_left_url_sha256 ON image_comparisons (left_url_sha256);
END IF; END $$;
