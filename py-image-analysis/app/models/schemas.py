"""Pydantic models for request/response validation."""
from typing import List, Optional, Dict, Any

from pydantic import BaseModel, Field


# --- Cost accounting ---------------------------------------------------------


class UsageReport(BaseModel):
    """Tokens and dollars for one image, or for a whole batch.

    `estimated` is true whenever any part came from a count rather than a
    billed figure: `embedContent` reports no usage, so the embedding tokens
    are always counted here, never measured.
    """

    vision_input_tokens: int = 0
    vision_output_tokens: int = 0
    vision_thought_tokens: int = Field(
        default=0, description="Billed at the output rate; separated so it can be seen"
    )
    image_embed_tokens: int = 0
    tamper_input_tokens: int = Field(
        default=0, description="The tamper check's prompt and image, priced at its own rates"
    )
    tamper_output_tokens: int = Field(
        default=0, description="The tamper check's answer, thought tokens included"
    )
    claude_input_tokens: int = Field(
        default=0, description="Prompt and image tokens of the Claude calls, priced at Claude's rates"
    )
    claude_output_tokens: int = Field(
        default=0, description="The Claude calls' answers, thought tokens included"
    )
    total_tokens: int = 0
    cost_usd: float = 0.0
    estimated: bool = True


# --- API 1: ingestion -------------------------------------------------------


class SceneReport(BaseModel):
    """What the vision probe read off the image while it was being embedded.

    Never fatal: `status` is "error" when the probe failed, and the image is
    still embedded, stored and indexed.

    "skipped" means the probe was enabled and deliberately not run: the free
    local check in app/core/image_quality.py found nothing on the picture worth
    a paid call, and `message` says which measurement decided that.
    """

    status: str = Field(
        ...,
        description="success, reused, skipped, disabled or error. \"reused\" means the "
                    "answers were already on `image_scenes` from an earlier ingest of "
                    "these same bytes and were read back rather than bought again.",
    )
    people_count: Optional[int] = Field(default=None, description="People visible in the image")
    scene: Optional[str] = Field(default=None, description="Primary scene, e.g. Building Construction")
    construction_state: Optional[str] = Field(
        default=None, description="Stage of work, e.g. Excavation"
    )
    summary: Optional[str] = Field(default=None, description="One or two sentences on what is happening")
    equipment: List[str] = Field(default_factory=list, description="Major visible equipment")
    materials: List[str] = Field(default_factory=list, description="Major visible materials")
    activity_level: Optional[str] = Field(
        default=None, description="active_work, idle, no_workers or indeterminate"
    )
    ppe_observed: List[str] = Field(
        default_factory=list,
        description="Protective equipment being worn: helmet, hi_vis_vest, gloves, boots, mask. "
                    "Empty when nobody is wearing any.",
    )
    model: Optional[str] = Field(default=None, description="Vision model that answered")
    scene_text: Optional[str] = Field(
        default=None, description="The answers as one sentence, for reading and export"
    )
    recorded: bool = Field(
        default=False, description="Whether the answers were written to `image_scenes`"
    )
    fields: Dict[str, Any] = Field(
        default_factory=dict,
        description="The full image-fields questionnaire: subject, materials, signage, "
                    "brands, people, capture conditions and tamper signals. See "
                    "docs/image_fields.md. The nine fields above are aliases into this.",
    )
    message: Optional[str] = None


class IntakeReason(BaseModel):
    """One rule a photograph tripped, and what to tell whoever took it.

    Both halves come from `app/core/intake_model.REUPLOAD_RULES`. `rule` is the
    stable name to branch on; `message` is wording meant for a person and may be
    reworded without warning, so nothing should match on it.
    """

    rule: str = Field(description="Stable rule name: unreadable, blurred, not_construction, "
                                  "selfie, building_incomplete")
    message: str = Field(description="One sentence for the field officer who has to reshoot")


class IntakeSummary(BaseModel):
    """Why the intake gate would not let a photograph into the corpus.

    Carried on an ingest result, not on the vector: a refused photograph has no
    vector. Only an ACCEPTED image gets `intake_*` keys in its metadata.
    """

    verdict: Optional[str] = None
    stage: str = "model"
    reasons: List[IntakeReason] = Field(default_factory=list)
    primary_reason: Optional[str] = None
    note: Optional[str] = Field(
        default=None, description="The model's own sentence about what is wrong with the picture"
    )
    confidence: Optional[float] = None


class TamperSummary(BaseModel):
    """What the tamper check said about one photograph.

    Four questions asked of a photograph the front door let through -- see
    `app/core/tamper_check.py`. A finding only ever raises a head office review:
    `flagged` false means nothing reached the bar, never that the photograph was
    shown to be genuine.
    """

    flagged: bool = Field(
        default=False,
        description="Whether any check reached the bar that raises a head office review",
    )
    flags: List[str] = Field(
        default_factory=list,
        description="The checks that reached the bar: `recaptured`, `screenshot`, "
                    "`stamp_edited`, `ai_made`",
    )
    labels: List[str] = Field(default_factory=list, description="The same checks, in words")
    levels: Dict[str, str] = Field(
        default_factory=dict,
        description="Every check's own answer -- `no`, `possible` or `clear` -- whether or "
                    "not it reached the bar",
    )
    evidence: str = Field(default="", description="The model's sentence naming what it saw")
    answered: bool = Field(
        default=True,
        description="False when the check could not be made, which is not the same as four `no`s",
    )
    checked_at: Optional[str] = None
    model: str = ""


class EmbedResult(BaseModel):
    image_id: str
    status: str = Field(
        ...,
        description="success, error, refused or queued -- FOUR outcomes, and the last two are "
                    "neither a success nor a failure. `refused` is the intake gate declining to "
                    "let the photograph into the corpus: nothing went wrong, so it is "
                    "deliberately not an error. `queued` is the front door having accepted the "
                    "photograph and the embed plus the fifty-eight-field probe having been left "
                    "for the background worker, so the answer could come back in one small model "
                    "call instead of three -- see INGEST_DEFER. There is no vector and no scene "
                    "yet, and there will be within the minute. A caller counting successes "
                    "against errors has to count BOTH of these separately: folding `queued` into "
                    "the failures is how a working two-phase ingest renders as a 100%-failure "
                    "screen, and folding it into the successes is how a caller comes to believe "
                    "a vector exists that it could search against.",
    )
    message: Optional[str] = None
    rate_limited: bool = Field(
        default=False,
        description="Set only on an `error`: Gemini answered 429, so asking again later "
                    "should work. A queue waits instead of counting a failed attempt.",
    )
    intake: Optional[IntakeSummary] = Field(
        default=None,
        description="Set only when `status` is refused. The rules tripped and the sentence for "
                    "whoever has to take the photograph again.",
    )
    reused: bool = Field(
        default=False,
        description="Whether nothing was bought for this image because the corpus already "
                    "held it. `image_id` is the content hash, so the same photograph "
                    "arriving under a second link resolves to the same id and is answered "
                    "from what is already stored. `usage` is zero on a reused result.",
    )
    embedded: bool = Field(
        default=True,
        description="Whether an `embedContent` call was actually made. False when the "
                    "vector was already held and only the missing scene was filled in.",
    )
    queued: bool = Field(
        default=False,
        description="Whether this photograph was put in `image_ingest_queue` rather than "
                    "ingested inside the request. True exactly when `status` is `queued`, and "
                    "carried as its own flag because a caller that only wants to know whether "
                    "there is a vector yet should not have to match on a string. The intake "
                    "check has been paid for and recorded either way; what is outstanding is "
                    "the embed and the probe.",
    )
    queue_state: Optional[str] = Field(
        default=None,
        description="waiting, running, done or error -- the queue row's own state, when it is "
                    "known. **Null is not `waiting`**: null means nothing was looked up, which "
                    "is the answer on every result that never went near the queue, and reading "
                    "it as `waiting` would show a photograph ingested in line a minute ago as "
                    "still pending for ever.",
    )
    dimensions: Optional[int] = None
    source_url: Optional[str] = Field(
        default=None, description="The URL this image was downloaded from"
    )
    url: Optional[str] = Field(
        default=None,
        description="Where the image can be fetched -- the URL it was ingested from. This "
                    "service keeps no copy of the bytes, so there is no other answer.",
    )
    scene: Optional[SceneReport] = None
    tamper: Optional[TamperSummary] = Field(
        default=None,
        description="What the tamper check said, when it ran: only on a photograph the "
                    "front door let through, and only with TAMPER_CHECK_ENABLED on",
    )
    usage: Optional[UsageReport] = Field(default=None, description="Tokens and cost for this image")


class EmbedResponse(BaseModel):
    results: List[EmbedResult]
    total_processed: int
    total_failed: int
    usage: Optional[UsageReport] = Field(default=None, description="Tokens and cost for the batch")


# --- API 2: matching --------------------------------------------------------


class UploadedImageRef(BaseModel):
    """The image that was just submitted to /match."""

    image_id: str = Field(
        ...,
        description="Content hash of the upload. The id it would be filed under -- and is, "
                    "when `indexed`. The bytes themselves are not kept either way.",
    )
    indexed: bool = Field(..., description="Whether it was added to the searchable index")


class SceneComparison(BaseModel):
    """How the uploaded image's scene answers line up with a match's.

    `agreement` is literal -- how many of the structured questionnaire fields the
    two images answer the same way -- and it is reported beside the image score
    rather than folded into it. There was a second, semantic reading here
    (`scene_score`, a cosine between the two descriptions); it went with the
    scene vectors it needed.
    """

    image_score: float = Field(..., description="Image-vector similarity (0-1)")
    agreement: Optional[float] = Field(
        default=None, description="Fraction of the structured fields that agree (0-1)"
    )
    combined_score: float = Field(..., description="Image and scene evidence blended; the ranking key")
    matched_fields: List[str] = Field(default_factory=list)
    differing_fields: List[str] = Field(default_factory=list)


class IngestRecord(BaseModel):
    """What was recorded when this image was ingested.

    Read straight off the vector's own metadata, which ingestion writes as a
    complete record rather than a pointer to one. So a match answers "where did
    this image come from, when, and what did indexing it cost" without a second
    lookup, and without a local file having to exist.
    """

    ingested_at: Optional[str] = Field(
        default=None, description="UTC, as 'YYYY-MM-DD HH:MM:SS' -- a SQL TIMESTAMP literal"
    )
    source_url: Optional[str] = Field(
        default=None, description="The link the image was downloaded from"
    )
    mime_type: Optional[str] = None
    content_sha256: Optional[str] = Field(
        default=None, description="Hash of the bytes; identifies the picture independent of its URL"
    )
    size_bytes: int = 0
    dimensions: int = Field(default=0, description="Length of the stored image vector")
    scene_status: Optional[str] = Field(
        default=None, description="Outcome of the vision probe at ingest time"
    )
    vision_model: Optional[str] = None
    usage: Optional[UsageReport] = Field(
        default=None, description="Tokens and dollars this image cost to ingest"
    )


class VisitRef(BaseModel):
    """The visit a photograph was taken for, read out of `dealerhistory`.

    A similarity score is not a finding on its own. Two selfies scoring 0.97 are
    either one visit logged twice or one photograph reused for two visits, and
    only the visit tells you which: same dealer on the same afternoon is a filing
    error, forty kilometres and three weeks apart is the thing this service
    exists to catch.

    Joined on the S3 link at match time rather than copied onto the vector at
    ingest, so it works on the corpus as it already stands and reports what the
    visit table says *now*. Every field is optional because every one of them is
    optional at the source -- a visit logged with no GPS fix is a real visit.
    """

    source_url: Optional[str] = Field(default=None, description="The link this row was found by")
    visit_date: Optional[str] = Field(default=None, description="`date` -- the day of the visit")
    entry_timestamp: Optional[str] = Field(
        default=None, description="`entry_timestamp` -- when the visit was logged"
    )
    latitude: Optional[float] = Field(
        default=None,
        description="Parsed from the varchar column. Null when the row holds no usable "
                    "fix -- blank, unparseable, or exactly 0,0, which is what a handset "
                    "with no signal writes and is a point in the Gulf of Guinea.",
    )
    longitude: Optional[float] = None
    dealer_id: Optional[str] = None
    post_user: Optional[str] = Field(default=None, description="The field user who logged it")
    location: Optional[str] = Field(default=None, description="`location`, as typed by the app")


class MatchedImageRef(BaseModel):
    """An image from the database that resembles the uploaded one."""

    image_id: str
    url: Optional[str] = Field(default=None, description="Link to the matched image in the database")
    score: float = Field(..., description="Similarity score (0-1); higher is more similar")
    metadata: Optional[Dict[str, Any]] = None
    ingest: Optional[IngestRecord] = Field(
        default=None,
        description="The ingest that put this image in the database: its source URL, "
                    "when it was indexed, and what that cost",
    )
    scene: Optional[SceneReport] = Field(
        default=None, description="What the vision model recorded about this stored image"
    )
    comparison: Optional[SceneComparison] = Field(
        default=None, description="Scene-level comparison against the upload"
    )
    visit: Optional[VisitRef] = Field(
        default=None,
        description="The visit this candidate's photograph was taken for. Null when its "
                    "link has no row in `dealerhistory` -- an image ingested from somewhere "
                    "else, or a link since edited.",
    )
    distance_m: Optional[float] = Field(
        default=None,
        description="Great-circle metres between this candidate's visit and the query's. "
                    "Null unless BOTH rows carry a usable fix -- an unknown distance is not "
                    "a short one, and a 0 here would read as 'same spot'.",
    )
    days_apart: Optional[int] = Field(
        default=None,
        description="Whole days between the two visit dates, always positive. Null when "
                    "either date is missing. Read beside `distance_m`: same place on the "
                    "same day is one visit logged twice, and the same photograph weeks and "
                    "kilometres apart is a reused selfie.",
    )
    same_url: bool = Field(
        default=False,
        description="This candidate came from the very link being checked -- it is already "
                    "in the corpus, and what the search found is the image itself, not a "
                    "duplicate of it. Set only when the score is 0.99 or better AND the "
                    "source URLs are equal: identity is the claim, so the similarity has to "
                    "support it. Decided on the URL and never on the image id, because an "
                    "image is filed under a hash of its own bytes -- so a *different* link "
                    "carrying the same photograph has the same id and is a real duplicate.",
    )


class MatchResponse(BaseModel):
    uploaded_image: UploadedImageRef
    match: Optional[MatchedImageRef] = Field(default=None, description="Best match, or null if the database is empty")
    alternatives: List[MatchedImageRef] = Field(default_factory=list, description="Next-best matches")
    query_scene: Optional[SceneReport] = Field(
        default=None, description="What the vision model read off the uploaded image"
    )
    ranked_by: str = Field(
        default="image",
        description='"image" for image similarity alone, "combined" when scene evidence re-ranked the list',
    )
    usage: Optional[UsageReport] = Field(default=None, description="Tokens and cost for this call")


# --- Main API ----------------------------------------------------------------


class QueryImageRef(BaseModel):
    """The image a main-API match request was asked about.

    Nothing here is persisted: a match is a read against the corpus, so the
    query image is embedded, compared and dropped. `image_id` is the content
    hash, which is what the same picture *would* be filed under had it been
    ingested -- useful for correlating a check with a later ingest.
    """

    image_id: str = Field(..., description="Content hash of the submitted image; not stored")
    source: str = Field(..., description='"upload" or "url"')
    source_url: Optional[str] = Field(default=None, description="The URL it was downloaded from")


class MainMatchResponse(BaseModel):
    """Result of checking one image against the corpus.

    `primary_match` is deliberately null when nothing cleared the threshold.
    A best hit at 0.7 is not "the match", and showing it beside the query
    invites the reader to conclude the two are the same picture. The
    candidates are still returned in `alternatives`, so nothing is hidden --
    only the claim that one of them is *the* answer is withheld.
    """

    query: QueryImageRef
    primary_match_found: bool = Field(
        ...,
        description="Whether a DIFFERENT image cleared the threshold. Measured on the "
                    "best image-vector score in the list, not on whatever the scene "
                    "evidence left at rank 0, and with this link's own copy of itself "
                    "excluded -- an image finding itself is not a duplicate. See "
                    "`self_match`, which reports that separately.",
    )
    primary_match: Optional[MatchedImageRef] = Field(
        default=None, description="The match, when one cleared the threshold; otherwise null"
    )
    alternatives: List[MatchedImageRef] = Field(
        default_factory=list,
        description="Every other candidate, in ranked order. When no primary was found, "
                    "that is all of them.",
    )
    best_score: Optional[float] = Field(
        default=None,
        description="The highest image-vector score among the candidates, whether or not "
                    "it passed and including a self-hit. This is the closest thing in the "
                    "corpus; it is not necessarily `alternatives[0]`, whose position is "
                    "decided by the combined score once the scene evidence has re-ranked "
                    "the list.",
    )
    threshold: float = Field(..., description="The bar that had to be cleared")
    message: str = Field(..., description="Plain-language statement of the outcome")
    query_scene: Optional[SceneReport] = Field(
        default=None, description="What the vision model read off the submitted image"
    )
    query_visit: Optional[VisitRef] = Field(
        default=None,
        description="The visit the queried link was logged for, from `dealerhistory`. This "
                    "is what every candidate's `distance_m` and `days_apart` are measured "
                    "against, so when it is null those are null too.",
    )
    ranked_by: str = Field(
        default="image",
        description='"image" for image similarity alone, "combined" when scene evidence re-ranked the list',
    )
    total_candidates: int = 0
    match_id: Optional[str] = Field(
        default=None,
        description="Key of this check in the match log; every candidate above has a row "
                    "under it. Null when match logging is off.",
    )
    query_indexed: bool = Field(
        default=False,
        description="Whether `index_query` was asked for and succeeded, so the query is "
                    "now in the corpus under `query.image_id`",
    )
    self_match: bool = Field(
        default=False,
        description="One of the candidates is this same link, already in the corpus -- the "
                    "image found itself, which is not a duplicate. Checked at every rank "
                    "and independently of the threshold, so a link already in the corpus "
                    "is reported as such even on a check that found nothing else. Nothing "
                    "was dropped or re-ranked to establish it: the search ran as it always "
                    "does and the URLs were compared afterwards.",
    )
    from_record: bool = Field(
        default=False,
        description="This answer was read back from the match log, not recomputed: the "
                    "same link had been checked before, so nothing was downloaded, "
                    "embedded or billed. `checked_at` is when the answer was actually "
                    "produced, and `usage` is zero because this call spent nothing.",
    )
    checked_at: Optional[str] = Field(
        default=None,
        description="When the check that produced this answer ran. Null on a fresh "
                    "check, where the answer is from this moment.",
    )
    usage: Optional[UsageReport] = Field(default=None, description="Tokens and cost for this call")


# --- Search -----------------------------------------------------------------


class SearchResultItem(BaseModel):
    image_id: str
    score: float = Field(..., description="Similarity score (0-1)")
    metadata: Optional[Dict[str, Any]] = None
    url: Optional[str] = None
    scene: Optional[SceneReport] = Field(
        default=None, description="The image's recorded scene answers, joined by image_id"
    )


class SearchResponse(BaseModel):
    query_image_id: Optional[str] = None
    results: List[SearchResultItem]
    total_results: int


# --- Fraud detection ---------------------------------------------------------


class NeighbourRef(BaseModel):
    """A database image the check compared the submission against."""

    image_id: str
    url: Optional[str] = None
    score: float = Field(..., description="Cosine similarity (0-1); higher is more alike")
    distance_m: Optional[float] = Field(default=None, description="Metres between the two GPS fixes")
    post_user: Optional[str] = None
    dealer_id: Optional[str] = None
    entry_timestamp: Optional[str] = None


class FraudFinding(BaseModel):
    code: str = Field(..., description="Machine-readable finding code")
    stage: str = Field(..., description="Which of the four checks produced it")
    message: str
    score: float
    neighbours: List[NeighbourRef] = Field(default_factory=list)


class FraudCheckResponse(BaseModel):
    verdict: str = Field(..., description="clean, alert or duplicate")
    image_id: str
    url: Optional[str] = None
    indexed: bool = Field(..., description="Whether it was added to the searchable index")
    findings: List[FraudFinding] = Field(default_factory=list)
    stages_run: List[str] = Field(default_factory=list)
    stage_details: Dict[str, Any] = Field(default_factory=dict)
    scene: Optional[SceneReport] = Field(
        default=None, description="Vision probe result, when the image was indexed"
    )


# --- Management -------------------------------------------------------------


class ImageDetail(BaseModel):
    image_id: str
    url: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    scene: Optional[Dict[str, Any]] = Field(
        default=None, description="The image's row from the scene CSV, joined by image_id"
    )


class DeleteResponse(BaseModel):
    image_id: str
    deleted: bool


class ClearResponse(BaseModel):
    """Outcome of wiping the database."""

    deleted_embeddings: int
    deleted_scene_records: int = 0
    deleted_url_records: int = 0
    deleted_match_records: int = 0
    index: str


class StatsResponse(BaseModel):
    total_embeddings: int
    index: str
    dimension: int
    total_scene_records: int = Field(
        default=0, description="Rows in `image_scenes`; should track the image vectors"
    )
    total_tokens: int = Field(default=0, description="Tokens spent on everything ingested so far")
    total_cost_usd: float = Field(default=0.0, description="Dollars spent on everything ingested so far")
    avg_tokens_per_image: float = 0.0
    avg_cost_per_image_usd: float = 0.0


# --- The corpus, in aggregate -------------------------------------------------


class MixSlice(BaseModel):
    """One share of a whole -- a subject, or a line of the bill."""

    key: str = Field(..., description="The value counted, e.g. construction_site")
    label: str = Field(..., description="The same value, written for a person")
    count: int = Field(default=0, description="Images with this value; 0 for a cost line")
    value: float = Field(default=0.0, description="Tokens or dollars, for a cost line")
    share: float = Field(..., description="Fraction of the whole, 0-1")


class CorpusReport(BaseModel):
    """What the index holds, and what putting it there cost.

    Read from `image_scenes` rather than from the vectors: the questions this
    answers -- what are these pictures *of*, and where did the money go -- are
    questions about the readable side of the corpus, and the vectors cannot
    answer either without decoding all of them.
    """

    total_images: int = Field(default=0, description="Rows in `image_scenes`")
    total_embeddings: int = Field(default=0, description="Image vectors in the index")
    dimension: int = 0
    index: str = ""
    total_tokens: int = 0
    total_cost_usd: float = 0.0
    avg_tokens_per_image: float = 0.0
    avg_cost_per_image_usd: float = 0.0
    field_count: int = Field(default=0, description="Metafields read per image")
    subject_mix: List[MixSlice] = Field(
        default_factory=list, description="primary_subject, most common first"
    )
    cost_mix: List[MixSlice] = Field(
        default_factory=list, description="Where the money went, largest line first"
    )


# --- The visit database -------------------------------------------------------


class VisitLinksResponse(BaseModel):
    """How many selfie links match a window, and what ingesting them would cost.

    The count the Ingest screen shows before anything is spent. `limit` is the
    caller's own cap echoed back, and `selected` is the smaller of the two --
    the number the estimate is actually multiplied by.
    """

    total: int = Field(..., description="Links in the window, before the limit")
    selected: int = Field(..., description="How many would be ingested: min(total, limit)")
    limit: int = 0
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    post_user: Optional[str] = None
    scene: bool = Field(default=True, description="Whether the estimate includes the vision probe")
    expected_cost_usd: float = Field(
        default=0.0, description="`selected` images at the measured mean"
    )
    worst_case_cost_usd: float = Field(
        default=0.0, description="`selected` images with every answer truncating and retrying"
    )
    cost_per_image_usd: float = 0.0


class VisitCheckCandidate(BaseModel):
    """One image a check was compared against, whether or not it cleared the bar.

    The threshold decides the *flag*, never what comes back: a run that reports
    only its winners is a run whose "not found" rows cannot be reviewed, and the
    closest thing in the corpus at 0.87 is exactly what a reviewer wants to see
    before accepting a visit. So every candidate considered is returned, best
    first, and `is_primary` marks the one that cleared the bar -- if any did.
    """

    rank: int = Field(..., description="Position in the ranking, 0 is closest")
    image_id: str
    url: Optional[str] = Field(
        default=None, description="The link this candidate was ingested from"
    )
    score: float = Field(..., description="Image-vector similarity (0-1)")
    is_primary: bool = Field(
        default=False, description="This is the candidate that cleared the threshold"
    )
    in_corpus: bool = Field(
        default=True,
        description="False when this candidate is another link in the same run rather than "
                    "an indexed image -- it has no ingest record because it was never ingested",
    )
    ingested_at: Optional[str] = None
    agreement: Optional[float] = None
    combined_score: Optional[float] = None


