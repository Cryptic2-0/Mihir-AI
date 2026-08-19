"""Application configuration using Pydantic Settings."""
from typing import Optional

from pydantic import AliasChoices, Field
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
    # A ceiling on the questionnaire's answer, not a reservation: a call capped
    # here that uses 1,343 tokens bills 1,343.
    #
    # Measured across 145 real answers, the largest honest one was 714 output
    # tokens. Every field is now bounded in the schema, so the arithmetic worst
    # case is 1,542 tokens even if the entire transcription comes back in a
    # non-Latin script -- Odia and Bengali tokenise at roughly one token per
    # character, against four for Latin, which is why the five images that ever
    # blew this cap were all Odia or Bengali. 2,000 is that worst case plus 23%.
    #
    # The cap does not decide correctness. A repetition loop does not overshoot
    # slightly; it runs to whatever ceiling exists. What the cap decides is the
    # PRICE of a failure: at 10,000 a runaway cost $0.025, at 2,000 it costs
    # $0.005.
    scene_max_output_tokens: int = 2000
    # Zero, and not configurable higher without a reason: the same photograph
    # has to produce the same row, or answers cannot be counted or compared
    # across a re-run. Raise it only to break a decoder repetition loop, which
    # is the one failure temperature is known to fix here.
    scene_temperature: float = 0.0
    # ...with one exception, and it is a measured one. At temperature 0 greedy
    # decoding sometimes falls into a repetition loop inside a free-text field
    # and emits one token until the output cap, so the JSON is cut off and the
    # whole answer is lost -- 5 of 50 images on a live run, each burning the
    # full cap before being discarded. Out of five such images, recovery was:
    #   temperature 0.0   1/5      temperature 0.3   4/5      temperature 1.0   5/5
    # Capped at 0.5 by choice: hotter recovers marginally more but the answers
    # stop being reproducible, and an answer that still truncates at 0.5 is
    # salvaged rather than lost -- see salvage_json in app/core/image_fields.py.
    # frequencyPenalty, the usual instrument, is not available: gemini-2.5-flash
    # answers it with "400 Penalty is not enabled".
    # So: every image is asked at `scene_temperature` first and only a truncated
    # answer is asked again, hotter. Reproducibility is kept for the images that
    # do not need it, and the few that do are recovered rather than lost.
    # Blank disables the retry.
    scene_retry_temperatures: str = "0.5"
    # Embed the scene description and index it as its own vector. This is a
    # SECOND embedContent call per image, so on the free tier's 1,000/day
    # ceiling it halves how many images can be ingested in a day. Off keeps the
    # description as metadata on the image vector and skips the extra call.
    scene_index_text: bool = True
    # The readable copy of the same answers, one row per image in the
    # `image_scenes` table, joined to the vectors by image_id. The vector is
    # what ranking runs on; this is what a person queries, exports and audits.
    # See app/core/scene_record.py.
    #
    # SCENE_CSV_ENABLED is still read as an alias: the setting outlived the CSV,
    # which is now an export (`GET /api/v1/scenes.csv`) rather than the store.
    scene_log_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("SCENE_LOG_ENABLED", "SCENE_CSV_ENABLED"),
    )

    # --- The record database ------------------------------------------------
    # Where the URL log, the match log and the scene log live. This is
    # `uzi_image_analysis` on PostgreSQL, a database this service OWNS and
    # writes -- distinct in every way from the visit database below, which is a
    # read of one column of somebody else's MySQL table. Two servers, two
    # accounts, two sets of privileges; they are only related in that a row here
    # may describe a link that came from there.
    #
    # All three logs were CSV files until now, written in a dialect a bulk
    # loader could read. That indirection is gone: the tables ARE the logs.
    # scripts/postgres_init.sql creates the database, the role and the three
    # tables, and carries the \copy that backfills the old CSVs.
    #
    # Blank record_db_host disables all three logs, so an install with no
    # database still starts and still ingests -- it simply keeps no record of it.
    record_db_host: Optional[str] = None
    record_db_port: int = 5432
    record_db_user: Optional[str] = None
    record_db_password: Optional[str] = None
    record_db_name: str = "uzi_image_analysis"

    # Where the logs go when there is no PostgreSQL to send them to: one local
    # SQLite file, the same three tables, written through the same statements.
    # See app/core/record_db_local.py.
    #
    # RECORD_DB_HOST wins whenever it is set -- this is the fallback, not a
    # choice. `uzi_image_analysis` is hosted nowhere yet, and a check that runs,
    # answers and is then forgotten is worse than a file: the whole point of the
    # match log is that the answer can be produced again afterwards. Blank this
    # AND leave the host unset to genuinely keep no record.
    record_db_path: Optional[str] = "image_data/records.sqlite3"
    record_db_connect_timeout: int = 20
    record_db_read_timeout: int = 120
    # Connections kept open and handed round. An ingest run writes one row per
    # URL at batch_concurrency in flight, and a fresh TCP handshake plus auth
    # per row is most of the cost of the write. Idle connections are pinged and
    # silently reconnected, so the server's wait_timeout cannot hand a caller a
    # dead socket.
    record_db_pool_size: int = 5

    # --- The URL log --------------------------------------------------------
    # The main API takes links, not uploads, so the URL is the input -- and it
    # is the one thing neither Pinecone nor scenes.csv is keyed by. Every URL
    # submitted to /main/ingest gets a row in `image_urls`, successes and dead
    # links alike. See app/core/url_record.py.
    #
    # URL_CSV_ENABLED is still read as an alias: the setting outlived the CSV.
    url_log_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("URL_LOG_ENABLED", "URL_CSV_ENABLED"),
    )

    # --- The match log ------------------------------------------------------
    # A match is a read, but "who checked what, and what came back" is the
    # audit question this service exists to answer, and Pinecone records
    # nothing about a query. Every /main/match call therefore writes one row
    # per candidate it considered to `image_matches` -- ranked, scored and
    # joined to the ingest side by candidate_image_id. See
    # app/core/match_record.py.
    match_log_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("MATCH_LOG_ENABLED", "MATCH_CSV_ENABLED"),
    )

    # --- Checking a batch against itself ------------------------------------
    # `POST /main/db/check` compares every image in a run against the corpus AND
    # against the other images in the same run. The second half is the point: a
    # check indexes nothing, so one photograph submitted for two visits inside
    # one window is invisible to the corpus search -- both submissions come back
    # clean. See `_batch_siblings` in app/api/v1/main_api.py.
    #
    # That pass is O(n^2) cosine in pure Python, ~270us a pair: a rounding error
    # next to the model calls at the default limit of 100 (~1.4s), and still a
    # small fraction at 1,000 (~2min against ~30min of Gemini). This is the
    # ceiling past which it is skipped rather than silently costing an hour --
    # the run then says so, because "we did not look" must never read as "we
    # looked and found nothing". 0 means never skip.
    batch_compare_max: int = 2000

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
    # 0.45, not the 0.15 this carried until now. 0.15 is the rate for the
    # retired text-only embedding-001; gemini-embedding-2, which is what both
    # embedContent calls actually go to, lists at 0.45. See
    # docs/vision_probe_findings.md. The correction moves a per-image bill by
    # about 0.0001 USD -- immaterial to any decision, but costs.md is written
    # to be quoted later, and a figure that is 3x low on one of its four lines
    # should not be the one on the record.
    price_embed_per_m: float = 0.45
    # Where the run's cost report is written. Regenerated in full on every
    # ingest run, so the file always describes the last run rather than
    # accumulating.
    cost_report_path: str = "./costs.md"

    # --- The visit database -------------------------------------------------
    # Where the selfie links come from. This is a *read* of one column: the
    # ingest reads `db_url_column` and nothing else out of `db_table`, and the
    # account it connects with holds SELECT on that one table. Latitude,
    # dealer, user and timestamp are all deliberately left in the database --
    # the pipeline is given the picture, not the visit.
    #
    # Blank db_host disables the whole path, so an install that has no database
    # still starts.
    db_host: Optional[str] = None
    db_port: int = 3306
    db_user: Optional[str] = None
    db_password: Optional[str] = None
    db_name: Optional[str] = None
    db_table: str = "dealerhistory"
    db_url_column: str = "selfieimage_s3"
    # Named in ORDER BY to define "latest", and in WHERE to define a date
    # window. Its *value* is never selected, so it never enters this process --
    # it only decides which rows come back, and in what order.
    db_order_column: str = "entry_timestamp"
    # Named in WHERE when a run is narrowed to one field user. Never selected
    # either: the answer to "whose visits" is the caller's input, not output.
    db_user_column: str = "post_user"
    db_connect_timeout: int = 20
    db_read_timeout: int = 120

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
