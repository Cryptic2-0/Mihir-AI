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
bytes. So a returned `url` is one of two things:

- **The source URL**, for anything the main API ingested. The bytes are not
  copied here: the link the image came from is the copy, and it is recorded on
  the vector as `source_url` and as a row in `image_urls`. This is the default
  (`STORE_IMAGE_FILES=false`) — the disk stays flat however many images are
  ingested.
- **`GET /api/v1/images/{image_id}/file`**, for bytes that *are* on this server:
  anything posted as an upload to the older routes, or ingested while
  `STORE_IMAGE_FILES=true`. Those live under `IMAGE_STORAGE_PATH`.

`LocalImageStore` sits behind an `ImageStore` interface, so an S3/GCS backend
can replace it without touching the endpoints.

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
  core/vision_client.py         Scene probe (generateContent): the questionnaire
  core/scene_record.py          The scene log: one row per image, the answers verbatim
  core/url_record.py            The URL log: one row per link submitted
  core/match_record.py          The match log: one row per candidate, per check
  core/record_db.py             The PostgreSQL connection all three logs write through
  core/record_db_local.py       The same three tables in a local SQLite file
  core/image_fetch.py           Downloads a URL, with SSRF guards on every hop
  core/scene_match.py           Field agreement and the combined score
  core/costing.py               Tokens and dollars per image
  core/vector_store.py          VectorStore interface + PineconeVectorStore
  core/image_store.py           ImageStore interface + LocalImageStore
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
| Pinecone, default namespace | `image_id` | 3072-float image vector **+ the whole ingest record** as metadata | "what else looks like this", and answering a hit without a second lookup |
| Pinecone, `scene` namespace, id `{image_id}::scene` | `image_id` | 3072-float vector of the description | "what else *is* this" |
| PostgreSQL `uzi_image_analysis.image_urls` | the **URL** | The link, the outcome, size, tokens and cost | joining to the source system, chasing dead links |
| PostgreSQL `uzi_image_analysis.image_matches` | `match_row_id` | One row per candidate of every match check | proving what was compared, and what was answered |
| PostgreSQL `uzi_image_analysis.image_scenes` | `image_id` | Every scene answer verbatim, plus tokens and cost | reading, exporting, auditing, field-level comparison |

### The vector is a complete record, not a pointer

The image vector's metadata carries everything the ingest knew: `source_url`,
`ingested_at`, `mime_type`, `content_sha256`, `size_bytes`, `dimensions`, the
eight scene answers, `scene_text`, `scene_vector_id`, `scene_indexed`, the five
token counts and `cost_usd`. So **a match hit is answerable from Pinecone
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
`dimension=3072`, `metric=cosine`) and seeds `app/assets/sample.png` as
`sample-default`, so the database is never empty. Both steps are safe to repeat
and neither will stop the app booting if it fails.

## Configuration