class VisitCheckResult(BaseModel):
    """One link from the visit database, checked against the corpus and the run.

    The summary fields (`best_score`, `closest_*`) describe rank 0; `candidates`
    is the whole list that was considered, best first. Both are here because they
    answer different questions -- "was this already submitted" is a column in a
    table of 250 rows, and "what did you compare it against" is what a reviewer
    opens one row to see.

    `match_id` is the same check's key in the match log, where the same candidates
    are stored one per row: `GET /main/matches?match_id=` is the durable copy.
    """

    source_url: str
    status: str = Field(..., description='"checked", or "error" when the link would not download')
    query_image_id: str = Field(
        default="", description="Content hash of the checked image; it was not stored"
    )
    verdict: str = Field(default="", description='"match" or "no_match"; blank when the fetch failed')
    primary_match_found: bool = Field(
        default=False, description="This picture was already submitted, at or above the threshold"
    )
    matched_in: str = Field(
        default="",
        description='Where the match was found: "corpus" for an image already indexed, '
                    '"batch" for another link in this same run -- one photograph submitted '
                    "for two visits in the same window, which the corpus search cannot see "
                    "because a check indexes nothing -- or \"self\" when the link found its "
                    "OWN copy in the corpus, which is the image itself and not a duplicate "
                    "of anything. Blank when nothing matched.",
    )
    self_match: bool = Field(
        default=False,
        description="This link found its own already-indexed copy, at any rank. Not a "
                    "duplicate and not counted as flagged -- the threshold is applied to the "
                    "best score among candidates that are NOT this link's own copy, so a "
                    "self-hit no longer clears it. A link can be both: already in the corpus "
                    "AND a duplicate of some other visit, and those are reported separately.",
    )
    best_score: Optional[float] = Field(
        default=None,
        description="The highest image-vector score among the candidates, pass or fail and "
                    "including a self-hit. Not necessarily `candidates[0]`, whose position is "
                    "set by the combined score once the scene evidence has re-ranked them.",
    )
    threshold: float = Field(default=0.0, description="The bar this check was decided at")
    closest_image_id: str = Field(default="", description="The closest candidate in the corpus")
    closest_url: Optional[str] = Field(
        default=None, description="Where that candidate's bytes still live"
    )
    closest_ingested_at: Optional[str] = None
    agreement: Optional[float] = None
    combined_score: Optional[float] = None
    total_candidates: int = 0
    candidates: List[VisitCheckCandidate] = Field(
        default_factory=list,
        description="Every image this check was compared against, best first -- not only the "
                    "ones that cleared the threshold. Empty only when the corpus held nothing.",
    )
    ranked_by: str = ""
    indexed: bool = Field(
        default=False, description="This image was written into the corpus after being checked"
    )
    indexed_image_id: str = Field(
        default="", description="The id it was filed under -- a hash of its own bytes"
    )
    index_message: str = Field(
        default="",
        description="Why indexing failed, when it did. The check itself still stands: the "
                    "answer was given before the write was attempted.",
    )
    match_id: Optional[str] = Field(
        default=None, description="Key of this check in the match log; null when logging is off"
    )
    usage: Optional[UsageReport] = None
    message: str = ""


class VisitCheckResponse(BaseModel):
    """The outcome of checking a window of visit selfies against the corpus.

    The same window as `DbIngestResponse`, read the same way and priced by the
    same code -- but **nothing is indexed**. Every link is embedded, compared
    and dropped; what persists is the check itself, one row per candidate in the
    match log, which is what the Fraud results screen then reads.

    `match_ids` is the run's own handle on that log: it is what lets a screen
    show "the results of *this* run" rather than every check ever made.
    """

    dry_run: bool = False
    window: VisitLinksResponse
    urls: List[str] = Field(
        default_factory=list, description="The links read, newest first"
    )
    results: List[VisitCheckResult] = Field(default_factory=list)
    threshold: float = Field(default=0.0, description="The bar every check in this run was decided at")
    total_checked: int = 0
    total_flagged: int = Field(
        default=0,
        description="Checks whose closest candidate cleared the threshold, wherever it was "
                    "found: the sum of `total_in_corpus` and `total_batch_duplicates`",
    )
    total_in_corpus: int = Field(
        default=0, description="Flagged against an image the corpus already holds"
    )
    total_batch_duplicates: int = Field(
        default=0,
        description="Flagged against another link in this same run -- one photograph "
                    "submitted for two visits inside the window. Invisible to the corpus "
                    "search, because a check indexes nothing.",
    )
    total_self_matches: int = Field(
        default=0,
        description="Links that found their own already-indexed copy. A self-hit does not "
                    "clear the threshold, so these are not in `total_flagged` unless the same "
                    "link ALSO matched a different picture -- in which case it is counted "
                    "here and flagged there, because both are true. Usually means an earlier "
                    "run indexed the link while the URL log was off, so `skip_seen` had "
                    "nothing to skip on.",
    )
    batch_compared: bool = Field(
        default=True,
        description="Whether the run's images were compared against each other. False when "
                    "the run was larger than BATCH_COMPARE_MAX, in which case duplicates "
                    "inside the window were not looked for.",
    )
    indexed: bool = Field(
        default=True, description="Whether this run wrote its images into the corpus"
    )
    total_indexed: int = Field(
        default=0,
        description="Images written into the corpus after being checked. This is what makes "
                    "the check cumulative -- without it the corpus stays empty and every "
                    "later window comes back clean too.",
    )
    total_index_failed: int = Field(
        default=0,
        description="Checked, but could not be written. The check still stands: the answer "
                    "was given before the write was attempted.",
    )
    total_clear: int = Field(default=0, description="Checks that found nothing above it")
    total_failed: int = Field(default=0, description="Links that would not download")
    stopped_early: bool = Field(
        default=False, description="True when the cost ceiling ended the run before the list did"
    )
    skipped: int = Field(default=0, description="Links the ceiling would not admit")
    duplicates_ignored: int = Field(
        default=0,
        description="Links that were not checked because the same URL was already in the run "
                    "or already in the URL log. Nothing was fetched or embedded for them.",
    )
    match_ids: List[str] = Field(
        default_factory=list, description="Every check this run wrote to the match log"
    )
    usage: Optional[UsageReport] = None
    message: str = ""


class DbIngestResponse(BaseModel):
    """The outcome of a run driven from the visit database.

    `EmbedResponse` plus what the run *chose* to do: which window it read, how
    many links the ceiling admitted, and whether it stopped early. A dry run
    fills in everything except `results`, which stays empty because nothing was
    fetched.
    """

    dry_run: bool = False
    reset: bool = Field(default=False, description="Whether the index was emptied first")
    window: VisitLinksResponse
    urls: List[str] = Field(
        default_factory=list, description="The links read, newest first, before any were dropped"
    )
    results: List[EmbedResult] = Field(default_factory=list)
    total_processed: int = 0
    total_failed: int = 0
    stopped_early: bool = Field(
        default=False, description="True when the cost ceiling ended the run before the list did"
    )
    skipped: int = Field(default=0, description="Links the ceiling would not admit")
    usage: Optional[UsageReport] = None
    message: str = ""


# --- Scene records ------------------------------------------------------------


class SceneRecord(BaseModel):
    """One row of the scene CSV -- the readable side of a vector.

    Extra keys are allowed through so a column added to the CSV shows up in
    the API without a schema change.
    """

    model_config = {"extra": "allow"}

    image_id: str
    created_at: Optional[str] = None
    people_count: Optional[int] = None
    scene: Optional[str] = None
    construction_state: Optional[str] = None
    summary: Optional[str] = None
    equipment: List[str] = Field(default_factory=list)
    materials: List[str] = Field(default_factory=list)
    activity_level: Optional[str] = None
    ppe_observed: List[str] = Field(default_factory=list)
    scene_text: Optional[str] = None
    vision_model: Optional[str] = None
    total_tokens: Optional[int] = None
    cost_usd: Optional[float] = None
    url: Optional[str] = None


class SceneRecordsResponse(BaseModel):
    records: List[SceneRecord]
    total: int = Field(..., description="Rows held, before the limit/offset window")
    totals: Dict[str, Any] = Field(
        default_factory=dict, description="Token and cost totals across every row"
    )


class UrlRecord(BaseModel):
    """One row of `image_urls` -- a link that was submitted, and what it became.

    Extra keys are allowed through so a column added to the table shows up in
    the API without a schema change.
    """

    model_config = {"extra": "allow"}

    url_sha256: str = Field(..., description="Key of the row: SHA-256 of the URL")
    source_url: str
    image_id: str = Field(
        default="", description="Join key to the vectors and the scene CSV; blank if the fetch failed"
    )
    ingested_at: Optional[str] = Field(
        default=None, description="UTC, as 'YYYY-MM-DD HH:MM:SS' -- a SQL TIMESTAMP literal"
    )
    status: str = Field(default="", description="success or error")
    message: str = ""
    mime_type: str = ""
    content_sha256: str = ""
    size_bytes: int = 0
    vector_indexed: bool = False
    dimensions: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    metadata_json: str = ""
    url: Optional[str] = Field(
        default=None,
        description="Link to a local copy, if STORE_IMAGE_FILES kept one; the image itself "
                    "is at source_url",
    )


class UrlRecordsResponse(BaseModel):
    records: List[UrlRecord]
    total: int = Field(..., description="Rows held, before the limit/offset window")
    totals: Dict[str, Any] = Field(
        default_factory=dict, description="Counts, tokens and cost across every row"
    )
    table: Optional[str] = Field(
        default=None, description="The MySQL table these rows were read from"
    )


class MatchRecord(BaseModel):
    """One row of `image_matches` -- one candidate, in one check.

    The rows of a single check share `match_id` and differ by `candidate_rank`,
    0 first. Extra keys are allowed through so a column added to the table shows
    up in the API without a schema change.
    """

    model_config = {"extra": "allow"}

    match_row_id: str = Field(..., description="Key of the row: hash of match_id and rank")
    match_id: str = Field(default="", description="Groups every candidate of one check")
    checked_at: Optional[str] = Field(
        default=None, description="UTC, as 'YYYY-MM-DD HH:MM:SS' -- a SQL TIMESTAMP literal"
    )
    query_image_id: str = Field(
        default="", description="Content hash of the submitted image; it was not stored"
    )
    query_url: str = ""
    query_scene: str = ""
    query_construction_state: str = ""
    candidate_rank: int = Field(default=0, description="Position in the ranking, 0 first")
    is_primary: bool = Field(
        default=False, description="This candidate was reported as the match"
    )
    candidate_image_id: str = Field(
        default="", description="Join key to the vectors, the scene CSV and the URL log"
    )
    candidate_url: str = ""
    same_url: bool = Field(
        default=False,
        description="This candidate is the very link that was checked -- the image found "
                    "itself in the corpus, which is not a duplicate of anything. Derived "
                    "when the row is read, not stored, so rows logged before this existed "
                    "answer it too; the log itself is an audit record and is not rewritten. "
                    "True only at a score of 0.99 or better, and decided on the URL rather "
                    "than the image id, because ids are content hashes: a *different* link "
                    "holding the same photograph shares the id and is a real duplicate.",
    )
    candidate_scene: str = ""
    candidate_construction_state: str = ""
    candidate_ingested_at: str = ""
    image_score: float = 0.0
    agreement: float = 0.0
    combined_score: float = 0.0
    threshold: float = 0.0
    primary_match_found: bool = False
    verdict: str = Field(default="", description="match or no_match")
    ranked_by: str = ""
    matched_fields: List[str] = Field(default_factory=list)
    differing_fields: List[str] = Field(default_factory=list)
    total_candidates: int = 0
    total_tokens: int = Field(default=0, description="For the whole check, not this row")
    cost_usd: float = Field(default=0.0, description="For the whole check, not this row")
    message: str = ""
    metadata_json: str = ""


class MatchRecordsResponse(BaseModel):
    records: List[MatchRecord]
    total: int = Field(..., description="Rows held, before the limit/offset window")
    totals: Dict[str, Any] = Field(
        default_factory=dict,
        description="Checks run, how many found their image, and what the checking cost",
    )
    table: Optional[str] = Field(
        default=None, description="The MySQL table these rows were read from"
    )


# --- The area search ---------------------------------------------------------


class AreaMatch(BaseModel):
    """One selfie inside the circle, with how far out and how alike it is."""

    source_url: Optional[str] = Field(
        default=None, description="The S3 link the photograph lives at -- this service keeps no copy"
    )
    image_id: Optional[str] = Field(
        default=None,
        description="What the corpus filed this photograph as. Null when the link has never "
                    "been ingested, in which case it carries no score and was not ranked.",
    )
    indexed: bool = Field(
        default=False, description="Whether a stored vector was found for this link"
    )
    score: Optional[float] = Field(
        default=None,
        description="Cosine similarity against the dealer's reference photograph, on the same "
                    "0-1 scale every other score in this API uses. Computed from the stored "
                    "vectors -- nothing was embedded to produce it.",
    )
    distance_m: Optional[float] = Field(
        default=None, description="Exact great-circle metres from the centre of the search"
    )
    is_reference: bool = Field(
        default=False,
        description="This row is the reference photograph itself, found inside its own circle. "
                    "Reported rather than dropped, so a score of 1.0000 at 0 m is explained.",
    )
    same_image: bool = Field(
        default=False,
        description="A DIFFERENT link carrying the same bytes as the reference. `image_id` is a "
                    "hash of the image, so this is identity of the photograph, not resemblance "
                    "to it -- the same selfie filed for two visits.",
    )
    visit: Optional[VisitRef] = Field(
        default=None, description="The visit row this link was logged on"
    )
    fields: Dict[str, Any] = Field(
        default_factory=dict,
        description="What the vision probe read off this photograph when it was ingested: the "
                    "full 55-field questionnaire -- subject, construction state, materials, "
                    "signage, brands, people and PPE, capture conditions and tamper signals. "
                    "See docs/image_fields.md. Read from `image_scenes` in one local query over "
                    "the ranked rows, so it costs no model call and nothing is re-derived. "
                    "Empty for a photograph ingested before the probe existed, or one whose "
                    "probe failed -- which is a fact about that row, not an error.",
    )


class DealerTypeOption(BaseModel):
    """One row of `account_type_tbl`: what a dealer is, and how many are it.

    Dealer, Sub Dealer, Mason/Contractor, IHB Owner, Petty Contractor, Engineer,
    Distributor. Not the account's *standing* -- Active, Dormant, Rejected --
    which is a different column and a different question.
    """

    account_type_id: int = Field(description="What to send back as `account_type_id`")
    account_title: str
    short_name: Optional[str] = None
    dealers: int = Field(
        default=0,
        description="Dealers of this type in the master, before any check that they have a "
                    "visit worth searching -- so it is larger, often much larger, than the "
                    "list `GET /area/dealers` returns for the same type",
    )


class DealerTypesResponse(BaseModel):
    """The dealer types the area search can be narrowed to, commonest first.

    Only types that some dealer actually is: `account_type_tbl` lists eighteen
    and six of them have no dealers at all, and offering a choice that can only
    return nothing is worse than not offering it.
    """

    types: List[DealerTypeOption] = Field(default_factory=list)
    timings_ms: Dict[str, float] = Field(default_factory=dict)
    message: str = ""


class DealerOption(BaseModel):
    """One dealer of a chosen type, offered as something to search around."""

    dealer_id: str = Field(description="The dealer number -- what `POST /area/search` takes")
    dealer_name: Optional[str] = None
    dealer_code: Optional[str] = None


class DealerOptionsResponse(BaseModel):
    """The dealers of one type that have a visit worth searching.

    Only dealers `dealerhistory` holds a selfie for, at or after `DB_MIN_DATE`,
    are listed: the master holds hundreds of thousands of dealers with no
    visits, and offering one of those means the search answers "no visit is
    logged against this dealer" for a choice the screen suggested.
    """

    account_type_id: int
    query: Optional[str] = Field(
        default=None, description="What the list was narrowed by, echoed back"
    )
    dealers: List[DealerOption] = Field(default_factory=list)
    truncated: bool = Field(
        default=False,
        description="`limit` was reached, so there are more. Type into `q` to narrow it.",
    )
    timings_ms: Dict[str, float] = Field(default_factory=dict)
    message: str = ""


class AreaReferenceOption(BaseModel):
    """One of a dealer's own photographs, offered as the thing to compare against."""

    source_url: Optional[str] = Field(
        default=None, description="The S3 link -- what to send back as `reference_url`"
    )
    image_id: Optional[str] = Field(
        default=None, description="What the corpus filed it as, or null if it never has"
    )
    indexed: bool = Field(
        default=False,
        description="A vector for it is in the local mirror, so comparing against it costs "
                    "nothing. False does not mean unusable: the search will ingest it first "
                    "and quote that before it spends.",
    )
    is_default: bool = Field(
        default=False,
        description="The one the search uses when `reference_url` is omitted -- the newest of "
                    "this dealer's photographs that the corpus already holds",
    )
    visit: Optional[VisitRef] = Field(
        default=None, description="The visit row this photograph was logged on"
    )


class AreaReferencesResponse(BaseModel):
    """What a dealer's area can be compared against.

    The area search scores every selfie in the circle against **one** of this
    dealer's own photographs. This is the list to choose it from, so the choice
    can be made by looking at the pictures rather than by typing an S3 link from
    memory.

    Nothing here embeds, downloads or ranks: one unindexed scan of
    `dealerhistory` for the dealer's rows, then two local queries for what the
    corpus holds of them.
    """

    dealer_id: str
    options: List[AreaReferenceOption] = Field(default_factory=list)
    dealer_visits: int = Field(
        default=0, description="Distinct photographs filed under this dealer, after deduplication"
    )
    indexed: int = Field(
        default=0, description="Of those, how many carry a stored vector and so are free to use"
    )
    truncated: bool = Field(
        default=False,
        description="More visits exist than `limit` returned. The list is the most recent ones.",
    )
    timings_ms: Dict[str, float] = Field(default_factory=dict)
    message: str = ""


class AreaSearchResponse(BaseModel):
    """What one dealer-area search found.

    The counts are the honest part of it: `in_box` is what the bounding box
    selected, `in_radius` what survived the exact distance, `scored` how many of
    those the corpus actually holds and `not_indexed` how many it does not. A
    screen that showed only the matches would read as "these are the images near
    this dealer" when what it means is "these are the ones already ingested".
    """

    dealer_id: str
    radius_m: float
    top_k: int
    latitude: Optional[float] = Field(default=None, description="Centre of the search")
    longitude: Optional[float] = None
    centre_source: str = Field(
        default="median",
        description='"median" -- the middle of this dealer\'s own visit fixes -- or "manual" '
                    "when a latitude and longitude were typed in",
    )
    reference_url: Optional[str] = Field(
        default=None, description="The dealer photograph every candidate was scored against"
    )
    reference_image_id: Optional[str] = None
    sort_by: str = Field(
        default="score",
        description='What ordered `matches`: "score" -- similarity to the reference, nearest '
                    'first within a tie -- or "distance", nearest the centre first, or '
                    '"recent", newest visit first. Echoed because `top_k` is applied after the '
                    "ordering, so it says which rows the answer is a top K *of*.",
    )
    matches: List[AreaMatch] = Field(default_factory=list)
    dealer_visits: int = Field(default=0, description="Visits logged against this dealer")
    dealer_fixes: int = Field(default=0, description="How many of them carry a usable GPS fix")
    in_box: int = Field(default=0, description="Rows the bounding box selected")
    in_radius: int = Field(default=0, description="Of those, how many are truly inside the circle")
    scored: int = Field(default=0, description="Of those, how many the corpus holds a vector for")
    not_indexed: int = Field(
        default=0, description="In the circle but not in the corpus; not ranked, not embedded"
    )
    planned: bool = Field(
        default=False,
        description="True when this is a quotation rather than an answer: the search stopped "
                    "after counting the circle and spent nothing. `matches` is still the ranking "
                    "over whatever the corpus already held, so a plan is a usable partial result "
                    "and not an empty one.",
    )
    need_embed: int = Field(
        default=0,
        description="How many links in the circle have no stored vector, and so would have to be "
                    "embedded before they could be ranked. This is the number being approved "
                    "when `embed_missing` is sent.",
    )
    estimated_cost_usd: float = Field(
        default=0.0,
        description="What ingesting those would cost: about $0.002828 an image, the full-ingest "
                    "rate, because `embed_missing` runs the vision probe and writes a scene "
                    "record rather than leaving a vector with nothing behind it. An estimate at "
                    "the expected rate, not the ceiling -- `max_cost` reserves each image's "
                    "worst case, which is several times this. Priced from SCENE_ANALYSIS_ENABLED, "
                    "so an install running without the probe is quoted the $0.0001161 it will "
                    "actually pay.",
    )
    embedded: int = Field(
        default=0, description="How many were actually embedded and stored by this request"
    )
    embed_reused: int = Field(
        default=0,
        description="How many turned out, once downloaded, to be a photograph the corpus "
                    "already holds under a different link -- so the vector and the scene "
                    "were read back and nothing was bought. The link is still recorded, so "
                    "the duplicate itself is now on file.",
    )
    embed_failed: int = Field(
        default=0, description="How many could not be downloaded or embedded, and were skipped"
    )
    embed_skipped: int = Field(
        default=0,
        description="How many the `max_cost` ceiling refused to start. A run stopped here has "
                    "embedded a prefix of the circle, which is a thing you can resume from by "
                    "sending the same search again.",
    )
    concurrency: int = Field(
        default=1,
        description="How many images the ingest step ran at the same time. What actually ran, "
                    "not what was asked for: it is capped by the length of the list, so eight "
                    "lanes over three links is three.",
    )
    spent_usd: float = Field(
        default=0.0, description="What this request actually spent. Zero unless `embed_missing`."
    )
    timings_ms: Dict[str, float] = Field(
        default_factory=dict,
        description="Milliseconds per step: dealer_scan, reference, box_scan, vectors, rank, and "
                    "`embed` when anything was derived. The two scans are unindexed reads of "
                    "dealerhistory and dominate everything else by three orders of magnitude -- "
                    "except `embed`, which dominates them by another two.",
    )
    sort: Dict[str, Any] = Field(
        default_factory=dict,
        description="The ranking step, measured: `radix_ms` is what the LSD radix sort actually "
                    "cost, `heapq_ms` what selecting the same top K with a heap would have, and "
                    "`agrees_with_heapq` that the two produced the same order. `sort_by` is the "
                    "ordering that was applied and `tiebreak` what separated two rows it tied -- "
                    "every ordering states one, because a circle is full of visits filed on the "
                    "same day at the same metre.",
    )
    message: str = ""


# --- Construction progress ----------------------------------------------------


class StageMasterRow(BaseModel):
    """One rung of the construction-stage ladder.

    `completion_pct` is null until `STAGE_COMPLETION_PCT` is configured, and
    that is the shipped state. See app/core/stage_model.py for why no default
    was invented to fill it.
    """

    stage: str
    label: str
    index: int
    completion_pct: Optional[float] = None
    stage_id: Optional[int] = None
    role: Optional[str] = None


class StageMasterResponse(BaseModel):
    """The configurable stage list, and whether the completion model is set.

    The answer to "what stages can this service report", asked before anything
    is read -- and the place a caller finds out that `completion_pct` will come
    back null, rather than discovering it a hundred sites later.
    """

    stages: List[StageMasterRow] = Field(default_factory=list)
    stage_count: int = 0
    off_ladder: List[str] = Field(
        default_factory=list,
        description="Answers the questionnaire can give TODAY that carry no position: "
                    "`renovation` is work on a building that already stands, `indeterminate` "
                    "is the model saying it cannot tell. Neither is reported as a percentage. "
                    "A caller building a filter should offer these and nothing else -- see "
                    "`legacy_stages` for values that appear on stored rows but can no longer "
                    "be answered.",
    )
    legacy_stages: List[str] = Field(
        default_factory=list,
        description="Values that appear on rows already in the corpus but that the model can "
                    "no longer give, because the question they answered was renamed or "
                    "retired. `roof_slab` is one: it asked whether a slab was THE ROOF, which "
                    "is positional rather than visual -- a slab over the second floor of a "
                    "planned G+3 and a slab that is the roof are the same photograph -- so the "
                    "questionnaire now records `slab_cast` and the roof is derived from the "
                    "CRM's floor count instead. Rows carrying a legacy value report no rung "
                    "and are NOT aliased forward, because a rename cannot recover a "
                    "distinction the old value never held. Offer these when filtering "
                    "HISTORY; never as a live choice.",
    )
    renamed: Dict[str, str] = Field(
        default_factory=dict,
        description="Old name -> current name, for every live stage renamed since stages became "
                    "editable. A finding stored under the old word is the same stage, and a "
                    "screen should show it under the current one rather than as retired. "
                    "Unlike `legacy_stages`, these ARE the same question under a new name.",
    )
    completion_configured: bool = False
    completion_basis: str = "unconfigured"
    problems: List[str] = Field(
        default_factory=list,
        description="Complaints about STAGE_COMPLETION_PCT: a stage that is not on the ladder, "
                    "a value that is not a number, or percentages that run backwards along it. "
                    "Reported rather than raised -- a bad setting should not take the route down.",
    )
    confidence_weights: Dict[str, float] = Field(
        default_factory=dict,
        description="What `subject_confidence` is worth in the vote, so the weighting behind "
                    "every reading is visible rather than implied",
    )
    slots: List[str] = Field(
        default_factory=list,
        description="The four stages, in order: substructure, structure, envelope, finishing. "
                    "The same four for every site, so two sites can be compared. What "
                    "physically occupies each one depends on the structural system -- see "
                    "`slot_works`.",
    )
    slot_rungs: Dict[str, Dict[str, str]] = Field(
        default_factory=dict,
        description="How the seven recorded rungs collapse into the four stages, per "
                    "structural system. The tables disagree on purpose, in exactly one place: "
                    "`slab_cast` is `structure` under an RCC frame, where the slab is cast "
                    "with the skeleton, and `envelope` under everything else, where it lands "
                    "on walls that already stand.",
    )
    structural_systems: List[str] = Field(
        default_factory=list,
        description="What carries the load. Not part of the scope -- it says nothing about how "
                    "big the building is -- but it selects which table above applies.",
    )
    slot_works: Dict[str, Dict[str, str]] = Field(
        default_factory=dict,
        description="What each stage physically is, per structural system, so a reading can be "
                    "checked against what a site visitor is looking at",
    )
    footprint_bands: List[str] = Field(default_factory=list)
    footprint_sqft: Dict[str, float] = Field(
        default_factory=dict,
        description="The area used for each footprint band when computing `gross_area_sqft`. "
                    "`over_4000_sqft` is the band FLOOR, not a midpoint -- the band is "
                    "open-ended and a midpoint would be an invented ceiling.",
    )
    size_classes: List[str] = Field(default_factory=list)
    size_thresholds_sqft: List[float] = Field(
        default_factory=list,
        description="Gross area at or above which a project is medium, then large. Scope is a "
                    "size and this is where the two lines it is drawn at are stated.",
    )
    quality_weights: Dict[str, float] = Field(default_factory=dict)
    drop_reasons: List[str] = Field(
        default_factory=list,
        description="Every reason a photograph is read but not counted. Each appears on every "
                    "reading with its count, zeroes included.",
    )


