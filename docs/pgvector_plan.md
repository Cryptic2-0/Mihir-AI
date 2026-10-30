# pgvector for the look-alike search: plan and runbook

Status: **planned, not done.** Prepared 14 October 2026 from a read-only look at the
stage AWS account and the stage database server. Nothing on the server has been
changed.

## Why

Every upload is compared with the closest-looking photos anywhere in the corpus (the
"look-alikes anywhere" source). Today that search downloads **every** stored vector
from Postgres to the API and compares them in Python:

| Photos in the corpus | Data pulled per upload | Time per upload |
|---|---|---|
| 314 (start of the fill) | 2 MB | instant |
| 10,000 (first fill, running now) | about 60 MB | a few seconds |
| 132,000 (every IHB visit since 1 April) | about 800 MB | not workable |

With **pgvector**, Postgres keeps an index of the vectors and returns only the nearest
10 (a few KB), in roughly 10–50 ms even at 132,000 photos. Nothing large crosses the
VPN, the API needs no extra memory, and the API, the watcher and the scripts all get
the same fast search. The index is approximate. Reused photos score 0.94 or higher,
so they are found reliably, and an exact check is still possible in SQL.

## The stage database server (checked 14 October 2026)

| | |
|---|---|
| EC2 instance | **Stage Database**, `i-0aec356d46321ca3b`, Mumbai (ap-south-1a) |
| Size | r8g.xlarge (ARM / Graviton) |
| Address | private only, `10.10.141.234` (`db.prv.stage.buildyn.com`) |
| Disk | one 80 GiB gp3 volume, `vol-0f23fa01b624d85e0`, not encrypted |
| Access | SSH over the VPN with the `ssml-main` key pair; not managed by Systems Manager, so no browser shell |
| Postgres | 15.18 in Docker, official `postgres` image, data in `/var/lib/postgresql/data` |
| Also on this server | the CRM MySQL (port 3306) |
| pgvector | **not installed**: `pg_available_extensions` has no `vector` |
| Admin database login | is a superuser; pgvector needs no startup setting (`shared_preload_libraries` is empty) |

Other Postgres databases on the same server: `uzi_ai_pjp`, `hoppscotch` and
`uzi_buildyn_chatbot`. **Restarting the Postgres container restarts them too**, so tell
their owners first. The CRM MySQL is not affected by a Postgres restart.

## The disk filled up on 14 October

At about 13:10 IST Postgres reported `could not extend file ... No space left on device`.
The CRM MySQL refused connections and then answered very slowly until about 15:00.
Nothing alerted anyone, because **disk usage is not monitored**. CloudWatch has only the
default EC2 and EBS metrics for this server, and none of them says how full the disk is.

What the disk holds, as far as the databases can see:

| What | Size |
|---|---|
| CRM MySQL (`shyamhpz_shyamsteel`) | 28.6 GiB (largest: `dealer_master_change_log` 2.5, `dealerhistory` 2.3, `dealer_conversion_all` 1.6, `tour_tbl` 1.6) |
| Postgres, all databases | 4.7 GiB (`uzi_ai_pjp` 4.5; this service's `uzi_image_analysis` 0.13) |
| Postgres write-ahead log | 0.5 GiB |
| **Not visible from the databases** | **about 46 GiB**: likely MySQL binary logs, Docker images and container logs, temporary files, the OS |

To see the real numbers, on the server:

```bash
df -h /
sudo du -xh --max-depth=2 /var/lib | sort -h | tail -20
docker system df
docker exec <mysql container> mysql -u root -p -e "SHOW BINARY LOGS;"
```

**To get a link that shows it, install the CloudWatch agent** on the instance with the
`disk_used_percent` metric, and add an alarm at 80%. The graph then appears in
CloudWatch → Metrics → CWAgent → InstanceId `i-0aec356d46321ca3b`.

## Options

| Option | What it takes | Verdict |
|---|---|---|
| **A. Switch the Postgres image to `pgvector/pgvector:pg15`** | A few seconds of Postgres downtime; the same data folder is reused | **Recommended.** It is permanent and survives the container being recreated. |
| B. `apt-get install postgresql-15-pgvector` inside the running container | No restart | Stopgap only: it is lost whenever the container is recreated. |
| C. No pgvector: keep the vectors in the API's memory | Code only; about 400–800 MB of RAM per process at 132,000 photos | Works without anyone touching the server, but each process loads its own copy. |
| D. Move this database to Amazon RDS for PostgreSQL (pgvector built in) | A migration project | Not needed for this; worth considering if the server keeps running out of disk. |

## Runbook for option A

Who: someone with the VPN, the `ssml-main` key and Docker access on the server does
steps 1–6. Steps 7–10 can be done from this repo with the admin database login. Total
time is about 30–60 minutes. Postgres is down for a few seconds in step 5.

1. **Snapshot the disk.** EC2 → Volumes → `vol-0f23fa01b624d85e0` → Actions → Create
   snapshot. This is safe while the server is running.
2. **Grow the disk** (it filled up today). EC2 → Volumes → Actions → Modify volume,
   80 → 120 GiB, with no downtime. Then on the server:
   ```bash
   lsblk                           # find the disk and partition names
   sudo growpart /dev/nvme0n1 1    # names may differ; use what lsblk shows
   sudo resize2fs /dev/nvme0n1p1   # or: sudo xfs_growfs /   (depends on the filesystem)
   df -h /
   ```
3. **Log in:** `ssh -i ssml-main.pem ubuntu@10.10.141.234` (or `ec2-user@`, depending on
   the OS).
4. **Find the container and back up:**
   ```bash
   docker ps --format '{{.Names}}  {{.Image}}' | grep -i postgres
   docker inspect <container> --format '{{ index .Config.Labels "com.docker.compose.project.working_dir" }}'
   docker exec <container> pg_dumpall -U <admin user> > stage_pg_$(date +%F).sql
   ```
5. **Switch the image**, keeping it at **pg15**. A pg16 or pg17 image will not start on
   this data.
   - Docker Compose: change `image: postgres:15` to `image: pgvector/pgvector:pg15`, then
     `docker compose pull <service> && docker compose up -d <service>`.
   - Plain `docker run`: `docker stop` and `docker rm` the container, then run the same
     command again with only the image name changed. Keep the same volume (`-v`), port
     and environment variables.
6. **Check it is available:**
   ```bash
   docker exec <container> psql -U <admin user> -d uzi_image_analysis \
     -c "SELECT name, default_version FROM pg_available_extensions WHERE name = 'vector';"
   ```
7. **Enable it** in this service's database, as the admin user:
   `CREATE EXTENSION IF NOT EXISTS vector;`
8. **Add the column and the index**, as the table's owner or the admin:
   ```sql
   ALTER TABLE image_vectors ADD COLUMN IF NOT EXISTS embedding_v vector(1536);
   -- run the backfill script (step 9) before the index, so it is built once
   CREATE INDEX CONCURRENTLY IF NOT EXISTS image_vectors_idx_embedding_v
     ON image_vectors USING hnsw (embedding_v vector_cosine_ops);
   ```
9. **Code changes in this repo** (`app/core/vector_store_pg.py`):
   - `search` runs `ORDER BY embedding_v <=> %s::vector LIMIT k` when the column exists,
     and falls back to today's scan when it does not.
   - `upsert` writes both the existing `embedding` (BYTEA) and `embedding_v`.
   - A one-off script copies the existing BYTEA vectors into `embedding_v`.
10. **Verify.** For 50 random photos, compare the top 10 from the old scan with the
    pgvector top 10 (they should agree almost entirely) and time both. Then restart the
    API.

**Rollback.** Drop the index and the column, then run `DROP EXTENSION vector;` **before**
switching the image back to `postgres:15`. Otherwise a table that still uses the
`vector` type cannot be read by an image without pgvector.

## Sizes and cost

- A 1,536-number vector is about 6 KB. At 132,000 photos that is about 0.8 GB of
  vectors plus roughly the same again for the HNSW index: **about 2 GB in total**. The
  index build takes a few minutes.
- pgvector itself is free and open source. Growing the disk by 40 GiB costs a few
  dollars a month at gp3 prices (see the EBS pricing page for Mumbai).

## Until then

The look-alike search works as it is up to roughly 10,000 photos. If the corpus fill
goes further before pgvector is in place, do option C first so uploads do not slow
down.

## Filtered searches, and how to know the index is not missing duplicates

A search with a metadata filter (one user, one area: the fraud stages) used to read every
vector of the namespace and filter it in Python. It now runs the filter in SQL and reads
back only the rows that pass: up to `VECTOR_FILTER_EXACT_MAX` (2,000) are scored exactly,
which covers a user or an area. A looser filter walks the HNSW index with the filter
applied (pgvector 0.8's iterative scan), and if that returns fewer than asked for, the
matching rows are read in batches and scored exactly. The scan is still the answer when the
server has no pgvector, when a filter cannot be written exactly in SQL, and when the SQL
filter fails (a row whose metadata is not JSON).

The index is approximate, so measure what it misses against the exact answer, on
photographs already in the corpus, before and after a pgvector upgrade or an index change:

```
python -m scripts.measure_vector_recall --sample 500 --top-k 10 --filtered
python -m scripts.measure_vector_recall --labels pairs.csv      # human-judged same-photo pairs
```

The number to watch is **duplicate recall** (exact neighbours at 0.95 and above that the
index also returned); the command exits 1 when it is below 0.99. Run it close to the
database: the exact pass reads the namespace once.

Not yet done: the metadata is `TEXT`, so the filter parses it as jsonb per row. A stored
`jsonb` column with an expression or GIN index would make a filtered search independent of
the corpus size, at the price of an `ALTER TABLE` on a table whose rows carry 6 KB vectors.
