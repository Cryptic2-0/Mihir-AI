-- 0008 two indexes for the Verdict list (2026-11-30).
--
-- image_comparisons_idx_list_order is the list's own sort order,
-- `ORDER BY compared_at IS NULL, compared_at DESC, comparison_id`. The index on
-- compared_at alone cannot serve it (the IS NULL key comes first), so "Everything"
-- sorted all 86k rows to show 25: 54 ms on stage.
--
-- image_comparisons_idx_flagged holds only the rows that raise a reason (283 of
-- 85,918 on stage), in the same order. Its predicate is the one
-- `comparison_record._flag_predicate()` writes, word for word:
-- tests/test_comparison_speed.py fails if the two drift, because a partial index
-- is used only when a query states its predicate. A new flag rule therefore
-- needs a new migration that drops and rebuilds this index.
--
-- Guarded like 0004: when an index already exists nothing is created and no
-- lock is taken on a table the queues are writing.

DO $$ BEGIN IF to_regclass('image_comparisons_idx_list_order') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_comparisons_idx_list_order
    ON image_comparisons ((compared_at IS NULL), compared_at DESC, comparison_id);
END IF; END $$;

DO $$ BEGIN IF to_regclass('image_comparisons_idx_flagged') IS NULL THEN
  CREATE INDEX IF NOT EXISTS image_comparisons_idx_flagged
    ON image_comparisons ((compared_at IS NULL), compared_at DESC, comparison_id)
    WHERE ((LOWER(TRIM(pair)) IN ('same_photo')) OR (LOWER(TRIM(dealer_match)) IN ('too_different')));
END IF; END $$;