class StageIndicators(BaseModel):
    """The corroborating answers behind a stage, counted over the images that voted.

    Observations, not inferences. There is deliberately no rule saying formwork
    implies a slab: the questionnaire's standing instruction is to report only
    what is visible, and what 6-of-9 images showing formwork means is the
    reader's call.
    """

    images: int = 0
    formwork_images: int = 0
    scaffolding_images: int = 0
    storeys_max: Optional[int] = None
    work_activity: Dict[str, int] = Field(default_factory=dict)
    equipment: Dict[str, int] = Field(default_factory=dict)
    materials: Dict[str, int] = Field(default_factory=dict)


class StageReadingModel(BaseModel):
    """One site's consolidated stage, and the arithmetic that produced it."""

    stage: Optional[str] = None
    label: str = ""
    confidence: float = Field(
        default=0.0,
        description="The winning stage's share of all the weight cast: 1.0 when every "
                    "photograph agreed, ~0.34 when three stages split it evenly. A measure of "
                    "agreement between photographs, not a probability that the building is "
                    "at that stage.",
    )
    stage_index: Optional[int] = None
    stage_count: int = 0
    completion_pct: Optional[float] = None
    completion_basis: str = "unconfigured"
    images_read: int = 0
    images_counted: int = Field(
        default=0, description="How many of them actually voted; the rest are in `dropped`"
    )
    votes: Dict[str, float] = Field(
        default_factory=dict, description="Weight cast for each stage, winner included"
    )
    dropped: Dict[str, int] = Field(
        default_factory=dict,
        description="Why the others did not vote, every reason present with its count. "
                    "`selfie_rejected` is the CRM's own review of the photograph and outranks "
                    "anything the vision model said about it. `not_ingested` and "
                    "`no_scene_record` are deliberately separate: the first has never been "
                    "read, the second is already embedded and paid for and is missing only its "
                    "questionnaire, which is a different job to finish.",
    )
    indicators: StageIndicators = Field(default_factory=StageIndicators)
    recency_half_life_days: Optional[float] = None
    message: str = ""


class TimelinePointModel(BaseModel):
    """One day of a site's history."""

    day: str
    stage: Optional[str] = None
    label: str = ""
    confidence: float = 0.0
    images_counted: int = 0
    images_read: int = 0
    stage_index: Optional[int] = None
    reached: Optional[str] = Field(
        default=None,
        description="The furthest stage any day up to and including this one showed -- the "
                    "monotonic curve a progress chart plots, because a building does not "
                    "un-build itself",
    )
    reached_index: Optional[int] = None
    regressed: bool = Field(
        default=False,
        description="True when this day read earlier than what had already been reached. A "
                    "fact, not a delay: the usual causes are a photograph taken from a "
                    "different corner of the site, or one of something else filed against "
                    "the visit.",
    )
    completion_pct: Optional[float] = None


class ScopeModel(BaseModel):
    """How big the project is.

    The first of the two determinations, and it is a SIZE -- not a category of
    what kind of building it is. Two values read off the photographs, multiplied
    into a gross built area and bucketed. It is deliberately arithmetic: a
    category would have to be argued about and would not multiply, and what a
    duration needs is how much building there is.
    """

    footprint_band: str = Field(
        default="indeterminate",
        description="How much ground the building covers, as a band judged against things of "
                    "known size in the frame. A band, never a number.",
    )
    storeys_planned: Optional[int] = Field(
        default=None,
        description="How many storeys the finished building will evidently have, which can "
                    "exceed the storeys standing today -- column starter bars above the top "
                    "slab are evidence of another floor to come. Distinct from "
                    "`indicators.storeys_max`, which is what was countable.",
    )
    gross_area_sqft: Optional[float] = Field(
        default=None,
        description="Footprint band times storeys. Deliberately crude and reported beside the "
                    "class it produced, so a reader who disagrees can see which input to "
                    "argue with. `over_4000_sqft` uses the band FLOOR, making this a lower "
                    "bound for the largest band rather than an invented ceiling.",
    )
    size: str = Field(
        default="indeterminate",
        description="small, medium, large or indeterminate, bucketed from `gross_area_sqft`. "
                    "`indeterminate` travels all the way to the forecast rather than "
                    "defaulting to small, and the brief tells the model not to assume one.",
    )
    structural_system: str = Field(
        default="indeterminate",
        description="**Not part of the size**, and carried here only because it is read from "
                    "the same photographs. It decides how the STAGE is read: in a load-bearing "
                    "house the walls carry the roof and raising them is the structural work, "
                    "and in an RCC frame the same wall is infill and the slab is the "
                    "structural work.",
    )
    footprint_agreement: float = 0.0
    system_agreement: float = 0.0
    images_counted: int = 0
    images_read: int = 0
    known: bool = Field(
        default=False,
        description="False when no photograph could judge the footprint. The stage is still "
                    "read and the forecast is still asked -- with the size marked unknown, "
                    "which is more useful than silence.",
    )
    votes: Dict[str, Dict[str, float]] = Field(default_factory=dict)
    message: str = ""


class SlotReadingModel(BaseModel):
    """Which of the four stages the site has reached.

    The second determination. Four stages, the same four for every site, so two
    sites can be compared. Reported alongside `reading` rather than instead of
    it: `reading` is the seven-rung answer every existing caller means.
    """

    slot: Optional[str] = Field(
        default=None,
        description="substructure, structure, envelope or finishing. `works` says what that "
                    "physically means for this site's structural system.",
    )
    label: str = ""
    confidence: float = Field(
        default=0.0,
        description="Agreement between photographs, computed by mapping every rung to a stage "
                    "and THEN voting -- not by voting on rungs and mapping the winner. On nine "
                    "photographs of one RCC frame, five reading `structural_frame` and four "
                    "`slab_cast`, rung-first reports 0.56 and this reports 1.00, because under "
                    "that system both rungs are the structural work -- the slab is cast with "
                    "the frame -- and the nine photographs never disagreed.",
    )
    index: Optional[int] = Field(default=None, description="0-based position among the four")
    count: int = 4
    fraction: Optional[float] = Field(
        default=None,
        description="`(index + 1) / 4` -- the position of a stage in a list of stages. It is "
                    "NOT a percentage of work done: reaching the last stage is 1.0 here and a "
                    "building with no plaster on it in fact. The work-done question is "
                    "`completion_pct`, which ships unconfigured on purpose.",
    )
    works: str = Field(
        default="",
        description="What this stage physically is, for this structural system, so a field "
                    "officer can check the reading against what they are looking at",
    )
    next: Optional[str] = Field(
        default=None, description="The stage after this one; null at `finishing`"
    )
    remaining: List[str] = Field(
        default_factory=list,
        description="Every stage still to come. This is what the completion estimate covers.",
    )
    images_counted: int = 0
    votes: Dict[str, float] = Field(default_factory=dict)
    note: str = ""
    message: str = ""


class SlotPointModel(BaseModel):
    """One day of a site's history on the four-stage ladder."""

    day: str
    slot: Optional[str] = None
    label: str = ""
    index: Optional[int] = None
    reached: Optional[str] = None
    reached_index: Optional[int] = None
    images_counted: int = 0


class DurationRangeModel(BaseModel):
    """A duration as a range, never a point.

    The shape is the point. A caller that wants to print "about three weeks" has
    to reach into a range to do it, and one that renders the object gets the
    width of the estimate for free.
    """

    low: int
    high: int


class ForecastModel(BaseModel):
    """How long the project will take to finish, given its size and its stage.

    The question the size and the stage were determined in order to ask. The
    only output of this service somebody might plan against commercially, so it
    carries its own limits: `basis` states what it did not have access to,
    `evidence_used` names the inputs that actually moved it, and
    `not_assessable` is a reachable answer the prompt works to make attractive.

    Present only when `FORECAST_ENABLED` is on and the caller passed
    `forecast=true`. With it off, everything else in the response is unchanged --
    the size and the stage are arithmetic over stored answers and cost nothing.
    """

    site_id: str = ""
    available: bool = False
    reason_unavailable: str = Field(
        default="",
        description="Why no forecast was produced. A site with no stage is refused locally, "
                    "before the call, rather than spending one on a question whose only "
                    "possible answer is `not_assessable`. An unread SIZE is not a refusal -- "
                    "it widens the range instead.",
    )
    size: Optional[str] = Field(
        default=None,
        description="Echoed from the reading this estimate was made against, so a duration is "
                    "never read without the two facts behind it",
    )
    stage: Optional[str] = None
    stages_remaining: List[str] = Field(
        default_factory=list, description="What `days_to_completion` covers"
    )
    progress_status: Optional[str] = Field(
        default=None,
        description="on_track, slow, stalled or not_assessable -- judged against what the "
                    "CURRENT stage should take at this size, not against how much of the whole "
                    "building is left.",
    )
    forecast_confidence: Optional[str] = None
    limiting_factor: Optional[str] = Field(
        default=None,
        description="The single thing most responsible for the estimate. Asked as a closed "
                    "enum because `reason` is prose and prose cannot be counted: 'how many of "
                    "our stalled sites are stalled for want of activity rather than want of "
                    "evidence' is a question about a column. `size_unknown` is the one to "
                    "watch -- it means the footprint could not be read.",
    )
    days_to_completion: Optional[DurationRangeModel] = Field(
        default=None,
        description="**The headline answer.** Days from the LAST VISIT until every stage in "
                    "`stages_remaining` is done, not just the next one. Counted from the last "
                    "visit and not from today, because the model is never told today's date.",
    )
    days_to_next_stage: Optional[DurationRangeModel] = Field(
        default=None,
        description="The nearer, checkable half: days until the next stage only. A site is at "
                    "its next stage or it is not, months before anyone can say whether the "
                    "completion estimate held.",
    )
    expected_days_this_stage: Optional[int] = Field(
        default=None,
        description="How long the current stage typically takes at this size, ignoring what "
                    "this site has done. The yardstick `progress_status` was judged against, "
                    "asked for separately so it can be checked.",
    )
    expected_days_remaining_work: Optional[int] = Field(
        default=None,
        description="The same for all the remaining stages together -- the yardstick behind "
                    "`days_to_completion`",
    )
    observed_days_this_stage: Optional[int] = None
    pace_disagreement: Optional[str] = Field(
        default=None,
        description="Set when this site's own measured stage durations differ from the "
                    "forecast's yardstick by more than a factor of two. Not an error in either "
                    "number -- the same instrument the cosine bands provide against the judge: "
                    "a model that systematically disagrees with measured history is a finding "
                    "about the model, and it cannot become one unless both are on the record.",
    )
    evidence_used: List[str] = Field(
        default_factory=list,
        description="Which inputs the model says actually moved its answer. An empty list is "
                    "the honest answer when it is guessing, and it is expected beside "
                    "`not_assessable`.",
    )
    next_stage_works: Optional[str] = None
    completion_note: Optional[str] = Field(
        default=None,
        description="What the completion estimate assumes, and the single thing most likely "
                    "to break it",
    )
    reason: str = ""
    flagged: bool = Field(
        default=False,
        description="`slow` or `stalled` only. `not_assessable` is a finding about the "
                    "evidence, not the site, and putting it on a worklist of delayed sites "
                    "would fill that list with sites nobody has photographed properly.",
    )
    basis: str = ""
    model: str = ""
    temperature: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    elapsed_ms: float = 0.0


class SiteProgressModel(BaseModel):
    """One site: an account, a place, and everything photographed there.

    `site_id` is derived, not read. Nothing in the CRM database identifies a
    construction site -- `lead_id` is 0 on all but a handful of 3.17M rows,
    `project_priority_status` is null on 95% of them, and the account type named
    `Project` is disabled with no accounts of it -- so a site here is one
    `dealer_id` plus one cluster of visit coordinates, and the id says so:
    `<dealer_id>-1`, or `<dealer_id>-unlocated` for the visits whose handset had
    no fix.
    """

    site_id: str
    dealer_id: str
    index: int = Field(
        default=0,
        description="1 for the account's busiest cluster, counting up; 0 for the unlocated "
                    "bucket, which is not a place and is not one site",
    )
    latitude: Optional[float] = Field(
        default=None, description="The median of this cluster's visit fixes, not the mean"
    )
    longitude: Optional[float] = None
    radius_m: float = Field(
        default=0.0,
        description="The widest distance from the centre to any member. Single-linkage "
                    "clustering can chain neighbouring plots together, and this is how that "
                    "shows: a cluster reported 800 m wide has done it.",
    )
    visits: int = 0
    visits_with_photo: int = 0
    first_visit: Optional[str] = None
    last_visit: Optional[str] = None
    days_in_stage: Optional[int] = Field(
        default=None,
        description="Days between the first sighting of the current stage and the last visit. "
                    "Measured against the last visit rather than today, so it is how long the "
                    "site has been *observed* at this stage -- not how overdue it is, which "
                    "would need an expected duration nobody has supplied.",
    )
    declared_running_sites: Optional[int] = Field(
        default=None,
        description="`No Of Running Sites(N)` off the most recent visit's remarks -- how many "
                    "sites a field user recorded this account as having going. A declared "
                    "number to set beside the photographs, present on about a quarter of "
                    "visits. Null means the form did not ask; 0 means it was answered none.",
    )
    days_in_slot: Optional[int] = Field(
        default=None,
        description="The same measure as `days_in_stage`, on the four-stage ladder. Measured "
                    "to the last visit rather than today, so it is how long the site has been "
                    "observed at this stage.",
    )
    slot_days_observed: Dict[str, int] = Field(
        default_factory=dict,
        description="How long this site actually spent in each stage it was seen to LEAVE. "
                    "Lower bounds, measured between first sightings, so the real durations are "
                    "longer at both ends. Usually short or empty -- a site must be "
                    "photographed both entering and leaving a stage to have a measured "
                    "duration at all -- and it is the arithmetic the forecast is set against.",
    )
    reading: StageReadingModel = Field(default_factory=StageReadingModel)
    scope: Optional[ScopeModel] = Field(
        default=None,
        description="What is being built. Determined first; the stage below is resolved "
                    "against it.",
    )
    slot_reading: SlotReadingModel = Field(
        default_factory=SlotReadingModel,
        description="The four-stage reading, on this scope's own ladder",
    )
    forecast: Optional[ForecastModel] = Field(
        default=None,
        description="Present only when FORECAST_ENABLED is on and the caller asked for it",
    )
    timeline: List[TimelinePointModel] = Field(default_factory=list)
    slot_timeline: List[SlotPointModel] = Field(default_factory=list)


class DealerProfileModel(BaseModel):
    """What `dealer_master` says about the account, as context for its sites."""

    dealer_id: str
    dealer_name: Optional[str] = None
    dealer_code: Optional[str] = None
    account_type_id: Optional[int] = None
    account_title: Optional[str] = Field(
        default=None,
        description="IHB OWNER, Mason/Contractor, Dealer. It is what says whether a "
                    "construction timeline is the right question at all: an IHB owner is one "
                    "house, a mason works several sites at once, a dealer is a shop.",
    )
    dealer_type: Optional[str] = Field(
        default=None,
        description="The account's standing -- Active SSIL, Prospective, Inactive -- not its "
                    "kind. `account_title` is the kind.",
    )
    latitude: Optional[float] = Field(
        default=None,
        description="Where the account is registered, which is a different fact from where a "
                    "handset was standing on a visit. Present on 318,642 of 565,689 accounts.",
    )
    longitude: Optional[float] = None
    location: Optional[str] = None
    area: Optional[str] = None
    city: Optional[str] = None
    pin_no: Optional[str] = None
    state_id: Optional[int] = None
    region: Optional[int] = None
    other_brand: Optional[str] = Field(
        default=None, description="The brand a field user recorded this account as carrying"
    )
    steel_req: Optional[str] = None
    deleted: bool = False


class DealerProgressResponse(BaseModel):
    """One account's sites, each with a stage and a timeline.

    Nothing in this response cost anything: every vision answer behind it was
    paid for once at ingestion and is read back out of `image_scenes`. What the
    call costs is two indexed MySQL lookups and two local queries, so it can be
    re-run as often as anyone likes.
    """

    dealer_id: str
    profile: Optional[DealerProfileModel] = None
    sites: List[SiteProgressModel] = Field(default_factory=list)
    unlocated: Optional[SiteProgressModel] = Field(
        default=None,
        description="The visits whose handset recorded no usable fix, read together. Not a "
                    "site -- they cannot be said to be in the same place as each other "
                    "either -- and kept out of every located site's numbers.",
    )
    visits_read: int = 0
    images_read: int = Field(
        default=0, description="How many of the account's photographs the corpus holds answers for"
    )
    cluster_radius_m: float = 0.0
    truncated: bool = Field(
        default=False,
        description="True when the account had more located visits than SITE_CLUSTER_MAX_VISITS "
                    "and only the most recent were placed",
    )
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    timings_ms: Dict[str, float] = Field(
        default_factory=dict,
        description="Milliseconds per step: `visits` and `profile` are the two MySQL lookups, "
                    "`records` the two local queries",
    )
    message: str = ""


class StageSummaryRow(BaseModel):
    stage: str
    label: str
    index: int
    images: int = 0
    share: float = Field(
        default=0.0,
        description="Against the images that carry a ladder stage, not against every image. "
                    "The other denominator halves every share, because half this corpus is "
                    "shopfronts and offices with no construction in them at all.",
    )
    completion_pct: Optional[float] = None


class StageSummaryResponse(BaseModel):
    """The stage mix across the whole corpus, and month by month.

    **This counts images, not sites.** An account photographed forty times
    contributes forty rows. It is the right shape for "how much of what we
    photograph is at the frame stage" and the wrong shape for "how many sites
    are"; `counts` says which, and answering the second question means asking
    `GET /progress/dealer` per account, which is a MySQL lookup each.
    """

    images: int = 0
    construction_images: int = 0
    on_ladder_images: int = Field(
        default=0, description="Those whose stage has a position in the sequence of works"
    )
    indeterminate_images: int = 0
    renovation_images: int = 0
    counts: str = "images"
    stages: List[StageSummaryRow] = Field(default_factory=list)
    by_month: List[Dict[str, Any]] = Field(default_factory=list)
    completion_basis: str = "unconfigured"
    completion_configured: bool = False
    date_from: Optional[str] = None
    date_to: Optional[str] = None


# --- Brands -------------------------------------------------------------------


class BrandCatalogueRow(BaseModel):
    key: str
    display: str
    category: str = Field(
        default="",
        description="own, steel, cement, building, or incidental. `incidental` is a handset "
                    "watermark or an object in the frame -- motorola, REDMI, Skybags -- and is "
                    "never counted as a competitor.",
    )
    source: str = Field(
        default="",
        description="Where the catalogue got this entry: `corpus` read off an image already "
                    "held, `declared` written into dealer_master.other_brand by a field user, "
                    "`questionnaire` named in the competitor list in image_fields.py, or "
                    "`trade` added on general knowledge and never yet seen here. A row of "
                    "zeroes against a `trade` entry is not a market finding.",
    )
    phrases: List[str] = Field(default_factory=list)
    tokens: List[str] = Field(default_factory=list)


class BrandCatalogueResponse(BaseModel):
    brands: List[BrandCatalogueRow] = Field(default_factory=list)
    categories: List[str] = Field(default_factory=list)
    sources: Dict[str, int] = Field(
        default_factory=dict,
        description="How many entries came from each source -- the answer to how much of this "
                    "catalogue is evidence and how much is trade knowledge",
    )
    generic_words: List[str] = Field(
        default_factory=list,
        description="Words that carry no brand alone. `TMT` has been read by itself off a "
                    "board whose name was illegible; it is a process, not a company.",
    )


class BrandCountModel(BaseModel):
    key: str
    display: str
    category: str = ""
    source: str = ""
    images: int = 0
    share: float = 0.0


class BrandRollupResponse(BaseModel):
    """Every brand the corpus has read, over a window.

    The unmatched tail is reported as a first-class number rather than dropped:
    the honest headline for this data is "31% Shyam Steel, 5% we could not
    place", not a share-of-voice figure computed as though the tail were not
    there.
    """

    images: int = 0
    images_with_brand: int = 0
    images_with_text: int = Field(
        default=0, description="How many carried any writing at all, legible or not"
    )
    brands: List[BrandCountModel] = Field(default_factory=list)
    categories: Dict[str, int] = Field(
        default_factory=dict,
        description="Images per category. An image showing two steel brands counts once here "
                    "and twice in `brands`.",
    )
    unmatched_images: int = 0
    unmatched: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="The commonest transcriptions the catalogue could not place, with counts. "
                    "This is the work list for extending it.",
    )
    own_flag_images: int = Field(
        default=0,
        description="Images where `own_brand_visible` -- the questionnaire's dedicated "
                    "'is Shyam Steel anywhere in this picture' boolean -- is true",
    )
    competitor_flag_images: int = 0
    own_flag_without_name: int = Field(
        default=0,
        description="The flag says ours, the transcription never read it. A logo on a shutter "
                    "with no legible wordmark is exactly this case -- not an error.",
    )
    name_without_own_flag: int = Field(
        default=0, description="The transcription read ours, the flag says no. The same "
                               "disagreement the other way round."
    )
    by_month: List[Dict[str, Any]] = Field(default_factory=list)
    catalogue_sources: Dict[str, int] = Field(default_factory=dict)
    groups_read: int = Field(
        default=0,
        description="Distinct answers the GROUP BY returned. The catalogue runs once per "
                    "distinct answer, not once per image.",
    )
    truncated: bool = False
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    scene: Optional[str] = None
    message: str = ""


class DealerBrandsResponse(BaseModel):
    """What one account says it carries, beside what its photographs show.

    None of the three comparison lists is a finding on its own. A dealer whose
    board carries a competitor's hoarding is ordinary in this trade, and
    `other_brand` is one free-text field a field user filled in once. What the
    lists are is the accounts worth asking about.
    """

    dealer_id: str
    dealer_name: Optional[str] = None
    account_title: Optional[str] = None
    declared_text: Optional[str] = Field(
        default=None, description="`dealer_master.other_brand`, verbatim"
    )
    declared: List[Dict[str, Any]] = Field(default_factory=list)
    declared_unmatched: List[str] = Field(
        default_factory=list,
        description="Fragments of the declared text the catalogue could not place. `Durgapur` "
                    "appears 471 times and is either a brand this catalogue is missing or a "
                    "steel town; only a person can say which.",
    )
    observed: List[BrandCountModel] = Field(default_factory=list)
    images: int = 0
    images_with_brand: int = 0
    visits_read: int = 0
    agreed: List[str] = Field(default_factory=list)
    declared_not_seen: List[str] = Field(default_factory=list)
    seen_not_declared: List[str] = Field(default_factory=list)
    message: str = ""


# --- Side by side: the saved verdicts -----------------------------------------
#
# **This model is deliberately narrow, and the narrowness is the specification.**
# What it carries is the *result* of a comparison and the *processing* behind it,
# and nothing else. Three groups of fields are absent on purpose:
#
#   * every internal identifier -- `left_image_id`, `right_image_id`,
#     `left_url_sha256`, `right_url_sha256`. They are stored, because the log is
#     keyed and joined on them; they are not part of the answer to "are these two
#     the same photograph", and a screen that printed them would be showing the
#     machinery instead of the finding.
#   * every vision-questionnaire field. This one changed its reason when layer
#     three arrived and did not change its rule. The questionnaire is no longer
#     irrelevant to the verdict -- `app/core/judgement.Brief` puts all fifty-five
#     fields of every photograph involved in front of the model that decides, and
#     they are now the ONLY thing in front of it -- but what belongs on this
#     response is the *conclusion*, not the evidence that reached it. Those readings are already on screen, in the Side by side
#     table under the two pictures, where they are the subject rather than the
#     footnote; repeating them here would put fifty-five observations beside a
#     verdict as though each were a field of it.
#   * the vectors themselves, their width, and the namespace they live in.
#
# `tests/test_comparison_api.py` asserts this by name against the questionnaire's
# own field list, so a field added to either side cannot leak in unnoticed. That
# is also what keeps `ComparisonJudgement`'s names honest: every one of them is
# distinct from every questionnaire name, so "what the picture showed" and "what
# we concluded" can never be confused for one another.


class ComparisonThresholds(BaseModel):
    """The three bars a similarity is read against, so a band can be checked."""

    same: float = Field(default=0.0, description="At or above this, the same photograph")
    place: float = Field(default=0.0, description="At or above this, the same place")
    close: float = Field(default=0.0, description="At or above this, worth a second look")