| Variable | Default | Notes |
| --- | --- | --- |
| `GEMINI_API_KEY` | *(required)* | |
| `GEMINI_EMBEDDING_MODEL` | `gemini-embedding-2` | **Must be multimodal.** `gemini-embedding-001` is text-only and returns `400 The text content is empty` for images. |
| `EMBEDDING_DIMENSION` | `3072` | Must match the Pinecone index |
| `PINECONE_API_KEY` | *(required)* | |
| `PINECONE_INDEX` | `image-embeddings` | |
| `PINECONE_CLOUD` / `PINECONE_REGION` | `aws` / `us-east-1` | Used only when creating the index |
| `PINECONE_CREATE_INDEX` | `true` | Create the index if absent |
| `PINECONE_NAMESPACE` | `""` | Optional namespace |
| `PINECONE_SCENE_NAMESPACE` | `scene` | Where scene vectors live. Must differ from `PINECONE_NAMESPACE` |
| `SCENE_ANALYSIS_ENABLED` | `true` | Run the vision probe on every ingest |
| `GEMINI_VISION_MODEL` | `gemini-2.5-flash` | Availability is per key — see below |
| `SCENE_THINKING` | `0` | Thought tokens bill at the output rate. A number is Gemini 2.5's `thinkingBudget`, a word is Gemini 3.x's `thinkingLevel`, blank sends neither |
| `SCENE_INDEX_TEXT` | `true` | Index the description too. **A second `embedContent` call per image** — see below |
| `SCENE_LOG_ENABLED` | `true` | Write the readable row per image to `image_scenes` (`SCENE_CSV_ENABLED` still read) |
| `RECORD_DB_HOST` | `""` | The PostgreSQL holding all three logs. **Blank falls back to `RECORD_DB_PATH`**; the host wins whenever it is set |
| `RECORD_DB_PATH` | `./image_data/records.sqlite3` | The local SQLite fallback — the same three tables, same statements. Blank this *and* the host to keep no record at all |
| `RECORD_DB_PORT` | `5432` | |
| `RECORD_DB_USER` / `RECORD_DB_PASSWORD` | `""` | The role `scripts/postgres_init.sql` creates |
| `RECORD_DB_NAME` | `uzi_image_analysis` | Not the visit database — see `DB_*` below |
| `RECORD_DB_POOL_SIZE` | `5` | Connections kept open. An ingest writes one row per URL at `BATCH_CONCURRENCY` in flight |
| `URL_LOG_ENABLED` | `true` | Log every URL sent to `/main/ingest`, successes and dead links alike (`URL_CSV_ENABLED` still read) |
| `MATCH_LOG_ENABLED` | `true` | Log every `/main/match` check — one row per candidate, misses included (`MATCH_CSV_ENABLED` still read) |
| `IMAGE_FETCH_ALLOWED_HOSTS` | `""` | Comma-separated host suffixes the server will fetch from. **Set this in production** |
| `IMAGE_FETCH_BLOCK_PRIVATE` | `true` | Refuse URLs resolving to loopback, RFC1918, link-local or metadata addresses |
| `IMAGE_FETCH_TIMEOUT_SECONDS` | `30` | Per-download timeout |
| `IMAGE_FETCH_MAX_REDIRECTS` | `3` | Each hop is re-checked against the guards above |
| `MATCH_COMPARE_SCENE` | `true` | `/match` also compares the scene answers. **One extra `generateContent` per check** |
| `MATCH_SCENE_WEIGHT` | `0.3` | How much scene evidence counts in the combined score. `0` = image-only ranking |
| `PRICE_VISION_INPUT_PER_M` | `0.30` | USD per million tokens, used to cost each image |
| `PRICE_VISION_OUTPUT_PER_M` | `2.50` | Thought tokens bill at this rate too |
| `PRICE_EMBED_PER_M` | `0.15` | |
| `STORE_IMAGE_FILES` | `false` | Keep a local copy of what the main API downloads. Off: the URL is the copy. The upload routes always store |
| `IMAGE_STORAGE_PATH` | `./image_data` | Where those copies live, when they are made |
| `PUBLIC_BASE_URL` | *(unset)* | Set behind a proxy; otherwise links use the request host |
| `SEED_SAMPLE_IMAGE` | `true` | Seed the bundled sample on startup |
| `MAX_UPLOAD_BYTES` | `10485760` | Enforced while streaming |
| `MAX_IMAGE_DIMENSION` | `3000` | Rejects images beyond 3000×3000 |
| `MAX_BATCH_SIZE` / `BATCH_CONCURRENCY` | `25` / `5` | |
| `SSL_CA_BUNDLE` | *(unset)* | PEM bundle for a TLS-inspecting corporate proxy |
| `SSL_VERIFY` | `true` | Last resort only — see [Corporate networks](#corporate-networks) |
| `LOG_LEVEL` | `INFO` | |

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

Each URL is downloaded, embedded, read by the vision probe, that description
embedded too, and both vectors written to Pinecone. One bad item does not fail
the request: every URL gets its own `results` entry with `status` `"success"` or
`"error"`, in the order submitted, each carrying the `source_url` it came from.

**The bytes are not kept.** The image was fetched from a URL that is now
recorded on the vector and in the log, so a second copy on this disk earns
nothing and grows without bound — `url` on each result is that same link. Set
`STORE_IMAGE_FILES=true` to keep a local copy as well, and `url` becomes the
local file route instead.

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
`image_data/scenes.csv` — for an install that has history worth keeping. Each
lands in a scratch table first and is folded in with an `ON CONFLICT`, because
`\copy` has no upsert of its own.

The application will also create any of the three tables itself if it is missing
(`RecordDatabase.ensure_table`), so a fresh install starts working before anyone
runs the migration. The migration is still the authority: it creates the
databases and the role, and `tests/test_record_db.py` fails if it and the record
modules ever disagree about a column.

### Before there is a server: the local file

`uzi_image_analysis` may not be hosted anywhere yet, and a blank `RECORD_DB_HOST`
used to mean *no log at all* — every check ran, answered, and was forgotten, with
`match_id` coming back null. That is the one outcome the match log exists to
prevent, so the fallback is a local SQLite file at `RECORD_DB_PATH`
(`./image_data/records.sqlite3` by default).

It is the same three tables, created from the same `CREATE_TABLE_SQL`, written
by the same `UrlRecordStore`, `MatchRecordStore` and `SceneRecordStore` through
the same statements. The stores keep speaking PostgreSQL and
`app/core/record_db_local.py` translates on the way through — and there is almost
nothing left to translate. SQLite has taken `ON CONFLICT ... DO UPDATE SET x =
EXCLUDED.x` since 3.24, resolves `VARCHAR(2048)`, `SMALLINT`, `BIGINT`,
`DECIMAL(16,8)` and `TIMESTAMP` to the affinity each column wants, and reads
`CREATE INDEX IF NOT EXISTS` verbatim. Two rewrites are left: `%s` → `?`, and
`LIMIT ALL` → `LIMIT -1`. One schema, two backends, no second dialect to keep in
step.

| | |
| --- | --- |
| **Which backend** | `RECORD_DB_HOST` set → PostgreSQL. Blank → the file. Both blank → no log |
| **Moving to PostgreSQL** | Fill in the host. Nothing else changes; `get_record_db()` picks it up |
| **Concurrency** | WAL, plus `busy_timeout`, so an ingest run at `BATCH_CONCURRENCY` is safe |
| **Threads** | One connection per thread — a SQLite connection belongs to the thread that opened it, and every caller arrives via `run_in_threadpool` |

`tests/test_record_db_local.py` drives all three stores against a real file and
does **not** skip, so on a machine with no server the logs are still covered end
to end.

It is a local file, not a shared one: two processes on two machines do not see
each other's log. That is the reason to move to PostgreSQL, and the only one.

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
    "dimensions": 3072,
    "stored_locally": false,                   // the URL is the copy
    "scene_indexed": true,
    "scene_vector_id": "img-8ada64...::scene",
    "vision_model": "gemini-2.5-flash",
    "usage": { "total_tokens": 1262, "cost_usd": 0.00059175 }
  },
  "scene": { /* the eight answers, scene_text, indexed, recorded */ },
  "comparison": { /* image_score, scene_score, agreement, combined_score */ }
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
`post_user`, `limit`, `max_cost`, `concurrency` — reads the newest links, and runs
the single-image check over each one. It is the same code path as `/main/match`
per link, so the threshold, the scene re-rank and the log row cannot drift from
the single-image answer.

