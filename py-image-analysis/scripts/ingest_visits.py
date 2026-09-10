"""Ingest visit selfies into Pinecone, keyed by user and tagged with GPS.

Joins the downloaded image files against the visit CSV (which carries the
`post_user`, `latitude` and `longitude` for every selfie), embeds each image
with Gemini, and upserts the vector plus its metadata into Pinecone.

Every embedding is also written to a local .npz cache. The threshold analysis
runs entirely off that cache, so exploring cut-offs costs no API calls and no
Pinecone reads.

Usage:
    python scripts/ingest_visits.py --users 20
    python scripts/ingest_visits.py --users 20 --dry-run     # cost preview only
    python scripts/ingest_visits.py --users 20 --no-upsert   # embed + cache only
"""
import argparse
import asyncio
import base64
import csv
import hashlib
import json
import os
import sys
import time
from collections import OrderedDict, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import numpy as np
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

load_dotenv(ROOT / ".env")

# `test data/` was deleted on 2026-09-09 (1.43 GiB: 59,183 selfies and the
# two CSV exports). This path therefore resolves to nothing until the corpus
# is rebuilt -- `scripts/download_visit_images.py` is the rebuild tool, and it
# needs a fresh export from the CRM MySQL, which is still the live source.
DEFAULT_CSV = ROOT / "test data" / "Visit images 1.csv"
DEFAULT_IMAGES = ROOT / "test data" / "visit_images_by_user_2"
ARTIFACTS = ROOT / "artifacts"

MIME_BY_SUFFIX = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--csv", type=Path, default=DEFAULT_CSV)
    p.add_argument("--images", type=Path, default=DEFAULT_IMAGES)
    p.add_argument("--out", type=Path, default=ARTIFACTS)
    p.add_argument("--users", type=int, default=20, help="How many distinct users to ingest (CSV order)")
    p.add_argument("--limit-per-user", type=int, default=0, help="Cap images per user (0 = no cap)")
    p.add_argument("--concurrency", type=int, default=8, help="Parallel Gemini requests")
    p.add_argument("--batch-size", type=int, default=100, help="Vectors per Pinecone upsert call")
    p.add_argument("--namespace", default=os.getenv("PINECONE_NAMESPACE", ""))
    p.add_argument("--dry-run", action="store_true", help="Report what would be embedded, then stop")
    p.add_argument("--no-upsert", action="store_true", help="Embed and cache, but skip Pinecone")
    p.add_argument("--resume", action="store_true", default=True, help="Reuse vectors already in the cache")
    p.add_argument("--no-resume", dest="resume", action="store_false")
    return p.parse_args()


# --- CSV / file join --------------------------------------------------------