class ComparisonJudgement(BaseModel):
    """Layer three's answer: the seven-part scope, and the fraud determination.

    `answered` false is a first-class outcome, not an error. The layer may be
    switched off, the ceiling may have refused the call, Gemini may have been
    unreachable, or the pair may have had nothing to judge -- and in every one of
    those the comparison still has its cosine and its band. `unavailable` says
    which happened, so a screen prints "no model verdict, and here is why" rather
    than an empty finding.

    **`gaps` is not decoration.** It lists what the dossier could not include --
    an unreadable visit table, a photograph that would not download, a corpus with
    no other picture within the radius. A `no_evidence` reached without the visit
    rows is a weaker finding than one reached with them, and a reviewer has to be
    able to tell the two apart.
    """

    answered: bool = Field(
        default=False,
        description="False when layer three did not run or could not answer. The comparison "
                    "is still valid: the three fixed bars decided it, and `decided_by` on "
                    "the verdict says so.",
    )
    unavailable: str = Field(
        default="", description="Why there is no model verdict. Empty when there is one."
    )

    # --- 1. quality, assessed before anything is concluded -------------------

    # --- 2. the pair ---------------------------------------------------------
    same_site: Optional[str] = Field(
        default=None, description="same_site, different_sites or indeterminate. Read off what "
                                  "is IN the two frames -- the building, the frontage, the "
                                  "surroundings -- and never off the distance between the two "
                                  "fixes: a photograph filed twice shows one place from two "
                                  "fixes, which is the finding this service exists for."
    )
    pair: Optional[str] = Field(
        default=None,
        description="The model's own word for the pair, in the same vocabulary `verdict` "
                    "uses -- plus `indeterminate`, which `verdict` records as "
                    "`not_comparable`.",
    )
    pair_reason: Optional[str] = None

    # --- 2a. the scene, beside the image --------------------------------------
    scene_agreement: Optional[float] = Field(
        default=None,
        description="How much of the two stored questionnaires agree, 0 to 1 -- the scene "
                    "comparison that sits beside `similarity`, the image one. Null when no "
                    "field was answered on both sides.",
    )
    scene_differences: List[str] = Field(
        default_factory=list,
        description="The questionnaire fields the two photographs answered differently.",
    )

    # --- 2b. against the dealer's other photographs ---------------------------
    dealer_match: Optional[str] = Field(
        default=None,
        description="matches, too_different, no_earlier_photograph or indeterminate. "
                    "`too_different` raises the flag of that name: the best image match AND "
                    "the best scene match among the dealer's other photographs are both "
                    "below DEALER_MISMATCH_SIMILARITY and DEALER_MISMATCH_SCENE_AGREEMENT. "
                    "Resembling the dealer's photographs is expected and is not a finding.",
    )
    dealer_match_note: Optional[str] = None
    dealer_photos: Optional[int] = Field(
        default=None, description="How many of the dealer's other photographs were compared."
    )
    dealer_similarity: Optional[float] = Field(
        default=None, description="The best cosine against the dealer's other photographs."
    )
    dealer_scene_agreement: Optional[float] = Field(
        default=None,
        description="The best questionnaire agreement against the dealer's other photographs.",
    )
    dealer_compared: List[str] = Field(
        default_factory=list,
        description="The dealer's photos Gemini's building check was shown, newest first, "
                    "each 'YYYY-MM-DD link'. Empty when it was not asked.",
    )

    # --- 3. has it moved on since the earlier photographs -------------------
    #
    # The one stage-shaped answer left on a verdict. The rung itself -- and what
    # the reading rested on, its confidence, its indicators, the days at that
    # stage and the floor level -- came off this row and is answered on the Stage
    # detection screen instead, from every photograph of a site rather than from
    # two: `GET /progress/dealer` and `GET /progress/summary`.
    progress: Optional[str] = Field(
        default=None,
        description="progressed, no_change, regressed, no_earlier_photograph, "
                    "not_a_construction_site or indeterminate. **`no_earlier_photograph` is "
                    "not `no_change`** -- nothing to compare against is a different state "
                    "from compared and unchanged, and only the second is a finding. This is "
                    "not a delay judgement: no expected duration for any stage exists "
                    "anywhere in this service.",
    )
    progress_note: Optional[str] = Field(
        default=None,
        description="What changed, or what is the same, in one sentence a reviewer can check.",
    )

    # --- 3b. same spot, and yet not the same place --------------------------
    #
    # The inverse of the pair verdict, derived free from the metres, the cosine and
    # both stored questionnaires. **Recorded and not yet grounds for work**: it
    # raises no flag, because the one threshold it needs has not been fitted -- see
    # `VERDICT_AREA_AGREEMENT_FLOOR` and scripts/area_disagreement_report.py.
    area_agreement: Optional[str] = Field(
        default=None,
        description="agrees, partly_agrees, disagrees, not_one_area or indeterminate. "
                    "**`not_one_area` is not a finding** -- two fixes further apart than a "
                    "site is wide are not two photographs of one spot, so there is nothing "
                    "to disagree about. `disagrees` takes TWO independent signals out of "
                    "three (the cosine, what the questionnaires say the place is, and the "
                    "capture conditions on a same-date pair), never one: a low similarity on "
                    "its own is two photographs of one frontage from the gate and from the "
                    "road.",
    )
    area_note: Optional[str] = Field(
        default=None,
        description="The metres between the fixes, how alike the two readings are, and which "
                    "fields differ -- in one sentence a reviewer can go and check.",
    )

    # --- 4. the structure, observed and never calculated --------------------
    structural_observations: List[str] = Field(
        default_factory=list,
        description="What the structure visibly is -- 'reinforced concrete frame', "
                    "'load-bearing brick'. Observations only.",
    )
    structural_basis: str = Field(
        default="",
        description="Why no structural design or safety calculation was performed. Written "
                    "by this service, not by the model: a refusal generated by the thing "
                    "being refused is not a refusal.",
    )

    # --- 5. safety compliance ------------------------------------------------
    safety_compliance: Optional[str] = Field(
        default=None,
        description="no_gaps_visible, gaps_visible, nobody_at_work, not_visible or "
                    "indeterminate.",
    )
    safety_observations: List[str] = Field(
        default_factory=list,
        description="Each gap or positive as a short phrase, describing practice and never "
                    "a person.",
    )

    # --- 6. site activity and workforce -------------------------------------
    site_activity: Optional[str] = Field(
        default=None, description="active_work, idle, no_workers, not_a_site or indeterminate"
    )
    workers_visible: Optional[int] = None
    activity_note: Optional[str] = None

    # --- the fraud determination --------------------------------------------
    fraud: Optional[str] = Field(
        default=None,
        description="fraud, suspected, no_evidence or indeterminate. **`no_evidence` is not "
                    "a finding that the visit was genuine** -- it means nothing in front of "
                    "the model said otherwise, which is the honest ceiling on two "
                    "photographs and their neighbours.",
    )
    fraud_confidence: Optional[float] = None
    fraud_kind: Optional[str] = Field(
        default=None,
        description="reused_photograph, photographed_off_a_screen, wrong_place, wrong_time, "
                    "staged_or_unrelated or several. Null when nothing was found.",
    )
    fraud_reasons: List[str] = Field(
        default_factory=list,
        description="The evidence, each one short sentence a reviewer can go and check.",
    )

    summary: Optional[str] = Field(
        default=None, description="Two to four sentences for a reviewer who reads nothing else."
    )

    # --- how the call went ---------------------------------------------------
    model: str = ""
    cost_usd: float = Field(
        default=0.0,
        description="What this judgement cost. The only spend on the /compare path -- both "
                    "vectors were paid for at ingestion -- so it is the price of the press.",
    )
    elapsed_ms: float = 0.0
    truncated: bool = Field(
        default=False,
        description="The answer hit the output cap and the complete fields were recovered "
                    "from it. The row is real but short: what follows the cut is blank "
                    "because it was never written, not because it was answered blank.",
    )
    schema_problems: List[str] = Field(default_factory=list)
    gaps: List[str] = Field(
        default_factory=list,
        description="What the dossier could not include. See the class docstring.",
    )
    images_sent: int = Field(
        default=0,
        description="Always 0. This layer sends no photographs -- it judges the stored "
                    "questionnaires and the match numbers. Kept so a reader can tell that "
                    "apart from a column that was never written.",
    )
    neighbours_read: int = Field(
        default=0,
        description="How many candidates were in front of the model. One call covers the "
                    "whole list.",
    )
    candidate: Optional[int] = Field(
        default=None,
        description="Which candidate, 1-based, drove this verdict. Null when the model "
                    "named none -- which is the ordinary outcome and is NOT a finding that "
                    "the visit was sound. Every candidate it did not name keeps the band "
                    "its own cosine reached.",
    )
    dropped_unread: int = Field(
        default=0,
        description="Candidates picked out of the visit table that the corpus has never "
                    "read, so they carry no vector and no questionnaire and were left out "
                    "rather than paid for. A gap in the evidence, reported rather than "
                    "hidden.",
    )
    by_identity: bool = Field(
        default=False,
        description="Whether this verdict was settled without a model call, because a "
                    "candidate is the upload: its image_id -- a hash of the bytes -- equals "
                    "the upload's, or (see by_pixels) its pixels show it is the same "
                    "exposure edited. One photograph filed twice, decided by identity, and "
                    "it costs nothing.",
    )
    by_pixels: bool = Field(
        default=False,
        description="With by_identity: the candidate is not the same file but the same "
                    "photograph edited -- recoloured, straightened, cropped, stickered, "
                    "screenshotted or turned -- told by lining the two pictures up. See "
                    "app/core/near_copy.py.",
    )
    rules: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Every verdict rule that fired, in rule order: id, name, family, "
                    "outcome (fraud, suspected or note), kind, reason and whether it settles. "
                    "The verdict is the worst outcome among them. See "
                    "app/core/verdict_rules.py.",
    )
    rule_version: Optional[int] = Field(
        default=None,
        description="The published verdict rule set this was decided under. Null for the "
                    "starting rules in code.",
    )
    total_tokens: int = 0


class VerdictFlag(BaseModel):
    """One reason this row is on somebody's worklist.

    There are exactly two of these in the whole service and
    `app/core/verdict_model.FLAG_RULES` is the list. It is computed here rather
    than in the browser so the words in the verdict column, the SQL that narrows
    the log to the flagged rows and the counters above it cannot drift apart.

    `detail` is the model's own sentence about it -- `pair_reason`,
    `progress_note`, `quality_note` -- and never a sentence assembled
    from the value and its threshold. A restatement of the field is not a reason
    for it.
    """

    key: str = Field(
        default="",
        description="too_similar or too_different. Stable; safe to "
                    "switch on. too_similar is not raised between two photographs of one dealer "
                    "unless they are one photograph -- the identical file, or one exposure "
                    "edited, told by its pixels. PPE "
                    "was removed: a missing helmet is a safety observation, not a fraud, and "
                    "`ppe` is still read and stored without raising a flag.",
    )
    label: str = Field(default="", description="The reason in the words the screen prints")
    reason: str = Field(default="", description="One sentence on what the flag means")
    detail: str = Field(
        default="", description="The model's own words about this row. Empty when it gave none."
    )
    which: str = Field(
        default="",
        description="Which photograph, on the one rule that reads both: `first`, `second`, "
                    "or empty for a rule about the pair.",
    )
    value: str = Field(default="", description="The stored answer that triggered it")


class ComparisonVerdict(BaseModel):
    """One saved verdict: two photographs, one finding, and how it was reached."""

    # An opaque handle so a row can be re-read or removed. Never rendered.
    comparison_id: str = ""
    compared_at: Optional[str] = None
    first_saved_at: Optional[str] = Field(
        default=None,
        description="When this pair was first saved. A re-check updates everything else and "
                    "leaves this alone, so a pair looked at twice still shows the first time.",
    )
    saved: bool = Field(
        default=False, description="False when the record database is switched off, so the "
                                   "verdict was answered and not kept"
    )

    # --- what puts this row in front of a reviewer ---------------------------
    #
    # First on the model because it is first on the screen. Everything below —
    # the verdict word, the band, the similarity, the whole judgement — explains
    # a flag rather than raising one.
    rules: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="The verdict rules that fired on this row's upload -- id, name, family "
                    "and outcome -- off the newest entry in the verdict log. Empty for a "
                    "verdict given before the rules, or one nothing fired on.",
    )
    flags: List[VerdictFlag] = Field(
        default_factory=list,
        description="The reasons this row is work, worst first. Empty is the ordinary "
                    "outcome and it means nothing on this row said otherwise — **not** that "
                    "the visit was sound. There are only ever four possible entries; see "
                    "`app/core/verdict_model.FLAG_RULES`.",
    )
    flagged: bool = Field(
        default=False,
        description="Whether `flags` is non-empty. On the response so a caller filtering a "
                    "list does not have to know the rules to ask the question.",
    )

    # --- the end result ------------------------------------------------------
    verdict: str = Field(
        default="not_comparable",
        description="same_photo, same_place, close, different, or not_comparable. "
                    "`not_comparable` is never a low score -- it means one of the two has no "
                    "stored reading, which is a different answer from 'different'.",
    )
    label: str = Field(default="", description="The verdict in the words the screen prints")
    tone: str = Field(default="none", description="The badge weight: flagged, near, clear, none")
    comparable: bool = True
    decided_by: str = Field(
        default="thresholds",
        description="Which layer produced `verdict`: `judgement` when the model decided, "
                    "`thresholds` when the three fixed bars did -- because layer three is "
                    "switched off, or ran and could not answer.",
    )
    band: str = Field(
        default="",
        description="What the three fixed bars would have said, on every row and beside the "
                    "verdict that replaced them. Equal to `verdict` when the bars decided; "
                    "a disagreement is the whole reason both are kept.",
    )
    band_bar: Optional[float] = Field(
        default=None, description="The threshold the band turned on"
    )
    similarity: Optional[float] = None
    similarity_pct: Optional[int] = Field(
        default=None,
        description="The similarity as a whole percentage. 0.9412 is a figure to argue about; "
                    "94% is a figure to act on, and the band beside it carries the meaning.",
    )
    bar: Optional[float] = Field(
        default=None,
        description="The threshold this verdict turned on. Null when the model decided it: a "
                    "judgement cleared no bar to reach its word, and printing one beside it "
                    "would imply it did.",
    )
    thresholds: ComparisonThresholds = Field(default_factory=ComparisonThresholds)
    judgement: ComparisonJudgement = Field(
        default_factory=ComparisonJudgement,
        description="Layer three: the seven-part assessment and the fraud determination. "
                    "`answered: false` with a reason when it did not run.",
    )
    message: str = ""
    reasons: List[str] = Field(
        default_factory=list,
        description="Why a pair could not be compared, in a reviewer's terms -- and, when "
                    "layer three was asked and could not answer, that reason too.",
    )

    # --- the two photographs -------------------------------------------------
    left_url: str = ""
    right_url: str = ""
    left_orientation: Optional[str] = Field(
        default=None,
        description="`image_orientation` off the left photograph's scene reading -- "
                    "`rotated_90ccw`, `upside_down` and so on. The CRM saves many photographs "
                    "sideways with no EXIF tag, so this is the only record of which way is up; "
                    "the screen turns the photograph by it. Null when it was never read.",
    )
    right_orientation: Optional[str] = Field(
        default=None, description="The same, for the right photograph."
    )
    left_turn: Optional[int] = Field(
        default=None,
        description="Degrees clockwise to draw the left photograph upright: 0, 90, 180 or "
                    "270. Measured at ingest (`image_scenes.upright_turn`) for photographs "
                    "read since that check existed, and guessed from `left_orientation` for "
                    "older ones -- a guess that gets the direction of a quarter turn wrong "
                    "often enough that the screen offers a turn button. Null when unknown.",
    )
    right_turn: Optional[int] = Field(
        default=None, description="The same, for the right photograph."
    )

    # --- what the visit table says, which is what makes the result legible ----
    dealer_id: Optional[str] = None
    dealer_name: Optional[str] = Field(
        default=None,
        description="The account's name from `dealer_master`, resolved for the page. "
                    "Null when the CRM could not be read or has no row for the number -- the number is on the row either way.",
    )
    dealer_place: Optional[str] = Field(
        default=None,
        description="Where the account is REGISTERED -- area, city and pin off "
                    "`dealer_master`, not the handset fix the photograph was filed "
                    "with. For an IHB OWNER that address is the house being built. "
                    "Null where the account carries none: `pin_no` is filled on "
                    "89.8% of them and `area` on 74.7%, so this is usually "
                    "\"AREA 846001\" and sometimes a bare pin code.",
    )
    # --- which CRM site the upload is of -------------------------------------
    #
    # From `image_projects`, keyed by the upload's own link. An account is not a
    # site -- one dealer has 276 projects -- so the BASIS travels with the id and
    # a screen must read it before drawing the id as the site.
    project_id: Optional[int] = Field(
        default=None,
        description="The CRM project this upload's photograph was matched to. Null when the "
                    "mapping has not been run, or found nothing.",
    )
    project_basis: Optional[str] = Field(
        default=None,
        description="How it was arrived at: `fix` (nearest project to the photograph's own GPS "
                    "fix), `only` (the account had one), `recent` (nothing matched on the "
                    "ground -- a guess) or `none`. See app/core/image_project.py.",
    )
    project_trustworthy: bool = Field(
        default=False,
        description="Whether it may be shown as the site without a caveat: matched on the "
                    "ground, or the account's only project.",
    )
    left_dealer_id: Optional[str] = Field(
        default=None,
        description="The IHB the left photograph's visit is filed against. `dealer_id` is "
                    "the pair's one account, null when the two sides differ; these say "
                    "which account each photograph is of.",
    )
    right_dealer_id: Optional[str] = Field(
        default=None, description="The same, for the right photograph."
    )
    left_visit_date: Optional[str] = None
    right_visit_date: Optional[str] = None
    left_post_user: Optional[str] = None
    right_post_user: Optional[str] = None
    distance_m: Optional[float] = Field(
        default=None, description="How far apart the two visits were logged, in metres"
    )
    days_apart: Optional[int] = None
    same_dealer: Optional[bool] = Field(
        default=None,
        description="Null when either visit has no account on it -- which is not the same as "
                    "'two different accounts', and the difference matters: one photograph "
                    "filed against two dealers is a finding, an unreadable visit row is not.",
    )
    same_user: Optional[bool] = None

    # --- the processing ------------------------------------------------------
    method: str = Field(
        default="",
        description="How the answer was reached, in one phrase. Either the cosine against "
                    "three fixed bars, or that plus a model verdict over the full dossier.",
    )
    elapsed_ms: float = 0.0
    cost_usd: float = Field(
        default=0.0,
        description="0 when the bars decided: both readings were paid for once at ingestion, "
                    "so that comparison can be re-run as often as anyone likes. With layer "
                    "three on it is what the one judgement cost -- about $0.0025 -- because "
                    "the two photographs are re-billed as input to it.",
    )

    # --- the person ----------------------------------------------------------
    reviewer: Optional[str] = None
    note: Optional[str] = None

    # --- a person's own tick or cross, kept apart from the model's verdict ---
    #
    # `image_approvals` is a separate table -- see `app/core/approval_record.py`.
    # `verdict` above is what the pipeline concluded and is recomputed on every
    # re-check; this is what a reviewer decided about it and survives one. Null
    # is undecided, which is not the same as `false`.
    approved: Optional[bool] = Field(
        default=None,
        description="A reviewer's own tick (true) or cross (false) on this row. Null means "
                    "nobody has decided yet -- not that the image was rejected.",
    )
    approved_by: Optional[str] = Field(
        default=None, description="Who pressed the tick or the cross, if anyone signed in"
    )
    approved_at: Optional[str] = Field(
        default=None, description="When the tick or cross was last recorded"
    )

    # --- the head office queue, which is a different decision entirely --------
    #
    # `image_reviews` is keyed on `image_id`, not on a pair, because a photograph
    # can reach head office with no comparison behind it at all -- a refusal
    # somebody objected to is the case. It is NOT `approved` above: that is one
    # reviewer's opinion of one pair and nothing reads it back; this is the gate
    # that decides whether a photograph goes on to a stage reading.
    #
    # These are siblings of `flags` rather than a `VerdictFlag`, and that is
    # forced: a flag is derived from this row's own judgement columns, and
    # `flags` is empty whenever layer three did not answer -- which is exactly
    # when a challenged photograph still needs a person.
    challenged: bool = Field(
        default=False,
        description="Somebody at the site objected to this photograph being turned away, "
                    "and it was released into the pipeline on their word.",
    )
    challenger: Optional[str] = Field(
        default=None, description="Who objected. A name, not an authenticated identity."
    )
    challenge_reason: Optional[str] = Field(
        default=None, description="Why they say the refusal was wrong, in their own words"
    )
    review_reason: List[str] = Field(
        default_factory=list,
        description="Why this photograph is in front of head office: `challenge`, `fraud`, "
                    "or both. A row can carry both grounds.",
    )
    review_state: Optional[str] = Field(
        default=None,
        description="`awaiting` while nobody has ruled, `approved` once head office let it "
                    "through, `upheld` once they did not. Null means it never reached the "
                    "queue, which is the ordinary case.",
    )
    needs_approval: bool = Field(
        default=False,
        description="Whether a person still has to rule on this photograph. True is work: "
                    "the row stays on the worklist however clean the verdict is.",
    )
    review_image_id: Optional[str] = Field(
        default=None,
        description="The photograph the review is about, and the key `POST /review/{image_id}` "
                    "takes. The one image id this response carries -- it is here because a "
                    "screen has to be able to act on the row.",
    )
    review_subject: str = Field(default="", description="Exact filing scope for a review decision")
    review_decided_by: Optional[str] = Field(default=None, description="Who ruled")
    review_decided_at: Optional[str] = Field(default=None, description="When they ruled")
    review_note: Optional[str] = Field(
        default=None, description="The sentence they had to write to rule at all"
    )


class EmployeeCount(BaseModel):
    """One uploading employee behind a list's rows, and how often: the Employees
    view on the Verdict and Turned away screens. `refused`, `accepted` and
    `objected` are the front door's split and answer null on the Verdict screen."""

    emp_id: str = Field(..., description="`post_user` of the uploads; '' when unknown")
    rows: int = Field(..., description="How many of the list's rows are this employee's")
    photos: Optional[int] = Field(None, description="Distinct uploaded photographs among them")
    ihbs: int = Field(0, description="Distinct IHBs among them")
    refused: Optional[int] = None
    accepted: Optional[int] = None
    objected: Optional[int] = None
    first_visit: Optional[str] = Field(None, description="Earliest visit date, YYYY-MM-DD")
    last_visit: Optional[str] = Field(None, description="Latest visit date, YYYY-MM-DD")
    last_checked: Optional[str] = Field(None, description="When the latest of them was checked")


class EmployeeCountsResponse(BaseModel):
    employees: List[EmployeeCount] = Field(default_factory=list)
    total_employees: int = 0
    total_rows: int = 0
    saving: bool = True

    @classmethod
    def from_rows(cls, found: List[Dict[str, Any]]) -> "EmployeeCountsResponse":
        """A store's `employee_counts` rows, with the two totals."""
        def whole(value):
            return None if value is None else int(value)

        employees = [
            EmployeeCount(
                emp_id=str(one.get("emp_id") or ""),
                rows=int(one.get("rows") or 0),
                photos=whole(one.get("photos")),
                ihbs=int(one.get("ihbs") or 0),
                refused=whole(one.get("refused")),
                accepted=whole(one.get("accepted")),
                objected=whole(one.get("objected")),
                first_visit=one.get("first_visit") or None,
                last_visit=one.get("last_visit") or None,
                last_checked=str(one["last_checked"])[:19] if one.get("last_checked") else None,
            )
            for one in found
        ]
        return cls(
            employees=employees,
            total_employees=len([one for one in employees if one.emp_id]),
            total_rows=sum(one.rows for one in employees),
        )


class ComparisonVerdictsResponse(BaseModel):
    """A page of saved verdicts, newest first."""

    verdicts: List[ComparisonVerdict] = Field(default_factory=list)
    total: int = Field(default=0, description="Saved verdicts matching the filter, not on this page")
    mix: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="How many saved verdicts of each kind, commonest first. Counted across "
                    "every saved row, not across this page.",
    )
    fraud_mix: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="The same tally over layer three's fraud call. Rows it never judged "
                    "group under `unknown`, which is not the same as `no_evidence`.",
    )
    flag_mix: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="How many rows raise each reason — `{key, label, reason, "
                    "rows}`, in rule order, zeroes included. Counted across the whole "
                    "table, narrowed only by `dealer_id`, so the counters do not move "
                    "while paging. `key` is what `flag` takes.",
    )
    rule_mix: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Each verdict rule that has fired -- `{id, name, outcome, photos}`, most "
                    "photographs first, counted on each photograph's newest verdict. `id` is "
                    "what `rule` takes: the fraud types.",
    )
    flagged_total: int = Field(
        default=0,
        description="Rows raising **at least one** reason. Deliberately not the sum of "
                    "`flag_mix`: one row can raise three, and the sum would report more "
                    "work than exists.",
    )
    awaiting_total: int = Field(
        default=0,
        description="Rows whose photograph is waiting on a person in the head office queue "
                    "-- a refusal somebody objected to, or a pair that was flagged. Counted "
                    "beside `flagged_total` rather than inside it: a challenged photograph "
                    "can raise no reason of its own and still be work.",
    )
    needs_person_total: int = Field(
        default=0,
        description="Rows raising a reason OR waiting on a person -- the length of the "
                    "\"Needs a look\" list (`needs_person=true`), and the number printed "
                    "under that name. Narrowed by `dealer_id` only, like the other totals.",
    )
    decided_total: int = Field(
        default=0,
        description="Photographs head office has ruled on, approved or upheld -- the length "
                    "of the Decided list (`decided=true`). Narrowed by `dealer_id` only.",
    )
    state_mix: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="The states the saved rows' dealers are registered in, commonest first: "
                    "`state_id`, a `label` and how many `dealers` are in it. What the state "
                    "dropdown is built from -- only states actually represented, because a "
                    "list offering thirty-six when the table holds eight is mostly dead ends. "
                    "`label` is derived from PIN codes (there is no state table on that "
                    "connection); `state_id` is exact and is what the filter uses.",
    )
    recent_dealers: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="The ten dealers checked most recently, newest first, each with its "
                    "`dealer_id` and `dealer_name`. What the search box offers before "
                    "anything is typed. Grouped by account and ordered by that account's own "
                    "newest row, so ten slots are ten dealers rather than one dealer's ten "
                    "most recent comparisons.",
    )
    checked_total: int = Field(
        default=0,
        description="Every saved row, narrowed by `dealer_id` and by nothing else -- the "
                    "denominator `flagged_total` is a share of. Narrowed the same way on "
                    "purpose: `mix` and `fraud_mix` count the whole table, so dividing "
                    "one of those into a dealer-narrowed `flagged_total` would report a "
                    "share of the wrong whole the moment somebody searched a dealer.",
    )
    limit: int = 0
    offset: int = 0
    verdict: Optional[str] = None
    dealer_id: Optional[str] = None
    fraud: Optional[str] = Field(
        default=None, description="The fraud filter this page was read with, echoed back"
    )
    flagged: Optional[bool] = Field(
        default=None,
        description="The worklist filter this page was read with. True is only the rows "
                    "raising a reason, false only the rows raising none, null everything.",
    )
    state: Optional[List[int]] = Field(
        default=None, description="The state filter this page was read with, echoed back"
    )
    flag: Optional[str] = Field(
        default=None,
        description="The one reason this page was narrowed to, by key — the same keys "
                    "`flag_mix` counts under. Null is every reason, which is not the same "
                    "as `flagged` being null: that is every row.",
    )
    awaiting: Optional[bool] = Field(
        default=None,
        description="The head office filter this page was read with: true is only the rows "
                    "whose photograph is still waiting on a person.",
    )
    needs_person: Optional[bool] = Field(
        default=None,
        description="The Verdict screen's default filter, echoed back: rows raising a reason "
                    "OR waiting on a person. Wider than `flagged`, because a challenged "
                    "photograph with a clean verdict is still work.",
    )
    rule: Optional[str] = Field(
        default=None, description="The fraud-type filter this page was read with, a verdict rule id.")
    decided: Optional[bool] = Field(
        default=None,
        description="The Decided filter this page was read with: true is only the rows "
                    "whose photograph head office has ruled on.",
    )
    saving: bool = Field(
        default=True,
        description="Whether the record database is configured at all. False means comparisons "
                    "are answered and forgotten, and this list will always be empty.",
    )


