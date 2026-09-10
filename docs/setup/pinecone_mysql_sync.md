# Pinecone ↔ MySQL sync — architecture & schema

Design note for `uzi_image_analysis`. Grounded in the code as it stands today and in
a 100-row sample of `dealerhistory`, which used to sit here as a CSV and was removed
on 2026-09-10: it was 100 real rows -- dealer ids, GPS fixes and selfie links -- and
the same class of data `.gitignore` already refused for `construction.csv`. The rows
are read straight from the CRM MySQL (`dealerhistory`, 3.37M rows) when they are
needed, so the committed copy bought nothing.

---

## 1. Two corrections before the design

### 1.1 "Save to MySQL immediately after inserting into Pinecone" is the wrong order

That is a dual write, and it fails in the one direction you cannot recover from.

Pinecone is not transactional and has no log you can replay. If you upsert the vector first and
the MySQL write then fails — process killed, connection dropped, deadlock — you are left with a
vector that **nothing knows about**. It is not in any table, so no retry will find it, no
reconciler will notice it, and the only way to discover it is a full scan of the index. It also
silently keeps answering matches, so a fraud check can hit a vector you cannot trace to a visit.

The reverse failure is harmless: a MySQL row saying `pending` with no vector behind it is a work
item. You retry it.

So the rule is inverted:

> **MySQL must know about a vector before Pinecone does, never after.**

Write the intent to MySQL, upsert to Pinecone, then mark the row `live`. A crash at any point
leaves a `pending` row that the reconciler picks up. This is the transactional-outbox pattern, and
it costs one extra ~2 ms `INSERT` against a pipeline whose Gemini leg already takes 1–3 s.

This is not hypothetical here. The current code already produces orphans:
`app/services/embedding_service.py:250` upserts the **scene** vector, and the **image** vector only
at `:256-258`. If the image upsert throws, the `except` at `:267` returns an error result and the
scene vector stays in the `scene` namespace forever, unreferenced.

### 1.2 The CSV is not one month of data, and its timestamp column is not the visit time

Profiling all 100 rows:

| Finding | Evidence |
| --- | --- |
| Spans **~5 years**, not 1 month | captures range `2020-10-10` → `2025-07-03`; 74 rows are from 2020 |
| `entry_timestamp` is the **backfill** time, not capture time | disagrees with the true capture time by **>1 day in 74/100** rows; only 31 distinct values across 100 rows, in consecutive-second runs (`2020-11-05 21:33:47/48/49`) |
| The real capture time is **in the filename** | `SELFI_<post_user>-<unix_epoch>-<rand>.png`, matching `SELFI_<post_user>-` in **100/100** rows |
| `date` column is corrupt | 17× `1970-01-01`, 4× `0000-00-00`, 74× the same `2020-10-10` |
| `dealer_id` is not reliable | `0` in **5/100** rows |
| Coordinates are half-missing on some rows | **4 rows** have exactly one of `latitude`/`longitude`, not both |
| 9 columns are **100% empty** | `purpose_of_visit`, `location`, `calling_id`, `action_date`, `action_remarks`, `late_checkin_remarks`, `project_priority_status`, `resp_hotl`, `resp_hosl` |
| `selfieimage_s3` is a clean key | 100/100 unique, single S3 prefix |

Two consequences that change the design:

- **`config.db_order_column = "entry_timestamp"` is paging on the wrong column.** `visit_db.py:196`
  does `ORDER BY entry_timestamp DESC` — so "last 30 days" returns rows *inserted* in the last 30
  days, which for this data is a 2020 backfill. Derive `captured_at` from the filename epoch and
  page on that.
- **Temporal fraud rules must use `captured_at`.** Windowing "same user, same area, same day" on
  `entry_timestamp` would cluster 74 unrelated 2020 visits into one bulk-insert second.

---

## 2. What already exists (do not rebuild it)

