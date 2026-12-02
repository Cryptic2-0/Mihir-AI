-- 0009 image_intake_photos is emptied.
--
-- It held a 320px thumbnail and the original bytes of every photograph the
-- intake check looked at, accepted or refused. On 2026-12-02 every one of those
-- checks, on stage and prod, came with a CRM S3 link, so each row duplicated a
-- photograph S3 already holds: prod 5.5 GB of a 10.7 GB database, growing about
-- 0.9 GB a day. INTAKE_PHOTO_ENABLED and INTAKE_KEEP_ORIGINAL are now off, and
-- every screen and the app draw the link where no copy is kept.
--
-- TRUNCATE rather than DELETE: it gives the disk back at once, inside the
-- transaction this runner opens, with no VACUUM FULL afterwards. The table and
-- its index stay, so switching the settings back on needs no migration.
--
-- During a rolling deploy the outgoing task can still write a few rows after this
-- runs. Each one is a copy of a linked photograph and harmless.

TRUNCATE image_intake_photos;