# --- The auto watcher -----------------------------------------------------------
#
# One background loop that runs the Side by side pipeline on every new upload
# without anybody asking. The verdicts it reaches are ordinary rows of
# `image_comparisons` and come back through `ComparisonVerdict` above -- these
# models are about the *watching*: what the loop is doing, and what became of
# each upload it picked up.


class WatcherStatus(BaseModel):
    """What the watcher is doing right now.

    Polled by the screen while it runs. Every counter is for the current
    watching session and resets when it is started again, because "how many has
    it found" is asked about the session somebody is watching, not about the
    lifetime of the process.
    """

    running: bool = Field(
        default=False, description="Whether the loop is polling. False after a stop, and after a "
                                   "failure -- `error` says which."
    )
    source: str = Field(
        default="live",
        description="Which table is being polled for new uploads. `live` is the CRM's "
                    "`dealerhistory`; `decoy` is `decoy_uploads`, the table this service owns "
                    "and a person can file an upload into. It changes the poll and nothing "
                    "else -- the circle and the candidates come from the real table either way.",
    )
    started_at: Optional[str] = None
    stopped_at: Optional[str] = None
    watermark: Optional[int] = Field(
        default=None,
        description="The highest `dealerhistory.dh_id` accounted for. It only advances past an "
                    "upload once a row has been written for it, so a restart re-does an "
                    "interrupted upload rather than skipping it.",
    )
    polls: int = 0
    detected: int = Field(default=0, description="New uploads seen this session")
    processed: int = Field(default=0, description="Uploads run through the pipeline, failures included")
    flagged: int = Field(default=0, description="Comparisons the model called fraud or suspected")
    failed: int = 0
    skipped: int = Field(
        default=0,
        description="Uploads picked up and sent straight past because the account is not of "
                    "the kind this check looks at -- see `account_type_id`. Neither a failure "
                    "nor a finding, and nothing was spent on them.",
    )
    spent_usd: float = Field(
        default=0.0, description="What this session has spent -- embeddings and judgements together"
    )
    doing: str = Field(
        default="", description="What it is on right now, in plain words. `idle` between polls."
    )
    # --- how far through the upload in flight --------------------------------
    #
    # `doing` above is a sentence and gets reworded whenever it reads badly.
    # These four are the same fact for something that has to draw it: a fixed
    # vocabulary, two counts and a fraction. Empty and null between uploads,
    # which is what says "nothing in flight" rather than "not started".
    step: str = Field(
        default="",
        description="Which part of one upload is running, as a fixed key: `circle`, `adding`, "
                    "`picking`, `comparing`, `judging`. Empty between uploads.",
    )
    step_done: int = Field(
        default=0, description="Units of that step finished -- photographs added, pairs compared"
    )
    step_total: int = Field(
        default=0,
        description="Units the step will get through. 0 where the step has no units to count: "
                    "an area scan and a model call are one indivisible wait each.",
    )
    step_share: Optional[float] = Field(
        default=None,
        description="How far through this upload, 0 to 1, on a nominal weighting of the five "
                    "steps. A floor rather than an estimate: a step with no units contributes "
                    "nothing until it ends, so the figure never overstates what is done. Null "
                    "when no upload is in flight.",
    )
    current_dh_id: Optional[int] = None
    last_poll_at: Optional[str] = None
    last_upload_at: Optional[str] = None
    error: str = Field(
        default="",
        description="Why it stopped or why the last poll failed. Empty when a person stopped it, "
                    "and empty again as soon as a poll succeeds.",
    )

    # --- where the source itself has got to ----------------------------------
    #
    # Read from `dealerhistory` rather than inferred from what the loop has seen,
    # because from inside the loop "the CRM has filed nothing" and "this watcher
    # is broken" are the same empty result -- and a screen that cannot tell them
    # apart shows a working watcher as a stuck one.
    source_newest_at: Optional[str] = Field(
        default=None,
        description="When the CRM last filed a visit photograph. If this is hours old, the "
                    "watcher having found nothing is the table being quiet and not a fault.",
    )
    source_dh_id: Optional[int] = Field(
        default=None, description="The `dh_id` of that newest upload"
    )
    behind: int = Field(
        default=0,
        description="How many uploads the source is ahead of the watermark. 0 is keeping up; "
                    "anything else is a backlog being worked through.",
    )

    radius_m: float = Field(default=300.0, description="The circle this session draws round each upload")
    poll_interval_s: float = 5.0
    max_neighbours: int = Field(
        default=15, description="The most photographs one upload is judged against"
    )
    max_embeds: int = Field(
        default=10,
        description="The most photographs one upload may add to the corpus before it is "
                    "judged. A bound on time rather than on money: filling a circle runs one "
                    "image at a time at 20-60 seconds each, so without this a single upload "
                    "can hold the watcher for half an hour.",
    )
    max_cost_per_upload: float = Field(
        default=1.0, description="The ceiling on one upload's whole pipeline. 0 means no ceiling."
    )
    max_session_usd: float = Field(
        default=5.0,
        description="The ceiling on this whole session, start to stop: running, what it was "
                    "started with; stopped, what the next start uses if it sends none. Each "
                    "upload's ceiling is narrowed to what is left of it, and the watcher stops "
                    "itself once nothing is left -- `error` then says so.",
    )

    # --- what this session is set against -------------------------------------
    #
    # The four buckets `app/core/candidates.py` fills, as this session is running
    # them: the deployment's numbers until a start overrode them, and then that
    # start's for as long as it lasts. On the response because a screen offering
    # to edit them has to show what they currently are, and "what the .env says"
    # is the wrong answer while a watcher started with others is still going.
    candidate_same_dealer: int = Field(
        default=10, description="This dealer's own recent visits one upload is judged against"
    )
    candidate_nearest_date: int = Field(
        default=10, description="Photographs filed closest in time to it"
    )
    candidate_nearest_place: int = Field(
        default=10, description="The circle's nearest photographs"
    )
    candidate_nearest_match: int = Field(
        default=5,
        description="Photographs that merely look like it -- nearest by vector, wherever they "
                    "were filed. The bucket that catches a reuse no geofence can see.",
    )
    candidate_max: int = Field(
        default=25,
        description="The ceiling on the four together, and therefore on how many photographs "
                    "are in one judge prompt. Follows the four when a start sets them.",
    )
    account_type_id: int = Field(
        default=0,
        description="The only kind of account this session looks at -- `account_type_tbl`'s "
                    "own id, where 10 is IHB OWNER. It bounds three things: which uploads are "
                    "picked up, which neighbours the circle may pay to ingest, and which "
                    "candidates the verdict is set against. 0 means every kind.",
    )
    account_type_title: Optional[str] = Field(
        default=None, description="That kind in words, when the visit table could be read"
    )
    judging: bool = Field(
        default=False,
        description="Whether layer three is being asked. False runs the three fixed bars only "
                    "and spends nothing on judgements -- either because AUTO_WATCHER_JUDGE is "
                    "off, or because JUDGE_ENABLED is.",
    )
    saving: bool = Field(
        default=True,
        description="Whether a record database is configured. False means the watcher still "
                    "works and keeps nothing, so the results list will always be empty.",
    )
    message: str = ""


class WatcherRun(BaseModel):
    """What became of one upload the watcher picked up.

    The verdicts themselves are not here -- they are rows of `image_comparisons`,
    and `comparison_ids` is the join to them. This is the account of the upload:
    the circle drawn round it, what filling that circle cost, how many pairs were
    judged, and the strongest thing found.
    """

    # --- which upload ---------------------------------------------------------
    dh_id: int
    source_url: str = ""
    dealer_id: Optional[str] = None
    post_user: Optional[str] = None
    visit_date: Optional[str] = None
    entry_timestamp: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    location: Optional[str] = None

    # --- what the watcher did -------------------------------------------------
    detected_at: Optional[str] = None
    processed_at: Optional[str] = None
    status: str = Field(
        default="",
        description="`done` -- the pipeline ran to the end, whatever it concluded. `no_circle` -- "
                    "no GPS fix on the visit, or nothing else filed near it. `held` -- the "
                    "front door refused the photograph, so it was not judged; `message` says "
                    "why. `stopped` -- the cost ceiling stopped it partway. `failed` -- see "
                    "`error`.",
    )
    radius_m: Optional[float] = None
    in_radius: Optional[int] = Field(
        default=None, description="Visits inside the circle. Null means it never got that far."
    )
    already_indexed: Optional[int] = None
    embedded: Optional[int] = Field(
        default=None, description="Photographs added to the corpus so this upload could be compared"
    )
    embed_reused: Optional[int] = Field(
        default=None,
        description="Links the circle had no vector for that turned out, once downloaded, "
                    "to be a photograph the corpus already holds under another link. "
                    "Nothing was bought for these.",
    )
    embed_failed: Optional[int] = None
    embed_skipped: Optional[int] = None
    embed_wrong_kind: Optional[int] = Field(
        default=None,
        description="Neighbours in the circle that were never paid for because their account "
                    "is not the kind this check looks at. Held apart from `embed_skipped`, "
                    "which is the cost ceiling refusing to pay -- 'too expensive' and 'not "
                    "our business' are different facts.",
    )

    # --- what it concluded ----------------------------------------------------
    candidates: Optional[int] = Field(
        default=None,
        description="How many photographs were picked to set this upload against, four "
                    "ways: the account's own visits, its visits closest in time, the "
                    "circle, and the closest matches in the whole corpus. One judgement "
                    "covers all of them.",
    )
    compared: Optional[int] = None
    judged: Optional[int] = Field(
        default=None, description="How many of those the model answered on"
    )
    flagged: Optional[int] = None
    comparison_ids: List[str] = Field(
        default_factory=list,
        description="The saved verdicts for this upload, as `comparison_id`s. Fetch them from "
                    "`GET /compare/{id}` -- they are ordinary rows of the same table the Side by "
                    "side screen writes.",
    )
    worst_verdict: Optional[str] = Field(
        default=None, description="The strongest pair verdict found for this upload"
    )
    worst_fraud: Optional[str] = Field(
        default=None,
        description="The strongest fraud call found. Null means nothing was judged, which is "
                    "not the same as `no_evidence`.",
    )
    top_similarity: Optional[float] = None
    stage: Optional[str] = Field(
        default=None, description="The construction stage the model read off this site"
    )
    cost_usd: float = 0.0
    elapsed_ms: Optional[float] = None
    message: str = ""
    error: Optional[str] = None


class WatcherRunsResponse(BaseModel):
    """A page of uploads the watcher has been through, newest first."""

    runs: List[WatcherRun] = Field(default_factory=list)
    total: int = 0
    fraud_mix: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="How many uploads reached each fraud call. Uploads nothing was judged on "
                    "group under `unknown`.",
    )
    limit: int = 0
    offset: int = 0
    status: Optional[str] = None
    fraud: Optional[str] = None
    dealer_id: Optional[str] = None
    since: Optional[str] = Field(
        default=None,
        description="The filter that scopes this list to one watching session, echoed back. The "
                    "watcher is continuous, so 'this run's results' is a time span rather than a "
                    "set of ids -- the span starts when somebody pressed start.",
    )
    saving: bool = True
    watcher: Optional[WatcherStatus] = Field(
        default=None,
        description="The live status, so a screen polling this list does not need a second "
                    "request to keep its header current.",
    )


# --- The decoy visit table ---------------------------------------------------
#
# One upload, filed by hand, so the watcher has something to pick up. See
# `app/core/decoy_db.py` on why this exists at all: uploads arrive when a field
# user logs a visit, this service cannot make that happen, and a watcher with
# nothing to do is indistinguishable from a broken one.


class DecoyUpload(BaseModel):
    """One row of `decoy_uploads`, and what the watcher made of it.

    The seven visit fields are `dealerhistory`'s own, because the watcher reads
    exactly those: a dealer number to search around, a fix to centre the circle
    on, and the date and user that end up on the saved verdict.
    """

    dh_id: int = Field(
        description="The id this row was filed under. Always at or above 900,000,000 -- decoys "
                    "are numbered above anything the CRM will ever issue, so an "
                    "`auto_watcher_runs` row can never be replaced by a demonstration."
    )
    source_url: str = Field(
        default="",
        description="Where the photograph is. A `decoy://<dh_id>` value means it was filed as "
                    "a FILE rather than a link and is stored on the row itself -- serve it from "
                    "`GET /decoy/uploads/{dh_id}/photo`, which is what `has_photo` marks.",
    )
    has_photo: bool = Field(
        default=False,
        description="Whether this row carries the photograph itself, rather than a link to one.",
    )
    photo_mime: str = ""
    force: bool = Field(
        default=False,
        description="Filed to run whatever account it is on. The watcher waives the account "
                    "filter for this upload and for the neighbours in its circle.",
    )
    dealer_id: Optional[str] = None
    post_user: Optional[str] = None
    visit_date: Optional[str] = None
    entry_timestamp: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    location: Optional[str] = None
    filed_at: Optional[str] = None
    filled_from: str = Field(
        default="typed",
        description="`dealerhistory` when the visit fields were copied off the real row this "
                    "link belongs to, `typed` when they were entered by hand. Only the first is "
                    "a demonstration against a real visit.",
    )
    note: str = ""
    run: Optional[WatcherRun] = Field(
        default=None,
        description="What became of this upload once the watcher reached it, or null while it "
                    "is still waiting. The same row `GET /auto/runs` returns.",
    )


class DecoyFiled(BaseModel):
    """The answer to filing one upload: the row, and whether it is being watched."""

    upload: DecoyUpload
    started: bool = Field(
        default=False, description="Whether this request started a watching session"
    )
    pending: int = Field(
        default=0,
        description="Decoy uploads with no run row yet. **Not the same as what the watcher "
                    "still has to do**: it starts from the newest upload and advances its "
                    "watermark past every row it sees, so a row at or below "
                    "`watcher.watermark` was passed over and will never be run. Compare the "
                    "two to tell a queue from a dead letter; `watcher.behind` is the real "
                    "backlog."
    )
    lookup: str = Field(
        default="",
        description="What the `dealerhistory` lookup found for this link: `found`, `missing` "
                    "when the CRM holds no row for it, `skipped`, or the reason it failed.",
    )
    message: str = ""
    watcher: WatcherStatus


class DecoyUploadsResponse(BaseModel):
    """Every decoy filed, newest first, each with what became of it."""

    uploads: List[DecoyUpload] = Field(default_factory=list)
    total: int = 0
    pending: int = 0
    limit: int = 0
    offset: int = 0
    enabled: bool = True
    saving: bool = Field(
        default=True,
        description="Whether a record database is configured. The decoy table lives in it, so "
                    "false means nothing can be filed at all.",
    )
    watcher: WatcherStatus
    message: str = ""


# --- Quantity take-off from a drawing ----------------------------------------
#
# The one part of this API that answers a question about a *drawing* rather than
# a photograph, and the models say so in their own shapes: almost everything
# here is Optional, because a plan that does not dimension a room produces a
# null area and that null is the finding. A default of 0.0 anywhere in this
# section would read as "measured, and it is nothing".


class TakeOffRoom(BaseModel):
    """One space off the plan, measured or explicitly not."""

    name: str
    length_m: Optional[float] = None
    width_m: Optional[float] = None
    area_m2: Optional[float] = None
    area_sqft: Optional[float] = None
    source: str = Field(
        description="Where the dimensions came from: dimension_string is a number "
                    "transcribed off the sheet, scaled_from_drawing is an estimate against a "
                    "scale, not_measurable means the room carries no dimension at all."
    )
    method: str = Field(description="The arithmetic, so the area can be checked")
    wet_area: bool = False


class TakeOffAreas(BaseModel):
    """Every area, and how each was arrived at."""

    rooms: List[TakeOffRoom] = Field(default_factory=list)
    carpet_m2: Optional[float] = None
    carpet_sqft: Optional[float] = None
    builtup_m2: Optional[float] = None
    builtup_sqft: Optional[float] = None
    builtup_basis: str = ""
    builtup_measured: bool = Field(
        default=False,
        description="True when the built-up area came off a printed area or a printed overall "
                    "dimension. False means it was grossed up from the rooms, and every "
                    "quantity below it drops a confidence band.",
    )
    total_builtup_m2: Optional[float] = None
    total_builtup_sqft: Optional[float] = None
    storeys: int = 1
    storeys_measured: bool = False
    floor_height_m: Optional[float] = None
    floor_height_measured: bool = False
    wet_rooms: int = 0
    reconciliation: Optional[str] = Field(
        default=None,
        description="The room areas and the built-up area set against each other. A "
                    "disagreement here means something on the sheet was misread, and it is "
                    "reported rather than resolved.",
    )
    notes: List[str] = Field(default_factory=list)


class TakeOffQuantity(BaseModel):
    """One row of the estimate, with the formula behind it."""

    item: str
    group: str = "general"
    quantity: Optional[float] = None
    unit: str = ""
    wastage_pct: float = 0.0
    final_quantity: Optional[float] = None
    method: str = Field(description="The formula, with its numbers substituted in")
    basis: str = Field(description="Which assumptions were used, each naming its source")
    confidence: str = Field(
        description="high: printed dimensions and code-standard constants. medium: an ordinary "
                    "trade convention stood in for a specification. low: an indicative rate that "
                    "needs a drawing this sheet is not."
    )


class TakeOffResponse(BaseModel):
    """A drawing read, and the estimate that could be made from it.

    `estimable` false is a normal outcome, not an error: a photograph, an
    illegible scan or a plan with no dimensions anywhere all land there, with
    `refusal` saying which. The alternative -- a full table of numbers standing
    on assumptions alone -- is the failure this endpoint is built to avoid.
    """

    estimable: bool
    refusal: Optional[str] = None
    not_a_boq: str = Field(
        description="Stated on every response, including the ones that produced numbers."
    )
    reading: Dict[str, Any] = Field(
        default_factory=dict,
        description="The take-off questionnaire as answered -- what was read off the sheet, "
                    "before any arithmetic.",
    )
    areas: TakeOffAreas
    quantities: List[TakeOffQuantity] = Field(default_factory=list)
    totals: Dict[str, Any] = Field(default_factory=dict)
    confidence: Dict[str, List[str]] = Field(
        default_factory=dict, description="Which quantities landed in each band"
    )
    missing_for_boq: List[str] = Field(default_factory=list)
    report_markdown: Optional[str] = Field(
        default=None,
        description="The eight-section estimate as markdown. Rendered from the same object "
                    "these fields come from, so the prose and the JSON cannot disagree. Omitted "
                    "when report=false.",
    )
    model: str = ""
    schema_problems: List[str] = Field(default_factory=list)
    truncated: bool = False
    usage: Optional[UsageReport] = None
    cost_usd: float = 0.0
    elapsed_ms: Optional[float] = None


class TakeOffRate(BaseModel):
    """One constant the take-off multiplies by, and where it came from."""

    key: str
    value: float
    unit: str
    weight: str = Field(
        description="standard: a published code or a legal definition. convention: ordinary "
                    "trade practice. indicative: a typical value from a real range, and the "
                    "reason anything derived from it is low confidence."
    )
    basis: str
    configured: bool = Field(
        default=False, description="True when TAKEOFF_RATES overrode the default"
    )


class TakeOffRatesResponse(BaseModel):
    """Every rate in force, and any complaint about how they were configured."""

    rates: List[TakeOffRate] = Field(default_factory=list)
    mixes: Dict[str, List[float]] = Field(
        default_factory=dict,
        description="Nominal concrete mixes, cement:sand:aggregate by volume, IS 456 Table 9",
    )
    problems: List[str] = Field(
        default_factory=list,
        description="Bad entries in TAKEOFF_RATES. Named rather than ignored: a misspelt rate "
                    "name is a rate that stayed at its default while somebody believed "
                    "otherwise.",
    )
    configured: bool = False


# --- The intake check --------------------------------------------------------


class IntakeRule(BaseModel):
    """One row of the rule table, and whether this deployment enforces it."""

    rule: str
    message: str
    terminal: bool = Field(
        description="A rule whose firing makes the other answers meaningless. When one "
                    "fires it is reported alone."
    )
    setting: Optional[str] = Field(
        default=None, description="The setting that switches this rule off, or null for a "
                                  "rule that cannot be switched off"
    )
    enabled: bool = True


class StageRuleVersion(BaseModel):
    """One published set of construction-stage definitions."""

    version: int = Field(description="The number shown to a person and written onto every "
                                     "scene row read under it.")
    body: str = Field(description="The definitions themselves.")
    author: Optional[str] = Field(
        default=None,
        description="Who published it. A name the caller sent, not an authenticated "
                    "identity -- this service has no authentication.",
    )
    summary: str = Field(default="", description="One line on what changed.")
    active: bool = Field(default=False, description="Whether this is the version in force.")
    created_at: Optional[str] = None


class StageRuleDraft(BaseModel):
    """One candidate set of definitions, saved and not live.

    A draft is a workspace, not history: saving over one keeps its id. It has no
    version number because version numbers are cited by every scene row read
    under them, and a candidate that may never be published must not consume one.

    **Nothing on the photograph path reads a draft.** It cannot affect a reading.
    """

    draft_id: int = Field(description="Stable id. Save with it again to overwrite this draft.")
    body: str = Field(description="The candidate definitions.")
    author: Optional[str] = Field(
        default=None,
        description="Who saved it. A name the caller sent, not an authenticated identity.",
    )
    summary: str = Field(default="", description="One line on what it changes.")
    notes: str = Field(
        default="",
        description="The plain English that produced the body -- the only record of what "
                    "somebody was trying to change, kept so a draft reopened later can be "
                    "regenerated rather than guessed at.",
    )
    based_on: Optional[int] = Field(
        default=None,
        description="The version it was written against, null for the wording in the code. A "
                    "draft based on v3 offered while v5 is live would undo two changes.",
    )
    model: str = Field(
        default="",
        description="The model that generated it, empty for one written by hand.",
    )
    cost_usd: Optional[float] = Field(
        default=None, description="What generating it cost, null for a hand-written draft."
    )
    definitions: List["StageDraftDefinition"] = Field(
        default_factory=list,
        description="What this draft proposes, one entry per stage rather than one block of "
                    "prose. Related to `construction_stages` by id, so a stage renamed since "
                    "the draft was saved still matches -- and a draft that describes a stage "
                    "somebody has since deleted says so.",
    )
    problems: List[str] = Field(
        default_factory=list,
        description="What would stop it being published, computed on read. **Reported, not "
                    "enforced** -- half-written is the normal state of a draft. Empty means it "
                    "can be published as it stands.",
    )
    created_at: Optional[str] = None
    updated_at: Optional[str] = None



class StageDraftDefinition(BaseModel):
    """One stage's proposed wording inside a draft."""

    stage_id: int = Field(description="The stage this sentence is about.")
    name: str = Field(description="That stage's name NOW, which a rename may have changed.")
    definition: str = Field(description="What the draft would say about it.")
    deleted: bool = Field(
        default=False,
        description="True when the stage is no longer live. The draft still describes it, "
                    "which is worth seeing before publishing that draft.",
    )

class VerdictRuleVersion(BaseModel):
    """One published verdict rule set."""

    version: int
    rule_set: Optional[Dict[str, Any]] = None
    author: str = ""
    note: str = ""
    active: bool = False
    published_at: Optional[str] = None


class VerdictRulesResponse(BaseModel):
    """The verdict rules in force, their history, and what a rule may say.

    `facts`, `operators`, `outcomes` and `families` are the vocabulary a rule is
    written in, so the console never hard-codes a list the service could change.
    `starting` is the rule set shipped in code, for "back to the start".
    """

    rule_set: Dict[str, Any]
    version: Optional[int] = Field(
        default=None, description="The live version. Null when the starting rules are in force.")
    starting: Dict[str, Any] = Field(default_factory=dict)
    versions: List[VerdictRuleVersion] = Field(default_factory=list)
    facts: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    operators: Dict[str, List[str]] = Field(default_factory=dict)
    outcomes: List[str] = Field(default_factory=list)
    families: List[str] = Field(default_factory=list)
    switched_off: List[str] = Field(
        default_factory=list,
        description="Rules switched on here that an environment setting switches off "
                    "(DEALER_MISMATCH_* at 0, SUSPECT_WITHOUT_CONSTRUCTION off).",
    )
    gap: str = Field(default="", description="Set when the stored rules could not be used.")
    saving: bool = True
    message: str = ""


