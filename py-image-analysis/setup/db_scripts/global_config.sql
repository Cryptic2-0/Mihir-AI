-- ============================================================================
-- config-manager seed for py-image-analysis    (COMMITTED — secrets blank)
-- ============================================================================
-- Registers this service's config group and keys in the config-manager database
-- (tables: global_config_group, global_config). The running service reads these
-- at boot via app/core/config_manager.py, namespaced by the prefix
-- `py-image-analysis.v1`. Values are the ones in py-image-analysis/.env.
--
-- Hosts, ports, users and database names are written in. The Gemini key and
-- the passwords are blank ON PURPOSE so they never reach Bitbucket: set them in
-- config-manager itself, or run the gitignored global_config-local.sql, which
-- is this same file with the secrets filled in.
--
-- CREATE OR UPDATE: safe to run any number of times. For each key: if a row
-- with that `key` exists, only its `value` (and updated_at) is changed; if not,
-- the row is inserted. Never makes duplicates, with or without a unique index on
-- `key`. A blank `value` never overwrites a stored one:
-- COALESCE(NULLIF(new, ''), `value`).
--
-- SQL_SAFE_UPDATES is switched off for the run and restored at the end. With it
-- on (MySQL Workbench's default) every UPDATE WHERE `key` = ... is refused with
-- error 1175 unless `key` is indexed; the INSERTs still run, so new keys
-- appear and existing ones silently keep their old value.
--
-- IMPORTANT: `@group_id` must be UNIQUE across all services. emplogin uses 4 and
-- node-order-service uses 5, so 6 is the next free id *as far as those two repos
-- show* — confirm against `SELECT id, name FROM global_config_group` before
-- running this, because nothing here can check it for you.
-- ============================================================================

SET @old_safe_updates = @@SESSION.SQL_SAFE_UPDATES;
SET SESSION SQL_SAFE_UPDATES = 0;

SET @group_id   = 6;
SET @group_name = 'Py Image Analysis';

INSERT INTO global_config_group (id, name, created_at, updated_at)
VALUES (@group_id, @group_name, NOW(), NOW())
ON DUPLICATE KEY UPDATE name = VALUES(name), updated_at = NOW();

-- ─── Gemini ────────────────────────────────────────────────────────────────────
-- The one credential with no default anywhere: app/config.py declares
-- `gemini_api_key: str` with no fallback, so the process refuses to start
-- without it. An ECS task missing this crash-loops rather than degrading.
UPDATE global_config SET `value` = COALESCE(NULLIF('', ''), `value`), updated_at = NOW()
WHERE `key` = 'py-image-analysis.v1.geminiApiKey';
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
SELECT 'py-image-analysis.v1.geminiApiKey', @group_id, '', '', 'Google Gemini API Key (embeddings + vision probe)', 1, NOW(), NOW() FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM global_config WHERE `key` = 'py-image-analysis.v1.geminiApiKey');

-- ─── Record database: PostgreSQL, owned by this service ────────────────────────
-- The URL log, the match log, the scene log, the verdicts and the local vector
-- mirror. Schema is created out of band by scripts/postgres_init.sql.
UPDATE global_config SET `value` = COALESCE(NULLIF('db.prv.stage.buildyn.com', ''), `value`), updated_at = NOW()
WHERE `key` = 'py-image-analysis.v1.recordDbHost';
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
SELECT 'py-image-analysis.v1.recordDbHost', @group_id, 'db.prv.stage.buildyn.com', '', 'Record DB (PostgreSQL) host', 1, NOW(), NOW() FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM global_config WHERE `key` = 'py-image-analysis.v1.recordDbHost');

UPDATE global_config SET `value` = COALESCE(NULLIF('5432', ''), `value`), updated_at = NOW()
WHERE `key` = 'py-image-analysis.v1.recordDbPort';
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
SELECT 'py-image-analysis.v1.recordDbPort', @group_id, '5432', '', 'Record DB port', 1, NOW(), NOW() FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM global_config WHERE `key` = 'py-image-analysis.v1.recordDbPort');

UPDATE global_config SET `value` = COALESCE(NULLIF('uzi_app', ''), `value`), updated_at = NOW()
WHERE `key` = 'py-image-analysis.v1.recordDbUser';
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
SELECT 'py-image-analysis.v1.recordDbUser', @group_id, 'uzi_app', '', 'Record DB user', 1, NOW(), NOW() FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM global_config WHERE `key` = 'py-image-analysis.v1.recordDbUser');

