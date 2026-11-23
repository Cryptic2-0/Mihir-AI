-- 0007 storage nothing reads: four tables, and the old copy of every vector.
--
-- Checked 2026-11-23 against the code and both databases.
--
-- The tables held 0 rows on stage and on prod, and no running code writes them:
--
--   decoy_sites          no code at all. Stage grew it by hand; 0005 removed the
--                        rest of the Decoy upload and missed it. Absent on prod.
--   image_ingest_queue   the old waiting line, retired by the step queues
--                        (pipeline_jobs); only two readers on the intake list
--                        were left, and they could only ever answer null.
--   auto_watcher_runs    the inline watcher's per-upload log. The watcher is
--                        deleted; only GET /auto/runs read it, and no screen
--                        called that.
--   project_floors       a per-IHB cache of the CRM floor estimate that nothing
--                        ever filled, so the floors route always read the CRM
--                        anyway. crm_projects carries the same estimate.
--
-- Their indexes go with them. IF EXISTS because decoy_sites is on stage only.
--
-- image_vectors.embedding is the bytes copy of each vector the table began with.
-- Since 0003 the store reads and writes `embedding_v` (pgvector) alone, and 0003
-- said dropping the bytes was the later step. Stage: 123,029 rows still carry
-- them (721 MB), every one with `embedding_v` too. Prod: none.
--
-- Guarded: a row whose ONLY copy of a full vector is the bytes would lose it, so
-- the step refuses instead -- and, being one transaction, drops nothing at all.
-- Bytes of the wrong length were never a vector (0003 could not fill them) and do
-- not count. Like 0006, DROP COLUMN frees no disk; `VACUUM FULL image_vectors`
-- with the queues paused does, and rebuilds the HNSW index while it holds the lock.

DROP TABLE IF EXISTS decoy_sites;
DROP TABLE IF EXISTS image_ingest_queue;
DROP TABLE IF EXISTS auto_watcher_runs;
DROP TABLE IF EXISTS project_floors;

DO $$
DECLARE
  stranded BIGINT;
BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.columns
             WHERE table_schema = current_schema() AND table_name = 'image_vectors'
               AND column_name = 'embedding') THEN
    SELECT count(*) INTO stranded FROM image_vectors
     WHERE embedding_v IS NULL AND embedding IS NOT NULL
       AND octet_length(embedding) = dimension * 4;
    IF stranded > 0 THEN
      RAISE EXCEPTION '0007: % image_vectors row(s) hold a vector only in the old bytes column; fill embedding_v first (migration 0003 does it for 1536 wide)', stranded;
    END IF;
    ALTER TABLE image_vectors DROP COLUMN embedding;
  END IF;
END $$;
