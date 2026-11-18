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
SET @group_name = 'Py Image Analysis';

INSERT INTO global_config_group (id, name, created_at, updated_at)
VALUES (@group_id, @group_name, NOW(), NOW())
ON DUPLICATE KEY UPDATE updated_at = NOW();

-- ─── Gemini ─────────────────────────────────────────────────────────────────
-- The one credential with no default anywhere: app/config.py declares
-- `gemini_api_key: str` with no fallback, so the process refuses to start
-- without it. An ECS task missing this crash-loops rather than degrading.
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.geminiApiKey', @group_id, '', '', 'Google Gemini API Key (embeddings + vision probe)', 1, NOW(), NOW());

-- ─── Anthropic ──────────────────────────────────────────────────────────────
-- Every model call (questionnaires, checks, the judge) runs on Claude Haiku by
-- default, so app/config.py refuses to start with this blank while any step's
-- model is a `claude-*` one. Set it before deploying.
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.anthropicApiKey', @group_id, '', '', 'Anthropic API key (Claude Haiku: every questionnaire, check and judgement)', 1, NOW(), NOW());

-- ─── Reupload policy (not secret, so the real values are seeded) ────────────
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.reuploadMaxAttempts', @group_id, '3', '3', 'Reuploads allowed per visit after a refusal', 1, NOW(), NOW());

INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.reuploadWindowMinutes', @group_id, '60', '60', 'Minutes allowed for reuploads, from the visit''s first refusal', 1, NOW(), NOW());

-- ─── Queue lanes (not secret, so the real values are seeded) ────────────────
-- Photos each step checks side by side, each lane one at a time; never two of
-- one IHB or one field employee at once. Read at boot. Below 1 is taken as 1.
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.queueLanesIntake', @group_id, '2', '2', 'Intake queue lanes (photos checked side by side)', 1, NOW(), NOW());

INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.queueLanesVerdict', @group_id, '3', '3', 'Verdict queue lanes (photos judged side by side)', 1, NOW(), NOW());

INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.queueLanesStage', @group_id, '1', '1', 'Stage queue lanes (photos staged side by side)', 1, NOW(), NOW());

-- Out-of-turn checks (the photo-saved call) that may run at once in one process,
-- beside the queue lanes. Read at boot. Below 1 is taken as 1.
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.visitCheckConcurrency', @group_id, '2', '2', 'Out-of-turn visit checks that may run at once', 1, NOW(), NOW());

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

-- ─── Redis: this service's database on the shared server ─────────────────────
-- The server itself is NOT seeded: `redis.server.url` resolves through the shared
-- `global.redis.server.url` (redis://10.10.141.234:6379 on stage), as it does for
-- the CAS and the Document Manager. That URL names no database, so this picks
-- ours: py-ai-pjp keeps to 5, others to 0. Unset, REDIS_DB's default (4) holds.
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.redisDb', @group_id, '', '4', 'Redis database number on the shared server', 1, NOW(), NOW());

-- ─── Queue switches ──────────────────────────────────────────────────────────
-- Read LIVE every ~30 s by the queue workers (app/core/queue_switches.py), not at
-- boot. A switch is on for true/1/yes/on (any case); unset or anything else is
-- off, so a fresh environment processes nothing until someone turns a queue on.
-- The caps are rupees a day per queue (they reset at midnight IST); stage has none.
INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.queueIntakeEnabled', @group_id, '', 'false', 'Intake queue on/off (read live)', 1, NOW(), NOW());

INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.queueVerdictEnabled', @group_id, '', 'false', 'Verdict queue on/off (read live)', 1, NOW(), NOW());

INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.queueStageEnabled', @group_id, '', 'false', 'Stage queue on/off (read live)', 1, NOW(), NOW());

INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.queueIntakeDailyCapInr', @group_id, '', '400', 'Intake queue daily spend cap, rupees', 1, NOW(), NOW());

INSERT INTO global_config (`key`, group_id, `value`, default_value, short_description, is_active, created_at, updated_at)
VALUES ('py-image-analysis.v1.queueVerdictDailyCapInr', @group_id, '', '1000', 'Verdict queue daily spend cap, rupees', 1, NOW(), NOW());

-- ─── NOT seeded here, on purpose: the stage database ─────────────────────────
-- STAGE_DB_HOST / PORT / USER / PASSWORD / NAME were registered here and fetched
-- on every boot, and no environment ever held a value for any of them: all five
-- answered <missing>, and `_stage_db_fallback` in app/config.py pointed the stage
-- readings at the record database -- which is where they are actually stored.
-- Removed from CONFIG_KEYS too, so the five keys are no longer fetched across
-- three scopes each to arrive at the default they already had. To give the stage
-- readings a database of their own, add the rows back here AND the mapping in
-- app/core/config_manager.py.
--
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
