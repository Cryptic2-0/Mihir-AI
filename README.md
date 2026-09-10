# Image Embedding & Match API

Two APIs over Google Gemini multimodal embeddings and a **Pinecone** vector database.

| | Endpoint | Purpose |
| --- | --- | --- |
| **Main API 1** | `POST /api/v1/main/ingest` | Download image **URLs**, embed each one and store it in the vector database |
| **Main API 2** | `POST /api/v1/main/match` | Download the image at a **URL** and return what the database holds that looks like it |

Those two take links and nothing else — see [The main API](#the-main-api--urls-in).
Both keep a PostgreSQL record: every URL ingested, and every match check that has
run.

The finer-grained routes below are the earlier surface, kept while callers
migrate. They still accept a file upload, for a caller that holds bytes rather
than a link:

| | Endpoint | Purpose |
| --- | --- | --- |
| **API 1** | `POST /api/v1/images` | Embed an uploaded image and store it in the vector database |
| **API 2** | `POST /api/v1/match` | Return the most similar stored image, with a link to the uploaded image and a link to the match |

Everything else in the service exists to make those work: the file-serving
route that the links resolve to, plus search, detail, delete and stats.

## How the links work

Pinecone stores vectors and a small metadata document — it cannot hold image
bytes. **And neither does this service.** A returned `url` is the link the image
was ingested from, recorded on the vector as `source_url` and as a row in
`image_urls`, and that link is the copy. There is no file route and no storage
directory: the disk stays flat however many images are ingested.

`url` is therefore `null` for an image with no source link — anything posted as
a file to the older upload routes (`POST /api/v1/images`, `POST /api/v1/match`).
Those still embed and index; they simply have nowhere to point at afterwards. A
link that would 404 is worse than an honest null.

## Architecture

```
app/
  main.py                       App factory, lifespan (index + seed), log redaction
  config.py                     Settings from .env
  api/v1/router.py              Aggregates the v1 routers
  api/v1/links.py               Builds the public image URLs
  api/v1/main_api.py            The two main APIs (URLs only) + the URL and match logs
  api/v1/endpoints/images.py    API 1 + file serving, detail, delete, stats
  api/v1/endpoints/match.py     API 2
  api/v1/endpoints/search.py    Multi-result image/text search
  api/v1/endpoints/scenes.py    Browse and export the recorded scene answers
  core/gemini_client.py         Async httpx client, retries, error sanitising
  core/image_fields.py          The image questionnaire, and the generic schema/coerce machinery
  core/vision_client.py         Scene probe (generateContent): the questionnaire
  core/image_quality.py         Layer 1: the free local look, before the money
  core/comparison.py            Layer 2: the cosine between exactly two, and the three bars
  core/verdict_model.py         Layer 3's questionnaire: what the model is asked to DECIDE
  core/judgement.py             Layer 3: the dossier, and the one call that decides on it
  core/comparison_record.py     The verdict log: one row per PAIR, with the judgement on it
  core/scene_record.py          The scene log: one row per image, the answers verbatim
  core/url_record.py            The URL log: one row per link submitted
  core/match_record.py          The match log: one row per candidate, per check
  core/record_db.py             The PostgreSQL connection all three logs write through
  core/image_fetch.py           Downloads a URL, with SSRF guards on every hop
  core/scene_match.py           Field agreement and the combined score
  core/costing.py               Tokens and dollars per image
  core/vector_store.py          VectorStore interface + PineconeVectorStore + DualVectorStore
  core/vector_store_pg.py       The same vectors in local PostgreSQL, as a backup that searches
  core/image_id.py              How an image is named: the content hash, and what is a valid id
  core/visit_db.py              dealerhistory: the selfie links, and the visits behind them
  core/geo.py                   Haversine, and the bounding box the fraud filter uses
  core/uploads.py               Size/resolution validation, metadata sanitising
  core/seed.py                  Seeds the bundled sample image on first boot
  services/embedding_service.py Orchestrates embed -> store -> index -> match
  models/schemas.py             Request/response models
  assets/sample.png             Bundled seed image
```

## Where the data lives

**Nothing is stored in only one place, and `image_id` joins all of it. The image
bytes themselves stay at the URL they came from.**

| Where | Keyed by | What | Used for |
| --- | --- | --- | --- |
| Pinecone, default namespace | `image_id` | 1536-float image vector **+ the whole ingest record** as metadata | "what else looks like this", and answering a hit without a second lookup |
| Pinecone, `scene` namespace, id `{image_id}::scene` | `image_id` | 1536-float vector of the description | "what else *is* this" |
| PostgreSQL `uzi_image_analysis.image_urls` | the **URL** | The link, the outcome, size, tokens and cost | joining to the source system, chasing dead links |
| PostgreSQL `uzi_image_analysis.image_matches` | `match_row_id` | One row per candidate of every match check | proving what was compared, and what was answered |
| PostgreSQL `uzi_image_analysis.image_scenes` | `image_id` | Every scene answer verbatim, plus tokens and cost | reading, exporting, auditing, field-level comparison |
| PostgreSQL `uzi_image_analysis.image_comparisons` | the **pair**, sorted | One row per pair of photographs a reviewer compared and recorded | the Verdict screen; proving what a *person* decided, not what the service computed |
| PostgreSQL `uzi_image_analysis.image_vectors` | `(namespace, image_id)` | The **same vectors again**, as little-endian float32 | surviving the loss of the Pinecone index |
| PostgreSQL `uzi_image_analysis.image_intake` | `intake_id` | One row per **intake check** — the verdict, the rules tripped, the model's answers and the free local measurements | deciding whether a photograph may enter at all, and re-fitting the rules that decided it |

### Both copies of every vector

Pinecone holds the corpus the service searches. It was also the only place the
vectors existed — an index deleted, a free tier lapsed or a project that changes
hands took all 59,000 embeddings with it, and the only way back was to pay Gemini
to produce them again, about **$167** at the measured $0.002828 an image.

`VECTOR_BACKEND=both` closes that. Every upsert writes Pinecone *and*
`image_vectors` in the same call; searches still read Pinecone
(`VECTOR_READ_BACKEND`), because its index answers in milliseconds where the
local backend scans. A mirror write that fails is logged and the ingest
continues — the image is indexed, and only the backup is behind — unless
`VECTOR_MIRROR_STRICT=true`.

**The mirror is a working store, not a dump.** `VECTOR_BACKEND=postgres` runs the
whole service against it with no Pinecone account at all. Its search is an exact
scan of the namespace at ~1s per 100,000 vectors: `pgvector` is not installed on
the target server, so `app/core/vector_store_pg.py` reads the namespace in
batches of `VECTOR_SCAN_BATCH` and takes the dot product in numpy. Every stored
vector is unit length, so that dot product *is* the cosine similarity — the
answer is exact, and cannot miss a neighbour the way an ANN index can. Installing
`pgvector` later is an `ALTER TABLE`, not a re-ingest.

Storage is 4 bytes a dimension: 6,144 bytes a row at `EMBEDDING_DIMENSION=1536`,
so 59,000 images are ~350 MiB per namespace.

**Turning it on does not backfill.** Vectors written before the mirror existed
are only in Pinecone. Copy them across once, and check the copy afterwards:

```bash
python -m scripts.mirror_vectors            # copy what is missing
python -m scripts.mirror_vectors --verify   # compare value by value, write nothing
```

`--verify` exits non-zero when the two disagree, and names the first differing
value of each vector that does. Nothing is ever deleted from the mirror: a vector
Pinecone no longer has is reported and left, because "Pinecone lost it" and
"Pinecone never had it" look identical from here and only one is a reason to
discard a backup.

### The vector is a complete record, not a pointer

The image vector's metadata carries everything the ingest knew: `source_url`,
`ingested_at`, `mime_type`, `content_sha256`, `size_bytes`, `dimensions`, the
eight scene answers, `scene_text`, the four token counts and `cost_usd`. So
**a match hit is answerable from Pinecone
alone** — drop the record database, or point a different deployment at the same
index, and `ingest` and `scene` still come back on every candidate.

The logs are not a dependency of that; they are the same data by the other
route. They are what you join, filter and aggregate in SQL. Where both have a
value the log wins (its `summary` is untruncated); where only one does,
whichever has it answers.

`image_urls` is keyed by the URL, not the image: two links to the same picture
are two rows sharing one `image_id`, and a link that would not download has a
row with no `image_id` at all — which is the row worth having.

`image_matches` is the other direction: a match writes nothing to Pinecone, so
without it a check leaves no trace. See [the match log](#the-match-log).

## Setup

```bash
python -m venv venv
venv\Scripts\activate          # source venv/bin/activate on Linux/macOS
pip install -r requirements.txt

copy .env.example .env         # cp on Linux/macOS
# then set GEMINI_API_KEY and PINECONE_API_KEY
uvicorn app.main:app --reload
```

Interactive docs: <http://127.0.0.1:8000/docs>

On startup the app creates the Pinecone index if it is missing (serverless,
`dimension=1536`, `metric=cosine`) and seeds `app/assets/sample.png` as
`sample-default`, so the database is never empty. Both steps are safe to repeat
and neither will stop the app booting if it fails.

## Configuration

| Variable | Default | Notes |
| --- | --- | --- |
| `GEMINI_API_KEY` | *(required)* | |
| `GEMINI_EMBEDDING_MODEL` | `gemini-embedding-2` | **Must be multimodal.** `gemini-embedding-001` is text-only and returns `400 The text content is empty` for images. |
| `EMBEDDING_DIMENSION` | `1536` | Must match the Pinecone index. `3072` is the model's native width; smaller values are MRL prefixes requested through `outputDimensionality` and re-normalised client-side. Changing it invalidates every stored vector — see [Changing the embedding dimension](#changing-the-embedding-dimension). |
| `VECTOR_BACKEND` | `pinecone` | `pinecone`, `postgres`, or `both` — every vector written to each in one call. See [Both copies of every vector](#both-copies-of-every-vector) |
| `VECTOR_READ_BACKEND` | `pinecone` | Which one answers a search when both are written. Fixed, not whichever-replies-first: two copies that disagree must show up as a disagreement |
| `VECTOR_MIRROR_STRICT` | `false` | Whether a failed mirror write fails the ingest. Off, it is logged and `scripts/mirror_vectors.py` fills the hole later |
| `VECTOR_SCAN_BATCH` | `2000` | Rows per batch when the PostgreSQL backend scans to search. Bounds memory: 2,000 × 1,536 float32 is 12 MiB |
| `PINECONE_API_KEY` | *(required)* | Except with `VECTOR_BACKEND=postgres`, which uses no Pinecone at all |
| `PINECONE_INDEX` | `image-embeddings` | |
| `PINECONE_CLOUD` / `PINECONE_REGION` | `aws` / `us-east-1` | Used only when creating the index |
| `PINECONE_CREATE_INDEX` | `true` | Create the index if absent |
| `PINECONE_NAMESPACE` | `""` | Optional namespace. The only one there is — the retired `scene` namespace is emptied by `python -m scripts.drop_scene_vectors` |
| `SCENE_ANALYSIS_ENABLED` | `true` | Run the vision probe on every ingest |
| `GEMINI_VISION_MODEL` | `gemini-2.5-flash` | Availability is per key — see below |
| `SCENE_THINKING` | `0` | Thought tokens bill at the output rate. A number is Gemini 2.5's `thinkingBudget`, a word is Gemini 3.x's `thinkingLevel`, blank sends neither |
| `SCENE_LOG_ENABLED` | `true` | Write the readable row per image to `image_scenes` (`SCENE_CSV_ENABLED` still read) |
| `RECORD_DB_HOST` | `""` | The PostgreSQL holding all three logs. **Blank means no log at all** — there is no second backend |
| `RECORD_DB_PORT` | `5432` | |
| `RECORD_DB_USER` / `RECORD_DB_PASSWORD` | `""` | The role `scripts/postgres_init.sql` creates |
| `RECORD_DB_NAME` | `uzi_image_analysis` | Not the visit database — see `DB_*` below |
| `RECORD_DB_POOL_SIZE` | `5` | Connections kept open, so a run does not pay a handshake per row |
| `URL_LOG_ENABLED` | `true` | Log every URL sent to `/main/ingest`, successes and dead links alike (`URL_CSV_ENABLED` still read) |
| `MATCH_LOG_ENABLED` | `true` | Log every `/main/match` check — one row per candidate, misses included (`MATCH_CSV_ENABLED` still read) |
| `IMAGE_FETCH_ALLOWED_HOSTS` | `""` | Comma-separated host suffixes the server will fetch from. **Set this in production** |
| `IMAGE_FETCH_BLOCK_PRIVATE` | `true` | Refuse URLs resolving to loopback, RFC1918, link-local or metadata addresses |
| `IMAGE_FETCH_TIMEOUT_SECONDS` | `30` | Per-download timeout |
| `IMAGE_FETCH_MAX_REDIRECTS` | `3` | Each hop is re-checked against the guards above |
| `MATCH_COMPARE_SCENE` | `true` | `/match` also compares the scene answers. **One extra `generateContent` per check** |
| `MATCH_SCENE_WEIGHT` | `0.2` | How much the field agreement counts in the combined score, which sets the display **order** only. `0` = image-only ranking |
| `MATCH_PRIMARY_THRESHOLD` | `0.90` | The bar a candidate must clear to be reported as *the* match. Read against the **image** score, and against candidates that are not the query's own copy |
| `PRICE_VISION_INPUT_PER_M` | `0.30` | USD per million tokens, used to cost each image |
| `PRICE_VISION_OUTPUT_PER_M` | `2.50` | Thought tokens bill at this rate too |
| `PRICE_EMBED_PER_M` | `0.15` | |
| `PUBLIC_BASE_URL` | *(unset)* | Set behind a proxy; otherwise links use the request host |
| `SEED_SAMPLE_IMAGE` | `true` | Seed the bundled sample on startup |
| `MAX_UPLOAD_BYTES` | `10485760` | Enforced while streaming |
| `MAX_IMAGE_DIMENSION` | `3000` | Rejects images beyond 3000×3000 |
| `MAX_BATCH_SIZE` | `25` | There is no concurrency *setting*: every batch path runs one image at a time. The one exception is a per-request parameter — `concurrency` on [the area search](#the-area-search) |
| `DB_DETAIL_MAX_URLS` | `64` | Caps the `IN (…)` list of the match-time visit lookup |
| `DB_DETAIL_CACHE_SIZE` | `5000` | How many visit rows to remember. Load-bearing: `selfieimage_s3` has no index, so each lookup is a ~4s scan of 3.3M rows |
| `AREA_MAX_RADIUS_M` | `25000` | Ceiling on the area search's radius. Past it a bounding box stops narrowing anything — a degree of latitude is 111 km |
| `AREA_BOX_MAX_ROWS` | `5000` | Ceiling on the rows that box may return, applied in SQL, so a radius typed with an extra zero cannot drag a hundred thousand rows back |
| `SITE_CLUSTER_RADIUS_M` | `150` | How far apart two visits can be and still be one site. Single-linkage, so it is the *join* distance, not a site's diameter — see [Construction progress](#construction-progress) |
| `SITE_RECENCY_HALF_LIFE_DAYS` | `30` | Half-life of a photograph as evidence of the current stage, measured back from the newest photograph *of that site*, not from today. `0` turns the decay off |
| `SITE_CLUSTER_MAX_VISITS` | `2000` | Bound on the O(n²) clustering. When it bites the most recent visits are kept and the answer says it was capped |
| `PROGRESS_MAX_DEALERS` | `25` | How many accounts one `/progress/dealers` request may ask about. Each is a lookup into the CRM's production MySQL |
| `STAGE_COMPLETION_PCT` | *(blank)* | `stage=percent` pairs. **Blank on purpose:** what a stage is worth as a percentage of a finished building is a commercial judgement nobody has made, so `completion_pct` reports null rather than a figure invented in this codebase |
| `BRAND_ROLLUP_MAX_GROUPS` | `20000` | Cap on the brand rollup's `GROUP BY`. When it bites the answer sets `truncated` instead of reporting a short total as a complete one |
| `COMPARISON_SAME_THRESHOLD` | `0.95` | At or above it, two photographs are the same one. `FRAUD_DUPLICATE_THRESHOLD`'s number, as its own setting — see [Side by side](#side-by-side-and-the-verdict-screen) |
| `COMPARISON_PLACE_THRESHOLD` | `0.90` | At or above it, the same place. `MATCH_PRIMARY_THRESHOLD`'s number |
| `COMPARISON_CLOSE_THRESHOLD` | `0.75` | At or above it, worth a second look. The line the Side by side screen already drew in its own code |
| `COMPARISON_PAGE_MAX` | `200` | How many saved verdicts one page may ask for. Every row draws two photographs from S3 |
| `SSL_CA_BUNDLE` | *(unset)* | PEM bundle for a TLS-inspecting corporate proxy |
| `SSL_VERIFY` | `true` | Last resort only — see [Corporate networks](#corporate-networks) |
| `LOG_LEVEL` | `INFO` | |

### Changing the embedding dimension

`gemini-embedding-2` emits 3072 floats. The model is Matryoshka-trained, so the
leading floats carry most of the signal and a shorter vector is a *prefix* of
the full one, not a different embedding. `EMBEDDING_DIMENSION` is sent as
`outputDimensionality` on every `embedContent` call, and the client
re-normalises what comes back — only the full-width vector arrives unit-length,
and a prefix of a unit vector is shorter than unit. Skipping that step leaves
cosine scores compressed by a per-image amount, which quietly moves every
duplicate threshold.

The default is 1536: half the storage for a published ~0.06% retrieval drop
(68.20 → 68.16 MTEB mean on `embedding-001`). At a million images the index
falls from 11.8 GiB to 6.1 GiB.

| Dimension | Bytes/vector (+400 B metadata) | 1M images |
| --- | --- | --- |
| 3072 | 12,688 | 11.8 GiB |
| **1536** | **6,544** | **6.1 GiB** |
| 1024 | 4,496 | 4.2 GiB |
| 768 | 3,472 | 3.2 GiB |

**A change invalidates every stored vector.** Pinecone indexes are fixed-width,
so `_ensure_index` refuses to open one whose dimension disagrees rather than
writing vectors that cannot be compared. Point `PINECONE_INDEX` at a new index
and re-ingest, or truncate-and-renormalise the existing vectors offline and
upsert them into the new index — the prefix relationship means that second path
needs no new `embedContent` calls and costs nothing at Gemini.

Do not mix widths in one index: a query vector and a stored vector of different
lengths do not merely score badly, they cannot be scored at all.

## The main API — URLs in

`POST /api/v1/main/ingest` and `POST /api/v1/main/match` take **image URLs and
nothing else**. There is no file field on either: the calling system already
holds S3 links to the visit selfies, and passing the link means the URL itself
becomes part of the record — which is the one thing neither Pinecone nor
`image_scenes` is keyed by, and the first thing an auditor asks for. Callers that
only have bytes use the older `POST /api/v1/images` and `POST /api/v1/match`,
which still accept an upload.

### Ingest

| Field | Notes |
| --- | --- |
| `urls` | One URL or many — a JSON array, or URLs separated by commas, spaces or newlines. Max `MAX_BATCH_SIZE` (25). |
| `image_ids` | Optional comma-separated ids, one per URL, in order. Blank means "generate one" — a content hash, so the same picture arriving from two links is stored once. |
| `metadata` | Optional JSON object, applied to every image in the request. `source_url` is added per item automatically. |

```bash
curl -X POST http://127.0.0.1:8000/api/v1/main/ingest \
  -F "urls=https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_4110-1782879050-9501.png" \
  -F 'metadata={"dealer_id":"D-9"}'
```

Each URL is downloaded, embedded, read by the vision probe, and the one vector
written to Pinecone with the probe's answers on its metadata. One bad item does
not fail the request: every URL gets its own `results` entry with `status` `"success"` or
`"error"`, in the order submitted, each carrying the `source_url` it came from.

**The bytes are not kept, and there is no setting that changes that.** The image
was fetched from a URL that is now recorded on the vector and in the log, so a
second copy on this disk earns nothing and grows without bound — `url` on each
result is that same link.

### The URL log

Every URL sent to `/main/ingest` becomes a row in `image_urls`, keyed by the
URL, with `image_id` as the join back to the vectors and to `image_scenes`. Dead
links get a row too, with the reason in `message`.

| Route | Returns |
| --- | --- |
| `GET /api/v1/main/urls` | The log as JSON, with `?status=error`, `?image_id=`, `limit`/`offset` |

Every filter and the window are pushed into SQL, so a page of fifty is a query
for fifty rows rather than a read of the whole table.

Re-submitting a link updates its row (`INSERT ... ON CONFLICT ... DO UPDATE`)
rather than adding a second one: the key is `SHA-256(url)`, because 2,048
characters is past what a B-tree index will take as a key.

### Setting the record database up

`scripts/postgres_init.sql` creates the database, the role, all three tables and
the `_test` database the record tests want. Run it as a superuser on the target
server, substituting the password rather than committing it:

```bash
sed 's/__DB_PASSWORD__/'"$UZI_DB_PASSWORD"'/' scripts/postgres_init.sql \
  | psql -h <host> -p <port> -U postgres -v ON_ERROR_STOP=1
```

The file also carries the commented-out `\copy` that backfills the CSVs these
logs used to be — `image_data/urls.csv`, `image_data/matches.csv` and
`image_data/scenes.csv`. Each lands in a scratch table first and is folded in
with an `ON CONFLICT`, because `\copy` has no upsert of its own.

**None of those three files exists any more.** `matches.csv` never did (the
match log was a database by the time it was first written); the other two were
deleted on 2026-09-09 once they were proved contained in
`image_data/record_db_20260821-140724.sql`. An install that wants the history
restores that dump instead — it is a `pg_dump` data-only dump of the same four
tables, so it needs no scratch table and no `ON CONFLICT` at all. The `\copy`
block below is kept as the record of how the fold-in worked, not as a runnable
path.

The application will also create any of the three tables itself if it is missing
(`RecordDatabase.ensure_table`), so a fresh install starts working before anyone
runs the migration. The migration is still the authority: it creates the
databases and the role, and `tests/test_record_db.py` fails if it and the record
modules ever disagree about a column.

### No server means no log

PostgreSQL or nothing. A blank `RECORD_DB_HOST` means *no log at all* — every
check runs, answers, and is forgotten, with `match_id` coming back null.
`app/main.py` warns about it at startup rather than letting it pass unremarked,
and `record_db_enabled()` is how every reader tells the difference between "no
rows" and "no store".

There was a SQLite fallback here, translating the stores' PostgreSQL into
SQLite's dialect so an install with no server still kept its logs. It has been
removed. It worked, and the reason it went is not that it didn't: a second
dialect is a second schema to keep in step, and when the two drift the symptom
is a log that is subtly the wrong shape rather than an error anyone notices.
There is one store now, and it is the one the service is actually deployed
against.

Two consequences worth stating plainly:

* **The tests skip without a server.** `tests/conftest.py`'s `record_db` fixture
  yields None, `record_tables` skips, and the log assertions do not run. Start
  the container (`docker compose up -d`) before a run that is meant to cover
  them.
* **`VECTOR_BACKEND=postgres` and `both` now require `RECORD_DB_HOST`.**
  `image_vectors` is a table in the same database. The settings validator
  refuses the combination at startup instead of failing on the first embed.

Rows written by the old fallback were carried over, and the fallback files were
deleted on 2026-09-09. Containment was proved first, not assumed: every
`image_urls` key and every `image_matches` id in `records.sqlite3`, and every id
in `urls.csv` and `scenes.csv`, is present in
`image_data/record_db_20260821-140724.sql` — **0 missing on all four** — and the
sqlite column sets matched that dump's `COPY` headers exactly, 30 and 15, with
nothing only in sqlite.

That dump is therefore the only local copy of the pre-2026-08-27 rows, including
the paid `image_vectors`. It is the last thing in `image_data/` anyone should
delete. `scripts/migrate_to_postgres.py` still reads the three removed paths and
now has no inputs on disk.

### Match

`POST /api/v1/main/match` takes a single `url` and **adds nothing to the
corpus** — the query's embedding and scene answers live only for the request. It
returns `primary_match` only when the top candidate clears `threshold` (0.90 by
default); below the bar it says so and lists every candidate as an alternative
instead.

Every candidate comes back with the ingest that put it there, read off the
vector's own metadata — no CSV lookup, no second query, nothing that needs a
local file to still exist:

```jsonc
"primary_match": {
  "image_id": "img-8ada64da1eb4e08d93a0813d255b6ae9",
  "url": "https://ssilcrmimage.s3.../SELFI_4110-1782879050-9501.png",
  "score": 0.9634,
  "ingest": {
    "ingested_at": "2026-08-05 08:45:58",     // SQL TIMESTAMP literal
    "source_url": "https://ssilcrmimage.s3.../SELFI_4110-1782879050-9501.png",
    "mime_type": "image/png",
    "content_sha256": "8ada64da1eb4e08d93a0813d255b6ae9",
    "size_bytes": 24447,
    "dimensions": 1536,
    "scene_status": "success",
    "vision_model": "gemini-2.5-flash",
    "usage": { "total_tokens": 1262, "cost_usd": 0.00059175 }
  },
  "scene": { /* the eight answers, scene_text, recorded */ },
  "comparison": { /* image_score, agreement, combined_score */ }
}
```

The response also carries a `match_id` — the key of this check in the match log.

#### A link already checked is not checked again

The URL is looked up in the match log **before anything is downloaded** — one
indexed lookup on `query_url_sha256`. A usable hit comes straight back with
`from_record: true` and `checked_at`, having spent nothing: no fetch, no image
embed, no vision call, and no second row in the log.

*Usable* is the whole of it. The recorded check is reused only when it ran at the
same `threshold`, under the same `filter_metadata`, having considered at least as
many `alternatives` — **and, if it found nothing, only while the corpus is still
the size it was.**

That last condition is the one that matters. A check that found nothing found
nothing *in the corpus as it then stood*; serving that answer again after more
images have been indexed would report a picture as clean because it was clean
last week, which is precisely the fraud this service exists to catch. A recorded
**match** is exempt and is always reused — the image it matched is still indexed,
and the score between two fixed vectors does not move.

```bash
# forces a fresh check
curl -X POST http://localhost:8000/api/v1/main/match \
  -F url=https://…/SELFI_4110.png -F reuse_recorded=false
```

`index_query=true` overrides reuse outright: indexing is a write, and no recorded
answer performed it.

### Checking a whole window: `POST /api/v1/main/db/check`

The batch form of the match, and the mirror of `POST /main/db/ingest`. It takes
the **same window** over `dealerhistory.selfieimage_s3` — `date_from`, `date_to`,
`post_user`, `limit`, `max_cost` — reads the newest links, and runs the
single-image check over each one, **one at a time**. It is the same code path as `/main/match`
per link, so the threshold, the scene re-rank and the log row cannot drift from
the single-image answer.

```bash
curl -X POST http://localhost:8000/api/v1/main/db/check \
  -F date_from=2026-08-10 -F date_to=2026-08-17 \
  -F limit=100 -F max_cost=0.25 -F threshold=0.90 \
  -F index=true
```

**Checked first, then written — and the two writes are on different schedules.**

| What | When it is written | Switch |
| --- | --- | --- |
| The Pinecone vectors, and the URL-log row | After **that image's own search** | `index`, defaults to on |
| The match log row | After the run has also been compared against itself | `MATCH_LOG_ENABLED` |

The vectors come *after* the search rather than before it, because an image
indexed first comes back as its own nearest neighbour at 1.0 and pushes every
real candidate one place down the list. The log is last because a row written
before the batch pass would record a verdict that was then overturned. The image
bytes are written nowhere: the S3 link they came from is the copy.

Indexing is what makes the check **cumulative**: an image nothing was ever
compared against leaves the corpus empty, so every later window comes back clean
too. It costs a second reading of each image — `GET /main/db/links?index=true`
prices it that way, and the `max_cost` ceiling enforces the same arithmetic. Pass
`index=false` for a pure read that adds nothing.

`total_indexed` and `total_index_failed` on the response are the counts, and
`indexed` on each row is the per-image answer.

**Two comparisons, not one.** Each image is checked against the corpus, and then
the run is checked against itself. The second is the point: a check indexes
nothing, so *no image in the window is in the corpus while the window is being
checked* — one photograph submitted for two visits in the same week would come
back clean twice over. `matched_in` on each row says which comparison found it:

| `matched_in` | Means |
| --- | --- |
| `corpus` | Already indexed, from some earlier run |
| `batch` | Another link in **this** run, submitted earlier. The newer submission is flagged, against the oldest link it matches; the original is never flagged for having been reused later |

Both go through the same threshold and the same log row, ranked as one list — a
sibling at 0.97 outranks a corpus hit at 0.93 and vice versa. The pass runs after
every image is embedded, over the list as the database returned it, so the
verdicts do not depend on the order the embeddings arrived in. It reuses the
embeddings already computed
for the corpus search, so it costs no extra model call — only O(n²) cosine in
Python at ~270µs a pair: ~1.4s at the default `limit=100`, against model calls
that take minutes for the same window. `BATCH_COMPARE_MAX` (2000) is the ceiling
past which it is skipped, and `batch_compared: false` then says so — *"we did not
look"* must never read as *"we looked and found nothing"*.

**A repeated URL is ignored, not re-checked.** The same link twice in one window,
or a link already in `image_urls`, comes back as `status: "skipped"` and costs
nothing — no fetch, no embedding, no vision call — because the same URL is the
same picture and it is already in the corpus. The URL log is asked once for the
whole list before anything is dispatched. Pass `skip_seen=false` to check a known
link anyway.

| Field | Means |
| --- | --- |
| `total_checked` | Links actually read and compared |
| `total_flagged` | Of those, how many were already submitted at or above `threshold` |
| `total_in_corpus` | Flagged against an image the corpus already holds |
| `total_batch_duplicates` | Flagged against another link in the same run |
| `total_clear` | How many matched nothing |
| `batch_compared` | Whether the run was compared against itself at all |
| `duplicates_ignored` | Links skipped as repeats; nothing was spent on them |
| `skipped` / `stopped_early` | What the `max_cost` ceiling would not admit |
| `match_ids` | Every check this run wrote to the match log |

`match_ids` is the run's handle on the log: `GET /main/matches?match_id=` returns
every candidate a single one of them considered. That is what scopes the Fraud
results screen to one run rather than to the whole log.

The estimate comes from the ingest pricing (`GET /main/db/links`), which is the
closest honest number — the same vision probe and image embed, plus a
scene-comparison embed, minus the upsert. `usage` on the response is measured.

### The match log

A match is a read, so Pinecone records nothing about it. `image_matches` is the
record: **one row per candidate considered**, sharing a `match_id`, ordered by
`candidate_rank` (0 first), with `is_primary` marking the one that was reported
as the match. A check that found nothing writes a row too — an empty corpus or
an over-tight filter is an answer, and the one most worth being able to prove
later.

| Route | Returns |
| --- | --- |
| `GET /api/v1/main/matches` | The log as JSON, with `?match_id=`, `?candidate_image_id=`, `?verdict=no_match`, `?primary_only=true`, `limit`/`offset` |

Newest check first, ranks ascending within it; every filter is pushed into SQL.
The two tables join on `image_id`, which is the point of both:

```sql
SELECT m.checked_at, m.query_url, m.image_score, u.source_url AS matched_source
FROM image_matches m
JOIN image_urls u ON u.image_id = m.candidate_image_id
WHERE m.is_primary = 1 AND m.image_score >= 0.90
ORDER BY m.checked_at DESC;
```

Deleting an image leaves its match history alone: a check that ran, ran, and the
row records what the corpus held at the time. Only `DELETE /api/v1/images?confirm=DELETE`
clears the log, and it reports `deleted_match_records` when it does.

One column name to note: `candidate_rank`, not `rank` — `rank` is reserved for
the window function, and an unquoted column of that name fails to create.

## API 1 — ingest

`POST /api/v1/images` (multipart)

| Field | Notes |
| --- | --- |
| `file` | `image/*`, ≤10 MB, ≤3000×3000, must decode as an image |
| `image_id` | Optional. Blank means "generate one" — a content hash, so re-uploads deduplicate. Letters, digits, `_` and `-` only (ids become filenames). |
| `metadata` | Optional JSON object. Nested values are JSON-encoded; `null`s dropped. |

```bash
curl -X POST http://127.0.0.1:8000/api/v1/images \
  -F "file=@invoice.jpg;type=image/jpeg" \
  -F "image_id=invoice-001" \
  -F 'metadata={"source":"upload"}'
```

```json
{
  "results": [{
    "image_id": "invoice-001",
    "status": "success",
    "message": null,
    "dimensions": 1536,
    "url": null,                               // an upload has no source link
    "scene": {
      "status": "success",
      "people_count": 2,
      "scene": "Building Construction",
      "construction_state": "Structural Framing",
      "summary": "An active building construction site where structural framing is in progress.",
      "equipment": [],
      "materials": ["bricks", "concrete", "rebar", "sand"],
      "activity_level": "Moderate",
      "ppe_observed": "No",
      "model": "gemini-2.5-flash",
      "recorded": true,
      "message": null
    },
    "usage": {
      "vision_input_tokens": 803,
      "vision_output_tokens": 107,
      "vision_thought_tokens": 0,
      "image_embed_tokens": 258,
      "total_tokens": 1168,
      "cost_usd": 0.00053,
      "estimated": true
    }
  }],
  "total_processed": 1,
  "total_failed": 0,
  "usage": { "total_tokens": 1168, "cost_usd": 0.00053, "estimated": true }
}
```

`recorded` says the answers reached the CSV; `indexed` says they reached the
`scene` namespace. `usage` is per image, and `EmbedResponse.usage` is the batch
total — see [Cost](#cost) for what `estimated` means.

`POST /api/v1/images/batch` takes repeated `files` plus optional
comma-separated `image_ids` (max 25). Files are validated up front then
embedded concurrently; per-file failures are reported in place.

## Scene analysis

Every ingest makes two upstream calls, concurrently:

| Call | Endpoint | Produces |
| --- | --- | --- |
| Embedding | `gemini-embedding-2:embedContent` | The 1536-float image vector |
| Scene probe | `gemini-2.5-flash:generateContent` | The construction questionnaire below |

The probe answers eight questions about the site in one call:

| Field | Type | Values |
| --- | --- | --- |
| `people_count` | integer | Only people the model can confidently identify |
| `scene` | enum | Construction Site, Road Construction, Building Construction, Demolition, Industrial Site, Residential Area, Urban Street, Warehouse, Other |
| `construction_state` | enum | Site Preparation, Excavation, Foundation Work, Structural Framing, Concrete Work, Masonry, Roofing, Interior Work, Finishing, Road Paving, Utility Installation, Heavy Earthwork, Material Storage, Equipment Idle, Completed Construction, Unknown |
| `summary` | string | One or two sentences on what is happening |
| `equipment` / `materials` | string list | Major visible items, deduplicated, capped at 15 |
| `activity_level` | enum | None, Low, Moderate, High |
| `ppe_observed` | enum | Yes, Partially, No, Cannot Determine |

The four label fields are declared as `enum` in the response schema, so the
model cannot return a near-miss like "Building construction" that then misses an
exact-match Pinecone filter. `_one_of` snaps anything unexpected back onto the
allowed set anyway.

They are separate calls because **`embedContent` has no instruction channel**.
A text part placed next to the image is embedded, not obeyed: both parts are
billed as input and fused into one vector. Measured, that lands at cosine 0.75
against the image's own vector — below the 0.95 duplicate threshold, so the
same photo would stop matching itself. Anything the pipeline needs to *know*
about a picture has to come from `generateContent`.

All eight questions ride in one probe call, because the image is re-billed on
every call. Splitting them costs the image tokens again for the same answers.

The answers are then flattened into one paragraph (`Scene: … Construction state:
… People visible: 2 people. …`), embedded, and written to the
**`scene` namespace**, keyed `{image_id}::scene`. A separate
namespace because these are text vectors — in the image namespace they would
appear in every image search and be scored against thresholds calibrated on
image-to-image similarity. `:` cannot occur in a valid image id, so the key can
never collide with a real one. The scene row carries the image's metadata, so a
scene search can still be filtered by user, dealer or location.

The probe is never load-bearing. If it fails — the free tier rate-limits
`generateContent` hard enough that 9 rapid calls tripped a 429 — the image is
still embedded, stored and indexed, and `scene.status` reports `error`.

### The scene record (`image_scenes`)

The same answers are also written to `image_scenes`, one row per image, keyed by
the same `image_id` the vectors use. Not a duplicate for its own
sake — the vector answers *which* images and cannot be read; the row is the
answer itself:

| Columns | |
| --- | --- |
| `image_id`, `created_at` | The join key, and when it was written |
| the eight answers | `people_count`, `scene`, `construction_state`, `summary`, `equipment`, `materials`, `activity_level`, `ppe_observed` |
| `scene_text` | The answers as one paragraph, for reading and export |
| `vision_model` and four token columns | What answered, and what it spent |
| `total_tokens`, `cost_usd` | Per image |
| `filename`, `mime_type`, `content_sha256` | The file it came from |

`equipment` and `materials` are joined with `; ` rather than `, ` — the model
writes items like `excavator, tracked`, and a comma join would split one item
into two on the way back in.

The file is an **append log with last-write-wins on read**, not a rewrite per
row: re-writing 59,000 rows on every ingest would make ingestion O(n). Deletes
compact it, because those are rare and correctness matters more there than
speed. Re-ingesting an image appends a new row and the old one stops counting.

Writing it is best effort and happens last: a disk that will not take a row is
not a reason to fail an ingest whose vectors are already in. `scene.recorded`
reports whether it landed.

```bash
GET /api/v1/scenes?limit=50&scene=Building%20Construction   # browse, filter, page
GET /api/v1/scenes/{image_id}                               # one row
GET /api/v1/scenes/export.csv                               # download the file
```

Filtering happens over the local rows, not in Pinecone — "what is in my corpus"
costs nothing to answer from a CSV and costs query units to answer from an index.

`GET /api/v1/stats` reports `total_scene_records` alongside
`total_embeddings`. **A gap between them means one side of an ingest failed to
write** — a probe that never answered, or a database that could not be reached.

### Choosing the vision model

`gemini-2.5-flash` is the default and the only one this questionnaire has been
measured on. Two things to know before changing it:

- **Model availability is per key.** `gemini-2.5-flash` returned
  `404 … no longer available to new users` on a freshly-created key, while
  answering normally on an upgraded one. `models` lists it either way, so the
  listing is not proof it can be called.
- **The thinking field changed name.** Gemini 2.5 takes `thinkingBudget` (an
  integer); Gemini 3.x rejects it with `400 Request contains an invalid argument`
  and wants `thinkingLevel` instead. `SCENE_THINKING` covers both: a number is
  sent as a budget, a word as a level, blank sends neither.

Two live failure modes are worth knowing, and both are already handled:

- **`503 … experiencing high demand`.** Seen repeatedly on
  `gemini-3.5-flash-lite` minutes after the same model answered in 1.7 s. 503 is
  retried with backoff; past that the ingest still succeeds with
  `scene.status = "error"`.
- **Degenerate repeat loops.** `gemini-3.5-flash` once burned 10,366 tokens
  emitting its own reasoning into a string array — 700+ entries — while still
  returning `finishReason: STOP`. `equipment` and `materials` are therefore
  deduplicated, truncated to 60 characters and capped at 15 items.

### The quality gate — before the probe, for nothing

The questionnaire answers `image_quality`, `exposure` and `image_usable` — but
it answers them *from* `generateContent`, the call that costs the money. They
describe the spend; they do not prevent it. A photograph of a pocket is billed
the full $0.0026 and then reports `very_blurry, image_usable: false` for it.

`app/core/image_quality.py` runs first, locally, for nothing: decode, scale to a
512-pixel grey copy, and read the variance of the Laplacian (blur) and the tone
distribution (exposure) off it. If there is nothing on the picture to read, the
probe is not called.

| | |
| --- | --- |
| Cost of the check | 8.7 ms of CPU per image — no network, nothing billable |
| Cost of what it withholds | $0.0026 of vision |
| Refused on the 59k corpus | see the measured figure in [docs/quality_gate.md](docs/quality_gate.md) |
| Wrongly refused, in the fit | none — every refusal in the 187 labelled images is one the model itself called `very_blurry` |
| Withheld only | the vision call — the image is still embedded, indexed and searchable |

The blur floor (`QUALITY_GATE_MIN_BLUR`, default 20) is fitted against 187
images this pipeline had already paid to have judged, and 20 is the highest value
at which every image refused is one the model called `very_blurry`: 25 starts
refusing `blurry`, 30 starts refusing `sharp`. The full fit, the sweep and the
`scripts/quality_gate_report.py` tool are in
[docs/quality_gate.md](docs/quality_gate.md).

Two behaviours worth knowing:

- **Bytes Pillow cannot decode are passed, not refused.** It reads fewer formats
  than Gemini does, and the upload check only parses the header — so a truncated
  file reaches the gate and fails there. Dropping a good image to save $0.0026
  is the expensive mistake, so the gate abstains and the call goes ahead.
- **`scene.status` is `"skipped"`**, which is neither `disabled` (switched off)
  nor `error` (ran and failed). `error` means answers are missing that should be
  there and something should go and fetch them; `skipped` means they were never
  worth buying. The reason travels in `scene.message`, and the measurements land
  on the image vector as `quality_blur`, `quality_brightness` and friends — on
  passes too, so the threshold can be re-fitted against the corpus later.

`/match` is gated by the same check, and it matters more there: that probe runs
on every check, so an unreadable upload would otherwise be paid for once per
check rather than once per image.

### Cost

Every ingest reports what it spent, per image and per batch, and the figure is
stored in the CSV so the corpus total is a sum rather than a guess.

Two billable calls per ingested image:

| Call | Billed as |
| --- | --- |
| `embedContent` on the image | 258 tokens @ `PRICE_EMBED_PER_M` |
| `generateContent` (the probe) | ~803 in @ input rate, 100–127 out @ output rate |

There used to be a third — a second `embedContent`, on the probe's answer,
producing a scene vector. It is gone. It doubled the embedding spend against the
free tier's 1,000-a-day ceiling (covering 500 images a day, not 1,000) to buy a
cosine between two pieces of the same model's prose, and the structured fields
compare two images for nothing. See *One comparison, not two* below.

Measured over five real visit selfies on `gemini-2.5-flash` with
`SCENE_THINKING=0`, at list price ($0.30 / $2.50 per million input / output
tokens):

| | Per image |
| --- | --- |
| Input tokens | 803 (258 image + ~545 prompt) |
| Output tokens | 100–127 |
| Thought tokens | 0 |
| **Probe cost** | **$0.00052** |

That is **$30.67 for 59,000 images**, plus the embeddings. Latency ran
3.4–15.0 s, so the probe — not the embedding — sets ingest latency.

**`estimated` is always `true`, and that is not a hedge.** `generateContent`
returns a `usageMetadata` block, so the probe's numbers are the billed ones.
`embedContent` returns the vector and nothing else — no usage at all — so the
embedding line is *counted*: 258 tokens for an image, measured once with
`countTokens` and flat regardless of file size because the image is resized onto
a fixed grid. Mixing a billed figure with a counted one and presenting the total
as invoiced would be wrong, so the flag says which it is.

Thought tokens bill at the **output** rate and are reported separately for that
reason: one `gemini-3.5-flash` call left thinking unbounded burned 9,159 output
tokens on a single image — more than every other call in a whole session
combined.

## API 2 — match

`POST /api/v1/match` (multipart)

| Field | Default | Notes |
| --- | --- | --- |
| `file` | *(required)* | The image to look for |
| `alternatives` | `0` | How many runner-up matches to include (0–20) |
| `filter_metadata` | `{}` | Optional JSON metadata filter |
| `store_query` | `true` | Persist the upload so its link resolves |
| `index_query` | `false` | Also add the upload to the searchable corpus |
| `compare_scene` | `MATCH_COMPARE_SCENE` | Also compare what the vision model reads in each image |

```bash
curl -X POST http://127.0.0.1:8000/api/v1/match \
  -F "file=@suspect.jpg;type=image/jpeg" \
  -F "alternatives=2"
```

```json
{
  "uploaded_image": {
    "image_id": "img-9f2c…",                   // the content hash; nothing was kept
    "indexed": false
  },
  "match": {
    "image_id": "invoice-001",
    "url": null,                               // this one was uploaded too
    "score": 0.94,
    "metadata": {"source": "upload", "mime_type": "image/jpeg"},
    "scene": {"scene": "Building Construction", "construction_state": "Masonry", "…": "…"},
    "comparison": {
      "image_score": 0.94,
      "agreement": 0.71,
      "combined_score": 0.85,
      "matched_fields": ["scene", "construction_state", "activity_level", "materials"],
      "differing_fields": ["ppe_observed", "people_count", "equipment"]
    }
  },
  "alternatives": [],
  "query_scene": {"scene": "Building Construction", "…": "…"},
  "ranked_by": "combined",
  "usage": { "total_tokens": 1164, "cost_usd": 0.00051, "estimated": true }
}
```

`match` is `null` when the database is empty. `score` is cosine similarity
clamped to `[0, 1]`; higher is more similar.

### One comparison, not two

Image-vector similarity answers *do these two pictures look alike*. It says
nothing about whether they are the same kind of site at the same stage of work,
and two different sites shot in the same light can score higher against each
other than one site shot twice in different light.

So the scene answers give a second opinion, reported beside the image score
rather than folded into it:

| Field | What it is | Where it comes from |
| --- | --- | --- |
| `image_score` | Cosine between the image vectors | The default namespace — unchanged from before |
| `agreement` | Fraction of the structured fields that are literally equal | The candidate's recorded answers — its `image_scenes` row, or the vector's own metadata; free either way, and checkable by eye |
| `combined_score` | `(1-w)·image + w·agreement` | `w` = `MATCH_SCENE_WEIGHT` |

There was a third row here: `scene_score`, a cosine between the two
descriptions, which is what the `scene` namespace existed for. It bought
semantic tolerance — "laying brick" agreeing with "bricklaying" — at the price of
an `embedContent` call per ingest *and* another per match. What it produced was a
number in a 0.6–0.7 band whether the two pictures were the same site or two
unrelated ones, which is why it needed a configurable floor to be rescaled off
before it could be blended at all. The structured fields answer the same
question for free, so that is the signal that stayed.

Four rules make this safe to turn on:

- **The image search still chooses the candidates.** Scene evidence only
  re-orders them. Widening the candidate set would change what `/match` means,
  and the fraud thresholds are calibrated on image-to-image scores.
- **The threshold is not applied to the ranking.** `primary_match` is decided on
  the best **image** score in the list, not on whatever the blend left at rank 0.
  Those are different candidates whenever the scene evidence re-ordered anything,
  and reading the wrong one reported a genuine 0.93 duplicate at rank 2 as
  *nothing found*. `best_score` is likewise the maximum image score, not
  `alternatives[0]`'s.
- **`score` stays the image similarity** whichever way the list was ordered.
  `ranked_by` says which score did the ordering (`"image"` or `"combined"`).
- **No scene evidence ⇒ no change.** With no agreement score available —
  an un-probed image, or a candidate whose record answers none of the fields the
  query does — `combined_score` *is* the image score, so that image ranks exactly
  as it always did. `MATCH_SCENE_WEIGHT=0` does the same thing globally.

One calibration detail worth knowing: a field neither image answered is
**skipped**, not scored. Two empty
equipment lists used to count as perfect agreement, on the reasoning that
"neither picture has machinery in it" is something they have in common — but it
is something almost every pair has in common, and three of these fields are
empty on most site photographs, so `agreement` was being pulled towards 1.0 by
fields that had distinguished nothing. A *one-sided* empty list is still a real
disagreement and still scores zero.

**Cost:** scene comparison adds one `generateContent` per check — the probe that
reads the uploaded image — about **$0.0005**. The comparison itself is free: it
reads records already in hand. A check that sets `index_query=true` reuses the
ingest's probe rather than paying for a second look at the same picture.

**`index_query` is the caller's decision,** and it is off. Nothing is kept
otherwise — not the bytes, not a vector — so repeated searching never grows the
corpus. Set `index_query=true` to make search double as ingestion; when you do,
the row this request just wrote is excluded from its own results so it cannot
trivially match itself.

**A copy already on file comes back like any other hit,** scoring 1.0. That the
submitted picture is already in the database is the answer a check is asking
for, so it is not filtered out.

**But the image finding *itself* is not a duplicate.** An image is filed under a
hash of its own bytes, so re-checking a link that is already in the corpus finds
its own vector at 1.0000 — and a *different* link carrying the same photograph
finds that same id at 1.0000 too. Those are opposite findings: the first is
nothing at all, the second is the fraud this service exists to catch, and only
the URL separates them. So every candidate carries `same_url`, checked at any
rank, and `self_match` reports it on the response. A self-hit does **not**
satisfy the threshold — `primary_match_found` means *a different picture*
cleared it — and a link can be both, in which case both are reported.

### The visit behind each photograph

A similarity score is not a finding on its own. Two selfies at 0.97 are either
one visit logged twice or one photograph filed for two visits, and the score is
the same number in both cases. What separates them is the row the link came
from, so every link in a match — the query's and every candidate's — is looked
up in `dealerhistory` and comes back with:

| Field | What it answers |
| --- | --- |
| `visit` | `visit_date`, `entry_timestamp`, `latitude`, `longitude`, `dealer_id`, `post_user`, `location` |
| `distance_m` | Great-circle metres from the **query's** visit (`app/core/geo.py`) |
| `days_apart` | Whole days between the two visit dates, unsigned |

Same dealer, same afternoon, a few metres apart is one visit filed twice. Forty
kilometres and three weeks apart is a reused selfie. `query_visit` on the
response is what both are measured against.

Three things this deliberately does not do:

- **`distance_m` is null unless *both* rows carry a usable fix.** A visit logged
  without GPS is a real visit, and a `0` there would read as *same spot*.
  Coordinates are `varchar` in that table, so anything unparseable — and exactly
  `0,0`, which is what a handset with no signal writes and is a point in the Gulf
  of Guinea — counts as no fix at all.
- **It is joined at match time, not copied onto the vector at ingest.** The
  corpus already holds tens of thousands of vectors written without any of this,
  and re-embedding them to add it would cost about $167. The link is already on
  every vector, and the link is the key.
- **It is cached, and that is load-bearing.** `dealerhistory.selfieimage_s3`
  carries **no index**, so the lookup is a full scan of 3.3M rows — about four
  seconds, and four seconds of load on the CRM's production MySQL. A visit row is
  written once and does not change, so each link is scanned for once per process
  and remembered (misses included). `DB_DETAIL_CACHE_SIZE` bounds it;
  `compare_location=false` skips the lookup entirely. **An index on that column
  would make this immediate and is worth asking the database owner for.**

The batch check (`POST /main/db/check`) does *not* do this join: at ~4s a link a
250-link run would spend a quarter of an hour scanning.

## API 3 — fraud check

`POST /api/v1/fraud/check` takes a visit selfie plus who submitted it and
where, runs four staged checks against the corpus, and indexes it.

```bash
curl -X POST http://localhost:8000/api/v1/fraud/check \
  -F "file=@selfie.png" \
  -F "post_user=4482" \
  -F "latitude=21.534786" \
  -F "longitude=84.734650" \
  -F "dealer_id=233152626"
```

| # | Stage | Asks | Fires when |
| --- | --- | --- | --- |
| 1 | `same_user_same_area` | Has this user already submitted this picture *here*? | ≥ `FRAUD_DUPLICATE_THRESHOLD` → `duplicate_same_area`; ≥ `FRAUD_HIGH_THRESHOLD` → `reused_same_area`; ≤ `FRAUD_MISMATCH_THRESHOLD` → `scene_mismatch` |
| 2 | `same_user_elsewhere` | Is it a picture they already used somewhere else? | ≥ `FRAUD_HIGH_THRESHOLD` → `reused_elsewhere` |
| 3 | `cross_user_same_area` | Is another user submitting it nearby? | ≥ `FRAUD_CROSS_USER_THRESHOLD` within `FRAUD_CROSS_USER_RADIUS_M` → `shared_across_users` |
| 4 | `global_near_duplicate` | Does anything in the corpus match it almost exactly? | ≥ `FRAUD_DUPLICATE_THRESHOLD` → `global_near_duplicate` |

All four stages always run, so one submission can carry several findings;
they come back ordered worst-first. `verdict` is `duplicate` when stage 1
matched at or above the duplicate threshold, `alert` when anything else fired,
`clean` otherwise.

**No stage blocks storage.** The stages report; they do not gate the write. A
duplicate is flagged and still indexed — a recycled selfie is the evidence.

Every submission is indexed with its coordinates and becomes a comparison point
for later ones. Pass `store=false` to run the checks without writing.

One Gemini call serves all four stages: the query vector is computed once and
only the metadata filter changes between them.

### How the location filter works

Pinecone has no geo query, so ingestion stores `latitude`/`longitude` as
**floats** and the stages pre-filter with a `$gte`/`$lte` bounding box, then
[`app/core/geo.py`](app/core/geo.py) trims the box down to a true radius with
an exact haversine distance. The box over-selects at the corners by design;
the trim is what makes the radius round.

## The area search

`POST /api/v1/area/search` takes a **dealer number and a distance in metres**
instead of a photograph, and answers with the visit selfies logged inside that
circle, ranked by how much each one resembles the dealer's own most recent
indexed photograph.

```bash
curl -X POST http://localhost:8000/api/v1/area/search \
  -F "dealer_id=40219" \
  -F "radius_m=500" \
  -F "top_k=10"
```

It is the fraud question asked about a *place* rather than about an image: one
selfie doing service for a whole street, a field user photographing the same
shopfront for three accounts, a picture moving between neighbouring dealers.

**Nothing is embedded and nothing is downloaded.** Every vector it compares was
paid for at ingestion and is read straight out of the local `image_vectors`
mirror, so a hundred-candidate search costs one PostgreSQL query and no Gemini
call at all. A link inside the circle that has never been ingested has no vector
to read: it is counted in `not_indexed`, left unranked, and **not** ingested on
the quiet at $0.002828 a row.

Sending `embed_missing=true` is what approves that spend, and what it runs is a
**full ingest** — image vector, vision probe, scene record, the same work
`POST /api/v1/main/ingest` does, following `SCENE_ANALYSIS_ENABLED`. Not the
vector-only path at $0.0001161: that writes a row into `image_vectors` with
nothing behind it, and Ingest check, the scene browser and the match comparison
all read the scene record, so the cheap path is only cheap until somebody looks
at what it wrote. Filling it in afterwards means downloading the photograph
again and paying for the image embedding twice.

The price is the reason the count comes first. A 90th-percentile circle of 289
links is about **$0.70**, and the busiest dealers' thousands run to ten dollars
and beyond — and a full ingest makes one `embedContent` call per image, so the
1,000-a-day free tier is exhausted at about a thousand of them.

`max_cost` reserves each image's **worst case** before attempting it — $0.0119
with the vision retry rungs, about five times the expected $0.0024 — so the
default $0.50 admits about 42 images rather than the 200 the estimate suggests.
A run stopped by the ceiling reports the rest as `embed_skipped` and searching
the same circle again resumes from where it stopped; what was ingested is stored
and is not paid for twice.

`concurrency` (1–8, default **1**) is how many of those images are ingested at
the same time, and it is the only place in this service where a batch runs more
than one — every other path, `/main/ingest` included, is strictly one at a time.
The circle is what earns the exception: it is not a window a reviewer sized but
every visit logged near one dealer, and each of them is an S3 download before it
is ever a model call, so a single lane spends most of its wall clock waiting on a
socket. Eight is the ceiling because the far end is one rate-limited Gemini
account; past a handful of lanes the queue has only moved from the network into
this process.

The ceiling still holds — each image's worst case is reserved before it is
dispatched, so lanes cannot overrun `max_cost` — and what was attempted is still
the head of the list, because the lanes claim from one cursor rather than taking
a slice each. The one interaction to know about runs the other way: `max_cost`
has to hold room for every lane *at once*, so a ceiling tighter than
`concurrency × $0.0119` finishes **fewer** images than one lane would, a lane
that has not returned not yet having given back the difference between its worst
case and its real cost. At the default $0.50 that does not bite until about 42
lanes.

```bash
curl -X POST http://localhost:8000/api/v1/area/search \
  -F "dealer_id=40219" -F "radius_m=500" -F "top_k=10" \
  -F "embed_missing=true" -F "max_cost=2.00" -F "concurrency=4"
```

What it costs instead is **two unindexed scans of `dealerhistory`** — neither
`dealer_id` nor the coordinate columns carry an index, and `latitude`/`longitude`
are `varchar(25)`, so the bounding box has to `CAST` before it compares. That is
about four seconds apiece, and `timings_ms` on the response reports it. An index
on those three columns would make both immediate.

| Step | What happens |
| --- | --- |
| Centre | The **median** of the dealer's own visit fixes — not the mean, so one handset with a bad fix does not drag the circle across the district. `latitude`/`longitude` override it. |
| Circle | A bounding box in SQL, then an exact haversine ([`app/core/geo.py`](app/core/geo.py)) to trim the box's corners back to a radius |
| Vectors | `image_urls` maps each link to its `image_id`, `image_vectors` maps each id to its stored vector. Two queries, not two per row. |
| Rank | Cosine against the reference, ordered by the LSD radix sort in [`app/core/radix.py`](app/core/radix.py), in the order `sort_by` asks for |

The ranking is a radix sort over a packed integer key — the deciding field in the
high digits, the tie-break in the low ones, so one pass orders by the first and
separates equals by the second. The server runs a heap selection over the same
list in the same request and returns both timings in `sort`, along with
`agrees_with_heapq`: the two orderings are compared every time, because a ranking
that is quietly wrong looks exactly like one that is right.

`sort_by` chooses which pair of fields that is, because one circle answers three
questions:

| `sort_by` | Orders by | Ties broken by |
| --- | --- | --- |
| `score` (default) | Similarity to the dealer's reference photograph | Distance, nearest first |
| `distance` | Metres from the centre, nearest first | Score, most alike first |
| `recent` | When the visit was logged, newest first | Score, most alike first |
| `oldest` | When the visit was logged, oldest first | Score, most alike first |

It is a **ranking** choice and not a display one: `top_k` is applied after the
order, so the ten nearest and the ten most alike are different selfies out of the
same circle. All four cost the same — each is one packed key over candidates
already read — and a row with no distance or no date takes the bottom of its
half rather than the top, because a fix nobody recorded is not a short one. Both
date directions exist because a date sort with one answers half the question:
"is this still happening" and "when did it start" are asked about one circle.

```bash
curl -X POST http://localhost:8000/api/v1/area/search \
  -F "dealer_id=40219" -F "radius_m=500" -F "top_k=10" -F "sort_by=distance"
```

### Choosing the reference

Every candidate is scored against **one** of the dealer's own photographs — by
default the most recent one the corpus already holds. `reference_url` names a
different one, and `GET /api/v1/area/references` is the list to pick it from:

```bash
curl "http://localhost:8000/api/v1/area/references?dealer_id=40219&limit=50"
```

Every visit filed under the dealer number, newest first, deduplicated by link,
each with its `image_id`, whether a vector for it is actually stored, and which
one is the default. It embeds nothing, ranks nothing and downloads no
photograph: one unindexed scan of `dealerhistory` and two local queries. The
links go back for the browser to load from S3 directly.

`indexed: false` is a **choice, not a disabled row.** Sending that link as
`reference_url` puts it at the head of what `embed_missing` would ingest and
quotes it — the reviewer picked it off a list this service drew, so "no vector
yet" is a price, not a rejection. What is still refused is a link that is not
this dealer's visit at all, which is a mistake rather than a choice.

The counts are the honest part of the answer. `in_box` is what the box selected,
`in_radius` what survived the exact distance, `scored` how many of those the
corpus actually holds, and `not_indexed` how many it does not — "the closest
images near this dealer" and "the closest *ingested* images near this dealer" are
different claims, and only the second one is true.

## Side by side, and the Verdict screen

```text
POST   /api/v1/compare          score two photographs against each other, and keep the answer
GET    /api/v1/compare          the saved verdicts, newest first
GET    /api/v1/compare/{id}     one of them
DELETE /api/v1/compare/{id}     take one off the list
```

**The Side by side screen could not answer its own question.** Every percentage
on it is a photograph's similarity to the *reference* — the dealer's own latest
selfie — and two numbers against a third picture say nothing about each other.
Two photographs both scoring 0.88 against the reference can be the same picture
or two different walls of one building, and 0.88 twice does not say which.
`POST /compare` scores the two in the bar **against each other**, which is the
comparison a reviewer is actually making, and it is the only thing on that screen
whose answer outlives the tab.

**Three layers answer it, and only the third spends.**

| Layer | What it is | Cost |
| --- | --- | --- |
| 1 | `app/core/image_quality.py` — decode, blur, exposure, size, on the two files being judged | nothing, sub-millisecond |
| 2 | `app/core/comparison.py` — the cosine between the two stored vectors, and three configured bars | nothing; both vectors were paid for at ingestion |
| 3 | `app/core/judgement.py` — one `generateContent` over both pictures and everything the first two hold | ~$0.0025 |

Layers 1 and 2 read `image_vectors`, the local mirror, asked for by name rather
than through `VECTOR_READ_BACKEND` — a Pinecone index cannot hand back stored
*values* at all. With `JUDGE_ENABLED=false` that is the whole endpoint, exactly as
it was before layer three: no network, no download, `cost_usd` of zero.

### The band was the verdict; now it is evidence

| Band | Bar | Means |
| --- | --- | --- |
| `same_photo` | `COMPARISON_SAME_THRESHOLD` (0.95) | the same photograph, filed twice |
| `same_place` | `COMPARISON_PLACE_THRESHOLD` (0.90) | the same place, photographed twice |
| `close` | `COMPARISON_CLOSE_THRESHOLD` (0.75) | alike enough to look again |
| `different` | below | different |
| `not_comparable` | — | one of them has no stored reading |

**One number is all those bars can see, and one number cannot separate the two
cases this service exists to tell apart.** 0.94 between two photographs taken the
same minute at the same metre by one field user is a filing duplicate. The same
0.94 three weeks and forty kilometres apart, filed against two different dealers,
is the reused selfie the whole pipeline is for. The band answers both "the same
place" — and everything that separates them was already in the database, unread by
the thing making the decision.

So the cosine became evidence and a model decides. Every row still carries the
band, on `band` and `band_bar`, and `decided_by` says which layer produced
`verdict`. Keeping both is the instrument: a judge that departs from the
arithmetic on every row is itself a finding, and there is no way to notice that
without storing what the arithmetic said.

None of the bar defaults is a new number: 0.95 is `FRAUD_DUPLICATE_THRESHOLD`,
0.90 is `MATCH_PRIMARY_THRESHOLD`, and 0.75 is the second-look line the screen
already drew in its own code.

**`not_comparable` is never a low score.** A photograph nobody has ingested has
no reading to compare, and `reasons` says which of the two it was. Reporting that
as "different" would be a finding where there is none. Same for two vectors of
different widths, which is what an `EMBEDDING_DIMENSION` change leaves behind.

### Layer three: what the model is given, and what it answers

**The dossier** — `app/core/judgement.Dossier`, and every part of it was already
paid for:

- **Per photograph.** All 55 questionnaire fields out of `image_scenes`. The local
  quality gate re-run on the bytes actually being judged. The `dealerhistory` row:
  date, entry timestamp, account, field user, coordinates, written location — and,
  when the account is known, `selfie_status` (a CRM reviewer may already have
  thrown that very picture out, on 677,912 of 3.17M rows), `visit_call`, and the
  `No Of Running Sites` the field user declared.
- **Per pair.** The cosine, the band, the metres between the two fixes, the days
  between the two visits, and whether the two accounts and the two users agree.
- **The account.** Its `dealer_master` row — the kind of account decides whether a
  construction timeline is even the right question.
- **The neighbours.** The nearest `JUDGE_NEIGHBOURS` other photographs the corpus
  holds within `JUDGE_NEIGHBOUR_RADIUS_M`, each with its own readings, its own
  visit row, its own distance and its own similarity. A neighbour resolving to the
  *same* `image_id` as one of the pair is flagged in words: that is one photograph
  filed against two visits, and it is the single most useful line in the dossier.

**What it answers**, in one call:

| Field | |
| --- | --- |
| `quality_left`, `quality_right`, `quality_note` | automated quality assessment, before anything is concluded |
| `same_site`, `pair`, `pair_reason` | the verdict, and why that word and not the one either side of it |
| `stage`, `stage_basis` | the most probable construction stage, and whether it came from one photograph, both, or the nearby ones |
| `stage_confidence`, `indicators` | confidence, and the visual indicators it rests on |
| `floor_level`, `floor_level_note` | the floor **where the evidence supports one** |
| `structural_observations` | what the structure visibly *is* |
| `safety_compliance`, `safety_observations` | safety-compliance detection |
| `site_activity`, `workers_visible`, `activity_note` | site activity and workforce |
| `fraud`, `fraud_confidence`, `fraud_kind`, `fraud_reasons` | the fraud determination, with evidence a reviewer can check |
| `summary` | two to four sentences for somebody who reads nothing else |

Three refusals are built into that list rather than left to the prompt:

- **No structural calculation, ever.** A design check or a safety factor needs
  drawings, specified materials and dimensions; a photograph carries none of them.
  `structural_observations` reports what is visible and `structural_basis` states
  in one sentence that nothing was calculated and why. It is written by this
  service, not generated — a refusal produced by the thing being refused is not a
  refusal. Same argument `STAGE_COMPLETION_PCT` makes about percentages.
- **`no_evidence` is not a pass.** It means nothing in front of the model said
  fraud, which is the honest ceiling on two photographs and their neighbours. It
  is never rendered as a green tick.
- **A null floor level is the common answer.** A photograph from the road shows a
  building's height and says nothing about which floor work is on. 0 is the ground
  floor, so a 0 substituted for "cannot tell" would file every roadside photograph
  on the ground floor.

**`judgement.gaps` is not decoration.** Every read is allowed to fail on its own,
and each absence is *named* rather than left as a silence the model would fill:
an unreadable visit table, a photograph that would not download, no other picture
inside the radius. A `no_evidence` reached without the visit rows is a weaker
finding than one reached with them, and a reviewer has to be able to tell.

**Four ways it declines, all `answered: false` with a reason**, and all of them
leave the band deciding: the layer is switched off, `JUDGE_MAX_COST` refused the
call *before* it was made, Gemini was unreachable, or the pair had nothing to
judge at all. A billed-then-failed call still reports what it cost — reporting it
free would make the failures look like the cheap outcome, when a runaway answer is
the most expensive thing this layer does.

**Field order is load-bearing.** The answer is written in `propertyOrdering`, and
the decisions come before the prose, so an answer cut off by the output cap is
salvaged with the pair verdict, the stage, the safety reading and the whole fraud
block intact. What is lost is the paragraph.

### One pair is one row

`comparison_id` hashes the two link keys **sorted**, so A-against-B and
B-against-A are one comparison and pressing Save twice updates rather than
filling the table with copies of one decision. `first_saved_at` is written on
insert and deliberately left out of the update, so a pair re-checked in August
still shows when somebody first looked at it in June.

Pressing it again also **re-judges**. The pictures have not changed, but the
corpus around them has: a pair whose neighbour was ingested last week is a pair
with new evidence.

`image_comparisons` is the fourth log. The other three record what the *service*
did; this records what a *person* decided, which is the half an auditor actually
asks about. Layer three's answer lives on the same row, in columns generated from
`app/core/verdict_model.FIELDS` — so a field added to that questionnaire becomes a
column with no second edit, the way `image_scenes` is generated from the image
one. `judged` is three-state: NULL for "layer three never ran against this row",
which is every row written before it existed; 0 for "ran and could not answer";
1 for a judgement.

### What the Verdict screen shows, and what it must not

The screen is specified by subtraction. Three things only:

- **The end result** — the two photographs, the word, the percentage, and which
  layer decided it.
- **What the model concluded** — the fraud call and its reasons, the stage and the
  floor, the quality, safety and activity readings. Drawn by the same component
  Side by side draws, so it is read the same way on both screens.
- **How it was reached** — when it was compared, how long it took, what it cost,
  what the fixed bars would have said instead, and what the visit table says about
  when and where the two pictures were taken.

Everything else is absent on purpose, and the API is what enforces it rather than
the screen choosing to hide a payload:

- **No internal identifiers.** No `image_id`, no URL hash, no vector width, no
  namespace. `comparison_id` survives because a row has to be removable, and
  nothing renders it.
- **No vision questionnaire.** None of the 55 fields the Side by side table shows
  under its own pictures. **That exclusion changed its reason and kept its rule.**
  The questionnaire is no longer irrelevant to the verdict — all 55 fields of both
  photographs go into the dossier the model decides on. But what belongs on a
  worklist is the *conclusion*, and the evidence already has a home on the screen
  where the pictures are the subject. Repeating it here would put 55 observations
  beside a verdict as though each were a field of it.

`tests/test_comparison_api.py::test_no_backend_or_scene_field_ever_reaches_a_response`
checks this **by name**, on a fully-populated live response, against both
`image_fields.MODEL_FIELDS` and the log's own column list. A field added to
either side cannot leak in unnoticed. A companion test asserts the log stores
strictly more than the response hands out — otherwise the first test would be
asserting nothing.

**Every layer-three name is distinct from every questionnaire name**, and a test
asserts it: `stage` and not `construction_stage`, `workers_visible` and not
`people_count`, `site_activity` and not `work_activity`. The two readings travel
together, and one shared name is how "what the picture showed" gets confused for
"what we concluded" in a report nobody can then unpick. They are handed out
**nested**, under `judgement`, for the same reason.

The visit context is what makes a number legible, and it is the reason the
context is fetched at all. A real comparison run during development:

```text
two different photographs, 60% alike, below the 75% bar;
taken the same day, logged 24 m apart, filed against two different dealers.
```

60% is not a duplicate. *Two different dealers, same day, 24 metres, one field
user* is a question worth asking, and no similarity score on its own would have
raised it — which is the entire argument for layer three in one line. Every one of
those facts was in the database while the band was deciding on the 60% alone.

`same_dealer` is **null** rather than false when either visit row could not be
read. An unreadable row is not two different accounts, and only the second is a
finding — and the dossier says `unknown`, in words, for exactly that reason.

## Construction progress

Everything above answers a question about **one photograph**, or about how two
photographs compare. These four routes answer a question about **a place over
time**: what stage of construction a site has reached, and how it got there.

```text
GET /api/v1/progress/stages     the stage ladder, and whether a completion model is set
GET /api/v1/progress/dealer     one account's sites, each with a stage and a timeline
GET /api/v1/progress/dealers    several accounts at once, for a list screen
GET /api/v1/progress/summary    the stage mix across the corpus, and by month
```

**Nothing here spends anything.** `construction_stage` has been on the
questionnaire from the start — see [Scene analysis](#scene-analysis) — so every
answer these routes read was paid for once when the image was ingested and comes
back out of `image_scenes`. The only remote work is two indexed lookups into the
CRM's MySQL for the account's visits and its master row. A reading can therefore
be recomputed as often as anyone likes, and the whole corpus re-read when the
weighting changes, for the cost of a local query.

### There is no site table, and that is the finding

The CRM database was read end to end before any of this was written. `SHOW
GRANTS` allows three tables, and nothing in them identifies a construction site:

| Column | What it actually holds |
| --- | --- |
| `dealerhistory.lead_id` | 0 on 3,349,709 of 3,174,622 rows |
| `dealerhistory.project_priority_status` | NULL on 3,023,043 of them |
| `dealerhistory.purpose_of_visit` | the empty string on **every** row since `DB_MIN_DATE` |
| `dealerhistory.visitpurposeid` | ids 0–18, with no readable lookup table |
| `account_type_tbl` id 99 | is named `Project`, is disabled (`d_status` 1), and has no accounts |

So a site is **constructed** from the two things the database does hold: the
account a visit was filed against, and where the handset was standing.
`site_id` says so — `<dealer_id>-1`, counting up, and `<dealer_id>-unlocated` for
the visits whose handset recorded no fix.

`dealer_id` is indexed, so an account's visits are a lookup rather than a scan.
The coordinates then split those visits into clusters no wider than
`SITE_CLUSTER_RADIUS_M`, and that second half is not decoration:

- An **IHB OWNER** — the largest account type at 351,080 — is one house being
  built, and the cluster count comes back 1.
- A **Mason/Contractor** — 84,971 of them — works several sites at once, so a
  year of their visits is several buildings. Without the clustering they would be
  averaged into one reading of a building that does not exist.

Clustering is single-linkage: two visits join if they are within the radius of
*each other*, and a chain of such pairs is one site. That is the right shape for
a building — photographs are taken from the gate, from the road and from inside,
tens of metres apart — and the cost is that a row of houses 100 m apart chains
into one cluster at a 150 m radius. It is reported rather than hidden: every
cluster carries `radius_m`, the widest distance from its centre to any member, so
a cluster that has chained across a village comes back 800 m wide.

Measured on the real data: dealer 2183152 logs **all 102** of its visits at one
identical coordinate, so a zero-width cluster is what the data does, not a
degenerate case.

### How several photographs become one stage

Each image's `construction_stage` casts a weighted vote. The weight is the
questionnaire's own two self-assessments multiplied together — `subject_confidence`
(high 1.0, medium 0.6, low 0.3) and `image_quality` (sharp 1.0, slightly_soft
0.85, blurry 0.5, very_blurry 0.2) — then decayed by age with a half-life of
`SITE_RECENCY_HALF_LIFE_DAYS`.

**The decay is measured back from the newest photograph of that site, not from
today.** A building progresses, so a March photograph is weaker evidence of what
stands there now than an August one — but a site last visited in March is not
therefore *unknown*, it is a site last seen at that stage. Anchoring to today
would report every dormant site as low confidence for the sole reason that nobody
had been, which is a statement about the visit schedule and not about the
building.

**Ties go to the more advanced stage.** A site whose photographs show both walls
and a slab being poured is at the slab: the walls are visible because they are
still there, not because the work went back to them.

`confidence` is the winning stage's share of all the weight cast — 1.0 when every
photograph agreed, ~0.34 when three stages split it evenly. It is a measure of
**agreement between photographs**, not a probability that the building is at that
stage.

**Read `dropped` before you read `stage`.** Eight reasons a photograph is read
and does not vote, each counted, every one present with a zero:

| Reason | Why |
| --- | --- |
| `selfie_rejected` | `selfie_status` 2 — a reviewer in the CRM already threw that picture out, on 677,912 of 3.17M rows. Overruling a person with a vision model is not an improvement, so this is tested first and outranks everything else |
| `image_unusable` | the model's own "there is nothing here to judge" |
| `no_construction` | `construction_present` false: nothing is being built in it |
| `stage_indeterminate` | the model could not tell, which is not a vote for anything |
| `renovation` | work on a building that already stands. Kept off the ladder entirely — a repainted house is not 40% of a house |
| `duplicate_image` | one photograph filed against several visits, or reaching the corpus by several links. Counted once, earliest visit keeps it; counting it twice would let a duplicated selfie outvote genuine evidence |
| `not_ingested` | the link has no `image_id` — never read |
| `no_scene_record` | it has an `image_id` and no row in `image_scenes`. **Already embedded and paid for**, missing only its questionnaire. Measured: dealer 233056093's 42 links are all `status=success`, `vector_indexed=1`, and not one has a scene row |

A stage consolidated from two photographs out of eleven is a different claim from
one consolidated from all eleven, and those counts are the only place that shows.

`indicators` carries the corroborating answers — formwork, scaffolding, storeys,
equipment, materials, work activity — tallied over the images that voted. They
are **observations, not inferences**: there is deliberately no rule saying
formwork implies a slab, because the prompt's standing instruction is to report
only what is visible, and what 6-of-9 images showing formwork means is the
reader's call.

### The timeline

One point per visit day, oldest first, each consolidated on its own with the
decay off — within a day there is no newer and older photograph. `reached` is the
running maximum: the monotonic curve a progress chart plots, because a building
does not un-build itself. A day that reads *earlier* than what had already been
reached sets `regressed`, which is a fact and **not** a delay — the usual causes
are a photograph taken from a different corner of the site, or one of something
else filed against the visit.

A day whose photographs all fell out still appears, with `stage: null` and the
counts saying why. Dropping it would make a gap in the record look like a gap in
the visits.

`days_in_stage` is measured between the first sighting of the current stage and
the **last visit**, not today — it is how long the site has been *observed* at
this stage, which is a fact, and not how overdue it is, which would need an
expected duration nobody has supplied.

One real account, dealer 233150871 (REZZAK, IHB OWNER), six visits, all six
photographs ingested, one cluster 39.9 m wide:

```text
2026-06-18  excavation_foundation   conf 1.00
2026-06-22  structural_frame        conf 1.00   <- reached
2026-07-04  structural_frame        conf 1.00
2026-07-21  structural_frame        conf 1.00
2026-08-07  structural_frame        conf 1.00
2026-08-18  structural_frame        conf 1.00

consolidated: structural_frame, confidence 0.89, index 2/7, days_in_stage 57
indicators:   formwork 2, scaffolding 2, storeys_max 2, tmt_bars_rods 4
completion:   null  (completion_basis: "unconfigured")
```

### Completion percentage ships switched off

`completion_pct` is **null**, and `completion_basis` is `"unconfigured"`, until
`STAGE_COMPLETION_PCT` is set. That is a deliberate refusal, not an omission.

What a stage is worth as a percentage of a finished building is a commercial
judgement about buildings, and nobody at Shyam Steel has made it yet. A thumb
rule that came out of [`app/core/stage_model.py`](app/core/stage_model.py) would
be indistinguishable, in a report, from one that came from a quantity surveyor.
So the machinery is complete and the numbers are absent:

```bash
STAGE_COMPLETION_PCT=excavation_foundation=12,plinth=24,structural_frame=45,slab_cast=68,plaster_finishing=90,complete=100
```

Set that and the same code answers with real percentages — no deployment, no
code change. `GET /progress/stages` reports whether it is configured and
complains about a stage that is not on the ladder, a value that is not a number,
or percentages that run backwards along it. Complaints are reported, never
raised: a typo in one setting must not take the route down.

What *is* always reported, because it needs no judgement, is `stage_index` and
`stage_count` — where the site sits in the sequence of works, 2 of 7.

The ladder is `not_started`, `excavation_foundation`, `plinth`,
`structural_frame`, `slab_cast`, `plaster_finishing`, `complete`. It is a
subset of the closed `construction_stage` enum every image in the corpus was
already asked against, and a test asserts it stays one — a rung nothing can land
on is worse than no rung. `renovation` and `indeterminate` are the two enum
values deliberately left off it.

### The dashboard summary

`GET /progress/summary` is one local `GROUP BY`. It touches neither the CRM
database nor the visit table, which is the whole reason it exists: the same
answer built by asking `/progress/dealer` for every account would be 450,000
lookups into somebody else's production MySQL.

**It counts images, not sites**, and `counts` says so — an account photographed
forty times contributes forty rows. `on_ladder_images` is the denominator every
share is against, and it has to be: of the 2,009 rows the corpus holds today,
997 have no stage at all, so a mix quoted against the full count would halve
every share.

### What could not be built, and why

The scope this answers had four items that the corpus cannot support, and they
are absent rather than approximated:

- **Floor-level identification.** The photographs are too broad and too
  inconsistently framed. `storeys_visible` is reported when countable, which is
  not the same claim.
- **Rebar counting, concrete volume, drawing-level quantity takeoff.** Tested,
  and the accuracy was too low to report. Volume from a single 2-D frame needs a
  depth model this service does not deploy.
- **Thumb-rule material estimation from built-up area, adjusted by seismic
  zone.** A different input entirely — built-up area in square feet, which no
  photograph carries.
- **Delay detection and schedule variance.** The measurement is here
  (`days_in_stage`, `regressed`); the *verdict* needs an expected duration per
  stage, which is the same missing judgement as `completion_pct`.

## Brand recognition

```text
GET /api/v1/brands/catalog   the canonical brands, their aliases, and where each came from
GET /api/v1/brands/rollup    how many images carry each brand, over a window and by month
GET /api/v1/brands/dealer    one account's declared brand against its photographed ones
```

`brands_visible` has been on every ingested image from the start: the
questionnaire asks the model to transcribe company names **verbatim** and never
to write one it cannot literally read. That is the right instruction — a closed
enum would have the model picking the nearest listed brand for a board it could
only half see — and it means the column holds free text. Read raw, on the 2,009
rows held today, one steel brand arrives spelled at least four ways:

```text
SHYAM STEEL (76)   Shyam Steel (18)   SHYAM (3)   Shyam steel tmt
TATA TISCON (7)    TATA (5)           Tata tiscon      TATA TISCON SD
```

Counted raw those are eight brands. The catalogue in
[`app/core/brand_catalog.py`](app/core/brand_catalog.py) is what makes them two.

**Phrases are matched before tokens, longest first**, and that ordering is the
whole correctness of it. `Shyam Century` Ferrous is a *different company* — the
questionnaire's own competitor list names it — so matching on the token `shyam`
alone would file a rival as own-brand. That is the one error here that would be
invisible in a report and would change its conclusion. Same mechanism keeps
`BIRLA HIL` on Birla while `HIL` alone stays Hyderabad Industries.

**Three things in the column are not trade brands**, and the counts say so
rather than folding them in:

| Bucket | What lands there |
| --- | --- |
| `incidental` | `motorola` (34 images), `REDMI`, `Galaxy`, `Skybags`, `Safari` — handset watermarks and objects in the frame. Never counted as a competitor |
| generic | `TMT` alone, read three times off boards whose name was illegible. It is a process, not a company |
| `unmatched` | everything else, reported as a **first-class number with its own examples** — `TOPCEM` (8), `adani` (7), `SDC` (4). The honest headline is "Shyam Steel on 144 images, 289 carrying a name we could not place", not a share of voice computed as though the tail were not there |

`share` is against **every image read**, not against the images that carried a
brand. The other denominator makes a brand look several times commoner than it
is, because most of this corpus has no legible signboard at all. Both
`images_with_brand` and `images_with_text` are reported so the other ratio can be
computed by anyone who wants it.

**Every catalogue entry states its provenance**, because a hand-written
catalogue is exactly the kind of file that grows by guesswork:

| `source` | Meaning | Entries |
| --- | --- | --- |
| `corpus` | read off an image already in `image_scenes` | 17 |
| `declared` | written into `dealer_master.other_brand` by a field user | 24 |
| `questionnaire` | named in the `competitor_brand_visible` note in `image_fields.py` | 4 |
| `trade` | a brand of this trade this corpus has not yet shown, so a first sighting lands in a named bucket | 7 |

A row of zeroes against a `trade` entry is not a market finding, and
`GET /brands/catalog` reports the mix so "how much of this file is evidence" has
an answer.

### The flag disagreeing with the transcription

`own_brand_visible` is a dedicated boolean — "is Shyam Steel anywhere in this
image" — and it can be true when `brands_visible` names nothing: a logo on a
shutter with no legible wordmark is exactly that case. So the two are counted
separately and their disagreement is reported both ways, `own_flag_without_name`
and `name_without_own_flag`. Neither is an error to be corrected. They are two
different questions about one photograph, and a rollup that silently preferred
one of them would hide the only evidence of how often the reading is uncertain.
Measured on the real corpus: 3 images and 0.

### Declared against observed

`dealer_master.other_brand` is what a field user recorded the account as
carrying — 1,535 accounts say `TATA`, 831 say `Kamdhenu`, 471 say `Durgapur`, and
234 say `tata then shyam`, which is two brands and an order of preference. It is
split on the separators people actually used — commas, slashes, `&`, and the
words `then`, `and`, `to` — and each fragment matched on its own. A fragment that
resolves to nothing comes back **intact** in `declared_unmatched`, because
`Durgapur` is either a brand this catalogue is missing or a steel town, and only
a person can say which.

The answer is three lists — `agreed`, `declared_not_seen`, `seen_not_declared`.
**None of them is a finding.** A dealer whose board carries a competitor's
hoarding is ordinary in this trade, and the declared field was filled in once,
possibly years ago. What they are is the accounts worth asking about.

## Offline tooling

Scripts under [`scripts/`](scripts/) work the sample dataset in `test data/`.

| Script | Purpose |
| --- | --- |
| `ingest_visits.py` | Joins the visit CSV to the downloaded selfies, embeds them, upserts to Pinecone, and caches every vector to `artifacts/embeddings_cache.npz` |
| `analyze_thresholds.py` | Scores every pair in the sample, buckets them into the four stages, and writes the threshold charts and `threshold_summary.json` |
| `cost_model.py` | Monthly running cost on AWS ap-south-1, from AWS's own published rates |
| `mirror_vectors.py` | Copies the vectors already in Pinecone into the local `image_vectors` table, and `--verify` compares the two value by value |

```bash
python scripts/ingest_visits.py --users 20 --dry-run   # cost preview, no API calls
python scripts/ingest_visits.py --users 20
python scripts/analyze_thresholds.py
python scripts/cost_model.py --images-per-month 60000
```

The analysis reads only the local cache, so re-sweeping thresholds costs no
Gemini calls and no Pinecone reads.

**The Gemini free tier allows 1,000 embed requests per day per project.** The
ingest detects that specific 429 — a per-day quota, unlike a per-minute one,
does not clear with a backoff — checkpoints what it has, and stops rather than
spending hours retrying. Re-running resumes from the cache.

## Supporting endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /api/v1/images/{id}` | Metadata, link, and the image's scene record |
| `DELETE /api/v1/images/{id}` | Remove the image vector and its log rows; 404 if absent |
| `POST /api/v1/search/image` | Top-K similar images, each with its scene record attached |
| `POST /api/v1/area/search` | The closest indexed selfies within N metres of a dealer — see [The area search](#the-area-search) |
| `GET /api/v1/area/references` | A dealer's own photographs, to choose which one the area is scored against |
| `POST /api/v1/compare` | Score two photographs against each other and keep the verdict — see [Side by side](#side-by-side-and-the-verdict-screen) |
| `GET /api/v1/compare` | The saved verdicts, newest first. What the Verdict screen reads |
| `DELETE /api/v1/compare/{id}` | Take one decision off the list |
| `GET /api/v1/progress/stages` | The stage ladder, the vote weights, and whether a completion model is configured — see [Construction progress](#construction-progress) |
| `GET /api/v1/progress/dealer` | One account's sites, each with a consolidated stage and a timeline |
| `GET /api/v1/progress/dealers` | Up to `PROGRESS_MAX_DEALERS` accounts in one request, for a list screen |
| `GET /api/v1/progress/summary` | The stage mix across the corpus and by month. One local query; never touches the CRM database |
| `GET /api/v1/brands/catalog` | The canonical brands, their aliases, and where each entry came from — see [Brand recognition](#brand-recognition) |
| `GET /api/v1/brands/rollup` | Images per brand over a window, with the unmatched tail named |
| `GET /api/v1/brands/dealer` | One account's declared brand against the ones read off its photographs |
| `GET /api/v1/scenes` | Browse the recorded answers; filter by `scene` / `construction_state`, page with `limit` / `offset` |
| `GET /api/v1/scenes/{id}` | One image's row |
| `GET /api/v1/scenes/export.csv` | Download every row |
| `GET /api/v1/stats` | Vector counts, record count, and total tokens/cost spent on the corpus |
| `GET /health` | Liveness |

## Status codes

| Code | Meaning |
| --- | --- |
| 400 | Bad content type, empty/undecodable file, over size or resolution cap, unsafe `image_id`, batch too large, malformed JSON |
| 404 | Unknown `image_id` |
| 422 | Missing required field, or a numeric field out of range |
| 502 | Gemini or Pinecone unreachable or rejecting requests |

## Security notes

- **Credentials never reach responses or logs.** The Gemini key travels as a URL
  query parameter, so upstream error text is never passed through, and a
  `RedactSecretsFilter` rewrites any `key=…` that reaches a log handler. httpx's
  request logging is quieted to `WARNING` because it logs full URLs.
- **Image ids become filenames**, so they are restricted to letters, digits,
  `_` and `-`. Dots, separators and traversal sequences are rejected, and the
  resolved path is re-checked against the storage root.

## Corporate networks

If the embedding calls fail with certificate errors, a TLS-inspecting proxy is
re-signing the connection. Point `SSL_CA_BUNDLE` at that proxy's CA PEM to keep
verification **on**. `SSL_VERIFY=false` exists as a last resort but sends the
API key over a connection you cannot authenticate — prefer the CA bundle.

If instead you get a `403` whose body is HTML, the request is being blocked by
policy rather than by Google; that needs an allowlist entry from whoever runs
the firewall.

## Tests

```bash
pytest
```

145 tests. The Gemini API and Pinecone are replaced with in-process fakes and
images are written to a temp directory, so the suite needs no credentials and
makes no network calls.

The fraud tests script similarity directly — each image is handed an explicit
unit vector — so a test can place a pair at exactly 0.97 or 0.40 and assert
which stage fires. Asserting a threshold against a real embedding of a
synthetic PNG would only test what the model happens to think of it.