| Concern | Today | Verdict |
| --- | --- | --- |
| Vectors | Pinecone `image-embeddings`, 3072-dim, cosine, namespaces `""` (image) + `"scene"` | keep |
| URL log | CSV `image_data/urls.csv` — **and it already ships `CREATE TABLE image_urls`** at `url_record.py:74-95` | promote to MySQL, reuse the DDL |
| Match log | CSV `image_data/matches.csv` — **also ships `CREATE TABLE image_matches`** at `match_record.py:101-138` | promote, reuse the DDL |
| Scene log | CSV `image_data/scenes.csv` — **no DDL, no sanitisation, 55 dynamic `MODEL_FIELDS`** | genuinely new work |
| CRM source | `visit_db.py`, read-only `SELECT` on `dealerhistory`, port 3308 | keep read-only |
| ORM / migrations / pooling / retries | **none** — PyMySQL only, new connection per call | needs adding |

Two things follow. First, **import the existing DDL constants rather than retyping them** — the
type and index choices were already reasoned through, and a second divergent serializer is where
the bug will be. `to_row()` in each record module (`url_record.py:181-202`,
`match_record.py:243-268`) is the canonical value coercion and should stay the only one.

Second, **`visit_db.py` must not become the write connection.** It is a deliberately SELECT-only
account against someone else's schema on a different host and port. The sync tables need their own
database and their own credentials (`SYNC_DB_*`), or you lose the read-only-by-construction
property.

---

## 3. Schema

Six tables in a **new** database (`uzi_image_sync`), separate from the CRM.

The join key throughout is `image_id` = `img-<sha256(bytes)[:32]>` (`image_store.py:50-52`). Note
this is **content-addressed**, which gives you a fraud signal for free: two different URLs that
resolve to the same `image_id` are byte-identical images. `images.url_count > 1` is a reused photo.

```
visits ──┐
         ├──> image_urls ──> images ──┬──> image_vectors  (1 image → 2 vectors)
         │    (the outbox)            └──> image_scenes
         └──────────────────────────> image_matches
```

### 3.1 `images` — one row per distinct set of bytes

```sql
CREATE TABLE images (
  image_id        VARCHAR(128)  NOT NULL,
  content_sha256  CHAR(64)      NOT NULL,
  mime_type       VARCHAR(64)   NOT NULL DEFAULT '',
  size_bytes      INT UNSIGNED  NOT NULL DEFAULT 0,
  dimension       SMALLINT UNSIGNED NOT NULL DEFAULT 0,
  embed_model     VARCHAR(64)   NOT NULL DEFAULT '',
  url_count       INT UNSIGNED  NOT NULL DEFAULT 1,   -- >1 ⇒ same bytes, different URLs
  first_seen_at   DATETIME      NOT NULL,
  last_seen_at    DATETIME      NOT NULL,
  PRIMARY KEY (image_id),
  UNIQUE KEY uq_content (content_sha256),
  KEY idx_url_count (url_count)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
```

This table is what lets you **skip Gemini on a re-run**. There is no existence check on the ingest
path today (`EmbeddingService.exists()` is never called by `ingest_image`), so every re-ingest
re-pays for the embed *and* the vision probe. A `SELECT` here before step 3 of the write protocol
turns that into a no-op.

### 3.2 `image_urls` — the outbox

Take the existing DDL at `url_record.py:74-95` verbatim, and add the outbox columns:

```sql
ALTER TABLE image_urls
  ADD COLUMN sync_state ENUM('pending','embedded','live','failed','skipped')
                        NOT NULL DEFAULT 'pending' AFTER status,
  ADD COLUMN attempts    TINYINT UNSIGNED NOT NULL DEFAULT 0,
  ADD COLUMN last_error  VARCHAR(512)     NOT NULL DEFAULT '',
  ADD COLUMN locked_by   VARCHAR(64)      NULL,
  ADD COLUMN locked_at   DATETIME         NULL,
  ADD COLUMN visit_dh_id BIGINT UNSIGNED  NULL,
  ADD KEY idx_claim (sync_state, locked_at, attempts),
  ADD KEY idx_visit (visit_dh_id);
```

`idx_claim` is the index the reconciler claims work on. `locked_by`/`locked_at` make the claim safe
if you ever run two workers.

### 3.3 `image_vectors` — the Pinecone mirror

The table that makes the whole thing reconcilable. **One row per vector**, so an image with a scene
has two.