class VerdictRuleTryResponse(BaseModel):
    """What a rule set would have changed, over verdicts already given. Costs nothing."""

    checked: int = 0
    changed: int = 0
    needs_judge: int = Field(
        default=0,
        description="Copies settled without the judge that this set would put to the judge "
                    "instead. Left as they were: what the judge would say was never asked.",
    )
    before: Dict[str, int] = Field(default_factory=dict)
    after: Dict[str, int] = Field(default_factory=dict)
    examples: List[Dict[str, Any]] = Field(default_factory=list)
    message: str = ""


class VerdictLogResponse(BaseModel):
    """The newest verdicts, each with its facts and the rules that fired."""

    items: List[Dict[str, Any]] = Field(default_factory=list)
    counts: Dict[str, int] = Field(default_factory=dict)
    saving: bool = True


class StageRulesResponse(BaseModel):
    """What each rung means, where that came from, and what it used to mean."""

    stages: List[str] = Field(
        default_factory=list,
        description="Every value the questionnaire may answer, in order: the ladder then the "
                    "off-ladder answers. Changed only by the stage edits, which rewrite the "
                    "definitions in the same publish.",
    )
    ladder: List[str] = Field(
        default_factory=list,
        description="The rungs that are POSITIONS in the sequence of works, earliest first. "
                    "These are orderable and comparable.",
    )
    off_ladder: List[str] = Field(
        default_factory=list,
        description="Answers that are real but carry no position -- `renovation` is work on a "
                    "building that already stands, `indeterminate` is the model saying it "
                    "cannot tell. Returned apart from `ladder` because drawing them as rungs "
                    "implies an order they do not have.",
    )
    default_body: str = Field(
        default="",
        description="The definitions in the code, which are what every read uses until "
                    "something is published and whenever the record database cannot be "
                    "reached.",
    )
    live_body: str = Field(
        default="",
        description="What the next photograph will actually be read under: the published "
                    "override if there is one, otherwise `default_body`. Returned beside it "
                    "because the difference is the thing being reviewed.",
    )
    active: Optional[StageRuleVersion] = Field(
        default=None,
        description="The version in force, or null when running on the code.",
    )
    versions: List[StageRuleVersion] = Field(
        default_factory=list, description="History, newest first. Any one can be activated."
    )
    drafts: List[StageRuleDraft] = Field(
        default_factory=list,
        description="Candidates saved and not published, most recently edited first. None of "
                    "them affects a reading.",
    )
    saving: bool = Field(
        default=True,
        description="False when no record database is configured, so no version can be kept "
                    "and every read uses the wording in the code.",
    )
    stage_rows: List["StageRow"] = Field(
        default_factory=list,
        description="Every stage there has ever been: the ladder in order, then the off-ladder "
                    "answers, then the deleted and retired ones. The ids are what an edit "
                    "addresses.",
    )
    warnings: List[str] = Field(
        default_factory=list,
        description="Things an edit did that are legal and worth a second look -- two live "
                    "stages with near-identical names, a role left with no live stage.",
    )
    message: str = ""


class StageRow(BaseModel):
    """One construction stage, live or not."""

    stage_id: int = Field(description="Stable for good. Never reused, never renumbered.")
    name: str = Field(description="The word the model answers with, under the ladder in force.")
    label: str = Field(description="The name for a person to read.")
    definition: str = Field(
        default="",
        description="What this stage looks like in a photograph -- the sentence the model is "
                    "given for it. Empty means the model is asked for the value and never told "
                    "what it means.",
    )
    kind: Optional[str] = Field(
        default=None,
        description="`ladder` for a position in the sequence of works, `off_ladder` for a real "
                    "answer with no position, null for a deleted or retired stage.",
    )
    position: Optional[int] = Field(default=None, description="0 is the first rung; null off it.")
    role: Optional[str] = Field(
        default=None,
        description="What the code hooks on: `start`, `terminal`, `roof_slab`, `renovation`, "
                    "`fallback`. Set by the seed and not editable.",
    )
    deleted: bool = Field(
        default=False,
        description="True when the stage is in no live list. Its findings still cite it.",
    )
    aliases: List[str] = Field(
        default_factory=list,
        description="Names this stage used to have. Old findings holding them resolve here.",
    )


StageRulesResponse.model_rebuild()
StageRuleDraft.model_rebuild()


class StageRulesDraftResponse(BaseModel):
    """One candidate, and what is wrong with it. Nothing is stored or live."""

    body: str = Field(default="", description="The candidate definitions.")
    problems: List[str] = Field(
        default_factory=list,
        description="Why this cannot be published as it stands -- a rung dropped, a rung "
                    "invented, or the answer cut off. Empty means publishable. The body is "
                    "returned either way, because editing it by hand is a fine next step.",
    )
    publishable: bool = False
    against: str = Field(
        default="",
        description="The body this was a revision OF. Pass it back as `against` to iterate "
                    "on the draft instead of starting again from what is published.",
    )
    model: str = ""
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    cost_usd: Optional[float] = Field(
        default=None,
        description="What the draft cost. Text only and no photograph, but about $0.0053 "
                    "measured -- roughly 1.9x a full 59-field read of a real photograph, "
                    "because the answer is a complete body and output bills at $2.50/M. The "
                    "larger expense is still the consequence: every photograph read "
                    "afterwards is $0.002828 under wording nobody has measured.",
    )
    seconds: Optional[float] = None


class IntakeChallenge(BaseModel):
    """One field executive's objection to one intake decision.

    The intake gate is the only decision in this service with no person in it.
    This is the record of somebody at the site disagreeing with it -- kept in
    `image_intake_challenges`, beside the verdict rather than on top of it. The
    refusal stands; what this creates is a queue of the cases a person says the
    rules got wrong, which is the only list they can honestly be re-fitted from.

    **It now also releases the photograph, and the verdict still stands.** That
    is not a contradiction: the row in `image_intake` is never rewritten, because
    it is the evidence the rules get re-fitted against, and a log of what people
    wanted rather than of what happened would be worth nothing to fit anything
    to. `released` and `released_at` are a separate pair of columns recording
    that the photograph was put into `image_ingest_queue` anyway -- ingested with
    the gate skipped, at the full $0.002828, on the word of somebody who was
    actually standing at the site. See INTAKE_CHALLENGE_RELEASES, which switches
    that half off and leaves the objection exactly as it used to be.
    """

    intake_id: str
    challenged: Optional[bool] = Field(
        default=None,
        description="**Null is not false.** Null means nobody has said anything; false "
                    "means an objection was filed and then withdrawn.",
    )
    challenger: Optional[str] = Field(
        default=None,
        description="A name the caller sent, not an authenticated identity.",
    )
    reason: Optional[str] = Field(
        default=None,
        description="Why the gate is wrong, in their own words. A button press cannot "
                    "correct a rule; this is what a re-fit reads.",
    )
    released: Optional[bool] = Field(
        default=None,
        description="Whether the objection put the photograph into `image_ingest_queue` in "
                    "spite of the refusal. **Null is not false.** Null means the question was "
                    "never reached -- an objection filed while INTAKE_CHALLENGE_RELEASES was "
                    "off, or one from before releases existed at all -- and false means a "
                    "release was attempted and could not be done, which for a refused upload "
                    "with no link and no kept original is the honest answer rather than a queue "
                    "row nothing could ever drain. It does not change `verdict` either way.",
    )
    released_at: Optional[str] = Field(
        default=None,
        description="When the photograph was queued, local time. Not the same instant as "
                    "`decided_at` on a row whose objection was filed before releases were "
                    "turned on.",
    )
    decided_at: Optional[str] = None


class IntakeChallengesResponse(BaseModel):
    """The objections queue, newest first."""

    challenges: List[IntakeChallenge] = Field(default_factory=list)
    total: int = Field(
        default=0, description="Objections standing, across the whole table."
    )
    saving: bool = Field(
        default=True,
        description="False when no record database is configured, so nothing can be "
                    "objected to and nothing is kept.",
    )


class IntakeRulesResponse(BaseModel):
    """The whole rule table, so a caller renders the refusals without copying them."""

    rules: List[IntakeRule] = Field(default_factory=list)
    enabled: bool = Field(description="False when INTAKE_ENABLED is off and the check never runs")
    model: str = Field(default="", description="The model the check is asked of")


class IntakeCheck(BaseModel):
    """One row of `image_intake`: one photograph, checked once, at the front door.

    **One row per CHECK, not per photograph.** A refused photograph is retaken
    and checked again, and the sequence of attempts is the thing a reupload flow
    reads -- so the same `image_id` can appear several times and that is the
    record working, not a duplicate.

    Accepts are here as well as refusals. Three of the rules are policy, and the
    only way to ask later whether one is set right is to hold the answers behind
    the photographs that passed.
    """

    intake_id: str
    image_id: str = ""
    checked_at: Optional[str] = None
    source_url: str = ""

    # --- who it belongs to, when the caller knew ------------------------------
    dh_id: Optional[int] = None
    dealer_id: str = ""
    post_user: str = ""

    # --- the verdict ----------------------------------------------------------
    status: Optional[str] = Field(
        default=None, description="`ok` when the check ran, `error` when it could not"
    )
    verdict: Optional[str] = Field(
        default=None,
        description="`accept` or `reupload`. Null when the check itself failed, which is "
                    "neither -- the photograph was not judged at all.",
    )
    reupload_required: Optional[bool] = None
    stage: Optional[str] = Field(
        default=None,
        description="Which layer decided: the free local look at the bytes, or the model.",
    )
    primary_reason: Optional[str] = Field(
        default=None, description="The rule that carried the refusal. Null on an accept."
    )
    reasons: List[str] = Field(
        default_factory=list, description="Every rule tripped, by its stable name"
    )

    # --- what the model answered, verbatim ------------------------------------
    legibility: Optional[str] = None
    frame_has_content: Optional[bool] = None
    shows_construction: Optional[bool] = None
    selfie_framing: Optional[str] = None
    building_framing: Optional[str] = None
    work_framing: Optional[str] = None
    confidence: Optional[float] = None
    intake_note: str = ""
    photo_description: str = Field(
        default="",
        description="What the photograph shows, in a few sentences: the summary written when "
                    "it was described (`image_scenes.summary`), on accepts and refusals alike, "
                    "where `intake_note` is written only on a refusal. Empty when the photograph "
                    "was never described -- refused by the free local look, or a failed check.",
    )

    # --- what the free local look measured, on passes too ---------------------
    quality_status: Optional[str] = None
    quality_reason: str = ""
    quality_blur: Optional[float] = None
    quality_brightness: Optional[float] = None
    quality_dark_fraction: Optional[float] = None
    quality_bright_fraction: Optional[float] = None
    quality_pixels: str = ""

    # --- provenance and what it cost ------------------------------------------
    dealer_name: Optional[str] = Field(
        default=None,
        description="The account's name from `dealer_master`, resolved for the page. "
                    "Null when the CRM could not be read or has no row for the number -- the number is on the row either way.",
    )
    dealer_place: Optional[str] = Field(
        default=None,
        description="Where the account is REGISTERED -- area, city and pin off "
                    "`dealer_master`, not where the photograph was taken. Null where "
                    "the account carries no address.",
    )
    visit_date: Optional[str] = Field(
        default=None,
        description="When the field user logged the visit, off `dealerhistory`. NOT "
                    "`checked_at`, which is when this service looked at the photograph -- "
                    "on a backfilled row those are months apart.",
    )
    intake_model: Optional[str] = None
    answer_temperature: Optional[float] = None
    truncated: Optional[bool] = None
    schema_problems: List[str] = Field(default_factory=list)
    vision_input_tokens: Optional[int] = None
    vision_output_tokens: Optional[int] = None
    vision_thought_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    cost_usd: Optional[float] = None
    message: str = ""
    has_photo: bool = Field(
        default=False,
        description="Whether a thumbnail was kept for this check, and so whether "
                    "`GET /intake/{intake_id}/photo` will answer. False for a check taken "
                    "before thumbnails were kept, with the setting off, or for bytes that "
                    "would not decode -- the row is still a complete record either way.",
    )

    # --- what the person at the site said about it --------------------------
    #
    # The intake gate is the one decision in this service with no human in it, so
    # this is the only way a person enters it. It sits BESIDE the verdict and does
    # not change it -- see `app/core/intake_challenge.py`.
    challenged: Optional[bool] = Field(
        default=None,
        description="Whether a field executive has objected to this refusal. **Null is not "
                    "false** -- null means nobody has said anything, and false means an "
                    "objection was filed and then withdrawn. It does not change `verdict`: "
                    "the refusal stands and this records the disagreement with it.",
    )
    challenger: Optional[str] = Field(
        default=None,
        description="Who says the refusal is wrong. A name the caller sent, not an "
                    "authenticated identity -- this service has no authentication.",
    )
    challenge_reason: Optional[str] = Field(
        default=None,
        description="Their own sentence about why the gate is wrong. The point of the row: a "
                    "button press cannot correct a rule, and this is what a re-fit reads.",
    )
    challenged_at: Optional[str] = Field(default=None)
    released: Optional[bool] = Field(
        default=None,
        description="Whether the objection released this photograph into `image_ingest_queue` "
                    "regardless of the refusal -- ingested with the gate skipped, because asking "
                    "the door a second time would refuse the very image the objection was about. "
                    "**Null is not false**: null means the question was never reached, which is "
                    "the answer for every check nobody has objected to and for objections filed "
                    "while INTAKE_CHALLENGE_RELEASES was off. False means a release was tried "
                    "and could not be done -- a refused upload with no link and no kept original "
                    "has no bytes left to ingest. `verdict` above is untouched in all three "
                    "cases and still says what the gate decided.",
    )
    released_at: Optional[str] = Field(
        default=None,
        description="When it was queued, local time. Null while `released` is null.",
    )
    queue_state: Optional[str] = Field(
        default=None,
        description="waiting, running, done or error, read off `image_ingest_queue` for this "
                    "photograph's `image_id`. Null when there is no queue row -- either nothing "
                    "was ever queued, or the row has been cleared -- which is a different fact "
                    "from `waiting` and must not render as one. Keyed by the photograph and not "
                    "by this check, so two checks of the same bytes report the same state, which "
                    "is correct: there is one queue row per photograph, ever.",
    )
    verdict_ahead: Optional[int] = Field(
        default=None,
        description="For a challenged photograph with a pending job in the step queues: how "
                    "many jobs of that step are waiting ahead of it. Null when it is not "
                    "challenged or has no pending job.",
    )

    # --- what happened to it after the door ---------------------------------
    #
    # Both read off `image_pipeline` and `image_reviews` for this photograph's
    # `image_id`, and both keyed by the PHOTOGRAPH rather than by this check --
    # same reasoning as `queue_state` above: there is one place in the pipeline
    # per photograph, ever, so two checks of the same bytes report the same one.
    #
    # Absent is not a decision. Both default to None and stay None where the
    # tables are switched off, where no record database is configured, and for
    # every check taken before the pipeline state existed. A screen must render a
    # null as "not known" and never as a state or a clean review.
    review_state: Optional[str] = Field(
        default=None,
        description="Where this photograph now sits in the pipeline: `rejected_local`, "
                    "`described`, `held`, `released`, `queued_fraud`, `in_review`, `cleared`, "
                    "`closed` or `staged` -- the vocabulary defined in "
                    "app/core/pipeline_record.py. It is the answer to the question a refusal "
                    "on this page cannot answer on its own: whether the photograph is still "
                    "waiting for a retake (`held`), was argued through (`released`, then "
                    "`in_review`), or has already become a floor reading (`staged`). Null "
                    "when there is no pipeline row, which is a different fact from any of the "
                    "nine states and must not render as one.",
    )
    review_reason: Optional[str] = Field(
        default=None,
        description="Why head office is looking at this photograph, when it is: the reason "
                    "off `image_reviews`, joined with '; ' where there is more than one. "
                    "Two grounds and only two -- `challenge` for a photograph somebody "
                    "objected their way past this refusal with, `fraud` for one the fraud "
                    "check flagged -- and `challenge; fraud` when both apply, which is "
                    "normal. Not the fraud KIND: the model's own word lives on "
                    "`image_comparisons`. Null when no review was ever opened, which is the "
                    "ordinary case "
                    "and is not the same as a review that found nothing: a review that "
                    "cleared the photograph still carries the reason it was opened for.",
    )


class IntakeChecksResponse(BaseModel):
    """A page of intake checks, newest first."""

    checks: List[IntakeCheck] = Field(default_factory=list)
    total: int = Field(default=0, description="Checks matching the filter, not on this page")
    verdict_mix: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="How many checks reached each verdict. A check that never reached one "
                    "groups under `error` -- neither accepted nor refused.",
    )
    reason_mix: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="How often each rule was the PRIMARY reason for a refusal, commonest "
                    "first. This is the number that says whether a policy rule is set right.",
    )
    state_mix: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="The states the checked dealers are registered in, commonest first: "
                    "`state_id`, a `label` and how many `dealers`. What the state dropdown "
                    "is built from -- only states actually represented. `label` is derived "
                    "from PIN codes (there is no state table on that connection); "
                    "`state_id` is exact and is what the filter uses.",
    )
    recent_dealers: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="The ten dealers checked most recently, newest first, each with its "
                    "`dealer_id` and `dealer_name`. What the search box offers before "
                    "anything is typed. Grouped by account, so ten slots are ten dealers "
                    "rather than one dealer's ten most recent checks.",
    )
    limit: int = 0
    offset: int = 0
    verdict: Optional[str] = None
    status: Optional[str] = None
    reason: Optional[str] = None
    dealer_id: Optional[str] = None
    state: Optional[List[int]] = Field(
        default=None, description="The state filter this page was read with, echoed back"
    )
    since: Optional[str] = None
    enabled: bool = Field(
        default=True, description="False when INTAKE_ENABLED is off, so nothing new is written"
    )
    saving: bool = Field(
        default=True,
        description="Whether a record database is configured. False means checks still run "
                    "and nothing is kept, so this list is empty for that reason and not "
                    "because no photograph was ever refused.",
    )
    message: str = ""


class IntakeAnswerModel(BaseModel):
    """What the intake questionnaire said, verbatim.

    Separate from the verdict on purpose: these are observations, the verdict is
    what the service decided to do about them, and a rule switched off changes
    the second without changing the first.
    """

    legibility: Optional[str] = Field(default=None, description="clear, soft, blurred, unreadable")
    frame_has_content: Optional[bool] = None
    shows_construction: Optional[bool] = None
    selfie_framing: Optional[str] = Field(
        default=None, description="not_a_selfie, people_in_frame, selfie. people_in_frame is "
                                  "acceptable -- workers on a site are normal."
    )
    building_framing: Optional[str] = Field(
        default=None, description="whole_building, top_cut_off, base_cut_off, "
                                  "top_and_base_cut_off, close_up_detail, "
                                  "groundworks_no_building_yet, no_building. "
                                  "groundworks_no_building_yet is work started with "
                                  "nothing standing yet, and it is acceptable -- there "
                                  "is no building there to frame."
    )
    work_framing: Optional[str] = Field(
        default=None, description="site_view, part_of_the_work, one_detail_only. Asked "
                                  "separately from building_framing: whether enough of "
                                  "the WORK is in frame to say what stage it has "
                                  "reached. part_of_the_work is acceptable -- an "
                                  "ordinary close-in field photograph."
    )
    confidence: Optional[float] = None
    intake_note: Optional[str] = None


class VisitPhotoSaved(BaseModel):
    """The word that a visit's photograph is in the CRM:
    `POST /api/v1/intake/visit/{dh_id}`, sent once `createFollowUp_v4` succeeded --
    by the node service inside it, or by the Retail CRM app as a fallback. The
    check waits up to `VISIT_CHECK_WAIT_S` (12 s) before answering `checking`,
    counted after the CRM read and queueing; a check held by the same IHB or
    employee waits within that budget."""

    photo_saved: bool = Field(
        description="true once createFollowUp_v4 has put the photograph on the visit")


class VisitPhotoCheck(BaseModel):
    """What became of one CRM visit's photograph: `GET /api/v1/intake/visit/{dh_id}`.

    For the Retail CRM app, which files the visit through the CRM and is never
    sent the check's own answer. See `app/core/visit_check.py`.
    """

    dh_id: int
    state: str = Field(description="`not_seen`, `checking`, `accepted`, `refused` or `failed`")
    ahead: Optional[int] = Field(
        default=None, description="Intake jobs queued before this visit's, while `checking`"
    )
    message: str = ""
    reasons: List[IntakeReason] = Field(
        default_factory=list,
        description="On a refusal, every rule the photo tripped with the sentence for the field officer",
    )
    check: Optional[IntakeCheck] = Field(
        default=None,
        description="The check itself: `intake_id` (what a challenge is addressed to), the photo's "
                    "`source_url`, the model's answers and any challenge. Null until there is one.",
    )


class ReuploadInfo(BaseModel):
    """Where a visit stands on retaking a refused photo. Advisory: we cannot stop a refile."""

    is_reupload: bool = Field(description="This photo is not the visit's first")
    used: int = Field(description="Reuploads already made")
    max: int = Field(description="Reuploads allowed per visit")
    remaining: int
    deadline: Optional[str] = Field(
        default=None, description="First refusal plus the window, `YYYY-MM-DD HH:MM:SS`; null if never refused")
    allowed: bool = Field(description="Refused, attempts left and before the deadline: offer the retake")


class MyPhoto(BaseModel):
    """One submitted photograph in `GET /api/v1/intake/mine`: only what the app's list shows."""

    dh_id: int
    state: str = Field(description="`checking`, `accepted`, `refused` or `failed`")
    ahead: Optional[int] = Field(default=None, description="Photos queued before this one, while `checking`")
    submitted_at: Optional[str] = Field(default=None, description="When it was queued, else when it was checked")
    photo_url: Optional[str] = Field(
        default=None,
        description="Our `/api/v1/intake/{intake_id}/photo` when a copy is kept, else the CRM link",
    )
    reasons: List[IntakeReason] = Field(default_factory=list, description="Only when refused")
    intake_id: Optional[str] = Field(default=None, description="What a challenge is addressed to; null until checked")
    challenged: Optional[bool] = Field(default=None, description="Whether the refusal has been objected to")
    reupload: Optional[ReuploadInfo] = None


class PreviousAttempt(BaseModel):
    """The visit and its last attempt, for pre-filling the reupload screen."""

    dh_id: int
    attempt: int = Field(description="Photos filed on this visit so far")
    dealer_id: Optional[str] = None
    dealer_name: Optional[str] = None
    visit_date: Optional[str] = None
    location: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    remarks: Optional[str] = None
    photo_url: Optional[str] = Field(default=None, description="The last refused photo; null before any refusal")
    reasons: List[IntakeReason] = Field(default_factory=list)
    reupload: ReuploadInfo


class MyPhotosResponse(BaseModel):
    items: List[MyPhoto] = Field(default_factory=list)


class IntakeResponse(BaseModel):
    """Whether this photograph may enter the pipeline, and why not if not."""

    status: str = Field(
        description="ok: a verdict was reached. error: the check could not run, and "
                    "`verdict` is null -- whether that blocks the upload is the caller's "
                    "policy, not this service's. disabled: INTAKE_ENABLED is off."
    )
    verdict: Optional[str] = Field(
        default=None, description="accept or reupload. Null unless status is ok."
    )
    reupload_required: bool = Field(
        default=False,
        description="True only for a verdict of reupload. A check that errored does not "
                    "set this: it requires somebody to decide, not a reshoot.",
    )
    reasons: List[IntakeReason] = Field(
        default_factory=list,
        description="Every rule tripped, in table order. Empty on accept. A terminal rule "
                    "is reported alone.",
    )
    primary_reason: Optional[str] = Field(
        default=None, description="The first rule name in `reasons`, for a caller that wants one"
    )
    stage: str = Field(
        default="model",
        description="local: the free local look decided it and nothing was spent. model: one "
                    "call was made. disabled: neither ran.",
    )
    answer: Optional[IntakeAnswerModel] = Field(
        default=None, description="The questionnaire's own answers. Null when nothing was asked."
    )
    note: Optional[str] = Field(
        default=None, description="The model's one sentence about what is wrong with the picture"
    )
    confidence: Optional[float] = None
    quality: Dict[str, Any] = Field(
        default_factory=dict,
        description="What the free local look measured -- blur, brightness, pixels. Recorded on "
                    "passes too, so a threshold can be re-fitted against the images that got "
                    "through and not only the ones that did not.",
    )
    model: str = ""
    truncated: bool = False
    schema_problems: List[str] = Field(
        default_factory=list,
        description="Fields the answer got wrong. Recorded, never fatal.",
    )
    message: Optional[str] = Field(
        default=None, description="Why the check errored, or which local measurement refused it"
    )
    image_id: Optional[str] = Field(
        default=None, description="The content hash of the bytes checked, so a verdict can be "
                                  "joined to an image that is ingested later"
    )
    source_url: Optional[str] = Field(default=None, description="Set when the check ran on a link")
    usage: UsageReport = Field(default_factory=UsageReport)


# --- The ingest queue ---------------------------------------------------------
#
# The second phase. `POST /main/ingest` answers as soon as the front door has
# decided and leaves the embed and the fifty-eight-field probe to one sequential
# background worker draining `image_ingest_queue` in `queued_at` order -- see
# INGEST_DEFER for why, and app/core/ingest_queue.py for the table.
#
# These three models are the queue seen from outside: one row, a page of rows,
# and what one hand-driven drain did. Nothing here is a source of truth; the
# table is, and every field below is copied off it.