```bash
curl -X POST http://localhost:8000/api/v1/main/db/check \
  -F date_from=2026-08-10 -F date_to=2026-08-17 \
  -F limit=100 -F max_cost=0.25 -F threshold=0.90 \
  -F index=true -F store_files=true
```

**Checked first, then saved — and the two saves are on different schedules.**

| What | When it is written | Switch |
| --- | --- | --- |
| The image file, under `IMAGE_STORAGE_PATH` | The moment the link downloads | `store_files`, defaults to `STORE_IMAGE_FILES` |
| The Pinecone vectors, and the URL-log row | After **that image's own search** | `index`, defaults to on |
| The match log row | After the run has also been compared against itself | `MATCH_LOG_ENABLED` |

The file is first because nothing about the disk changes what a search returns,
so the picture should not wait on a model call that might not answer — an image
whose check then failed still has a copy, and the row says so. The vectors are
second, and *after* the search rather than before it, because an image indexed
first comes back as its own nearest neighbour at 1.0 and pushes every real
candidate one place down the list. The log is last because a row written before
the batch pass would record a verdict that was then overturned.

Indexing is what makes the check **cumulative**: an image nothing was ever
compared against leaves the corpus empty, so every later window comes back clean
too. It costs a second reading of each image — `GET /main/db/links?index=true`
prices it that way, and the `max_cost` ceiling enforces the same arithmetic. Pass
`index=false` for a pure read that adds nothing; `store_files` is independent of
it, so a pure read can still keep the evidence it looked at.