```sql
CREATE TABLE image_vectors (
  vector_id       VARCHAR(160) NOT NULL,       -- 'img-<sha32>' or 'img-<sha32>::scene'
  image_id        VARCHAR(128) NOT NULL,
  vector_type     ENUM('image','scene') NOT NULL,
  namespace       VARCHAR(64)  NOT NULL DEFAULT '',
  index_name      VARCHAR(64)  NOT NULL DEFAULT 'image-embeddings',
  dimension       SMALLINT UNSIGNED NOT NULL,
  metadata_sha256 CHAR(64)     NOT NULL DEFAULT '',  -- detects metadata drift
  metadata_bytes  INT UNSIGNED NOT NULL DEFAULT 0,   -- guard vs Pinecone's 40 KB cap
  sync_state      ENUM('pending','live','stale','orphaned','deleted')
                               NOT NULL DEFAULT 'pending',
  attempts        TINYINT UNSIGNED NOT NULL DEFAULT 0,
  last_error      VARCHAR(512) NOT NULL DEFAULT '',
  intent_at       DATETIME     NOT NULL,   -- when MySQL claimed it
  upserted_at     DATETIME     NULL,       -- when Pinecone confirmed
  verified_at     DATETIME     NULL,       -- last reconciler fetch
  PRIMARY KEY (vector_id),
  KEY idx_image (image_id),
  KEY idx_sweep (sync_state, intent_at),
  KEY idx_verify (verified_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
```

`metadata_bytes` is worth carrying: there is **no metadata size check anywhere in the codebase**
today, and `scene_text` + `summary` + all 55 `MODEL_FIELDS` are written onto *both* vectors. That is
the realistic path to a 40 KB Pinecone rejection, and right now it would surface as an opaque
upsert failure.

### 3.4 `image_scenes` — generate it, don't hand-write it

`scene_record.py` builds its column list dynamically from `image_fields.MODEL_FIELDS` (**55 fields**
today). A hardcoded table will drift the moment a question is added. Generate the DDL from the same
list, mirroring the `CREATE_TABLE_SQL` pattern the other two modules already use:

```sql
CREATE TABLE image_scenes (
  image_id    VARCHAR(128) NOT NULL,
  created_at  DATETIME     NULL,
  scene_text  MEDIUMTEXT   NULL,
  summary     TEXT         NULL,
  -- … 55 generated MODEL_FIELDS columns …
  vision_model        VARCHAR(64)   NOT NULL DEFAULT '',
  total_tokens        INT UNSIGNED  NOT NULL DEFAULT 0,
  cost_usd            DECIMAL(16,8) NOT NULL DEFAULT 0,
  PRIMARY KEY (image_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
```

Free-text vision output must be stripped of CR/LF/TAB the way `url_record._flatten` already does
(`url_record.py:140-148`) — `scene_record.py` currently uses a default `csv.DictWriter` with no
sanitisation, so a newline in `summary` breaks any line-per-row loader.

### 3.5 `image_matches` — existing DDL, unchanged

Use `match_record.py:101-138` as-is. Keep its append-only semantics: there is deliberately no
per-row delete (`match_record.py:33-35`), and the sync must not introduce delete-and-replace.

### 3.6 `visits` — the CRM projection

Typed against what the CSV actually contains, not what its headers promise.

```sql
CREATE TABLE visits (
  dh_id            BIGINT UNSIGNED NOT NULL,
  dealer_id        BIGINT UNSIGNED NULL,      -- NULL, not 0 (5% arrive as 0)
  dealer_type      VARCHAR(16)  NOT NULL DEFAULT '',
  post_user        INT UNSIGNED NULL,         -- the employee
  captured_at      DATETIME     NULL,         -- from the filename epoch — authoritative
  entry_timestamp  DATETIME     NULL,         -- CRM insert time — backfill, do not window on it
  latitude         DECIMAL(9,6) NULL,
  longitude        DECIMAL(10,6) NULL,
  visit_call       VARCHAR(8)   NOT NULL DEFAULT '',
  visitpurposeid   SMALLINT UNSIGNED NULL,
  rating           TINYINT UNSIGNED NULL,
  remarks          VARCHAR(512) NOT NULL DEFAULT '',
  selfie_url       VARCHAR(2048) NOT NULL,
  url_sha256       CHAR(64)     NOT NULL,     -- joins to image_urls
  image_id         VARCHAR(128) NOT NULL DEFAULT '',
  synced_at        DATETIME     NOT NULL,
  PRIMARY KEY (dh_id),
  KEY idx_url (url_sha256),
  KEY idx_image (image_id),
  KEY idx_user_time (post_user, captured_at),   -- same_user_same_area
  KEY idx_dealer_time (dealer_id, captured_at), -- cross_user_same_area
  KEY idx_geo (latitude, longitude),
  CONSTRAINT ck_geo_pair CHECK (
    (latitude IS NULL AND longitude IS NULL) OR
    (latitude IS NOT NULL AND longitude IS NOT NULL)
  )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
```

