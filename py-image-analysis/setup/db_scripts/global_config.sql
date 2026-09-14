-- ============================================================================
-- config-manager seed for py-image-analysis    (COMMITTED TEMPLATE — no secrets)
-- ============================================================================
-- Registers this service's config group and keys in the config-manager database
-- (tables: global_config_group, global_config). The running service reads these
-- at boot via app/core/config_manager.py, namespaced by the prefix
-- `py-image-analysis.v1` — the Python port of uzi-node-core's kvstore, same
-- endpoint and same three-scope fallback as every Node service.
--
-- Real values are set in config-manager itself (UI/DB) or in a gitignored
-- *-local.sql for local dev. The `value` columns below are intentionally blank.
--
-- Every `value` here is blank ON PURPOSE, including the ones a working service
-- needs. node-order-service's copy of this file has a live MySQL password in it;
-- that is the thing its own README tells you not to do ("Set real values in
-- config-manager itself — never in git"), and repeating it here would put the
-- Gemini key in Bitbucket.
--
-- IMPORTANT: `@group_id` must be UNIQUE across all services. emplogin uses 4 and
-- node-order-service uses 5, so 6 is the next free id *as far as those two repos
-- show* — confirm against `SELECT id, name FROM global_config_group` before
-- running this, because nothing here can check it for you.
-- ============================================================================

SET @group_id   = 6;
SET @group_name = 'Py-Image-Analysis';

INSERT INTO global_config_group (id, name, created_at, updated_at)
VALUES (@group_id, @group_name, NOW(), NOW())
ON DUPLICATE KEY UPDATE updated_at = NOW();

-- ─── Gemini ─────────────────────────────────────────────────────────────────
-- The one credential with no default anywhere: app/config.py declares
-- `gemini_api_key: str` with no fallback, so the process refuses to start
-- without it. An ECS task missing this crash-loops rather than degrading.
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.geminiApiKey', @group_id, '', '', 'Google Gemini API Key (embeddings + vision probe)', 1, NOW(), NOW());

-- ─── Pinecone (the remote half of the vector store) ─────────────────────────
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.pineconeApiKey', @group_id, '', '', 'Pinecone API Key', 1, NOW(), NOW());

INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.pineconeIndex', @group_id, '', 'image-embeddings', 'Pinecone index name', 1, NOW(), NOW());

-- ─── Record database: PostgreSQL, owned by this service ─────────────────────
-- The URL log, the match log, the scene log, the verdicts and the local vector
-- mirror. Schema is created out of band by scripts/postgres_init.sql.
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.recordDbHost', @group_id, '', '', 'Record DB (PostgreSQL) host', 1, NOW(), NOW());

INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.recordDbPort', @group_id, '', '5432', 'Record DB port', 1, NOW(), NOW());

INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.recordDbUser', @group_id, '', '', 'Record DB user', 1, NOW(), NOW());

INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.recordDbPassword', @group_id, '', '', 'Record DB password', 1, NOW(), NOW());

INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.recordDbName', @group_id, '', 'uzi_image_analysis', 'Record DB name', 1, NOW(), NOW());

-- ─── Stage database: per-floor construction stage readings ──────────────────
-- Optional. Unset, readings are computed on the fly and not stored.
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.stageDbHost', @group_id, '', '', 'Stage DB (PostgreSQL) host', 1, NOW(), NOW());

INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.stageDbPort', @group_id, '', '5432', 'Stage DB port', 1, NOW(), NOW());

INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.stageDbUser', @group_id, '', '', 'Stage DB user', 1, NOW(), NOW());

INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.stageDbPassword', @group_id, '', '', 'Stage DB password', 1, NOW(), NOW());

INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.stageDbName', @group_id, '', 'uzi_stage_detection', 'Stage DB name', 1, NOW(), NOW());

-- ─── NOT seeded here, on purpose: the visit database ─────────────────────────
-- DB_HOST / DB_PORT / DB_USER / DB_PASSWORD / DB_NAME are the CRM's MySQL
-- (dealerhistory), which this service only reads and does not own. They already
-- resolve through the `global.*` scope that every service shares — measured
-- against stage config-manager, `global.dbHost` answers 13.204.207.246 and
-- `global.dbPort` 3308. Seeding scoped copies here would fork one shared
-- credential into per-service copies that drift apart the first time it rotates.
--
-- ─── Adding a key ────────────────────────────────────────────────────────────
-- Two places, both required: a row here, and a line in CONFIG_KEYS in
-- app/core/config_manager.py. A row alone is never fetched; a mapping alone
-- resolves to <missing> and falls back to the environment.
