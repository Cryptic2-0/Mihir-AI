"""Application configuration using Pydantic Settings."""
from typing import Optional

from pydantic import AliasChoices, Field, field_validator, model_validator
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
    # gemini-embedding-2 returns 3072 floats natively. Anything smaller is a
    # Matryoshka (MRL) prefix requested through `outputDimensionality`, and the
    # client re-normalises it -- only the full-width vector arrives unit-length.
    #
    # 1536 is half the storage for a published ~0.06% MTEB drop (68.20 -> 68.16
    # on embedding-001), which is the trade this corpus is sized for: at 1M
    # images the index falls from 11.8 GiB to 6.1 GiB.
    #
    # Changing this invalidates every stored vector. The Pinecone index must
    # match, so a change means a new index (or a truncate-and-renormalise
    # re-upsert of the existing one), never an in-place edit.
    embedding_dimension: int = 1536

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
    # blew this cap were all Odia or Bengali. 5,000 is that worst case plus
    # room to spare.
    #
    # The cap does not decide correctness. A repetition loop does not overshoot
    # slightly; it runs to whatever ceiling exists. What the cap decides is the
    # PRICE of a failure: at 10,000 a runaway cost $0.025, at 5,000 it costs
    # $0.0125.
    scene_max_output_tokens: int = 5000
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

    # --- The quality gate ---------------------------------------------------
    # The questionnaire reports image_quality, exposure and image_usable -- and
    # bills for them, because they come back from the same generateContent call
    # they describe. An image with nothing on it costs the full $0.0026 and then
    # says "very_blurry, image_usable false" for the money.
    #
    # This gate is the free local look taken first: decode, scale to 512, and
    # read the variance of the Laplacian and the tone distribution off the grey
    # copy. Measured at 8.7 ms of local CPU a picture, against $0.0026 of
    # vision. See app/core/image_quality.py.
    #
    # It only ever withholds the *vision* call. The image is still embedded,
    # still indexed and still searchable: the embedding is $0.000116, it is what
    # duplicate detection runs on, and a blurred photograph is exactly the kind
    # of thing worth finding a near-copy of.
    quality_gate_enabled: bool = True
    # Variance of the Laplacian on the 512-pixel grey copy. Fitted against 187
    # images this pipeline had already paid to have judged:
    #
    #   the model's verdict     n    min blur   median   p95
    #   sharp                   85       28.3    741.1  3156
    #   slightly_soft           21       89.4    383.9  5053
    #   blurry                  51       22.7    131.2   950
    #   very_blurry             28        0.0     16.2   413
    #
    # 20 is the last rung where *every* image rejected is one the model itself
    # called very_blurry: it takes 15 of the 28, and no sharp, slightly_soft or
    # blurry image at all. 25 starts eating "blurry"; 30 starts eating "sharp".
    # On a 3,000-image sample of the 59k corpus it fires on 3.81%.
    #
    # Lower it to 10 to only reject what the model also marked unusable (2.77%
    # of the corpus, and 11 of the 13 unusable images in the fit). Raise it and
    # the rejections stop being defensible from this data.
    quality_gate_min_blur: float = 20.0
    # A dark frame -- a pocket, a thumb, a lens cap. Both rules are near-total
    # overlaps with the blur floor (together they add 1 image in 3,000 that the
    # blur floor did not already take), and they are kept because grain in a
    # black frame can carry enough high-frequency noise to clear the blur floor
    # on nothing at all.
    quality_gate_max_dark_fraction: float = 0.85
    quality_gate_min_brightness: float = 12.0
    # A white frame -- a flash into a wall, a blown sky filling the shot. Set at
    # the level where it rejects nothing in the sample: an overexposed image is
    # usually still judgeable, and the three in the fit were all read fine.
    quality_gate_max_bright_fraction: float = 0.90
    # Under this the picture is a broken thumbnail rather than a photograph.
    # Deliberately far below anything real -- the smallest shorter edge in the
    # corpus fit was 225px.
    quality_gate_min_edge: int = 96

    # --- The intake check ---------------------------------------------------
    # The front door of the second pipeline: one small generateContent that
    # decides whether a photograph is fit to enter at all -- legible, of
    # construction, not a selfie, and showing the whole building from the ground
    # to the top. See app/core/intake_model.py for the questionnaire and
    # app/core/intake_gate.py for the two layers it runs in.
    #
    # It is a separate call from the layer-two questionnaire and not a slice of
    # it, because the point is to decide BEFORE the $0.0025 is spent, not to read
    # the same facts out of the answer that cost it. Seven fields against
    # fifty-eight puts this at roughly $0.0003, a ninth of what it stands in
    # front of, so it pays for itself the moment it refuses more than about one
    # image in nine.
    #
    # Off, nothing calls it: the route answers 503 and the existing pipeline is
    # untouched.
    intake_enabled: bool = True
    # Blank falls back to GEMINI_VISION_MODEL, so the two questionnaires are
    # asked of the same model unless there is a reason to split them -- and there
    # may be: this is a much easier question than the fifty-eight-field one, and
    # a cheaper model that can answer it would change the arithmetic above.
    gemini_intake_model: str = ""
    # Thought tokens bill at the output rate. On a call whose honest answer is
    # eighty tokens, leaving this unset is not a surcharge, it is a multiplier.
    intake_thinking: str = "0"
    intake_temperature: float = 0.0
    # The one failure a hotter rung is known to fix -- a repetition loop inside
    # the free-text field. Blank disables the retry.
    intake_retry_temperatures: str = "0.5"
    # A ceiling, not a reservation. Six scalars and one 200-character sentence
    # is under 120 tokens; anything past this cap is a repetition loop, and what
    # the cap decides is what that loop costs.
    intake_max_output_tokens: int = 400
    # The free local look, in front of the paid one. Separate from
    # QUALITY_GATE_ENABLED because the two guard different spends: that gate
    # stands in front of a $0.0025 questionnaire, this one in front of a $0.0003
    # check, and the case for letting the model decide gets stronger as the call
    # gets cheaper. Turning this off does not turn the gate off for ingestion.
    intake_local_gate: bool = True
    # The four refusals that are policy rather than fact, each switchable without
    # a code change.
    #
    # `intake_require_whole_building` is OFF, and both that and the rule that
    # replaced it were fitted rather than guessed. 213 checks were replayed from
    # `image_intake_photos.original` against the current questionnaire -- see
    # `scripts/refit_intake_framing.py`, and image_data/refit_all.csv for the run:
    #
    #   * 106 of 107 `building_incomplete` refusals are now accepted. Every one of
    #     them was already legible, construction, not a selfie, and tripping no
    #     other rule. The one still refused is a close-up of material.
    #   * The other four rules did not move: 0 of 65 `not_construction`, 0 of 27
    #     `selfie`, 0 of 6 `unreadable` and 0 of 5 `blurred` became accepts, and
    #     all 3 photographs the gate had already accepted stayed accepted.
    #   * 37 of those 107 came back `groundworks_no_building_yet` -- five times the
    #     number whose old note mentioned a foundation. The old enum had no way to
    #     say "no building is standing yet", so those sites were being recorded as
    #     badly framed buildings, and the log said so too.
    #   * Accept rate 51.2% with these defaults, 18.8% with the old rule on.
    #
    # `intake_require_work_in_frame` is what took over the job, and it is ON. The
    # thing actually worth refusing was never "the frame cuts the building" -- it
    # was "there is not enough here to say what has been built", and that is a
    # different question, asked separately as `work_framing`.
    intake_require_construction: bool = True
    intake_reject_selfies: bool = True
    intake_require_whole_building: bool = False
    intake_require_work_in_frame: bool = True
    # One row per check in `image_intake`, accepts included. The accepts are the
    # point: three of the five rules are policy, and a policy is only
    # re-fittable against the answers behind the photographs that got THROUGH.
    # Keeping only refusals is what forced docs/quality_gate.md to go back to the
    # corpus and pay for readings it had already bought. See
    # app/core/intake_record.py. Writing is never fatal -- a failed insert is
    # logged and the verdict still reaches the caller.
    intake_log_enabled: bool = True
    # A thumbnail of every photograph the front door looked at, so the Turned away
    # screen can show the picture a refusal is about.
    #
    # **This is the one place the service keeps bytes, and it is deliberate.**
    # Everywhere else the link is the copy: an ingested photograph lives in S3 and
    # `image_urls` records where. A REFUSED one has no link -- it arrived as an
    # upload, was read, judged and dropped, which is what makes a refusal cost
    # $0.0006 and leave nothing behind. Measured on the live log: 3 of 709 intake
    # rows could be resolved to a link anywhere in the database, so the other 706
    # were a verdict about a photograph nobody could look at.
    #
    # A thumbnail and not the original: scaled to INTAKE_PHOTO_PX on the long
    # edge and re-encoded JPEG, 10-25 KB a row. It is for a person judging whether
    # the refusal was right, not for re-running the check. `image_id` stays the
    # hash of the ORIGINAL bytes and nothing re-derives a verdict from this.
    #
    # Off keeps the old behaviour exactly -- no bytes, and the screen says the
    # link was not kept. Turn it off where holding a copy of a rejected
    # photograph is not wanted; the log row is unaffected either way.
    intake_photo_enabled: bool = True
    # The long edge, in pixels. 320 is enough to see what the photograph is of and
    # to judge a framing call, which is the only question this picture is here to
    # answer. Raising it multiplies the storage roughly with the square.
    intake_photo_px: int = 320
    # Keep the bytes exactly as the checker received them, beside the thumbnail.
    #
    # ON for now, deliberately. A 320px copy is enough to SEE what a photograph is
    # of and not enough to re-run a framing or a blur call against it -- and 61%
    # of refusals are currently one policy rule (`building_incomplete`), so that
    # rule is going to be re-fitted against the photographs it decided about.
    # Without the originals that re-fit would mean paying to collect the corpus
    # again.
    #
    # Costs storage: 6-90 KB a check, median 18 KB, against 10-25 KB for the
    # thumbnail alone. `IntakePhotoStore.drop_originals()` releases them in one
    # statement when the testing phase ends, leaving the thumbnails and the log
    # untouched.
    intake_keep_original: bool = True
    # **The gate in front of the corpus.** On, no image is embedded or put
    # through the fifty-eight-field questionnaire until the intake check has
    # accepted it: `EmbeddingService.ingest_image` runs the check on every image
    # that is new to the corpus and returns `status="refused"` without spending
    # anything further. That covers every path in -- the routes, the dealerhistory
    # batch, the watcher, the area fill-in -- because they all funnel through
    # that one method.
    #
    # Only an accepted image carries the answers: `IntakeResult.to_metadata()`
    # writes `intake_*` onto the vector, and a refused photograph has no vector
    # to write onto. Its refusal is in `image_intake` and nowhere else.
    #
    # It does NOT replace a call, it adds one. An accepted image costs
    # $0.000776 + $0.002828; a refused one costs $0.000776 and stops. So the
    # gate is only worth its place if it refuses more than about 27% of what it
    # sees -- measure with `image_intake.reason_counts()` before assuming it.
    #
    # That $0.000776 is measured over 213 replayed checks (1,872 input and 86
    # output tokens) and is up from $0.000582: the framing re-fit added a field
    # and three clauses to the questionnaire, which moved the break-even from
    # about 21% to about 27%. On the replayed sample the gate still refuses
    # 48.8%, so it clears that bar with room -- but the margin is now a thing to
    # watch rather than a thing to assume, and another field would narrow it.
    #
    # A check that ERRORS does not refuse. An outage must not read as a corpus
    # of bad photography, so the image goes on to ingest as it did before.
    intake_gate_ingest: bool = True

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
    # There is no second backend behind this: PostgreSQL or nothing. A SQLite
    # fallback lived here once and was removed -- a second SQL dialect is a
    # second schema to keep in step, and it drifts into a log that is subtly the
    # wrong shape rather than into an error anyone notices.
    record_db_host: Optional[str] = None
    record_db_port: int = 5432
    record_db_user: Optional[str] = None
    record_db_password: Optional[str] = None
    record_db_name: str = "uzi_image_analysis"

    # How to negotiate TLS to the record database. Blank leaves libpq's own
    # default (`prefer`), which is right for the container on localhost: it tries
    # TLS, gets nothing, and carries on unencrypted over a loopback socket.
    #
    # **A managed cloud instance needs `require` at least**, and every one of them
    # -- Neon, Supabase, RDS -- refuses a plaintext connection outright. The
    # failure is a connection reset rather than a clear message, so it reads like
    # a wrong host or a firewall. Set it explicitly rather than relying on
    # `prefer` silently doing the right thing, because `prefer` will also silently
    # do the wrong thing: it falls back to plaintext without saying so, and a
    # record database reached over the public internet in the clear is a
    # credential and 2,000 S3 links on the wire.
    #
    # `verify-full` is the one that actually authenticates the server, and it
    # needs the provider's CA where libpq can find it. `require` encrypts without
    # checking who is on the other end.
    record_db_sslmode: Optional[str] = None
    record_db_connect_timeout: int = 20
    record_db_read_timeout: int = 120
    # Connections kept open and handed round. Runs are sequential, so one is
    # usually enough -- but a fresh TCP handshake plus auth per row is most of
    # the cost of a write, and the pool is what avoids paying it 250 times. Idle
    # connections are pinged and silently reconnected, so the server's
    # wait_timeout cannot hand a caller a dead socket.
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
    #
    # 0.2, down from 0.3. The blend only decides the order the candidates are
    # presented in -- the threshold is applied to the image score directly, see
    # `_decide` -- but the order is what a reviewer reads first, and at 0.3 the
    # scene evidence was moving real duplicates below unrelated pictures of the
    # same kind of wall.
    #
    # The evidence it weights is now `agreement` alone -- how many of the
    # structured questionnaire fields two images answer the same way. The other
    # half, a cosine between the two descriptions, is gone with the scene
    # vectors: it cost an embedContent call per match to produce a number that
    # sat in a 0.6-0.7 band whatever the two pictures were.
    match_scene_weight: float = 0.2
    # Scene comparison costs one generateContent per match call, on top of the
    # image embed. Off, /match ranks on the image vector alone.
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
    # Where the selfie links come from, and now also where the visit they belong
    # to comes from. Ingestion still reads `db_url_column` and nothing else --
    # the pipeline is given the picture, not the visit -- but a *match* reads the
    # row behind each link, because "these two photographs are the same" and
    # "they were taken 400 metres and three weeks apart" are one finding and were
    # being reported as half of one. Still SELECT, still this one table.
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
    # Named in WHERE when a run is narrowed to one field user, and selected by
    # the match-time visit lookup below.
    db_user_column: str = "post_user"
    # The visit behind a link, read only by /main/match -- see
    # `VisitDatabase.details_for_urls`. All varchar or date in `dealerhistory`;
    # latitude and longitude are parsed to floats here, and a row whose
    # coordinates will not parse simply reports no distance.
    db_lat_column: str = "latitude"
    db_lon_column: str = "longitude"
    db_date_column: str = "date"
    db_dealer_column: str = "dealer_id"
    db_location_column: str = "location"
    # A match looks up its query link and every candidate's link in one IN(...)
    # query. This bounds that list, so a request for 20 alternatives cannot turn
    # into an unbounded IN clause against a 3.3M-row table.
    db_detail_max_urls: int = 64
    # How many of those answers to keep in memory. This matters more than it
    # looks: `selfieimage_s3` has no index, so each lookup is a ~4s full scan of
    # somebody else's production MySQL, and without a cache every press of the
    # button on the Match screen would scan it again for rows that cannot have
    # changed -- a visit is written once, and last March's coordinates do not
    # move. 5,000 links is a few MB and covers a full working session. 0
    # disables the cache and scans every time.
    db_detail_cache_size: int = 5000
    db_connect_timeout: int = 20
    db_read_timeout: int = 120

    # The earliest visit this service will look at, applied to every read that
    # *selects* rows -- the ingest window, the dealer's own visits, and the
    # circle. `dealerhistory` goes back to 2022 and the older rows are a
    # different corpus: different handsets, different app versions, and selfie
    # links that have since been pruned from S3. Ranking a 2022 photograph
    # against a 2025 one is not the comparison anyone on these screens is
    # asking for, so the floor is enforced in SQL rather than left to whoever
    # fills in the date fields. A `date_from` earlier than this is raised to
    # it; a `date_to` earlier than it matches nothing, which is the truth.
    #
    # Not applied to `details_for_urls`: that is a lookup of links already
    # chosen, and blanking the visit behind an image the corpus holds would
    # remove the date and distance from a match rather than filter anything.
    # Blank disables the floor.
    db_min_date: str = "2025-06-01"

    # --- The dealer master and the account types -------------------------------
    # The other two tables this account can read. `account_type_tbl` is what a
    # dealer *is* -- Dealer, Sub Dealer, Mason/Contractor, IHB Owner, Petty
    # Contractor, Engineer, Distributor -- and `dealer_master.account_type_id`
    # is which one each dealer is. Not `dealer_master.dealer_type`, which holds
    # the account's standing (Active, Dormant, Rejected) rather than its kind.
    #
    # The area search offers a type and then the dealer numbers of that type,
    # which is how a reviewer who thinks "the masons in this area" rather than
    # in dealer numbers reaches the search at all.
    #
    # `account_type_id` is indexed on both tables, so the type list is half a
    # second; what costs is checking which of those dealers has a visit worth
    # searching. See `dealers_of_type`.
    db_master_table: str = "dealer_master"
    db_master_dealer_column: str = "dealer_id"
    db_master_name_column: str = "dealer_name"
    db_master_code_column: str = "dealer_code"
    db_master_account_type_column: str = "account_type_id"
    db_account_type_table: str = "account_type_tbl"
    db_account_type_id_column: str = "account_type_id"
    db_account_type_title_column: str = "account_title"
    db_account_type_short_column: str = "short_name"

    # --- The area search ------------------------------------------------------
    # `POST /api/v1/area/search`: a dealer number, a radius, and the closest N
    # selfies logged inside it. Both bounds below exist because the radius is
    # typed in by a reviewer and a typo is a request the database has to answer.
    #
    # The ceiling on the radius. 25 km is far wider than the question the screen
    # asks -- a dealer's premises are a few hundred metres across -- and it is
    # the point past which the bounding box stops narrowing anything: a degree
    # of latitude is 111 km, so a box much beyond this selects a slice of the
    # country and hands every row of it to the exact haversine pass.
    area_max_radius_m: float = 25_000.0
    # And a ceiling on the rows that box may return, applied in SQL. Without it
    # a radius typed with an extra zero over a city turns one screen into a
    # hundred thousand rows carried back from somebody else's production MySQL.
    # Newest first, so what is dropped is the oldest rather than the arbitrary.
    area_box_max_rows: int = 5000

    # --- Construction progress ------------------------------------------------
    # `GET /api/v1/progress/*`: one account's sites, the stage each is at, and
    # the timeline behind it. Every setting here is a property of how the
    # readings are *derived*, because there is nothing in the CRM database to
    # read them from -- see the module docstring on app/core/site_progress.py
    # for the three columns that were checked and found empty.
    #
    # How far apart two visits can be and still be the same site. Single-linkage,
    # so this is the join distance and not a site's diameter: photographs of one
    # building are taken from the gate, the road and inside it, tens of metres
    # apart, and a tighter radius splits one house the first time somebody stood
    # across the street. Wider chains neighbouring plots together, which the
    # answer reports by carrying each cluster's real width.
    site_cluster_radius_m: float = 150.0
    # The half-life of a photograph as evidence of what stands there *now*,
    # measured back from the newest photograph of that site rather than from
    # today -- so a site last visited in March is a site last seen at that
    # stage, not a site of unknown stage. 0 turns the decay off and every image
    # weighs the same.
    site_recency_half_life_days: float = 30.0
    # The clustering is O(n^2) in one account's located visits. The busiest
    # account in the corpus has 628 since DB_MIN_DATE, which is milliseconds;
    # this is the bound that stops a pathological account becoming a slow
    # request. When it bites the most recent visits are the ones kept, and the
    # answer says it was capped.
    site_cluster_max_visits: int = 2000
    # How many accounts one summary request may ask about. Each one is an
    # indexed MySQL lookup against somebody else's production database, so a
    # list of five hundred is a request that should be refused rather than
    # served slowly.
    progress_max_dealers: int = 25
    # What each stage is worth as a percentage of a finished building, as
    # `stage=percent` pairs -- for example:
    #
    #   STAGE_COMPLETION_PCT=excavation_foundation=12,structural_frame=35,
    #   walls_masonry=55,roofing_slab=72,plastering_finishing=90,complete=100
    #
    # **Blank on purpose, and blank is the shipped default.** These numbers are a
    # commercial judgement about buildings and nobody at Shyam Steel has made it
    # yet, so `completion_pct` comes back null and every response says
    # `completion_basis: "unconfigured"` rather than carrying a figure invented
    # here. A thumb rule that came out of this file would be indistinguishable,
    # in a report, from one that came from a quantity surveyor. Fill this in and
    # the same code answers with real percentages, no deployment needed.
    stage_completion_pct: str = ""

    # --- The forecast: how long the next stage should take --------------------
    # `app/core/site_forecast.py`. Everything above answers "where is this site
    # now" from answers already bought. This answers "when does it reach the next
    # stage, and is it taking longer than it should", which is a different kind
    # of claim -- it is the only output of this service somebody might plan
    # against commercially.
    #
    # A model answers it rather than a table of days-per-stage, and the trade is
    # argued in `app/core/forecast_model.py`. Briefly: a table cannot see that
    # the last four photographs show no workers, that the formwork is still up
    # three weeks after the pour, or that the monsoon is in the frame -- and all
    # of that is already in the brief, unread by a lookup.
    #
    # **No photographs are sent.** One text-only `generateContent` over the
    # scope, the stage, the timeline and the indicators, all of which were paid
    # for at ingest. A brief runs about two thousand characters.
    #
    # OFF by default, and the default is the point: with this false, `/progress`
    # is exactly what it was -- two local queries, two MySQL lookups, no spend
    # and no network. The scope and the four-stage reading are computed either
    # way, because those are arithmetic over stored answers and cost nothing.
    forecast_enabled: bool = False
    # Blank follows JUDGE_MODEL and then GEMINI_VISION_MODEL, for the reason
    # judge_model gives about drift.
    forecast_model: str = ""
    # Zero, as everywhere else here. A sampled duration cannot be set against
    # the site's own measured pace, which is the instrument for telling whether
    # this layer is any good -- see `site_forecast.observed_pace`.
    forecast_temperature: float = 0.0
    # Larger than the judge's 400: this ask has two prose fields and a range for
    # every duration, and a truncated forecast is a lost call rather than a
    # partial answer.
    forecast_max_output_tokens: int = 700

    # --- Side by side: comparing two photographs ------------------------------
    # `POST /api/v1/compare`: the one question the Side by side screen exists to
    # answer -- is that the same photograph or not -- asked of exactly two links.
    # Both vectors were paid for at ingestion and are read back out of the local
    # mirror, so a comparison costs a local query and a dot product.
    #
    # The verdict is a band rather than a score: 0.9412 is a figure to argue
    # about, "the same photograph" is a finding to act on. Three bars, and every
    # answer carries all three so the band can be checked against the number.
    #
    # None of these is a new number. 0.95 is FRAUD_DUPLICATE_THRESHOLD, 0.90 is
    # MATCH_PRIMARY_THRESHOLD -- the bar this service is calibrated on -- and
    # 0.75 is the second-look line the Side by side screen already drew in its
    # own code. They are settings of their own so this screen's bar can move
    # without moving the fraud check's.
    comparison_same_threshold: float = 0.95
    comparison_place_threshold: float = 0.90
    comparison_close_threshold: float = 0.75
    # How many saved verdicts one page of the Verdict screen may ask for.
    comparison_page_max: int = 200

    # --- Layer three: the model decides, instead of the thresholds ------------
    # `app/core/judgement.py`. The three bars above turn one number into one
    # word, and one number is all they can see: 0.94 between two photographs
    # taken the same minute at the same metre by one field user is a filing
    # duplicate, and the same 0.94 three weeks and forty kilometres apart on two
    # different accounts is the finding this service exists for. The band calls
    # both "the same place".
    #
    # So the cosine becomes evidence and a model decides. **It is sent no
    # photographs.** What goes in is what was already bought: the fifty-five
    # scene answers for the upload, the same fifty-five for every candidate, and
    # the match numbers between them. What comes back is six fields -- the pair
    # verdict, the fraud call, its kind, a confidence, one sentence of reasoning,
    # and which candidate drove it. The other eighteen answers on the row are
    # derived from the stored questionnaires by `app/core/scene_verdict.py` for
    # nothing, because they are properties of one image and were paid for at
    # ingest.
    #
    # ONE call per upload, not one per pair. See `app/core/candidates.py`.
    #
    # OFF by default, and the default is the point: with this false, `POST
    # /compare` is exactly what it was -- a local query, a dot product, three
    # bars, no spend and no network. Every row records which layer decided it.
    judge_enabled: bool = False
    # Blank follows GEMINI_VISION_MODEL, which is what an install should normally
    # do: the two calls are the same modality against the same account, and
    # having them drift is how a quota surprise happens.
    judge_model: str = ""
    # Zero, and for the same reason SCENE_TEMPERATURE is zero: the whole
    # instrument for telling whether this layer is any good is comparing its
    # verdict with the band it disagreed with, and a sampled verdict cannot be
    # compared with anything.
    judge_temperature: float = 0.0
    # Blank, unlike the questionnaire's `0.5`. The questionnaire's hot retry
    # exists because temperature 0 fell into repetition loops inside verbatim
    # *transcriptions* of non-Latin signboards -- 5 images in 50, measured. This
    # layer transcribes nothing: its free text is English analysis of a dossier,
    # bounded field by field. Set it to `0.5` if a truncation is ever observed;
    # until then the retry would double the worst-case bill of every call to
    # insure against a failure this prompt cannot have.
    judge_retry_temperatures: str = ""
    # Thought tokens bill at the output rate. This is a judgement rather than a
    # transcription, so unlike the probe it is the one call here where thinking
    # might genuinely pay -- but it is off until somebody measures whether it
    # changes an answer, because unconstrained the flash models spent 150-710
    # tokens an image on the probe alone. A number is Gemini 2.5's
    # `thinkingBudget`, a word is Gemini 3.x's `thinkingLevel`, blank sends
    # neither.
    judge_thinking: str = "0"
    # A ceiling, not a reservation. The answer is six fields now -- five of them
    # one word or one number, and one sentence of 300 characters -- so 400 is the
    # arithmetic worst case with room to spare. It was 5,000 when this layer
    # answered twenty-four fields including four free-text paragraphs and four
    # lists. What the cap decides is the price of a runaway, not whether the
    # answer is right.
    judge_max_output_tokens: int = 400
    # Per-call ceiling, checked BEFORE the request -- a call in flight cannot be
    # recalled, which is `app/core/budget.py`'s whole argument. 0 means no
    # ceiling. Measured: ~2,300 tokens in and 60 out for a single pair
    # ($0.0009), and ~14,300 in for twenty candidates whose questionnaires are
    # fully populated ($0.0045). Against $0.042 for the fifteen per-pair calls
    # with two inline images each that this replaced.
    judge_max_cost: float = 0.0

    # --- What one upload is judged against ------------------------------------
    # `app/core/candidates.py`. Four ways of looking, each blind to what the
    # others find, deduped into one list that goes into one call.
    #
    #   same_dealer    the account's own recent visits
    #   nearest_date   the account's visits closest in time to this one
    #   nearest_place  the circle the area search already ranked -- free
    #   nearest_match  the closest cosines in the WHOLE corpus, not the circle
    #
    # The last one is the reason a reused photograph filed forty kilometres away
    # is found at all: no geofence can see it, and it is exactly the case the
    # three fixed bars were written for and cannot reach.
    #
    # Nothing here spends. Every vector and every questionnaire these read back
    # was bought when the image was ingested; a candidate the corpus has NOT read
    # is dropped and counted, never ingested to fill a bucket -- that would cost
    # $0.002828 a head, more than the verdict it feeds.
    candidate_same_dealer: int = 10
    candidate_nearest_date: int = 10
    candidate_nearest_place: int = 10
    candidate_nearest_match: int = 5
    # The post-dedup cap, and the one that actually bounds the bill: the four
    # buckets overlap heavily, so 35 slots usually yields 15-25 distinct
    # photographs. Each costs up to about 700 tokens of prompt -- its whole
    # questionnaire and its match block -- and nothing else.
    candidate_max: int = 25

    # --- Quantity take-off from a drawing ---------------------------------------
    # `POST /takeoff`. The only route in this service that reads a *drawing*
    # rather than a photograph, and the only one that is never in the ingest
    # path. That is a measured decision, not a preference: a census of all 2,083
    # rows in `image_scenes` found zero construction drawings -- the 33
    # `document_or_screen` images are dealer certificates, a calendar and a car
    # dashboard, and a sweep of every description returned 0 hits for
    # `dimension`, `scale bar` and `autocad`. Gating this on the questionnaire
    # would fire on certificates and never on a plan, so it is invoked by hand.
    #
    # Off by default. On, one POST spends; nothing else in the service changes.
    takeoff_enabled: bool = False
    # Blank follows GEMINI_VISION_MODEL. A drawing is a fine-detail image and
    # reading a dimension string off one is harder than reading a shopfront, so
    # this is the setting to point at a stronger model without moving ingestion.
    takeoff_model: str = ""
    # Larger than SCENE_MAX_OUTPUT_TOKENS because the answer is larger: a
    # 24-entry room schedule at seven fields each dwarfs the image
    # questionnaire's fifty-odd scalars. Still a ceiling and not a reservation.
    takeoff_max_output_tokens: int = 12000
    # Zero, so two readings of one drawing produce one estimate. A quantity that
    # moves between runs cannot be quoted to anybody.
    takeoff_temperature: float = 0.0
    takeoff_retry_temperatures: str = "0.4"
    # Per-call ceiling in dollars, checked BEFORE the request. 0 means none.
    takeoff_max_cost: float = 0.0
    # A JSON object of rate name to number, merged over the defaults in
    # `app/core/takeoff_rates.py` -- `{"slab_thickness_mm": 150, "wastage_steel": 5}`.
    # Blank uses the IS-code and trade-convention defaults, each of which names
    # its own source in the report. An unknown key is reported as a problem and
    # ignored, because a misspelt rate name is a rate that never changed while
    # somebody believed it had.
    takeoff_rates: str = ""

    # --- The auto watcher -------------------------------------------------------
    # `POST /auto/start` and `/stop`. A background loop that polls
    # `VisitDatabase.new_since` -- an indexed range scan off `dh_id`, cheap enough
    # to run every few seconds -- and for each new selfie link runs the same
    # pipeline a reviewer would run by hand on Side by side: an area search
    # centred on that photograph's own fix, an embed of what the circle is
    # missing, and a judged `/compare` against every neighbour it holds. Off
    # until a request turns it on; it is never started at boot.
    #
    # 300 m, not the 500 m `JUDGE_NEIGHBOUR_RADIUS_M` already uses -- that
    # setting is unrelated and stays what it is: it bounds the corroborating
    # neighbours a *single* judgement reads about in its dossier, while this
    # bounds which photographs the watcher runs a *full, separately saved*
    # judgement against.
    auto_watcher_radius_m: float = 300.0
    # Seconds between polls. `new_since` is an indexed scan, so this can be short
    # without loading the CRM's database -- see `scripts/watch_new_uploads.py`,
    # which polls the same way from outside the process at the same default.
    auto_watcher_poll_interval_s: float = 5.0
    # The most new rows one poll will read. A ceiling on one tick's work, not on
    # detection -- a burst larger than this is simply finished over the next few
    # polls rather than in one.
    auto_watcher_batch: int = 50
    # Every photograph the watcher touches is embedded and judged one at a time,
    # never in lanes -- this service runs one image at a time everywhere, and the
    # watcher is not the exception.
    #
    # A ceiling in dollars on one upload's whole pipeline -- its own embed if
    # missing, every missing neighbour's embed, and every judged comparison --
    # reserved with the same `Budget` class `POST /area/search` uses. 0 means no
    # ceiling, which is not the default: a busy dealer's circle can hold hundreds
    # of photographs, and nobody is watching this run to press stop.
    auto_watcher_max_cost_per_upload: float = 1.0
    # How wide a ranking the circle keeps to choose candidates from. It is NOT a
    # cap on judgements any more: one upload is one `generateContent` however
    # many photographs it is set against, and what bounds the prompt is
    # `CANDIDATE_MAX`. This decides how much of the circle `plan_area` bothers to
    # rank so the place bucket has somewhere to choose from -- it is multiplied
    # by four at the call site for exactly that reason.
    auto_watcher_max_neighbours: int = 15
    # And a ceiling on how many photographs one upload may INGEST before it is
    # judged. This is a bound on *time*, which the cost ceiling above is not.
    #
    # Measured: filling a circle runs one image at a time, and one image is an S3
    # download plus a vision probe that retries when the answer truncates -- 20
    # to 60 seconds each on the Odia and Bengali signage this corpus is full of.
    # So the $1.00 ceiling above, which admits about 37 images at the current
    # worst case, is half an hour of wall clock on one upload. A watcher whose
    # whole promise is "a finding within a minute of the photograph being filed"
    # cannot spend thirty minutes on the first one, and while it does the screen
    # shows a counter that has not moved -- which reads as broken, because from
    # outside there is nothing to distinguish it from broken.
    #
    # Ten is about five minutes at the measured rate. Past it the upload is
    # judged against whatever the corpus already holds nearby, and the rest of
    # the circle is left for Side by side to fill in when somebody asks for it --
    # `embed_skipped` on the row says how many, so nothing is hidden.
    auto_watcher_max_embeds: int = 10
    # False runs the three fixed bars only and asks nothing of Gemini, same as
    # `judge=false` on a manual `POST /compare`. Has no effect when JUDGE_ENABLED
    # is off -- that setting still governs whether layer three exists at all.
    auto_watcher_judge: bool = True
    # Kept as an override for the watcher alone. 0 means "use ACCOUNT_TYPE_ID",
    # which is the service-wide rule and what a deployment should set. This
    # exists only because the watcher had the setting first and an install that
    # set it must not silently lose it.
    auto_watcher_account_type_id: int = 0

    # --- The only kind of account this service uses -----------------------------
    # 10 is IHB OWNER: an individual house builder, one house going up, which is
    # what this check is about. `account_type_tbl` holds twelve kinds and IHB is
    # 351,874 of the 566,934 accounts; a mason (4) works many sites at once, a
    # dealer (1) is a shop, and setting a photograph of a shop counter against a
    # photograph of a house is not the comparison this service makes.
    #
    # **Nothing of another kind is read, embedded, compared or judged.** It is
    # enforced at every door into the visit table rather than in one place,
    # because each door would otherwise let another kind in on its own:
    #
    #   * `latest_urls` -- bulk ingestion. THE ONE THAT MATTERS FOR MONEY: a
    #     photograph never selected is never embedded and never probed, at
    #     $0.002828 each.
    #   * `visits_in_box` -- the circle. Neighbours found by place.
    #   * `dealers_of_type` -- the dropdown offers no other kind to pick.
    #   * `candidates.gather` -- what a verdict is set against, which catches a
    #     photograph the corpus already held from before this rule.
    #   * the watcher's poll -- which uploads are picked up at all.
    #
    # This is `account_type_tbl.account_type_id`, the account's KIND. It is NOT
    # `dealer_master.dealer_type`, which is the account's standing (Active,
    # Dormant, Rejected) -- the names are confusingly alike and the columns are
    # unrelated.
    #
    # An account `dealer_master` has no row for is excluded: its kind cannot be
    # established, and letting it through would leak exactly where the data is
    # worst. 0 turns the whole filter off and reads every kind, which is what
    # this service did before the rule existed.
    account_type_id: int = 10

    # --- No building work in the picture is itself a finding --------------------
    # An IHB OWNER is one house going up. A visit photograph filed against one
    # that the questionnaire read as having NO construction in it -- a shop
    # interior, an office, a person against a blank wall -- is not a verdict of
    # "nothing wrong"; it is a photograph that does not show what the visit says
    # it shows. This raises such a pair to `suspected` whatever the cosine did.
    #
    # **It only raises, never lowers.** A `fraud` the model reached on its own
    # stands, and so does the kind it gave.
    #
    # Measured on the corpus, 2026-08-28, which is why it is scoped to IHB and
    # not switched on for everything:
    #
    #   IHB OWNER      52 of  356 photographs read no construction --  14.6%
    #   another kind  604 of  732                                  --  82.5%
    #
    # 82% is not an anomaly rate, it is a description: a dealer visit is a shop
    # counter and an office, and there is no building work to see. Inside the IHB
    # scope 14.6% is a queue worth reading. On the 332 verdicts now stored this
    # takes the flagged count from 4 to 43, or 13% of rows.
    #
    # **A missing reading is not a negative one.** `construction_present` null,
    # or no `image_scenes` row at all, means the question was never reached --
    # 40 of those 332 verdicts -- and those are left alone and noted in `gaps`.
    # Flagging them would make "we did not look" indistinguishable from "we
    # looked and there was nothing there".
    suspect_without_construction: bool = True

    # --- The decoy visit table --------------------------------------------------
    # `POST /api/v1/decoy/uploads`. A table this service owns, shaped like
    # `dealerhistory`, that a person can file a photograph link into -- and a
    # `source=decoy` mode on the watcher that polls it instead of the CRM's.
    #
    # It exists because the watcher cannot otherwise be shown working. Uploads
    # arrive when a field user logs a visit, this service holds SELECT on that
    # table and nothing else, and on a quiet afternoon a correct watcher and a
    # broken one produce the identical screen. Filing a decoy row is the only way
    # to make one arrive on demand.
    #
    # ONLY the poll is decoyed. The circle drawn round the photograph, the
    # neighbours it is compared against and every visit row read for them still
    # come from the real `dealerhistory` -- so the link filed should be a real
    # `selfieimage_s3` value, and the run that follows is a real finding rather
    # than a rehearsal.
    #
    # Needs RECORD_DB_HOST, since the table lives in `uzi_image_analysis`. Turn
    # it off in a deployment where nobody should be able to make the watcher
    # spend on an upload of their choosing.
    decoy_enabled: bool = True

    # --- Brand rollup ---------------------------------------------------------
    # `GET /api/v1/brands/*`. The rollup collapses the corpus with one GROUP BY
    # on the distinct (month, brands cell, flags) combinations, which is a few
    # thousand groups for tens of thousands of images. This caps that read; when
    # it bites, the answer sets `truncated` rather than reporting a short total
    # as though it were complete.
    brand_rollup_max_groups: int = 20_000

    # --- Where the vectors are stored ---------------------------------------
    # Pinecone holds the corpus, and until now it was the ONLY place it existed:
    # an index deleted or a free tier lapsed takes every embedding with it, and
    # the only way back is to pay Gemini to produce all 59,000 again -- about
    # $167 at the measured $0.002828 an image.
    #
    #   pinecone   Pinecone alone. What this service did before the mirror.
    #   postgres   `image_vectors` in uzi_image_analysis alone. No Pinecone
    #              account needed, and searches become an exact scan.
    #   both       Written to each in the same call; searched in one of them.
    #
    # `both` and `postgres` need RECORD_DB_HOST set, because the vectors are a
    # sixth table in `uzi_image_analysis`.
    vector_backend: str = "pinecone"
    # Which of the two answers a search when both are configured. Fixed rather
    # than whichever-responds-first: two copies that quietly disagree about a
    # duplicate score have to show up as a disagreement, not as a coin toss.
    #
    # Pinecone by default because its search is an indexed few milliseconds
    # against the PostgreSQL backend's exact scan of the whole namespace.
    vector_read_backend: str = "pinecone"
    # What a failed mirror write means. Off: the read backend has the vector,
    # the miss is logged, and `python -m scripts.mirror_vectors` fills the hole
    # later -- an ingest that has already paid to embed an image should not
    # discard it because the mirror was unreachable. On: the write raises, for
    # an install where an un-mirrored vector is the worse outcome.
    vector_mirror_strict: bool = False
    # Rows per batch when the PostgreSQL backend scans a namespace to search it.
    # The batch is what bounds memory: 2,000 x 1,536 float32 is 12 MiB, so a 1M
    # -vector namespace is searched without ever holding 6 GiB.
    vector_scan_batch: int = 2000

    @field_validator("vector_backend", "vector_read_backend", mode="before")
    @classmethod
    def _known_backend(cls, value):
        """Reject a misspelled backend at startup rather than at first write.

        `VECTOR_BACKEND=postgresql` would otherwise fall through to whatever the
        comparison in `_build` happened to do -- which is Pinecone alone, an
        install silently running with no mirror at all while its .env says it
        has one.
        """
        text = str(value or "").strip().lower()
        allowed = ("pinecone", "postgres", "both")
        if text not in allowed:
            raise ValueError(f"must be one of {', '.join(allowed)}, not '{value}'")
        return text

    @model_validator(mode="after")
    def _read_backend_is_configured(self):
        """The store searched has to be one of the stores written.

        VECTOR_BACKEND=pinecone with VECTOR_READ_BACKEND=postgres is an install
        that would search a table nothing ever writes and answer "no match" to
        everything -- which, in a fraud check, is the failure that looks most
        like a pass.
        """
        if self.vector_backend != "both" and self.vector_read_backend != self.vector_backend:
            raise ValueError(
                f"VECTOR_READ_BACKEND is '{self.vector_read_backend}' but "
                f"VECTOR_BACKEND is '{self.vector_backend}', which never writes it. "
                "Set VECTOR_BACKEND=both, or make the two agree."
            )
        if self.vector_backend != "postgres" and not (self.pinecone_api_key or "").strip():
            raise ValueError(
                f"VECTOR_BACKEND is '{self.vector_backend}', which uses Pinecone, "
                "but PINECONE_API_KEY is empty. Set it, or use VECTOR_BACKEND=postgres."
            )
        if self.vector_backend != "pinecone" and not (self.record_db_host or "").strip():
            # `image_vectors` is a table in the record database and there is no
            # local file behind it any more, so this used to be an install that
            # started cleanly and failed on its first embed instead.
            raise ValueError(
                f"VECTOR_BACKEND is '{self.vector_backend}', which stores vectors in "
                "`image_vectors`, but RECORD_DB_HOST is empty. Set it, or use "
                "VECTOR_BACKEND=pinecone."
            )
        return self

    # --- Pinecone -----------------------------------------------------------
    # Optional only because VECTOR_BACKEND=postgres genuinely needs no Pinecone
    # account. Every other backend requires it, and `_read_backend_is_configured`
    # above refuses to start without one -- an empty key would otherwise fail on
    # the first embed rather than at startup.
    pinecone_api_key: Optional[str] = None
    pinecone_index: str = "image-embeddings"
    pinecone_namespace: str = ""
    pinecone_cloud: str = "aws"
    pinecone_region: str = "us-east-1"
    pinecone_create_index: bool = True
    pinecone_timeout_seconds: int = 120

    # --- Links ---------------------------------------------------------------
    # Set when the API is behind a proxy or public hostname; otherwise links
    # are derived from the incoming request.
    public_base_url: Optional[str] = None
    seed_sample_image: bool = True

    # --- Upload limits ------------------------------------------------------
    max_upload_bytes: int = 10 * 1024 * 1024
    max_image_dimension: int = 3000
    max_batch_size: int = 25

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
