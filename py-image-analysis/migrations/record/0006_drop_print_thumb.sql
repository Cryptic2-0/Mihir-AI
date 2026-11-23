-- 0006 image_prints.thumb leaves the record.
--
-- The near-copy line-up used to read a 35 KB greyscale thumbnail per
-- photograph from here: 122,895 of them, 4.3 GB, half the stage database
-- (2026-11-23). It now downloads the photograph from its link and
-- `near_copy.fingerprint` rebuilds the same thumbnail byte for byte -- 598 of
-- 598 photographs, and the same line-up on 200 of 200 judged pairs. The hashes
-- (phash, crop_hashes) stay: the corpus-wide search reads only those.
--
-- DROP COLUMN only marks the column dropped; it frees nothing on disk. The
-- space comes back when the table is rewritten, by hand, with the queues
-- paused:
--
--     VACUUM FULL image_prints;
--
-- Not here: VACUUM cannot run inside the transaction this runner gives each
-- step, and an exclusive lock on image_prints at start-up would hold the API
-- out of service for the length of the rewrite.

ALTER TABLE image_prints DROP COLUMN IF EXISTS thumb;