`total_indexed`, `total_stored` and `total_index_failed` on the response are the
counts, and `indexed` / `stored_locally` on each row are the per-image answers.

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
verdicts do not depend on `concurrency`. It reuses the embeddings already computed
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
    "dimensions": 3072,
    "url": "http://127.0.0.1:8000/api/v1/images/invoice-001/file",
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
      "indexed": true,
      "scene_vector_id": "invoice-001::scene",
      "recorded": true,
      "message": null
    },
    "usage": {
      "vision_input_tokens": 803,
      "vision_output_tokens": 107,
      "vision_thought_tokens": 0,
      "image_embed_tokens": 258,
      "scene_embed_tokens": 61,
      "total_tokens": 1229,
      "cost_usd": 0.00055,
      "estimated": true
    }
  }],
  "total_processed": 1,
  "total_failed": 0,
  "usage": { "total_tokens": 1229, "cost_usd": 0.00055, "estimated": true }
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
| Embedding | `gemini-embedding-2:embedContent` | The 3072-float image vector |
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
| `scene_text`, `scene_vector_id`, `scene_indexed` | What was embedded, where it went |
| `vision_model` and five token columns | What answered, and what it spent |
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
`total_scene_embeddings`. **A gap between them means one side failed to write** —
a probe that never ran, or a CSV that could not be opened.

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

### Cost

Every ingest reports what it spent, per image and per batch, and the figure is
stored in the CSV so the corpus total is a sum rather than a guess.

Three billable calls per ingested image:

| Call | Billed as |
| --- | --- |
| `embedContent` on the image | 258 tokens @ `PRICE_EMBED_PER_M` |
| `generateContent` (the probe) | ~803 in @ input rate, 100–127 out @ output rate |
| `embedContent` on the answer | ~60 tokens @ `PRICE_EMBED_PER_M` (only when `SCENE_INDEX_TEXT=true`) |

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
embedding tokens are *counted*: 258 for an image (measured once with
`countTokens`, and flat regardless of file size because the image is resized
onto a fixed grid) and length/4 for text. Mixing a billed figure with a counted
one and presenting the total as invoiced would be wrong, so the flag says which
it is.

Thought tokens bill at the **output** rate and are reported separately for that
reason: one `gemini-3.5-flash` call left thinking unbounded burned 9,159 output
tokens on a single image — more than every other call in a whole session
combined.