class IngestQueueItem(BaseModel):
    """One photograph waiting for its embed and its probe.

    **One row per PHOTOGRAPH, ever, not one per arrival.** The table is keyed on
    `image_id` -- a hash of the bytes -- so the same picture filed under a second
    link, or objected to twice, updates the row it already has rather than
    queueing a second copy of the same work. That is deliberate and it is also
    why `intake_id` on a row can be the id of the LATEST check that put it here
    rather than the first: one photograph, one place in the line.

    Two columns of the table are deliberately not surfaced. `meta` is the
    caller's own metadata carried through to the ingest verbatim, which is the
    caller's business and not a screen's, and `want_scene` is an instruction to
    the worker rather than a fact about the photograph -- NULL there means "follow
    the setting", and rendering that as `false` would read as a decision nobody
    made.
    """

    image_id: str = ""
    intake_id: str = Field(
        default="",
        description="The intake check this row came from, or '' when it came from somewhere "
                    "with no check behind it. Stored `CHAR(64)`, which PostgreSQL blank-pads on "
                    "read, so an absent one comes back as sixty-four spaces and is stripped to "
                    "'' before it reaches here -- test it for emptiness, never for truthiness "
                    "against the raw column.",
    )
    source_url: str = Field(
        default="",
        description="Where the worker will fetch the bytes from. Empty for a photograph that "
                    "arrived as an upload, whose only copy is the original kept in "
                    "`image_intake_photos` -- which is what makes a released refusal ingestable "
                    "at all, and why a release with neither is refused outright rather than "
                    "queued.",
    )
    mime_type: str = Field(
        default="",
        description="What the bytes were when they arrived, so the worker need not sniff them "
                    "again. Empty where nothing recorded it.",
    )
    queued_at: Optional[str] = Field(
        default=None,
        description="When it joined the line, local time, and the ONLY thing that decides the "
                    "order it is drained in. Null where the timestamp write failed -- the row is "
                    "still drained, sorted first rather than stranded last.",
    )
    released_by: str = Field(
        default="",
        description="What put it here: '' for the ordinary front door, `challenge` for a "
                    "photograph a field executive objected their way past. The distinction is "
                    "worth keeping because the second kind cost a full ingest on a human's word "
                    "against a refusal, and how often that turns out well is the question "
                    "INTAKE_CHALLENGE_RELEASES will eventually be judged on.",
    )
    state: str = Field(
        default="waiting",
        description="waiting, running, done or error. `error` is where a row rests after "
                    "INGEST_QUEUE_MAX_ATTEMPTS claims have not managed it; the row is kept, not "
                    "deleted, because a photograph nothing could ingest is precisely the thing "
                    "somebody has to be able to find.",
    )
    attempts: int = Field(
        default=0,
        description="How many times this row has been claimed. What separates a link S3 refused "
                    "for a second from bytes that will never decode.",
    )
    started_at: Optional[str] = Field(
        default=None, description="When the current or last claim began. Null before the first."
    )
    finished_at: Optional[str] = Field(
        default=None, description="When it finished, whichever way it went. Null while it is "
                                  "waiting or running."
    )
    message: str = Field(
        default="",
        description="Why it errored, in the worker's words. Empty on a row that has not failed.",
    )


class IngestQueueResponse(BaseModel):
    """A page of the queue, and how deep it is behind the page.

    The page is for looking at; `depth`, `counts` and `oldest` are the three
    numbers that actually say whether the second phase is keeping up, and they
    are computed over the WHOLE table rather than over `items`, so a filter or a
    small `limit` cannot make a backlog look shallow.
    """

    items: List[IngestQueueItem] = Field(default_factory=list)
    total: int = Field(
        default=0, description="Rows matching the filter, not rows on this page"
    )
    counts: Dict[str, int] = Field(
        default_factory=dict,
        description="How many rows are in each state, across the whole table -- waiting, "
                    "running, done, error. The one thing to read first: `error` climbing while "
                    "`waiting` stays flat is a queue that is busy failing.",
    )
    depth: int = Field(
        default=0,
        description="Rows still to do -- waiting plus running, whatever the filter on this page "
                    "was. At one image at a time and 20 to 60 seconds an image, this multiplied "
                    "out is how long the back of the line is waiting.",
    )
    oldest: Optional[str] = Field(
        default=None,
        description="The `queued_at` of the oldest row still to do. Null when there is nothing "
                    "outstanding, which is the queue caught up rather than the queue broken -- "
                    "and an `oldest` that stops moving while `depth` stays put is how a dead "
                    "worker looks from here.",
    )
    limit: int = 0
    offset: int = 0
    state: Optional[str] = Field(
        default=None, description="The state filter this page was read with, echoed back"
    )
    running: bool = Field(
        default=False,
        description="Whether the drainer is actually alive in this process. False with a "
                    "non-zero `depth` is the failure this field exists to make visible: rows "
                    "arriving and nothing draining them, which from the queue alone is "
                    "indistinguishable from a queue that is merely busy. The worker starts and "
                    "stops with the auto watcher, so this follows that switch.",
    )
    saving: bool = Field(
        default=True,
        description="Whether a record database is configured. False means there is no queue "
                    "table at all, so this list is empty for that reason and not because "
                    "nothing was ever queued -- and INGEST_DEFER has nowhere to defer to.",
    )


class IngestQueueDrained(BaseModel):
    """What one hand-driven drain got through.

    The worker normally does this on its own and nobody asks. This is the answer
    when somebody asks anyway -- after a restart left rows behind, or to watch one
    photograph go through while the drainer is off.
    """

    drained: int = Field(
        default=0, description="Rows claimed and carried to an end, successful or not"
    )
    succeeded: int = Field(default=0, description="Rows that ingested")
    failed: int = Field(
        default=0,
        description="Rows that errored. A row that has not yet used up "
                    "INGEST_QUEUE_MAX_ATTEMPTS is counted here and still left claimable, so a "
                    "failure now is not necessarily a failure for good.",
    )
    skipped: int = Field(
        default=0,
        description="Rows passed over without being charged an attempt -- past their attempt "
                    "ceiling, or with neither a link nor a kept original to read bytes from. "
                    "Deliberately not counted as failures: nothing was tried and nothing was "
                    "spent.",
    )
    remaining: int = Field(
        default=0, description="Rows still waiting or running when this drain stopped"
    )
    message: str = ""


# --- Head office review, and the pipeline state -------------------------------


class ReviewItem(BaseModel):
    """One photograph waiting on, or already decided by, head office.

    One row of `image_reviews`. Two quite different things open a row here and
    the table deliberately does not distinguish them by a kind column, because
    what a reviewer has to do about them is the same: look at the photograph and
    say yes or no.

      * **A fraud finding.** Gate 3 flagged the pair, so a person decides whether
        the flag stands before the photograph is allowed to become a permanent
        floor reading.
      * **A challenge that was released.** The field executive objected to the
        door's refusal and the photograph went through anyway. It reaches here
        WHATEVER gate 3 concluded -- a clean fraud check is evidence for the
        reviewer, not a substitute for one -- because a challenge is the single
        place in this service where the party being checked overrules the check,
        and it costs a sentence and a button to file. See
        REVIEW_REQUIRED_FOR_CHALLENGE.

    **Keyed on `image_id`, and that is the whole reason this table exists rather
    than `image_approvals`.** An approval is keyed on `comparison_id`, and a
    photograph that reaches head office because it was challenged may have no
    comparison at all: a dealer with no neighbours in the corpus produces no
    pair, and so no id to approve. The photograph is the one identity every gate
    of this pipeline shares. `image_approvals` keeps existing and keeps its
    meaning -- one reviewer's tick or cross on one PAIR -- and the two are not
    the same decision written twice.

    The seven fields after `decided_at` are copied from `image_comparisons`,
    `image_intake` and the CRM at read time and are NOT columns of
    `image_reviews`. They are here so a queue is usable without a second call
    per row: a reviewer opening a list of forty needs to see whose photograph it
    is and what was said about it, and forty follow-up requests to find out is
    the failure this saves. Any of them can be null, and a null is "the row it
    would have come from is not there", never a decision.
    """

    image_id: str = ""
    subject: str = ""
    source_url: str = ""
    dh_id: Optional[int] = None
    visit_date: Optional[str] = None
    reason: List[str] = Field(
        default_factory=list,
        description="Why this row was opened. Exactly two grounds are defined, in "
                    "`app/core/review_record.REASONS`: `challenge`, meaning the door "
                    "refused this photograph and the person at the site objected their way "
                    "past it, and `fraud`, meaning the fraud check flagged it. BOTH is "
                    "normal and is why this is a list -- a photograph challenged through "
                    "and then flagged carries both, they are independent reasons to look "
                    "at it, and opening a second time widens the list rather than replacing "
                    "it. Stored as ONE text column joined with '; ' and split back out "
                    "here. It is NOT the fraud kind: that word is the model's and lives on "
                    "`image_comparisons`, and copying it here would make the per-ground "
                    "counts unbounded. Empty on a row opened by something that recorded no "
                    "reason, which is a gap in the writer rather than a row with nothing "
                    "wrong.",
    )
    comparison_id: str = Field(
        default="",
        description="The pair whose finding opened this row, or '' for a row opened by a "
                    "release with no pair behind it -- which is the case this table exists "
                    "for. Stored `CHAR(64)`, which PostgreSQL blank-pads on read, so an "
                    "absent one arrives as sixty-four spaces and is stripped to '' before "
                    "it reaches here: test it for emptiness, never for truthiness against "
                    "the raw column.",
    )
    intake_id: str = Field(
        default="",
        description="The intake check behind this row -- the refusal that was challenged, or "
                    "the accept the photograph came in on. '' where nothing was recorded. "
                    "Blank-padded `CHAR(64)` like `comparison_id` above.",
    )
    opened_at: Optional[str] = Field(
        default=None,
        description="When the row was opened, local time, and the only thing that orders the "
                    "queue. Null where the timestamp write failed -- the row still stands and "
                    "sorts first rather than being stranded last.",
    )
    decision: Optional[bool] = Field(
        default=None,
        description="**Null is not false.** Null means nobody has decided yet and the row is "
                    "still work; true means head office let the photograph through to a stage "
                    "reading; false means it upheld the flag and the photograph is closed. "
                    "Three states, because 'not looked at' and 'looked at and rejected' are "
                    "the two facts a queue exists to keep apart.",
    )
    reviewer: str = Field(
        default="",
        description="Who decided. A name the caller sent, not an authenticated identity -- "
                    "this service has no authentication and does not pretend to. Empty while "
                    "`decision` is null.",
    )
    note: str = Field(
        default="",
        description="What they said about it, in their own words. The point of the row on a "
                    "rejection: 'no' with no sentence behind it cannot be argued with later, "
                    "and cannot be fitted against either.",
    )
    decided_at: Optional[str] = Field(
        default=None,
        description="When the decision was recorded, local time. Null while it is undecided.",
    )

    # --- copied in for the screen, not columns of this table ------------------
    dealer_id: str = Field(
        default="",
        description="Whose site it is, off the arrival row. Empty where the photograph came "
                    "in with no account on it, which happens on an upload and is not the "
                    "same as an unknown account.",
    )
    dealer_name: Optional[str] = Field(
        default=None,
        description="The account's name from `dealer_master`, resolved for the page. Null "
                    "when the CRM could not be read or holds no row for the number -- the "
                    "number is on the row either way.",
    )
    verdict: Optional[str] = Field(
        default=None,
        description="What gate 3 concluded about the pair: same_photo, same_place, close, "
                    "different or not_comparable. Null on a row with no comparison behind it "
                    "-- a challenge released with no neighbours to compare against -- which "
                    "is not `different` and must not render as one.",
    )
    fraud_kind: Optional[str] = Field(
        default=None,
        description="reused_photograph, photographed_off_a_screen, wrong_place, wrong_time, "
                    "staged_or_unrelated or several. Null when nothing was found, and also "
                    "null when nothing was ever judged -- the difference is in `verdict`.",
    )
    cosine: Optional[float] = Field(
        default=None,
        description="The image similarity the pair scored, 0 to 1, so the queue can be read "
                    "worst-first without opening each row. Null where there is no pair. It is "
                    "the raw number and not a percentage: the screen rounds it, the API does "
                    "not.",
    )
    rules: List[str] = Field(
        default_factory=list,
        description="The names of the verdict rules that fired on this photograph, from its "
                    "latest logged verdict (`image_verdicts`). Empty when it was never judged.",
    )
    judge_reason: str = Field(
        default="",
        description="Why the verdict said what it said: the reason of the first flagging rule "
                    "in the latest logged verdict, which carries the judge's own words when the "
                    "judge raised it. Named apart from `reason`, which is the list of grounds "
                    "this review was opened on. Empty when it was never judged.",
    )
    primary_reason: Optional[str] = Field(
        default=None,
        description="The intake rule that carried the refusal this challenge was against. "
                    "Null on a row opened by a fraud finding rather than a release, and null "
                    "on an accept -- what a reviewer needs to see beside a released "
                    "photograph is which door rule the person at the site says was wrong.",
    )
    has_photo: bool = Field(
        default=False,
        description="Whether a thumbnail was kept for the intake check behind this row, and "
                    "so whether `GET /intake/{intake_id}/photo` will answer. False on a row "
                    "with no `intake_id`, on a check taken before thumbnails were kept, and "
                    "with INTAKE_PHOTO_ENABLED off -- the review is still a complete record "
                    "either way, but a reviewer asked to decide with no picture should be "
                    "told that is why.",
    )
    tamper: Optional[TamperSummary] = Field(
        default=None,
        description="The newest tamper check on this photograph, when one was made. It is "
                    "what stands behind a `tamper` ground in `reason`.",
    )


class ReviewQueueResponse(BaseModel):
    """A page of the head office queue, and how deep it is behind the page.

    `counts`, `depth` and `oldest` are computed over the WHOLE table and not over
    `items`, deliberately, so a filter or a small `limit` cannot make a backlog
    look shallow. They are the three numbers that say whether anybody is actually
    working this queue, which is the question the pipeline now depends on an
    answer to: an undecided row holds a photograph out of `floor_readings` for as
    long as it sits there.
    """

    items: List[ReviewItem] = Field(default_factory=list)
    total: int = Field(
        default=0, description="Rows matching the filter, not rows on this page"
    )
    counts: Dict[str, int] = Field(
        default_factory=dict,
        description="How many rows are undecided, approved and rejected, across the whole "
                    "table. Undecided is the one to read first, and it is counted from a NULL "
                    "`decision` rather than from an absent row -- a row exists as soon as "
                    "something opened it.",
    )
    depth: int = Field(
        default=0,
        description="Rows still undecided, whatever the filter on this page was. Every one of "
                    "them is a photograph that has passed everything the machine can decide "
                    "and is waiting on a person, so this number is a queue of people's work "
                    "and not of the service's.",
    )
    oldest: Optional[str] = Field(
        default=None,
        description="The `opened_at` of the oldest undecided row. Null when nothing is "
                    "outstanding, which is the queue caught up rather than the queue broken. "
                    "An `oldest` that stops moving while `depth` stays put is how an "
                    "abandoned queue looks from here, and it is the only way this service can "
                    "see that nobody is reviewing.",
    )
    limit: int = 0
    offset: int = 0
    reason: Optional[str] = Field(
        default=None,
        description="The reason filter this page was read with, echoed back. Matched against "
                    "the entries of `reason`, not against the joined column, so asking for "
                    "one reason does not depend on where in the list it was written.",
    )
    saving: bool = Field(
        default=True,
        description="Whether a record database is configured. False means there is no review "
                    "table at all, so this list is empty for that reason and not because "
                    "nothing was ever flagged -- and REVIEW_QUEUE_ENABLED has nowhere to open "
                    "a row.",
    )


class ReviewDecision(BaseModel):
    """What head office decided about one photograph: the POST body.

    Three fields and no `image_id`, because the photograph is in the path. It is
    the smallest body this decision can honestly be, and `note` is the reason it
    is not two: a rejection closes a photograph for good -- gate 4 is the end of
    the line and nothing downstream reopens it -- and a `no` with no sentence
    behind it cannot be argued with by the field executive it lands on, nor
    fitted against later by anybody re-examining the rules.
    """

    subject: str = ""
    approved: bool = Field(
        description="True lets the photograph through to a stage reading; false upholds the "
                    "flag and closes it. Required and not optional: this endpoint exists to "
                    "record a decision, and a body that omitted it would be asking to open a "
                    "row that is already open.",
    )
    reviewer: str = Field(
        default="",
        description="Deprecated client label, accepted for compatibility. The recorded reviewer "
                    "is always the verified CAS username.",
    )
    note: str = Field(
        default="",
        description="Why, in their own words. Empty is allowed and on a rejection it is the "
                    "thing to chase: see the class docstring.",
    )


class PipelineItem(BaseModel):
    """Where one photograph has got to, and how long it has been there.

    One row of `image_pipeline`, keyed on `image_id` -- one row per photograph,
    ever, updated in place as it moves. It is DERIVED: every state here could in
    principle be recovered by joining `image_intake`,
    `image_intake_challenges`, `image_ingest_queue`, `image_comparisons`,
    `image_reviews` and `floor_readings`. It is kept anyway for two reasons.
    First, app/core/workflow_build.py exists because that join was being done in
    the browser and kept stitching rows from four different photographs into one
    plausible-looking run. Second, and this one is not a convenience: with
    INGEST_PROBE_BEFORE_GATE on, a refused photograph HAS a vector, so the vector
    store can no longer answer "is this one past the door" -- and `state` is what
    answers it instead. A photograph at `held` comes back refused from its stored
    verdict and spends nothing.

    The state vocabulary is defined once, in app/core/pipeline_record.py, as
    module constants and a STATES tuple in pipeline order. Nothing here spells
    the strings again, and neither should a screen: a state name typed twice is a
    funnel that silently loses a column.
    """

    image_id: str = ""
    state: str = Field(
        default="",
        description="One of, in pipeline order: `rejected_local` (gate 0 -- unreadable bytes, "
                    "and it never cost anything), `described` (gate 1 -- vector and "
                    "questionnaire stored, the door has not ruled yet), `held` (gate 2 -- "
                    "refused, waiting for a reupload or a challenge), `released` (gate 2 -- "
                    "challenged through, and bound for head office whatever gate 3 says), "
                    "`queued_fraud` (gate 2 -- accepted, waiting for the drainer), "
                    "`in_review` (gate 3 or 4 -- on the head office queue), `cleared` "
                    "(through, and eligible for a stage reading), `closed` (gate 4 -- head "
                    "office upheld the flag, end of the line), `staged` (gate 5 -- a floor "
                    "reading exists). Empty only on a row written before the state could be "
                    "determined, which is a writer failing rather than a tenth state.",
    )
    entered_at: Optional[str] = Field(
        default=None,
        description="When it entered THIS state, local time -- not when the photograph "
                    "arrived. It is overwritten on every move, deliberately: this table "
                    "answers 'where is it and for how long', and the history of how it got "
                    "there is in the six tables the state is derived from. Null where the "
                    "timestamp write failed.",
    )
    seconds_in_state: Optional[float] = Field(
        default=None,
        description="How long it has been sitting in `state`, computed at read time from "
                    "`entered_at` against the clock now, and not a column. This is the number "
                    "a stuck pipeline shows up in: a `queued_fraud` row hours old means the "
                    "drainer is not running, and a `described` row hours old means the door "
                    "was never asked. Null when `entered_at` is null, because an unknown "
                    "start is not an age of zero.",
    )
    source_url: str = Field(
        default="",
        description="Where the bytes came from. Empty for a photograph that arrived as an "
                    "upload, whose only copy is the original kept in `image_intake_photos` -- "
                    "which is what makes a released refusal ingestable at all.",
    )
    dealer_id: str = Field(
        default="",
        description="Whose site it is. Empty where the arrival carried no account, which is "
                    "not the same as an account nobody recognises.",
    )
    dealer_name: Optional[str] = Field(
        default=None,
        description="The account's name from `dealer_master`, resolved for the page and not "
                    "stored. Null when the CRM could not be read or holds no row for the "
                    "number.",
    )
    dh_id: Optional[int] = Field(
        default=None,
        description="The `dealerhistory` row this photograph was filed against, when it came "
                    "from there. Null for an upload and for anything the visit database could "
                    "not be reconciled with.",
    )
    post_user: str = Field(
        default="",
        description="The field user who filed it, off the arrival row. Not an authenticated "
                    "identity either -- it is what the CRM recorded.",
    )
    released: Optional[bool] = Field(
        default=None,
        description="Whether a challenge released this photograph past a refusal. **Null is "
                    "not false**: null means the question was never reached, which is the "
                    "answer for every photograph nobody objected to. True is the flag that "
                    "sends it to head office whatever gate 3 concluded, and it stays true "
                    "after the review -- `state` moves, this does not, because how a "
                    "photograph got in is a permanent fact about it.",
    )
    last_error: str = Field(
        default="",
        description="What went wrong the last time something tried to move this row on, in "
                    "the writer's words. Empty on a row that has not failed. It is kept beside "
                    "the state rather than replacing it, so a photograph that failed and was "
                    "retried successfully still says where it is and also says what happened "
                    "-- a cleared error that erased its own message is how a recurring "
                    "failure hides.",
    )
    tamper: Optional[TamperSummary] = Field(
        default=None,
        description="The newest tamper check on this photograph, when one was made.",
    )


class PipelineResponse(BaseModel):
    """A page of the pipeline, and the funnel behind it.

    `counts` is the point of this response and `items` is the detail under it.
    The funnel is computed over the WHOLE table and not over the page, so a
    filter cannot make a stall look like an empty pipeline.
    """

    items: List[PipelineItem] = Field(default_factory=list)
    total: int = Field(
        default=0, description="Rows matching the filter, not rows on this page"
    )
    counts: Dict[str, int] = Field(
        default_factory=dict,
        description="**The funnel**: how many photographs are sitting in each state, keyed by "
                    "the state names in pipeline order. Read it as a shape rather than as nine "
                    "numbers -- `described` piling up is a door that is not being asked, "
                    "`queued_fraud` piling up is a drainer that is not running, `in_review` "
                    "piling up is a queue nobody is working, and `held` piling up is the gate "
                    "doing its job or refusing too much, which only the reason mix on the "
                    "intake log can tell apart. A state with nothing in it is present with a "
                    "zero rather than absent, because a missing key renders as a hole in the "
                    "funnel and a zero renders as an empty stage.",
    )
    limit: int = 0
    offset: int = 0
    state: Optional[str] = Field(
        default=None, description="The state filter this page was read with, echoed back"
    )
    dealer_id: Optional[str] = Field(
        default=None, description="The account filter this page was read with, echoed back"
    )
    saving: bool = Field(
        default=True,
        description="Whether a record database is configured. False means there is no state "
                    "table, so this list is empty for that reason and not because nothing has "
                    "been ingested -- and it also means PIPELINE_STATE_ENABLED has nowhere to "
                    "write, which with INGEST_PROBE_BEFORE_GATE on is the configuration that "
                    "lets a refused photograph be laundered into an accept by a second POST. "
                    "False here is a warning about the install, not just an empty page.",
    )


# --- Floor Stage Detection ----------------------------------------------------


class FloorStageItem(BaseModel):
    """The construction stage of one floor."""

    floor_index: int = Field(
        description="0 for ground floor, 1 for 1st floor above ground, -1 for basement",
    )
    stage: str = Field(description="The construction stage ladder rung for this floor")
    work_complete: bool = Field(
        default=False,
        description="True only when this floor looks finished with no outstanding work",
    )
    evidence: Optional[str] = Field(
        default=None,
        description="Visible cues that put this floor at this stage",
    )


class TmtForecast(BaseModel):
    """How much TMT a site still needs, given what the photographs show.

    Worked out in `app/core/tmt.py` from two numbers the IHB project creation
    supplies -- the plot area and the planned floor count -- and one the
    photographs supply: which milestone the build has reached.

    **`known=False` is not a zero.** No plot area, no floor count, or a rung
    that carries no requirement (`renovation`, `indeterminate`) all produce it,
    and `why` is the sentence to show. "Nothing left to order" and "we cannot
    tell" must never look the same to a dealer.

    **The percentages are exact.** The specification's own table rounds to the
    nearest 2.5 points -- it quotes 80% where 2.5 of 12.25 MT is spent, which is
    79.6% -- so a figure here can sit up to half a point off that table without
    either being wrong.
    """

    known: bool = False
    why: str = Field(
        default="", description="Why no figure could be produced. Empty when `known`."
    )
    area_sqft: Optional[float] = Field(
        default=None, description="Plot area from the project's `areaSQFT`."
    )
    floors: Optional[int] = Field(
        default=None, description="Planned floors, counting the ground floor."
    )
    group: Optional[str] = Field(
        default=None,
        description="Which requirement group the rung falls in: `foundation`, `column`, "
                    "`roof`, or `done` once the topmost slab is cast.",
    )
    milestone: str = Field(
        default="", description="Where the build has got to, in the specification's words."
    )
    total_mt: float = Field(default=0.0, description="The whole structural requirement.")
    used_mt: float = Field(default=0.0, description="Consumed by the milestone reached.")
    balance_mt: float = Field(default=0.0, description="Still to come.")
    balance_pct: float = Field(default=0.0, description="`balance_mt` as a percentage.")
    next_label: str = Field(default="", description="What to order next.")
    next_mt: float = Field(
        default=0.0, description="The named next line alone -- the slab, or foundation and columns."
    )
    next_stage_mt: float = Field(
        default=0.0,
        description="The fuller order where the next slab needs columns under it first, so a "
                    "dealer is not quoted 1.5 MT for work that needs 2.75.",
    )
    per_floor: List[dict] = Field(
        default_factory=list, description="What each floor requires: ground 4, each upper 2.75 "
                                         "MT per 1,000 sq ft."
    )
    milestones: List[dict] = Field(
        default_factory=list,
        description="The whole ladder in build order with cumulative MT -- the specification's "
                    "table, generated for this site's area and floors.",
    )