`ck_geo_pair` is there because 4 of 100 sample rows carry exactly one coordinate. A half-pair must
become "no location" rather than a point at latitude *n*, longitude 0 — which is in the Gulf of
Guinea and would quietly pass a distance check against nothing.

Drop the 9 always-empty columns. Add them back if the full table proves otherwise; carrying nine
dead columns through every projection is worse than a later `ALTER`.

`DECIMAL(9,6)`/`(10,6)` gives ~11 cm precision and is exact. The source is a `FLOAT`
(`25.578380584716797` is float noise on `25.57838`), so store the rounded decimal and stop
propagating the noise.

---

## 4. The write protocol

Per image. Steps 1, 4 and 6 are MySQL; step 5 is Pinecone.

```
1. CLAIM        BEGIN
                INSERT INTO image_urls (url_sha256, source_url, sync_state='pending', ...)
                  ON DUPLICATE KEY UPDATE attempts=attempts+1, locked_by=?, locked_at=NOW()
                COMMIT
                                                    ← crash here: nothing happened

2. DEDUP        SELECT image_id FROM images WHERE content_sha256 = ?
                hit → jump to 6 with sync_state='skipped'.  Saves the Gemini spend entirely.

3. EMBED        Gemini embed + vision probe        (1–3 s, the only expensive leg)
                                                    ← crash here: row still 'pending', retried

4. INTENT       BEGIN
                INSERT INTO images        ... ON DUPLICATE KEY UPDATE url_count=url_count+1
                INSERT INTO image_scenes  ...
                INSERT INTO image_vectors (vector_id, sync_state='pending', intent_at=NOW()) ×2
                UPDATE image_urls SET sync_state='embedded'
                COMMIT
                                                    ← crash here: 'pending' vectors, no Pinecone
                                                       writes yet. Reconciler re-upserts. Safe.

5. UPSERT       Pinecone: image vector FIRST, then scene vector
                                                    ← crash here: MySQL already knows both
                                                       vector_ids. Reconciler fetches and heals.

6. CONFIRM      BEGIN
                UPDATE image_vectors SET sync_state='live', upserted_at=NOW() WHERE vector_id IN (?,?)
                UPDATE image_urls    SET sync_state='live', status='success'
                COMMIT
```

Three properties this buys, none of which the current code has:

- **No unreferenced vector is possible.** Every `vector_id` is in MySQL before Pinecone sees it.
- **Every failure is retryable** and self-heals, because failure leaves a `pending` row on the
  `idx_claim` index rather than an untracked side effect.
- **Re-runs are free.** Step 2 is the existence check the ingest path is missing.

Two ordering fixes to make in `embedding_service.py` alongside this:

- Upsert the **image vector before the scene vector** (currently `:250` scene, `:256` image). The
  image vector is the one matches are served from; the scene vector is a re-rank refinement. If only
  one survives a partial failure it should be the one that makes the record findable.
- `PineconeVectorStore.upsert` (`vector_store.py:125-131`) `zip`s `ids`/`embeddings`/`metadatas` and
  will **silently drop vectors** on a length mismatch. Assert equal lengths before the zip.

### Synchronous is correct here — do not add a queue

The Gemini leg is 1–3 s; the MySQL writes are single-digit milliseconds. Inline writes add ~1% to
request latency. Redis/Celery would add an operational component, a second failure domain, and its
own at-least-once semantics to reason about, to optimise a rounding error. The outbox table *is*
the queue, and it is already durable. Revisit only if ingest volume outgrows one process.

What you do need, and do not have: **a connection pool.** `visit_db._connect()` opens and closes per
call (`visit_db.py:235-247`), which is fine for one query per batch and wrong for per-image writes.
Use `DBUtils.PooledDB` over PyMySQL — no ORM required, and it keeps the existing driver.