`SCENE_INDEX_TEXT=true` also makes ingestion spend **two `embedContent` calls
per image instead of one**, so the free tier's 1,000/day ceiling covers 500
images a day, not 1,000. Set it to `false` to keep the answers as metadata on
the image vector and skip the second call.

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
    "image_id": "img-9f2c…",
    "url": "http://127.0.0.1:8000/api/v1/images/img-9f2c…/file",
    "stored": true,
    "indexed": false
  },
  "match": {
    "image_id": "invoice-001",
    "url": "http://127.0.0.1:8000/api/v1/images/invoice-001/file",
    "score": 0.94,
    "metadata": {"source": "upload", "mime_type": "image/jpeg"},
    "scene": {"scene": "Building Construction", "construction_state": "Masonry", "…": "…"},
    "comparison": {
      "image_score": 0.94,
      "scene_score": 0.87,
      "agreement": 0.71,
      "combined_score": 0.91,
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

### Two comparisons, not one

Image-vector similarity answers *do these two pictures look alike*. It says
nothing about whether they are the same kind of site at the same stage of work,
and two different sites shot in the same light can score higher against each
other than one site shot twice in different light.

So the scene answers give a second opinion, and it arrives in two forms that are
kept apart on purpose:

| Field | What it is | Where it comes from |
| --- | --- | --- |
| `image_score` | Cosine between the image vectors | The default namespace — unchanged from before |
| `scene_score` | Cosine between the two descriptions | The `scene` namespace, one filtered query for every candidate at once |
| `agreement` | Fraction of the structured fields that are literally equal | The candidate's recorded answers — its CSV row, or the vector's own metadata; free either way, and checkable by eye |
| `combined_score` | `(1-w)·image + w·mean(scene_score, agreement)` | `w` = `MATCH_SCENE_WEIGHT` |

Three rules make this safe to turn on:

- **The image search still chooses the candidates.** Scene evidence only
  re-orders them. Widening the candidate set would change what `/match` means,
  and the fraud thresholds are calibrated on image-to-image scores.
- **`score` stays the image similarity** whichever way the list was ordered.
  `ranked_by` says which score did the ordering (`"image"` or `"combined"`).
- **No scene evidence ⇒ no change.** With neither signal available,
  `combined_score` *is* the image score, so an un-probed image ranks exactly as
  it always did. `MATCH_SCENE_WEIGHT=0` does the same thing globally.

Two judgement calls worth knowing: two *empty* equipment lists count as
agreement, not disagreement — "neither picture has machinery in it" is a match,
and scoring it zero would push every pair of people-only photos down the
ranking. And a field the stored record has no value for is *skipped*, not
counted against the match, so a row written before a field existed does not drag
its image down.

**Cost:** scene comparison adds one `generateContent` and one `embedContent` per
check, about **$0.0005**. A check that sets `index_query=true` reuses the
ingest's probe rather than paying for a second look at the same picture.

**`store_query` / `index_query` are the caller's decision.** By default the
upload is saved so its link works, but is *not* indexed — repeated searching
therefore never grows the corpus. Set `index_query=true` to make search double
as ingestion; when you do, the row this request just wrote is excluded from its
own results so it cannot trivially match itself.

**A copy already on file comes back like any other hit,** scoring 1.0. That the
submitted picture is already in the database is the answer a check is asking
for, so it is not filtered out.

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

## Offline tooling

Scripts under [`scripts/`](scripts/) work the sample dataset in `test data/`.

| Script | Purpose |
| --- | --- |
| `ingest_visits.py` | Joins the visit CSV to the downloaded selfies, embeds them, upserts to Pinecone, and caches every vector to `artifacts/embeddings_cache.npz` |
| `analyze_thresholds.py` | Scores every pair in the sample, buckets them into the four stages, and writes the threshold charts and `threshold_summary.json` |
| `cost_model.py` | Monthly running cost on AWS ap-south-1, from AWS's own published rates |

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
| `GET /api/v1/images/{id}/file` | The image bytes — what every `url` points at |
| `GET /api/v1/images/{id}` | Metadata, link, and the image's scene record |
| `DELETE /api/v1/images/{id}` | Remove the image vector, its scene vector, its CSV row *and* the file; 404 if absent |
| `POST /api/v1/search/image` | Top-K similar images, each with its scene record attached |
| `POST /api/v1/search/text` | Text-to-image search (shared embedding space) |
| `POST /api/v1/search/scene` | Text-to-*description* search over the scene namespace; hits are returned under the image id they describe |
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
