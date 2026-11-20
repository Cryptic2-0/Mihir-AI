-- 0005 Decoy upload is gone (Soumya, 2026-11-20): its tables, and every row a
-- decoy photograph left in the pipeline.
--
-- A decoy photograph is one whose link is `decoy://<dh_id>` (filed as a file) or
-- points at this service's own `/api/v1/decoy/` routes (filed into the CRM). Its
-- image ids are the ids `image_urls` holds for those links -- nothing else ever
-- gave them a link -- and every row keyed by one of those ids goes too: its
-- vector in the corpus, its pairs (on either side), its intake, verdict, review,
-- stage reading, workflow and queue rows. Stage's rows were backed up to
-- backups/2026-11-20-decoy-removal before this was written.
--
-- Each table is guarded: a database that never had one is not an error.

DO $$
DECLARE
  ids TEXT[];
  one RECORD;
BEGIN
  IF to_regclass('image_urls') IS NOT NULL THEN
    SELECT COALESCE(array_agg(DISTINCT image_id), '{}') INTO ids FROM image_urls
    WHERE image_id <> ''
      AND (source_url LIKE 'decoy://%' OR source_url LIKE '%/api/v1/decoy/%');
  ELSE
    ids := '{}';
  END IF;

  -- Rows keyed by a decoy photograph's image id.
  FOR one IN SELECT * FROM (VALUES
      ('image_comparisons', 'left_image_id'), ('image_comparisons', 'right_image_id'),
      ('image_intake', 'image_id'), ('image_intake_photos', 'image_id'),
      ('image_pipeline', 'image_id'), ('image_prints', 'image_id'),
      ('image_reviews', 'image_id'), ('image_scenes', 'image_id'),
      ('image_verdicts', 'image_id'), ('image_workflow', 'image_id'),
      ('floor_readings', 'image_id'), ('submission_verdicts', 'image_id'),
      ('pipeline_jobs', 'image_id'), ('image_vectors', 'doc_id')
    ) AS t(tbl, col)
  LOOP
    IF to_regclass(one.tbl) IS NOT NULL THEN
      EXECUTE format('DELETE FROM %I WHERE %I = ANY($1)', one.tbl, one.col) USING ids;
    END IF;
  END LOOP;

  -- Rows that carry a decoy link, whatever id they hold.
  FOR one IN SELECT * FROM (VALUES
      ('image_comparisons', 'left_url'), ('image_comparisons', 'right_url'),
      ('image_urls', 'source_url'), ('image_pipeline', 'source_url'),
      ('image_intake', 'source_url'), ('image_workflow', 'source_url'),
      ('visit_points', 'source_url'), ('pipeline_jobs', 'source_url'),
      ('image_prints', 'source_url'), ('image_verdicts', 'source_url'),
      ('floor_readings', 'source_url'), ('submission_verdicts', 'source_url'),
      ('image_reviews', 'source_url')
    ) AS t(tbl, col)
  LOOP
    IF to_regclass(one.tbl) IS NOT NULL THEN
      EXECUTE format('DELETE FROM %I WHERE %I LIKE %L OR %I LIKE %L',
                     one.tbl, one.col, 'decoy://%', one.col, '%/api/v1/decoy/%');
    END IF;
  END LOOP;

  -- The feeder's place in the decoy table, and its switch.
  IF to_regclass('pipeline_feed') IS NOT NULL THEN
    DELETE FROM pipeline_feed WHERE source = 'decoy';
  END IF;
  IF to_regclass('pipeline_feed_switch') IS NOT NULL THEN
    DELETE FROM pipeline_feed_switch WHERE name = 'decoy';
  END IF;
END $$;

DROP TABLE IF EXISTS decoy_uploads;
DROP TABLE IF EXISTS decoy_crm_uploads;
DROP TABLE IF EXISTS decoy_ihbs;
DROP TABLE IF EXISTS decoy_employees;