---

## 5. Reconciliation

The write protocol is the fast path. The reconciler is what makes the guarantee true rather than
merely likely. One job, three sweeps.

| Sweep | Query | Action |
| --- | --- | --- |
| **Stuck intents** | `sync_state='pending' AND intent_at < NOW()-INTERVAL 5 MINUTE` | Pinecone `fetch(vector_id)`. Present → mark `live`. Absent → re-upsert from the stored embedding, or requeue the URL if the embedding was not retained. |
| **Drift** | `COUNT(*) WHERE sync_state='live'` vs `describe_index_stats()` per namespace | Counts diverging means an orphan or a silent drop. Alert; do not auto-delete. |
| **Staleness** | `verified_at < NOW()-INTERVAL 7 DAY`, sampled | Fetch and compare `metadata_sha256`. Mismatch → `stale`, re-upsert metadata. |

Cap `attempts` (5 is reasonable) and route exhausted rows to `failed` with `last_error` set, so a
permanently broken URL — a 404 on S3, an unsupported MIME — stops burning retries and becomes a
visible number instead.

Deletes go the other way round from writes: mark `deleted` in MySQL, remove from Pinecone, then hard
delete the row. A `deleted` row whose vector is still live is a work item; the reverse is an orphan.

---

## 6. Migration path

Ordered so nothing is destructive and each step is independently verifiable.

1. Create `uzi_image_sync` and a **separate** `SYNC_DB_*` account with `SELECT/INSERT/UPDATE` on it
   only. Leave `DB_*` (the CRM reader) untouched.
2. Apply the six tables. `image_urls` and `image_matches` come from the constants already in
   `url_record.py` / `match_record.py`; `image_scenes` is generated from `MODEL_FIELDS`.
3. Backfill from the existing CSVs — `image_data/urls.csv` already loads with the generated
   `LOAD DATA` statement in `image_data/urls_schema.sql`.
4. Backfill `image_vectors` from a Pinecone scan, marking everything `live` with
   `verified_at = NOW()`. This is the point where existing orphans surface; expect some.
5. Add a `MySQLRecordStore` behind the *same* interface the CSV stores expose, and run **dual-write**
   (CSV + MySQL) behind a `sync_db_enabled` flag. The CSVs stay the fallback.
6. Verify counts match across CSV, MySQL and Pinecone. Then flip reads to MySQL, and keep the CSV
   writer one more cycle before removing it.
7. Fix `db_order_column` to page on derived `captured_at`, and re-pull the visit window — the
   current ordering is returning backfill-ordered rows.

---

## 7. Summary of recommendations

| # | Recommendation | Why |
| --- | --- | --- |
| 1 | **MySQL-first, Pinecone-second, confirm-third** — not the reverse | A vector MySQL doesn't know about is unrecoverable; a `pending` row is just a retry |
| 2 | Reuse the DDL already in `url_record.py` / `match_record.py` | Types and indexes were already reasoned through; a second serializer is where bugs live |
| 3 | Add `image_vectors` as an explicit Pinecone mirror | Nothing today can answer "is Pinecone in sync?" |
| 4 | Add a content-hash existence check before embedding | Re-runs currently re-pay Gemini for every already-indexed image |
| 5 | Generate `image_scenes` from `MODEL_FIELDS`, and sanitise free text | 55 dynamic fields; a hardcoded table drifts, and unescaped newlines break the loader |
| 6 | Derive `captured_at` from the filename epoch; keep `entry_timestamp` separate | `entry_timestamp` is backfill time — wrong by >1 day in 74% of sample rows |
| 7 | Separate `SYNC_DB_*` credentials; keep `visit_db.py` read-only | Preserves the read-only-by-construction property on the CRM |
| 8 | Add a connection pool; skip Redis/Celery | Per-image writes need pooling; the outbox table already is the queue |
| 9 | Upsert image vector before scene vector; assert `zip` lengths | Current order orphans scene vectors; `zip` drops silently on mismatch |
| 10 | Store `metadata_bytes`; guard the 40 KB cap | No size check exists, and both vectors carry `scene_text` + `summary` + 55 fields |