def load_csv_rows(csv_path: Path) -> List[Dict[str, str]]:
    with open(csv_path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def build_manifest(rows, images_dir: Path, n_users: int, limit_per_user: int):
    """Pair every CSV row with its downloaded file, for the first N users.

    A row without a file on disk is skipped: the download step is best-effort
    and a handful of S3 objects fail to fetch.
    """
    ordered_users: "OrderedDict[str, None]" = OrderedDict()
    for row in rows:
        user = (row.get("post_user") or "").strip()
        if user:
            ordered_users.setdefault(user, None)

    selected = list(ordered_users)[:n_users] if n_users > 0 else list(ordered_users)
    selected_set = set(selected)

    manifest: List[Dict[str, Any]] = []
    per_user = defaultdict(int)
    missing = 0

    for row in rows:
        user = (row.get("post_user") or "").strip()
        if user not in selected_set:
            continue
        url = (row.get("selfieimage_s3") or "").strip()
        if not url:
            continue
        if limit_per_user and per_user[user] >= limit_per_user:
            continue

        filename = url.rsplit("/", 1)[-1]
        path = images_dir / user / filename
        if not path.exists():
            missing += 1
            continue

        lat = _to_float(row.get("latitude"))
        lon = _to_float(row.get("longitude"))

        manifest.append({
            "image_id": Path(filename).stem,
            "path": str(path),
            "filename": filename,
            "post_user": user,
            "dealer_id": (row.get("dealer_id") or "").strip(),
            "date": (row.get("date") or "").strip(),
            "entry_timestamp": (row.get("entry_timestamp") or "").strip(),
            "latitude": lat,
            "longitude": lon,
            "source_url": url,
        })
        per_user[user] += 1

    return selected, manifest, missing


def _to_float(value) -> Optional[float]:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    # 0,0 is the null island the app writes when the GPS fix failed.
    if parsed == 0.0:
        return None
    return parsed


def dedupe_by_content(manifest):
    """Group entries by the sha256 of their bytes.

    The same selfie re-submitted under a different row is exactly the signal
    this project is looking for, so both rows keep their own vector id -- but
    identical bytes only need to be sent to Gemini once.
    """
    by_sha: "OrderedDict[str, List[Dict[str, Any]]]" = OrderedDict()
    for entry in manifest:
        digest = hashlib.sha256(Path(entry["path"]).read_bytes()).hexdigest()
        entry["content_sha256"] = digest
        by_sha.setdefault(digest, []).append(entry)
    return by_sha


# --- embedding --------------------------------------------------------------


def _is_daily_quota(response) -> bool:
    """True when a 429 names a per-day quota rather than a per-minute one."""
    try:
        error = response.json().get("error", {})
    except ValueError:
        return False
    if "PerDay" in json.dumps(error.get("details", [])):
        return True
    return "PerDay" in error.get("message", "")


class DailyQuotaExhausted(RuntimeError):
    """The project's per-day free-tier embedding quota is spent.

    Distinct from an ordinary 429: a per-minute limit clears with a backoff, a
    per-day one does not, so retrying it just burns hours to produce nothing.
    """


class Embedder:
    """Minimal direct Gemini embedding client with retry + concurrency limit."""

    RETRYABLE = {408, 429, 500, 502, 503, 504}

    def __init__(self, concurrency: int, max_retries: int = 4):
        self.api_key = os.environ["GEMINI_API_KEY"]
        self.model = os.getenv("GEMINI_EMBEDDING_MODEL", "gemini-embedding-2").removeprefix("models/")
        self.base_url = os.getenv("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
        self.max_retries = max_retries
        self.semaphore = asyncio.Semaphore(concurrency)
        verify = os.getenv("SSL_CA_BUNDLE") or (os.getenv("SSL_VERIFY", "true").lower() != "false")
        self.client = httpx.AsyncClient(timeout=90.0, verify=verify)

    async def embed(self, image_bytes: bytes, mime_type: str) -> List[float]:
        url = f"{self.base_url}/models/{self.model}:embedContent"
        payload = {
            "content": {"parts": [{"inlineData": {"mimeType": mime_type, "data": base64.b64encode(image_bytes).decode()}}]},
            "taskType": "RETRIEVAL_DOCUMENT",
        }
        async with self.semaphore:
            for attempt in range(self.max_retries + 1):
                last = attempt == self.max_retries
                try:
                    response = await self.client.post(url, params={"key": self.api_key}, json=payload)
                except httpx.RequestError as exc:
                    if last:
                        raise RuntimeError(f"network error: {type(exc).__name__}") from None
                    await asyncio.sleep(min(2**attempt, 30))
                    continue

                if response.status_code == 429 and _is_daily_quota(response):
                    raise DailyQuotaExhausted(
                        "Gemini per-day embedding quota is exhausted for this project"
                    )

                if response.status_code in self.RETRYABLE and not last:
                    retry_after = response.headers.get("Retry-After")
                    delay = float(retry_after) if retry_after and retry_after.isdigit() else min(2**attempt, 30)
                    await asyncio.sleep(min(delay, 30))
                    continue

                if response.status_code != 200:
                    # Never echo httpx's message: the API key rides in the URL.
                    detail = ""
                    try:
                        detail = response.json().get("error", {}).get("message", "")
                    except ValueError:
                        pass
                    raise RuntimeError(f"gemini {response.status_code}: {detail[:200]}")

                values = response.json().get("embedding", {}).get("values")
                if not values:
                    raise RuntimeError("gemini returned no embedding")
                return values
        raise RuntimeError("unreachable")

    async def close(self):
        await self.client.aclose()


# --- cache ------------------------------------------------------------------


def load_cache(cache_path: Path):
    """Return {sha256: vector} from a previous run, or an empty dict."""
    if not cache_path.exists():
        return {}
    data = np.load(cache_path, allow_pickle=False)
    return {sha: vec for sha, vec in zip(data["shas"].tolist(), data["vectors"])}


def save_cache(cache_path: Path, vectors_by_sha):
    shas = list(vectors_by_sha)
    matrix = np.asarray([vectors_by_sha[s] for s in shas], dtype=np.float32)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(cache_path, shas=np.asarray(shas), vectors=matrix)


# --- main -------------------------------------------------------------------


async def embed_all(by_sha, cache, concurrency: int, cache_path: Path, checkpoint_every: int = 200):
    """Embed one representative image per distinct sha, skipping cached ones.

    The cache is flushed every `checkpoint_every` successes. Embeddings are
    metered and, on the free tier, capped per day -- losing a partial run to a
    quota wall would mean paying for the same vectors twice, or waiting another
    day to re-earn them.
    """
    pending = [(sha, entries[0]) for sha, entries in by_sha.items() if sha not in cache]
    print(f"embedding {len(pending)} new images ({len(by_sha) - len(pending)} already cached)", flush=True)
    if not pending:
        return {}, [], False

    embedder = Embedder(concurrency)
    results: Dict[str, List[float]] = {}
    failures: List[Dict[str, str]] = []
    done = 0
    since_checkpoint = 0
    quota_hit = asyncio.Event()
    started = time.monotonic()
    lock = asyncio.Lock()

    async def worker(sha: str, entry: Dict[str, Any]):
        nonlocal done, since_checkpoint
        if quota_hit.is_set():
            return
        path = Path(entry["path"])
        mime = MIME_BY_SUFFIX.get(path.suffix.lower(), "image/jpeg")
        try:
            vector = await embedder.embed(path.read_bytes(), mime)
            async with lock:
                results[sha] = vector
                since_checkpoint += 1
                if since_checkpoint >= checkpoint_every:
                    save_cache(cache_path, {**cache, **results})
                    since_checkpoint = 0
                    print(f"  checkpoint: {len(cache) + len(results)} vectors on disk", flush=True)
        except DailyQuotaExhausted:
            # Every other in-flight task will hit the same wall; stopping now
            # keeps the run from spending hours retrying a limit that only
            # resets tomorrow.
            if not quota_hit.is_set():
                print("  daily Gemini quota exhausted -- stopping early", flush=True)
            quota_hit.set()
        except Exception as exc:
            async with lock:
                failures.append({"image_id": entry["image_id"], "error": str(exc)})
        finally:
            async with lock:
                done += 1
                if done % 50 == 0 or done == len(pending):
                    rate = done / max(time.monotonic() - started, 1e-6)
                    eta = (len(pending) - done) / max(rate, 1e-6)
                    print(f"  {done}/{len(pending)}  {rate:.1f} img/s  eta {eta/60:.1f} min  "
                          f"ok={len(results)} failed={len(failures)}", flush=True)

    try:
        await asyncio.gather(*(worker(sha, entry) for sha, entry in pending))
    finally:
        await embedder.close()

    return results, failures, quota_hit.is_set()


def upsert_to_pinecone(manifest, vectors_by_sha, namespace: str, batch_size: int):
    """Push one vector per manifest row (duplicates share an embedding)."""
    from pinecone import Pinecone

    client = Pinecone(api_key=os.environ["PINECONE_API_KEY"])
    index_name = os.getenv("PINECONE_INDEX", "image-embeddings")
    index = client.Index(index_name)

    vectors = []
    for entry in manifest:
        vector = vectors_by_sha.get(entry["content_sha256"])
        if vector is None:
            continue
        metadata = {
            "post_user": entry["post_user"],
            "dealer_id": entry["dealer_id"],
            "date": entry["date"],
            "entry_timestamp": entry["entry_timestamp"],
            "filename": entry["filename"],
            "content_sha256": entry["content_sha256"],
            "source_url": entry["source_url"],
            "mime_type": MIME_BY_SUFFIX.get(Path(entry["filename"]).suffix.lower(), "image/jpeg"),
        }
        # Range filters ($gte/$lte) only work on numbers, so the bounding-box
        # pre-filter needs these stored as floats, not strings.
        if entry["latitude"] is not None and entry["longitude"] is not None:
            metadata["latitude"] = float(entry["latitude"])
            metadata["longitude"] = float(entry["longitude"])
            metadata["has_gps"] = True
        else:
            metadata["has_gps"] = False

        vectors.append({"id": entry["image_id"], "values": [float(x) for x in vector], "metadata": metadata})

    total = 0
    for start in range(0, len(vectors), batch_size):
        chunk = vectors[start:start + batch_size]
        index.upsert(vectors=chunk, namespace=namespace or "")
        total += len(chunk)
        print(f"  upserted {total}/{len(vectors)}")
    return total


def write_manifest(out_dir: Path, manifest):
    out_dir.mkdir(parents=True, exist_ok=True)
    fields = ["image_id", "post_user", "dealer_id", "date", "entry_timestamp",
              "latitude", "longitude", "content_sha256", "filename", "path", "source_url"]
    with open(out_dir / "manifest.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(manifest)


def main():
    args = parse_args()
    out_dir = args.out
    cache_path = out_dir / "embeddings_cache.npz"

    rows = load_csv_rows(args.csv)
    users, manifest, missing = build_manifest(rows, args.images, args.users, args.limit_per_user)

    print(f"users selected: {len(users)} -> {users}")
    print(f"rows matched to files: {len(manifest)}  (rows without a downloaded file: {missing})")
    no_gps = sum(1 for e in manifest if e["latitude"] is None)
    print(f"rows without usable GPS: {no_gps}")

    by_sha = dedupe_by_content(manifest)
    print(f"distinct images by content: {len(by_sha)} (byte-identical duplicates: {len(manifest) - len(by_sha)})")

    cache = load_cache(cache_path) if args.resume else {}
    to_embed = sum(1 for sha in by_sha if sha not in cache)
    print(f"gemini calls needed: {to_embed}")

    if args.dry_run:
        print("dry run -- stopping before any API call")
        return

    new_vectors, failures, quota_hit = asyncio.run(
        embed_all(by_sha, cache, args.concurrency, cache_path)
    )
    cache.update(new_vectors)
    save_cache(cache_path, cache)
    print(f"cache written: {cache_path} ({len(cache)} vectors)")

    if failures:
        (out_dir / "failures.json").write_text(json.dumps(failures, indent=2), encoding="utf-8")
        print(f"{len(failures)} embeddings failed -- see artifacts/failures.json")

    write_manifest(out_dir, manifest)
    print(f"manifest written: {out_dir / 'manifest.csv'}")

    if quota_hit:
        remaining = sum(1 for sha in by_sha if sha not in cache)
        print(f"\nSTOPPED EARLY: {remaining} images still unembedded.")
        print("The free tier allows 1,000 embed requests per day per model. Either enable "
              "billing on the Gemini project, or re-run this command tomorrow -- the cache "
              "makes the re-run resume where this one left off.")

    if args.no_upsert:
        print("--no-upsert set, skipping Pinecone")
        return

    print(f"upserting to Pinecone index '{os.getenv('PINECONE_INDEX', 'image-embeddings')}' namespace='{args.namespace}'")
    total = upsert_to_pinecone(manifest, cache, args.namespace, args.batch_size)
    print(f"done: {total} vectors in Pinecone")


if __name__ == "__main__":
    main()
