"""Application configuration using Pydantic Settings."""
from typing import Optional

from pydantic import AliasChoices, Field, model_validator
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
    # --- Model provider -----------------------------------------------------
    # The model calls (vision, intake, upright, judge, ...) go to Claude Haiku 5.5
    # by default; embeddings stay on Gemini, so the key above is still required.
    # Unlike that key this one is optional -- but only while every step's model is
    # a Gemini one. Name a `claude-*` model on any step with this blank and
    # Settings refuses to construct (`_anthropic_key_for_claude_models`): there is
    # no quiet fall-back to Gemini. `.env` calls it ANTHROPIC_KEY; config-manager
    # sets ANTHROPIC_API_KEY from `py-image-analysis.v1.anthropicApiKey`.
    anthropic_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("ANTHROPIC_API_KEY", "ANTHROPIC_KEY", "anthropic_api_key"),
    )
    # A photograph is shrunk so its longer side is at most this many pixels before
    # it goes to Claude, which bills images by size where Gemini bills a flat 258
    # tokens. See app/core/claude_adapter.py.
    claude_image_max_px: int = 1024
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
    # Changing this invalidates every stored vector: a query of one width
    # cannot be scored against a stored vector of another. `image_vectors`
    # records each row's width in its `dimension` column and will hold two
    # happily, which is the trap -- a change means emptying the table and
    # re-ingesting, or truncating and renormalising the stored vectors
    # offline, never an in-place edit of this number alone.
    embedding_dimension: int = 1536

    # --- Scene analysis -----------------------------------------------------
    # embedContent cannot answer questions about a picture: a text part sitting
    # next to an image is embedded, not obeyed. Anything the pipeline needs to
    # *know* about an image comes from a second call, to generateContent.
    # Disabled, ingestion behaves exactly as it did before this existed.
    scene_analysis_enabled: bool = True
    # Claude Haiku 5.5 since 2026-11-18. The intake, judge, same-building,
    # forecast, stage-prompt and take-off models are blank by default and follow
    # this one. The setting keeps its GEMINI_ name -- it names a slot, not a
    # provider, and renaming it touches far more than it gains.
    gemini_vision_model: str = "claude-haiku-5-5"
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

    # --- The two-phase ingest ---------------------------------------------------
    # `POST /main/ingest` used to do the whole of the work inside the request: the
    # intake check, then an `embedContent`, then the fifty-eight-field probe, and
    # only then an answer. That is $0.002828 and, on the Odia and Bengali signage
    # this corpus is full of, 20 to 60 seconds a photograph -- measured, and it is
    # the probe's truncation retry that makes the tail so long. The caller waiting
    # on the other end of it is a field executive holding a phone at a site, and
    # the only thing they need back is whether the photograph was any good.
    #
    # So the request now stops at the door. The check runs, the verdict and the
    # bytes are recorded, the answer goes out, and the embed and the probe happen
    # afterwards off `image_ingest_queue`. What the caller waits for falls from an
    # embed plus a probe to one small model call -- $0.000776, and one round trip
    # rather than three.
    #
    # **Deferral is the ROUTE's decision and never the service's.**
    # `EmbeddingService.ingest_image` still ingests in full, in line, and still
    # answers `success` | `error` | `refused`; the fourth outcome, `queued`, is
    # minted by the route that chose to defer. That division is load-bearing and
    # not tidiness: the auto watcher and the area fill-in call `ingest_image` and
    # then COMPARE immediately afterwards, so they need the vector present when
    # the call returns. A service that deferred on its own judgement would hand
    # them an empty circle, and an empty circle does not read as a deferral -- it
    # reads as a clean photograph with no neighbours, which is the answer this
    # whole service exists not to give wrongly.
    #
    # Off, `/main/ingest` behaves exactly as it did: one request, everything in it.
    ingest_defer: bool = True
    # Whether the second phase exists at all -- the `image_ingest_queue` table and
    # the one worker that drains it. Two switches rather than one because they
    # fail in different directions: this one says there is somewhere to put a
    # photograph, and INGEST_DEFER says the front door uses it. With this off a
    # deferred ingest would be a photograph accepted and then dropped, so the
    # route must ingest in line whatever INGEST_DEFER says.
    #
    # The worker is started and stopped WITH THE AUTO WATCHER, deliberately: both
    # are background loops over the same rate-limited Gemini account, and two
    # independent start switches is two ways to have half a pipeline running while
    # a screen says it is on.
    ingest_queue_enabled: bool = True
    # Seconds the worker sleeps when it finds nothing to claim. `claim_next` is one
    # indexed `UPDATE ... RETURNING` off `(state, queued_at)`, so this can be short
    # without loading the record database -- the same reasoning as
    # AUTO_WATCHER_POLL_INTERVAL_S, and shorter than it because what is being
    # waited for here is a photograph somebody has this second finished uploading.
    ingest_queue_poll_interval_s: float = 2.0
    # How many rows one tick claims. ONE, and it is the same rule as everywhere
    # else in this codebase rather than a knob to turn up: runs are sequential, one
    # image at a time. Several at once was tried and did not make a run faster --
    # there is a single rate-limited Gemini account behind all of it, so lanes do
    # not multiply throughput, they move the queue out of the table and into the
    # API and turn a wait into a 429. The concurrency machinery here was deleted,
    # not pinned to 1. This number exists so a tick can be made to work through a
    # small backlog without a restart; it is not a lane pool and must not become
    # one.
    ingest_queue_batch: int = 1
    # How many times a row may be claimed before it is left alone at `error`. A
    # queued ingest fails for two quite different reasons and the count is what
    # separates them: S3 refusing a link for a moment, which the next attempt
    # fixes, and bytes that will never decode, which no number of attempts will.
    # Three is enough for the first and small enough that the second stops
    # spending an embed on every poll for ever. The row stays in the table with
    # its `message` rather than being deleted -- a photograph the queue could not
    # ingest is exactly the thing somebody has to be able to find.
    ingest_queue_max_attempts: int = 3
    # Seconds after which a row still marked `running` may be claimed again. There
    # is one worker and it dies with the process, so a `running` row older than
    # this is not a race with another drainer -- there is no other drainer. It is a
    # restart, or Docker Desktop stopped mid-probe, which this service is already
    # known to take about 40 seconds to notice.
    #
    # 900 is fifteen minutes: comfortably past the 20-60 seconds one image takes at
    # its worst plus a truncation retry, so a slow photograph is never taken off a
    # worker that is still working on it, and short enough that a crash does not
    # strand a row until somebody notices it by hand.
    ingest_queue_stale_after_s: float = 900.0
    # **Pay for the front door once per photograph, ever.**
    #
    # `image_id` is a hash of the bytes, so the same photograph filed under a
    # second link resolves to the same id -- which in this corpus is not an edge
    # case, it is the thing the service exists to find. On, a second arrival is
    # answered out of the `image_intake` row the first one wrote: the verdict is
    # rebuilt, `stage` comes back as `reused` rather than `model` so no cost report
    # counts a call that never went out, and the usage is a genuine zero. The
    # $0.000776 is the small half of what that saves; the large half is that the
    # second arrival now waits on nothing at all.
    #
    # **The verdict is rebuilt, never recomputed.** Nothing re-derives it from the
    # stored answers. Three of the five refusal rules are policy with a setting
    # behind them, so re-deriving would mean a photograph refused last month comes
    # back accepted today because somebody turned INTAKE_REQUIRE_WHOLE_BUILDING
    # off -- silently, with no row anywhere recording that it had happened.
    #
    # An ERRORED row is never reused. `image_intake` is append-only and nothing
    # supersedes a row, so reusing one would freeze a transient 503 into a
    # permanent non-verdict for that photograph for good. A check that failed is
    # paid for again, which is the cheaper of the two mistakes available here.
    intake_reuse_checks: bool = True
    # How old a stored verdict may be and still be reused, in days. 0 means never
    # expire, and 0 is the default because a verdict is a statement about a
    # photograph, and photographs do not change. What changes is the questionnaire
    # and the policy switches -- and a day count is the wrong instrument for that:
    # a re-fit replays `image_intake` and rewrites what it concludes, it does not
    # wait for rows to age out. Set this above zero only where a deployment would
    # rather re-pay $0.000776 than answer from a build of the questionnaire it no
    # longer trusts.
    intake_reuse_max_age_days: int = 0
    # **A field executive's objection now releases the photograph.** This reverses
    # the policy `image_intake_challenges` shipped with, which was that a challenge
    # records the objection beside the verdict and changes nothing about it.
    #
    # What has not changed, and will not: the verdict in `image_intake` is never
    # overwritten. The refusal is the evidence a re-fit reads, and a log that
    # recorded what people wanted rather than what happened would be worth nothing
    # to fit against. The release is a separate pair of columns -- `released` and
    # `released_at` -- and the row that said `reupload` still says `reupload`.
    #
    # What has changed is that the photograph goes into `image_ingest_queue` with
    # `released_by='challenge'` and is ingested from there with the gate SKIPPED:
    # asking the door a second time would refuse the very image the person just
    # won the argument about, and then mark the queue row done with nothing
    # embedded. It costs a full $0.002828, spent because somebody who was standing
    # at the site says the machine is wrong, which is the best evidence anything
    # has at that point. Off, a challenge is what it used to be -- a queue of the
    # cases the rules can be corrected against, and nothing more.
    #
    # A refused UPLOAD can only be released while INTAKE_KEEP_ORIGINAL is on: the
    # bytes in `image_intake_photos` are the only copy of it that exists, because a
    # refusal by design leaves nothing behind. A release with neither a link nor an
    # original fails and says so, rather than queueing a row nothing can ever
    # drain.
    intake_challenge_releases: bool = True

    # --- The reorder: describe first, then rule -------------------------------
    # **The reorder.** On, an ingest runs the free local look at the bytes, then
    # the `embedContent` and the fifty-eight-field probe, and only THEN asks the
    # intake gate whether the photograph is acceptable -- so a refused photograph
    # arrives at the door already described. Off is the order the gate shipped in:
    # the door first, and nothing embedded behind a refusal.
    #
    # The trade is a real one in both directions and it should be read honestly
    # rather than argued for. A refused photograph now costs the full $0.002828
    # instead of the $0.000776 it used to, because the embed and the probe have
    # already been paid for by the time the refusal happens. What is bought with
    # that difference is two things:
    #
    #   * A challenge becomes a FLAG FLIP rather than a re-ingest. Under the old
    #     order a released refusal went back into `image_ingest_queue`, the bytes
    #     were fetched again -- or, for an upload, recovered out of
    #     `image_intake_photos`, which is the only copy of it that exists -- and
    #     the $0.002828 was spent then. Under this one the vector and the
    #     questionnaire are already there, so releasing costs nothing but a row.
    #     It is the same money; it is spent earlier, and on every refusal rather
    #     than later and only on the disputed ones.
    #   * Every refusal now carries a COMPLETE QUESTIONNAIRE. That is the evidence
    #     a rule re-fit reads, and its absence is the reason the re-fit has never
    #     been possible: only accepted photographs were ever probed, so the 495
    #     refusals in the corpus have no answers behind them at all. See
    #     INTAKE_VERDICT_FROM_SCENE below, which is blocked on exactly that.
    #
    # On a corpus refusing about half, the two roughly cancel. The live log
    # refuses 56.6% of 875 checks, so a little over half of everything arriving
    # now has $0.002828 spent on it that the old order would not have spent, and
    # a little under half of it stops paying the $0.000776 door charge a second
    # time when it is released and re-ingested. Neither figure is a saving worth
    # switching for; the questionnaire behind the refusals is.
    #
    # **THE BUG THIS INTRODUCES, WHICH IS NOT OPTIONAL TO HANDLE.** With the probe
    # in front of the gate, a REFUSED photograph now has a vector.
    # `EmbeddingService._already_held` asks the vector store what it holds and
    # treats a hit as "this image is already past the door" -- which was a sound
    # inference only while nothing but an accepted image was ever embedded. Left
    # alone, re-POSTing a refused link a second time finds the vector, skips the
    # gate entirely and answers success: the refusal is laundered into an accept,
    # silently, and the challenge mechanism is bypassed by anybody who submits
    # twice. Presence in the vector store is therefore NO LONGER the gate bypass;
    # the pipeline state is. A photograph sitting at `held` must come back refused
    # from the STORED verdict, spending nothing; one that was `released`, or that
    # a reviewer cleared, goes through. That is what PIPELINE_STATE_ENABLED below
    # is for, and it is why this switch and that one are not independent in
    # practice even though they are two settings.
    ingest_probe_before_gate: bool = True
    # Stand a new photograph upright before it is embedded and read. About a fifth
    # of the CRM's photographs are saved on their side with no EXIF tag, and the
    # embedding is not rotation-invariant: one photograph against itself turned
    # 90 degrees measured 0.935, turned 180 measured 0.914 -- both under the 0.95
    # "same" bar, so a reused photo sent sideways was never a duplicate.
    #
    # Asked as a CHOICE, not a direction: the photograph four ways round in one
    # 2x2 grid, "which is upright". Measured on 24 verified-upright photos at four
    # known turns: 94/96 right. Asking for the direction directly measured 56/86
    # both as the existing enum and as "which edge is up" -- the model knows
    # upright when it sees it and cannot name a turn. One image tile, $0.000123.
    # See app/core/upright.py. Only the bytes sent to the models are turned;
    # `image_id`, the door and the kept original all see the photograph as filed.
    upright_enabled: bool = True
    gemini_upright_model: str = "claude-haiku-5-5"

    # --- The tamper check ----------------------------------------------------
    # One more call on a new photograph the front door has accepted: is this a
    # camera pointed at the scene, or a photo of a screen, a screenshot, an
    # edited stamp, an AI picture. Its own fixed, versioned prompt and never a
    # field on the door's questionnaire or the judge's -- see
    # app/core/tamper_check.py. A finding only ever raises a head office review;
    # the absence of one clears nothing.
    #
    # Measured 2026-10-13 on 200 real visit photographs and 56 made cases, see
    # docs/tamper_check.md: it sees a screenshot (12 of 12) and a photographed
    # screen where anything of the screen shows (17 of 22 simulated), raised 2 of
    # the 200 real ones -- both of which look like photographed screens -- and
    # saw NONE of 6 AI-edited photographs or 8 hand-edited stamps. $0.000475 a
    # photograph.
    #
    # PARKED 2026-10-14, off by default and kept: AI-made pictures are left for a
    # later round. Edited copies of real photographs are still caught, by the
    # pixel line-up (NEAR_COPY_ENABLED), which is a re-upload check and not this.
    # Switch this on with the `ai_picture_shape` verdict rule to bring it back.
    tamper_check_enabled: bool = False
    # Whether the model is asked at all. OFF: the one answer this gate acts on is
    # `ai_made`, and the model gave it for none of 6 AI-edited photographs, so
    # asking is $0.000475 a photograph for nothing. What still runs with this off
    # is the free shape check below. Turn it on to have the four levels recorded.
    tamper_ask_model: bool = False
    # gemini-3.1-flash-lite and not the vision model: on the same cases it caught
    # 17 of 22 photographed screens against gemini-2.5-flash's 13, for two thirds
    # of the price. Blank falls back to GEMINI_VISION_MODEL -- and then
    # TAMPER_THINKING and the two PRICE_TAMPER rates have to follow it.
    gemini_tamper_model: str = "gemini-3.1-flash-lite"
    # A number is Gemini 2.5's thinkingBudget, a word is 3.x's thinkingLevel,
    # blank sends neither. Thought tokens bill as output, and on a call whose
    # honest answer is fifty tokens they would be most of the bill. `minimal` is
    # the least 3.1 Flash-Lite accepts and measured zero thought tokens.
    tamper_thinking: str = "minimal"
    # The clues are fine detail, so the picture is sent at the highest detail on
    # offer. Blank leaves it to the model's default.
    tamper_media_resolution: str = "MEDIA_RESOLUTION_HIGH"
    tamper_max_output_tokens: int = 300
    # The weakest answer that raises a review: `clear` or `possible`.
    tamper_flag_level: str = "clear"
    # One switch per check. Off stops the check raising a review; what the model
    # answered is still recorded, so switching one back on re-reads nothing.
    # The last two are on because they raised nothing false in 208 genuine
    # photographs, not because they were seen to work: they caught 0 of 8 and
    # 0 of 6. Do not read their silence as a finding.
    #
    # This gate is about AI-edited photographs. A photograph of a screen, a
    # screenshot and a stamp are the compare stage's to act on -- the gate 1
    # questionnaire already reads `rephotograph_suspected` -- so those three
    # raise nothing here.
    tamper_flag_recaptured: bool = False
    tamper_flag_screenshot: bool = False
    tamper_flag_stamp_edited: bool = False
    tamper_flag_ai_made: bool = True
    # The free finding: the picture has the shape an image tool writes and a
    # phone camera does not. 0 of 469 real photographs, 4 of 5 AI edits. See
    # TOOL_SHAPES in app/core/tamper_check.py.
    tamper_flag_ai_shape: bool = True
    # Whether the intake verdict is DERIVED from the fifty-eight-field
    # questionnaire the probe has now already answered, instead of bought as a
    # second model call of its own. With the reorder above on, those answers are
    # sitting there by the time the door is asked, so deriving the verdict from
    # them would take the $0.000776 back off every photograph -- which is the
    # whole reason anybody would want this.
    #
    # FALSE, and it stays false until somebody re-measures.
    # `scripts/measure_intake_from_scenes.py` was run over the 423 photographs
    # that hold both an intake verdict and a questionnaire. With the policy
    # difference removed -- so the derived rules and the recorded call were being
    # asked the same question -- a derived verdict agrees with the call on 86.5%
    # of them, and would INVENT 57 refusals the call did not make. Fifty-seven
    # photographs sent back to a field executive who would not have been sent
    # back is not a rounding error on 423; it is the flow this service is judged
    # on.
    #
    # Worse, and this is the part more data does not fix: the sample is biased
    # beyond repair. Only ACCEPTED photographs ever got a questionnaire, so the
    # 495 refusals in the corpus have nothing to derive from -- the 86.5% is
    # agreement measured only where the door had already said yes, and the
    # direction the derivation gets wrong is precisely the one there is no sample
    # of. And two of the six fields the rules read -- `work_framing` and
    # `building_framing` -- have no counterpart in the questionnaire at all, so
    # two of the six inputs would have to be guessed rather than read.
    #
    # So the switch exists, because the reorder is what makes the measurement
    # possible for the first time: refusals now carry answers, and in a few
    # thousand checks' time there will be a corpus to re-fit against. Turn it on
    # when somebody has probed the refused originals and re-measured, and not
    # before.
    intake_verdict_from_scene: bool = False

    # --- Head office review -------------------------------------------------
    # **Whether a finding opens a queue rather than just being a finding.** On, a
    # fraud-flagged comparison and a photograph that came through on a challenge
    # both open a row in `image_reviews`, and a person has to say yes or no
    # before the photograph may go on to a stage reading. Off, both behave as
    # they did before this pass: a fraud finding is a flag on a comparison that
    # somebody may or may not ever look at, and a challenged photograph goes
    # straight through on the field executive's word alone.
    #
    # It is a new table and not `image_approvals`, and the reason is structural
    # rather than tidiness. `image_approvals` is keyed on `comparison_id`, and a
    # photograph that reaches head office BECAUSE IT WAS CHALLENGED may have no
    # comparison at all -- a dealer with no neighbours in the corpus produces no
    # pair, and so no id to approve. Keying the queue on `image_id` is the fix,
    # because the photograph is the one identity every stage of this pipeline
    # shares. `image_approvals` keeps existing and keeps its meaning: one
    # reviewer's tick or cross on one PAIR. See app/core/review_record.py.
    review_queue_enabled: bool = True
    # Whether a photograph that came through on a challenge needs a person before
    # it may have a stage reading, EVEN IF the fraud check found nothing in it.
    #
    # Asked for explicitly, and the reasoning is worth writing down: a field
    # executive cannot release their own photograph all the way to a permanent
    # reading unreviewed. A challenge is the one place in this service where the
    # party being checked overrules the check, and it is deliberately cheap to
    # file -- a sentence and a button, with no authentication behind either.
    # Letting that sentence carry a photograph past a clean fraud check and into
    # `floor_readings`, which is what the schedule forecast reads from, would
    # make the gate optional for anybody willing to type. So a `released`
    # photograph is bound for head office whatever gate 3 concluded, and a clean
    # fraud check on it is evidence FOR the reviewer rather than a substitute for
    # them.
    #
    # Off, a released photograph is treated like any other once the fraud check
    # has cleared it, and only a fraud finding opens a review.
    review_required_for_challenge: bool = True

    # Reviewers whose rulings are tests, not head office's word: left off the
    # fraud employee report (History > Fraud employees). Comma-separated, case
    # does not matter.
    fraud_report_excluded_reviewers: str = "smoke-test"

    # --- The pipeline state -------------------------------------------------
    # Whether `image_pipeline` is written: one row per photograph saying which of
    # the gates it has reached, and when it got there.
    #
    # It is DERIVED and it is also LOAD-BEARING, which is an uncomfortable pair
    # and worth being explicit about. Derived, because every state it records
    # could in principle be recovered by joining `image_intake`,
    # `image_intake_challenges`, `image_ingest_queue`, `image_comparisons`,
    # `image_reviews` and `floor_readings` -- and app/core/workflow_build.py
    # exists because doing exactly that join in a browser kept stitching rows
    # from four different photographs into one plausible-looking run.
    # Load-bearing, because with INGEST_PROBE_BEFORE_GATE on it is the only thing
    # standing between a refused photograph and the laundering described above:
    # the vector store can no longer answer "is this past the door", and this
    # table is what answers it instead.
    #
    # So off is not a neutral setting. With this off and the reorder on, a
    # re-POST of a refused link has nothing to consult and the old behaviour --
    # vector present, therefore accepted -- comes back. An install that wants no
    # state table should turn INGEST_PROBE_BEFORE_GATE off with it; the two are
    # read together for that reason. Blank RECORD_DB_HOST has the same effect and
    # cannot be helped: with no record database there is nowhere to keep a state,
    # every write here is a warning and a shrug like every other log write in
    # this service, and the honest conclusion is that such an install must not
    # run the reorder.
    #
    # The state vocabulary itself is defined once, in app/core/pipeline_record.py,
    # as module constants plus a STATES tuple in pipeline order, and every other
    # module and both screens import them from there rather than spelling the
    # strings again. A state name typed twice is a funnel that silently loses a
    # column, and a funnel that does not add up is worse than no funnel.
    pipeline_state_enabled: bool = True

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
    # Blank: the connection's default search_path. Set, every table lives in that
    # schema instead -- the free test suite uses `uzi_test` in the real database.
    record_db_schema: str = ""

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
    # Connections kept open and handed round. A fresh TCP handshake plus auth per
    # row is most of the cost of a write, and the pool is what avoids paying it
    # 250 times. Idle connections are pinged and silently reconnected, so the
    # server's wait_timeout cannot hand a caller a dead socket. 10 (was 5): the
    # six queue lanes (queue_lanes_* below) each hold one while they claim or
    # write, and the console's screens must not queue behind them. With the stage
    # store's own 3 (`stage_db_pool_size`) a process holds at most 13 connections
    # on the shared Postgres, 26 while a deploy overlaps two, under its limit of 100.
    record_db_pool_size: int = 10

    # --- The stage-detection database ---------------------------------------
    # Where the per-floor stage readings live. A database of its own, not a
    # table in the record database: stage detection is a different kind of
    # output — a timeline of a building rather than a check of a photograph —
    # and mixing it into the record database's retention policy, backup window
    # and disk budget is how a second workload ends up sized into the first.
    #
    # **Credentials fall back to the record database's.** An install that
    # already has RECORD_DB_HOST / RECORD_DB_USER / RECORD_DB_PASSWORD set and
    # only wants a second database on the same server sets STAGE_DB_NAME alone.
    # That is the common case — a second Postgres database on the same host —
    # and it should not require five new environment variables to express.
    #
    # **Blank STAGE_DB_HOST means the readings are computed and not kept.**
    # The service still starts, still reads photographs and still returns
    # stage answers; it simply keeps no record of them. This is the same
    # bargain RECORD_DB_HOST blank makes for the audit logs, and it is why
    # every caller treats a write failure as a warning rather than an error.
    # An unconfigured host must never raise at import or return a 500.
    stage_db_host: Optional[str] = None
    stage_db_port: int = 5432
    stage_db_user: Optional[str] = None
    stage_db_password: Optional[str] = None
    # Co-located in the record database rather than a database of its own,
    # because `uzi_app` has no CREATEDB and the only role on the server that
    # does is `postgres`. The tables are `floor_readings` and `project_floors`,
    # made by migrations/record at start-up; every reading is DERIVED from one
    # SQL pass over image_comparisons, image_approvals and image_scenes, at no
    # model cost -- so splitting them out later is this line plus a re-run, not
    # a migration, for as long as the history here is not worth keeping.
    stage_db_name: str = "uzi_image_analysis"
    # Set under pytest to the test schema, so the stage connection can never see the live tables.
    stage_db_schema: str = ""
    # The stage store's own pool. It used to read `record_db_pool_size`, so raising
    # that for the queue lanes would have doubled what each process holds on the
    # shared Postgres. Three is enough: stage readings are written by one queue
    # lane, the hourly stage catch-up and the Stage detection screen.
    stage_db_pool_size: int = 3
    # Which CRM column is authoritative for the floor estimate. `total_floor`
    # is a foreign key into `stages_construction_tbl` and gives a decoded
    # count; `noofFloor` is a raw integer 0–11 that disagrees with
    # `total_floor` constantly — 93,120 rows have `total_floor = 4` (one
    # floor) alongside `noofFloor = 4`. Both are stored; this decides which
    # one drives the headline. See docs/floor_stage_spec.md section 2.
    floor_estimate_column: str = "total_floor"

    # --- The URL log --------------------------------------------------------
    # The main API takes links, not uploads, so the URL is the input -- and it
    # is the one thing neither `image_vectors` nor scenes.csv is keyed by. Every URL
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
    # audit question this service exists to answer, and a search records
    # nothing about itself. Every /main/match call therefore writes one row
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
    # Claude Haiku 5.5, which every model call is priced at when its model is a
    # `claude-*` one (prompts up to 100k tokens). Keep them in step with the list
    # price, as the Gemini rates above are.
    price_claude_input_per_m: float = 0.10
    price_claude_output_per_m: float = 0.50
    # 0.45, not the 0.15 this carried until now. 0.15 is the rate for the
    # retired text-only embedding-001; gemini-embedding-2, which is what both
    # embedContent calls actually go to, lists at 0.45. See
    # docs/vision_probe_findings.md. The correction moves a per-image bill by
    # about 0.0001 USD -- immaterial to any decision, but costs.md is written
    # to be quoted later, and a figure that is 3x low on one of its four lines
    # should not be the one on the record.
    price_embed_per_m: float = 0.45
    # The tamper check's own rates, because it does not run on the vision model:
    # list price for gemini-3.1-flash-lite on 2026-10-13. Keep them in step with
    # GEMINI_TAMPER_MODEL.
    price_tamper_input_per_m: float = 0.25
    price_tamper_output_per_m: float = 1.50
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
    # Connections to the CRM kept open and handed round. Each new one costs a
    # TCP handshake and a MySQL login -- the connect alone measured 151 ms from
    # the office on 2026-10-12 -- and a screen used to open four to nine of
    # them. A connection idle at least `visit_db_pool_idle_ping_s` is pinged
    # before it is handed out, and one older than `visit_db_pool_max_age_s` is
    # replaced, so the server's wait_timeout never hands a caller a dead socket.
    visit_db_pool_size: int = 4
    visit_db_pool_idle_ping_s: float = 30.0
    visit_db_pool_max_age_s: float = 600.0

    # --- The cache -------------------------------------------------------------
    # Redis in front of the screens' counts, breakdowns and lookups. See
    # app/core/cache.py. Empty means no cache: every value is computed, as
    # before. From config-manager's `redis.server.url`, which every service
    # shares (`global.redis.server.url`, the stage Redis on the database host);
    # config-manager beats a local .env's `redis://localhost:6379/0`.
    redis_url: str = ""
    # The Redis database this service keeps to, when REDIS_URL names none. The
    # server is shared: py-ai-pjp keeps to 5 and others to 0, so ours is 4
    # (empty when this was set, 2026-10-14). config-manager key `redisDb`.
    redis_db: int = 4
    # The expiry of a cached value. Our own writes clear what they change, so
    # this only bounds how stale a count can be after a SEPARATE process -- a
    # script -- wrote to the same tables.
    cache_ttl_s: int = 60

    # --- The visit location index -------------------------------------------------
    # Our own indexed copy of where every visit was filed, so "what was filed
    # within 300 m" is a lookup and not a 1.97 s scan of the CRM's whole visit
    # table. See app/core/visit_index.py. Off, the search scans the CRM as before.
    visit_index_enabled: bool = True
    # Mirror the positions into a Redis geo set (REDIS_URL) for the lookup.
    # Postgres stays the record; off, or with Redis down, its own index answers.
    visit_index_redis: bool = True
    # How many dh_ids one CRM read covers while building or syncing.
    visit_index_chunk: int = 20000
    # How many of the newest dh_ids every sync re-reads. A visit row is written
    # first and its photograph link a moment later, so the newest ids have to be
    # read again or those visits would never be indexed. About seven hours of
    # visits at the rate measured on 2026-10-13 (~7,000 dh_ids a day).
    visit_index_tail: int = 2000
    # How often the index is synced: by the background loop, and by a search
    # that finds the last sync older than this.
    visit_index_sync_every_s: float = 30.0

    # --- Background work, beside the screens -------------------------------------
    # See app/core/background.py. All of it runs in the one API process.
    background_tasks_enabled: bool = True
    # How often the ids a screen met and the CRM directory did not know are
    # fetched (app/core/crm_directory.py).
    crm_fill_every_s: float = 5.0
    # When the whole directory is re-read from the CRM, in IST.
    crm_refresh_hour_ist: int = 3
    # How often the stage-detection reconcile runs. It used to run inside the
    # Stage detection screen's GET, where it could cost a ~4 s CRM scan. 0 off.
    # Hourly (was 10 min): the stage queue does the work, this is a safety net.
    stage_catchup_every_s: float = 3600.0
    # The step queues (app/core/queue_worker.py): seconds an idle worker sleeps
    # between looks, how long a job may run before it is taken back, and how many
    # days a done job is kept.
    queue_idle_sleep_s: float = 2.0
    queue_stale_after_s: int = 900
    queue_purge_days: int = 30
    # Lanes per step: photos one step checks side by side, each lane strictly one
    # photo at a time, and never two of one IHB or one field employee at once
    # (`JobStore.claim`). Measured on stage over 14 days: verdict takes 34 s a
    # photo and ~1,650 a day arrive in about 10 hours, so one lane falls ~1.6 h
    # behind for every peak hour; three clear a peak hour in ~0.55 h. Two intake
    # lanes leave room for Gemini slow spells; stage takes ~0 s. Also read from
    # config-manager. A value below 1 is taken as 1.
    queue_lanes_intake: int = 2
    queue_lanes_verdict: int = 3
    queue_lanes_stage: int = 1
    # Threads behind `asyncio.to_thread` and `run_in_executor(None, ...)`, set as
    # the event loop's default pool at startup (`background.use_worker_threads`).
    # Python's own default is min(32, cpus + 4), five threads on the 1-vCPU task,
    # and those five are shared by the six lanes (every store call and the
    # verdict's judge and candidate work) and every screen's database read, so
    # at a peak the screens stall and the lanes cannot all run. The threads
    # mostly wait on Gemini and the databases, not the CPU, so 32 costs little.
    worker_threads: int = 32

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
    #
    # **1 April 2026 -- the start of the financial year (Soumya, 2026-10-13):
    # nothing filed before it is brought in.** It was 1 June 2025 until then.
    # The auto watcher's feed (`new_since`, `dh_id_back`) and the refill script
    # apply it too, so a watcher started from an old position cannot import
    # what the floor keeps out. The visit location index is built for one floor
    # and refuses to answer under another: after changing this, run
    # scripts/build_visit_index.py. The console's date pickers carry the same
    # date as `MIN_DATE` in react-image-analysis/src/modules/fraud/lib/format.js.
    db_min_date: str = "2026-04-01"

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
    # Who `post_user` is: the employee table, joined LEFT so a visit by an id with
    # no employee row still shows, as the bare id. These were read off the
    # settings object with the same defaults before they were fields, so an
    # environment variable of the name could never reach them; now it can.
    db_employee_table: str = "employee_tbl"
    db_employee_id_column: str = "emp_id"
    db_employee_name_column: str = "emp_name"
    db_employee_code_column: str = "emp_code"
    # The three tables behind the floor estimate (`floor_estimates_for`).
    db_project_table: str = "recomend_project_tbl"
    db_project_account_table: str = "rec_project_account_tbl"
    db_construction_stage_table: str = "stages_construction_tbl"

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
    #   STAGE_COMPLETION_PCT=excavation_foundation=12,plinth=24,
    #   structural_frame=45,slab_cast=68,plaster_finishing=90,complete=100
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
    # ON: the Verdict screen is a flag and a reason, and both come from this
    # layer. With it false, `POST /compare` falls back to what it was -- a local
    # query, a dot product, three bars, no spend and no network -- which is a
    # different product, not a cheaper one. Every row records which layer
    # decided it.
    judge_enabled: bool = True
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

    # "Different building" is Gemini's word, asked with the pictures and nothing
    # else (`app/core/same_building.py`): the new photograph beside this
    # account's most recent earlier ones. Asked only when the verdict rule
    # `different_building` is on and the account has an earlier photograph.
    # Blank follows JUDGE_MODEL, then GEMINI_VISION_MODEL; it is billed at the
    # vision rates, so keep it on a model priced like them.
    same_building_model: str = ""
    # As JUDGE_THINKING: a number is 2.5's thinkingBudget, a word is 3.x's
    # thinkingLevel, blank sends neither. 1024 and not 0: on the 2026-10-14
    # bench thinking took different buildings caught from 5 of 10 to 8 of 10
    # and honest visits called different from 4 of 25 to 3, for $0.0021 a
    # check against $0.0005. A budget is added to the output cap below.
    same_building_thinking: str = "1024"
    # How many earlier photographs go beside the new one. Each is one image tile.
    same_building_photos: int = 3
    # The longest side each picture is shrunk to before it is sent.
    same_building_max_px: int = 768
    # How many candidates the judge is SHOWN, as photographs, beside the upload's
    # own: those the copy check matched first, then the most similar. 0 sends
    # none, and the judge reads only the numbers and the questionnaires -- which
    # called two different brick houses 0.947 alike and 5 km apart "reused"
    # (2026-10-29). 258 tokens a photograph, measured. Shrunk to JUDGE_IMAGE_PX.
    judge_images: int = 0
    judge_image_px: int = 512
    same_building_max_output_tokens: int = 200

    # And one number layer three does NOT pay for. `scene_verdict` derives
    # `area_agreement` -- two photographs logged at one spot that are not of the
    # same place -- from the metres, the cosine and both stored questionnaires.
    # Free, no model call, and the inverse of the duplicate check: a visit whose
    # picture is of somewhere else is as false a record as a picture filed twice.
    #
    # Two of its three signals reuse numbers that were already measured:
    # SITE_CLUSTER_RADIUS_M for "can these two fixes be one site", and
    # FRAUD_MISMATCH_THRESHOLD for "these look nothing alike", which
    # scripts/analyze_thresholds.py read off the 1st percentile of the
    # same-user-far-apart distribution rather than guessing.
    #
    # This is the third: how much of the questionnaire two photographs of one place
    # have to agree on. It was measured, and the measurement says the reading is
    # NOT yet fit to raise a flag -- which is why no rule in FLAG_RULES reads
    # `area_agreement` and this column is recorded and nothing more. (The
    # `too_different` flag is a different reading, `dealer_match`, below.)
    #
    # `scripts/area_disagreement_report.py` over 360 saved comparisons, 275 with a
    # scene row on both sides:
    #
    #   place agreement inside 150 m   mean 0.717   (n=136)
    #   place agreement outside it     mean 0.692   (n=139)
    #   gap                                 +0.025
    #
    # Pairs far apart are mostly of different places by construction, so that gap
    # should be wide and it is noise. Per field it is worse: `primary_subject`
    # agrees MORE on far-apart pairs than on close ones (0.818 against 0.933) and
    # so does `brands_visible` (0.000 against 0.147). No subset of the fields
    # separates -- dropping the weakest ones moves the gap to -0.002.
    #
    # The reason is the sample rather than the fields, and it is measurable. Every
    # row in `image_comparisons` is a pair somebody or something CHOSE -- a
    # reviewer on the Side by side screen, or the watcher pairing an upload with
    # its nearest match -- and a FAR-APART pair only gets chosen when it already
    # looks alike. Measured: mean similarity 0.811 outside the radius against
    # 0.780 inside it, with 66% of the far pairs in the `close` band against 46%
    # of the near ones. So "outside the radius" here is not "random different
    # places"; it is "different places that already look similar", which is
    # exactly the population that agrees about the place fields. This log cannot
    # supply the negative control the fit needs. A random sample of same-area
    # pairs can, and that is what the area search produces.
    #
    # Second finding, and it binds harder: similarity inside the radius has p1
    # 0.582, above the 0.55 cosine bar. Fewer than 1% of close pairs are unlike
    # enough for that signal to fire at all, so with two-of-three required the
    # rule reads `disagrees` on 0 of 360 rows at every floor to 0.6, and 1 at 0.7.
    # FRAUD_MISMATCH_THRESHOLD was fitted on same-user-FAR-APART pairs, a
    # different population from the inside-the-radius one this reads.
    #
    # 0.5 stands as the neutral half until a corpus that can fit it exists. 0 turns
    # the questionnaire half off; the cosine alone can never reach `disagrees`, so
    # 0 disables the finding entirely without touching FLAG_RULES.
    verdict_area_agreement_floor: float = 0.5

    # The `too_different` flag: a photograph that looks like none of its dealer's
    # other photographs. Raised only when BOTH the best cosine and the best
    # whole-questionnaire agreement against the dealer's photographs fall below
    # these -- see `scene_verdict.derive_dealer_match`. Measured 2026-09-17 over
    # 1,916 stored photographs: 0.75 / 0.70 flags 3.0% of an account's own
    # photographs and catches 22% of photographs from another account. 0.75 /
    # 0.75 is 5.1% and 35%. Either at 0 switches the flag off.
    dealer_mismatch_similarity: float = 0.75
    dealer_mismatch_scene_agreement: float = 0.70

    # --- The rule engine: rewriting the stage definitions ----------------------
    # `app/core/stage_prompt_writer.py`. Plain English in, the definitions block
    # of `image_fields.construction_stage` out. One text-only call, no photograph.
    #
    # Blank follows JUDGE_MODEL, then GEMINI_VISION_MODEL. This is prose about
    # prose -- no image is sent -- so it is the one ask in the service where a
    # stronger model costs nothing per photograph.
    stage_prompt_model: str = ""
    # A ceiling, not a reservation: an answer that finishes in 600 tokens bills
    # for 600. What the number decides is whether a long answer gets CUT OFF,
    # and a truncated one is the expensive failure -- the last rungs are missing,
    # `validate()` refuses it, and the call is paid for either way.
    #
    # 25,000. It was 3,000, and on gemini-2.5-flash that budget is shared with
    # the model's own thinking, so a nine-rung rewrite with any deliberation
    # behind it can hit the wall before it reaches `complete`.
    #
    # The price of a runaway, stated plainly: output bills at $2.50/M, so the
    # worst case is 25,000 x $2.50/M = **$0.0625 a press** against $0.0075 at the
    # old cap. A typical draft is $0.005301 measured and unaffected.
    #
    # This is NOT permission for a longer body. `stage_prompt.MAX_BODY` caps a
    # stored body at 8,000 characters and stays there, because those characters
    # are input on EVERY photograph read afterwards: 8,000 characters is about
    # 2,000 tokens, $0.0006 a read, already a fifth of the $0.002828 a full
    # reading costs. A 25,000-token body would add $0.0075 to every photograph --
    # nearly three times the entire cost of reading one.
    stage_prompt_max_output_tokens: int = 25000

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
    # Picking spends nothing: every vector these read back was bought when the
    # image was ingested, and a candidate the corpus holds no vector for is
    # dropped and counted, never ingested to fill a bucket. A candidate that has
    # a vector but no questionnaire -- the backlog is stored vector-only, see
    # scripts/fill_corpus.py -- is read on demand, CANDIDATE_READ_ON_DEMAND below.
    candidate_same_dealer: int = 10
    candidate_nearest_date: int = 10
    candidate_nearest_place: int = 10
    candidate_nearest_match: int = 10
    # The post-dedup cap, and the one that actually bounds the bill: the four
    # buckets overlap heavily, so 35 slots usually yields 15-25 distinct
    # photographs. Each costs up to about 700 tokens of prompt -- its whole
    # questionnaire and its match block -- and nothing else.
    candidate_max: int = 30
    # How many picked candidates that have a vector but no questionnaire get their
    # 59 answers read for this check, best first (the identical file, edited
    # copies, look-alikes, then the routine sources). About $0.003 each, bought
    # once and reused by every later check that picks the same photograph. 0 is
    # off: such a candidate then goes to the judge with its similarity alone.
    # See app/core/candidate_reads.py.
    candidate_read_on_demand: int = 5

    # --- The near-copy check: an edited copy, told apart by its pixels -------
    # `app/core/near_copy.py`. A recoloured, straightened, cropped, stickered,
    # screenshotted or turned copy of a photograph has new bytes, so `image_id`
    # misses it, and the judge -- which reads questionnaires, not pictures --
    # called 0 of 24 of them the same photograph. Local and free: a print is
    # written for every photograph at ingest, and each candidate's print is
    # lined up against the upload's before the verdict. A copy found this way
    # is decided like a byte-identical file, without a model.
    near_copy_enabled: bool = True
    # The bars, measured 2026-09-25 with the module itself on real visit
    # photographs; the module docstring and docs/near_copy.md carry the numbers.
    #   MIN_POINTS       similarity-fit inliers; unrelated pairs reached 10
    #   MIN_AGREEMENT    whole-picture edge agreement for a copy; real
    #                    back-to-back shots of one site reached 0.644
    #   MAX_PERSPECTIVE  a camera that moved; copies read at most 0.11
    #   VIEW_AGREEMENT   below this, a fit is noise rather than the same view
    near_copy_min_points: int = 20
    near_copy_min_agreement: float = 0.70
    near_copy_max_perspective: float = 0.15
    near_copy_view_agreement: float = 0.40
    # The corpus-wide hash search, which finds a copy no bucket above picked --
    # a recoloured photograph reused on an account forty kilometres away. Eight
    # turns and flips. Only a finder: what it returns is confirmed by the
    # keypoints or dropped, so it never adds a candidate on its own say-so.
    near_copy_hash_bits: int = 10
    near_copy_hash_limit: int = 5
    # Photographs ingested before prints existed have none. Up to this many are
    # downloaded and printed per verdict -- the account's own photographs first
    # -- and the print is kept, so each is fetched once. 0 checks only what
    # already has a print. `scripts/backfill_prints.py` does the rest in bulk.
    near_copy_fetch_max: int = 8
    near_copy_thumb_px: int = 640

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
    # Seconds to wait after a poll that found NOTHING. A poll that found something
    # is followed by the next one at once -- a burst is drained at the speed of
    # the pipeline, not of this clock -- so this only decides how soon a quiet
    # table is noticed to have woken up. `new_since` is an indexed scan, so it
    # can be short without loading the CRM's database -- see
    # `scripts/watch_new_uploads.py`, which polls the same way from outside the
    # process at the same default.
    auto_watcher_poll_interval_s: float = 5.0
    # The most new rows one poll will read. A ceiling on one tick's work, not on
    # detection: a burst larger than this is read ten at a time, each batch
    # followed straight away by the next, until a poll comes back empty.
    auto_watcher_batch: int = 10
    # How many `dh_id`s behind its place the feeder re-reads each poll, for
    # visits whose photograph arrived after the read passed them: the CRM files
    # the visit row first and `createFollowUp_v4` adds the photograph to it a
    # moment later. Never further back than where this process started or
    # "Start from now" moved it. 0 turns the look-back off.
    auto_watcher_lookback: int = 500
    # Visits the app marked as an Office visit (`account_priority_geotag_transactions.
    # marked_prefer_location_as`) are left out of the pipeline: the feeder passes
    # them without a job and the app's call answers 422. An office photo is not a
    # site photo, so the door would send it back as a selfie or "not
    # construction" (Soumya, 2026-11-09). False brings them back.
    pipeline_skip_office_visits: bool = True
    # How long `POST /api/v1/intake/visit/{dh_id}` -- the Retail CRM app saying a
    # visit's photograph is saved -- waits for the entry check before answering
    # `checking` and letting it finish behind: the wait for a free slot, for a
    # hold by the same IHB or employee to lift, and the check itself, all in this
    # one budget. Measured on stage 2026-10-30 over 1,597 checks: 7 s median, 9 s
    # at the 90th percentile, 70 s at worst (a rate limit). The node service
    # calling it inside `createFollowUp_v4` waits 15 s, so we answer first.
    visit_check_wait_s: float = 12.0
    # How many out-of-turn checks (`run_now`) may run at once in this process,
    # beside the queue lanes. A check past it waits for a slot within its own
    # budget and then answers `busy`, leaving the job waiting for its turn.
    visit_check_concurrency: int = 2
    # How many times a refused photograph may be taken again on the same visit, and
    # for how long after the visit's FIRST refusal. Advisory: the CRM filing is not
    # ours, so `GET /intake/mine` and `/intake/visit/{dh_id}/previous` only report
    # `allowed` and the app hides the retake. Also read from config-manager.
    reupload_max_attempts: int = 3
    reupload_window_minutes: int = 60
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
    # A ceiling in dollars on one whole watching SESSION, start to stop. The
    # per-upload ceiling above bounds one upload; nothing bounded how many
    # uploads a session left running overnight would pay for. Each upload's
    # ceiling is narrowed to what is left of this, so the session cannot pass it,
    # and the loop stops itself -- drainer included -- once nothing is left.
    # A start may send its own, up to AUTO_WATCHER_MAX_SESSION_USD_LIMIT.
    auto_watcher_max_session_usd: float = 5.0
    auto_watcher_max_session_usd_limit: float = 999.0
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

    # **Where a FORCED decoy is filed, and why it is one fixed place.**
    #
    # A forced upload arrives with no dealer and no GPS -- a photograph off a
    # phone carries neither -- so it borrows them. It used to borrow from
    # whichever pair was compared most recently, which meant every restart, and
    # every new comparison, moved the borrowed place. Forced uploads scattered:
    # each one drew its circle somewhere else, was compared against a different
    # set of real neighbours, and two runs a day apart were not comparable.
    #
    # Pinning them to ONE place is what makes a sequence of them evidence rather
    # than a series of unrelated demonstrations. The circle is drawn in the same
    # spot every time, the same real visits are nearby every time, and each new
    # forced upload is set against the ones already filed there -- which is the
    # reference a duplicate check needs in order to find anything at all.
    #
    # Blank is the shipped default and is NOT a disabled feature: with nothing
    # set, `decoy._stand_in` takes the place of the earliest forced decoy already
    # in the table, so the set establishes itself on the first filing and stays
    # put across restarts. Setting these pins it explicitly instead -- to a site
    # somebody has chosen, rather than to whichever one happened to be first.
    #
    # A dealer WITHOUT a fix is worse than useless: the number picks the account
    # to search and the fix centres the circle, and one without the other draws a
    # circle round nothing. Both, or neither.
    decoy_home_dealer_id: Optional[str] = None
    decoy_home_latitude: Optional[float] = None
    decoy_home_longitude: Optional[float] = None
    # What to call the place on screen. Cosmetic, and blank is fine.
    decoy_home_location: Optional[str] = None

    # --- Brand rollup ---------------------------------------------------------
    # `GET /api/v1/brands/*`. The rollup collapses the corpus with one GROUP BY
    # on the distinct (month, brands cell, flags) combinations, which is a few
    # thousand groups for tens of thousands of images. This caps that read; when
    # it bites, the answer sets `truncated` rather than reporting a short total
    # as though it were complete.
    brand_rollup_max_groups: int = 20_000

    # --- Where the vectors are stored ---------------------------------------
    # `image_vectors` in `uzi_image_analysis`, and nowhere else. See
    # app/core/vector_store_pg.py.
    #
    # There was a second backend here -- Pinecone, with a `VECTOR_BACKEND` that
    # chose between them and a `DualVectorStore` that wrote both. It is gone.
    # The index the account held was created at 3072 dimensions against the
    # 1536 embedded here, so every write raised at construction, and the free
    # tier's 1 GiB of monthly reads was spent, so every read answered 429. A
    # backend that cannot be written or read is not a choice worth carrying a
    # switch for, and the table below had already been serving every search.

    # Which namespace a store instance addresses. There is one live namespace --
    # the image corpus, under the empty string -- and the column stays in the
    # primary key anyway, because the retired `scene` namespace still holds rows
    # under the same ids until `scripts/drop_scene_vectors.py` is run.
    vector_namespace: str = ""
    # Rows per batch when a search scans a namespace, and when stored vectors are
    # read by id. A scan's rows are scored in the database and come back as an
    # id, the metadata and a distance; a read of the vectors themselves is what
    # the batch bounds: 2,000 x 1,536 float32 is 12 MiB.
    vector_scan_batch: int = 2000
    # A filtered search (a visit's area, a user, a dealer) is answered in the
    # database: the filter runs in SQL and only the rows that pass are scored,
    # there. When at most this many pass, they are scored exactly. More than that,
    # the pgvector index is walked with the filter applied (pgvector 0.8's
    # iterative scan), and the exact path takes over if that comes back short.
    vector_filter_exact_max: int = 2000
    # How many index entries a filtered index walk may visit before it gives up
    # (pgvector's `hnsw.max_scan_tuples`, 20,000 by default).
    vector_filter_max_scan_tuples: int = 50000

    @model_validator(mode="after")
    def _vector_store_is_configured(self):
        """The vectors live in the record database, so it has to be there.

        `image_vectors` is a table in `uzi_image_analysis` and there is no local
        file behind it, so without this an install starts cleanly and fails on
        its first embed instead -- after the money is spent.
        """
        if not (self.record_db_host or "").strip():
            raise ValueError(
                "RECORD_DB_HOST is empty, but the vectors are stored in "
                "`image_vectors` in the record database. Set it."
            )
        return self

    def claude_models_in_use(self) -> list:
        """The `claude-*` model of every step that sends `generateContent`.

        Each step's blank model resolves the way that step's own client resolves
        it (the fall-backs below mirror `vision_client`, `intake_client`,
        `judgement`, `same_building`, `site_forecast`, `stage_prompt_writer`,
        `takeoff_client` and `tamper_check`), so this lists what would actually
        be called. A step on a Gemini model contributes nothing; the tamper check
        contributes only while `tamper_check_enabled` is on. One entry per step,
        so the same model can repeat.
        """
        vision = self.gemini_vision_model
        judge = self.judge_model or vision
        by_step = [
            vision,
            self.gemini_intake_model or vision,
            self.gemini_upright_model,
            judge,
            self.same_building_model or judge,
            self.forecast_model or judge,
            self.stage_prompt_model or judge,
            self.takeoff_model or vision,
        ]
        if self.tamper_check_enabled:
            by_step.append(self.gemini_tamper_model or vision)
        return [model for model in by_step if str(model).startswith("claude-")]

    @model_validator(mode="after")
    def _anthropic_key_for_claude_models(self):
        """A `claude-*` model with no Anthropic key stops the server from starting.

        The same contract as the Gemini key, and for the same reason: an install
        that comes up cleanly and fails on its first photograph has already taken
        the upload. No fallback to Gemini -- the operator named a Claude model, so
        a missing key is a missing credential, not a cue to quietly pick another
        provider and another bill.
        """
        if self.claude_models_in_use() and not (self.anthropic_api_key or "").strip():
            raise ValueError(
                "A model call is set to a Claude model (%s) but the Anthropic API "
                "key is blank. Set the config-manager key "
                "py-image-analysis.v1.anthropicApiKey (env ANTHROPIC_API_KEY)."
                % ", ".join(sorted(set(self.claude_models_in_use())))
            )
        return self

    @model_validator(mode="after")
    def _stage_db_fallback(self):
        """Fall back STAGE_DB_HOST / USER / PASSWORD to the record database's values.

        An install that already has RECORD_DB_HOST set and only wants a second
        database on the same server sets STAGE_DB_NAME alone — the host, user
        and password are the same. The fallback is here, not in `stage_db.py`,
        so the connection layer reads `stage_db_host` and does not know where
        it came from.

        The fallback is ONLY applied when the stage setting is blank and the
        record setting is not. Explicitly setting STAGE_DB_HOST to something
        different — a dedicated server for the stage database — works without
        touching this.
        """
        if not self.stage_db_host and self.record_db_host:
            self.stage_db_host = self.record_db_host
        if not self.stage_db_user and self.record_db_user:
            self.stage_db_user = self.record_db_user
        if not self.stage_db_password and self.record_db_password:
            self.stage_db_password = self.record_db_password
        if self.stage_db_port == 5432 and self.record_db_port != 5432:
            # The port was not explicitly set (still at the default) but the
            # record database uses a non-default port — likely a Docker
            # container on 5433. Follow it rather than connecting to the wrong
            # server.
            self.stage_db_port = self.record_db_port
        return self

    # --- Links ---------------------------------------------------------------
    # Set when the API is behind a proxy or public hostname; otherwise links
    # are derived from the incoming request.
    public_base_url: Optional[str] = None
    # One embedContent plus one generateContent on every boot, which adds up
    # across restarts and seeds a corpus nobody asked for. Ingest through
    # `POST /api/v1/main/ingest` instead.
    seed_sample_image: bool = False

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
    """Return cached settings instance.

    The config-manager fetch happens here, and nowhere else, because here is the
    only place that is guaranteed to run before a Settings exists. Putting it in
    the FastAPI factory was not enough: importing app.main imports the router,
    which reaches app/core/image_fields.py, which builds a prompt at import time
    and reads the record database on the way -- so Settings was already built,
    and lru_cached, before create_app() ran a single line.

    Since the cache means this body runs exactly once per process, the fetch is
    exactly once too, whoever triggers it first -- the API, a script in
    scripts/, or a test.
    """
    # Imported here rather than at module scope: config_manager depends on
    # nothing from this package, and keeping the import local documents that
    # this is a boot-time side effect, not a type this module exposes.
    from app.core.config_manager import load_into_environment

    load_into_environment()
    return Settings()