class SitePriority(BaseModel):
    """Whether a site is on the priority list. See `app/core/site_priority.py`."""

    label: str = Field(
        default="",
        description="`not_on_priority_list` when the site has shown no progress over at "
                    "least the rule set's `no_progress_visits` visits and `no_progress_days` "
                    "days; blank otherwise.",
    )
    visits_at_stage: int = Field(
        default=0, description="Visits read at the stage the site has reached, the one that "
                               "reached it included.")
    days_at_stage: int = Field(default=0, description="Days from that visit to the latest.")
    stage_since: Optional[str] = None
    stage: Optional[int] = Field(default=None, description="The furthest stage index reached.")


class VisitStageReading(BaseModel):
    """The stage of a visit's photo, floor by floor: `GET /api/v1/intake/visit/{dh_id}/stage`.

    For the field officer who filed it, and so **only the stage**: it is read from
    the answers taken at intake, before any verdict, and the same answer comes back
    whatever the fraud check later finds. Nothing of the gate, the verdict, the
    comparison or a reviewer is in it -- any of those would tell the officer they
    are suspected. The Stage detection screen reads `/progress/floor-readings`,
    which keeps to the gate's photographs.
    """

    dh_id: int
    state: str = Field(
        description="`ready`; `not_seen` or `checking` (the photo is not checked yet); `not_accepted` "
                    "(refused, or the check failed: there is no stage to show); `no_reading` "
                    "(accepted, but no stage could be read off it)")
    headline_stage: str = ""
    headline_floor: Optional[int] = Field(default=None, description="The top floor with work outstanding; null for a whole-building reading")
    floors_observed: Optional[int] = None
    floors_estimated: Optional[int] = None
    whole_building_stage: str = ""
    floor_stages: List[FloorStageItem] = Field(default_factory=list)
    tmt: Optional[TmtForecast] = None
    read_at: Optional[str] = None


class FloorReadingModel(BaseModel):
    """A per-floor construction stage reading for one image, resolved with CRM context."""

    subject: str = ""
    image_id: str
    read_at: Optional[str] = None
    source_url: str = ""
    comparison_id: str = Field(
        default="",
        description="The verdict row in image_comparisons that let this upload through the gate",
    )
    dealer_id: str = ""
    post_user: str = Field(
        default="",
        description="The employee who filed the visit (`dealerhistory.post_user`), read from the CRM by "
                    "the reading's `dh:` subject for the page. Empty for a reading not keyed by a visit, "
                    "or when the CRM could not be read.",
    )
    visit_date: Optional[str] = None
    project_id: Optional[int] = None
    floors_estimated: Optional[int] = Field(
        default=None,
        description="Decoded floor count from CRM recomend_project_tbl.total_floor",
    )
    floor_estimate_raw: Optional[int] = Field(
        default=None,
        description="Undecoded foreign key in recomend_project_tbl.total_floor. A key into "
                    "`stages_construction_tbl`, not a count -- read "
                    "`floor_estimate_raw_label` rather than showing the digit.",
    )
    floor_estimate_raw_label: Optional[str] = Field(
        default=None,
        description="What that key IS: id 6 is '2nd Floor (G+2)', whose `floor` is 3 -- which "
                    "is where `floors_estimated` comes from. Resolved through the same table "
                    "as `crm_current_stage_label`, so neither key is ever shown as a bare "
                    "number. Null when the CRM has no row for the id.",
    )
    floor_estimate_alt: Optional[int] = Field(
        default=None,
        description="Alternative floor field recomend_project_tbl.noofFloor (recorded for audit)",
    )
    project_count: Optional[int] = Field(
        default=None,
        description="How many project rows this dealer is attached to in the CRM",
    )
    crm_current_stage: Optional[int] = Field(
        default=None,
        description="The CRM's own declared current stage as the raw `proCurrentStatus` id. "
                    "A number typed by a field employee against `stages_construction_tbl`; "
                    "read `crm_current_stage_label` instead of showing it.",
    )
    crm_current_stage_label: Optional[str] = Field(
        default=None,
        description="What that id MEANS, from `stages_construction_tbl` -- '3rd Floor (G+3)', "
                    "'Foundation'. Null when the CRM has no row for the id, which is a real "
                    "answer: a declaration whose meaning the CRM itself can no longer supply.",
    )
    crm_current_stage_floors: Optional[int] = Field(
        default=None,
        description="The floor count that row carries. **Every live row in that table is a "
                    "floor count wearing a stage's name** -- id 7 is '3rd Floor (G+3)', "
                    "`floor` 4 -- so a declaration is really a statement about how many "
                    "floors, which is directly comparable with `floors_observed`.",
    )
    crm_current_stage_redundant: bool = Field(
        default=False,
        description="True when `stages_construction_tbl.status = 1`: the CRM has retired that "
                    "stage. All four retired rows are the ones naming an actual construction "
                    "stage -- Foundation, Brickwork, Shuttering, Roof Casting -- so a "
                    "declaration carrying one is an answer nobody may choose any more.",
    )
    floors_observed: Optional[int] = Field(
        default=None,
        description="How many floors above ground the photograph showed",
    )
    headline_floor: Optional[int] = Field(
        default=None,
        description="Topmost floor with outstanding work (ground=0)",
    )
    tmt: Optional[TmtForecast] = Field(
        default=None,
        description="The steel still outstanding for this site. Null when the route could not "
                    "reach the CRM project behind the reading.",
    )
    headline_stage: str = Field(
        default="",
        description="Construction stage at the headline floor",
    )
    headline_basis: str = Field(
        default="",
        description="Basis of the reading: floor_stages, construction_stage, or none",
    )
    beyond_estimate: Optional[bool] = Field(
        default=None,
        description="True if observed floors exceed estimated floors, False if within, null if no estimate",
    )
    floor_stages: List[FloorStageItem] = Field(
        default_factory=list,
        description="Per-floor readings from the vision questionnaire",
    )
    whole_building_stage: str = Field(
        default="",
        description="Whole-building construction_stage from image_scenes",
    )
    passed_gate: str = Field(
        default="model_pass",
        description="How this upload passed the verdict gate: ho_approved or model_pass",
    )
    approved: Optional[bool] = Field(
        default=None,
        description="Head office review decision if reviewed",
    )
    approved_by: Optional[str] = Field(
        default=None,
        description="Reviewer who approved the verdict",
    )
    verdict: str = Field(
        default="",
        description="Verdict determination from the comparison",
    )
    fraud: str = Field(
        default="",
        description="Fraud assessment level from the comparison",
    )
    priority: Optional[SitePriority] = Field(
        default=None,
        description="The site's priority label, over every reading of the account. Null "
                    "when it could not be worked out.",
    )
    note: str = Field(default="", description="Explanatory notes on the resolution")


class FloorReadingRunResponse(BaseModel):
    """The outcome of a stage detection pipeline execution."""

    candidates: int = Field(
        default=0,
        description="Number of non-fraud verdict uploads identified",
    )
    read: int = 0
    written: int = 0
    dropped: Dict[str, int] = Field(default_factory=dict)
    readings: List[FloorReadingModel] = Field(default_factory=list)
    message: str = ""


class FloorReadingListResponse(BaseModel):
    """Paginated list of floor readings from the stage database.

    `passed_gate` and `unread` are the reconciliation, reported rather than
    assumed. Every photograph that passes the verdict gate is supposed to have a
    reading -- the endpoint closes that difference on each call -- and these two
    say whether it managed to. They are not the same as `total`, which counts
    rows and is narrowed by the filters.

    **A gap between them is not a fault, and it must not be presented as one.**
    A photograph can pass the gate and still yield nothing: no stored
    questionnaire, no construction stage in it, or not a construction photograph
    at all. `unread_note` says which, so five missing readings read as five
    explained absences instead of a number that does not add up.
    """

    total: int = 0
    items: List[FloorReadingModel] = Field(default_factory=list)
    limit: int = 50
    offset: int = 0
    passed_gate: Optional[int] = None
    unread: Optional[int] = None
    unread_note: str = ""


class ProjectFloorModel(BaseModel):
    """Cached floor estimate for one dealer from the CRM."""

    dealer_id: str
    read_at: Optional[str] = None
    project_id: Optional[int] = None
    project_date: Optional[str] = None
    total_floor_raw: Optional[int] = None
    floors_estimated: Optional[int] = None
    noof_floor: Optional[int] = None
    pro_current_status: Optional[int] = None
    project_count: Optional[int] = None
    account_type_id: Optional[int] = None
    message: str = ""



# --- One person's or one dealer's history -------------------------------------
#
# Two databases answer this, and the split is deliberate in the shape: `visits`
# is the CRM's count of everything the subject filed, and `coverage` is what
# THIS service has examined of it. See app/core/history.py for why the second
# number may never be shown without the first.


class FieldUserModel(BaseModel):
    """One field employee: `dealerhistory.post_user`, resolved to a person."""

    emp_id: int = Field(
        description="The id every visit carries as `post_user`. This is an "
                    "`employee_tbl.emp_id`; 747 of the 748 ids that have filed a visit "
                    "since the date floor resolve to a row there."
    )
    name: Optional[str] = Field(
        default=None,
        description="Null for an id with visits but no employee row -- a real case, and "
                    "the visits still belong to somebody.",
    )
    code: Optional[str] = None
    active: Optional[bool] = Field(
        default=None, description="Whether the employee record is active. Null when unknown."
    )
    label: str = Field(
        description="What to call them on screen: the name, else the employee code, else the "
                    "words `name not on record`. **Never the id** -- a number on screen is a "
                    "thing a reviewer has to go and look up. Never empty either, so no row "
                    "renders as a blank."
    )
    visits: int = Field(
        default=0,
        description="Visits filed at or after `DB_MIN_DATE`. The CRM's count, not ours.",
    )
    first_visit: Optional[str] = None
    last_visit: Optional[str] = None


class CoverageModel(BaseModel):
    """How much of one subject's filing this service has examined, and found.

    **`visits` is the denominator and is why the rest is safe to show.** A field
    employee with 3,364 visits whose photographs have been read ten times is the
    normal case; four zeros beside a name read as a clean record when they mean
    an unexamined one.
    """

    visits: int = Field(default=0, description="What the CRM holds for this subject.")
    reads: int = Field(default=0, description="Photographs put through the intake check.")
    refused: int = Field(
        default=0, description="Of those, how many were turned away and asked for again."
    )
    verdicts: int = Field(default=0, description="Photographs compared against the corpus.")
    flagged: int = Field(
        default=0, description="Of those, how many came back `fraud` or `suspected`."
    )
    examined: int = Field(
        default=0, description="Photographs looked at by either route -- the larger of the two."
    )
    known: bool = Field(
        default=True,
        description="False when no record database could be read, so the four counts are "
                    "unknown rather than zero. Those are different sentences and only one is "
                    "safe to put next to a name.",
    )


class FieldUsersResponse(BaseModel):
    """Field employees a search box's text refers to, most active first."""

    query: Optional[str] = None
    users: List[FieldUserModel] = Field(default_factory=list)
    message: str = ""


class VisitRow(BaseModel):
    """One visit on a history, and what we know about its photograph."""

    dh_id: Optional[int] = Field(default=None, description="The CRM row id.")
    visit_date: Optional[str] = None
    entry_timestamp: Optional[str] = None
    dealer_id: Optional[str] = None
    dealer_name: Optional[str] = None
    post_user: Optional[str] = None
    user_label: Optional[str] = None
    location: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    source_url: str = Field(
        default="",
        description="The selfie link, empty when the visit carries no photograph. Those rows "
                    "are returned deliberately: a person who filed forty visits and a "
                    "photograph on three of them is what somebody opens this screen to see.",
    )
    verdict: Optional[str] = Field(
        default=None, description="What the intake check said, if this photograph was read."
    )
    reupload_required: Optional[bool] = None
    fraud: Optional[str] = Field(
        default=None, description="What the comparison concluded, if one was run."
    )

    # --- where it got to in the pipeline -------------------------------------
    #
    # `stage` is the one word this screen draws. Deliberately NOT
    # `pipeline_record.STATES`: nine gate names is more than "what happened to
    # this photograph" needs when somebody is scanning a person's filing. The
    # raw `state` rides along for anyone who wants it.
    stage: str = Field(
        default="",
        description="Where the photograph got to: `no_photo`, `not_examined`, `refused`, "
                    "`in_hand`, `flagged`, `examined` or `finished`. **`not_examined` is the "
                    "common value and is not a pass** -- most of a person's filing has never "
                    "been through the pipeline at all.",
    )
    stage_detail: str = Field(
        default="", description="One sentence on why `stage` is what it is."
    )
    state: Optional[str] = Field(
        default=None,
        description="The raw `image_pipeline.state`, when a pipeline row exists. Null for a "
                    "photograph ingested before that table, which may still have been read.",
    )
    last_error: Optional[str] = None
    image_id: Optional[str] = Field(
        default=None,
        description="The corpus id, when we hold one -- what the Workflow screen is keyed by.",
    )
    intake_id: Optional[str] = None
    comparison_id: Optional[str] = None


class FraudItem(BaseModel):
    """One upheld ruling on an employee's visit: a confirmed fraud or a refusal upheld."""

    kind: str = Field(description="`fraud`: the fraud check flagged it and head office agreed. "
                                  "`refusal`: refused at intake, challenged, and the refusal stood.")
    dh_id: Optional[int] = None
    visit_date: Optional[str] = None
    ihb_id: Optional[str] = None
    ihb_name: Optional[str] = None
    photo_url: Optional[str] = None
    matched_url: Optional[str] = Field(default=None, description="The photograph it matched, for a fraud with a pair.")
    matched_ihb_id: Optional[str] = None
    matched_ihb_name: Optional[str] = None
    finding: Optional[str] = Field(default=None, description="What was found: the flag labels.")
    detail: Optional[str] = None
    why_refused: Optional[str] = Field(default=None, description="The intake check's reasons, worded.")
    note: Optional[str] = Field(default=None, description="Head office's sentence.")
    reviewer: Optional[str] = None
    decided_at: Optional[str] = None
    comparison_id: Optional[str] = Field(default=None, description="The stored pair behind a fraud, when it has one.")
    intake_id: Optional[str] = Field(default=None, description="The intake check behind a refusal or objection.")


class FraudEmployee(BaseModel):
    emp_id: str
    name: Optional[str] = None
    frauds: int = 0
    refusals_upheld: int = 0
    last_ruling_at: Optional[str] = None
    items: List[FraudItem] = Field(default_factory=list)


class FraudEmployeesResponse(BaseModel):
    """Every field employee with a ruling head office upheld, most frauds first."""

    employees: List[FraudEmployee] = Field(default_factory=list)
    untied: int = Field(default=0, description="Upheld rulings no employee could be tied to.")
    excluded_reviewers: List[str] = Field(
        default_factory=list, description="Reviewers whose rulings were left out as tests.")


class FraudSide(BaseModel):
    """One half of a confirmed fraud's pair: the filed photograph or the one it matched."""

    url: Optional[str] = None
    turn: Optional[int] = Field(default=None, description="Degrees clockwise to stand the photograph upright.")
    date: Optional[str] = None
    ihb_id: Optional[str] = None
    ihb_name: Optional[str] = None
    area: Optional[str] = None
    pin_no: Optional[str] = None
    visit_time: Optional[str] = Field(default=None, description="HH:MM filed, filed side only, when trustworthy.")
    employee_id: Optional[str] = Field(default=None, description="Matched side only.")
    employee_name: Optional[str] = Field(default=None, description="Matched side only.")


class FraudCrmReview(BaseModel):
    status: int = Field(description="The CRM reviewer's `selfie_status`: 1 approved, 2 rejected, 0 pending.")
    words: str
    by: Optional[str] = None
    on: Optional[str] = None
    remark: Optional[str] = None


class FraudSteel(BaseModel):
    projects: int = 0
    required_kg: Optional[float] = None


class FraudRulingNote(BaseModel):
    reviewer: Optional[str] = None
    decided_at: Optional[str] = None
    note: Optional[str] = None
    note_is_default: bool = True


class FraudCase(BaseModel):
    """One confirmed fraud, in the words the business reads. Every detail is None when not on file."""

    dh_id: Optional[int] = None
    comparison_id: Optional[str] = None
    fraud_kind: Optional[str] = Field(
        default=None, description="What the check found: `reused_photograph` or `wrong_place`.")
    headline: str
    filed: FraudSide
    matched: FraudSide
    same_employee: Optional[bool] = None
    same_ihb: Optional[bool] = None
    similarity_pct: Optional[int] = None
    days_apart: Optional[int] = None
    distance_m: Optional[float] = Field(
        default=None,
        description="Between the two IHBs' stored points, not where a photograph was taken. "
                    "None when both photographs are of the same IHB.")
    file_check: Optional[str] = Field(
        default=None, description="`identical_file`, `edited_copy` or `new_photograph`.")
    reason: Optional[str] = None
    differs: Optional[str] = None
    shows: Optional[str] = None
    steel: Optional[FraudSteel] = None
    crm_review: Optional[FraudCrmReview] = None
    remarks: Optional[str] = None
    ruling: FraudRulingNote
    objection: Optional[str] = None


class FraudEmployeeInfo(BaseModel):
    code: Optional[str] = None
    active: Optional[bool] = None
    state: Optional[str] = None
    manager: Optional[str] = None
    joined: Optional[str] = None


class FraudActivity(BaseModel):
    photos_checked: Optional[int] = None
    photos_flagged: Optional[int] = None
    visits_filed: Optional[int] = None


class FraudSummary(BaseModel):
    frauds: int = 0
    different_ihb: int = 0
    same_ihb: int = 0
    first_filed: Optional[str] = None
    last_filed: Optional[str] = None
    first_ruled: Optional[str] = None
    last_ruled: Optional[str] = None


class FraudCoverage(BaseModel):
    have: int = 0
    of: int = 0


class FraudEmployeeDetail(BaseModel):
    """One employee's fraud report: each confirmed fraud as a case, and how much of each detail is on file."""

    emp_id: str
    name: Optional[str] = None
    employee: Optional[FraudEmployeeInfo] = None
    activity: Optional[FraudActivity] = None
    summary: FraudSummary
    frauds: List[FraudCase] = Field(default_factory=list)
    refusals: List[FraudItem] = Field(default_factory=list)
    coverage: Dict[str, FraudCoverage] = Field(default_factory=dict)
    sources: Dict[str, str] = Field(
        default_factory=dict, description="`crm`: `ok`, or `unavailable` when the CRM could not be read.")


class HistoryResponse(BaseModel):
    """One subject's history: who they are, what we examined, and the visits."""

    kind: str = Field(description="`user` for a field employee, `dealer` for an account.")
    user: Optional[FieldUserModel] = None
    dealer: Optional[DealerOption] = None
    coverage: CoverageModel = Field(default_factory=CoverageModel)
    visits: List[VisitRow] = Field(default_factory=list)
    total: int = Field(default=0, description="Visits in the window, for paging.")
    limit: int = 50
    offset: int = 0
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    # The filters, echoed back. The screen holds its own copy; these are what the
    # answer was actually built with, which is the only way a reader can tell a
    # genuinely empty history from one narrowed to nothing.
    q: Optional[str] = None
    photo: Optional[bool] = None
    examined: str = "all"
    outcome: str = Field(
        default="all",
        description="`all`, `refused` or `flagged` -- our own finding, not a CRM field. "
                    "Either finding implies `examined=only`.",
    )
    counterpart: Optional[str] = Field(
        default=None,
        description="The one counterpart the list was narrowed to, exactly: a dealer "
                    "number on a field employee's history, an employee id on a dealer's.",
    )
    message: str = ""


class EmployeeProfile(BaseModel):
    """What the CRM holds about one field employee, for the head of their history page.

    Every field but `emp_id` is optional because each one can be missing on its own: an
    employee row with no manager, a state the lookup table does not name. `known` is
    false only when the CRM could not be read at all -- then every field is null because
    it was not asked, not because the employee has none, and the screen says so.
    """

    emp_id: str
    name: Optional[str] = None
    code: Optional[str] = None
    active: Optional[bool] = None
    state: Optional[str] = None
    manager: Optional[str] = Field(default=None, description="The immediate senior's NAME.")
    joined: Optional[str] = Field(default=None, description="`YYYY-MM-DD`.")
    known: bool = True


class BreakdownRow(BaseModel):
    """One counterpart on the rail: who, how much, and what we found there.

    The OTHER axis of whichever subject was asked for -- a dealer when the
    subject is a field employee, a field employee when it is a dealer -- so one
    shape serves both and the screen draws one list either way.
    """

    id: str = Field(description="The dealer number, or the `post_user` employee id.")
    label: str = Field(
        default="",
        description="The name, when the CRM has one. Empty rather than the id repeated: "
                    "the screen decides how to render a counterpart it cannot name.",
    )
    visits: int = Field(default=0, description="Visits filed against this counterpart.")
    examined: int = Field(
        default=0,
        description="Photographs of those visits this service has looked at. **The "
                    "denominator of the next two**, and usually a small fraction of "
                    "`visits` -- see `CoverageModel`.",
    )
    refused: int = Field(default=0, description="Turned away at the front door.")
    flagged: int = Field(default=0, description="A comparison came back fraud or suspected.")


class BreakdownMonth(BaseModel):
    """One calendar month of the subject's filing.

    Months the subject did not work are present with `visits: 0` rather than
    absent: a gap in the strip is a fact about the person, and a strip that
    closed up over it would show steady filing where there was none.
    """

    month: str = Field(description="`YYYY-MM`.")
    visits: int = 0
    examined: int = 0
    refused: int = 0
    flagged: int = 0


class BreakdownResponse(BaseModel):
    """The two aggregates one page of visits cannot answer.

    The rail and the month strip both describe a subject's WHOLE filing, so
    neither can be computed in the browser from the fifty rows on screen. Both
    are read under the same indexed subject column the history itself uses, so
    this is a second cheap query and not a second scan.

    `known` is false when there is no record database: the three outcome counts
    on every row are then unavailable rather than zero, which is the same
    distinction `CoverageModel.known` draws and for the same reason.
    """

    kind: str = Field(description="`user` or `dealer` -- the SUBJECT, not the rail.")
    subject_id: str = ""
    counterparts: List[BreakdownRow] = Field(default_factory=list)
    counterpart_total: int = Field(
        default=0, description="How many counterparts there are, including those not listed."
    )
    offset: int = Field(
        default=0, description="How many counterparts were skipped before `counterparts` began."
    )
    rest_visits: int = Field(
        default=0, description="Visits filed against the counterparts AFTER the ones listed."
    )
    months: List[BreakdownMonth] = Field(default_factory=list)
    visits: int = Field(default=0, description="Visits in the window, all counterparts.")
    sort: str = Field(
        default="visits", description="Which order `counterparts` came back in."
    )
    counterpart: Optional[str] = Field(
        default=None,
        description="The one counterpart `months` describes. `counterparts` is never "
                    "narrowed by it -- see the route.",
    )
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    known: bool = True
    message: str = ""


class DecoyIhbIn(BaseModel):
    """A decoy IHB: the account a decoy is filed under, and where it is."""

    dealer_id: str = Field(..., min_length=1, max_length=64)
    name: str = Field("", max_length=120)
    latitude: float = Field(..., ge=-90, le=90)
    longitude: float = Field(..., ge=-180, le=180)
    location: str = ""


class DecoyIhb(DecoyIhbIn):
    id: int


class DecoyIhbsResponse(BaseModel):
    ihbs: List[DecoyIhb] = Field(default_factory=list)
    max: int = 10


class DecoyEmployeeIn(BaseModel):
    """A decoy employee: who a decoy is filed by."""

    post_user: str = Field(..., min_length=1, max_length=64)
    name: str = Field("", max_length=120)


class DecoyEmployee(DecoyEmployeeIn):
    id: int


class DecoyEmployeesResponse(BaseModel):
    employees: List[DecoyEmployee] = Field(default_factory=list)
    max: int = 10


class DecoyRealIhb(DecoyIhbIn):
    """A real IHB account, at the place of its latest visit."""

    visits: int = Field(0, description="Its IHB visits since the date floor (0: none)")


class DecoyRealIhbsResponse(BaseModel):
    query: str = ""
    ihbs: List[DecoyRealIhb] = Field(default_factory=list)
    message: str = ""


class DecoyRealEmployee(DecoyEmployeeIn):
    """A real employee in the CRM."""

    visits: int = Field(0, description="Their visits since the date floor")


class DecoyRealEmployeesResponse(BaseModel):
    query: str = ""
    employees: List[DecoyRealEmployee] = Field(default_factory=list)
    message: str = ""


class DecoyCrmOutcome(BaseModel):
    """What the queues made of a decoy filed into the CRM: its latest job and verdict."""

    step: str = ""
    state: str = ""
    outcome: str = ""
    error: str = ""
    verdict_state: str = ""
    fraud: str = ""


class DecoyCrmUpload(BaseModel):
    """A photograph the Decoy screen filed into the CRM as a real visit."""

    id: int
    crm_dh_id: Optional[int] = Field(None, description="The visit's `dealerhistory.dh_id`")
    dealer_id: str
    post_user: str
    visit_date: str
    latitude: float
    longitude: float
    location: str = ""
    note: str = ""
    photo_url: str = Field("", description="The link on the CRM row: this service's photo route")
    filed_at: str = ""
    queue: Optional[DecoyCrmOutcome] = None


class DecoyCrmUploadsResponse(BaseModel):
    uploads: List[DecoyCrmUpload] = Field(default_factory=list)
    total: int = 0
    enabled: bool = True
    message: str = ""


class DecoyCrmFiled(BaseModel):
    upload: DecoyCrmUpload
    message: str = ""