UPDATE global_config SET `value` = COALESCE(NULLIF('', ''), `value`), updated_at = NOW()
WHERE `key` = 'py-image-analysis.v1.recordDbPassword';
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
SELECT 'py-image-analysis.v1.recordDbPassword', @group_id, '', '', 'Record DB password', 1, NOW(), NOW() FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM global_config WHERE `key` = 'py-image-analysis.v1.recordDbPassword');

UPDATE global_config SET `value` = COALESCE(NULLIF('uzi_image_analysis', ''), `value`), updated_at = NOW()
WHERE `key` = 'py-image-analysis.v1.recordDbName';
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
SELECT 'py-image-analysis.v1.recordDbName', @group_id, 'uzi_image_analysis', '', 'Record DB name', 1, NOW(), NOW() FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM global_config WHERE `key` = 'py-image-analysis.v1.recordDbName');

-- ─── Visit database: the CRM's MySQL (dealerhistory), read only ────────────────
-- Seeded as scoped keys because the shared `global.*` scope still answers the
-- retired 13.204.207.246:3308, which no longer connects. These win over it.
UPDATE global_config SET `value` = COALESCE(NULLIF('db-proxy.stage.buildyn.com', ''), `value`), updated_at = NOW()
WHERE `key` = 'py-image-analysis.v1.dbHost';
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
SELECT 'py-image-analysis.v1.dbHost', @group_id, 'db-proxy.stage.buildyn.com', '', 'Visit DB (MySQL, dealerhistory) host', 1, NOW(), NOW() FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM global_config WHERE `key` = 'py-image-analysis.v1.dbHost');

UPDATE global_config SET `value` = COALESCE(NULLIF('6033', ''), `value`), updated_at = NOW()
WHERE `key` = 'py-image-analysis.v1.dbPort';
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
SELECT 'py-image-analysis.v1.dbPort', @group_id, '6033', '', 'Visit DB port', 1, NOW(), NOW() FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM global_config WHERE `key` = 'py-image-analysis.v1.dbPort');

UPDATE global_config SET `value` = COALESCE(NULLIF('genaiml_user', ''), `value`), updated_at = NOW()
WHERE `key` = 'py-image-analysis.v1.dbUser';
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
SELECT 'py-image-analysis.v1.dbUser', @group_id, 'genaiml_user', '', 'Visit DB user', 1, NOW(), NOW() FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM global_config WHERE `key` = 'py-image-analysis.v1.dbUser');

UPDATE global_config SET `value` = COALESCE(NULLIF('', ''), `value`), updated_at = NOW()
WHERE `key` = 'py-image-analysis.v1.dbPassword';
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
SELECT 'py-image-analysis.v1.dbPassword', @group_id, '', '', 'Visit DB password', 1, NOW(), NOW() FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM global_config WHERE `key` = 'py-image-analysis.v1.dbPassword');

UPDATE global_config SET `value` = COALESCE(NULLIF('shyamhpz_shyamsteel', ''), `value`), updated_at = NOW()
WHERE `key` = 'py-image-analysis.v1.dbName';
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
SELECT 'py-image-analysis.v1.dbName', @group_id, 'shyamhpz_shyamsteel', '', 'Visit DB name', 1, NOW(), NOW() FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM global_config WHERE `key` = 'py-image-analysis.v1.dbName');

COMMIT;
SET SESSION SQL_SAFE_UPDATES = @old_safe_updates;

-- ─── Check ───────────────────────────────────────────────────────────────────
-- One row per key expected (n = 1), value_chars > 0 for every key. Lengths only,
-- so the check never prints a secret.
SELECT `key`, COUNT(*) AS n, MAX(CHAR_LENGTH(`value`)) AS value_chars, MAX(updated_at) AS updated_at
FROM global_config
WHERE `key` LIKE 'py-image-analysis.v1.%'
GROUP BY `key`
ORDER BY `key`;


-- ─── Adding a key ────────────────────────────────────────────────────────────
-- Two places, both required: an UPDATE + INSERT pair here, and a line in
-- CONFIG_KEYS in app/core/config_manager.py. A row alone is never fetched; a
-- mapping alone resolves to <missing> and falls back to the environment.
