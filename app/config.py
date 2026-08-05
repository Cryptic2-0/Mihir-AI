"""Application configuration using Pydantic Settings."""
from typing import Optional

from pydantic_settings import BaseSettings, SettingsConfigDict
from functools import lru_cache


class Settings(BaseSettings):
    """App settings loaded from environment variables."""

    # --- Embedding provider -------------------------------------------------
    gemini_api_key: str
    # gemini-embedding-2 is multimodal (text + image); embedding-001 was text-only and is retired.
    gemini_embedding_model: str = "gemini-embedding-2"
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    gemini_max_retries: int = 3
    gemini_timeout_seconds: float = 60.0
    # Corporate TLS-inspecting proxies (Fortinet, Zscaler, Palo Alto) re-sign
    # HTTPS with their own CA. Point this at that CA's PEM bundle to keep
    # certificate verification on. SSL_VERIFY=false disables verification
    # entirely and is a last resort -- it exposes the API key to any MITM.
    ssl_ca_bundle: Optional[str] = None
    ssl_verify: bool = True
    # gemini-embedding-2 returns 3072 floats; the Pinecone index must match.
    embedding_dimension: int = 3072

    # --- Scene analysis -----------------------------------------------------
    # embedContent cannot answer questions about a picture: a text part sitting
    # next to an image is embedded, not obeyed. Anything the pipeline needs to
    # *know* about an image comes from a second call, to generateContent.
    # Disabled, ingestion behaves exactly as it did before this existed.
    scene_analysis_enabled: bool = True
    gemini_vision_model: str = "gemini-2.5-flash"
    # Thought tokens bill at the output rate, and this probe does not need any.
    # A number is sent as Gemini 2.5's `thinkingBudget`, a word as Gemini 3.x's
    # `thinkingLevel` (3.x answers the old field with a 400), blank sends
    # neither.
    scene_thinking: str = "0"
    # Embed the scene description and index it as its own vector. This is a
    # SECOND embedContent call per image, so on the free tier's 1,000/day
    # ceiling it halves how many images can be ingested in a day. Off keeps the
    # description as metadata on the image vector and skips the extra call.
    scene_index_text: bool = True
    # The readable copy of the same answers, one row per image, joined to the
    # vectors by image_id. The vector is what ranking runs on; this is what a
    # person opens, exports and audits. See app/core/scene_record.py.
    scene_csv_enabled: bool = True
    scene_csv_path: str = "./image_data/scenes.csv"

    # --- The URL log --------------------------------------------------------
    # The main API takes links, not uploads, so the URL is the input -- and it
    # is the one thing neither Pinecone nor scenes.csv is keyed by. Every URL
    # submitted to /main/ingest gets a row here, successes and dead links
    # alike, written in the dialect MySQL's LOAD DATA reads. The CREATE TABLE
    # and LOAD DATA statements are generated next to the CSV as
    # urls_schema.sql. See app/core/url_record.py.
    url_csv_enabled: bool = True
    url_csv_path: str = "./image_data/urls.csv"

    # --- The match log ------------------------------------------------------
    # A match is a read, but "who checked what, and what came back" is the
    # audit question this service exists to answer, and Pinecone records
    # nothing about a query. Every /main/match call therefore writes one row
    # per candidate it considered -- ranked, scored and joined to the ingested
    # image by candidate_image_id -- in the same MySQL-loadable dialect as the
    # URL log. See app/core/match_record.py.
    match_csv_enabled: bool = True
    match_csv_path: str = "./image_data/matches.csv"

    # --- Matching -----------------------------------------------------------
    # /match compares the uploaded image against the corpus twice: by image
    # vector, and by what the vision model says is in it. This is the weight
    # the scene evidence carries in the combined score; 0 restores the
    # image-only ranking exactly.
    match_scene_weight: float = 0.3
    # Scene comparison costs one generateContent + one embedContent per match
    # call, on top of the image embed. Off, /match behaves as it did before.
    match_compare_scene: bool = True
    # The bar a candidate has to clear to be presented as *the* match. Below
    # it the main API returns no primary at all and says so, rather than
    # putting a weak best-of-a-bad-lot picture side by side with the query;
    # the candidates are still returned underneath as alternatives. Measured
    # against the image-vector score, which is what the fraud cut-offs below
    # are calibrated on.
    match_primary_threshold: float = 0.90

    # --- Fetching images by URL ---------------------------------------------
    # The main ingest/match API accepts a link as well as an upload. These
    # bound what the server will go and fetch on a caller's behalf.
    image_fetch_timeout_seconds: float = 30.0
    image_fetch_max_redirects: int = 3
    # Comma-separated host suffixes; empty allows any public host. Set this in
    # production -- an allow-list is the only real defence against a caller
    # using this endpoint to reach something inside the network.
    image_fetch_allowed_hosts: str = ""
    # Reject URLs resolving to loopback, RFC1918, link-local or metadata
    # addresses. Only turn this off to fetch from a host on the private network
    # on purpose.
    image_fetch_block_private: bool = True

    # --- Pricing ------------------------------------------------------------
    # USD per million tokens, used to cost each image. Defaults are the list
    # rates for gemini-2.5-flash and gemini-embedding; override them here
    # rather than in code when Google republishes.
    price_vision_input_per_m: float = 0.30
    price_vision_output_per_m: float = 2.50
    price_embed_per_m: float = 0.15

    # --- Pinecone -----------------------------------------------------------
    pinecone_api_key: str
    pinecone_index: str = "image-embeddings"
    pinecone_namespace: str = ""
    # Scene vectors are text, not images, so they get their own namespace.
    # Sharing one would put them in the results of every image search and in
    # front of fraud thresholds that are calibrated on image-to-image scores.
    pinecone_scene_namespace: str = "scene"
    pinecone_cloud: str = "aws"
    pinecone_region: str = "us-east-1"
    pinecone_create_index: bool = True
    pinecone_timeout_seconds: int = 120

    # --- Image file storage -------------------------------------------------
    # Keep a local copy of the bytes the main API downloads. Off: the URL the
    # image came from is the copy, so there is nothing to store -- the link in
    # every response points at the source, and the disk stays flat no matter
    # how many images are ingested. Turn it on only if the source links expire
    # or the corpus has to outlive them.
    #
    # This governs the main API alone. The older upload routes
    # (POST /api/v1/images, POST /api/v1/match) always store, because bytes
    # posted as a file have no other home and would otherwise be unreachable.
    store_image_files: bool = False
    # Where those copies go, when they are made at all.
    image_storage_path: str = "./image_data"
    # Set when the API is behind a proxy or public hostname; otherwise links
    # are derived from the incoming request.
    public_base_url: Optional[str] = None
    seed_sample_image: bool = True

    # --- Upload limits ------------------------------------------------------
    max_upload_bytes: int = 10 * 1024 * 1024
    max_image_dimension: int = 3000
    max_batch_size: int = 25
    batch_concurrency: int = 5

    # --- Fraud detection ----------------------------------------------------
    # Defaults are the cut-offs read off the 20-user sample by
    # scripts/analyze_thresholds.py; re-run it after ingesting more users.
    fraud_same_area_radius_m: float = 100.0
    fraud_cross_user_radius_m: float = 500.0
    # At or above this the submission is treated as an image already on file:
    # reported as a duplicate and not stored.
    fraud_duplicate_threshold: float = 0.95
    # Suspicious reuse, but not certain enough to refuse the upload.
    fraud_high_threshold: float = 0.90
    # A different user submitting the same picture is worth flagging sooner.
    fraud_cross_user_threshold: float = 0.90
    # Below this, prior visits to the same spot look nothing like this one.
    fraud_mismatch_threshold: float = 0.55
    fraud_top_k: int = 10

    # --- Server -------------------------------------------------------------
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    log_level: str = "INFO"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
